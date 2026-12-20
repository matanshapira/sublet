#!/usr/bin/env python3
"""Structured SQLite cache and Apify helper for Facebook group searches."""
from __future__ import annotations

import argparse
import datetime
import json
import os
import re
import sqlite3
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

BKK_TZ = datetime.timezone(datetime.timedelta(hours=7))
DEFAULT_DB = Path("fb-search/cache.sqlite")
DEFAULT_DIR = Path("fb-search")
DEFAULT_LOG = Path("fb-search/scrape-log.json")

ACTORS = {
    "groups": "2chN8UQcH1CfxLRNE",          # apify/facebook-groups-scraper
    "discover": "LbOjFS8sWIy3wl0ak",        # memo23/facebook-search-groups-scraper
    "marketplace": "U5DUNxhH3qKt5PnCf",     # apify/facebook-marketplace-scraper
    "yad2": "SQF5jNsJdUbFafMSv",            # nice_dev/yad2-listings-scraper
    "airbnb": "lj2kOOVpK1T1CXRa7",          # curious_coder/airbnb-scraper
    "airbnb_triangle": "GsNzxEKzE2vQ5d9HN", # tri_angle/airbnb-scraper (fallback, native ILS)
}

DEFAULT_TLV_MARKETPLACE_URLS = [
    "https://www.facebook.com/marketplace/telaviv/search/?query=%D7%A1%D7%90%D7%91%D7%9C%D7%98&minPrice=4500&maxPrice=17000&sortBy=creation_time_descend",
    "https://www.facebook.com/marketplace/telaviv/search/?query=%D7%A1%D7%91%D7%9C%D7%98&minPrice=4500&maxPrice=17000&sortBy=creation_time_descend",
    "https://www.facebook.com/marketplace/telaviv/search/?query=sublet&minPrice=4500&maxPrice=17000&sortBy=creation_time_descend",
]

DEFAULT_GIVATAYIM_MARKETPLACE_URLS = [
    "https://www.facebook.com/marketplace/telaviv/search/?query=%D7%A1%D7%90%D7%91%D7%9C%D7%98%20%D7%92%D7%91%D7%A2%D7%AA%D7%99%D7%99%D7%9D&minPrice=4500&maxPrice=17000&sortBy=creation_time_descend",
    "https://www.facebook.com/marketplace/telaviv/search/?query=%D7%A1%D7%91%D7%9C%D7%98%20%D7%92%D7%91%D7%A2%D7%AA%D7%99%D7%99%D7%9D&minPrice=4500&maxPrice=17000&sortBy=creation_time_descend",
    "https://www.facebook.com/marketplace/telaviv/search/?query=%D7%A1%D7%90%D7%91%D7%9C%D7%98%20%D7%99%D7%93%20%D7%90%D7%9C%D7%99%D7%94%D7%95&minPrice=4500&maxPrice=17000&sortBy=creation_time_descend",
    "https://www.facebook.com/marketplace/telaviv/search/?query=%D7%A1%D7%90%D7%91%D7%9C%D7%98%20%D7%A0%D7%97%D7%9C%D7%AA%20%D7%99%D7%A6%D7%97%D7%A7&minPrice=4500&maxPrice=17000&sortBy=creation_time_descend",
    "https://www.facebook.com/marketplace/telaviv/search/?query=%D7%A1%D7%90%D7%91%D7%9C%D7%98%20%D7%A8%D7%9E%D7%AA%20%D7%92%D7%9F&minPrice=4500&maxPrice=17000&sortBy=creation_time_descend",
    "https://www.facebook.com/marketplace/telaviv/search/?query=%D7%A1%D7%90%D7%91%D7%9C%D7%98%20%D7%9E%D7%99%D7%93%D7%98%D7%90%D7%95%D7%9F&minPrice=4500&maxPrice=17000&sortBy=creation_time_descend",
]


def norm_group_url(url: str | None) -> str:
    if not url:
        return ""
    return url.strip().rstrip("/")


def parse_utc_to_bkk(iso_str: str | None) -> tuple[str, str]:
    if not iso_str:
        return "", ""
    s = iso_str.strip()
    try:
        if s.endswith("Z"):
            dt = datetime.datetime.fromisoformat(s[:-1] + "+00:00")
        else:
            dt = datetime.datetime.fromisoformat(s)
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=datetime.timezone.utc)
        utc_str = dt.astimezone(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        bkk_str = dt.astimezone(BKK_TZ).strftime("%Y-%m-%d %H:%M:%S +0700")
        return utc_str, bkk_str
    except ValueError:
        return s, s


def infer_run_id(path: Path) -> str:
    m = re.search(r"-([A-Za-z0-9]{10,})\.json$", path.name)
    return m.group(1) if m else path.stem


def post_richness(post: dict) -> tuple[int, int, int]:
    comments = post.get("topComments")
    c_len = len(comments) if isinstance(comments, list) else 0
    t_len = len(post.get("text") or "")
    raw_len = len(json.dumps(post, ensure_ascii=False))
    return (1 if c_len > 0 else 0, c_len, t_len + raw_len)


def init_db(conn: sqlite3.Connection) -> None:
    conn.executescript(
        """
        CREATE TABLE IF NOT EXISTS runs (
            run_id TEXT,
            group_url TEXT,
            group_name TEXT,
            scraped_at TEXT,
            raw_data_file TEXT,
            post_count INTEGER,
            oldest_post TEXT,
            newest_post TEXT,
            cost_usd_estimate REAL,
            status TEXT,
            reason TEXT,
            PRIMARY KEY (run_id, group_url)
        );
        CREATE TABLE IF NOT EXISTS posts (
            post_id TEXT PRIMARY KEY,
            group_url TEXT,
            group_name TEXT,
            url TEXT,
            author_name TEXT,
            posted_at_utc TEXT,
            posted_at_bkk TEXT,
            text TEXT,
            comments_count INTEGER,
            source_file TEXT,
            run_id TEXT,
            raw_json TEXT
        );
        CREATE TABLE IF NOT EXISTS comments (
            comment_key TEXT PRIMARY KEY,
            post_id TEXT,
            post_url TEXT,
            comment_url TEXT,
            author_name TEXT,
            text TEXT,
            raw_json TEXT
        );
        CREATE INDEX IF NOT EXISTS idx_posts_group_time ON posts(group_url, posted_at_utc);
        CREATE INDEX IF NOT EXISTS idx_posts_url ON posts(url);
        CREATE INDEX IF NOT EXISTS idx_comments_post ON comments(post_id);
        CREATE TABLE IF NOT EXISTS roomers_listings (
            listing_id TEXT PRIMARY KEY,
            url TEXT,
            title TEXT,
            description TEXT,
            property_type TEXT,
            location TEXT,
            primary_main_area_id TEXT,
            primary_main_area_label TEXT,
            official_neighbourhood_name TEXT,
            rooms REAL,
            bedrooms INTEGER,
            max_guests INTEGER,
            bathrooms REAL,
            available_from TEXT,
            available_until TEXT,
            dates_flexible INTEGER,
            price REAL,
            pricing_method TEXT,
            bills_included INTEGER,
            women_only INTEGER,
            contact_name TEXT,
            contact_phone TEXT,
            contact_facebook TEXT,
            publisher_name TEXT,
            listed_at TEXT,
            updated_date TEXT,
            status TEXT,
            scraped_at TEXT,
            source_file TEXT,
            raw_json TEXT
        );
        CREATE INDEX IF NOT EXISTS idx_roomers_dates ON roomers_listings(available_from, available_until);
        CREATE INDEX IF NOT EXISTS idx_roomers_area_rooms ON roomers_listings(primary_main_area_id, rooms);
        CREATE TABLE IF NOT EXISTS marketplace_listings (
            listing_id TEXT PRIMARY KEY,
            url TEXT,
            title TEXT,
            description TEXT,
            price TEXT,
            location TEXT,
            seller_name TEXT,
            posted_at TEXT,
            source_file TEXT,
            run_id TEXT,
            raw_json TEXT
        );
        CREATE INDEX IF NOT EXISTS idx_marketplace_url ON marketplace_listings(url);
        CREATE TABLE IF NOT EXISTS telavivsublets_listings (
            listing_id TEXT PRIMARY KEY,
            url TEXT,
            original_url TEXT,
            date_posted TEXT,
            start_date TEXT,
            end_date TEXT,
            duration_nights INTEGER,
            rooms REAL,
            neighborhood TEXT,
            street TEXT,
            price_per_night REAL,
            price_per_month REAL,
            price_total REAL,
            includes_bills INTEGER,
            is_sublet INTEGER,
            roommates TEXT,
            realtor TEXT,
            raw_content TEXT,
            source_file TEXT,
            raw_json TEXT
        );
        CREATE TABLE IF NOT EXISTS subletle_listings (
            listing_id TEXT PRIMARY KEY,
            url TEXT,
            city TEXT,
            neighborhood TEXT,
            type TEXT,
            rooms REAL,
            roommates INTEGER,
            start_date TEXT,
            end_date TEXT,
            nights INTEGER,
            flex_dates INTEGER,
            price REAL,
            period_price REAL,
            is_broker INTEGER,
            active INTEGER,
            owner_name TEXT,
            created_at TEXT,
            source_file TEXT,
            raw_json TEXT
        );
        CREATE TABLE IF NOT EXISTS post_image_ocr (
            post_id TEXT PRIMARY KEY,
            ocr_text TEXT,
            images_scanned INTEGER,
            images_ok INTEGER,
            engine TEXT,
            updated_at TEXT
        );
        CREATE TABLE IF NOT EXISTS extra_web_listings (
            source TEXT,
            listing_id TEXT,
            url TEXT,
            title TEXT,
            area TEXT,
            rooms REAL,
            bedrooms INTEGER,
            price_text TEXT,
            dates_text TEXT,
            description TEXT,
            images_json TEXT,
            raw_json TEXT,
            PRIMARY KEY (source, listing_id)
        );
        CREATE TABLE IF NOT EXISTS yad2_listings (
            listing_id TEXT PRIMARY KEY,
            url TEXT,
            title TEXT,
            city TEXT,
            neighborhood TEXT,
            street TEXT,
            rooms REAL,
            price_ils INTEGER,
            floor TEXT,
            sqm REAL,
            entrance_date TEXT,
            description TEXT,
            seller_name TEXT,
            phone TEXT,
            images_json TEXT,
            posted_at TEXT,
            scraped_at TEXT,
            source_file TEXT,
            run_id TEXT,
            raw_json TEXT
        );
        CREATE TABLE IF NOT EXISTS airbnb_listings (
            listing_id TEXT PRIMARY KEY,
            url TEXT,
            title TEXT,
            city TEXT,
            neighborhood TEXT,
            room_type TEXT,
            bedrooms INTEGER,
            beds INTEGER,
            bathrooms REAL,
            max_guests INTEGER,
            lat REAL,
            lng REAL,
            checkin TEXT,
            checkout TEXT,
            nights INTEGER,
            listed_currency TEXT,
            listed_total REAL,
            listed_nightly REAL,
            fx_to_ils REAL,
            listed_total_ils REAL,
            listed_monthly_ils REAL,
            direct_total_ils REAL,
            direct_monthly_ils REAL,
            direct_nightly_ils REAL,
            description TEXT,
            images_json TEXT,
            host_name TEXT,
            rating REAL,
            reviews_count INTEGER,
            scraped_at TEXT,
            source_file TEXT,
            run_id TEXT,
            raw_json TEXT
        );
        """
    )
    conn.commit()


def ingest_runs(conn: sqlite3.Connection, log_path: Path) -> int:
    if not log_path.exists():
        return 0
    data = json.loads(log_path.read_text(encoding="utf-8"))
    count = 0
    for e in data.get("entries", []):
        run_id = str(e.get("run_id") or "UNKNOWN")
        group_url = norm_group_url(e.get("group_url")) or "(none)"
        cost = e.get("cost_usd_estimate")
        if not isinstance(cost, (int, float)):
            cost = None
        conn.execute(
            """
            INSERT OR REPLACE INTO runs (
                run_id, group_url, group_name, scraped_at, raw_data_file,
                post_count, oldest_post, newest_post, cost_usd_estimate, status, reason
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                run_id,
                group_url,
                e.get("group_name"),
                e.get("scraped_at"),
                e.get("raw_data_file"),
                e.get("post_count"),
                e.get("oldest_post"),
                e.get("newest_post"),
                cost,
                e.get("status"),
                e.get("reason"),
            ),
        )
        count += 1
    conn.commit()
    return count


def ingest_raw_files(conn: sqlite3.Connection, fb_dir: Path, files: list[Path] | None = None) -> tuple[int, int, int]:
    if files is None:
        files = sorted(fb_dir.glob("*.json"))

    best_posts: dict[str, tuple[tuple[int, int, int], dict, str, str]] = {}

    # Seed with existing posts in DB so incremental imports keep the richest copy
    cur = conn.execute("SELECT post_id, source_file, run_id, raw_json FROM posts")
    for post_id, source_file, run_id, raw_json in cur:
        try:
            p = json.loads(raw_json)
            best_posts[post_id] = (post_richness(p), p, source_file or "", run_id or "")
        except Exception:
            pass

    files_read = 0
    total_records = 0
    for path in files:
        if not path.exists():
            continue
        if any(tok in path.name for tok in ("discovery", "marketplace", "roomers-api-", "telavivsublets-api-", "subletle-api-", "yad2-apify-", "airbnb-apify-", "filter-")):
            continue
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except Exception:
            continue
        if not isinstance(data, list):
            continue
        if data and not isinstance(data[0], dict):
            continue
        # Ensure it's a post list (has url/text/time/facebookUrl) rather than another list
        if data and not any(k in data[0] for k in ("url", "facebookUrl", "time", "text")):
            continue

        files_read += 1
        run_id = infer_run_id(path)
        rel_path = str(path)
        for p in data:
            total_records += 1
            pid = str(p.get("id") or p.get("url") or "")
            if not pid:
                continue
            score = post_richness(p)
            prev = best_posts.get(pid)
            if prev is None or score > prev[0]:
                best_posts[pid] = (score, p, rel_path, run_id)

    comments_written = 0
    for pid, (_, p, source_file, run_id) in best_posts.items():
        group_url = norm_group_url(p.get("facebookUrl") or p.get("inputUrl"))
        group_name = p.get("groupTitle") or ""
        url = p.get("url") or ""
        author = ((p.get("user") or {}).get("name") or "").strip()
        utc_str, bkk_str = parse_utc_to_bkk(p.get("time"))
        text = (p.get("text") or "").replace("\u200f", "").replace("\u200e", "")
        comments_count = p.get("commentsCount")
        if not isinstance(comments_count, int):
            comments_count = len(p.get("topComments") or []) if isinstance(p.get("topComments"), list) else 0
        raw_json = json.dumps(p, ensure_ascii=False)

        conn.execute(
            """
            INSERT OR REPLACE INTO posts (
                post_id, group_url, group_name, url, author_name,
                posted_at_utc, posted_at_bkk, text, comments_count,
                source_file, run_id, raw_json
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (pid, group_url, group_name, url, author, utc_str, bkk_str, text, comments_count, source_file, run_id, raw_json),
        )

        top_comments = p.get("topComments")
        if isinstance(top_comments, list):
            for idx, c in enumerate(top_comments):
                if not isinstance(c, dict):
                    continue
                ckey = str(c.get("id") or c.get("commentId") or c.get("commentUrl") or f"{pid}#c{idx}")
                c_url = c.get("commentUrl") or ""
                c_author = ((c.get("author") or {}).get("name") or c.get("profileName") or "").strip()
                c_text = (c.get("text") or "").replace("\u200f", "").replace("\u200e", "")
                conn.execute(
                    """
                    INSERT OR REPLACE INTO comments (
                        comment_key, post_id, post_url, comment_url, author_name, text, raw_json
                    ) VALUES (?, ?, ?, ?, ?, ?, ?)
                    """,
                    (ckey, pid, url, c_url, c_author, c_text, json.dumps(c, ensure_ascii=False)),
                )
                comments_written += 1

    conn.commit()
    return files_read, total_records, len(best_posts)


def ingest_roomers_files(conn: sqlite3.Connection, fb_dir: Path, files: list[Path] | None = None, scraped_at: str = "") -> tuple[int, int]:
    if files is None:
        files = sorted(fb_dir.glob("roomers-api-*.json"))
    files_read = 0
    upserted = 0
    for path in files:
        if not path.exists():
            continue
        if any(tok in path.name for tok in ("discovery", "marketplace", "roomers-api-", "telavivsublets-api-", "subletle-api-", "yad2-apify-", "airbnb-apify-", "filter-")):
            continue
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except Exception:
            continue
        if not isinstance(data, list):
            continue
        files_read += 1
        rel_path = str(path)
        for item in data:
            if not isinstance(item, dict) or not item.get("id"):
                continue
            lid = str(item["id"])
            url = f"https://roomers.website/SubletDetails?id={lid}"
            conn.execute(
                """
                INSERT OR REPLACE INTO roomers_listings (
                    listing_id, url, title, description, property_type, location,
                    primary_main_area_id, primary_main_area_label, official_neighbourhood_name,
                    rooms, bedrooms, max_guests, bathrooms, available_from, available_until,
                    dates_flexible, price, pricing_method, bills_included, women_only,
                    contact_name, contact_phone, contact_facebook, publisher_name,
                    listed_at, updated_date, status, scraped_at, source_file, raw_json
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    lid,
                    url,
                    item.get("title"),
                    item.get("description"),
                    item.get("property_type"),
                    item.get("location"),
                    item.get("primary_main_area_id"),
                    item.get("primary_main_area_label"),
                    item.get("official_neighbourhood_name"),
                    item.get("rooms"),
                    item.get("bedrooms"),
                    item.get("max_guests"),
                    item.get("bathrooms"),
                    item.get("available_from"),
                    item.get("available_until"),
                    1 if item.get("dates_flexible") else 0,
                    item.get("price"),
                    item.get("pricing_method"),
                    1 if item.get("bills_included") else 0,
                    1 if item.get("women_only") else 0,
                    item.get("contact_name"),
                    item.get("contact_phone"),
                    item.get("contact_facebook"),
                    item.get("publisher_name"),
                    item.get("listed_at"),
                    item.get("updated_date"),
                    item.get("status"),
                    scraped_at or item.get("_scraped_at") or "",
                    rel_path,
                    json.dumps(item, ensure_ascii=False),
                ),
            )
            upserted += 1
    conn.commit()
    return files_read, upserted


def ingest_marketplace_files(conn: sqlite3.Connection, fb_dir: Path, files: list[Path] | None = None) -> tuple[int, int]:
    if files is None:
        files = sorted(fb_dir.glob("*marketplace*-apify-*.json"))

    best: dict[str, tuple[int, dict, str, str]] = {}
    for lid, src_file, run_id, raw_json in conn.execute(
        "SELECT listing_id, source_file, run_id, raw_json FROM marketplace_listings"
    ):
        try:
            obj = json.loads(raw_json)
        except Exception:
            continue
        desc_obj = obj.get("description") or obj.get("redacted_description")
        desc_len = len(desc_obj.get("text") or "") if isinstance(desc_obj, dict) else len(str(desc_obj or ""))
        best[lid] = (desc_len * 10 + len(raw_json), obj, src_file or "", run_id or "")

    files_read = 0
    upserted = 0
    for path in files:
        if not path.exists() or path.name.startswith("filter-"):
            continue
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except Exception:
            continue
        if not isinstance(data, list):
            continue
        files_read += 1
        run_id = infer_run_id(path)
        rel_path = str(path)
        for item in data:
            if not isinstance(item, dict):
                continue
            lid = str(item.get("id") or item.get("itemUrl") or item.get("listingUrl") or item.get("url") or "")
            if not lid:
                continue
            desc_obj = item.get("description") or item.get("redacted_description")
            desc_len = len(desc_obj.get("text") or "") if isinstance(desc_obj, dict) else len(str(desc_obj or ""))
            score = desc_len * 10 + len(json.dumps(item, ensure_ascii=False))
            prev = best.get(lid)
            if prev is None or score >= prev[0]:
                best[lid] = (score, item, rel_path, run_id)

    for lid, (_, item, rel_path, run_id) in best.items():
        url = item.get("itemUrl") or item.get("listingUrl") or item.get("url") or ""
        title = item.get("listingTitle") or item.get("marketplace_listing_title") or item.get("custom_title") or item.get("title") or ""
        if isinstance(title, dict):
            title = title.get("text") or json.dumps(title, ensure_ascii=False)
        desc_obj = item.get("description") or item.get("redacted_description")
        if isinstance(desc_obj, dict):
            desc = desc_obj.get("text") or ""
        else:
            desc = str(desc_obj or "")
        price_obj = item.get("listingPrice") or item.get("listing_price")
        if isinstance(price_obj, dict):
            amt = price_obj.get("formatted_amount") or price_obj.get("amount") or ""
            cur = price_obj.get("currency") or ""
            price = f"{amt} {cur}".strip()
        else:
            price = str(item.get("price") or price_obj or "")
        loc_obj = item.get("location")
        if isinstance(loc_obj, dict):
            rev = loc_obj.get("reverse_geocode_detailed") or loc_obj.get("reverse_geocode") or {}
            city_page = rev.get("city_page") if isinstance(rev, dict) else None
            if isinstance(city_page, dict) and city_page.get("display_name"):
                location = city_page["display_name"]
            elif isinstance(rev, dict) and rev.get("city"):
                location = str(rev["city"])
            else:
                location = json.dumps(loc_obj, ensure_ascii=False)
        else:
            location = str(loc_obj or item.get("locationText") or "")
        seller_obj = item.get("marketplace_listing_seller") or item.get("seller") or {}
        seller = seller_obj.get("name") if isinstance(seller_obj, dict) else str(seller_obj or "")
        posted_at = str(item.get("creation_time") or item.get("postedAt") or item.get("time") or "")
        conn.execute(
            """
            INSERT OR REPLACE INTO marketplace_listings (
                listing_id, url, title, description, price, location,
                seller_name, posted_at, source_file, run_id, raw_json
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (lid, url, title, desc, price, location, seller, posted_at, rel_path, run_id, json.dumps(item, ensure_ascii=False)),
        )
        upserted += 1
    conn.commit()
    return files_read, upserted


def ingest_telavivsublets_files(conn: sqlite3.Connection, fb_dir: Path, files: list[Path] | None = None) -> tuple[int, int]:
    if files is None:
        files = sorted(fb_dir.glob("telavivsublets-api-*.json"))
    files_read = 0
    upserted = 0
    for path in files:
        if not path.exists():
            continue
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except Exception:
            continue
        if not isinstance(data, list):
            continue
        files_read += 1
        rel_path = str(path)
        for item in data:
            if not isinstance(item, dict) or item.get("id") is None:
                continue
            lid = str(item["id"])
            url = f"https://www.telavivsublets.com/rental/{lid}"
            conn.execute(
                """
                INSERT OR REPLACE INTO telavivsublets_listings (
                    listing_id, url, original_url, date_posted, start_date, end_date,
                    duration_nights, rooms, neighborhood, street, price_per_night,
                    price_per_month, price_total, includes_bills, is_sublet, roommates,
                    realtor, raw_content, source_file, raw_json
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    lid,
                    url,
                    item.get("originalUrl"),
                    item.get("date") or item.get("datePosted"),
                    item.get("startDate"),
                    item.get("endDate"),
                    item.get("rentalDurationInNights"),
                    item.get("rooms"),
                    item.get("neighborhoodHe") or item.get("neighborhood"),
                    item.get("streetHe") or item.get("street"),
                    item.get("pricePerNight"),
                    item.get("pricePerMonth"),
                    item.get("priceTotal"),
                    1 if item.get("includesBills") is True else (0 if item.get("includesBills") is False else None),
                    1 if item.get("isSublet") else 0,
                    str(item.get("roommates") or ""),
                    str(item.get("realtor") or ""),
                    item.get("rawContent") or item.get("sanitizedContent") or "",
                    rel_path,
                    json.dumps(item, ensure_ascii=False),
                ),
            )
            upserted += 1
    conn.commit()
    return files_read, upserted


def ingest_subletle_files(conn: sqlite3.Connection, fb_dir: Path, files: list[Path] | None = None) -> tuple[int, int]:
    if files is None:
        files = sorted(fb_dir.glob("subletle-api-*.json"))
    files_read = 0
    upserted = 0
    for path in files:
        if not path.exists():
            continue
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except Exception:
            continue
        if not isinstance(data, list):
            continue
        files_read += 1
        rel_path = str(path)
        for item in data:
            if not isinstance(item, dict) or item.get("id") is None:
                continue
            lid = str(item["id"])
            url = f"https://www.subletle.com/listing/{lid}"
            conn.execute(
                """
                INSERT OR REPLACE INTO subletle_listings (
                    listing_id, url, city, neighborhood, type, rooms, roommates,
                    start_date, end_date, nights, flex_dates, price, period_price,
                    is_broker, active, owner_name, created_at, source_file, raw_json
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    lid,
                    url,
                    item.get("city"),
                    item.get("neighborhood"),
                    item.get("type"),
                    item.get("rooms"),
                    item.get("roommates"),
                    item.get("start_date"),
                    item.get("end_date"),
                    item.get("nights"),
                    1 if item.get("flex_dates") else 0,
                    item.get("price"),
                    item.get("period_price"),
                    1 if item.get("is_broker") else 0,
                    1 if item.get("active") else 0,
                    item.get("owner_name"),
                    item.get("created_at"),
                    rel_path,
                    json.dumps(item, ensure_ascii=False),
                ),
            )
            upserted += 1
    conn.commit()
    return files_read, upserted


def cmd_import(args: argparse.Namespace) -> None:
    conn = sqlite3.connect(args.db)
    init_db(conn)
    runs_n = ingest_runs(conn, Path(args.log))
    files_n, records_n, unique_n = ingest_raw_files(conn, Path(args.dir))
    r_files_n, r_upserted = ingest_roomers_files(conn, Path(args.dir))
    m_files_n, m_upserted = ingest_marketplace_files(conn, Path(args.dir))
    t_files_n, t_upserted = ingest_telavivsublets_files(conn, Path(args.dir))
    s_files_n, s_upserted = ingest_subletle_files(conn, Path(args.dir))
    comments_n = conn.execute("SELECT COUNT(*) FROM comments").fetchone()[0]
    roomers_total = conn.execute("SELECT COUNT(*) FROM roomers_listings").fetchone()[0]
    mkt_total = conn.execute("SELECT COUNT(*) FROM marketplace_listings").fetchone()[0]
    tlvsub_total = conn.execute("SELECT COUNT(*) FROM telavivsublets_listings").fetchone()[0]
    subletle_total = conn.execute("SELECT COUNT(*) FROM subletle_listings").fetchone()[0]
    print(
        f"Imported {runs_n} run log entries, {files_n} FB raw files ({records_n} records) -> "
        f"{unique_n} unique FB posts, {comments_n} comments; {r_files_n} Roomers -> {roomers_total} ({r_upserted} upserted); "
        f"{m_files_n} Marketplace -> {mkt_total} ({m_upserted} upserted); "
        f"{t_files_n} TelAvivSublets -> {tlvsub_total} ({t_upserted} upserted); "
        f"{s_files_n} Subletle -> {subletle_total} ({s_upserted} upserted) in {args.db}"
    )


def cmd_coverage(args: argparse.Namespace) -> None:
    conn = sqlite3.connect(args.db)
    init_db(conn)
    rows = conn.execute(
        """
        SELECT group_url,
               MAX(group_name) AS group_name,
               COUNT(*) AS post_count,
               MIN(posted_at_bkk) AS oldest_bkk,
               MAX(posted_at_bkk) AS newest_bkk,
               SUM(CASE WHEN comments_count > 0 THEN 1 ELSE 0 END) AS with_comments
        FROM posts
        GROUP BY group_url
        ORDER BY post_count DESC
        """
    ).fetchall()

    print("=== Cached Posts Coverage (Asia/Bangkok +0700) ===")
    for gurl, gname, cnt, oldest, newest, w_comm in rows:
        print(f"- {gname or gurl} ({gurl})")
        print(f"  Unique posts: {cnt} | Range: {oldest} .. {newest} | Posts with commentsCount>0: {w_comm}")

    r_row = conn.execute(
        """
        SELECT COUNT(*), MIN(listed_at), MAX(listed_at)
        FROM roomers_listings
        """
    ).fetchone()
    if r_row and r_row[0]:
        _, r_oldest = parse_utc_to_bkk(r_row[1])
        _, r_newest = parse_utc_to_bkk(r_row[2])
        print(f"- Roomers (https://roomers.website/)")
        print(f"  Unique listings: {r_row[0]} | listed_at range: {r_oldest} .. {r_newest}")

    m_cnt = conn.execute("SELECT COUNT(*) FROM marketplace_listings").fetchone()[0]
    if m_cnt:
        print(f"- Facebook Marketplace (Apify)")
        print(f"  Unique listings: {m_cnt}")

    t_row = conn.execute("SELECT COUNT(*), MIN(date_posted), MAX(date_posted) FROM telavivsublets_listings").fetchone()
    if t_row and t_row[0]:
        _, t_oldest = parse_utc_to_bkk(t_row[1])
        _, t_newest = parse_utc_to_bkk(t_row[2])
        print(f"- TelAvivSublets (https://www.telavivsublets.com/)")
        print(f"  Unique listings: {t_row[0]} | date range: {t_oldest} .. {t_newest}")

    s_row = conn.execute("SELECT COUNT(*), MIN(created_at), MAX(created_at) FROM subletle_listings").fetchone()
    if s_row and s_row[0]:
        _, s_oldest = parse_utc_to_bkk(s_row[1])
        _, s_newest = parse_utc_to_bkk(s_row[2])
        print(f"- Subletle (https://www.subletle.com/)")
        print(f"  Unique listings: {s_row[0]} | created_at range: {s_oldest} .. {s_newest}")

    log_path = Path(args.log)
    if log_path.exists():
        log_data = json.loads(log_path.read_text(encoding="utf-8"))
        entries = log_data.get("entries", [])
        total_cost = sum(e["cost_usd_estimate"] for e in entries if isinstance(e.get("cost_usd_estimate"), (int, float)))
        tlv_cost = sum(
            e["cost_usd_estimate"]
            for e in entries
            if isinstance(e.get("cost_usd_estimate"), (int, float))
            and ("telaviv" in str(e.get("raw_data_file", "")).lower() or "tel aviv" in str(e.get("group_name", "")).lower())
        )
        print(f"\n=== Scrape Log Summary ({len(entries)} entries) ===")
        print(f"Total logged cost estimate: ${total_cost:.3f} (Tel Aviv runs: ${tlv_cost:.3f})")
        for e in entries:
            avail = e.get("raw_data_available", False)
            print(f"  [{e.get('status')}] {e.get('run_id')} | {e.get('group_name') or e.get('group_url')} | posts={e.get('post_count')} | cost=${e.get('cost_usd_estimate')} | raw_available={avail}")


def cmd_query(args: argparse.Namespace) -> None:
    conn = sqlite3.connect(args.db)
    init_db(conn)
    sql = "SELECT post_id, group_url, group_name, url, author_name, posted_at_utc, posted_at_bkk, text, raw_json FROM posts WHERE 1=1"
    params: list = []
    if args.group:
        sql += " AND (LOWER(group_url) LIKE ? OR LOWER(group_name) LIKE ?)"
        g = f"%{args.group.lower()}%"
        params.extend([g, g])
    if args.since:
        sql += " AND posted_at_utc >= ?"
        params.append(args.since)
    if args.until:
        sql += " AND posted_at_utc <= ?"
        params.append(args.until)
    sql += " ORDER BY posted_at_utc DESC"

    rows = conn.execute(sql, params).fetchall()
    pattern = None
    if args.contains:
        try:
            pattern = re.compile(args.contains, re.IGNORECASE)
        except re.error:
            pattern = None

    matched_rows = []
    for row in rows:
        text = row[7] or ""
        if args.contains:
            if pattern is not None:
                if not pattern.search(text):
                    continue
            elif args.contains.lower() not in text.lower():
                continue
        matched_rows.append(row)

    print(f"Matched {len(matched_rows)} cached posts")
    for row in matched_rows[: args.limit]:
        _, gurl, _, url, author, _, bkk, text, _ = row
        snippet = text.replace("\n", " ")[:120]
        print(f"  {bkk} | {author} | {url} | {snippet}")

    if args.export_json:
        exported = [json.loads(r[8]) for r in matched_rows]
        Path(args.export_json).write_text(json.dumps(exported, ensure_ascii=False, indent=1), encoding="utf-8")
        print(f"Exported {len(exported)} raw posts to {args.export_json}")


def load_apify_token() -> str:
    token = os.environ.get("APIFY_TOKEN") or os.environ.get("APIFY_API_TOKEN")
    if token:
        return token.strip()
    env_file = Path(".env")
    if env_file.exists():
        for line in env_file.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            k, v = line.split("=", 1)
            if k.strip() in ("APIFY_TOKEN", "APIFY_API_TOKEN") and v.strip():
                return v.strip().strip('"').strip("'")
    raise RuntimeError("APIFY_TOKEN is not set in environment or .env")


def apify_request(method: str, path: str, token: str, payload: dict | None = None, query: dict | None = None):
    url = f"https://api.apify.com/v2/{path.lstrip('/')}"
    if query:
        url += "?" + urllib.parse.urlencode(query)
    headers = {"Authorization": f"Bearer {token}", "Content-Type": "application/json"}
    data = json.dumps(payload).encode("utf-8") if payload is not None else None
    last_err = None
    for attempt in range(4):
        req = urllib.request.Request(url, data=data, headers=headers, method=method)
        try:
            with urllib.request.urlopen(req, timeout=60) as resp:
                return json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as e:
            last_err = e
            if e.code in (429, 500, 502, 503, 504) and attempt < 3:
                time.sleep(2 * (attempt + 1))
                continue
            raise
        except (urllib.error.URLError, TimeoutError) as e:
            last_err = e
            if attempt < 3:
                time.sleep(2 * (attempt + 1))
                continue
            raise
    raise last_err


def cmd_fetch(args: argparse.Namespace) -> None:
    token = load_apify_token()
    actor_id = ACTORS[args.mode]

    if args.mode == "groups":
        if not args.group_urls:
            raise ValueError("--group-urls is required in groups mode")
        actor_input = {
            "startUrls": [{"url": u} for u in args.group_urls],
            "resultsLimit": args.results_limit,
            "viewOption": "CHRONOLOGICAL",
        }
        if args.newer_than:
            actor_input["onlyPostsNewerThan"] = args.newer_than
    elif args.mode == "marketplace":
        preset = getattr(args, "marketplace_preset", None)
        if preset == "givatayim":
            args.group_urls = list(DEFAULT_GIVATAYIM_MARKETPLACE_URLS)
        elif not args.group_urls or preset == "telaviv":
            args.group_urls = list(DEFAULT_TLV_MARKETPLACE_URLS)
        actor_input = {
            "startUrls": [{"url": u} for u in args.group_urls],
            "resultsLimit": args.results_limit,
            "includeListingDetails": True,
        }
    else:
        if not args.queries:
            raise ValueError("--queries is required in discover mode")
        actor_input = {
            "queries": args.queries,
            "resultsPerQuery": args.results_limit,
        }

    run_resp = apify_request(
        "POST",
        f"acts/{actor_id}/runs",
        token,
        payload=actor_input,
        query={"maxTotalChargeUsd": args.max_usd},
    )
    run_data = run_resp["data"]
    run_id = run_data["id"]
    print(f"Started Apify run {run_id} (actor {actor_id}, maxTotalChargeUsd={args.max_usd})")

    while True:
        status_resp = apify_request("GET", f"actor-runs/{run_id}", token)
        run_data = status_resp["data"]
        status = run_data.get("status")
        if status in ("SUCCEEDED", "FAILED", "ABORTED", "TIMED-OUT"):
            break
        time.sleep(5)

    dataset_id = run_data.get("defaultDatasetId")
    items = []
    if dataset_id:
        items = apify_request("GET", f"datasets/{dataset_id}/items", token, query={"format": "json"})

    prefix = args.label or (
        "discovery" if args.mode == "discover"
        else "marketplace" if args.mode == "marketplace"
        else "fb-group"
    )
    out_file = Path(args.dir) / f"{prefix}-apify-{run_id}.json"
    out_file.parent.mkdir(parents=True, exist_ok=True)
    out_file.write_text(json.dumps(items, ensure_ascii=False, indent=1), encoding="utf-8")

    now_bkk = datetime.datetime.now(BKK_TZ).strftime("%Y-%m-%d %H:%M:%S +0700")
    # Fetch fresh run metadata for accurate usageTotalUsd
    try:
        run_data = apify_request("GET", f"actor-runs/{run_id}", token)["data"]
    except Exception:
        pass
    cost = run_data.get("usageTotalUsd")
    if cost is None or cost == 0:
        stats = run_data.get("stats") or {}
        cost = run_data.get("usageUsd") or stats.get("computeUnits")
    if cost is None:
        cost = round(0.001 + len(items) * 0.005, 3)

    log_path = Path(args.log)
    if log_path.exists():
        log_data = json.loads(log_path.read_text(encoding="utf-8"))
    else:
        log_data = {"entries": []}

    times = sorted(parse_utc_to_bkk(it.get("time"))[1] for it in items if isinstance(it, dict) and it.get("time"))
    entry = {
        "group_url": ", ".join(args.group_urls) if args.group_urls else "(discovery)",
        "group_name": args.label or prefix,
        "method": "apify",
        "actor_id": actor_id,
        "run_id": run_id,
        "scraped_at": now_bkk,
        "requested_range": f"onlyPostsNewerThan={args.newer_than}, resultsLimit={args.results_limit}, maxTotalChargeUsd={args.max_usd}",
        "post_count": len(items),
        "oldest_post": times[0] if times else None,
        "newest_post": times[-1] if times else None,
        "comments_included": "yes (topComments, partial)" if args.mode == "groups" else "n/a",
        "cost_usd_estimate": cost,
        "raw_data_file": str(out_file),
        "raw_data_available": True,
        "status": "ok" if run_data.get("status") == "SUCCEEDED" else str(run_data.get("status")).lower(),
        "reason": None,
    }
    log_data.setdefault("entries", []).append(entry)
    log_path.write_text(json.dumps(log_data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    conn = sqlite3.connect(args.db)
    init_db(conn)
    ingest_runs(conn, log_path)
    if args.mode == "groups":
        ingest_raw_files(conn, Path(args.dir), [out_file])
    elif args.mode == "marketplace":
        ingest_marketplace_files(conn, Path(args.dir), [out_file])
    print(f"Finished {run_id}: status={run_data.get('status')}, items={len(items)}, cost=${cost}, saved={out_file}")


def cmd_fetch_roomers(args: argparse.Namespace) -> None:
    endpoint = "https://roomers.website/api/apps/689675fcca4cdeaf9b3887e3/functions/searchSublets"
    now_dt = datetime.datetime.now(BKK_TZ)
    stamp = now_dt.strftime("%Y%m%d-%H%M%S")
    now_bkk = now_dt.strftime("%Y-%m-%d %H:%M:%S +0700")

    seen: dict[str, dict] = {}
    page = 1
    while True:
        payload = json.dumps(
            {"filters": {}, "sort": "newest", "page": page, "limit": args.limit, "include_pins": False}
        ).encode("utf-8")
        req = urllib.request.Request(
            endpoint,
            data=payload,
            headers={"Content-Type": "application/json", "User-Agent": "Mozilla/5.0"},
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=25) as resp:
            data = json.loads(resp.read().decode("utf-8"))
        results = data.get("results") or []
        if not results:
            break
        for item in results:
            if isinstance(item, dict) and item.get("id"):
                seen[str(item["id"])] = item
        if not data.get("has_more"):
            break
        page += 1
        time.sleep(0.25)

    items = list(seen.values())
    out_file = Path(args.dir) / f"roomers-api-{stamp}.json"
    out_file.parent.mkdir(parents=True, exist_ok=True)
    out_file.write_text(json.dumps(items, ensure_ascii=False, indent=1), encoding="utf-8")

    listed_bkk = sorted(parse_utc_to_bkk(it.get("listed_at"))[1] for it in items if it.get("listed_at"))
    log_path = Path(args.log)
    log_data = json.loads(log_path.read_text(encoding="utf-8")) if log_path.exists() else {"entries": []}
    run_id = f"roomers-{stamp}"
    entry = {
        "group_url": "https://roomers.website/",
        "group_name": "Roomers (roomers.website)",
        "method": "roomers_api",
        "actor_id": "direct-roomers-searchSublets",
        "run_id": run_id,
        "scraped_at": now_bkk,
        "requested_range": f"all active listings (sort=newest, limit={args.limit}/page, {page} pages)",
        "post_count": len(items),
        "oldest_post": listed_bkk[0] if listed_bkk else None,
        "newest_post": listed_bkk[-1] if listed_bkk else None,
        "comments_included": "n/a",
        "cost_usd_estimate": 0.0,
        "raw_data_file": str(out_file),
        "raw_data_available": True,
        "status": "ok",
        "reason": None,
    }
    log_data.setdefault("entries", []).append(entry)
    log_path.write_text(json.dumps(log_data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    conn = sqlite3.connect(args.db)
    init_db(conn)
    ingest_runs(conn, log_path)
    _, upserted = ingest_roomers_files(conn, Path(args.dir), [out_file], scraped_at=now_bkk)
    print(f"Fetched {len(items)} unique Roomers listings across {page} pages -> {out_file} ({upserted} upserted into SQLite)")


def cmd_fetch_telavivsublets(args: argparse.Namespace) -> None:
    url = "https://www.telavivsublets.com/"
    now_dt = datetime.datetime.now(BKK_TZ)
    stamp = now_dt.strftime("%Y%m%d-%H%M%S")
    now_bkk = now_dt.strftime("%Y-%m-%d %H:%M:%S +0700")

    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    body = urllib.request.urlopen(req, timeout=25).read().decode("utf-8", errors="replace")
    m = re.search(r'<script id="__NEXT_DATA__"[^>]*>(.*?)</script>', body, re.S)
    if not m:
        raise RuntimeError("Could not find __NEXT_DATA__ on telavivsublets.com")
    nd = json.loads(m.group(1))
    items = (nd.get("props") or {}).get("pageProps", {}).get("initialRentals") or []

    out_file = Path(args.dir) / f"telavivsublets-api-{stamp}.json"
    out_file.parent.mkdir(parents=True, exist_ok=True)
    out_file.write_text(json.dumps(items, ensure_ascii=False, indent=1), encoding="utf-8")

    dates_bkk = sorted(parse_utc_to_bkk(it.get("date"))[1] for it in items if isinstance(it, dict) and it.get("date"))
    log_path = Path(args.log)
    log_data = json.loads(log_path.read_text(encoding="utf-8")) if log_path.exists() else {"entries": []}
    entry = {
        "group_url": url,
        "group_name": "TelAvivSublets (telavivsublets.com)",
        "method": "telavivsublets_ssr",
        "actor_id": "direct-telavivsublets-nextdata",
        "run_id": f"telavivsublets-{stamp}",
        "scraped_at": now_bkk,
        "requested_range": "SSR initialRentals snapshot",
        "post_count": len(items),
        "oldest_post": dates_bkk[0] if dates_bkk else None,
        "newest_post": dates_bkk[-1] if dates_bkk else None,
        "comments_included": "n/a",
        "cost_usd_estimate": 0.0,
        "raw_data_file": str(out_file),
        "raw_data_available": True,
        "status": "ok",
        "reason": None,
    }
    log_data.setdefault("entries", []).append(entry)
    log_path.write_text(json.dumps(log_data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    conn = sqlite3.connect(args.db)
    init_db(conn)
    ingest_runs(conn, log_path)
    _, upserted = ingest_telavivsublets_files(conn, Path(args.dir), [out_file])
    print(f"Fetched {len(items)} TelAvivSublets listings -> {out_file} ({upserted} upserted into SQLite)")


def cmd_fetch_subletle(args: argparse.Namespace) -> None:
    url = "https://www.subletle.com/api/listings"
    now_dt = datetime.datetime.now(BKK_TZ)
    stamp = now_dt.strftime("%Y%m%d-%H%M%S")
    now_bkk = now_dt.strftime("%Y-%m-%d %H:%M:%S +0700")

    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    data = json.loads(urllib.request.urlopen(req, timeout=25).read().decode("utf-8", errors="replace"))
    items = data.get("listings") or []

    out_file = Path(args.dir) / f"subletle-api-{stamp}.json"
    out_file.parent.mkdir(parents=True, exist_ok=True)
    out_file.write_text(json.dumps(items, ensure_ascii=False, indent=1), encoding="utf-8")

    dates_bkk = sorted(parse_utc_to_bkk(it.get("created_at"))[1] for it in items if isinstance(it, dict) and it.get("created_at"))
    log_path = Path(args.log)
    log_data = json.loads(log_path.read_text(encoding="utf-8")) if log_path.exists() else {"entries": []}
    entry = {
        "group_url": "https://www.subletle.com/",
        "group_name": "Subletle (subletle.com)",
        "method": "subletle_api",
        "actor_id": "direct-subletle-listings",
        "run_id": f"subletle-{stamp}",
        "scraped_at": now_bkk,
        "requested_range": "GET /api/listings active snapshot",
        "post_count": len(items),
        "oldest_post": dates_bkk[0] if dates_bkk else None,
        "newest_post": dates_bkk[-1] if dates_bkk else None,
        "comments_included": "n/a",
        "cost_usd_estimate": 0.0,
        "raw_data_file": str(out_file),
        "raw_data_available": True,
        "status": "ok",
        "reason": None,
    }
    log_data.setdefault("entries", []).append(entry)
    log_path.write_text(json.dumps(log_data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    conn = sqlite3.connect(args.db)
    init_db(conn)
    ingest_runs(conn, log_path)
    _, upserted = ingest_subletle_files(conn, Path(args.dir), [out_file])
    print(f"Fetched {len(items)} Subletle listings -> {out_file} ({upserted} upserted into SQLite)")


def cmd_ocr_images(args: argparse.Namespace) -> None:
    import ocr_images

    ocr_images.run_ocr(
        db_path=args.db,
        force=args.force,
        max_images=args.max_images,
    )


def _first(d: dict, *keys, default=None):
    for k in keys:
        v = d.get(k)
        if v not in (None, "", [], {}):
            return v
    return default


def _to_float(val) -> float | None:
    if val is None or isinstance(val, bool):
        return None
    if isinstance(val, (int, float)):
        return float(val)
    m = re.search(r"[\d,]+(?:\.\d+)?", str(val).replace(",", ""))
    return float(m.group(0)) if m else None


def _run_apify_actor(actor_id: str, actor_input: dict, max_usd: float) -> tuple[str, dict, list[dict]]:
    token = load_apify_token()
    run_resp = apify_request(
        "POST",
        f"acts/{actor_id}/runs",
        token,
        payload=actor_input,
        query={"maxTotalChargeUsd": max_usd},
    )
    run_data = run_resp["data"]
    run_id = run_data["id"]
    print(f"Started Apify run {run_id} (actor {actor_id}, maxTotalChargeUsd={max_usd})", flush=True)
    while True:
        run_data = apify_request("GET", f"actor-runs/{run_id}", token)["data"]
        if run_data.get("status") in ("SUCCEEDED", "FAILED", "ABORTED", "TIMED-OUT"):
            break
        time.sleep(5)
    dataset_id = run_data.get("defaultDatasetId")
    items: list[dict] = []
    if dataset_id:
        items = apify_request("GET", f"datasets/{dataset_id}/items", token, query={"format": "json"}) or []
    try:
        run_data = apify_request("GET", f"actor-runs/{run_id}", token)["data"]
    except Exception:
        pass
    return run_id, run_data, items


def _append_scrape_log(log_path: Path, entry: dict) -> None:
    log_data = json.loads(log_path.read_text(encoding="utf-8")) if log_path.exists() else {"entries": []}
    log_data.setdefault("entries", []).append(entry)
    log_path.write_text(json.dumps(log_data, ensure_ascii=False, indent=2), encoding="utf-8")


def ingest_yad2_items(conn: sqlite3.Connection, items: list[dict], source_file: str, run_id: str, scraped_at: str) -> int:
    count = 0
    for it in items:
        if not isinstance(it, dict):
            continue
        lid = str(_first(it, "token", "id", "itemId", "adNumber", default=""))
        url = str(_first(it, "url", "link", "listingUrl", default=""))
        if not lid and url:
            m = re.search(r"/item/([A-Za-z0-9]+)", url)
            lid = m.group(1) if m else url
        if not lid:
            continue
        if not url:
            url = f"https://www.yad2.co.il/realestate/item/{lid}"
        addr = it.get("address") if isinstance(it.get("address"), dict) else {}
        city = str(_first(it, "city", "cityName", default=_first(addr, "city", "cityName", default="")) or "")
        nb = str(_first(it, "neighborhood", "neighbourhood", "neighborhoodName", default=_first(addr, "neighborhood", "neighbourhood", default="")) or "")
        street = str(_first(it, "street", "streetName", default=_first(addr, "street", "streetName", default="")) or "")
        if not street and isinstance(addr.get("text"), str):
            street = addr["text"]
        title = str(_first(it, "title", "heading", default=f"{city} {nb}".strip()) or "")
        rooms = _to_float(_first(it, "rooms", "roomsCount", "numRooms"))
        price_val = _to_float(_first(it, "price", "priceIls", "priceNIS", "monthlyPrice"))
        price_ils = int(round(price_val)) if price_val is not None else None
        floor_val = _first(it, "floor", "floorNumber")
        floor_s = str(floor_val) if floor_val is not None else ""
        sqm = _to_float(_first(it, "squareMeters", "builtSquareMeters", "area", "size"))
        ent = str(_first(it, "entranceDate", "dateAdded", "entryDate", "availableFrom", default="") or "")
        desc = str(_first(it, "description", "infoText", "text", default="") or "")
        contact = it.get("contact") if isinstance(it.get("contact"), dict) else {}
        seller_name = str(_first(it, "contactName", "sellerName", default=_first(contact, "name", default="")) or "")
        phone = str(_first(it, "contactPhone", "phone", "phoneNumber", "sellerPhone", default=_first(contact, "phone", "phones", default="")) or "")
        if isinstance(it.get("phones"), list) and it["phones"] and not phone:
            phone = str(it["phones"][0])
        raw_imgs = _first(it, "images", "photos", "imageUrls", default=[])
        imgs = []
        if isinstance(raw_imgs, list):
            for im in raw_imgs:
                if isinstance(im, str) and im.startswith("http"):
                    imgs.append(im)
                elif isinstance(im, dict):
                    u_im = _first(im, "src", "url", "image", "large", "uri")
                    if isinstance(u_im, str) and u_im.startswith("http"):
                        imgs.append(u_im)
        if it.get("imageUrl") and isinstance(it["imageUrl"], str) and it["imageUrl"].startswith("http") and it["imageUrl"] not in imgs:
            imgs.insert(0, it["imageUrl"])
        posted_at = str(_first(it, "publishedAt", "updatedAt", "createdAt", "date", default="") or "")
        conn.execute(
            """
            INSERT OR REPLACE INTO yad2_listings (
                listing_id, url, title, city, neighborhood, street, rooms, price_ils,
                floor, sqm, entrance_date, description, seller_name, phone, images_json,
                posted_at, scraped_at, source_file, run_id, raw_json
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                lid, url, title, city, nb, street, rooms, price_ils,
                floor_s, sqm, ent, desc, seller_name, phone, json.dumps(imgs, ensure_ascii=False),
                posted_at, scraped_at, source_file, run_id, json.dumps(it, ensure_ascii=False),
            ),
        )
        count += 1
    conn.commit()
    return count


def ingest_airbnb_items(
    conn: sqlite3.Connection,
    items: list[dict],
    source_file: str,
    run_id: str,
    scraped_at: str,
    checkin: str = "2027-01-04",
    checkout: str = "2027-01-22",
    default_currency: str = "USD",
    fx_usd_to_ils: float = 3.65,
) -> int:
    nights = 20
    try:
        d0 = datetime.date.fromisoformat(checkin)
        d1 = datetime.date.fromisoformat(checkout)
        if (d1 - d0).days > 0:
            nights = (d1 - d0).days
    except Exception:
        pass
    count = 0
    for it in items:
        if not isinstance(it, dict):
            continue
        lid = str(_first(it, "id", "listingId", "room_id", "roomId", default=""))
        url = str(_first(it, "propertyUrl", "url", "listingUrl", "link", default=""))
        if not lid and url:
            m = re.search(r"/rooms/(\d+)", url)
            lid = m.group(1) if m else url
        if not lid:
            continue
        if not url:
            url = f"https://www.airbnb.com/rooms/{lid}?check_in={checkin}&check_out={checkout}&adults=2&children=2"
        elif "check_in=" not in url:
            sep = "&" if "?" in url else "?"
            url = f"{url}{sep}check_in={checkin}&check_out={checkout}&adults=2&children=2"

        raw_title = str(_first(it, "name", "title", "listingName", default="") or "")
        subtitle = str(it.get("subtitle") or "")
        title = f"{raw_title} — {subtitle}".strip(" —") if subtitle and subtitle not in raw_title else raw_title
        loc_obj = it.get("location") if isinstance(it.get("location"), dict) else {}
        coords = it.get("coordinates") if isinstance(it.get("coordinates"), dict) else {}
        city = str(_first(it, "city", "locationName", default=_first(loc_obj, "city", "name", default="")) or "")
        if not city and raw_title:
            m_city = re.search(r"\bin\s+(.+)$", raw_title, re.I)
            if m_city:
                city = m_city.group(1).strip()
        nb = str(_first(it, "neighborhood", "neighbourhood", "locationSubtitle", default=_first(loc_obj, "neighborhood", default="")) or "")
        lat = _to_float(_first(it, "lat", "latitude", default=_first(coords, "latitude", "lat", default=_first(loc_obj, "lat", "latitude"))))
        lng = _to_float(_first(it, "lng", "lon", "longitude", default=_first(coords, "longitude", "lng", "lon", default=_first(loc_obj, "lng", "longitude"))))
        room_type = str(_first(it, "roomType", "room_type", "propertyType", "type", default="") or "")
        if not room_type and raw_title:
            m_rt = re.search(r"^(.+?)\s+in\s+", raw_title, re.I)
            if m_rt:
                room_type = m_rt.group(1).strip()
        bedrooms = int(_to_float(_first(it, "bedrooms", "bedroomCount", "numBedrooms")) or 0) or None
        beds = int(_to_float(_first(it, "beds", "bedCount", "numBeds")) or 0) or None
        bathrooms = _to_float(_first(it, "bathrooms", "bathroomCount", "baths"))
        bed_info = str(it.get("bedInfo") or "")
        if bed_info:
            if bedrooms is None:
                m_br = re.search(r"(\d+)\s*bedroom", bed_info, re.I)
                if m_br:
                    bedrooms = int(m_br.group(1))
            if beds is None:
                m_bd = re.search(r"(\d+)\s*(?:queen|king|double|single|sofa|twin|full|bunk)?\s*bed(?!room)", bed_info, re.I)
                if m_bd:
                    beds = int(m_bd.group(1))
            if bathrooms is None:
                m_ba = re.search(r"(\d+(?:\.\d+)?)\s*bath", bed_info, re.I)
                if m_ba:
                    bathrooms = float(m_ba.group(1))
        max_guests = int(_to_float(_first(it, "personCapacity", "maxGuests", "guests", "accommodates")) or 0) or None

        # Price parsing across curious_coder & tri_angle formats
        price_obj = it.get("price") if isinstance(it.get("price"), dict) else {}
        curr = str(_first(price_obj, "currency", default=_first(it, "currency", default=default_currency)) or default_currency).upper()
        total_val = _to_float(_first(price_obj, "total", "totalPrice", "amount", "discountedPrice"))
        nightly_val = _to_float(_first(price_obj, "rate", "pricePerNight", "nightly", "unit"))
        if isinstance(it.get("price"), (int, float, str)):
            raw_ps = str(it.get("price"))
            if "₪" in raw_ps or "ILS" in raw_ps.upper():
                curr = "ILS"
            elif "$" in raw_ps:
                curr = "USD"
            raw_p = _to_float(raw_ps)
            pq = str(it.get("priceQualifier") or "").lower()
            if raw_p:
                if "night" in pq and "for " not in pq:
                    nightly_val = raw_p
                else:
                    total_val = raw_p
        if total_val is None and isinstance(price_obj.get("breakDown"), dict):
            bd = price_obj["breakDown"]
            bt = bd.get("total") or bd.get("basePrice")
            if isinstance(bt, dict):
                total_val = _to_float(bt.get("price") or bt.get("amount"))
        if total_val is None and isinstance(price_obj.get("price"), (str, int, float)):
            p_str = str(price_obj.get("price"))
            if "₪" in p_str or "ILS" in p_str.upper():
                curr = "ILS"
            elif "$" in p_str:
                curr = "USD"
            total_val = _to_float(p_str)
            if total_val and "night" in str(price_obj.get("qualifier", "")).lower():
                nightly_val, total_val = total_val, None
        if total_val is None and nightly_val is not None:
            total_val = nightly_val * nights
        if nightly_val is None and total_val is not None:
            nightly_val = total_val / nights

        fx = 1.0 if curr in ("ILS", "NIS", "₪") else fx_usd_to_ils
        listed_total_ils = round(total_val * fx, 0) if total_val is not None else None
        listed_monthly_ils = round(listed_total_ils * 30.0 / nights, 0) if listed_total_ils is not None else None
        direct_total_ils = round(listed_total_ils * 0.80, 0) if listed_total_ils is not None else None
        direct_monthly_ils = round(listed_monthly_ils * 0.80, 0) if listed_monthly_ils is not None else None
        direct_nightly_ils = round(direct_total_ils / nights, 0) if direct_total_ils is not None else None

        desc = str(_first(it, "description", "summary", "subtitle", "text", default="") or "")
        if bed_info and bed_info not in desc:
            desc = f"{bed_info}\n{desc}".strip()
        if it.get("originalPrice"):
            desc = f"{desc}\nOriginal Airbnb price (before Airbnb discount): {it['originalPrice']}".strip()
        if isinstance(it.get("subDescription"), dict):
            items_sd = it["subDescription"].get("items") or []
            if items_sd:
                desc = (desc + "\n" + " · ".join(str(x) for x in items_sd)).strip()
        raw_imgs = _first(it, "images", "photos", "thumbnail", default=[])
        imgs = []
        if isinstance(raw_imgs, str) and raw_imgs.startswith("http"):
            imgs.append(raw_imgs)
        elif isinstance(raw_imgs, list):
            for im in raw_imgs:
                if isinstance(im, str) and im.startswith("http"):
                    imgs.append(im)
                elif isinstance(im, dict):
                    u_im = _first(im, "imageUrl", "url", "uri", "src")
                    if isinstance(u_im, str) and u_im.startswith("http"):
                        imgs.append(u_im)
        if it.get("thumbnail") and isinstance(it["thumbnail"], str) and it["thumbnail"].startswith("http") and it["thumbnail"] not in imgs:
            imgs.insert(0, it["thumbnail"])

        host_obj = it.get("host") if isinstance(it.get("host"), dict) else {}
        host_name = str(_first(it, "hostName", default=_first(host_obj, "name", default="")) or "")
        rating = _to_float(_first(it, "starRating", "rating", "stars", "avgRating"))
        if isinstance(it.get("rating"), dict):
            rating = _to_float(it["rating"].get("guestSatisfaction") or it["rating"].get("value"))
        reviews_count = int(_to_float(_first(it, "reviewsCount", "numberOfReviews", "reviews")) or 0) or None

        conn.execute(
            """
            INSERT OR REPLACE INTO airbnb_listings (
                listing_id, url, title, city, neighborhood, room_type, bedrooms, beds, bathrooms, max_guests,
                lat, lng, checkin, checkout, nights, listed_currency, listed_total, listed_nightly, fx_to_ils,
                listed_total_ils, listed_monthly_ils, direct_total_ils, direct_monthly_ils, direct_nightly_ils,
                description, images_json, host_name, rating, reviews_count, scraped_at, source_file, run_id, raw_json
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                lid, url, title, city, nb, room_type, bedrooms, beds, bathrooms, max_guests,
                lat, lng, checkin, checkout, nights, curr, total_val, nightly_val, fx,
                listed_total_ils, listed_monthly_ils, direct_total_ils, direct_monthly_ils, direct_nightly_ils,
                desc, json.dumps(imgs, ensure_ascii=False), host_name, rating, reviews_count,
                scraped_at, source_file, run_id, json.dumps(it, ensure_ascii=False),
            ),
        )
        count += 1
    conn.commit()
    return count


def cmd_fetch_yad2(args: argparse.Namespace) -> None:
    actor_id = ACTORS["yad2"]
    actor_input = {
        "dealType": "rent",
        "locations": ["Tel Aviv", "Givatayim", "Ramat Gan"],
        "searchQueries": ["סאבלט", "סבלט", "טווח קצר", "תקופה קצרה"],
        "sellerType": "private",
        "minRooms": 3,
        "maxPrice": 17000,
        "maxItems": args.max_items,
        "maxItemsPerQuery": 80,
        "extractDetails": True,
        "includeContacts": not args.no_contacts,
    }
    run_id, run_data, items = _run_apify_actor(actor_id, actor_input, args.max_usd)
    out_file = Path(args.dir) / f"yad2-apify-{run_id}.json"
    out_file.parent.mkdir(parents=True, exist_ok=True)
    out_file.write_text(json.dumps(items, ensure_ascii=False, indent=1), encoding="utf-8")
    now_bkk = datetime.datetime.now(BKK_TZ).strftime("%Y-%m-%d %H:%M:%S +0700")
    cost = run_data.get("usageTotalUsd")
    conn = sqlite3.connect(args.db)
    init_db(conn)
    upserted = ingest_yad2_items(conn, items, str(out_file), run_id, now_bkk)
    conn.close()
    _append_scrape_log(Path(args.log), {
        "group_url": "https://www.yad2.co.il/realestate/rent",
        "group_name": "Yad2 Rent (Tel Aviv, Givatayim, Ramat Gan — private sublets)",
        "method": "apify",
        "actor_id": actor_id,
        "run_id": run_id,
        "scraped_at": now_bkk,
        "requested_range": f"locations=TLV/Givatayim/RG, queries=sublet/short-term, minRooms=3, maxPrice=17000, private, maxUsd={args.max_usd}",
        "post_count": len(items),
        "oldest_post": None,
        "newest_post": None,
        "comments_included": "n/a",
        "cost_usd_estimate": cost,
        "raw_data_file": str(out_file),
        "raw_data_available": True,
        "status": "ok" if run_data.get("status") == "SUCCEEDED" else str(run_data.get("status")),
        "reason": run_data.get("statusMessage"),
    })
    print(f"Finished Yad2 {run_id}: status={run_data.get('status')}, items={len(items)}, upserted={upserted}, cost=${cost}, saved={out_file}")


def cmd_fetch_airbnb(args: argparse.Namespace) -> None:
    checkin, checkout = args.checkin, args.checkout
    if args.fallback:
        actor_id = ACTORS["airbnb_triangle"]
        actor_input = {
            "locationQueries": ["Tel Aviv, Israel", "Givatayim, Israel", "Ramat Gan, Israel"],
            "checkIn": checkin,
            "checkOut": checkout,
            "adults": 2,
            "children": 2,
            "minBedrooms": 2,
            "currency": "ILS",
            "priceMax": 700,
            "maxResults": 250,
        }
        default_curr = "ILS"
    else:
        actor_id = ACTORS["airbnb"]
        urls = [
            f"https://www.airbnb.com/s/Tel-Aviv-Yafo--Israel/homes?checkin={checkin}&checkout={checkout}&adults=2&children=2&room_types%5B%5D=Entire%20home%2Fapt&min_bedrooms=2&price_max=200&currency=USD",
            f"https://www.airbnb.com/s/Givatayim--Israel/homes?checkin={checkin}&checkout={checkout}&adults=2&children=2&room_types%5B%5D=Entire%20home%2Fapt&min_bedrooms=2&price_max=200&currency=USD",
            f"https://www.airbnb.com/s/Ramat-Gan--Israel/homes?checkin={checkin}&checkout={checkout}&adults=2&children=2&room_types%5B%5D=Entire%20home%2Fapt&min_bedrooms=2&price_max=200&currency=USD",
        ]
        actor_input = {
            "urls": urls,
            "currency": "USD",
            "scrapeDetail": False,
            "checkInDate": checkin,
            "checkOutDate": checkout,
            "limitPerUrl": args.limit_per_url,
        }
        default_curr = "USD"
    run_id, run_data, items = _run_apify_actor(actor_id, actor_input, args.max_usd)
    out_file = Path(args.dir) / f"airbnb-apify-{run_id}.json"
    out_file.parent.mkdir(parents=True, exist_ok=True)
    out_file.write_text(json.dumps(items, ensure_ascii=False, indent=1), encoding="utf-8")
    now_bkk = datetime.datetime.now(BKK_TZ).strftime("%Y-%m-%d %H:%M:%S +0700")
    cost = run_data.get("usageTotalUsd")
    conn = sqlite3.connect(args.db)
    init_db(conn)
    upserted = ingest_airbnb_items(
        conn, items, str(out_file), run_id, now_bkk,
        checkin=checkin, checkout=checkout, default_currency=default_curr, fx_usd_to_ils=args.fx_rate,
    )
    conn.close()
    _append_scrape_log(Path(args.log), {
        "group_url": "https://www.airbnb.com/",
        "group_name": "Airbnb (Tel Aviv, Givatayim, Ramat Gan — Entire 2+BR, -20% direct rule)",
        "method": "apify",
        "actor_id": actor_id,
        "run_id": run_id,
        "scraped_at": now_bkk,
        "requested_range": f"{checkin}->{checkout}, 2A+2C, Entire home, min_bedrooms=2, curr={default_curr}, maxUsd={args.max_usd}",
        "post_count": len(items),
        "oldest_post": None,
        "newest_post": None,
        "comments_included": "n/a",
        "cost_usd_estimate": cost,
        "raw_data_file": str(out_file),
        "raw_data_available": True,
        "status": "ok" if run_data.get("status") == "SUCCEEDED" else str(run_data.get("status")),
        "reason": run_data.get("statusMessage"),
    })
    print(f"Finished Airbnb {run_id}: status={run_data.get('status')}, items={len(items)}, upserted={upserted}, cost=${cost}, saved={out_file}")


def cmd_import_har(args: argparse.Namespace) -> None:
    import har_parser

    har_paths = [Path(f) for f in args.files] if args.files else sorted(Path("import").glob("*.har"))
    if not har_paths:
        raise FileNotFoundError("No .har files specified or found in import/")
    results = har_parser.import_har_files(
        har_paths=har_paths,
        db_path=Path(args.db),
        fb_dir=Path(args.dir),
        log_path=Path(args.log),
    )
    print(json.dumps(results, ensure_ascii=False, indent=2))


def main() -> None:
    ap = argparse.ArgumentParser(description="Facebook group Apify cache manager")
    ap.add_argument("--db", default=str(DEFAULT_DB), help="SQLite cache path")
    ap.add_argument("--dir", default=str(DEFAULT_DIR), help="Cache directory")
    ap.add_argument("--log", default=str(DEFAULT_LOG), help="scrape-log.json path")
    sub = ap.add_subparsers(dest="cmd", required=True)

    p_imp = sub.add_parser("import", help="Import scrape-log.json and raw JSON files into SQLite")
    p_imp.set_defaults(func=cmd_import)

    p_cov = sub.add_parser("coverage", help="Show cached per-group coverage and cost summary")
    p_cov.set_defaults(func=cmd_coverage)

    p_q = sub.add_parser("query", help="Query cached posts and optionally export raw JSON")
    p_q.add_argument("--group", help="Filter by group URL or name substring")
    p_q.add_argument("--since", help="Minimum posted_at_utc (ISO)")
    p_q.add_argument("--until", help="Maximum posted_at_utc (ISO)")
    p_q.add_argument("--contains", help="Case-insensitive regex or substring on post text")
    p_q.add_argument("--limit", type=int, default=20, help="Max rows to print")
    p_q.add_argument("--export-json", help="Export matching raw post JSON array to file")
    p_q.set_defaults(func=cmd_query)

    p_f = sub.add_parser("fetch", help="Run Apify scraper and store results in cache")
    p_f.add_argument("--mode", choices=["groups", "discover", "marketplace"], default="groups")
    p_f.add_argument("--group-urls", nargs="+")
    p_f.add_argument("--marketplace-preset", choices=["telaviv", "givatayim"], help="Use built-in filtered Marketplace URLs")
    p_f.add_argument("--queries", nargs="+")
    p_f.add_argument("--newer-than", help="ISO date/datetime for onlyPostsNewerThan")
    p_f.add_argument("--results-limit", type=int, default=300)
    p_f.add_argument("--max-usd", type=float, required=True, help="Mandatory maxTotalChargeUsd cap")
    p_f.add_argument("--label", help="Filename/group label prefix")
    p_f.set_defaults(func=cmd_fetch)

    p_r = sub.add_parser("fetch-roomers", help="Fetch public Roomers listings without Apify and store in cache")
    p_r.add_argument("--limit", type=int, default=60, help="Results per page")
    p_r.set_defaults(func=cmd_fetch_roomers)

    p_t = sub.add_parser("fetch-telavivsublets", help="Fetch telavivsublets.com SSR listings without Apify")
    p_t.set_defaults(func=cmd_fetch_telavivsublets)

    p_s = sub.add_parser("fetch-subletle", help="Fetch subletle.com /api/listings without Apify")
    p_s.set_defaults(func=cmd_fetch_subletle)

    p_o = sub.add_parser("ocr-images", help="Run local Hebrew+English Tesseract OCR on captionless FB image posts")
    p_o.add_argument("--force", action="store_true", help="Re-OCR posts already present in post_image_ocr")
    p_o.add_argument("--max-images", type=int, default=5, help="Max images per post to OCR")
    p_o.set_defaults(func=cmd_ocr_images)

    p_h = sub.add_parser("import-har", help="Import Chrome sanitized .har Facebook group exports into cache")
    p_h.add_argument("files", nargs="*", help="Paths to .har files (defaults to import/*.har)")
    p_h.set_defaults(func=cmd_import_har)

    p_y = sub.add_parser("fetch-yad2", help="Fetch Yad2 rentals (city-level private sublets) via Apify")
    p_y.add_argument("--max-usd", type=float, default=1.0, help="Mandatory maxTotalChargeUsd cap")
    p_y.add_argument("--max-items", type=int, default=400)
    p_y.add_argument("--no-contacts", action="store_true", help="Disable seller-contact lookup")
    p_y.set_defaults(func=cmd_fetch_yad2)

    p_a = sub.add_parser("fetch-airbnb", help="Fetch Airbnb entire-home 2+BR listings (city-level) via Apify")
    p_a.add_argument("--checkin", default="2027-01-04", help="Check-in date YYYY-MM-DD")
    p_a.add_argument("--checkout", default="2027-01-22", help="Check-out date YYYY-MM-DD")
    p_a.add_argument("--max-usd", type=float, default=0.75, help="Mandatory maxTotalChargeUsd cap")
    p_a.add_argument("--limit-per-url", type=int, default=150)
    p_a.add_argument("--fallback", action="store_true", help="Use tri_angle/airbnb-scraper with native ILS")
    p_a.add_argument("--fx-rate", type=float, default=3.65, help="USD->ILS FX rate when currency is USD")
    p_a.set_defaults(func=cmd_fetch_airbnb)

    args = ap.parse_args()
    args.func(args)


if __name__ == "__main__":
    main()
