# Google Scholar Citation Sync (`yuhangzang/asset`)

Automated weekly sync of Google Scholar author metrics and full paginated paper citation counts (`>100` publications) using SerpApi's [`google_scholar_author`](https://serpapi.com/google-scholar-author-api) endpoint. Published output lives on the `google-scholar` branch as `gs_data.json` for consumption by [`yuhangzang.github.io`](https://github.com/yuhangzang/yuhangzang.github.io).

## Required GitHub Actions Secret

Add `SERPAPI_API_KEY` (SerpApi free tier provides 250 searches/month; weekly sync of ~100–200 publications uses ~2 searches/week = ~8–10 searches/month):

```bash
gh secret set SERPAPI_API_KEY -R yuhangzang/asset
```

Or configure it via **GitHub Repository Settings → Secrets and variables → Actions → New repository secret** (`SERPAPI_API_KEY`).

## Local Usage & Tests

```bash
pip install -r requirements.txt
python -m unittest discover -s tests -v

SERPAPI_API_KEY="your_key" python scrape_scholar.py hW23VKIAAAAJ --output gs_data.json
```

## Output Schema (`gs_data.json` on `google-scholar` branch)

```json
{
  "name": "Yuhang Zang",
  "affiliation": "Shanghai AI Laboratory",
  "interests": ["Artificial Intelligence"],
  "email_domain": "@pjlab.org.cn",
  "homepage": "https://yuhangzang.github.io/",
  "total_citations": 14500,
  "h_index": 48,
  "i10_index": 81,
  "citations_per_year": {
    "2024": 1632,
    "2025": 4243,
    "2026": 7120
  },
  "publications": [
    {
      "title": "Paper Title",
      "authors": "Author List",
      "venue": "Conference/Journal, Year",
      "year": 2024,
      "citations": 1382,
      "pub_url": "https://scholar.google.com/citations?view_op=view_citation&...",
      "key": "hW23VKIAAAAJ:UebtZRa9Y70C"
    }
  ],
  "last_updated": "2026-12-12 16:00:00",
  "scraper_method": "serpapi"
}
```
