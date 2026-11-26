import json
import unittest
from unittest.mock import MagicMock, patch

from xiaozhi.services.scraper_service import (
    fetch_academic_papers_via_gateway,
    fetch_document_via_gateway,
    search_academic_papers_unified,
    _read_research_source,
)


class TestGatewayScraperIntegration(unittest.TestCase):
    def test_fetch_academic_papers_via_gateway_success(self):
        mock_response_data = {
            "success": True,
            "request_id": "res-test-12345",
            "query": "artificial intelligence",
            "total_found": 2,
            "latency_ms": 250,
            "papers": [
                {
                    "title": "Autonomous Systems with AI",
                    "authors": ["Dr. Smith", "Dr. Jane"],
                    "year": 2024,
                    "source": "CrossRef",
                    "citation_count": 15,
                    "url": "https://doi.org/10.1000/ai",
                    "pdf_url": "https://doi.org/10.1000/ai.pdf",
                    "abstract": "A breakthrough study on autonomous AI systems.",
                }
            ],
            "web_sources": [],
        }

        mock_resp = MagicMock()
        mock_resp.status = 200
        mock_resp.read.return_value = json.dumps(mock_response_data).encode("utf-8")
        mock_resp.__enter__.return_value = mock_resp
        mock_resp.__exit__.return_value = None

        with patch("urllib.request.urlopen", return_value=mock_resp):
            res = fetch_academic_papers_via_gateway("artificial intelligence", max_results=3, request_id="res-test-12345")

        self.assertIsNotNone(res)
        self.assertTrue(res["success"])
        self.assertEqual(res["request_id"], "res-test-12345")
        self.assertTrue(res["gateway_handled"])
        self.assertEqual(len(res["papers"]), 1)
        self.assertEqual(res["papers"][0]["citations"], 15)

    def test_search_academic_papers_unified_with_gateway_priority(self):
        mock_response_data = {
            "success": True,
            "request_id": "res-gw-abc",
            "query": "quantum computing",
            "total_found": 1,
            "latency_ms": 150,
            "papers": [
                {
                    "title": "Quantum Error Correction",
                    "authors": ["Alice Quantum"],
                    "year": 2025,
                    "source": "arXiv",
                    "citation_count": 5,
                    "url": "https://arxiv.org/abs/2501.0001",
                    "pdf_url": "https://arxiv.org/pdf/2501.0001.pdf",
                    "abstract": "Novel techniques for topological quantum codes.",
                }
            ],
            "web_sources": [],
        }

        mock_resp = MagicMock()
        mock_resp.status = 200
        mock_resp.read.return_value = json.dumps(mock_response_data).encode("utf-8")
        mock_resp.__enter__.return_value = mock_resp
        mock_resp.__exit__.return_value = None

        with patch("urllib.request.urlopen", return_value=mock_resp):
            res = search_academic_papers_unified("quantum computing", max_results=2, request_id="res-gw-abc")

        self.assertTrue(res["success"])
        self.assertTrue(res.get("gateway_handled"))
        self.assertEqual(res["request_id"], "res-gw-abc")
        self.assertIn("Hasil Pencarian Jurnal & Paper Ilmiah", res["summary_markdown"])
        self.assertIn("Quantum Error Correction", res["summary_markdown"])

    def test_search_academic_papers_unified_with_multisource_and_fallback_notice(self):
        mock_response_data = {
            "success": True,
            "request_id": "res-gw-multi",
            "query": "biomedical deep learning",
            "total_found": 3,
            "latency_ms": 320,
            "fallback_used": True,
            "papers": [
                {
                    "title": "Deep Learning in Genomic Medicine",
                    "authors": ["Dr. Watson"],
                    "year": 2025,
                    "source": "PubMed",
                    "journal": "The Lancet",
                    "citation_count": 30,
                    "url": "https://pubmed.ncbi.nlm.nih.gov/12345/",
                    "pdf_url": "https://ncbi.nlm.nih.gov/pmc/articles/PMC12345/pdf/",
                    "abstract": "Revolutionary AI applications in genomics.",
                },
                {
                    "title": "Open Access Agro-Informatics",
                    "authors": ["Dr. Agro"],
                    "year": 2024,
                    "source": "DOAJ",
                    "journal": "Journal of Open Science",
                    "citation_count": 12,
                    "url": "https://doi.org/10.1234/agro",
                    "pdf_url": "https://journal.org/agro.pdf",
                    "abstract": "Machine learning for sustainable agriculture.",
                },
                {
                    "title": "Global Science Citation Graph",
                    "authors": ["Alex Scientist"],
                    "year": 2024,
                    "source": "OpenAlex",
                    "citation_count": 95,
                    "url": "https://openalex.org/W999",
                    "pdf_url": "https://nature.com/article.pdf",
                    "abstract": "A massive citation network across open access literature.",
                }
            ],
            "web_sources": [],
        }

        mock_resp = MagicMock()
        mock_resp.status = 200
        mock_resp.read.return_value = json.dumps(mock_response_data).encode("utf-8")
        mock_resp.__enter__.return_value = mock_resp
        mock_resp.__exit__.return_value = None

        with patch("urllib.request.urlopen", return_value=mock_resp):
            res = search_academic_papers_unified("biomedical deep learning", max_results=3, request_id="res-gw-multi")

        self.assertTrue(res["success"])
        self.assertEqual(len(res["papers"]), 3)
        self.assertIn("PubMed", res["summary_markdown"])
        self.assertIn("DOAJ", res["summary_markdown"])
        self.assertIn("OpenAlex", res["summary_markdown"])
        self.assertIn("The Lancet", res["summary_markdown"])
        self.assertIn("perluasan intent cerdas (fallback)", res["summary_markdown"])

    def test_search_academic_papers_unified_fallback_when_gateway_offline(self):
        # When Go Gateway is offline, urllib.request raises exception
        with patch("urllib.request.urlopen", side_effect=OSError("Connection refused")), \
             patch("xiaozhi.services.scraper_service.search_crossref_papers", return_value=[
                 {
                     "title": "Local Fallback Paper",
                     "authors": ["Local Author"],
                     "year": 2023,
                     "source": "CrossRef",
                     "citation_count": 2,
                     "citations": 2,
                     "url": "https://example.com/paper",
                     "pdf_url": "https://example.com/paper.pdf",
                     "abstract": "Fallback paper abstract.",
                 }
             ]), \
             patch("xiaozhi.services.scraper_service.search_arxiv_papers", return_value=[]):

            res = search_academic_papers_unified("fallback test", max_results=1, request_id="res-fallback-test")

        self.assertTrue(res["success"])
        self.assertFalse(res.get("gateway_handled", False))
        self.assertEqual(res["request_id"], "res-fallback-test")
        self.assertEqual(len(res["papers"]), 1)
        self.assertEqual(res["papers"][0]["title"], "Local Fallback Paper")

    def test_fetch_document_via_gateway_stream_success(self):
        mock_doc_data = {
            "success": True,
            "request_id": "doc-test-99",
            "url": "https://example.com/paper.pdf",
            "bytes_read": 10240,
            "truncated": False,
            "content": "Ini teks bersih hasil streaming dari Go Gateway.",
        }

        mock_resp = MagicMock()
        mock_resp.status = 200
        mock_resp.read.return_value = json.dumps(mock_doc_data).encode("utf-8")
        mock_resp.__enter__.return_value = mock_resp
        mock_resp.__exit__.return_value = None

        with patch("urllib.request.urlopen", return_value=mock_resp):
            doc = fetch_document_via_gateway("https://example.com/paper.pdf", request_id="doc-test-99")

        self.assertIsNotNone(doc)
        self.assertTrue(doc["success"])
        self.assertEqual(doc["request_id"], "doc-test-99")
        self.assertEqual(doc["content"], "Ini teks bersih hasil streaming dari Go Gateway.")

    def test_fetch_live_info_via_gateway_success(self):
        from xiaozhi.services.scraper_service import fetch_live_info_via_gateway

        mock_live_data = {
            "success": True,
            "request_id": "live-test-88",
            "query": "cuaca Jakarta",
            "news": [
                {
                    "title": "Prakiraan Cuaca Hari Ini",
                    "snippet": "BMKG merilis informasi cuaca terkini.",
                    "url": "https://news.com/cuaca",
                    "source": "BMKG News",
                    "pub_date": "Thu, 26 Nov 2026"
                }
            ],
            "weather": {
                "success": True,
                "city": "Jakarta",
                "country": "Indonesia",
                "temperature": 29.5,
                "windspeed": 5.2,
                "weather_desc": "Cerah Berawan",
                "is_day": True
            }
        }

        mock_resp = MagicMock()
        mock_resp.status = 200
        mock_resp.read.return_value = json.dumps(mock_live_data).encode("utf-8")
        mock_resp.__enter__.return_value = mock_resp
        mock_resp.__exit__.return_value = None

        with patch("urllib.request.urlopen", return_value=mock_resp):
            info = fetch_live_info_via_gateway("cuaca Jakarta", request_id="live-test-88", city="Jakarta")

        self.assertIsNotNone(info)
        self.assertTrue(info["success"])
        self.assertEqual(info["request_id"], "live-test-88")
        self.assertEqual(len(info["news"]), 1)
        self.assertEqual(info["weather"]["temperature"], 29.5)
        self.assertEqual(info["weather"]["weather_desc"], "Cerah Berawan")


if __name__ == "__main__":
    unittest.main()
