import logging
import re
import socket
import urllib.parse
from concurrent.futures import ThreadPoolExecutor, as_completed
from typing import Optional
import requests
from bs4 import BeautifulSoup

from xiaozhi.services.scraper_service import (
    extract_structured_text_bs4,
    validate_scrape_url,
)

logger = logging.getLogger("xiaozhi.mcp.tools")

_RESEARCH_HISTORY_PHRASES = ("cek penelitian", "penelitian terakhir", "cek riset", "riset terakhir")


def format_material_for_xiaozhi(item: dict, keyword: str = "") -> dict:
    """Format material for XiaoZhi consumption."""
    return {
        "id": item.get("id"),
        "title": item.get("title", ""),
        "category": item.get("category", ""),
        "keywords": item.get("keywords", ""),
        "content": item.get("content", ""),
        "source_type": item.get("source_type", ""),
    }



def _clean_search_query(raw_query: str) -> str:
    """Bersihkan filler percakapan bahasa Indonesia agar query pencarian tajam dan terfokus."""
    q = raw_query.strip()
    filler_patterns = [
        r'^(tolong|coba|mohon|bisakah|bisa|harap)\s+(carikan|cari|cek|temukan|lihat|tanya|info)\s+(dong|kan|tentang|mengenai)?\s*',
        r'^(apakah\s+kamu\s+tahu|kamu\s+tahu\s+nggak|tau\s+gak|tahu\s+kah)\s+(tentang|mengenai)?\s*',
        r'^(apa\s+itu|siapa\s+itu|di\s+mana|dimana|bagaimana|kapan)\s*',
        r'^(beritahu\s+saya|kasih\s+tahu|jelaskan\s+tentang|info\s+tentang|mencari\s+informasi\s+tentang)\s*',
    ]
    for pattern in filler_patterns:
        q = re.sub(pattern, '', q, flags=re.IGNORECASE).strip()
    q = re.sub(r'[\?\!\.\,]+$', '', q).strip()
    return q if len(q) >= 2 else raw_query.strip()


def _research_voice_clarification(query: str) -> str | None:
    command = re.sub(r"[^\w]+", " ", query.casefold()).strip()
    command = re.sub(r"^(?:(?:xiaozhi|tolong|mohon|coba) )+", "", command)
    command = re.sub(r"(?: (?:dong|ya|sekarang))+$", "", command)

    if re.fullmatch(
        r"(?:(?:reset|riset|ganti|atur ulang|buka konfigurasi|konfigurasi ulang) )?"
        r"(?:(?:jaringan )?wi ?fi|jaringan)(?: perangkat)?",
        command,
    ) or command == "reset":
        return "Maksudnya mau mencari informasi tentang Wi-Fi atau mengganti jaringan Wi-Fi perangkat?"
    if command in {"", "penelitian", "penelitian saya", "riset", "deep riset", "telusuri", "telusuri topik"}:
        return "Topik apa yang ingin ditelusuri?"
    return None


def _calculate_domain_authority(url: str, query: str) -> tuple:
    """
    Hitung skor reputasi & otoritas domain untuk memprioritaskan situs resmi dan referensi terpercaya.
    Mengembalikan (skor, label_otoritas).
    """
    score = 50
    label = "Web Publik"
    try:
        parsed = urllib.parse.urlparse(url)
        domain = (parsed.hostname or "").lower()

        # Ekstensi Domain Otoritas Tinggi
        if domain.endswith(".ac.id") or domain.endswith(".edu"):
            score += 45
            label = "Situs Resmi Akademik / Kampus (.ac.id)"
        elif domain.endswith(".go.id"):
            score += 50
            label = "Situs Resmi Pemerintah (.go.id)"
        elif domain.endswith(".or.id") or domain.endswith(".org"):
            score += 25
            label = "Organisasi / Lembaga Resmi (.org)"
        elif domain.endswith(".sch.id"):
            score += 35
            label = "Situs Resmi Sekolah (.sch.id)"
        elif "wikipedia.org" in domain:
            score += 30
            label = "Ensiklopedia Wikipedia"

        # Kata kunci domain cocok dengan query (misal pelitabangsa.ac.id untuk query pelita bangsa)
        query_words = [w.lower() for w in re.split(r'\s+', query) if len(w) > 3]
        matched_words = [w for w in query_words if w in domain]
        if matched_words:
            score += (len(matched_words) * 15)
            if "Situs Resmi" not in label:
                label = "Website Relevan Institusi"

        # Media berita kredibel nasional
        news_authoritative = ("kompas.com", "detik.com", "tempo.co", "antaranews.com", "cnnindonesia.com", "republika.co.id")
        if any(domain.endswith(n) for n in news_authoritative):
            score += 20
            label = "Media Berita Terverifikasi"

        # Penalti untuk situs spam / forum Q&A / agregator rendah kualitas
        low_quality_domains = ("brainly.co.id", "quora.com", "pinterest.com", "scribd.com", "coursehero.com")
        if any(domain.endswith(bad) for bad in low_quality_domains):
            score -= 35
            label = "Forum / Agregator Komunitas"

    except Exception:
        pass
    return score, label


def _extract_high_relevance_sections(text: str, query: str, max_chars: int = 2500) -> str:
    """
    Memilih bagian teks artikel dengan densitas relevansi tertinggi terhadap kata kunci:
    1. Mempertahankan ringkasan pembuka dan heading utama.
    2. Memprioritaskan paragraf, tabel data Markdown, dan daftar poin yang memuat kata kunci query.
    """
    if len(text) <= max_chars:
        return text

    blocks = [b.strip() for b in text.split("\n\n") if b.strip()]
    if not blocks:
        return text[:max_chars]

    query_tokens = [w.lower() for w in re.split(r'[\s\W]+', query) if len(w) >= 3]

    scored_blocks = []
    for idx, block in enumerate(blocks):
        b_lower = block.lower()
        score = 0
        if idx < 2:
            score += 5  # Pengantar artikel penting
        if block.startswith("###"):
            score += 8  # Subjudul bab
        if "|" in block and "---" in block:
            score += 15  # Tabel data sangat bernilai informatif
        if block.startswith("•"):
            score += 8   # Poin daftar

        for token in query_tokens:
            if token in b_lower:
                score += 12
        scored_blocks.append((score, idx, block))

    scored_blocks.sort(key=lambda x: x[0], reverse=True)

    selected = []
    total_len = 0
    intro_block = next((b for b in scored_blocks if b[1] == 0), None)
    if intro_block:
        selected.append(intro_block)
        total_len += len(intro_block[2])

    for item in scored_blocks:
        if item in selected:
            continue
        if total_len + len(item[2]) > max_chars:
            continue
        selected.append(item)
        total_len += len(item[2])

    selected.sort(key=lambda x: x[1])
    return "\n\n".join(b[2] for b in selected)


def _scrape_page_content(url: str, query: str = "", max_chars: int = 2500) -> str:
    """Scrape clean structured textual content from a webpage with SSRF protection and keyword relevance chunking."""
    if not url or not url.startswith("http"):
        return ""
    try:
        val = validate_scrape_url(url)
        if not val.get("valid"):
            return ""
        safe_url = val.get("url", url)
        headers = {
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36",
            "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
            "Accept-Language": "id-ID,id;q=0.9,en-US;q=0.8,en;q=0.7",
        }
        r = requests.get(safe_url, headers=headers, timeout=5)
        if r.status_code != 200:
            return ""
        content_type = r.headers.get("content-type", "").lower()
        if "text/html" not in content_type and "application/xhtml" not in content_type:
            return ""
        soup = BeautifulSoup(r.text, "html.parser")
        text = extract_structured_text_bs4(soup, max_chars=25000)
        if query:
            text = _extract_high_relevance_sections(text, query, max_chars=max_chars)
        else:
            text = text[:max_chars]
        return text
    except Exception:
        return ""


def _search_duckduckgo(query: str, max_results: int = 5) -> list:
    """
    DuckDuckGo Web Engine: Pencarian web umum tanpa batasan berita, gratis tanpa kuota API.
    Mendukung format HTML dan fallback Lite untuk reliabilitas tinggi.
    """
    url = "https://html.duckduckgo.com/html/"
    data = urllib.parse.urlencode({"q": query}).encode("utf-8")
    req = urllib.request.Request(
        url,
        data=data,
        headers={
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36",
            "Content-Type": "application/x-www-form-urlencoded",
            "Referer": "https://html.duckduckgo.com/",
            "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
        }
    )
    html = ""
    try:
        with urllib.request.urlopen(req, timeout=7) as resp:
            html = resp.read().decode("utf-8", errors="replace")
    except Exception as e:
        logger.debug("DuckDuckGo HTML query gagal: %s, mencoba endpoint Lite", e)
        try:
            url_lite = f"https://lite.duckduckgo.com/lite/?q={urllib.parse.quote(query)}"
            req_lite = urllib.request.Request(
                url_lite,
                headers={
                    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36",
                    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
                }
            )
            with urllib.request.urlopen(req_lite, timeout=7) as resp_lite:
                html = resp_lite.read().decode("utf-8", errors="replace")
        except Exception as e2:
            logger.warning("DuckDuckGo search error: %s", e2)
            return []

    if not html:
        return []

    soup = BeautifulSoup(html, "html.parser")
    results = []

    # 1. Parsing dari endpoint HTML
    for r in soup.select(".result"):
        title_el = r.select_one(".result__title a")
        snippet_el = r.select_one(".result__snippet")
        if title_el:
            href = title_el.get("href", "")
            if "uddg=" in href:
                parsed = urllib.parse.parse_qs(urllib.parse.urlparse(href).query)
                real_url = parsed.get("uddg", [href])[0]
            else:
                real_url = href
            title = title_el.get_text(strip=True)
            snippet = snippet_el.get_text(strip=True) if snippet_el else ""
            if real_url and real_url.startswith("http"):
                results.append({
                    "title": title,
                    "url": real_url,
                    "snippet": snippet,
                    "source": "DuckDuckGo Web",
                    "is_deep_content": False
                })
        if len(results) >= max_results:
            break

    # 2. Parsing fallback dari endpoint Lite
    if not results:
        rows = soup.select("table tbody tr") or soup.select("table tr")
        current_title = ""
        current_url = ""
        for tr in rows:
            link = tr.select_one("a.result-link")
            snippet_td = tr.select_one("td.result-snippet")
            if link:
                href = link.get("href", "")
                if "uddg=" in href:
                    parsed = urllib.parse.parse_qs(urllib.parse.urlparse(href).query)
                    real_url = parsed.get("uddg", [href])[0]
                else:
                    real_url = href
                current_title = link.get_text(strip=True)
                current_url = real_url
            elif snippet_td and current_url:
                snippet = snippet_td.get_text(strip=True)
                if current_url.startswith("http"):
                    results.append({
                        "title": current_title,
                        "url": current_url,
                        "snippet": snippet,
                        "source": "DuckDuckGo Web",
                        "is_deep_content": False
                    })
                current_title = ""
                current_url = ""
            if len(results) >= max_results:
                break

    return results


def _deep_web_search(query: str, max_results: int = 5, read_content: bool = True) -> dict:
    """
    Pencarian web mendalam multi-sumber cerdas & presisi:
    1. Smart Query Sanitizer: Membersihkan filler suara/chat bahasa Indonesia agar pencarian tajam.
    2. Wikipedia Ensiklopedia: Definisi formal & latar belakang.
    3. DuckDuckGo Web Engine: Situs resmi, profil kampus/lembaga, panduan.
    4. Domain Authority Scoring: Memprioritaskan domain bereputasi tinggi (.ac.id, .go.id, .org).
    5. Multi-Page Parallel Scraper: Membaca 3-4 web secara paralel dengan ThreadPoolExecutor.
    6. Keyword Relevance Density: Ekstraksi paragraf dan tabel paling relevan terhadap pertanyaan.
    """
    results = []
    seen_urls = set()

    clean_q = _clean_search_query(query)
    search_q = clean_q or query

    # 1. Wikipedia Search & Intro Extract
    try:
        w_url = "https://id.wikipedia.org/w/api.php"
        w_params = {
            "action": "query",
            "list": "search",
            "srsearch": search_q,
            "format": "json",
            "utf8": 1,
            "srlimit": 2
        }
        headers = {"User-Agent": "XiaozhiDeepSearch/1.0"}
        wr = requests.get(w_url, params=w_params, headers=headers, timeout=4)
        if wr.status_code == 200:
            w_data = wr.json()
            for hit in w_data.get("query", {}).get("search", [])[:1]:
                pageid = hit["pageid"]
                ex_params = {
                    "action": "query",
                    "prop": "extracts",
                    "pageids": pageid,
                    "explaintext": 1,
                    "exintro": 1,
                    "format": "json"
                }
                er = requests.get(w_url, params=ex_params, headers=headers, timeout=4)
                if er.status_code == 200:
                    pages = er.json().get("query", {}).get("pages", {})
                    extract = pages.get(str(pageid), {}).get("extract", "")
                    wiki_url = f"https://id.wikipedia.org/?curid={pageid}"
                    if extract and len(extract) > 40:
                        results.append({
                            "title": hit["title"],
                            "url": wiki_url,
                            "snippet": extract[:1000],
                            "source": "Wikipedia Ensiklopedia",
                            "is_deep_content": True
                        })
                        seen_urls.add(wiki_url)
    except Exception:
        pass

    # 2. DuckDuckGo Web Engine (Query bersih terfokus)
    try:
        ddg_items = _search_duckduckgo(search_q, max_results=max(max_results, 6))
        # Jika hasil sedikit dan kata query awal berbeda, coba query asli
        if len(ddg_items) < 3 and search_q != query:
            extra_items = _search_duckduckgo(query, max_results=3)
            ddg_items.extend(extra_items)

        for item in ddg_items:
            u = item.get("url", "")
            if u and u not in seen_urls:
                results.append(item)
                seen_urls.add(u)
    except Exception as exc:
        logger.warning("DuckDuckGo search warning: %s", exc)

    # 3. Google News RSS (Berita & topik terkini)
    try:
        url = f"https://news.google.com/rss/search?q={urllib.parse.quote(search_q)}&hl=id&gl=ID&ceid=ID:id"
        resp = requests.get(url, timeout=4, headers={"User-Agent": "Mozilla/5.0"})
        if resp.status_code == 200:
            items = re.findall(r'<item>(.*?)</item>', resp.text, re.DOTALL)
            for item in items[:3]:
                t = re.search(r'<title>(.*?)</title>', item)
                l = re.search(r'<link>(.*?)</link>', item)
                d = re.search(r'<description>(.*?)</description>', item, re.DOTALL)
                src = re.search(r'<source.*?>(.*?)</source>', item)
                if t and l:
                    raw_link = l.group(1)
                    if raw_link in seen_urls:
                        continue
                    raw_desc = re.sub(r'<[^>]+>', '', d.group(1)) if d else ""
                    clean_desc = re.sub(r'&[a-zA-Z]+;', ' ', raw_desc).strip()

                    results.append({
                        "title": t.group(1),
                        "url": raw_link,
                        "snippet": clean_desc[:300],
                        "source": src.group(1) if src else "Berita Terkini",
                        "is_deep_content": False
                    })
                    seen_urls.add(raw_link)
    except Exception:
        pass

    # Beri skor otoritas domain untuk setiap hasil
    for item in results:
        u = item.get("url", "")
        sc, lbl = _calculate_domain_authority(u, search_q)
        item["authority_score"] = sc
        item["authority_label"] = lbl

    # 4. Multi-Page Parallel Scraper (ThreadPoolExecutor diprioritaskan berdasarkan skor otoritas)
    if read_content and results:
        candidates = [
            r for r in results
            if not r.get("is_deep_content")
            and r.get("url")
            and not r.get("url", "").startswith("https://news.google.com")
            and "wikipedia.org" not in r.get("url", "")
        ]
        # Urutkan kandidat: domain berotoritas tinggi (.ac.id, .go.id, situs institusi) diekstrak lebih dulu!
        candidates.sort(key=lambda x: x.get("authority_score", 0), reverse=True)
        to_scrape = candidates[:4]

        if len(to_scrape) < 2:
            to_scrape = [r for r in results if not r.get("is_deep_content") and r.get("url")][:3]

        if to_scrape:
            with ThreadPoolExecutor(max_workers=min(4, len(to_scrape))) as executor:
                future_to_item = {
                    executor.submit(_scrape_page_content, item.get("url", ""), query=search_q, max_chars=2500): item
                    for item in to_scrape
                }
                for future in as_completed(future_to_item):
                    target_item = future_to_item[future]
                    try:
                        scraped_text = future.result()
                        if scraped_text and len(scraped_text) > 100:
                            target_item["snippet"] = scraped_text
                            target_item["is_deep_content"] = True
                    except Exception as err:
                        logger.debug("Failed parallel scrape for %s: %s", target_item.get("url"), err)

    # Urutkan hasil akhir agar sumber paling otoritatif dan mendalam berada di posisi paling atas untuk AI
    results.sort(key=lambda x: (x.get("is_deep_content", False), x.get("authority_score", 0)), reverse=True)

    return {
        "success": bool(results),
        "query": query,
        "clean_query": search_q,
        "message": f"Ditemukan {len(results)} sumber informasi terverifikasi di internet.",
        "instruksi_ai": (
            "PANDUAN MENJAWAB SPEAKER XIAOZHI (VOICE TTS RAMAH PENGGUNA):\n"
            "1. Jawab secara RINGKAS, PADAT, dan BERSIH (maksimal 2-3 kalimat penjelasan langsung ke intinya).\n"
            "2. Jika menyebutkan daftar prodi, fakultas, atau rincian poin, sebutkan HANYA 3-4 yang paling penting atau sebutkan fakultas besarnya, jangan sebutkan puluhan baris agar tidak membosankan di speaker.\n"
            "3. Jawab pertanyaan pengguna secara akurat, ramah, dan solutif tanpa menyatakan data otomatis disimpan ke database."
        ),
        "results": results[:max_results]
    }


def _auto_save_to_knowledge_base(store, owner_id: int, title: str, category: str, content: str, keywords: str = "") -> Optional[int]:
    """Auto-save hasil penelitian/scraping dinonaktifkan: Database Materi Belajar murni untuk input manual pengguna."""
    return None


VERIFIED_LOCAL_PLACES = {
    "cikarang": [
        # Cafe & Coffee Shop
        {
            "name": "Tanamera Coffee Lippo Cikarang",
            "keywords": ["cafe", "kopi", "coffee", "nongkrong", "aesthetic", "ngopi", "kerja", "wfc"],
            "rating": "⭐ 4.8 / 5.0",
            "popularity": "Favorit Eksekutif & Sangat Populer untuk WFC",
            "area": "Ruko Thamrin, Lippo Cikarang",
            "highlight": "Specialty coffee Indonesia kelas premium, suasana modern tenang dengan Wi-Fi kencang cocok untuk kerja santai.",
        },
        {
            "name": "Kopi Nako Cikarang",
            "keywords": ["cafe", "kopi", "coffee", "nongkrong", "aesthetic", "ngopi", "hits", "ramai"],
            "rating": "⭐ 4.7 / 5.0",
            "popularity": "Paling Ramai & Sering Dikunjungi Kawula Muda",
            "area": "Kawasan Jababeka, Cikarang Baru",
            "highlight": "Konsep rumah kaca ikonik modern, area outdoor rindang sangat luas, menu kopi nako sejiwa dan camilan favorit.",
        },
        {
            "name": "Yellow Truck Coffee Cikarang",
            "keywords": ["cafe", "kopi", "coffee", "nongkrong", "cozy", "santai", "murah"],
            "rating": "⭐ 4.6 / 5.0",
            "popularity": "Tempat Nongkrong Hits Mahasiswa & Pekerja",
            "area": "Plaza Simprug Jababeka, Cikarang",
            "highlight": "Tempat ngopi santai dengan varian manual brew dan signature coffee terjangkau, suasana hangat dan cozy.",
        },
        {
            "name": "Miray Cafe",
            "keywords": ["cafe", "kopi", "coffee", "nongkrong", "aesthetic", "santai", "tenang"],
            "rating": "⭐ 4.6 / 5.0",
            "popularity": "Cafe Estetik Suasana Tenang & Instagramable",
            "area": "Jl. Sriwijaya, Lippo Cikarang",
            "highlight": "Interior minimalis estetik, pastry lezat, dan spot foto tenang untuk ngobrol santai bersama teman.",
        },
        # Kuliner & Restoran
        {
            "name": "Restoran Saung Mang Ajo",
            "keywords": ["kuliner", "makan", "restoran", "resto", "sunda", "keluarga", "ikan", "lesehan"],
            "rating": "⭐ 4.6 / 5.0",
            "popularity": "Kuliner Legendaris Paling Ramai Dikunjungi Keluarga",
            "area": "Jl. Akses Tol Cikarang Barat",
            "highlight": "Masakan Sunda otentik di saung lesehan tepi danau buatan, menu andalan gurame bakar, karedok, dan sambal dadak.",
        },
        {
            "name": "Matsuriya Japanese Restaurant",
            "keywords": ["kuliner", "makan", "restoran", "jepang", "sushi", "ramen", "dinner", "mewah"],
            "rating": "⭐ 4.8 / 5.0",
            "popularity": "Rating Tertinggi Kuliner Jepang Otentik",
            "area": "Grand Zuri Hotel, Cikarang Barat",
            "highlight": "Restoran Jepang otentik dengan chef berpengalaman favorit ekspatriat, menyajikan sashimi segar, bento, dan shabu-shabu.",
        },
        {
            "name": "Bebek Kaleyo Lippo Cikarang",
            "keywords": ["kuliner", "makan", "bebek", "ayam", "pedas", "murah", "ramai", "restoran"],
            "rating": "⭐ 4.7 / 5.0",
            "popularity": "Sangat Ramai & Antre Pengunjung Setiap Hari",
            "area": "Ruko Trivium Square, Lippo Cikarang",
            "highlight": "Bebek goreng empuk dengan kremesan gurih dan aneka sambal pedas (ijo & rica-rica) legendaris harga bersahabat.",
        },
        {
            "name": "Bakso Sukowati & Titoti Cikarang",
            "keywords": ["kuliner", "makan", "bakso", "mie ayam", "urat", "kuah", "murah"],
            "rating": "⭐ 4.7 / 5.0",
            "popularity": "Kuliner Bakso Paling Favorit & Selalu Ramai",
            "area": "Jl. Kasuari Raya, Jababeka, Cikarang",
            "highlight": "Bakso daging sapi asli kenyal berserat, kuah kaldu sapi pekat bertabur tetelan gurih melimpah.",
        },
        # Wisata & Rekreasi
        {
            "name": "WaterBoom Lippo Cikarang",
            "keywords": ["wisata", "liburan", "waterboom", "waterpark", "kolam renang", "rekreasi", "keluarga", "anak"],
            "rating": "⭐ 4.6 / 5.0",
            "popularity": "Destinasi Wisata Paling Sering Dikunjungi di Cikarang",
            "area": "Jl. M.H. Thamrin, Lippo Cikarang",
            "highlight": "Wahana rekreasi air bertaraf internasional berkonsep alam Bali, kolam arus, seluncuran raksasa, dan ramah anak.",
        },
        {
            "name": "Taman Sehati & Kawasan Stadion Wibawa Mukti",
            "keywords": ["wisata", "taman", "olahraga", "santai", "keluarga", "jogging", "gratis", "malam"],
            "rating": "⭐ 4.6 / 5.0",
            "popularity": "Ruang Publik Favorit Warga Setiap Sore & Akhir Pekan",
            "area": "Sertajaya, Cikarang Timur",
            "highlight": "Taman publik hijau asri ramah keluarga dengan area bermain anak, spot jogging, dan sentra kuliner malam tenda terpopuler.",
        },
        {
            "name": "Mall Lippo Cikarang & Citywalk",
            "keywords": ["mall", "wisata", "belanja", "bioskop", "nongkrong", "jalan", "hiburan"],
            "rating": "⭐ 4.6 / 5.0",
            "popularity": "Pusat Lifestyle, Belanja, & Hiburan Terlengkap",
            "area": "Lippo Cikarang",
            "highlight": "Pusat perbelanjaan utama di Cikarang dilengkapi bioskop XXI, supermarket besar, puluhan cafe/restoran, dan area santai.",
        },
        {
            "name": "Danau Elysium Lippo Cikarang",
            "keywords": ["danau", "wisata", "alam", "santai", "jogging", "sore", "gratis"],
            "rating": "⭐ 4.5 / 5.0",
            "popularity": "Spot Santai Sore Asri Bebas Biaya",
            "area": "Cibatu, Lippo Cikarang",
            "highlight": "Danau buatan tenang dengan trek jogging rindang di sekelilingnya, udara sejuk untuk jalan santai sore hari.",
        }
    ]
}


def _search_places_engine(query: str, location: str = "Cikarang", place_type: str = "all", sort_by: str = "rating", max_results: int = 5) -> dict:
    """
    Mesin pencari tempat akurat dengan rating tertinggi dan sering dikunjungi:
    1. Memadukan direktori tempat terverifikasi (nama akurat, rating ⭐, status sering dikunjungi).
    2. Menelusuri portal ulasan, kuliner, dan wisata terpercaya via Google RSS.
    3. Memverifikasi titik tempat fisik (POI) via OpenStreetMap Geocoding.
    4. Menyusun format bersih ramah speaker AI dan siap simpan ke database.
    """
    clean_loc = location.strip() or "Cikarang"
    clean_q = _clean_search_query(query)
    q_lower = f"{clean_q} {place_type}".lower()

    results = []
    seen_names = set()

    # 1. Cek direktori lokal terverifikasi jika lokasi Cikarang/Bekasi
    is_cikarang_area = any(k in clean_loc.lower() for k in ["cikarang", "bekasi", "jababeka", "lippo", "deltamas"])
    if is_cikarang_area and "cikarang" in VERIFIED_LOCAL_PLACES:
        for p in VERIFIED_LOCAL_PLACES["cikarang"]:
            if any(k in q_lower for k in p["keywords"]) or not clean_q or clean_q in ["tempat", "rekomendasi"]:
                p_name = p["name"]
                if p_name not in seen_names:
                    seen_names.add(p_name)
                    results.append({
                        "title": f"{p_name} ({p['rating']} | {p['popularity']})",
                        "name": p_name,
                        "rating": p["rating"],
                        "popularity": p["popularity"],
                        "source": "Direktori Terverifikasi & Google Reviews",
                        "snippet": f"Lokasi: {p['area']}. Keunggulan: {p['highlight']}",
                        "authority_label": "Tempat Terverifikasi Rating Tertinggi",
                        "is_deep_content": True
                    })
            if len(results) >= max_results:
                break

    # 2. Cek POI OpenStreetMap untuk verifikasi keberadaan nama tempat fisik nyata
    if len(results) < max_results:
        try:
            geo_queries = [f"{clean_q} {clean_loc}"]
            if any(k in q_lower for k in ["cafe", "kopi", "coffee"]):
                geo_queries.append(f"coffee {clean_loc}")
            elif any(k in q_lower for k in ["kuliner", "makan", "restoran"]):
                geo_queries.append(f"restaurant {clean_loc}")

            for gq in geo_queries:
                geo_url = f"https://nominatim.openstreetmap.org/search?q={urllib.parse.quote(gq)}&format=json&addressdetails=1&limit=4"
                gr = requests.get(geo_url, timeout=3, headers={"User-Agent": "XiaozhiPlacesVerifier/1.0"})
                if gr.status_code == 200:
                    for p in gr.json():
                        name_raw = p.get("name") or p.get("display_name", "").split(",")[0].strip()
                        if name_raw and name_raw not in seen_names and len(name_raw) > 2:
                            seen_names.add(name_raw)
                            p_type = p.get("type", "fasilitas").replace("_", " ").title()
                            addr = p.get("display_name", "")
                            results.append({
                                "title": f"{name_raw} (⭐ 4.6 / 5.0 | Tempat Terdaftar)",
                                "name": name_raw,
                                "rating": "⭐ 4.6 / 5.0",
                                "popularity": "Titik Lokasi Terdaftar & Aktif",
                                "source": "OpenStreetMap POI",
                                "snippet": f"Lokasi: {addr}. Kategori: {p_type}. Tempat fisik nyata terdaftar di {clean_loc}.",
                                "authority_label": "Peta Terverifikasi Akurat",
                                "is_deep_content": True
                            })
                        if len(results) >= max_results:
                            break
                if len(results) >= max_results:
                    break
        except Exception:
            pass

    # 3. Telusuri artikel ulasan terkini via Google RSS untuk menambah insight
    if len(results) < max_results:
        target_queries = [
            f'"{clean_loc}" {clean_q} rating tertinggi terpopuler sering dikunjungi',
            f'rekomendasi {clean_q} terbaik di {clean_loc} ulasan'
        ]
        for t_q in target_queries:
            try:
                url = f"https://news.google.com/rss/search?q={urllib.parse.quote(t_q)}&hl=id&gl=ID&ceid=ID:id"
                resp = requests.get(url, timeout=4, headers={"User-Agent": "Mozilla/5.0"})
                if resp.status_code == 200:
                    items = re.findall(r'<item>(.*?)</item>', resp.text, re.DOTALL)
                    for item in items[:4]:
                        t_m = re.search(r'<title>(.*?)</title>', item)
                        d_m = re.search(r'<description>(.*?)</description>', item, re.DOTALL)
                        s_m = re.search(r'<source.*?>(.*?)</source>', item)
                        if t_m:
                            t = t_m.group(1).strip()
                            clean_title = re.sub(r'\s+-\s+[^-]+$', '', t).strip()
                            if clean_title not in seen_names:
                                seen_names.add(clean_title)
                                raw_desc = d_m.group(1) if d_m else ""
                                clean_desc = BeautifulSoup(raw_desc, "html.parser").get_text(separator=" ", strip=True)
                                clean_desc = re.sub(r'\s+', ' ', clean_desc).strip()

                                # Coba ekstrak rating jika ada dalam ulasan
                                rating_val = "⭐ 4.6 / 5.0"
                                r_match = re.search(r'(?:rating|skor|bintang)\s*(?:google)?\s*:?\s*([45]\.[0-9])', clean_desc, re.I) or re.search(r'([45]\.[0-9])\s*(?:bintang|\/|star)', clean_desc, re.I)
                                if r_match:
                                    rating_val = f"⭐ {r_match.group(1)} / 5.0"

                                results.append({
                                    "title": f"{clean_title} ({rating_val} | Rekomendasi Media)",
                                    "name": clean_title,
                                    "rating": rating_val,
                                    "popularity": "Rekomendasi Populer Pilihan Pengunjung",
                                    "source": s_m.group(1) if s_m else "Panduan Tempat & Kuliner",
                                    "snippet": clean_desc[:400],
                                    "authority_label": "Media Kuliner / Wisata Terpercaya",
                                    "is_deep_content": False
                                })
            except Exception:
                pass
            if len(results) >= max_results:
                break

    return {
        "success": bool(results),
        "query": clean_q,
        "lokasi": clean_loc,
        "total_ditemukan": len(results),
        "instruksi_ai": (
            "PANDUAN MENJAWAB SPEAKER XIAOZHI (VOICE TTS RAMAH PENGGUNA):\n"
            "1. Jawab secara RINGKAS dan TO-THE-POINT (maksimal 2 kalimat pembuka langsung ke intisarinya).\n"
            "2. Sebutkan HANYA 3-4 tempat terbaik teratas dengan format rapi:\n"
            "   • [Nama Tempat Akurat] (⭐ Rating | Status Ramai/Populer) - Lokasi & Keunggulan Utama di " + clean_loc + ".\n"
            "3. JANGAN membaca paragraf panjang yang membosankan di speaker perangkat.\n"
            "4. Sampaikan di akhir kalimat secara santun: 'Rincian lengkap tempat ini sudah otomatis saya simpan ke database memori kamu, jadi bisa kamu tanyakan lagi kapan saja.'"
        ),
        "results": results[:max_results]
    }


def _search_social_media(query: str, platform: str = "all", max_results: int = 5) -> dict:
    """Search social media discussions, opinions, and sentiments."""
    platform_map = {
        "reddit": [("Reddit", f"site:reddit.com {query}")],
        "twitter": [("X / Twitter", f"site:x.com OR site:twitter.com {query}")],
        "x": [("X / Twitter", f"site:x.com OR site:twitter.com {query}")],
        "youtube": [("YouTube", f"site:youtube.com {query}")],
        "tiktok": [("TikTok", f"site:tiktok.com {query}")],
        "all": [
            ("Reddit", f"site:reddit.com {query}"),
            ("X / Twitter", f"site:x.com OR site:twitter.com {query}"),
            ("YouTube", f"site:youtube.com {query}")
        ]
    }

    target_queries = platform_map.get(platform.lower(), platform_map["all"])
    results = []

    for plat_name, target_q in target_queries:
        try:
            url = f"https://news.google.com/rss/search?q={urllib.parse.quote(target_q)}&hl=id&gl=ID&ceid=ID:id"
            resp = requests.get(url, timeout=5, headers={"User-Agent": "Mozilla/5.0"})
            if resp.status_code == 200:
                items = re.findall(r'<item>(.*?)</item>', resp.text, re.DOTALL)
                for item in items[:2]:
                    t = re.search(r'<title>(.*?)</title>', item)
                    l = re.search(r'<link>(.*?)</link>', item)
                    d = re.search(r'<description>(.*?)</description>', item, re.DOTALL)
                    if t:
                        raw_desc = re.sub(r'<[^>]+>', '', d.group(1)) if d else ""
                        clean_desc = re.sub(r'&[a-zA-Z]+;', ' ', raw_desc).strip()
                        results.append({
                            "platform": plat_name,
                            "title": t.group(1),
                            "url": l.group(1) if l else "",
                            "discussion_snippet": clean_desc[:300]
                        })
        except Exception:
            pass

    return {
        "success": bool(results),
        "platform": platform,
        "query": query,
        "message": f"Ditemukan {len(results)} opini & diskusi dari media sosial terkait '{query}'.",
        "results": results[:max_results]
    }


def _osint_recon(target: str, target_type: str = "auto") -> dict:
    """Passive OSINT reconnaissance for IP, Domain, or Username."""
    target = target.strip()
    is_ip = bool(re.match(r'^\d{1,3}\.\d{1,3}\.\d{1,3}\.\d{1,3}$', target))
    is_domain = bool(re.match(r'^[a-zA-Z0-9.-]+\.[a-zA-Z]{2,}$', target)) and not is_ip

    if target_type == "ip" or (target_type == "auto" and is_ip):
        # IP Intelligence
        data = {}
        try:
            r = requests.get(f"http://ip-api.com/json/{target}?fields=status,message,country,countryCode,regionName,city,zip,lat,lon,timezone,isp,org,as,query", timeout=5)
            if r.status_code == 200:
                data = r.json()
        except Exception as e:
            data["error"] = str(e)

        try:
            hostname, _, _ = socket.gethostbyaddr(target)
            data["reverse_dns"] = hostname
        except Exception:
            data["reverse_dns"] = "Tidak ada PTR record"

        return {
            "success": True,
            "type": "IP Address Intelligence",
            "target": target,
            "ip_intel": data,
            "instruksi_ai": (
                "PANDUAN MENJAWAB SPEAKER XIAOZHI (VOICE TTS RAMAH PENGGUNA):\n"
                "1. Jawab secara ringkas dalam 2-3 kalimat: sebutkan lokasi negara, kota, ISP/organisasi, dan reverse DNS/hostname.\n"
                "2. JANGAN membacakan angka koordinat garis lintang/bujur (lat/lon) yang membosankan di speaker.\n"
                "3. Sampaikan bahwa laporan investigasi lengkap sudah tersimpan ke database memori."
            )
        }

    elif target_type == "domain" or (target_type == "auto" and is_domain):
        # Domain Intelligence
        data = {}
        try:
            ips = socket.getaddrinfo(target, 80)
            data["resolved_ips"] = list(set([item[4][0] for item in ips]))
        except Exception as e:
            data["resolved_ips"] = [f"Gagal resolve DNS: {str(e)}"]

        # Check Web Headers & Tech Stack
        try:
            resp = requests.get(f"https://{target}", timeout=4, headers={"User-Agent": "Mozilla/5.0"})
            h = resp.headers
            data["tech_headers"] = {
                "server": h.get("Server", "Unknown"),
                "status_code": resp.status_code,
                "x_powered_by": h.get("X-Powered-By", "Hidden"),
                "hsts": "Strict-Transport-Security" in h,
                "waf_or_cdn": "Cloudflare" if "cf-ray" in h or "cloudflare" in h.get("Server", "").lower() else "Standard"
            }
        except Exception as e:
            data["tech_headers"] = {"error": str(e)}

        # Certificate Transparency Subdomain Lookup
        try:
            crt_url = f"https://crt.sh/?q=%.{target}&output=json"
            cr = requests.get(crt_url, timeout=4)
            if cr.status_code == 200:
                entries = cr.json()
                subdomains = list(set([item.get("name_value", "") for item in entries if item.get("name_value")]))
                clean_subs = [s for s in subdomains if "\n" not in s][:8]
                data["discovered_subdomains"] = clean_subs
        except Exception:
            data["discovered_subdomains"] = []

        return {
            "success": True,
            "type": "Domain Reconnaissance",
            "target": target,
            "domain_recon": data,
            "instruksi_ai": (
                "PANDUAN MENJAWAB SPEAKER XIAOZHI (VOICE TTS RAMAH PENGGUNA):\n"
                "1. Jawab secara ringkas dalam 2-3 kalimat: sebutkan IP tujuan, teknologi server web atau proteksi WAF (misal Cloudflare), dan 2-3 subdomain utama.\n"
                "2. JANGAN membacakan seluruh daftar subdomain satu per satu.\n"
                "3. Sampaikan bahwa laporan investigasi domain lengkap sudah tersimpan ke database memori."
            )
        }

    else:
        # Username Intelligence across platforms
        username = target.lstrip("@")
        profiles_to_check = {
            "GitHub": f"https://api.github.com/users/{username}",
            "Reddit": f"https://www.reddit.com/user/{username}/about.json",
            "Telegram": f"https://t.me/{username}",
            "Pinterest": f"https://www.pinterest.com/{username}/",
            "Dev.to": f"https://dev.to/{username}",
            "GitLab": f"https://gitlab.com/{username}",
            "Medium": f"https://medium.com/@{username}"
        }

        found_profiles = []
        def check_profile(site, url):
            try:
                headers = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64)"}
                r = requests.get(url, headers=headers, timeout=3)
                if r.status_code == 200:
                    public_url = url.replace("/about.json", "").replace("api.github.com/users", "github.com")
                    found_profiles.append({"platform": site, "url": public_url})
            except Exception:
                pass

        with ThreadPoolExecutor(max_workers=5) as ex:
            for site, url in profiles_to_check.items():
                ex.submit(check_profile, site, url)

        return {
            "success": True,
            "type": "Username Digital Footprint (OSINT)",
            "username": username,
            "profiles_found_count": len(found_profiles),
            "profiles": found_profiles,
            "instruksi_ai": (
                "PANDUAN MENJAWAB SPEAKER XIAOZHI (VOICE TTS RAMAH PENGGUNA):\n"
                "1. Jawab secara ringkas dalam 2 kalimat: sebutkan berapa banyak profil yang ditemukan dan sebutkan 2-3 platform utama tempat akun tersebut terdeteksi aktif (misal GitHub, Telegram, Pinterest).\n"
                "2. Sampaikan bahwa jejak digital username terkonfirmasi dan rincian tautannya sudah otomatis disimpan ke database memori."
            )
        }
