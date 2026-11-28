"""Direct academic paper search providers."""

import json
import logging
import re
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from typing import Any, Dict, List

from xiaozhi.services.research_audit import audited_call

logger = logging.getLogger("xiaozhi.scraper")

try:
    import requests
    HAS_REQUESTS = True
except ImportError:
    HAS_REQUESTS = False


def search_arxiv_papers(query: str, max_results: int = 5) -> List[Dict[str, Any]]:
    """
    Cari jurnal ilmiah gratis di arXiv API berdasarkan kata kunci.
    Mengembalikan daftar paper dengan judul, penulis, tahun, abstrak, dan link PDF open-access.
    """
    clean_q = re.sub(r"[^\w\s-]", " ", query).strip()
    if not clean_q:
        return []

    url = f"https://export.arxiv.org/api/query?search_query=all:{urllib.parse.quote_plus(clean_q)}&start=0&max_results={max_results}"
    results: List[Dict[str, Any]] = []

    try:
        req = urllib.request.Request(
            url,
            headers={"User-Agent": "XiaoZhi-Academic/1.0 (academic-research@xiaozhiscig.biz.id)"}
        )
        with audited_call("cari_arxiv", url, urllib.request.urlopen, req, timeout=7) as resp:
            xml_data = resp.read()

        root = ET.fromstring(xml_data)
        atom_ns = "{http://www.w3.org/2005/Atom}"
        arxiv_ns = "{http://arxiv.org/schemas/atom}"

        for entry in root.findall(f"{atom_ns}entry"):
            title_el = entry.find(f"{atom_ns}title")
            title = re.sub(r"\s+", " ", title_el.text or "").strip() if title_el is not None else ""
            if not title:
                continue

            summary_el = entry.find(f"{atom_ns}summary")
            abstract = re.sub(r"\s+", " ", summary_el.text or "").strip() if summary_el is not None else ""

            pub_el = entry.find(f"{atom_ns}published")
            year = pub_el.text[:4] if pub_el is not None and pub_el.text else ""

            id_el = entry.find(f"{atom_ns}id")
            entry_id = (id_el.text or "").strip() if id_el is not None else ""

            authors = []
            for a in entry.findall(f"{atom_ns}author"):
                name_el = a.find(f"{atom_ns}name")
                if name_el is not None and name_el.text:
                    authors.append(name_el.text.strip())

            pdf_url = ""
            for link in entry.findall(f"{atom_ns}link"):
                if link.get("title") == "pdf" or link.get("type") == "application/pdf":
                    pdf_url = link.get("href", "")
                    break
            if not pdf_url and entry_id:
                pdf_url = entry_id.replace("/abs/", "/pdf/") + ".pdf"

            doi_el = entry.find(f"{arxiv_ns}doi")
            doi = (doi_el.text or "").strip() if doi_el is not None else ""

            results.append({
                "title": title,
                "authors": authors,
                "year": year,
                "citations": "Tersedia di arXiv (Open Access)",
                "citation_count": 0,
                "abstract": abstract,
                "doi": doi,
                "pdf_url": pdf_url,
                "url": entry_id or pdf_url,
                "source": "arXiv",
            })
    except urllib.error.HTTPError as he:
        if he.code == 429:
            logger.warning("arXiv rate limit (429) encountered for '%s', skipping arXiv gracefully", query)
        else:
            logger.warning("HTTP error %s searching arXiv for '%s': %s", he.code, query, he)
    except Exception as e:
        logger.warning("Error searching arXiv for '%s': %s", query, e)

    return results


def search_semantic_scholar_papers(query: str, max_results: int = 5) -> List[Dict[str, Any]]:
    """
    Cari paper ilmiah di Semantic Scholar Graph API.
    Menyajikan citation count, abstrak komprehensif, dan link PDF open-access jika ada.
    """
    clean_q = re.sub(r"[^\w\s-]", " ", query).strip()
    if not clean_q:
        return []

    url = (
        f"https://api.semanticscholar.org/graph/v1/paper/search?"
        f"query={urllib.parse.quote_plus(clean_q)}&limit={max_results}"
        f"&fields=title,authors,year,citationCount,abstract,openAccessPdf,url,externalIds"
    )
    results: List[Dict[str, Any]] = []

    try:
        headers = {
            "User-Agent": "XiaoZhi-Scholar/1.0 (academic-research@xiaozhiscig.biz.id)",
            "Accept": "application/json",
        }
        if HAS_REQUESTS:
            resp = audited_call("cari_semantic_scholar", url, requests.get, url, headers=headers, timeout=6)
            if resp.status_code == 200:
                data = resp.json().get("data", [])
            else:
                data = []
        else:
            req = urllib.request.Request(url, headers=headers)
            with audited_call("cari_semantic_scholar", url, urllib.request.urlopen, req, timeout=6) as response:
                data = json.loads(response.read().decode("utf-8")).get("data", [])

        for item in data:
            title = (item.get("title") or "").strip()
            if not title:
                continue

            authors = [a.get("name", "").strip() for a in item.get("authors", []) if a.get("name")]
            year = str(item.get("year") or "")
            citations = item.get("citationCount") or 0
            abstract = (item.get("abstract") or "").strip()
            oa_pdf = item.get("openAccessPdf") or {}
            pdf_url = oa_pdf.get("url") or ""
            paper_url = item.get("url") or ""
            ext_ids = item.get("externalIds") or {}
            doi = ext_ids.get("DOI") or ""

            results.append({
                "title": title,
                "authors": authors,
                "year": year,
                "citations": f"{citations} Sitasi",
                "citation_count": citations,
                "abstract": abstract,
                "doi": doi,
                "pdf_url": pdf_url,
                "url": paper_url or (f"https://doi.org/{doi}" if doi else ""),
                "source": "Semantic Scholar",
            })
    except Exception as e:
        logger.warning("Semantic Scholar search notice for '%s': %s", query, e)

    return results


def search_crossref_papers(query: str, max_results: int = 5) -> List[Dict[str, Any]]:
    """
    Cari jurnal ilmiah terindeks di CrossRef REST API (metadata resmi jutaan penerbit dunia).
    Gratis tanpa API key, tahan banting dengan citation count resmi.
    """
    clean_q = re.sub(r"[^\w\s-]", " ", query).strip()
    if not clean_q:
        return []

    url = f"https://api.crossref.org/works?query={urllib.parse.quote_plus(clean_q)}&rows={max_results}"
    results: List[Dict[str, Any]] = []

    try:
        headers = {
            "User-Agent": "XiaoZhiScraper/1.0 (mailto:admin@xiaozhiscig.biz.id)",
            "Accept": "application/json",
        }
        if HAS_REQUESTS:
            resp = audited_call("cari_crossref", url, requests.get, url, headers=headers, timeout=6)
            if resp.status_code == 200:
                items = resp.json().get("message", {}).get("items", [])
            else:
                items = []
        else:
            req = urllib.request.Request(url, headers=headers)
            with audited_call("cari_crossref", url, urllib.request.urlopen, req, timeout=6) as response:
                items = json.loads(response.read().decode("utf-8")).get("message", {}).get("items", [])

        for it in items:
            titles = it.get("title", [])
            title = titles[0].strip() if titles else ""
            if not title:
                continue

            authors = []
            for a in it.get("author", []):
                name = f"{a.get('given', '')} {a.get('family', '')}".strip()
                if name:
                    authors.append(name)

            issued = it.get("issued", {}).get("date-parts", [[]])
            year = str(issued[0][0]) if issued and issued[0] else ""

            citations = it.get("is-referenced-by-count", 0)
            doi = it.get("DOI", "")
            doi_url = it.get("URL", f"https://doi.org/{doi}" if doi else "")

            # Open Access link extraction
            pdf_url = ""
            for l in it.get("link", []):
                if "application/pdf" in l.get("content-type", "").lower():
                    pdf_url = l.get("URL", "")
                    break

            abstract = it.get("abstract", "")
            if abstract:
                abstract = re.sub(r"<[^>]+>", " ", abstract).strip()
                abstract = re.sub(r"\s+", " ", abstract)

            results.append({
                "title": title,
                "authors": authors,
                "year": year,
                "citations": f"{citations} Sitasi",
                "citation_count": citations,
                "abstract": abstract,
                "doi": doi,
                "pdf_url": pdf_url,
                "url": doi_url,
                "source": "CrossRef / Jurnal Resmi",
            })
    except Exception as e:
        logger.warning("CrossRef search notice for '%s': %s", query, e)

    return results


