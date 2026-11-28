"""HTML cleanup, metadata, and educational content extraction."""

import json
import logging
import re
import urllib.parse
from typing import Any, Dict, List, Optional

try:
    from bs4 import BeautifulSoup, NavigableString, Tag
    HAS_BS4 = True
except ImportError:
    HAS_BS4 = False
    NavigableString = Any
    Tag = Any

logger = logging.getLogger("xiaozhi.scraper")


def clean_indonesian_news_noise(text: str) -> str:
    """
    Pembersih teks pengganggu khas portal berita online Indonesia
    (Detik, Kompas, Tribun, Liputan6, CNN Indonesia, Kumparan).
    Menghapus sisipan:
    - 'Baca juga: ...'
    - 'Simak video: ...'
    - 'Halaman selanjutnya ...'
    - 'Pilihan editor: ...'
    - 'Download aplikasi ...'
    - 'Ikuti berita terkini di Google News ...'
    - Baris copyright / sponsor
    """
    if not text:
        return ""

    # 1. Hapus pola inline 'baca juga', 'simak video', 'halaman selanjutnya'
    text = re.sub(r"(?i)\b(?:baca\s+juga|simak\s+video(?:\s+\w+)?|tonton\s+juga|lihat\s+foto|artikel\s+terkait)\s*:\s*[^.\n]+[.]?", "", text)
    text = re.sub(r"(?i)\bhalaman\s+selanjutnya\s*:?\s*[^.\n]*[.]?", "", text)
    text = re.sub(r"(?i)\bdownload\s+aplikasi\s+[^.\n]+sekarang[^.\n]*[.]?", "", text)
    text = re.sub(r"(?i)\bikuti\s+berita\s+terkini\s+dan\s+mendalam\s+di\s+google\s+news[^.\n]*[.]?", "", text)

    noise_patterns = [
        r"(?i)^\s*(?:baca\s+juga|simak\s+video|tonton\s+juga|lihat\s+foto|artikel\s+terkait|berita\s+terkait|video\s+terkait)\s*:?.*$",
        r"(?i)^\s*(?:halaman\s+selanjutnya|pilihan\s+editor|editor\s*:\s*[\w\s,\.]+|penulis\s*:\s*[\w\s,\.]+|kontributor\s*:\s*[\w\s,\.]+)\b.*$",
        r"(?i)^\s*(?:copyright\s*©?|hak\s+cipta\s+dilindungi|all\s+rights\s+reserved)\b.*$",
        r"(?i)ikuti\s+berita\s+terkini\s+dan\s+mendalam\s+di\s+google\s+news.*",
        r"(?i)download\s+aplikasi\s+.*?\s+sekarang.*",
        r"(?i)dapatkan\s+update\s+berita\s+pilihan\s+setiap\s+hari\s+dari\s+.*",
        r"(?i)^\s*(?:ad|advertisement|ads|iklan|sponsor|advertorial)\s*$",
        r"(?i)gabung\s+kompas\.com\s+plus.*",
    ]
    compiled_noises = [re.compile(p) for p in noise_patterns]

    cleaned_lines = []
    for line in text.splitlines():
        line_strip = line.strip()
        if not line_strip:
            cleaned_lines.append("")
            continue

        is_noise = False
        for pat in compiled_noises:
            if pat.search(line_strip):
                # If matched the whole line or majority of it, drop it
                sub_res = pat.sub("", line_strip).strip()
                if len(sub_res) < 10:
                    is_noise = True
                    break
        if not is_noise:
            cleaned_lines.append(line)

    res = "\n".join(cleaned_lines)
    return re.sub(r"\n{3,}", "\n\n", res).strip()


# ── 3. HTML Table & Structured Extraction ─────────────────────────────────────

def clean_inline_spaces(s: str) -> str:
    """Bersihkan spasi berlebih dalam baris teks."""
    return re.sub(r"[ \t]+", " ", s).strip()


def clean_wikipedia_dom(soup: Any, base_url: str = "") -> List[str]:
    """
    Format dan bersihkan elemen DOM Wikipedia untuk pembacaan suara dan teks yang bersih:
    - Menghapus penanda kutipan referensi angka [1], [2], [rujukan?], [citation needed]
    - Menghapus navigasi Wikipedia, tombol sunting bab, daftar isi (TOC), dan footer referensi
    - Mengekstrak Infobox menjadi ringkasan spesifikasi fakta terstruktur
    """
    if soup is None:
        return []

    # 1. Hapus referensi [1], [2], [citation needed] dan tombol sunting
    for sup in soup.find_all("sup", class_=re.compile(r"(reference|noprint)", re.I)):
        sup.decompose()
    for span in soup.find_all("span", class_=re.compile(r"(mw-editsection|citation)", re.I)):
        span.decompose()
    for el in soup.find_all(["div", "table"], class_=re.compile(r"(hatnote|navbox|vertical-navbox|metadata|side-box|reflist|printfooter)", re.I)):
        el.decompose()
    for el in soup.find_all(id=re.compile(r"(toc|mw-navigation|catlinks)", re.I)):
        el.decompose()

    # 2. Ekstrak data Infobox menjadi daftar fakta bersih
    infobox_summary: List[str] = []
    infobox = soup.find("table", class_=re.compile(r"\binfobox\b", re.I))
    if infobox:
        for tr in infobox.find_all("tr"):
            th = tr.find("th")
            td = tr.find("td")
            if th and td:
                label = th.get_text(separator=" ", strip=True).replace("\n", " ")
                val = td.get_text(separator=" ", strip=True).replace("\n", " ")
            elif len(tr.find_all("td")) >= 2:
                all_td = tr.find_all("td")
                label = all_td[0].get_text(separator=" ", strip=True).replace("\n", " ")
                val = all_td[1].get_text(separator=" ", strip=True).replace("\n", " ")
            else:
                continue
            label = re.sub(r"\[(?:\d+|catatan \d+|rujukan\?|butuh rujukan|citation needed)\]", "", label).strip()
            val = re.sub(r"\[(?:\d+|catatan \d+|rujukan\?|butuh rujukan|citation needed)\]", "", val).strip()
            if label and val and len(label) < 60 and len(val) < 250:
                infobox_summary.append(f"• **{label}**: {val}")
        infobox.decompose()

    return infobox_summary


def generate_quiz_from_content(content: str, title: str = "", num_questions: int = 3) -> List[Dict[str, str]]:
    """
    Ekstrak 3-5 pertanyaan kuis pemahaman faktual dan kunci jawaban ringkas (flashcards)
    secara otomatis dari teks materi yang di-scrape.
    """
    if not content or len(content.strip()) < 80:
        return []

    lines = [line.strip() for line in content.splitlines() if line.strip()]
    paragraphs = [
        l for l in lines
        if len(l) > 35
        and not l.startswith(("#", ">", "•", "|", "```", "---", "1.", "2.", "3.", "4.", "5."))
        and not any(noise in l.lower() for noise in ["referensi", "doi:", "sumber url", "penulis:"])
    ]
    headings = [
        re.sub(r"^#+\s*", "", l).strip()
        for l in lines
        if l.startswith(("#", "###", "##")) and not any(k in l.lower() for k in ["informasi dokumen", "referensi", "tautan", "tipe konten", "kuis pemahaman"])
    ]

    doc_title = title or (headings[0] if headings else "Topik Ini")
    doc_title = re.sub(r"^(?:jurnal ilmiah|artikel web|dokumen pdf|transkrip):\s*", "", doc_title, flags=re.I).strip()

    quiz: List[Dict[str, str]] = []

    # Q1: Definisi / Konsep Inti
    if paragraphs:
        first_p = paragraphs[0]
        sents = [s.strip() for s in re.split(r"[.!?]\s+", first_p) if len(s.strip()) > 20]
        ans1 = (sents[0] if sents else first_p[:200]).rstrip(".") + "."
        quiz.append({
            "question": f"Apa konsep atau fungsi utama yang dibahas mengenai {doc_title}?",
            "answer": ans1[:280]
        })

    # Q2: Karakteristik / Cara Kerja / Metodologi
    mid_idx = len(paragraphs) // 2
    if len(paragraphs) > 1 and mid_idx < len(paragraphs):
        mid_p = paragraphs[mid_idx]
        sents = [s.strip() for s in re.split(r"[.!?]\s+", mid_p) if len(s.strip()) > 20]
        ans2 = (sents[0] if sents else mid_p[:200]).rstrip(".") + "."
        focus_topic = headings[1] if len(headings) > 1 else doc_title
        quiz.append({
            "question": f"Bagaimana prinsip kerja, metode, atau karakteristik penting terkait {focus_topic}?",
            "answer": ans2[:280]
        })

    # Q3: Keunggulan / Manfaat / Temuan Kunci
    if len(paragraphs) > 2:
        last_p = paragraphs[-1]
        sents = [s.strip() for s in re.split(r"[.!?]\s+", last_p) if len(s.strip()) > 20]
        ans3 = (sents[0] if sents else last_p[:200]).rstrip(".") + "."
        quiz.append({
            "question": f"Apa temuan penting, hasil pengujian, atau keunggulan dari pembahasan {doc_title}?",
            "answer": ans3[:280]
        })

    return quiz[:num_questions]


def format_quiz_as_markdown(quiz_items: List[Dict[str, str]]) -> str:
    """Format daftar kuis menjadi blok Markdown Flashcards terstruktur."""
    if not quiz_items:
        return ""
    lines = ["\n---\n", "### 🧠 Kuis Pemahaman & Flashcards\n"]
    for idx, item in enumerate(quiz_items, 1):
        lines.append(f"{idx}. ❓ **Pertanyaan**: {item['question']}")
        lines.append(f"   - 💡 **Kunci Jawaban**: {item['answer']}\n")
    return "\n".join(lines)


def format_inline_markdown(element: Any, base_url: str = "", collected_links: Optional[list] = None) -> str:
    """
    Format elemen teks inline dengan mempertahankan link Markdown [teks](url),
    blok kode inline `code`, bold **teks**, dan italic *teks*.
    Menyaring tautan sampah (javascript, share sosial, mailto, telp).
    """
    if element is None:
        return ""
    if isinstance(element, NavigableString):
        return str(element)

    out = []
    for child in getattr(element, "children", []):
        if isinstance(child, NavigableString):
            out.append(str(child))
        elif isinstance(child, Tag):
            tag_name = child.name.lower()
            if tag_name in ("script", "style", "noscript", "svg", "button", "iframe", "input", "form"):
                continue

            child_text = format_inline_markdown(child, base_url, collected_links)
            stripped_text = child_text.strip()

            if tag_name == "a":
                href = child.get("href", "").strip()
                if href and stripped_text and not href.startswith(("javascript:", "#", "mailto:", "tel:")):
                    # Filter social media share intents and tracking noise
                    is_social_share = any(
                        noise in href.lower()
                        for noise in (
                            "facebook.com/sharer",
                            "twitter.com/intent",
                            "x.com/intent",
                            "api.whatsapp.com/send",
                            "t.me/share",
                            "linkedin.com/sharing",
                            "pinterest.com/pin",
                        )
                    )
                    if not is_social_share:
                        if base_url:
                            href = urllib.parse.urljoin(base_url, href)
                        out.append(f"[{stripped_text}]({href})")
                        if collected_links is not None and len(collected_links) < 25:
                            if not any(l["url"] == href for l in collected_links) and len(stripped_text) > 2:
                                collected_links.append({"text": stripped_text[:80], "url": href})
                        continue
                out.append(child_text)
            elif tag_name == "code":
                if "\n" not in stripped_text and stripped_text:
                    out.append(f"`{stripped_text}`")
                else:
                    out.append(child_text)
            elif tag_name in ("strong", "b"):
                if stripped_text:
                    out.append(f"**{stripped_text}**")
            elif tag_name in ("em", "i"):
                if stripped_text:
                    out.append(f"*{stripped_text}*")
            else:
                out.append(child_text)

    return "".join(out)


def format_html_table_to_markdown(table_el: Any, base_url: str = "", collected_links: Optional[list] = None) -> str:
    """Konversi elemen tabel HTML menjadi format tabel Markdown terstruktur dengan tautan inline."""
    rows = table_el.find_all("tr")
    if not rows:
        return ""
    table_lines = []
    for tr in rows:
        cols = []
        for td in tr.find_all(["th", "td"]):
            cell_text = format_inline_markdown(td, base_url, collected_links).replace("\n", " ").strip()
            cell_text = cell_text.replace("|", "\\|")
            cols.append(cell_text)
        if cols and any(cols):
            table_lines.append("| " + " | ".join(cols) + " |")
    if not table_lines:
        return ""
    if len(table_lines) > 1:
        first_row_cols = max(1, len(table_lines[0].split("|")) - 2)
        divider = "| " + " | ".join(["---"] * first_row_cols) + " |"
        table_lines.insert(1, divider)
    return "\n" + "\n".join(table_lines) + "\n"


def extract_academic_and_article_metadata(soup: Any, url: str = "") -> Dict[str, Any]:
    """
    Ekstrak metadata komprehensif untuk jurnal ilmiah, paper penelitian, dan artikel:
    - Google Scholar / Highwire Press (citation_title, citation_author, citation_doi, citation_abstract, dsb.)
    - Dublin Core (DC.title, DC.creator, DC.date, DC.identifier, DC.description, dsb.)
    - Schema.org JSON-LD (ScholarlyArticle, Article, TechArticle, NewsArticle)
    - Repositori arXiv (Title, Authors, Abstract, Subjects)
    - Container abstrak in-page (class/id abstract, abstrak, paper-abstract)
    - Penulis byline, waktu rilis, DOI, dan kategori konten otomatis.
    """
    meta: Dict[str, Any] = {
        "title": "",
        "authors": [],
        "pub_date": "",
        "journal": "",
        "doi": "",
        "abstract": "",
        "keywords": [],
        "content_type": "Artikel Web",
        "has_code": False,
    }

    # 1. Schema.org / JSON-LD parsing
    for script_tag in soup.find_all("script", type=re.compile(r"ld\+json", re.I)):
        try:
            raw_json = script_tag.string or script_tag.get_text()
            if not raw_json:
                continue
            data = json.loads(raw_json)
            items = data if isinstance(data, list) else [data]
            for item in items:
                if not isinstance(item, dict):
                    continue
                # Handle graph structure
                graph = item.get("@graph")
                sub_items = graph if isinstance(graph, list) else [item]
                for si in sub_items:
                    stype = str(si.get("@type", "")).lower()
                    if any(t in stype for t in ["scholarly", "article", "paper", "report", "news", "tech"]):
                        if "scholarly" in stype or "paper" in stype:
                            meta["content_type"] = "Jurnal Ilmiah & Penelitian"
                        elif "tech" in stype:
                            meta["content_type"] = "Dokumentasi Teknis"
                        elif "news" in stype:
                            meta["content_type"] = "Artikel Berita"

                        if not meta["title"] and si.get("headline"):
                            meta["title"] = str(si["headline"]).strip()
                        elif not meta["title"] and si.get("name"):
                            meta["title"] = str(si["name"]).strip()

                        if not meta["abstract"] and si.get("abstract"):
                            meta["abstract"] = str(si["abstract"]).strip()
                        elif not meta["abstract"] and si.get("description"):
                            meta["abstract"] = str(si["description"]).strip()

                        if not meta["pub_date"] and (si.get("datePublished") or si.get("dateCreated")):
                            meta["pub_date"] = str(si.get("datePublished") or si.get("dateCreated"))[:10]

                        authors = si.get("author")
                        if authors:
                            if isinstance(authors, list):
                                for a in authors:
                                    aname = a.get("name") if isinstance(a, dict) else str(a)
                                    if aname and aname not in meta["authors"]:
                                        meta["authors"].append(aname.strip())
                            elif isinstance(authors, dict) and authors.get("name"):
                                if authors["name"] not in meta["authors"]:
                                    meta["authors"].append(authors["name"].strip())
                            elif isinstance(authors, str) and authors not in meta["authors"]:
                                meta["authors"].append(authors.strip())

                        pub = si.get("publisher")
                        if pub and not meta["journal"]:
                            pname = pub.get("name") if isinstance(pub, dict) else str(pub)
                            if pname:
                                meta["journal"] = pname.strip()
        except Exception:
            pass

    # 2. Academic Citation Meta Tags (Google Scholar, Dublin Core, Highwire Press)
    for tag in soup.find_all("meta"):
        name = (tag.get("name") or tag.get("property") or "").lower().strip()
        val = (tag.get("content") or "").strip()
        if not val:
            continue

        if name in ("citation_title", "dc.title") and not meta["title"]:
            meta["title"] = val
        elif name in ("citation_author", "dc.creator"):
            if val not in meta["authors"]:
                meta["authors"].append(val)
        elif name in ("citation_publication_date", "citation_date", "dc.date") and not meta["pub_date"]:
            meta["pub_date"] = val[:10]
        elif name in ("citation_journal_title", "citation_conference_title", "dc.publisher") and not meta["journal"]:
            meta["journal"] = val
        elif name in ("citation_doi", "dc.identifier") and ("10." in val) and not meta["doi"]:
            meta["doi"] = val
        elif name in ("citation_abstract", "dc.description") and not meta["abstract"]:
            meta["abstract"] = val
        elif name in ("citation_keywords", "dc.subject"):
            meta["keywords"].extend([k.strip() for k in re.split(r"[,;]", val) if k.strip()])

    # Academic recognition based on DOI, journal tags, or known academic domains
    url_lower = (url or "").lower()
    is_academic_site = any(
        d in url_lower
        for d in (
            "arxiv.org",
            "sciencedirect.com",
            "ieee.org",
            "springer.com",
            "nature.com",
            "acm.org",
            "researchgate.net",
            "ncbi.nlm.nih.gov",
            "biorxiv.org",
            "medrxiv.org",
            "iopscience.iop.org",
            "wiley.com",
            "journal.",
            "ejournal.",
        )
    )
    if meta["journal"] or meta["doi"] or is_academic_site:
        meta["content_type"] = "Jurnal Ilmiah & Penelitian"

    # 3. arXiv specific extraction
    if "arxiv.org" in url_lower:
        meta["content_type"] = "Jurnal Ilmiah (arXiv)"
        arxiv_title = soup.find("h1", class_="title")
        if arxiv_title:
            meta["title"] = arxiv_title.get_text().replace("Title:", "").strip()
        arxiv_authors = soup.find("div", class_="authors")
        if arxiv_authors and not meta["authors"]:
            meta["authors"] = [a.get_text().strip() for a in arxiv_authors.find_all("a")]
        arxiv_abstract = soup.find("blockquote", class_=re.compile(r"abstract", re.I))
        if arxiv_abstract:
            meta["abstract"] = arxiv_abstract.get_text().replace("Abstract:", "").strip()

    # 4. In-page Abstract container search if not in meta
    if not meta["abstract"]:
        abs_el = (
            soup.find(class_=re.compile(r"(\babstract\b|article-abstract|paper-abstract|abstrak|abstract-content)", re.I))
            or soup.find(id=re.compile(r"(\babstract\b|abstrak)", re.I))
        )
        if abs_el:
            clean_abs = abs_el.get_text(separator=" ", strip=True)
            clean_abs = re.sub(r"^(?:abstract|abstrak)\s*:?\s*", "", clean_abs, flags=re.I).strip()
            if len(clean_abs) > 40:
                meta["abstract"] = clean_abs

    # 5. In-page DOI search if not found
    if not meta["doi"]:
        doi_match = re.search(r"\b10\.\d{4,9}/[-._;()/:A-Za-z0-9]+\b", str(soup))
        if doi_match:
            meta["doi"] = doi_match.group(0).rstrip(".")

    # 6. Title Fallbacks (og:title, title tag, h1)
    if not meta["title"]:
        og_title = soup.find("meta", property="og:title")
        if og_title and og_title.get("content"):
            meta["title"] = og_title["content"].strip()
        elif soup.title and soup.title.string:
            meta["title"] = soup.title.string.strip()
        elif soup.h1:
            meta["title"] = soup.h1.get_text().strip()

    # 7. Date Fallbacks
    if not meta["pub_date"]:
        pub_meta = soup.find("meta", property="article:published_time") or soup.find("meta", attrs={"name": re.compile(r"date", re.I)})
        if pub_meta and pub_meta.get("content"):
            meta["pub_date"] = pub_meta["content"].strip()[:10]
        else:
            time_tag = soup.find("time")
            if time_tag:
                dt = time_tag.get("datetime") or time_tag.get_text().strip()
                if dt:
                    meta["pub_date"] = dt[:10]

    # 8. Author Fallbacks
    if not meta["authors"]:
        author_meta = soup.find("meta", attrs={"name": re.compile(r"^author$", re.I)}) or soup.find("meta", property="article:author")
        if author_meta and author_meta.get("content"):
            meta["authors"] = [author_meta["content"].strip()]
        else:
            byline = soup.find(class_=re.compile(r"(byline|author-name|entry-author)", re.I))
            if byline:
                btxt = byline.get_text(strip=True)
                btxt = re.sub(r"^(?:by|oleh|penulis|editor)\s*:?\s*", "", btxt, flags=re.I).strip()
                if btxt and len(btxt) < 60:
                    meta["authors"] = [btxt]

    # Clean title whitespaces
    if meta["title"]:
        meta["title"] = re.sub(r"\s+", " ", meta["title"]).strip()

    return meta


def extract_structured_text_bs4(
    soup: Any,
    max_chars: int = 25000,
    base_url: str = "",
    meta: Optional[Dict[str, Any]] = None,
    collected_links: Optional[list] = None,
) -> str:
    """
    Ekstraksi konten artikel web dengan mempertahankan struktur elemen:
    - Judul & Subjudul (H1-H4 sebagai Markdown Heading ###)
    - Tautan inline presisi [teks](url) tanpa membuang anchor text
    - Daftar poin & nomor (UL/OL sebagai bullet points • atau nomor urut)
    - Tabel data (TABLE sebagai Markdown Table)
    - Blok kode sintaks terformat (PRE/CODE dengan bahasa pendukung)
    - Kotak informasi, kutipan, dan alert (BLOCKQUOTE / info-box / alert)
    - Paragraf bebas noise (menyaring sisipan berita Indonesia)
    """
    unwanted_tags = [
        "script", "style", "nav", "footer", "header", "aside", "noscript",
        "iframe", "form", "svg", "button", "input", "select", "textarea"
    ]
    for tag in soup(unwanted_tags):
        tag.decompose()

    ad_pattern = re.compile(r"(\bads?\b|\badvertisement\b|cookie-banner|popup-banner)", re.I)
    for el in soup.find_all(attrs={"class": ad_pattern}):
        if el.name not in ("body", "main", "article", "html"):
            el.decompose()

    main_el = (
        soup.find("article")
        or soup.find("main")
        or soup.find(attrs={"role": "main"})
        or soup.find(class_=re.compile(r"(article-content|post-content|entry-content|story-body|main-content|content-area|paper-body)", re.I))
        or soup.find(id=re.compile(r"(content|main|article|paper)", re.I))
        or soup.body
        or soup
    )

    is_wikipedia = "wikipedia.org" in (base_url or "").lower()
    blocks = []
    seen_tables = set()
    seen_lists = set()
    seen_pres = set()
    seen_callouts = set()

    # Pre-extract Wikipedia Infobox facts if present
    if is_wikipedia:
        infobox_specs = clean_wikipedia_dom(soup, base_url)
        if infobox_specs:
            blocks.append("### ℹ️ Ringkasan Fakta & Spesifikasi (Infobox Wikipedia)\n" + "\n".join(infobox_specs[:12]))

    for el in main_el.find_all(["h1", "h2", "h3", "h4", "p", "ul", "ol", "table", "pre", "blockquote", "div"]):
        tag = el.name.lower()
        if tag in ("h1", "h2", "h3", "h4"):
            text = format_inline_markdown(el, base_url, collected_links).strip()
            if is_wikipedia:
                text = re.sub(r"\[(?:\d+|catatan \d+|rujukan\?|butuh rujukan|citation needed)\]", "", text).strip()
                text = re.sub(r"\[(?:sunting|edit)\]", "", text).strip()
                # Stop parsing at Wikipedia footer sections
                if text.lower() in ("referensi", "pranala luar", "lihat pula", "catatan kaki", "daftar pustaka", "references", "external links", "see also"):
                    break
            if not text or len(text) < 2:
                continue
            # Skip if heading duplicates page title or is an abstract header
            if meta and meta.get("title") and text.lower() == meta["title"].lower():
                continue
            if re.match(r"^(?:title|abstract|abstrak)\s*:?$", text, re.I):
                continue
            blocks.append(f"\n### {text}\n")

        elif tag == "table":
            if id(el) in seen_tables or el.find_parent("table"):
                continue
            seen_tables.add(id(el))
            tbl_md = format_html_table_to_markdown(el, base_url, collected_links)
            if tbl_md:
                blocks.append(tbl_md)

        elif tag in ("ul", "ol"):
            if id(el) in seen_lists or el.find_parent(["ul", "ol", "table"]):
                continue
            seen_lists.add(id(el))
            items = []
            for idx, li in enumerate(el.find_all("li", recursive=False), 1):
                lit = format_inline_markdown(li, base_url, collected_links).strip()
                if is_wikipedia:
                    lit = re.sub(r"\[(?:\d+|catatan \d+|rujukan\?|butuh rujukan|citation needed)\]", "", lit)
                    lit = re.sub(r"\[(?:sunting|edit)\]", "", lit).strip()
                if lit:
                    if tag == "ol":
                        items.append(f"{idx}. {lit}")
                    else:
                        items.append(f"• {lit}")
            if items:
                blocks.append("\n" + "\n".join(items) + "\n")

        elif tag == "pre":
            if id(el) in seen_pres or el.find_parent("pre"):
                continue
            seen_pres.add(id(el))
            if meta is not None:
                meta["has_code"] = True
            code_el = el.find("code")
            code_raw = (code_el or el).get_text()
            cls = (code_el or el).get("class", [])
            lang = ""
            for c in cls:
                if c.startswith(("language-", "lang-")):
                    lang = c.split("-", 1)[-1]
                    break
            blocks.append(f"\n```{lang}\n{code_raw.strip()}\n```\n")

        elif tag == "blockquote" or (tag == "div" and any(c in (el.get("class") or []) for c in ("callout", "info-box", "alert", "highlight", "note", "notice", "quote"))):
            if id(el) in seen_callouts or el.find_parent(["blockquote", "table", "pre"]):
                continue
            seen_callouts.add(id(el))
            # In arXiv, abstract is inside blockquote.abstract which is already extracted in metadata
            if "arxiv.org" in (base_url or "").lower() and "abstract" in (el.get("class") or []):
                continue
            btext = format_inline_markdown(el, base_url, collected_links).strip()
            if btext and len(btext) > 15:
                classes = el.get("class") or []
                if any(c in classes for c in ("alert", "warning", "danger")):
                    icon = "⚠️ **Perhatian**:"
                elif any(c in classes for c in ("quote", "blockquote")):
                    icon = "💬 **Kutipan**:"
                else:
                    icon = "💡 **Informasi**:"
                lines = btext.splitlines()
                quoted = "\n".join([f"> {icon} {line}" if i == 0 else f"> {line}" for i, line in enumerate(lines) if line.strip()])
                blocks.append(f"\n{quoted}\n")

        elif tag == "p":
            if el.find_parent(["table", "ul", "ol", "blockquote", "pre"]):
                continue
            parent_classes = el.parent.get("class") or [] if el.parent else []
            if any(c in parent_classes for c in ("callout", "info-box", "alert", "highlight", "note", "notice", "quote")):
                continue
            # Skip author byline if already recorded in metadata
            p_classes = el.get("class") or []
            if any(c in p_classes for c in ("byline", "author", "author-name")):
                continue
            pt = format_inline_markdown(el, base_url, collected_links).strip()
            if is_wikipedia:
                pt = re.sub(r"\[(?:\d+|catatan \d+|rujukan\?|butuh rujukan|citation needed)\]", "", pt)
                pt = re.sub(r"\[(?:sunting|edit)\]", "", pt).strip()
            if pt and len(pt) > 10:
                blocks.append(pt)

    if blocks:
        text = "\n\n".join(blocks)
    else:
        text = main_el.get_text(separator="\n", strip=True)
        lines = [line.strip() for line in text.split("\n") if line.strip()]
        text = "\n".join(lines)

    text = clean_indonesian_news_noise(text)
    text = re.sub(r"\n{3,}", "\n\n", text).strip()

    if meta is not None and meta.get("has_code") and meta.get("content_type") == "Artikel Web":
        meta["content_type"] = "Dokumentasi Teknis & Panduan"

    return text[:max_chars]


def _extract_page_data_bs4(html: str, max_length: int, url: str = "") -> Dict[str, Any]:
    """
    Ekstrak data halaman web komprehensif menggunakan BeautifulSoup:
    - Metadata akademik (Google Scholar, Dublin Core, JSON-LD, arXiv, DOI, Abstrak).
    - Konten terstruktur (Markdown Headings, Tables, Lists, Code Blocks, Callouts).
    - Format Wikipedia bersih bebas rujukan [1][2] dengan Infobox fakta.
    - Kuis pemahaman & flashcards 3 pertanyaan otomatis.
    - Tautan inline presisi [teks](url) dan daftar referensi terkait di bagian akhir.
    """
    soup = BeautifulSoup(html, "html.parser")

    # 1. Extract Academic & Article Metadata
    meta = extract_academic_and_article_metadata(soup, url)

    # 2. Extract Description & Keywords
    description = meta.get("abstract", "")
    if not description:
        og_desc = soup.find("meta", property="og:description")
        if og_desc and og_desc.get("content"):
            description = og_desc["content"].strip()
        else:
            meta_desc = soup.find("meta", attrs={"name": re.compile(r"^description$", re.I)})
            if meta_desc and meta_desc.get("content"):
                description = meta_desc["content"].strip()

    keywords = ", ".join(meta.get("keywords", []))
    if not keywords:
        meta_kw = soup.find("meta", attrs={"name": re.compile(r"^keywords$", re.I)})
        if meta_kw and meta_kw.get("content"):
            keywords = meta_kw["content"].strip()

    # 3. Extract Main Body Content with structured markdown
    collected_links: list = []
    body_text = extract_structured_text_bs4(
        soup,
        max_chars=max_length,
        base_url=url,
        meta=meta,
        collected_links=collected_links,
    )

    body_word_count = len(body_text.split()) if body_text else 0
    if meta.get("abstract"):
        body_word_count += len(meta["abstract"].split())

    # If body content is too short / empty (e.g. error/captcha page with < 8 words and no abstract)
    if body_word_count < 8 and not meta.get("abstract"):
        return {
            "title": meta["title"] or "Dokumen Web",
            "description": description,
            "keywords": keywords,
            "content": body_text,
            "word_count": body_word_count,
            "is_truncated": False,
            "source_type": "web_article",
            "content_type": meta["content_type"],
            "authors": meta.get("authors", []),
            "journal": meta.get("journal", ""),
            "pub_date": meta.get("pub_date", ""),
            "doi": meta.get("doi", ""),
            "abstract": meta.get("abstract", ""),
            "collected_links": [],
            "quiz": [],
        }

    # 4. Construct Executive Document Structure
    title = meta["title"] or "Dokumen Web"

    header_lines = [f"# {title}\n"]
    header_lines.append(f"> 📚 **Tipe Konten**: {meta['content_type']}")
    if meta.get("authors"):
        header_lines.append(f"> 👤 **Penulis / Kontributor**: {', '.join(meta['authors'])}")
    if meta.get("journal"):
        header_lines.append(f"> 🏛️ **Penerbit / Jurnal**: {meta['journal']}")
    if meta.get("pub_date"):
        header_lines.append(f"> 🗓️ **Waktu Publikasi**: {meta['pub_date']}")
    if url:
        header_lines.append(f"> 🌐 **Sumber URL**: {url}")
    if meta.get("doi"):
        doi_val = meta["doi"]
        doi_url = doi_val if doi_val.startswith("http") else f"https://doi.org/{doi_val}"
        header_lines.append(f"> 🆔 **DOI**: [{doi_val}]({doi_url})")

    doc_parts = ["\n".join(header_lines)]
    doc_parts.append("\n---\n")

    # Abstract Section (if academic or executive summary present)
    if meta.get("abstract"):
        doc_parts.append("### 📑 Abstrak / Ringkasan Eksekutif\n")
        abs_lines = [f"> {line}" for line in meta["abstract"].splitlines() if line.strip()]
        doc_parts.append("\n".join(abs_lines))
        doc_parts.append("\n\n---\n")

    # Main Body Section
    doc_parts.append("### 📖 Isi Dokumen / Artikel\n")
    doc_parts.append(body_text if body_text else "(Tidak ada teks paragraf tambahan)")

    # Key References Section
    if collected_links:
        doc_parts.append("\n\n---\n")
        doc_parts.append("### 🔗 Referensi & Tautan Penting Terkait\n")
        ref_lines = [f"• [{link['text']}]({link['url']})" for link in collected_links[:15]]
        doc_parts.append("\n".join(ref_lines))

    # 5. Generate Comprehension Quiz / Flashcards
    quiz_items = generate_quiz_from_content(body_text, title=title, num_questions=3)
    if quiz_items:
        quiz_md = format_quiz_as_markdown(quiz_items)
        doc_parts.append(quiz_md)

    full_document = "\n\n".join(doc_parts).strip()
    full_document = re.sub(r"\n{3,}", "\n\n", full_document)

    is_truncated = False
    if len(full_document) >= max_length:
        full_document = full_document[:max_length] + "\n\n[...Konten dipotong untuk batas memori...]"
        is_truncated = True

    return {
        "title": title,
        "description": description,
        "keywords": keywords,
        "content": full_document,
        "word_count": body_word_count,
        "is_truncated": is_truncated,
        "source_type": "web_article",
        "content_type": meta["content_type"],
        "authors": meta.get("authors", []),
        "journal": meta.get("journal", ""),
        "pub_date": meta.get("pub_date", ""),
        "doi": meta.get("doi", ""),
        "abstract": meta.get("abstract", ""),
        "collected_links": collected_links,
        "quiz": quiz_items,
    }


def _extract_page_data_regex(html: str, max_length: int, url: str = "") -> Dict[str, Any]:
    """Fallback text extractor if BeautifulSoup is not installed."""
    title_match = re.search(r"<title[^>]*>(.*?)</title>", html, re.IGNORECASE | re.DOTALL)
    title = title_match.group(1).strip() if title_match else ""
    if not title:
        h1_match = re.search(r"<h1[^>]*>(.*?)</h1>", html, re.IGNORECASE | re.DOTALL)
        title = h1_match.group(1).strip() if h1_match else ""

    cleaned = re.sub(r"<!--.*?-->", "", html, flags=re.DOTALL)
    cleaned = re.sub(r"<(script|style|nav|footer|header|aside)[^>]*>.*?</\1>", "", cleaned, flags=re.DOTALL | re.IGNORECASE)
    cleaned = re.sub(r"<[^>]+>", " ", cleaned)
    cleaned = re.sub(r"\s+", " ", cleaned).strip()
    cleaned = clean_indonesian_news_noise(cleaned)

    is_truncated = False
    if len(cleaned) > max_length:
        cleaned = cleaned[:max_length] + "\n\n[...Konten dipotong...]"
        is_truncated = True

    return {
        "title": title,
        "description": "",
        "keywords": "",
        "content": cleaned,
        "is_truncated": is_truncated,
        "source_type": "web_article",
        "content_type": "Artikel Web",
        "authors": [],
        "journal": "",
        "pub_date": "",
        "doi": "",
        "abstract": "",
        "collected_links": [],
    }


# ── 4. Fallback: Jina AI Reader (r.jina.ai) ───────────────────────────────────

def _parse_jina_markdown_response(raw_text: str, original_url: str, max_chars: int) -> Optional[Dict[str, Any]]:
    """Parse output dari r.jina.ai menjadi format standar scraper."""
    if not raw_text or len(raw_text.strip()) < 40:
        return None

    title = ""
    content_lines = []
    lines = raw_text.splitlines()

    in_content = False
    for line in lines:
        if not in_content:
            if line.startswith("Title:"):
                title = line[6:].strip()
                continue
            if line.startswith("Markdown Content:"):
                in_content = True
                continue
            # Some Jina outputs don't have Markdown Content marker
            if line.startswith("# ") or (line and not line.startswith("URL Source:") and not line.startswith("Published Time:")):
                in_content = True
        if in_content:
            content_lines.append(line)

    body = "\n".join(content_lines).strip()
    if not body:
        body = raw_text.strip()

    body = clean_indonesian_news_noise(body)

    if not title:
        parsed = urllib.parse.urlparse(original_url)
        title = f"Artikel: {parsed.hostname or 'Web'}"

    is_truncated = False
    if len(body) > max_chars:
        body = body[:max_chars] + "\n\n[...Konten dipotong untuk batas memori...]"
        is_truncated = True

    word_count = len(body.split())
    if word_count < 15:
        return None

    return {
        "success": True,
        "url": original_url,
        "hostname": urllib.parse.urlparse(original_url).hostname or "",
        "title": title[:160],
        "description": f"Artikel diekstrak via Reader Engine ({word_count} kata)",
        "keywords": f"web, reader, {urllib.parse.urlparse(original_url).hostname or ''}",
        "content": body,
        "word_count": word_count,
        "size_bytes": len(body.encode("utf-8")),
        "is_truncated": is_truncated,
        "source_engine": "jina_reader",
    }


