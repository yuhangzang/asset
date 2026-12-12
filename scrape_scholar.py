#!/usr/bin/env python3
"""Fetch Google Scholar author profile and full paginated citations via SerpApi."""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
import tempfile
import time
import urllib.parse
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import requests

SERPAPI_ENDPOINT = "https://serpapi.com/search.json"
DEFAULT_PAGE_SIZE = 100
DEFAULT_MAX_PAGES = 20
RETRYABLE_STATUS_CODES = {500, 502, 503, 504}


class ScholarScrapeError(RuntimeError):
    """Raised when SerpApi returns an error or invalid scholar payload."""


def redact_secrets(text: str, api_key: str = "") -> str:
    """Scrub API keys from URLs and exception messages before logging."""
    redacted = re.sub(r"(api_key=)[^&\s\"']+", r"\1REDACTED", text or "")
    for candidate in (api_key, urllib.parse.quote(api_key, safe="") if api_key else ""):
        if candidate:
            redacted = redacted.replace(candidate, "REDACTED")
    return redacted


def _to_int(value: Any, default: int = 0) -> int:
    if value is None or isinstance(value, bool):
        return default
    if isinstance(value, int):
        return value
    text = str(value).strip().replace(",", "")
    if not text:
        return default
    try:
        return int(text)
    except ValueError:
        return default


def _parse_email_domain(raw_email: str) -> str:
    text = (raw_email or "").strip()
    if not text:
        return ""
    match = re.search(r"(?:\bat|\bde)\s+([A-Za-z0-9.-]+\.[A-Za-z]{2,})", text)
    if match:
        return f"@{match.group(1)}"
    return text


def _parse_cited_by_metrics(cited_by: dict[str, Any]) -> tuple[int, int, int, dict[str, int]]:
    table = cited_by.get("table")
    total_citations: int | None = None
    h_index: int | None = None
    i10_index: int | None = None

    if isinstance(table, list):
        for idx, row in enumerate(table):
            if not isinstance(row, dict):
                continue
            if "citations" in row and isinstance(row["citations"], dict):
                total_citations = _to_int(row["citations"].get("all"))
            elif "h_index" in row and isinstance(row["h_index"], dict):
                h_index = _to_int(row["h_index"].get("all"))
            elif "i10_index" in row and isinstance(row["i10_index"], dict):
                i10_index = _to_int(row["i10_index"].get("all"))
            else:
                # Fallback for localized SerpApi keys (e.g. indice_h / indice_i10)
                first_dict = next((v for v in row.values() if isinstance(v, dict) and "all" in v), None)
                if first_dict is not None:
                    val = _to_int(first_dict.get("all"))
                    if idx == 0 and total_citations is None:
                        total_citations = val
                    elif idx == 1 and h_index is None:
                        h_index = val
                    elif idx == 2 and i10_index is None:
                        i10_index = val

    graph = cited_by.get("graph")
    if not isinstance(graph, list):
        graph = cited_by.get("cited_by_graph")
    citations_per_year: dict[str, int] = {}
    if isinstance(graph, list):
        for point in graph:
            if not isinstance(point, dict):
                continue
            year = point.get("year")
            citations = point.get("citations")
            if year is not None and citations is not None:
                citations_per_year[str(year).strip()] = _to_int(citations)

    return (
        total_citations or 0,
        h_index or 0,
        i10_index or 0,
        citations_per_year,
    )


def _parse_article(article: dict[str, Any]) -> dict[str, Any]:
    year_raw = article.get("year")
    year_str = str(year_raw).strip() if year_raw is not None else ""
    year: int | None = int(year_str) if year_str.isdigit() else None

    cited_by_field = article.get("cited_by")
    if isinstance(cited_by_field, dict):
        citations = _to_int(cited_by_field.get("value"), default=0)
    else:
        citations = _to_int(cited_by_field, default=0)

    return {
        "title": (article.get("title") or "").strip(),
        "authors": (article.get("authors") or "").strip(),
        "venue": (article.get("publication") or "").strip(),
        "year": year,
        "citations": citations,
        "pub_url": (article.get("link") or "").strip(),
        "key": (article.get("citation_id") or "").strip(),
    }


def fetch_serpapi_page(
    session: requests.Session,
    *,
    author_id: str,
    api_key: str,
    start: int,
    num: int,
    max_retries: int = 3,
    retry_delay: float = 2.0,
) -> dict[str, Any]:
    params = {
        "engine": "google_scholar_author",
        "author_id": author_id,
        "hl": "en",
        "start": start,
        "num": num,
        "api_key": api_key,
    }
    last_error: Exception | None = None

    for attempt in range(1, max_retries + 1):
        try:
            response = session.get(SERPAPI_ENDPOINT, params=params, timeout=(10, 30))
        except requests.RequestException as exc:
            last_error = exc
            if attempt < max_retries:
                wait_s = retry_delay * (2 ** (attempt - 1))
                print(
                    f"Transient network error on start={start} (attempt {attempt}/{max_retries}): "
                    f"{redact_secrets(str(exc), api_key)}; retrying in {wait_s:.1f}s..."
                )
                time.sleep(wait_s)
                continue
            raise ScholarScrapeError(
                f"Network request to SerpApi failed after {max_retries} attempts: "
                f"{redact_secrets(str(exc), api_key)}"
            ) from None

        if response.status_code in RETRYABLE_STATUS_CODES and attempt < max_retries:
            wait_s = retry_delay * (2 ** (attempt - 1))
            print(
                f"SerpApi returned HTTP {response.status_code} on start={start} "
                f"(attempt {attempt}/{max_retries}); retrying in {wait_s:.1f}s..."
            )
            time.sleep(wait_s)
            continue

        payload: dict[str, Any] | None = None
        try:
            parsed = response.json()
            if isinstance(parsed, dict):
                payload = parsed
        except ValueError:
            payload = None

        if payload and payload.get("error"):
            err_msg = redact_secrets(str(payload["error"]), api_key)
            raise ScholarScrapeError(f"SerpApi error (HTTP {response.status_code}): {err_msg}")

        if not response.ok:
            body_preview = redact_secrets(response.text[:300], api_key)
            raise ScholarScrapeError(f"SerpApi HTTP {response.status_code}: {body_preview}")

        if payload is None:
            raise ScholarScrapeError("SerpApi returned a non-JSON response.")

        return payload

    raise ScholarScrapeError(
        f"Failed to fetch SerpApi page start={start}: {redact_secrets(str(last_error), api_key)}"
    )


def scrape_author_profile(
    author_id: str,
    api_key: str,
    *,
    page_size: int = DEFAULT_PAGE_SIZE,
    max_pages: int = DEFAULT_MAX_PAGES,
    session: requests.Session | None = None,
) -> dict[str, Any]:
    if not author_id.strip():
        raise ScholarScrapeError("Google Scholar author_id must not be empty.")
    if not api_key.strip():
        raise ScholarScrapeError(
            "Missing SERPAPI_API_KEY environment variable. "
            "Configure it in GitHub Settings -> Secrets and variables -> Actions -> SERPAPI_API_KEY."
        )
    if not (1 <= page_size <= 100):
        raise ScholarScrapeError("page_size must be between 1 and 100.")

    owns_session = session is None
    http = session or requests.Session()
    try:
        publications_by_id: dict[str, dict[str, Any]] = {}
        profile_meta: dict[str, Any] = {}

        for page_idx in range(max_pages):
            start = page_idx * page_size
            print(f"Fetching Google Scholar author={author_id} page={page_idx + 1} (start={start}, num={page_size})...")
            payload = fetch_serpapi_page(
                http,
                author_id=author_id,
                api_key=api_key,
                start=start,
                num=page_size,
            )

            if page_idx == 0:
                author = payload.get("author")
                if not isinstance(author, dict) or not author.get("name"):
                    raise ScholarScrapeError(f"SerpApi payload missing author metadata for {author_id}.")

                raw_interests = author.get("interests") or []
                interests = [
                    item["title"].strip()
                    for item in raw_interests
                    if isinstance(item, dict) and isinstance(item.get("title"), str) and item["title"].strip()
                ]
                total_citations, h_index, i10_index, citations_per_year = _parse_cited_by_metrics(
                    payload.get("cited_by") if isinstance(payload.get("cited_by"), dict) else {}
                )
                profile_meta = {
                    "name": (author.get("name") or "").strip(),
                    "affiliation": (author.get("affiliations") or "").strip(),
                    "interests": interests,
                    "email_domain": _parse_email_domain(author.get("email") or ""),
                    "homepage": (author.get("website") or "").strip(),
                    "total_citations": total_citations,
                    "h_index": h_index,
                    "i10_index": i10_index,
                    "citations_per_year": citations_per_year,
                }

            articles = payload.get("articles")
            if not isinstance(articles, list) or not articles:
                break

            added_on_page = 0
            for raw_article in articles:
                if not isinstance(raw_article, dict):
                    continue
                pub = _parse_article(raw_article)
                if not pub["key"] and not pub["title"]:
                    continue
                dedup_key = pub["key"] or f"{pub['title']}::{pub['year'] or ''}"
                if dedup_key not in publications_by_id:
                    publications_by_id[dedup_key] = pub
                    added_on_page += 1

            print(f"  Received {len(articles)} articles ({added_on_page} new, {len(publications_by_id)} total).")

            pagination = payload.get("serpapi_pagination")
            has_next = isinstance(pagination, dict) and bool(pagination.get("next"))
            if len(articles) < page_size or not has_next or added_on_page == 0:
                break

        publications = sorted(
            publications_by_id.values(),
            key=lambda p: (-p["citations"], -(p["year"] or 0), p["title"], p["key"]),
        )
        if not publications:
            raise ScholarScrapeError(f"No publications returned for author {author_id}.")

        summed_citations = sum(p["citations"] for p in publications)
        if profile_meta.get("total_citations", 0) <= 0 and summed_citations <= 0:
            raise ScholarScrapeError("Refusing to save scrape result with 0 total citations.")
        if profile_meta.get("total_citations", 0) <= 0 < summed_citations:
            profile_meta["total_citations"] = summed_citations
        if profile_meta.get("h_index", 0) <= 0 < summed_citations:
            profile_meta["h_index"] = sum(
                1 for rank, pub in enumerate(publications, start=1) if pub["citations"] >= rank
            )
        if profile_meta.get("i10_index", 0) <= 0 < summed_citations:
            profile_meta["i10_index"] = sum(1 for pub in publications if pub["citations"] >= 10)

        return {
            **profile_meta,
            "publications": publications,
            "last_updated": datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S"),
            "scraper_method": "serpapi",
        }
    finally:
        if owns_session:
            http.close()


def atomic_write_json(path: Path, data: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(data, handle, indent=2, ensure_ascii=False)
            handle.write("\n")
        os.replace(tmp_name, path)
    except Exception:
        if os.path.exists(tmp_name):
            os.unlink(tmp_name)
        raise


def build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Fetch Google Scholar author profile and paginated citations via SerpApi."
    )
    parser.add_argument("user_id", help="Google Scholar author ID (e.g. hW23VKIAAAAJ)")
    parser.add_argument(
        "-o",
        "--output",
        default="gs_data.json",
        help="Output JSON file path (default: gs_data.json)",
    )
    parser.add_argument(
        "--page-size",
        type=int,
        default=DEFAULT_PAGE_SIZE,
        help="Articles per SerpApi page, 1..100 (default: 100)",
    )
    parser.add_argument(
        "--max-pages",
        type=int,
        default=DEFAULT_MAX_PAGES,
        help="Maximum pages to fetch per run (default: 20)",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_arg_parser().parse_args(argv)
    api_key = os.environ.get("SERPAPI_API_KEY", "").strip()

    try:
        data = scrape_author_profile(
            args.user_id,
            api_key,
            page_size=args.page_size,
            max_pages=args.max_pages,
        )
        output_path = Path(args.output)
        atomic_write_json(output_path, data)
    except ScholarScrapeError as exc:
        msg = redact_secrets(str(exc), api_key)
        if os.environ.get("GITHUB_ACTIONS") == "true":
            print(f"::error::{msg}", file=sys.stderr)
        else:
            print(f"Error: {msg}", file=sys.stderr)
        return 1

    print(f"Saved Google Scholar data to {args.output}")
    print(
        f"Summary: {data['name']} | total_citations={data['total_citations']} | "
        f"h_index={data['h_index']} | i10_index={data['i10_index']} | "
        f"publications={len(data['publications'])}"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
