# Sublet Search & Viewer (`Tel Aviv / Givatayim / Ramat Gan`)

A local-first Python toolkit for aggregating, caching, filtering, and reviewing furnished sublets and short-term apartments across **Tel Aviv-Yafo, Givatayim, and Ramat Gan**.

All fetched listings are stored in a local SQLite database (`fb-search/cache.sqlite`) alongside raw JSON archives (`fb-search/`), so you can tweak neighborhoods, dates, budgets, and room filters at `$0.00` without re-scraping.

---

## Features

- **18 active data sources** combining free direct APIs/sitemaps (`$0.00`), optional Apify scrapers, and local `.har` imports for private Facebook groups.
- **14 polygon-defined neighborhood regions** with GPS-first classification and street-level precedence (e.g., Bograshov/Mapu/Gordon/Frishman in **City Center**, Basel/Nordau/Hilton/TLV Port in **Old North**, dedicated **Sarona / Midtown / Montefiore / Gindi TLV** and **North of Yarkon** areas, plus **All Givatayim** and **All Ramat Gan**).
- **Local OCR (`$0.00`)** via Tesseract (`heb+eng`) for captionless Facebook image posts, merged automatically during filtering and viewing.
- **Airbnb `−20%` direct-contact pricing model** (assumes 15% platform fee removal + 5% negotiation, showing both listed and estimated direct prices).
- **Two-mode local Web Viewer (`viewer.py`)** on `http://127.0.0.1:8765`:
  - **Shortlist mode:** Review curated listings across `Pending`, `Tier A/B/C`, `YES`, `Maybe`, `Messaged` (sorted newest → oldest), `Rejected`, and `All`, with live region checkboxes, quick reject reasons, image galleries, WhatsApp links, and keyboard shortcuts (`Y` Yes · `?`/`B` Maybe · `M` Messaged · `N` No · `O` Open · `←/→` Navigate).
  - **Explore All DB mode:** Search and facet across the entire cached SQLite database by source, region, dates, rooms, monthly-equivalent price, keyword, and exclusion toggles.
- **Persistent UI state:** All filter checkboxes, region presets, active tab, and view mode persist across page reloads via `localStorage`.

---

## Data Sources (18 Active)

| Category | Sources |
| --- | --- |
| **Free direct APIs / sitemaps (`$0.00`)** | `Roomers`, `TelAvivSublets`, `Subletle`, `SubletIsrael`, `Subletli`, `HOMY TLV`, `TLV2GO`, `HolyGuest` (live availability & ILS quotes), `Feelhome`, `Tellavista`, `CozyRentals` (TLV / Givatayim / Ramat Gan), `MyGuestTLV`, `IsrApart`, `Sea N' Rent` |
| **Optional Apify scrapers** | `Facebook Groups` (public), `Facebook Marketplace`, `Yad2` (private sublets), `Airbnb` (with `−20%` direct-contact estimate) |
| **Offline browser import (`$0.00`)** | `.har` exports from private Facebook groups (`import/` → `fb_cache.py import-har`) |

*(Excluded sources per project preferences: `Dorin`, `Booking.com`, `Weekend.co.il`, `Tel Aviv Home`, `Stay Master`.)*

---

## Requirements & Setup

- **Python 3.10+** (uses only the Python standard library — no `pip install` needed).
- **Optional — Apify token:** Only required if you run Apify-backed scrapers (`fetch`, `fetch-yad2`, `fetch-airbnb`). Copy `.env.example` to `.env` and fill in your key:
  ```bash
  cp .env.example .env
  ```
- **Optional — Tesseract OCR:** Required only for `fb_cache.py ocr-images` (with `heb` and `eng` language packs).

---

## Quick Start

### 1. Launch the local viewer
```bash
python3 viewer.py --port 8765
```
Open **http://127.0.0.1:8765** in your browser.

### 2. Fetch free (`$0.00`) sources
```bash
python3 fb_cache.py fetch-roomers
python3 fb_cache.py fetch-telavivsublets
python3 fb_cache.py fetch-subletle
python3 extra_sites_fetch.py --sources homytlv tlv2go subletisrael subletli holyguest feelhome tellavista cozyrentals myguesttlv israpart seanrent
```

### 3. Import local exports / HAR files (`$0.00`)
```bash
python3 fb_cache.py import path/to/raw.json
python3 fb_cache.py import-har import/group-export.har
```

### 4. OCR captionless Facebook images (`$0.00`)
```bash
python3 fb_cache.py ocr-images
```

### 5. Optional Apify fetches (incurs Apify usage)
```bash
python3 fb_cache.py fetch --help
python3 fb_cache.py fetch-yad2 --help
python3 fb_cache.py fetch-airbnb --help
```

### 6. Inspect cache coverage
```bash
python3 fb_cache.py coverage
python3 fb_cache.py query --help
```

---

## Project Structure

| File | Purpose |
| --- | --- |
| `viewer.py` | Local HTTP server + single-page review UI (`Shortlist` & `Explore All DB`) |
| `db_search.py` | Unified multi-source search engine, 14-region classifier (regex + 2D GPS polygons), and monthly price normalization |
| `fb_cache.py` | SQLite cache manager, Apify runner, `.har` importer, and CLI for Roomers / TelAvivSublets / Subletle / Yad2 / Airbnb |
| `extra_sites_fetch.py` | Direct `$0.00` fetchers for Israeli short-term apartment operators and platforms |
| `telaviv_filter.py` | Filtering rules for Facebook group sublet posts (dates, size, exclusions, deduplication) |
| `marketplace_filter.py` | Facebook Marketplace filtering and monthly-equivalent price calculator |
| `roomers_filter.py` | Roomers API filtering |
| `web_sources_filter.py` | TelAvivSublets / Subletle filtering |
| `har_parser.py` | Parses GraphQL JSON payloads out of exported Facebook `.har` files |
| `ocr_images.py` | Local Tesseract OCR (`heb+eng`) cached into `post_image_ocr` in SQLite |
| `SKILL.md` | Agent workflow rules, active search criteria, and source policies |

---

## Privacy & Git Hygiene

The following local directories and files are excluded via `.gitignore` and never committed:
- `.env` (API tokens & secrets)
- `fb-search/` (SQLite cache, raw scraped JSONs, tracking log, scrape log)
- `import/` (user-provided `.har` exports and raw imports)
- `*.sqlite`, `*.db`, `*.har`, `__pycache__/`, `.DS_Store`
