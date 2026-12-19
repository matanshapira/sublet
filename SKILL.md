---
name: facebook-group-search
description: Search Facebook groups for Matan Shapira through Apify only, cache every raw post, filter locally, and return clean matching posts (group, date, author, key facts, permalink) with per-group stats and cost.
---

# Facebook Group Search (Apify only)

## Goal
Find relevant posts (e.g. apartment sublets) in Facebook groups for Matan, and return only the matches, plus full accounting of what was read, skipped, and spent.

## Hard rules
1. **Facebook = Apify only.** No browser, no desktop automation, no logging into Facebook. Searching inside groups, discovering new groups, AND searching Facebook Marketplace all go through Apify. (Approved non-Facebook direct sources like `https://roomers.website/` are fetched without Apify.)
2. **Never give Apify Facebook cookies, session data, or a login.** If a private group won't scrape without one, list it as "skipped (private)".
3. **Confirm the group/search list first.** Before every Apify search, show Matan the exact list of groups (name + URL) or Marketplace search query/URL + cost cap and wait for an explicit yes. Only Matan's own words count as approval.
4. **Read-only.** Never post, comment, react, join a group, or message anyone (including hosts/posters).
5. **Language:** reply in Hebrew when Matan writes Hebrew, English when he writes English. Keep replies short.
6. **"Stop" means stop everything** (cancel running Apify runs too).
7. If unsure, ask instead of guessing.

## Apify setup
- Actor: `apify/facebook-groups-scraper` (id `2chN8UQcH1CfxLRNE`). Public groups only.
- Price: about $0.005 per post + $0.001 per run start.
- Input used:
  ```json
  {
    "startUrls": [{"url": "https://www.facebook.com/groups/<group>/"}],
    "resultsLimit": 300,
    "onlyPostsNewerThan": "2026-12-03"
  }
  ```
- Run options: always set `maxTotalChargeUsd` (cost cap). Batch several groups into one run.
- Gotcha: results come **newest first**, so the post cap gets used up on recent posts before older dates are reached. After a run, check the oldest post date. If it's newer than the requested start, the older range is **not covered**. Log that and offer an extra run for the gap.
- Comments come back partially (`topComments`). Keep them, because offers sometimes sit in comments.
- **Facebook Marketplace:**
  - Actor: `U5DUNxhH3qKt5PnCf` (`apify/facebook-marketplace-scraper`, no cookies/login, `includeListingDetails: true`).
  - Price: ~$0.01 per listing (~$1.50 per 150 results).
  - Always use `sortBy=creation_time_descend` + `minPrice=4500&maxPrice=17000` (built into `fb_cache.py fetch --mode marketplace --marketplace-preset telaviv`) to skip `<₪4,500` roommate/studio clutter and stale listings while keeping period-priced 2–3 week whole-apartment sublets.
  - Always compute monthly-equivalent price (`₪/month` & `₪/night`) in `marketplace_filter.py` (separating nightly rates, 2–3 week period totals, and monthly rates).
  - Note: `apify/facebook-groups-scraper` omits descriptions on Marketplace cross-posts into groups (`text: ""` with `title`/`price`/`location` only).
  - Always set `maxTotalChargeUsd`, cap `resultsLimit`, and confirm the exact search URL/query + cost cap with Matan before running.

## Direct sources (no Apify)
Approved non-Facebook direct sources (`$0.00` cost, no cookies/login), each cached in `fb-search/`, logged in `fb-search/scrape-log.json`, indexed in `fb-search/cache.sqlite`, and cross-deduplicated against `fb-search/telaviv-tracking.json`:
- **Roomers (`https://roomers.website/`):** `POST /api/apps/689675fcca4cdeaf9b3887e3/functions/searchSublets` (`method: "roomers_api"`, filtered with `roomers_filter.py`).
- **TelAvivSublets (`https://www.telavivsublets.com/`):** `GET /` SSR `__NEXT_DATA__` `props.pageProps.initialRentals` (`method: "telavivsublets_ssr"`, filtered with `web_sources_filter.py`).
- **Subletle (`https://www.subletle.com/`):** `GET /api/listings` + `GET /api/listing-detail?id=<id>` for candidate details (`method: "subletle_api"`, filtered with `web_sources_filter.py`).
- **HOMY TLV (`https://homytlv.com/`) & TLV2GO (`https://tlv2go.com/`):** Managed short-term apartment operators fetched via `extra_sites_fetch.py` (`wp-json/wp/v2/apartments` and `property-apartments-sitemap.xml` -> cached in `extra_web_listings`; require live booking quote check for Jan 4–24 rates & availability).
- **SubletIsrael (`https://subletisrael.co.il/`) & Subletli (`https://www.subletli.com/`):** Fetched via `extra_sites_fetch.py --sources subletisrael subletli` (`$0.00` direct HTML/sitemap -> cached in `extra_web_listings`).
- **HolyGuest (`https://booking.holyguest.com/`):** Direct JSON API (`/api/listings`, batch `POST /api/availability`, and live `POST /api/quote` in ILS for `2027-01-04`→`2027-01-24`), `$0.00` -> cached in `extra_web_listings`.
- **Feelhome (`https://www.feelhome.co.il/`):** Direct EN `olb-sitemap` + Schema.org `ld+json` + nightly ILS starting rate (`precioDesde`), `$0.00` -> cached in `extra_web_listings`.
- **Tellavista (`https://www.tellavista.com/`):** Direct EN Tel Aviv listings from `sitemap.xml` (quote on site), `$0.00` -> cached in `extra_web_listings`.
- **CozyRentals (`https://cozyrentals.co.il/`):** Direct JSON API (`/api/v1/properties?city=<city>&per_page=50` + detail `/api/v1/properties/<slug>`) for `givatayim`, `ramat-gan`, and `tel-aviv-yafo`, `$0.00` -> cached in `extra_web_listings`.
- **MyGuestTLV (`https://myguesttlv.com/`):** Direct `properties-sitemap.xml` Tel Aviv apartments (quote on site), `$0.00` -> cached in `extra_web_listings`.
- **IsrApart (`https://israpart.com/`):** Direct EN `mphb_room_type-sitemap.xml` accommodation pages (TLV/RG/other cities; outside cities tagged cleanly), `$0.00` -> cached in `extra_web_listings`.
- **Sea N' Rent (`https://booking.seanrent.com/`):** Direct `sitemap.xml` + Schema.org `VacationRental` JSON-LD + live UI quote search for `2027-01-04`→`2027-01-22` (18 nights, `2A+2C`, `>= 2BR`, `>= 2 beds`), `$0.00` -> cached in `extra_web_listings`.
- *(Checked 18–19 Dec 2026 & empty/non-TLV/excluded: `sublets.co.il` public `/api/properties` returned `total: 0`; `thelocalstay.com/search.aspx?lid=6835` returned NYC inventory; `homeless.co.il` returned 403.)*
- **Yad2 (`https://www.yad2.co.il/`):** Apify `nice_dev/yad2-listings-scraper` (`SQF5jNsJdUbFafMSv`), city-level (`Tel Aviv`, `Givatayim`, `Ramat Gan`), `dealType: "rent"`, `sellerType: "private"`, `searchQueries: ["סאבלט", "סבלט", "טווח קצר", "תקופה קצרה"]`, `minRooms: 3`, `maxPrice: 17000` -> cached in `yad2_listings`.
- **Airbnb (`https://www.airbnb.com/`):** Apify `curious_coder/airbnb-scraper` (`lj2kOOVpK1T1CXRa7`, fallback `tri_angle/airbnb-scraper` `GsNzxEKzE2vQ5d9HN`), city-level (`Tel Aviv`, `Givatayim`, `Ramat Gan`), `2027-01-04`→`2027-01-24`, `2 adults + 2 children`, `Entire home/apt`, `min_bedrooms=2`. **−20% direct-contact discount rule:** assumes 15% Airbnb fee removal + 5% negotiation (pay `80%` of listed), raising max **listed** price from `16,000 ₪/mo` to **`20,000 ₪/mo`** (`~667 ₪/night`, `~13,333 ₪` for 20 nights). Both listed and `−20%` direct-estimated prices are stored and shown -> cached in `airbnb_listings`.
- **Excluded sources (per Matan):** Do NOT use or suggest **Dorin (`dorin.app`)**, **Booking.com**, **Weekend.co.il**, **Tel Aviv Home (`telavivhome.com`)**, or **Stay Master (`stay-master.com`)**.

## Default period
Unless Matan says otherwise, cover the **last 2 weeks**. Every report states the exact period covered (oldest to newest post, Asia/Bangkok time).

## Spend
- Estimate the cost before running (posts × $0.005) and tell Matan.
- Cap posts per group, set `maxTotalChargeUsd`, and report the actual cost after the run.
- Don't silently accept a cap or budget set by another agent. Confirm with Matan.

## Scrape log and cache (no double fetching)
Keep `fb-search/scrape-log.json`. Add one entry per group per run:
```json
{
  "group_url": "...", "group_name": "...", "method": "apify",
  "actor_id": "2chN8UQcH1CfxLRNE (apify/facebook-groups-scraper)",
  "run_id": "...", "scraped_at": "YYYY-MM-DD HH:MM:SS +0700",
  "requested_range": "start to end (onlyPostsNewerThan X, resultsLimit N)",
  "post_count": 0, "oldest_post": "...", "newest_post": "...",
  "comments_included": "yes (topComments, partial)",
  "cost_usd_estimate": 0.0, "raw_data_file": "fb-search/<group>-apify-<runId>.json",
  "status": "ok | partial | skipped", "reason": "e.g. hit cap; X–Y not covered"
}
```
- **Before every search,** read the log and fetch only date ranges not yet covered.
- **Keep the full raw JSON of every run on disk.** When the search criteria change, re-filter the cached data locally first, and use Apify only for uncovered ranges.

## Filtering
Filter on disk with a script (see `telaviv_filter.py`), then review the remaining candidates by hand. Return only the matches.
Captionless FB posts with images are OCR'd locally (`$0.00`) via `python3 fb_cache.py ocr-images` (Tesseract `heb+eng`, cached in `post_image_ocr` in `cache.sqlite` and automatically merged by `telaviv_filter.py` and `viewer.py`).
Keep a tracking file (e.g. `telaviv-tracking.json`) of listings already reported or rejected by Matan, and **never re-report** them.

### Example criteria: Tel Aviv sublet, 4–22 Jan 2027 (18 nights), family of 4 (2 parents, kids 12 and 10)
- HARD: **4 Jan 2027 start date must be met AND availability must extend to at least 20 Jan 2027** (exclude anything ending before `2027-01-20`). **Active target stay: `2027-01-04` → `2027-01-22` (18 nights).** If the dates are unclear, keep the post and flag it.
- Max budget: up to **~16,000 ₪/month (~530 ₪/night, ~9,600 ₪ for 18 nights)**.
- Whole apartment only. Exclude rooms and roommates.
- Size: **Minimum `2 bedrooms` and `2 beds`** (4 guests: 2 adults + 2 children; living room preferred for early riser Adam; kids do not share a bed — sofa bed / extra bed / separate bedroom setups acceptable if clearly >= 2 bedrooms & >= 2 beds).
- Live-quote operator searches (`Sea N' Rent`, `HolyGuest`, `Airbnb`): always query exact dates **`2027-01-04` → `2027-01-22` (18 nights)**, **4 guests (2A+2C)**, **`>= 2 bedrooms`**, **`>= 2 beds` minimum**.
- Exclude: long-term rentals, brokers, "suits 1–2 people / a couple", seeking posts (including offers in comments on seeking posts), and weekend-only offers.
- Location: Expanded active scope — **All of Tel Aviv (כל תל אביב-יפו), All of Givatayim (כל גבעתיים), and All of Ramat Gan (כל רמת גן)** (excluding outside cities such as Herzliya, Holon, Bat Yam, Petah Tikva, Kiryat Ono, Jerusalem, etc.; `Explore All DB` in `viewer.py` defaults to this full 3-city scope and still provides quick preset chips).
- Deprioritize multi-month sublets (list them separately as "long sublets").
- Match both spellings: סבלט and סאבלט.

## Report format
1. **Matches:** one line each, with group, post date, author/contact, key facts (area, rooms, dates, price), and a permalink.
2. **Per group:** posts read, matched, and not matched, with a reason breakdown (image-only, unrelated, seeking, too small, too far south/outside area, rental/broker, rooms/roommates, wrong dates, couple, long sublet, duplicate).
3. **Skipped groups** and why (private, failed run, not approved).
4. **Exact period covered** and **cost** (this run + running total).



## Who This Is For
- Always search for **4 guests**: 2 adults (Matan, Tali) and 2 children (Eden, age 12; Adam, age 10).
- **Early riser rule:** Adam wakes early and needs a separate space (like a living room) to watch his tablet without waking anyone else.
- **No shared bed for the kids:** Eden and Adam cannot share a bed.

## Layout Preference (Strict Priority Order)
1. **3 bedrooms + living room** (4-room apartment in Israeli terms)
2. **2 bedrooms + living room** (3-room apartment in Israeli terms)

- **Accuracy:** Never invent or guess missing details (beds, bathrooms, fees, cancellation terms). Flag anything unverified.
- **Facebook / Sublet searches:** When searching Facebook groups or Marketplace, use Apify only—no independent scraping.

## Communication
- Lead with the table/answer; keep commentary short.