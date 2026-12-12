import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock

import requests

import scrape_scholar


def _make_response(status_code: int, payload=None, text: str = "") -> MagicMock:
    resp = MagicMock(spec=requests.Response)
    resp.status_code = status_code
    resp.ok = 200 <= status_code < 300
    if payload is not None:
        resp.json.return_value = payload
        resp.text = json.dumps(payload)
    else:
        resp.json.side_effect = ValueError("No JSON")
        resp.text = text
    return resp


class ScrapeScholarTests(unittest.TestCase):
    def test_paginates_beyond_100_and_parses_verbatim_serpapi_fields(self) -> None:
        # Page 1 modeled directly on verbatim SerpApi google_scholar_author response
        page1_articles = [
            {
                "title": f"Paper {idx}",
                "link": f"https://scholar.google.com/citations?view_op=view_citation&hl=en&user=hW23VKIAAAAJ&citation_for_view=hW23VKIAAAAJ:p{idx:03d}",
                "citation_id": f"hW23VKIAAAAJ:p{idx:03d}",
                "authors": "Y Zang, Coauthor",
                "publication": "CVPR, 2025",
                "cited_by": {"value": 200 - idx, "link": "https://scholar.google.com/scholar?oi=bibs"},
                "year": "2025",
            }
            for idx in range(100)
        ]
        page1 = {
            "search_metadata": {"status": "Success"},
            "author": {
                "name": "Yuhang Zang",
                "affiliations": "Shanghai AI Laboratory",
                "email": "Verified email at pjlab.org.cn",
                "website": "https://yuhangzang.github.io/",
                "interests": [
                    {"title": "Artificial Intelligence", "link": "https://scholar.google.com/..."},
                    {"title": "Multimodal LLMs", "link": "https://scholar.google.com/..."},
                ],
            },
            "cited_by": {
                "table": [
                    {"citations": {"all": 14500, "since_2021": 14300}},
                    {"h_index": {"all": 48, "since_2021": 48}},
                    {"i10_index": {"all": 81, "since_2021": 80}},
                ],
                "graph": [
                    {"year": 2024, "citations": "1632"},
                    {"year": 2025, "citations": 4243},
                    {"year": 2026, "citations": "7120"},
                ],
            },
            "articles": page1_articles,
            "serpapi_pagination": {
                "next": "https://serpapi.com/search.json?author_id=hW23VKIAAAAJ&cstart=100&engine=google_scholar_author&hl=en"
            },
        }
        # Page 2 includes 1 duplicate key, 1 zero-citation paper (value=None), and 1 paper without year
        page2 = {
            "search_metadata": {"status": "Success"},
            "articles": [
                page1_articles[-1],
                {
                    "title": "Visual-RFT++: Extending Visual Reinforcement Fine-Tuning to Multimodal Tool Use",
                    "link": "https://scholar.google.com/citations?citation_for_view=hW23VKIAAAAJ:LI9QrySNdTsC",
                    "citation_id": "hW23VKIAAAAJ:LI9QrySNdTsC",
                    "authors": "Z Liu, Y Zang",
                    "publication": "arXiv preprint, 2026",
                    "cited_by": {"value": None},
                    "year": "2026",
                },
                {
                    "title": "OpenCompass: A universal evaluation platform",
                    "link": "https://scholar.google.com/citations?citation_for_view=hW23VKIAAAAJ:zA6iFVUQeVQC",
                    "citation_id": "hW23VKIAAAAJ:zA6iFVUQeVQC",
                    "authors": "OpenCompass Contributors",
                    "publication": "",
                    "cited_by": {"value": 580},
                    "year": "",
                },
                {
                    "title": "",
                    "citation_id": "",
                    "year": None,
                },
            ],
        }

        session = MagicMock(spec=requests.Session)
        session.get.side_effect = [_make_response(200, page1), _make_response(200, page2)]

        result = scrape_scholar.scrape_author_profile(
            "hW23VKIAAAAJ",
            "super_secret_serpapi_key",
            page_size=100,
            session=session,
        )

        self.assertEqual(session.get.call_count, 2)
        first_params = session.get.call_args_list[0].kwargs["params"]
        second_params = session.get.call_args_list[1].kwargs["params"]
        self.assertEqual((first_params["start"], first_params["num"]), (0, 100))
        self.assertEqual((second_params["start"], second_params["num"]), (100, 100))

        self.assertEqual(result["name"], "Yuhang Zang")
        self.assertEqual(result["affiliation"], "Shanghai AI Laboratory")
        self.assertEqual(result["email_domain"], "@pjlab.org.cn")
        self.assertEqual(result["homepage"], "https://yuhangzang.github.io/")
        self.assertEqual(result["interests"], ["Artificial Intelligence", "Multimodal LLMs"])
        self.assertEqual(result["total_citations"], 14500)
        self.assertEqual(result["h_index"], 48)
        self.assertEqual(result["i10_index"], 81)
        self.assertEqual(result["citations_per_year"], {"2024": 1632, "2025": 4243, "2026": 7120})
        self.assertEqual(result["scraper_method"], "serpapi")
        self.assertEqual(len(result["publications"]), 102)

        # Highest citation count sorted first (580 > 200)
        self.assertEqual(result["publications"][0]["key"], "hW23VKIAAAAJ:zA6iFVUQeVQC")
        self.assertIsNone(result["publications"][0]["year"])
        self.assertEqual(result["publications"][0]["citations"], 580)

        # Zero-citation paper preserved with integer 0
        by_key = {p["key"]: p for p in result["publications"]}
        self.assertEqual(by_key["hW23VKIAAAAJ:LI9QrySNdTsC"]["citations"], 0)
        self.assertEqual(by_key["hW23VKIAAAAJ:LI9QrySNdTsC"]["year"], 2026)

    def test_localized_cited_by_table_keys_fallback(self) -> None:
        cited_by = {
            "table": [
                {"citations": {"all": 21934, "depuis_2016": 12302}},
                {"indice_h": {"all": 45, "depuis_2016": 36}},
                {"indice_i10": {"all": 59, "depuis_2016": 51}},
            ],
            "graph": [{"year": 2004, "citations": "59"}],
        }
        total, h_idx, i10_idx, per_year = scrape_scholar._parse_cited_by_metrics(cited_by)
        self.assertEqual((total, h_idx, i10_idx), (21934, 45, 59))
        self.assertEqual(per_year, {"2004": 59})

    def test_redacts_api_key_in_errors(self) -> None:
        secret = "my_secret_key_12345"
        session = MagicMock(spec=requests.Session)
        session.get.side_effect = requests.ConnectionError(
            f"HTTPSConnectionPool(host='serpapi.com'): Max retries exceeded with url: "
            f"/search.json?engine=google_scholar_author&api_key={secret}"
        )

        with self.assertRaises(scrape_scholar.ScholarScrapeError) as ctx:
            scrape_scholar.fetch_serpapi_page(
                session,
                author_id="hW23VKIAAAAJ",
                api_key=secret,
                start=0,
                num=100,
                max_retries=1,
            )
        self.assertNotIn(secret, str(ctx.exception))
        self.assertIn("REDACTED", str(ctx.exception))

    def test_refuses_zero_citation_payload_and_missing_key(self) -> None:
        with self.assertRaises(scrape_scholar.ScholarScrapeError):
            scrape_scholar.scrape_author_profile("hW23VKIAAAAJ", "")

        zero_page = {
            "author": {"name": "Yuhang Zang"},
            "cited_by": {"table": [{"citations": {"all": 0}}]},
            "articles": [{"title": "Test", "citation_id": "id:1", "cited_by": {"value": 0}}],
        }
        session = MagicMock(spec=requests.Session)
        session.get.return_value = _make_response(200, zero_page)
        with self.assertRaises(scrape_scholar.ScholarScrapeError):
            scrape_scholar.scrape_author_profile("hW23VKIAAAAJ", "valid_key", session=session)

    def test_atomic_write_json_roundtrip(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            out = Path(tmpdir) / "gs_data.json"
            payload = {"name": "Yuhang Zang", "publications": [{"key": "k1", "citations": 10}]}
            scrape_scholar.atomic_write_json(out, payload)
            self.assertTrue(out.exists())
            self.assertEqual(json.loads(out.read_text(encoding="utf-8")), payload)
            self.assertEqual(os.listdir(tmpdir), ["gs_data.json"])


if __name__ == "__main__":
    unittest.main()
