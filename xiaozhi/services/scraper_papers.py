"""Merge academic paper results from gateway and local providers."""

import logging
import re
import uuid
from typing import Any, Dict, List, Optional

from xiaozhi.services.scraper_academic import (
    search_arxiv_papers,
    search_semantic_scholar_papers,
    search_crossref_papers,
)
from xiaozhi.services.scraper_gateway import fetch_academic_papers_via_gateway

logger = logging.getLogger("xiaozhi.scraper")


def search_academic_papers_unified(query: str, max_results: int = 5, request_id: Optional[str] = None) -> Dict[str, Any]:
    """
    Integrasi gabungan arXiv, Semantic Scholar, dan CrossRef:
    - Melakukan pencarian paralel/bertingkat ke 3 database jurnal bereputasi tinggi.
    - Menghapus duplikasi judul.
    - Mengurutkan berdasarkan relevansi dan jumlah sitasi.
    - Menyusun format Markdown presentasi yang siap dibaca user atau XiaoZhi.
    - Prioritas 1: Eksekusi berkecepatan tinggi via Go Gateway (Goroutines paralel < 1 MB RAM)
    - Prioritas 2 (Fallback): Fallback mulus ke scraper lokal Python jika Go Gateway offline
    """
    req_id = request_id or f"res-{uuid.uuid4().hex[:12]}"

    # 1. Coba delegasikan ke Go Gateway terlebih dahulu
    gw_result = fetch_academic_papers_via_gateway(query, max_results=max_results, request_id=req_id)
    if gw_result and gw_result.get("papers"):
        selected_papers = gw_result["papers"][:max_results]
        md_lines = [f"## 📚 Hasil Pencarian Jurnal & Paper Ilmiah: '{query}'\n"]
        for idx, p in enumerate(selected_papers, 1):
            md_lines.append(f"### {idx}. {p['title']}")
            if p.get("authors"):
                md_lines.append(f"- 👤 **Penulis**: {', '.join(p['authors'][:4])}")
            year_str = p.get('year') or 'N/A'
            source_str = p.get('source') or 'Akademik'
            citations = p.get('citations', p.get('citation_count', 0))
            md_lines.append(f"- 🗓️ **Tahun**: {year_str} | 🏛️ **Database**: {source_str} | 📊 **Sitasi**: {citations}")
            if p.get("journal"):
                md_lines.append(f"- 📖 **Jurnal / Prosiding**: {p['journal']}")
            if p.get("pdf_url"):
                md_lines.append(f"- 📥 **Akses PDF**: [Unduh / Buka PDF Full-Text]({p['pdf_url']})")
            if p.get("url"):
                link_text = p.get('doi') or p['url']
                md_lines.append(f"- 🔗 **Tautan Paper**: [{link_text}]({p['url']})")
            if p.get("abstract"):
                clean_abs = p["abstract"][:400] + ("..." if len(p["abstract"]) > 400 else "")
                md_lines.append(f"- 📑 **Intisari Abstrak**:\n  > {clean_abs}")
            md_lines.append("")

        if gw_result.get("fallback_used"):
            md_lines.append("> 💡 *Catatan: Sistem menerapkan perluasan intent cerdas (fallback) untuk memastikan literatur relevan tetap ditemukan.*")

        return {
            "success": True,
            "request_id": req_id,
            "query": query,
            "total_found": len(selected_papers),
            "papers": selected_papers,
            "summary_markdown": "\n".join(md_lines).strip(),
            "gateway_handled": True,
            "latency_ms": gw_result.get("latency_ms", 0),
        }

    # 2. Fallback ke Scraper Lokal Python jika Gateway offline
    papers: List[Dict[str, Any]] = []
    seen_titles = set()

    # 1. Search CrossRef FIRST (stabil, metadata resmi penerbit global, kebal rate limit 429)
    try:
        cr_list = search_crossref_papers(query, max_results=max_results)
        for p in cr_list:
            norm = re.sub(r"[^a-z0-9]", "", p["title"].lower())
            if norm and norm not in seen_titles:
                seen_titles.add(norm)
                papers.append(p)
    except Exception as e:
        logger.warning("CrossRef primary search notice for '%s': %s", query, e)

    # 2. Search arXiv via HTTPS (preprint & open-access)
    try:
        arxiv_list = search_arxiv_papers(query, max_results=max_results)
        for p in arxiv_list:
            norm = re.sub(r"[^a-z0-9]", "", p["title"].lower())
            if norm and norm not in seen_titles:
                seen_titles.add(norm)
                papers.append(p)
    except Exception as e:
        logger.warning("arXiv secondary search notice for '%s': %s", query, e)

    # 3. Search Semantic Scholar jika masih butuh sumber tambahan
    if len(papers) < max_results:
        try:
            ss_list = search_semantic_scholar_papers(query, max_results=max_results)
            for p in ss_list:
                norm = re.sub(r"[^a-z0-9]", "", p["title"].lower())
                if norm and norm not in seen_titles:
                    seen_titles.add(norm)
                    papers.append(p)
        except Exception as e:
            logger.warning("Semantic Scholar search notice for '%s': %s", query, e)

    # Urutkan berdasarkan ada tidaknya PDF open-access & sitasi
    papers.sort(key=lambda x: (bool(x.get("pdf_url")), x.get("citation_count", 0)), reverse=True)
    selected_papers = papers[:max_results]

    if not selected_papers:
        return {
            "success": False,
            "request_id": req_id,
            "query": query,
            "total_found": 0,
            "papers": [],
            "gateway_handled": False,
            "message": f"Tidak ditemukan paper atau jurnal akademis untuk kata kunci '{query}'.",
        }

    # Format Markdown rapi untuk konsumsi user & AI
    md_lines = [f"## 📚 Hasil Pencarian Jurnal & Paper Ilmiah: '{query}'\n"]
    for idx, p in enumerate(selected_papers, 1):
        md_lines.append(f"### {idx}. {p['title']}")
        if p.get("authors"):
            md_lines.append(f"- 👤 **Penulis**: {', '.join(p['authors'][:4])}")
        md_lines.append(f"- 🗓️ **Tahun**: {p.get('year') or 'N/A'} | 🏛️ **Database**: {p.get('source')} | 📊 **Sitasi**: {p.get('citations')}")
        if p.get("pdf_url"):
            md_lines.append(f"- 📥 **Akses PDF**: [Unduh / Buka PDF Full-Text]({p['pdf_url']})")
        if p.get("url"):
            md_lines.append(f"- 🔗 **Tautan Paper**: [{p.get('doi') or p['url']}]({p['url']})")
        if p.get("abstract"):
            clean_abs = p["abstract"][:400] + ("..." if len(p["abstract"]) > 400 else "")
            md_lines.append(f"- 📑 **Intisari Abstrak**:\n  > {clean_abs}")
        md_lines.append("")

    return {
        "success": True,
        "request_id": req_id,
        "query": query,
        "total_found": len(selected_papers),
        "papers": selected_papers,
        "gateway_handled": False,
        "summary_markdown": "\n".join(md_lines).strip(),
    }
