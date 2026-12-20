#!/usr/bin/env python3
"""Local interactive Tel Aviv Sublet Review Viewer backed by SQLite cache + telaviv-tracking.json."""
from __future__ import annotations

import argparse
import datetime
import json
import os
import re
import sqlite3
import tempfile
import threading
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import db_search
from telaviv_filter import extract_post_text, pid_of

TRACKING_PATH = Path("fb-search/telaviv-tracking.json")
DB_PATH = Path("fb-search/cache.sqlite")
BKK_TZ = datetime.timezone(datetime.timedelta(hours=7))
TRACKING_LOCK = threading.Lock()

TIER_A = {23, 24, 36, 28, 29, 34, 25, 30, 12, 13, 18, 39, 40, 43, 44}
TIER_B = {37, 11, 27, 22, 31, 26, 10}
TIER_C = {15, 16, 17, 19, 20, 21, 32, 33, 35, 38, 14}
TIER_ORDER = {"A": 0, "B": 1, "C": 2, "M": 3, "R": 4}

PHONE_RE = re.compile(r"(?:\+?972[\-\s]?|0)(5\d(?:[\-\s]?\d){7})\b")


def extract_phone(text: str) -> tuple[str | None, str | None]:
    m = PHONE_RE.search(text or "")
    if not m:
        return None, None
    digits = re.sub(r"\D+", "", m.group(1))
    if len(digits) != 9:
        return None, None
    return "0" + digits, "https://wa.me/972" + digits


def _collect_media_urls(items: list | None, urls: list[str]) -> None:
    for a in items or []:
        if not isinstance(a, dict):
            continue
        for cand in (
            (a.get("image") or {}).get("uri") if isinstance(a.get("image"), dict) else None,
            (a.get("photo_image") or {}).get("uri") if isinstance(a.get("photo_image"), dict) else None,
            a.get("thumbnail"),
        ):
            if isinstance(cand, str) and cand.startswith("http") and cand not in urls:
                urls.append(cand)


def extract_fb_images(raw: dict) -> list[str]:
    urls: list[str] = []
    _collect_media_urls(raw.get("attachments"), urls)
    sp = raw.get("sharedPost")
    if isinstance(sp, dict):
        _collect_media_urls(sp.get("attachments"), urls)
        _collect_media_urls(sp.get("media"), urls)
    return urls


def lookup_cache(conn: sqlite3.Connection, entry: dict) -> dict:
    urls = [entry.get("permalink")] + (entry.get("duplicate_permalinks") or [])
    urls = [u for u in urls if u]

    full_text = ""
    title = ""
    images: list[str] = []
    phone_candidates = [entry.get("poster") or "", entry.get("summary") or ""]
    meta: dict = {}

    for u in urls:
        if "roomers.website" in u:
            row = conn.execute("SELECT title, description, location, primary_main_area_label, official_neighbourhood_name, rooms, bedrooms, max_guests, available_from, available_until, price, pricing_method, contact_phone, raw_json FROM roomers_listings WHERE url = ?", (u,)).fetchone()
            if row:
                raw = json.loads(row[13])
                title = row[0] or title
                if not full_text:
                    full_text = row[1] or ""
                for img in raw.get("images") or []:
                    if isinstance(img, str) and img.startswith("http") and img not in images:
                        images.append(img)
                if row[12]:
                    phone_candidates.insert(0, str(row[12]))
                meta.setdefault("area", f"{row[3] or ''} / {row[4] or ''} ({row[2] or ''})".strip(" /()"))
                meta.setdefault("size", f"{row[5]}r / {row[6]}BR / max_guests={row[7]}")
                meta.setdefault("dates", f"{row[8] or '?'} → {row[9] or '?'}")
                meta.setdefault("price", f"{row[10]} ₪ ({row[11]})")
        elif "subletle.com" in u:
            row = conn.execute("SELECT raw_json FROM subletle_listings WHERE url = ?", (u,)).fetchone()
            if row:
                raw = json.loads(row[0])
                if not full_text:
                    full_text = "\n\n".join(p for p in [raw.get("description"), raw.get("notes")] if p)
                for img in raw.get("photos") or ([raw.get("img")] if raw.get("img") else []):
                    if isinstance(img, str) and img.startswith("http") and img not in images:
                        images.append(img)
                if raw.get("phone"):
                    phone_candidates.insert(0, str(raw["phone"]))
                meta.setdefault("area", f"{raw.get('city') or ''} {raw.get('neighborhood') or ''} {raw.get('street') or ''}".strip())
                meta.setdefault("dates", raw.get("dates") or f"{raw.get('start_date') or '?'} → {raw.get('end_date') or '?'}")
                meta.setdefault("price", f"{raw.get('period_price') or raw.get('price') or '?'} ₪")
        elif "telavivsublets.com" in u:
            row = conn.execute("SELECT raw_content, neighborhood, street, rooms, start_date, end_date, price_per_month, price_per_night, raw_json FROM telavivsublets_listings WHERE url = ? OR original_url = ?", (u, u)).fetchone()
            if row:
                raw = json.loads(row[8])
                if not full_text:
                    full_text = row[0] or ""
                for img in raw.get("images") or []:
                    if isinstance(img, str) and img.startswith("http") and img not in images:
                        images.append(img)
                meta.setdefault("area", f"{row[1] or ''} {row[2] or ''}".strip())
                meta.setdefault("size", f"{row[3]} rooms" if row[3] else "")
                meta.setdefault("dates", f"{row[4] or '?'} → {row[5] or '?'}")
                meta.setdefault("price", f"{row[6] or row[7] or '?'} ₪")
        elif "facebook.com/marketplace" in u:
            m_mp = re.search(r"marketplace/item/(\d+)", u)
            mp_id = m_mp.group(1) if m_mp else ""
            row = conn.execute(
                "SELECT title, description, price, location, raw_json FROM marketplace_listings WHERE url = ? OR listing_id = ?",
                (u, mp_id),
            ).fetchone()
            if row:
                raw = json.loads(row[4])
                title = row[0] or title
                if not full_text:
                    full_text = row[1] or ""
                for p in raw.get("listingPhotos") or []:
                    if isinstance(p, dict):
                        cand = (p.get("image") or {}).get("uri") if isinstance(p.get("image"), dict) else None
                        if isinstance(cand, str) and cand.startswith("http") and cand not in images:
                            images.append(cand)
                prim = ((raw.get("primaryListingPhoto") or {}).get("image") or {}).get("uri")
                if isinstance(prim, str) and prim.startswith("http") and prim not in images:
                    images.insert(0, prim)
                if row[3]:
                    meta.setdefault("area", row[3])
                if row[2]:
                    meta.setdefault("price", row[2])
        elif "facebook.com" in u:
            row = conn.execute("SELECT post_id, text, group_name, posted_at_bkk, raw_json FROM posts WHERE url = ?", (u,)).fetchone()
            if row:
                raw = json.loads(row[4])
                ocr_txt = ""
                try:
                    orow = conn.execute("SELECT ocr_text FROM post_image_ocr WHERE post_id = ?", (row[0],)).fetchone()
                    if orow and orow[0]:
                        ocr_txt = orow[0].strip()
                except sqlite3.Error:
                    pass
                if not full_text:
                    db_text = (row[1] or "").strip()
                    base_text = extract_post_text(raw) or db_text
                    if len(base_text.strip()) < 25 and ocr_txt:
                        full_text = f"{base_text}\n\n[Image OCR]\n{ocr_txt}".strip() if base_text.strip() else f"[Image OCR]\n{ocr_txt}"
                    else:
                        full_text = base_text
                for img in extract_fb_images(raw):
                    if img not in images:
                        images.append(img)
                if not meta.get("posted_at") and row[3]:
                    meta["posted_at"] = row[3]
        elif any(dom in u for dom in ("homytlv.com", "tlv2go.com")):
            try:
                row = conn.execute(
                    "SELECT title, area, rooms, bedrooms, price_text, dates_text, description, images_json FROM extra_web_listings WHERE url = ?",
                    (u,),
                ).fetchone()
            except sqlite3.Error:
                row = None
            if row:
                title = row[0] or title
                if not full_text:
                    full_text = row[6] or ""
                for img in json.loads(row[7] or "[]"):
                    if isinstance(img, str) and img.startswith("http") and img not in images:
                        images.append(img)
                if row[1]:
                    meta.setdefault("area", row[1])
                if row[2] or row[3]:
                    meta.setdefault("size", f"{row[2] or '?'}r / {row[3] or '?'}BR")
                if row[5]:
                    meta.setdefault("dates", row[5])
                if row[4]:
                    meta.setdefault("price", row[4])
        elif "yad2.co.il" in u:
            try:
                row = conn.execute(
                    "SELECT title, city, neighborhood, street, rooms, price_ils, floor, sqm, entrance_date, description, seller_name, phone, images_json FROM yad2_listings WHERE url = ?",
                    (u,),
                ).fetchone()
            except sqlite3.Error:
                row = None
            if row:
                title = row[0] or title
                if not full_text:
                    full_text = row[9] or ""
                for img in json.loads(row[12] or "[]"):
                    if isinstance(img, str) and img.startswith("http") and img not in images:
                        images.append(img)
                if row[11]:
                    phone_candidates.insert(0, str(row[11]))
                area_s = ", ".join(p for p in (row[3], row[2], row[1]) if p)
                if area_s:
                    meta.setdefault("area", area_s)
                if row[4]:
                    meta.setdefault("size", f"{row[4]}r" + (f" / {int(row[7])} sqm" if row[7] else "") + (f" / fl {row[6]}" if row[6] else ""))
                if row[8]:
                    meta.setdefault("dates", f"from {row[8]}")
                if row[5]:
                    meta.setdefault("price", f"{int(row[5]):,} ₪/mo")
        elif "airbnb." in u:
            m_ab = re.search(r"/rooms/(\d+)", u)
            ab_id = m_ab.group(1) if m_ab else None
            try:
                row = conn.execute(
                    "SELECT title, city, neighborhood, room_type, bedrooms, beds, bathrooms, max_guests, checkin, checkout, nights, listed_total_ils, listed_monthly_ils, description, images_json, lat, lng FROM airbnb_listings WHERE listing_id = ? OR url = ?",
                    (ab_id or "", u),
                ).fetchone()
            except sqlite3.Error:
                row = None
            if row:
                title = row[0] or title
                if not full_text:
                    full_text = row[13] or ""
                for img in json.loads(row[14] or "[]"):
                    if isinstance(img, str) and img.startswith("http") and img not in images:
                        images.append(img)
                area_s = ", ".join(p for p in (row[2], row[1]) if p)
                if area_s:
                    meta.setdefault("area", area_s)
                if row[15] is not None and row[16] is not None:
                    meta.setdefault("lat", row[15])
                    meta.setdefault("lng", row[16])
                meta.setdefault("size", f"{row[4] or '?'}BR / {row[5] or '?'} beds / {row[6] or '?'} bath / max {row[7] or '?'}")
                if row[8] or row[9]:
                    meta.setdefault("dates", f"{row[8] or '?'} → {row[9] or '?'} ({row[10] or 18}n)")
                if row[11]:
                    n_cnt = row[10] or 18
                    n_ils = int(round(row[11] / n_cnt))
                    m_ils = int(round(row[12])) if row[12] else int(round(n_ils * 30))
                    meta.setdefault("price", f"~{int(round(row[11])):,} ₪ ({n_cnt}n) · ~{m_ils:,} ₪/mo (~{n_ils:,} ₪/n)")

    phone_candidates.append(full_text)
    phone, wa = None, None
    for cand in phone_candidates:
        phone, wa = extract_phone(cand)
        if phone:
            break

    return {
        "title": title,
        "full_text": full_text or entry.get("summary") or "",
        "images": images,
        "phone": phone,
        "whatsapp_url": wa,
        "meta": meta,
    }


def classify_tier(entry: dict) -> str:
    rno = entry.get("reported_no")
    st = (entry.get("status") or "").lower()
    if st == "rejected":
        return "R"
    if "messaged" in st and rno in (1, 4):
        return "M"
    if rno in TIER_A:
        return "A"
    if rno in TIER_B:
        return "B"
    if rno in TIER_C:
        return "C"
    return "B" if entry.get("bucket") == "match" else "C"


def build_payload(tracking_path: Path, db_path: Path) -> dict:
    data = json.loads(tracking_path.read_text(encoding="utf-8"))
    conn = sqlite3.connect(str(db_path))
    items = []
    for e in data.get("entries", []):
        enriched = lookup_cache(conn, e)
        area_hint = enriched["meta"].get("area") or ""
        blob = f"{e.get('summary') or ''}\n{enriched.get('title') or ''}\n{enriched.get('full_text') or ''}"
        region = db_search.classify_region(area_hint, blob)
        lat_v = enriched["meta"].get("lat") if enriched["meta"].get("lat") is not None else (e.get("meta") or {}).get("lat")
        lng_v = enriched["meta"].get("lng") if enriched["meta"].get("lng") is not None else (e.get("meta") or {}).get("lng")
        if lat_v is not None and lng_v is not None and region not in ("givatayim", "ramat_gan_border", "outside_tlv"):
            gps_reg = db_search.classify_region_by_coords(lat_v, lng_v)
            if gps_reg != "unknown_tlv":
                region = gps_reg
        tier = classify_tier(e)
        items.append({
            "reported_no": e.get("reported_no"),
            "source": e.get("source") or "facebook",
            "group": e.get("group") or "",
            "poster": e.get("poster") or "",
            "permalink": e.get("permalink") or "",
            "duplicate_permalinks": e.get("duplicate_permalinks") or [],
            "summary": e.get("summary") or "",
            "bucket": e.get("bucket") or "",
            "status": e.get("status") or "reported",
            "verdict": e.get("matan_verdict") or "",
            "reported_at": e.get("reported_at") or "",
            "reviewed_at": e.get("reviewed_at") or "",
            "tier": tier,
            "region": region,
            **enriched,
        })
    conn.close()

    # Sort: pending (reported) A -> B -> C, then yes, messaged, rejected
    def sort_key(it: dict) -> tuple[int, int, int]:
        st = (it["status"] or "").lower()
        st_rank = 1 if st == "yes" else (2 if st == "maybe" else (3 if "messaged" in st else (4 if st == "rejected" else 0)))
        return (st_rank, TIER_ORDER.get(it["tier"], 9), it["reported_no"] or 999)

    items.sort(key=sort_key)
    return {"items": items, "regions_meta": db_search.REGIONS_META}


def _write_tracking_atomic(tracking_path: Path, data: dict) -> None:
    tracking_path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(dir=str(tracking_path.parent), prefix=".tracking-", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=1)
            f.write("\n")
        os.replace(tmp_name, tracking_path)
    finally:
        if os.path.exists(tmp_name):
            os.unlink(tmp_name)


def save_verdict(tracking_path: Path, reported_no: int, status: str, verdict: str) -> dict:
    with TRACKING_LOCK:
        data = json.loads(tracking_path.read_text(encoding="utf-8"))
        updated = None
        for e in data.get("entries", []):
            if e.get("reported_no") == reported_no:
                e["status"] = status
                e["matan_verdict"] = verdict.strip() if verdict and verdict.strip() else None
                e["reviewed_at"] = datetime.datetime.now(BKK_TZ).strftime("%Y-%m-%d %H:%M +0700")
                updated = e
                break
        if updated is None:
            raise KeyError(f"reported_no={reported_no} not found")
        _write_tracking_atomic(tracking_path, data)
        return updated


def track_db_item(tracking_path: Path, item: dict, status: str, verdict: str) -> dict:
    with TRACKING_LOCK:
        data = json.loads(tracking_path.read_text(encoding="utf-8"))
        entries = data.setdefault("entries", [])
        permalink = (item.get("permalink") or "").strip()
        pid = pid_of(permalink)
        now_bkk = datetime.datetime.now(BKK_TZ).strftime("%Y-%m-%d %H:%M +0700")
        v_clean = verdict.strip() if verdict and verdict.strip() else None

        for e in entries:
            urls = [e.get("permalink")] + (e.get("duplicate_permalinks") or [])
            if any(u and (u.strip() == permalink or (pid and pid_of(u) == pid)) for u in urls):
                e["status"] = status
                e["matan_verdict"] = v_clean
                e["reviewed_at"] = now_bkk
                _write_tracking_atomic(tracking_path, data)
                return e

        next_no = max((e.get("reported_no") or 0) for e in entries) + 1 if entries else 1
        summary_parts = [
            item.get("area") or item.get("region") or "",
            f"{item['rooms']:g}r" if item.get("rooms") is not None else "",
            f"{item['bedrooms']}BR" if item.get("bedrooms") is not None else "",
            item.get("dates_str") or "",
            item.get("price_str") or "",
        ]
        summary = " · ".join(p for p in summary_parts if p) or (item.get("title") or item.get("full_text", "")[:140])
        entry = {
            "reported_no": next_no,
            "source": item.get("source") or "facebook",
            "group": item.get("group") or "",
            "poster": item.get("poster") or item.get("title") or "(unknown)",
            "permalink": permalink,
            "duplicate_permalinks": [],
            "bucket": "long_sublet" if item.get("is_long_term") else "match",
            "status": status,
            "matan_verdict": v_clean,
            "reported_at": now_bkk,
            "reviewed_at": now_bkk,
            "summary": summary,
        }
        entries.append(entry)
        _write_tracking_atomic(tracking_path, data)
        return entry


HTML_PAGE = r"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Tel Aviv Sublet Reviewer</title>
<style>
  :root {
    --bg: #0f172a; --panel: #1e293b; --panel2: #263348; --border: #334155;
    --text: #f1f5f9; --muted: #94a3b8; --accent: #38bdf8;
    --yes: #16a34a; --yes-bg: #052e16; --no: #dc2626; --no-bg: #450a0a;
    --msg: #2563eb; --msg-bg: #172554; --warn: #d97706;
  }
  * { box-sizing: border-box; }
  body { margin: 0; font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif; background: var(--bg); color: var(--text); height: 100vh; display: flex; flex-direction: column; overflow: hidden; }
  header { display: flex; align-items: center; justify-content: space-between; gap: 12px; padding: 10px 16px; background: var(--panel); border-bottom: 1px solid var(--border); flex-shrink: 0; flex-wrap: wrap; }
  .brand { font-weight: 700; font-size: 15px; display: flex; align-items: center; gap: 10px; }
  .stats { display: flex; gap: 8px; flex-wrap: wrap; align-items: center; }
  .pill-tab { background: var(--panel2); color: var(--text); border: 1px solid var(--border); border-radius: 999px; padding: 5px 12px; font-size: 12px; cursor: pointer; font-weight: 600; }
  .pill-tab.active { background: var(--accent); color: #082f49; border-color: var(--accent); }
  .btn-top { background: #14532d; color: #bbf7d0; border: 1px solid #16a34a; border-radius: 8px; padding: 6px 12px; font-size: 12px; font-weight: 600; cursor: pointer; }
  .layout { display: grid; grid-template-columns: 360px 1fr; flex: 1; min-height: 0; }
  aside { border-right: 1px solid var(--border); overflow-y: auto; background: #0b1220; }
  .list-item { padding: 11px 14px; border-bottom: 1px solid #1e293b; cursor: pointer; display: flex; flex-direction: column; gap: 4px; }
  .list-item:hover { background: #162033; }
  .list-item.selected { background: #1e293b; border-left: 3px solid var(--accent); }
  .row-top { display: flex; justify-content: space-between; align-items: center; gap: 6px; font-size: 12px; }
  .badge { font-size: 10px; font-weight: 700; padding: 2px 7px; border-radius: 999px; text-transform: uppercase; letter-spacing: 0.03em; }
  .b-A { background: #0c4a6e; color: #7dd3fc; }
  .b-B { background: #451a03; color: #fcd34d; }
  .b-C { background: #312e81; color: #c7d2fe; }
  .b-yes { background: var(--yes-bg); color: #4ade80; border: 1px solid #16a34a; }
  .b-maybe { background: #451a03; color: #fcd34d; border: 1px solid #d97706; }
  .b-rejected { background: var(--no-bg); color: #fca5a5; border: 1px solid #dc2626; }
  .b-messaged { background: var(--msg-bg); color: #93c5fd; border: 1px solid #2563eb; }
  .b-reported { background: #1e293b; color: #cbd5e1; border: 1px solid #475569; }
  .item-title { font-size: 13px; font-weight: 600; line-height: 1.3; }
  .item-sub { font-size: 12px; color: var(--muted); white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
  main { overflow-y: auto; padding: 20px 26px; display: flex; flex-direction: column; gap: 16px; }
  .card-head { display: flex; justify-content: space-between; align-items: flex-start; gap: 14px; flex-wrap: wrap; }
  .card-head h1 { margin: 0; font-size: 20px; line-height: 1.3; }
  .meta-row { display: flex; flex-wrap: wrap; gap: 8px; }
  .chip { background: var(--panel); border: 1px solid var(--border); border-radius: 8px; padding: 5px 10px; font-size: 12px; color: #e2e8f0; }
  .actions-bar { display: flex; flex-wrap: wrap; gap: 10px; align-items: center; background: var(--panel); padding: 12px 14px; border-radius: 12px; border: 1px solid var(--border); }
  .btn { border: none; border-radius: 9px; padding: 10px 16px; font-size: 14px; font-weight: 700; cursor: pointer; display: inline-flex; align-items: center; gap: 6px; text-decoration: none; }
  .btn-yes { background: var(--yes); color: #fff; }
  .btn-yes:hover { filter: brightness(1.1); }
  .btn-maybe { background: #d97706; color: #fff; }
  .btn-maybe:hover { filter: brightness(1.1); }
  .btn-msg { background: var(--msg); color: #fff; }
  .btn-no { background: var(--no); color: #fff; }
  .btn-no:hover { filter: brightness(1.1); }
  .btn-sec { background: var(--panel2); color: var(--text); border: 1px solid var(--border); font-size: 13px; padding: 9px 13px; }
  .btn-wa { background: #15803d; color: #fff; font-size: 13px; padding: 9px 13px; }
  .verdict-box { display: flex; flex-direction: column; gap: 8px; }
  .verdict-row { display: flex; gap: 8px; align-items: flex-start; }
  .verdict-pills { display: flex; flex-wrap: wrap; gap: 6px; }
  .verdict-box textarea, .db-note-ta { flex: 1; width: 100%; min-width: 260px; min-height: 76px; background: #0b1220; color: var(--text); border: 1px solid var(--border); border-radius: 8px; padding: 9px 12px; font-size: 13px; font-family: inherit; line-height: 1.45; resize: vertical; }
  .reason-pill { background: #1e293b; color: #fca5a5; border: 1px solid #7f1d1d; border-radius: 999px; padding: 4px 10px; font-size: 11px; cursor: pointer; }
  .reason-pill:hover { background: #7f1d1d; color: #fff; }
  .gallery { background: var(--panel); border: 1px solid var(--border); border-radius: 12px; padding: 12px; }
  .gallery-main { width: 100%; max-height: 390px; object-fit: contain; background: #020617; border-radius: 8px; cursor: zoom-in; display: block; }
  .thumbs { display: flex; gap: 8px; overflow-x: auto; margin-top: 8px; padding-bottom: 4px; }
  .thumbs img { height: 62px; width: 88px; object-fit: cover; border-radius: 6px; cursor: pointer; border: 2px solid transparent; opacity: 0.75; }
  .thumbs img.active { border-color: var(--accent); opacity: 1; }
  .text-box { background: var(--panel); border: 1px solid var(--border); border-radius: 12px; padding: 16px; white-space: pre-wrap; line-height: 1.55; font-size: 14px; }
  .kbd-hint { font-size: 11px; color: var(--muted); }
  .modal { position: fixed; inset: 0; background: rgba(0,0,0,0.9); display: none; align-items: center; justify-content: center; z-index: 99; cursor: zoom-out; }
  .modal.open { display: flex; }
  .modal img { max-width: 94vw; max-height: 94vh; border-radius: 8px; }
  .toast { position: fixed; bottom: 18px; right: 18px; background: #0f766e; color: #fff; padding: 10px 16px; border-radius: 9px; font-size: 13px; font-weight: 600; display: none; z-index: 50; }
  .mode-switch { display: flex; gap: 6px; background: #0b1220; padding: 3px; border-radius: 10px; border: 1px solid var(--border); }
  .mode-btn { background: transparent; color: var(--muted); border: none; border-radius: 7px; padding: 5px 11px; font-size: 12px; font-weight: 700; cursor: pointer; }
  .mode-btn.active { background: var(--accent); color: #082f49; }
  .explorer-bar { display: none; flex-direction: column; gap: 8px; padding: 10px 16px; background: #131d31; border-bottom: 1px solid var(--border); flex-shrink: 0; }
  .explorer-bar.open { display: flex; }
  .shortlist-bar { display: none; flex-direction: column; gap: 6px; padding: 8px 16px; background: #131d31; border-bottom: 1px solid var(--border); flex-shrink: 0; }
  .shortlist-bar.open { display: flex; }
  .reg-chk { display: inline-flex; align-items: center; gap: 5px; background: var(--panel); color: #cbd5e1; border: 1px solid var(--border); border-radius: 999px; padding: 3px 10px; font-size: 11px; font-weight: 600; cursor: pointer; user-select: none; }
  .reg-chk.on { background: #0369a1; color: #e0f2fe; border-color: var(--accent); }
  .reg-chk input { margin: 0; accent-color: var(--accent); cursor: pointer; }
  .f-row { display: flex; flex-wrap: wrap; gap: 8px; align-items: center; font-size: 12px; }
  .f-lbl { color: var(--muted); font-weight: 700; font-size: 11px; text-transform: uppercase; letter-spacing: 0.04em; margin-right: 2px; }
  .reg-chip { background: var(--panel); color: #cbd5e1; border: 1px solid var(--border); border-radius: 999px; padding: 4px 10px; font-size: 11px; font-weight: 600; cursor: pointer; }
  .reg-chip.on { background: #0369a1; color: #e0f2fe; border-color: var(--accent); }
  .reg-chip.preset { background: #1e293b; color: #93c5fd; border-color: #334155; }
  .reg-chip.preset:hover { border-color: var(--accent); }
  .f-in { background: #0b1220; color: var(--text); border: 1px solid var(--border); border-radius: 7px; padding: 4px 8px; font-size: 12px; }
  .chk { display: inline-flex; align-items: center; gap: 4px; color: #cbd5e1; cursor: pointer; user-select: none; }
</style>
</head>
<body>
<header>
  <div class="brand">
    <div class="mode-switch">
      <button class="mode-btn active" id="modeShortBtn" onclick="setMode('shortlist')">📋 Shortlist</button>
      <button class="mode-btn" id="modeDbBtn" onclick="setMode('db')">🔎 Explore All DB</button>
    </div>
    <span class="kbd-hint" id="kbdHint">Keys: <b>Y</b> Yes · <b>?</b>/<b>B</b> Maybe · <b>M</b> Messaged · <b>N</b> No · <b>O</b> Open · <b>←/→</b> Nav</span>
  </div>
  <div class="stats" id="tabs"></div>
  <button class="btn-top" id="openYesBtn">Open All YES in Tabs</button>
</header>
<section class="shortlist-bar open" id="shortlistBar"></section>
<section class="explorer-bar" id="explorerBar"></section>
<div class="layout">
  <aside id="sidebar"></aside>
  <main id="detail"></main>
</div>
<div class="modal" id="lightbox" onclick="this.classList.remove('open')"><img id="lightboxImg" src=""></div>
<div class="toast" id="toast"></div>

<script>
let ALL = [];
let REGIONS_META = [];
let SHORT_REGIONS = null;
let FILTER = 'pending';
let SELECTED_NO = null;
let IMG_IDX = 0;

let MODE = 'shortlist';
let DB_RESP = { items: [], regions_meta: [], sources_meta: [], region_counts: {}, source_counts: {}, total_indexed: 0, total_matched: 0 };
let DB_SELECTED_UID = null;
let DB_IMG_IDX = 0;
let DB_Q = {
  regions: ['givatayim', 'east_tlv', 'ramat_gan_border', 'sarona_midtown', 'center_north', 'old_north', 'new_north_bavli', 'north_of_yarkon', 'rothschild_heart', 'kerem_allenby_neve_tzedek', 'florentin_south', 'jaffa_noga', 'unknown_tlv'],
  sources: [],
  start_by: '2027-01-04',
  end_at_least: '2027-01-20',
  include_unclear_dates: true,
  min_rooms: '3',
  include_unclear_rooms: true,
  max_monthly: '16500',
  include_unclear_price: true,
  hide_roommates: true,
  hide_seeking: true,
  hide_brokers: true,
  hide_couple: true,
  hide_long: false,
  hide_rejected: true,
  dedup: true,
  q: '',
  sort: 'newest',
};
let _searchTimer = null;
const UI_STATE_KEY = 'sublet_viewer_state_v2';
const _LEGACY_UI_STATE_KEY = 'sublet_viewer_state_v1';

function saveUiState() {
  try {
    const payload = {
      short_regions: SHORT_REGIONS ? Array.from(SHORT_REGIONS) : null,
      db_q: DB_Q,
      filter: FILTER,
      mode: MODE,
    };
    localStorage.setItem(UI_STATE_KEY, JSON.stringify(payload));
  } catch (_) {}
}

function loadUiState(validRegionIds) {
  let initMode = 'shortlist';
  try {
    const raw = localStorage.getItem(UI_STATE_KEY) || localStorage.getItem(_LEGACY_UI_STATE_KEY);
    const isLegacy = !localStorage.getItem(UI_STATE_KEY) && !!localStorage.getItem(_LEGACY_UI_STATE_KEY);
    if (raw) {
      const saved = JSON.parse(raw);
      if (saved && typeof saved === 'object') {
        if (Array.isArray(saved.short_regions)) {
          const s = new Set(saved.short_regions.filter(id => validRegionIds.has(id)));
          if (isLegacy) {
            if (s.has('east_tlv') && validRegionIds.has('sarona_midtown')) s.add('sarona_midtown');
            if (s.has('new_north_bavli') && validRegionIds.has('north_of_yarkon')) s.add('north_of_yarkon');
          }
          SHORT_REGIONS = s;
        } else {
          SHORT_REGIONS = new Set(validRegionIds);
        }
        if (saved.db_q && typeof saved.db_q === 'object') {
          let regs = Array.isArray(saved.db_q.regions) ? [...saved.db_q.regions] : [...DB_Q.regions];
          if (isLegacy) {
            if (regs.includes('east_tlv') && !regs.includes('sarona_midtown')) regs.push('sarona_midtown');
            if (regs.includes('new_north_bavli') && !regs.includes('north_of_yarkon')) regs.push('north_of_yarkon');
          }
          DB_Q = {
            ...DB_Q,
            ...saved.db_q,
            regions: regs,
            sources: Array.isArray(saved.db_q.sources) ? saved.db_q.sources : DB_Q.sources,
          };
        }
        const validFilters = new Set(['pending', 'A', 'B', 'C', 'yes', 'maybe', 'messaged', 'rejected', 'all']);
        if (typeof saved.filter === 'string' && validFilters.has(saved.filter)) {
          FILTER = saved.filter;
        }
        if (saved.mode === 'db') initMode = 'db';
        return initMode;
      }
    }
  } catch (_) {}
  SHORT_REGIONS = new Set(validRegionIds);
  return initMode;
}

function setMode(m) {
  MODE = m;
  saveUiState();
  document.getElementById('modeShortBtn').classList.toggle('active', m === 'shortlist');
  document.getElementById('modeDbBtn').classList.toggle('active', m === 'db');
  document.getElementById('tabs').style.display = m === 'shortlist' ? 'flex' : 'none';
  document.getElementById('openYesBtn').style.display = m === 'shortlist' ? 'inline-block' : 'none';
  document.getElementById('shortlistBar').classList.toggle('open', m === 'shortlist');
  document.getElementById('explorerBar').classList.toggle('open', m === 'db');
  if (m === 'db') {
    if (!DB_RESP.regions_meta.length) runDbSearch();
    else renderDbAll();
  } else {
    renderAll();
  }
}

function applyRegionPreset(kind) {
  const allMeta = DB_RESP.regions_meta || [];
  if (kind === 'givatayim_corridor') DB_Q.regions = ['givatayim', 'east_tlv', 'ramat_gan_border', 'sarona_midtown'];
  else if (kind === 'old_north') DB_Q.regions = ['old_north', 'center_north', 'new_north_bavli', 'unknown_tlv'];
  else if (kind === 'all_tlv') DB_Q.regions = allMeta.filter(r => r.id !== 'outside_tlv').map(r => r.id);
  else if (kind === 'all') DB_Q.regions = allMeta.map(r => r.id);
  runDbSearch();
}

function toggleRegion(id) {
  const i = DB_Q.regions.indexOf(id);
  if (i >= 0) DB_Q.regions.splice(i, 1);
  else DB_Q.regions.push(id);
  runDbSearch();
}

function toggleSource(id) {
  const i = DB_Q.sources.indexOf(id);
  if (i >= 0) DB_Q.sources.splice(i, 1);
  else DB_Q.sources.push(id);
  runDbSearch();
}

function scheduleDbSearch() {
  clearTimeout(_searchTimer);
  _searchTimer = setTimeout(runDbSearch, 180);
}

async function runDbSearch() {
  saveUiState();
  const p = new URLSearchParams();
  if (DB_Q.regions.length) p.set('regions', DB_Q.regions.join(','));
  if (DB_Q.sources.length) p.set('sources', DB_Q.sources.join(','));
  if (DB_Q.start_by) p.set('start_by', DB_Q.start_by);
  if (DB_Q.end_at_least) p.set('end_at_least', DB_Q.end_at_least);
  p.set('include_unclear_dates', DB_Q.include_unclear_dates ? '1' : '0');
  if (DB_Q.min_rooms) p.set('min_rooms', DB_Q.min_rooms);
  p.set('include_unclear_rooms', DB_Q.include_unclear_rooms ? '1' : '0');
  if (DB_Q.max_monthly) p.set('max_monthly', DB_Q.max_monthly);
  p.set('include_unclear_price', DB_Q.include_unclear_price ? '1' : '0');
  p.set('hide_roommates', DB_Q.hide_roommates ? '1' : '0');
  p.set('hide_seeking', DB_Q.hide_seeking ? '1' : '0');
  p.set('hide_brokers', DB_Q.hide_brokers ? '1' : '0');
  p.set('hide_couple', DB_Q.hide_couple ? '1' : '0');
  p.set('hide_long', DB_Q.hide_long ? '1' : '0');
  p.set('hide_rejected', DB_Q.hide_rejected ? '1' : '0');
  p.set('dedup', DB_Q.dedup ? '1' : '0');
  if (DB_Q.q.trim()) p.set('q', DB_Q.q.trim());
  p.set('sort', DB_Q.sort);
  p.set('limit', '200');

  const res = await fetch('/api/search?' + p.toString());
  DB_RESP = await res.json();
  const vis = DB_RESP.items || [];
  if (!vis.some(x => x.uid === DB_SELECTED_UID)) {
    DB_SELECTED_UID = vis.length ? vis[0].uid : null;
    DB_IMG_IDX = 0;
  }
  renderDbAll();
}

function renderExplorerBar() {
  const rMeta = DB_RESP.regions_meta || [];
  const rCounts = DB_RESP.region_counts || {};
  const sMeta = DB_RESP.sources_meta || [];
  const sCounts = DB_RESP.source_counts || {};
  document.getElementById('explorerBar').innerHTML = `
    <div class="f-row">
      <span class="f-lbl">Regions:</span>
      <button class="reg-chip preset" onclick="applyRegionPreset('givatayim_corridor')">Givatayim / East TLV / RG</button>
      <button class="reg-chip preset" onclick="applyRegionPreset('old_north')">Old North / Center TLV</button>
      <button class="reg-chip preset" onclick="applyRegionPreset('all_tlv')">All Tel Aviv + Givatayim/RG</button>
      <button class="reg-chip preset" onclick="applyRegionPreset('all')">All Israel</button>
      ${rMeta.map(r => {
        const on = DB_Q.regions.includes(r.id);
        return `<button class="reg-chip ${on?'on':''}" onclick="toggleRegion('${r.id}')">${esc(r.label)} (${rCounts[r.id]||0})</button>`;
      }).join('')}
    </div>
    <div class="f-row">
      <span class="f-lbl">Dates:</span>
      <input class="f-in" type="date" value="${esc(DB_Q.start_by)}" onchange="DB_Q.start_by=this.value;runDbSearch()">
      <span style="color:var(--muted)">→</span>
      <input class="f-in" type="date" value="${esc(DB_Q.end_at_least)}" onchange="DB_Q.end_at_least=this.value;runDbSearch()">
      <label class="chk"><input type="checkbox" ${DB_Q.include_unclear_dates?'checked':''} onchange="DB_Q.include_unclear_dates=this.checked;runDbSearch()">Incl. unclear</label>

      <span class="f-lbl" style="margin-left:8px">Rooms ≥</span>
      <select class="f-in" onchange="DB_Q.min_rooms=this.value;runDbSearch()">
        <option value="" ${DB_Q.min_rooms===''?'selected':''}>Any</option>
        <option value="2" ${DB_Q.min_rooms==='2'?'selected':''}>2+</option>
        <option value="2.5" ${DB_Q.min_rooms==='2.5'?'selected':''}>2.5+</option>
        <option value="3" ${DB_Q.min_rooms==='3'?'selected':''}>3+</option>
        <option value="3.5" ${DB_Q.min_rooms==='3.5'?'selected':''}>3.5+</option>
        <option value="4" ${DB_Q.min_rooms==='4'?'selected':''}>4+</option>
      </select>
      <label class="chk"><input type="checkbox" ${DB_Q.include_unclear_rooms?'checked':''} onchange="DB_Q.include_unclear_rooms=this.checked;runDbSearch()">Incl. unclear</label>

      <span class="f-lbl" style="margin-left:8px">Max ₪/mo:</span>
      <input class="f-in" style="width:78px" type="number" step="500" value="${esc(DB_Q.max_monthly)}" onchange="DB_Q.max_monthly=this.value;runDbSearch()">
      <label class="chk"><input type="checkbox" ${DB_Q.include_unclear_price?'checked':''} onchange="DB_Q.include_unclear_price=this.checked;runDbSearch()">Incl. unclear</label>

      <span class="f-lbl" style="margin-left:8px">Keyword:</span>
      <input class="f-in" style="width:170px" type="text" placeholder="Search text / street..." value="${esc(DB_Q.q)}" oninput="DB_Q.q=this.value;scheduleDbSearch()">

      <select class="f-in" onchange="DB_Q.sort=this.value;runDbSearch()">
        <option value="newest" ${DB_Q.sort==='newest'?'selected':''}>Newest first</option>
        <option value="price_asc" ${DB_Q.sort==='price_asc'?'selected':''}>Price ↑</option>
        <option value="rooms_desc" ${DB_Q.sort==='rooms_desc'?'selected':''}>Rooms ↓</option>
      </select>
      <span style="margin-left:auto;color:var(--accent);font-weight:700">${DB_RESP.total_matched||0} matches <span style="color:var(--muted);font-weight:400">/ ${DB_RESP.total_indexed||0} indexed</span></span>
    </div>
    <div class="f-row">
      <span class="f-lbl">Sources:</span>
      ${sMeta.map(s => {
        const on = !DB_Q.sources.length || DB_Q.sources.includes(s.id);
        return `<button class="reg-chip ${DB_Q.sources.includes(s.id)?'on':''}" style="${!DB_Q.sources.length?'opacity:0.85':''}" onclick="toggleSource('${s.id}')">${esc(s.label)} (${sCounts[s.id]||0})</button>`;
      }).join('')}
      <span class="f-lbl" style="margin-left:8px">Exclude:</span>
      <label class="chk"><input type="checkbox" ${DB_Q.hide_roommates?'checked':''} onchange="DB_Q.hide_roommates=this.checked;runDbSearch()">Roommates</label>
      <label class="chk"><input type="checkbox" ${DB_Q.hide_seeking?'checked':''} onchange="DB_Q.hide_seeking=this.checked;runDbSearch()">Seeking</label>
      <label class="chk"><input type="checkbox" ${DB_Q.hide_brokers?'checked':''} onchange="DB_Q.hide_brokers=this.checked;runDbSearch()">Brokers/LongRent</label>
      <label class="chk"><input type="checkbox" ${DB_Q.hide_couple?'checked':''} onchange="DB_Q.hide_couple=this.checked;runDbSearch()">Couple-only</label>
      <label class="chk"><input type="checkbox" ${DB_Q.hide_long?'checked':''} onchange="DB_Q.hide_long=this.checked;runDbSearch()">Long (2+ mo)</label>
      <label class="chk"><input type="checkbox" ${DB_Q.hide_rejected?'checked':''} onchange="DB_Q.hide_rejected=this.checked;runDbSearch()">Rejected</label>
      <label class="chk"><input type="checkbox" ${DB_Q.dedup?'checked':''} onchange="DB_Q.dedup=this.checked;runDbSearch()">Dedup</label>
    </div>
  `;
}

function renderDbSidebar() {
  const vis = DB_RESP.items || [];
  const el = document.getElementById('sidebar');
  if (!vis.length) {
    el.innerHTML = `<div style="padding:20px;color:var(--muted)">No DB listings match these filters. Try widening Regions, Dates, or Rooms.</div>`;
    return;
  }
  el.innerHTML = vis.map(it => {
    const trkBadge = it.tracking_no ? `<span class="badge b-${esc((it.tracking_status||'').includes('messaged')?'messaged':(it.tracking_status==='yes'?'yes':(it.tracking_status==='maybe'?'maybe':(it.tracking_status==='rejected'?'rejected':'reported'))))}">#${it.tracking_no} ${esc(it.tracking_status)}</span>` : '';
    const rmTxt = it.rooms ? `${it.rooms}r` : '?r';
    const prTxt = it.monthly_ils ? `~${it.monthly_ils.toLocaleString()}₪` : (it.price_str || '?');
    return `<div class="list-item ${it.uid===DB_SELECTED_UID?'selected':''}" onclick="selectDbItem('${esc(it.uid)}')">
      <div class="row-top">
        <span><span class="badge b-A">${esc(it.region)}</span> · ${esc(it.source)}</span>
        ${trkBadge}
      </div>
      <div class="item-title" dir="auto">${esc(it.poster || it.title || '(listing)')} · ${esc(rmTxt)} · ${esc(prTxt)}</div>
      <div class="item-sub" dir="auto">${esc(it.dates_str)} · ${esc(it.area)}</div>
    </div>`;
  }).join('');
}

function selectDbItem(uid) {
  DB_SELECTED_UID = uid;
  DB_IMG_IDX = 0;
  renderDbSidebar();
  renderDbDetail();
}

function isAirbnbItem(it) {
  return it && (it.source === 'airbnb' || (it.permalink || '').includes('airbnb.com'));
}

function directSearchUrl(title, area) {
  const parts = String(title || '').split('—');
  const cleanTitle = (parts.length > 1 ? parts.slice(1).join('—') : parts[0]).trim();
  const city = String(area || '').split(',').pop().trim() || 'Tel Aviv';
  const q = `"${cleanTitle}" ${city} -site:airbnb.com`;
  return 'https://www.google.com/search?q=' + encodeURIComponent(q);
}

function googleLensUrl(imgUrl) {
  return 'https://lens.google.com/uploadbyurl?url=' + encodeURIComponent(imgUrl);
}

function renderDbDetail() {
  const el = document.getElementById('detail');
  const it = (DB_RESP.items || []).find(x => x.uid === DB_SELECTED_UID);
  if (!it) {
    el.innerHTML = `<div style="color:var(--muted)">Select a listing from the left.</div>`;
    return;
  }
  const imgs = it.images || [];
  if (DB_IMG_IDX >= imgs.length) DB_IMG_IDX = 0;
  const metaChips = [
    `<span class="chip"><b>Region:</b> ${esc(it.region)}</span>`,
    `<span class="chip"><b>Source:</b> ${esc(it.group || it.source)}</span>`,
    it.area ? `<span class="chip" dir="auto"><b>Area:</b> ${esc(it.area)}</span>` : '',
    it.rooms || it.bedrooms ? `<span class="chip"><b>Size:</b> ${it.rooms||'?'}r / ${it.bedrooms||'?'}BR</span>` : '',
    it.dates_str ? `<span class="chip"><b>Dates:</b> ${esc(it.dates_str)}</span>` : '',
    it.price_str ? `<span class="chip"><b>Price:</b> ${esc(it.price_str)}</span>` : '',
    it.posted_bkk ? `<span class="chip"><b>Posted:</b> ${esc(it.posted_bkk)}</span>` : '',
    it.phone ? `<span class="chip"><b>Phone:</b> ${esc(it.phone)}</span>` : '',
  ].filter(Boolean).join('');

  const galleryHtml = imgs.length ? `
    <div class="gallery">
      <img class="gallery-main" referrerpolicy="no-referrer" src="${esc(imgs[DB_IMG_IDX])}"
           onclick="openLightbox(this.src)" onerror="this.style.display='none'">
      <div class="thumbs">
        ${imgs.map((u, idx) => `<img referrerpolicy="no-referrer" src="${esc(u)}" class="${idx===DB_IMG_IDX?'active':''}" onclick="DB_IMG_IDX=${idx};renderDbDetail()" onerror="this.style.display='none'">`).join('')}
      </div>
    </div>` : `<div class="chip" style="color:var(--muted)">No cached photos — click "Open Original ↗" to view photos on the source site.</div>`;

  const trkTxt = it.tracking_no ? `Tracked #${it.tracking_no} (${it.tracking_status})` : 'Not yet in shortlist';
  el.innerHTML = `
    <div class="card-head">
      <div>
        <h1 dir="auto">${esc(it.title || it.poster || it.area || 'Listing')}</h1>
        <div style="color:var(--muted);font-size:13px;margin-top:4px">Poster: <b>${esc(it.poster)}</b> · <b>${esc(trkTxt)}</b></div>
      </div>
      <div style="display:flex;gap:8px;flex-wrap:wrap">
        <a class="btn btn-sec" href="${esc(it.permalink)}" target="_blank" rel="noopener">Open Original ↗</a>
        ${isAirbnbItem(it) ? `<a class="btn btn-sec" href="${esc(directSearchUrl(it.title, it.area))}" target="_blank" rel="noopener">🔎 Find Direct</a>` : ''}
        ${isAirbnbItem(it) && imgs[DB_IMG_IDX || 0] ? `<a class="btn btn-sec" href="${esc(googleLensUrl(imgs[DB_IMG_IDX || 0]))}" target="_blank" rel="noopener">🖼️ Google Lens</a>` : ''}
        ${it.whatsapp_url ? `<a class="btn btn-wa" href="${esc(it.whatsapp_url)}" target="_blank" rel="noopener">WhatsApp ↗</a>` : ''}
      </div>
    </div>
    <div class="actions-bar">
      <button class="btn btn-yes" onclick="trackDbVerdict('yes')">✓ YES (Add to Shortlist)</button>
      <button class="btn btn-maybe" onclick="trackDbVerdict('maybe')">? MAYBE</button>
      <button class="btn btn-msg" onclick="trackDbVerdict('messaged')">💬 MESSAGED</button>
      <button class="btn btn-no" onclick="trackDbVerdict('rejected')">✕ NO (Hide / Reject)</button>
      <textarea id="dbVerdictNote" class="f-in db-note-ta" rows="2" dir="auto" style="min-height:56px;flex:1;min-width:260px" placeholder="Optional multiline note..."></textarea>
    </div>
    <div class="meta-row">${metaChips}</div>
    ${galleryHtml}
    <div class="text-box" dir="auto">${esc(it.full_text)}</div>
  `;
}

async function trackDbVerdict(status) {
  const it = (DB_RESP.items || []).find(x => x.uid === DB_SELECTED_UID);
  if (!it) return;
  const note = document.getElementById('dbVerdictNote')?.value || '';
  const res = await fetch('/api/track', {
    method: 'POST',
    headers: {'Content-Type': 'application/json'},
    body: JSON.stringify({ item: it, status, verdict: note }),
  });
  if (!res.ok) { toast('Save failed!'); return; }
  const data = await res.json();
  it.tracking_no = data.entry.reported_no;
  it.tracking_status = status;
  toast(`#${data.entry.reported_no} → ${status.toUpperCase()}`);
  const listRes = await fetch('/api/listings');
  const listData = await listRes.json();
  ALL = listData.items || [];
  if (status === 'rejected' && DB_Q.hide_rejected) {
    runDbSearch();
  } else {
    renderDbSidebar();
    renderDbDetail();
  }
}

function renderDbAll() {
  renderExplorerBar();
  renderDbSidebar();
  renderDbDetail();
}

function statusBucket(it) {
  const s = (it.status || '').toLowerCase();
  if (s === 'yes') return 'yes';
  if (s === 'maybe') return 'maybe';
  if (s.includes('messaged')) return 'messaged';
  if (s === 'rejected') return 'rejected';
  return 'pending';
}

function regionLabel(id) {
  const m = REGIONS_META.find(r => r.id === id);
  return m ? m.label : (id || 'unknown_tlv');
}

function inShortRegions(it) {
  return !SHORT_REGIONS || SHORT_REGIONS.has(it.region);
}

function _reconcileShortSelection() {
  const vis = visibleItems();
  if (!vis.some(x => x.reported_no === SELECTED_NO)) {
    SELECTED_NO = vis.length ? vis[0].reported_no : null;
    IMG_IDX = 0;
  }
}

function toggleShortRegion(id) {
  if (!SHORT_REGIONS) SHORT_REGIONS = new Set(REGIONS_META.map(r => r.id));
  if (SHORT_REGIONS.has(id)) SHORT_REGIONS.delete(id);
  else SHORT_REGIONS.add(id);
  saveUiState();
  _reconcileShortSelection();
  renderAll();
}

function applyShortPreset(kind) {
  if (kind === 'all_tlv_rg') {
    SHORT_REGIONS = new Set(REGIONS_META.filter(r => r.id !== 'outside_tlv').map(r => r.id));
  } else if (kind === 'givatayim_corridor') {
    SHORT_REGIONS = new Set(['givatayim', 'east_tlv', 'ramat_gan_border', 'sarona_midtown']);
  } else if (kind === 'old_north') {
    SHORT_REGIONS = new Set(['old_north', 'center_north', 'new_north_bavli', 'unknown_tlv']);
  } else if (kind === 'all') {
    SHORT_REGIONS = new Set(REGIONS_META.map(r => r.id));
  } else if (kind === 'none') {
    SHORT_REGIONS = new Set();
  }
  saveUiState();
  _reconcileShortSelection();
  renderAll();
}

function renderShortlistBar() {
  const el = document.getElementById('shortlistBar');
  if (!el || !REGIONS_META.length) return;
  const tabCounts = {};
  const totalCounts = {};
  for (const it of ALL) {
    const r = it.region || 'unknown_tlv';
    totalCounts[r] = (totalCounts[r] || 0) + 1;
    const sb = statusBucket(it);
    const inTab =
      FILTER === 'pending' ? sb === 'pending' :
      FILTER === 'yes' ? sb === 'yes' :
      FILTER === 'maybe' ? sb === 'maybe' :
      FILTER === 'messaged' ? sb === 'messaged' :
      FILTER === 'rejected' ? sb === 'rejected' :
      (FILTER === 'A' || FILTER === 'B' || FILTER === 'C') ? (it.tier === FILTER && sb !== 'rejected') :
      true;
    if (inTab) tabCounts[r] = (tabCounts[r] || 0) + 1;
  }
  const activeCount = SHORT_REGIONS ? SHORT_REGIONS.size : REGIONS_META.length;
  el.innerHTML = `
    <div class="f-row">
      <span class="f-lbl">Areas (${activeCount}/${REGIONS_META.length}):</span>
      <button class="reg-chip preset" onclick="applyShortPreset('all_tlv_rg')">All TLV + Givatayim + RG</button>
      <button class="reg-chip preset" onclick="applyShortPreset('givatayim_corridor')">Givatayim / East TLV / RG</button>
      <button class="reg-chip preset" onclick="applyShortPreset('old_north')">Old North / Center</button>
      <button class="reg-chip preset" onclick="applyShortPreset('all')">Check All</button>
      <button class="reg-chip preset" onclick="applyShortPreset('none')">Clear</button>
    </div>
    <div class="f-row">
      ${REGIONS_META.map(r => {
        const on = !SHORT_REGIONS || SHORT_REGIONS.has(r.id);
        const cnt = tabCounts[r.id] || 0;
        const tot = totalCounts[r.id] || 0;
        return `<label class="reg-chk ${on?'on':''}" style="${!tot?'opacity:0.45':''}"><input type="checkbox" ${on?'checked':''} onchange="toggleShortRegion('${r.id}')"> ${esc(r.label)} <span style="opacity:0.8">(${cnt})</span></label>`;
      }).join('')}
    </div>`;
}

function visibleItems() {
  const arr = ALL.filter(it => {
    if (!inShortRegions(it)) return false;
    const sb = statusBucket(it);
    if (FILTER === 'pending') return sb === 'pending';
    if (FILTER === 'yes') return sb === 'yes';
    if (FILTER === 'maybe') return sb === 'maybe';
    if (FILTER === 'messaged') return sb === 'messaged';
    if (FILTER === 'rejected') return sb === 'rejected';
    if (FILTER === 'A' || FILTER === 'B' || FILTER === 'C') return it.tier === FILTER && sb !== 'rejected';
    return true;
  });
  if (FILTER === 'messaged') {
    arr.sort((a, b) => {
      const ta = a.reviewed_at || a.reported_at || '';
      const tb = b.reviewed_at || b.reported_at || '';
      if (tb !== ta) return tb.localeCompare(ta);
      return (b.reported_no || 0) - (a.reported_no || 0);
    });
  }
  return arr;
}

function toast(msg) {
  const el = document.getElementById('toast');
  el.textContent = msg;
  el.style.display = 'block';
  clearTimeout(window._tt);
  window._tt = setTimeout(() => el.style.display = 'none', 1800);
}

function renderTabs() {
  const filtered = ALL.filter(inShortRegions);
  const counts = { pending: 0, A: 0, B: 0, C: 0, yes: 0, maybe: 0, messaged: 0, rejected: 0, all: filtered.length };
  for (const it of filtered) {
    const sb = statusBucket(it);
    counts[sb]++;
    if ((it.tier === 'A' || it.tier === 'B' || it.tier === 'C') && sb !== 'rejected') counts[it.tier]++;
  }
  const defs = [
    ['pending', `Pending (${counts.pending})`],
    ['A', `Tier A (${counts.A})`],
    ['B', `Tier B (${counts.B})`],
    ['C', `Tier C (${counts.C})`],
    ['yes', `YES (${counts.yes})`],
    ['maybe', `Maybe (${counts.maybe})`],
    ['messaged', `Messaged (${counts.messaged})`],
    ['rejected', `Rejected (${counts.rejected})`],
    ['all', `All (${counts.all})`],
  ];
  document.getElementById('tabs').innerHTML = defs.map(([k, label]) =>
    `<button class="pill-tab ${FILTER===k?'active':''}" onclick="setFilter('${k}')">${label}</button>`
  ).join('');
}

function setFilter(f) {
  FILTER = f;
  saveUiState();
  const vis = visibleItems();
  if (!vis.some(x => x.reported_no === SELECTED_NO)) {
    SELECTED_NO = vis.length ? vis[0].reported_no : null;
    IMG_IDX = 0;
  }
  renderAll();
}

function renderSidebar() {
  const vis = visibleItems();
  const el = document.getElementById('sidebar');
  if (!vis.length) {
    el.innerHTML = `<div style="padding:20px;color:var(--muted)">No listings in this view.</div>`;
    return;
  }
  el.innerHTML = vis.map(it => {
    const sb = statusBucket(it);
    const tierCls = it.tier === 'A' ? 'b-A' : it.tier === 'B' ? 'b-B' : 'b-C';
    const stCls = sb === 'yes' ? 'b-yes' : sb === 'maybe' ? 'b-maybe' : sb === 'rejected' ? 'b-rejected' : sb === 'messaged' ? 'b-messaged' : 'b-reported';
    return `<div class="list-item ${it.reported_no===SELECTED_NO?'selected':''}" onclick="selectItem(${it.reported_no})">
      <div class="row-top">
        <span><b>#${it.reported_no}</b> · <span class="badge ${tierCls}">Tier ${it.tier}</span> · ${esc(it.source)}</span>
        <span class="badge ${stCls}">${esc(sb === 'pending' ? 'pending' : sb)}</span>
      </div>
      <div class="item-title" dir="auto">${esc(it.poster || '(poster)')}</div>
      <div class="item-sub" dir="auto" style="color:#7dd3fc">${esc(regionLabel(it.region))}</div>
      <div class="item-sub" dir="auto">${esc(it.summary)}</div>
    </div>`;
  }).join('');
}

function esc(s) {
  return String(s || '').replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
}

function selectItem(no) {
  flushNoteAutoSave();
  SELECTED_NO = no;
  IMG_IDX = 0;
  renderAll();
}

function renderDetail() {
  const el = document.getElementById('detail');
  const it = ALL.find(x => x.reported_no === SELECTED_NO);
  if (!it) {
    el.innerHTML = `<div style="color:var(--muted)">Select a listing from the left.</div>`;
    return;
  }
  const imgs = it.images || [];
  if (IMG_IDX >= imgs.length) IMG_IDX = 0;
  const sb = statusBucket(it);

  const metaChips = [
    `<span class="chip"><b>Source:</b> ${esc(it.group || it.source)}</span>`,
    `<span class="chip"><b>Region:</b> ${esc(regionLabel(it.region))}</span>`,
    it.meta?.area ? `<span class="chip" dir="auto"><b>Area:</b> ${esc(it.meta.area)}</span>` : '',
    it.meta?.size ? `<span class="chip"><b>Size:</b> ${esc(it.meta.size)}</span>` : '',
    it.meta?.dates ? `<span class="chip"><b>Dates:</b> ${esc(it.meta.dates)}</span>` : '',
    it.meta?.price ? `<span class="chip"><b>Price:</b> ${esc(it.meta.price)}</span>` : '',
    it.phone ? `<span class="chip"><b>Phone:</b> ${esc(it.phone)}</span>` : '',
  ].filter(Boolean).join('');

  const galleryHtml = imgs.length ? `
    <div class="gallery">
      <img class="gallery-main" referrerpolicy="no-referrer" src="${esc(imgs[IMG_IDX])}"
           onclick="openLightbox(this.src)" onerror="this.style.display='none'">
      <div class="thumbs">
        ${imgs.map((u, idx) => `<img referrerpolicy="no-referrer" src="${esc(u)}" class="${idx===IMG_IDX?'active':''}" onclick="IMG_IDX=${idx};renderDetail()" onerror="this.style.display='none'">`).join('')}
      </div>
    </div>` : `<div class="chip" style="color:var(--muted)">No cached photos — click "Open Original ↗" to view photos on the source site.</div>`;

  const reasons = ['Too small / 1BR', 'Too short (<2w)', 'Too long (2+ mo)', 'Wrong dates', 'Over budget', 'Bad area', 'Rooms/couple only'];

  el.innerHTML = `
    <div class="card-head">
      <div>
        <h1 dir="auto">#${it.reported_no} — ${esc(it.title || it.summary)}</h1>
        <div style="color:var(--muted);font-size:13px;margin-top:4px">Poster: <b>${esc(it.poster)}</b> · Status: <b>${esc(it.status)}</b>${it.verdict ? ` · Note: <i>${esc(it.verdict)}</i>` : ''}</div>
      </div>
      <div style="display:flex;gap:8px;flex-wrap:wrap">
        <a class="btn btn-sec" href="${esc(it.permalink)}" target="_blank" rel="noopener">Open Original ↗</a>
        ${isAirbnbItem(it) ? `<a class="btn btn-sec" href="${esc(directSearchUrl(it.title, (it.meta||{}).area))}" target="_blank" rel="noopener">🔎 Find Direct</a>` : ''}
        ${isAirbnbItem(it) && imgs[IMG_IDX || 0] ? `<a class="btn btn-sec" href="${esc(googleLensUrl(imgs[IMG_IDX || 0]))}" target="_blank" rel="noopener">🖼️ Google Lens</a>` : ''}
        ${it.whatsapp_url ? `<a class="btn btn-wa" href="${esc(it.whatsapp_url)}" target="_blank" rel="noopener">WhatsApp ↗</a>` : ''}
      </div>
    </div>

    <div class="actions-bar">
      <button class="btn btn-yes" onclick="submitVerdict('yes')">✓ YES (Keep)</button>
      <button class="btn btn-maybe" onclick="submitVerdict('maybe')">? MAYBE</button>
      <button class="btn btn-msg" onclick="submitVerdict('messaged')">💬 MESSAGED</button>
      <button class="btn btn-no" onclick="submitVerdict('rejected')">✕ NO (Reject)</button>
      <button class="btn btn-sec" onclick="submitVerdict('reported')">↺ Reset</button>
      <label style="font-size:12px;color:var(--muted);margin-left:auto;display:flex;align-items:center;gap:5px;cursor:pointer">
        <input type="checkbox" id="autoAdv" ${window._autoAdv!==false?'checked':''} onchange="window._autoAdv=this.checked"> Auto-advance
      </label>
    </div>

    <div class="verdict-box">
      <div class="verdict-row">
        <textarea id="verdictInput" rows="3" dir="auto" placeholder="Comments / notes about this apartment (auto-saves as you type, Cmd/Ctrl+Enter to save now)..." oninput="scheduleNoteAutoSave()" onblur="flushNoteAutoSave()" onkeydown="if((event.metaKey||event.ctrlKey)&&event.key==='Enter'){event.preventDefault();saveNoteOnly(false);}">${esc(it.verdict)}</textarea>
        <div style="display:flex;flex-direction:column;gap:4px;align-items:center">
          <button class="btn btn-sec" style="white-space:nowrap" onclick="saveNoteOnly(false)">💾 Save note</button>
          <span id="noteSaveState" style="font-size:11px;color:var(--muted);min-width:58px;text-align:center">${(it.verdict || '').trim() ? '✓ Saved' : ''}</span>
        </div>
      </div>
      <div class="verdict-pills">
        ${reasons.map(r => `<button class="reason-pill" onclick="quickReject('${esc(r)}')">✕ ${esc(r)}</button>`).join('')}
      </div>
    </div>

    <div class="meta-row">${metaChips}</div>
    ${galleryHtml}

    <div class="text-box" dir="auto">${esc(it.full_text)}</div>
    ${it.summary && it.summary !== it.full_text ? `<div class="chip" style="color:var(--muted)" dir="auto"><b>Summary:</b> ${esc(it.summary)}</div>` : ''}
    ${(it.duplicate_permalinks||[]).length ? `<div class="chip" style="color:var(--muted)"><b>Duplicates:</b> ${(it.duplicate_permalinks||[]).map(u=>`<a href="${esc(u)}" target="_blank" style="color:var(--accent)">link</a>`).join(' · ')}</div>` : ''}
  `;
}

function openLightbox(src) {
  document.getElementById('lightboxImg').src = src;
  document.getElementById('lightbox').classList.add('open');
}

async function submitVerdict(status, forcedNote) {
  const it = ALL.find(x => x.reported_no === SELECTED_NO);
  if (!it) return;
  const note = forcedNote !== undefined ? forcedNote : (document.getElementById('verdictInput')?.value || '');
  const visBefore = visibleItems();
  const curIdx = visBefore.findIndex(x => x.reported_no === it.reported_no);

  const res = await fetch('/api/verdict', {
    method: 'POST',
    headers: {'Content-Type': 'application/json'},
    body: JSON.stringify({ reported_no: it.reported_no, status, verdict: note }),
  });
  if (!res.ok) { toast('Save failed!'); return; }
  const data = await res.json();
  it.status = status;
  it.verdict = note.trim();
  if (data && data.entry && data.entry.reviewed_at) it.reviewed_at = data.entry.reviewed_at;
  toast(`#${it.reported_no} → ${status.toUpperCase()}`);

  if (window._autoAdv !== false) {
    const visAfter = visibleItems();
    const next = visAfter.find((_, i) => i >= curIdx) || visAfter[0] || null;
    if (next) { SELECTED_NO = next.reported_no; IMG_IDX = 0; }
  }
  renderAll();
}

let _noteSaveTimer = null;
let _noteDirtyNo = null;

function setNoteSaveState(text, color) {
  const s = document.getElementById('noteSaveState');
  if (!s) return;
  s.textContent = text;
  s.style.color = color || 'var(--muted)';
}

function scheduleNoteAutoSave() {
  _noteDirtyNo = SELECTED_NO;
  setNoteSaveState('Unsaved...', 'var(--muted)');
  clearTimeout(_noteSaveTimer);
  _noteSaveTimer = setTimeout(() => { _noteSaveTimer = null; saveNoteOnly(true); }, 650);
}

function flushNoteAutoSave() {
  const hadTimer = !!_noteSaveTimer;
  if (_noteSaveTimer) {
    clearTimeout(_noteSaveTimer);
    _noteSaveTimer = null;
  }
  if (hadTimer || (_noteDirtyNo !== null && _noteDirtyNo === SELECTED_NO)) {
    saveNoteOnly(true);
  }
}

async function saveNoteOnly(silent = false) {
  if (_noteSaveTimer) {
    clearTimeout(_noteSaveTimer);
    _noteSaveTimer = null;
  }
  const targetNo = _noteDirtyNo !== null ? _noteDirtyNo : SELECTED_NO;
  const it = ALL.find(x => x.reported_no === targetNo);
  if (!it) { _noteDirtyNo = null; return; }
  const ta = document.getElementById('verdictInput');
  const note = ta ? ta.value : (it.verdict || '');
  if (note.trim() === (it.verdict || '').trim()) {
    _noteDirtyNo = null;
    if (SELECTED_NO === targetNo) setNoteSaveState(note.trim() ? '✓ Saved' : '', note.trim() ? '#4ade80' : 'var(--muted)');
    return;
  }
  if (SELECTED_NO === targetNo) setNoteSaveState('Saving...', 'var(--muted)');
  const res = await fetch('/api/verdict', {
    method: 'POST',
    headers: {'Content-Type': 'application/json'},
    body: JSON.stringify({ reported_no: it.reported_no, status: it.status, verdict: note }),
  });
  if (!res.ok) {
    if (SELECTED_NO === targetNo) setNoteSaveState('Save failed', '#f87171');
    toast('Save failed!');
    return;
  }
  const data = await res.json();
  it.verdict = note.trim();
  if (data && data.entry && data.entry.reviewed_at) it.reviewed_at = data.entry.reviewed_at;
  if (_noteDirtyNo === targetNo) _noteDirtyNo = null;
  if (SELECTED_NO === targetNo) setNoteSaveState('✓ Saved', '#4ade80');
  if (silent) {
    renderSidebar();
  } else {
    toast(`Saved note for #${it.reported_no}`);
    renderAll();
  }
}

function quickReject(reason) {
  submitVerdict('rejected', reason);
}

function renderAll() {
  renderShortlistBar();
  renderTabs();
  renderSidebar();
  renderDetail();
}

document.getElementById('openYesBtn').onclick = () => {
  const yesItems = ALL.filter(x => statusBucket(x) === 'yes');
  if (!yesItems.length) { toast('No YES listings yet'); return; }
  yesItems.forEach(x => window.open(x.permalink, '_blank'));
};

document.addEventListener('keydown', e => {
  if (MODE !== 'shortlist') return;
  if (e.target && (e.target.tagName === 'INPUT' || e.target.tagName === 'TEXTAREA' || e.target.tagName === 'SELECT')) return;
  const k = e.key.toLowerCase();
  if (k === 'y') submitVerdict('yes');
  else if (k === 'b' || k === '?') submitVerdict('maybe');
  else if (k === 'm') submitVerdict('messaged');
  else if (k === 'n') submitVerdict('rejected');
  else if (k === 'o') {
    const it = ALL.find(x => x.reported_no === SELECTED_NO);
    if (it) window.open(it.permalink, '_blank');
  } else if (e.key === 'ArrowRight' || e.key === 'ArrowDown') {
    const vis = visibleItems();
    const i = vis.findIndex(x => x.reported_no === SELECTED_NO);
    if (i >= 0 && i + 1 < vis.length) selectItem(vis[i + 1].reported_no);
  } else if (e.key === 'ArrowLeft' || e.key === 'ArrowUp') {
    const vis = visibleItems();
    const i = vis.findIndex(x => x.reported_no === SELECTED_NO);
    if (i > 0) selectItem(vis[i - 1].reported_no);
  }
});

(async () => {
  const res = await fetch('/api/listings');
  const data = await res.json();
  ALL = data.items || [];
  REGIONS_META = data.regions_meta || [];
  const initMode = loadUiState(new Set(REGIONS_META.map(r => r.id)));
  const vis = visibleItems();
  SELECTED_NO = vis.length ? vis[0].reported_no : (ALL.length ? ALL[0].reported_no : null);
  if (initMode === 'db') setMode('db');
  else renderAll();
})();
</script>
</body>
</html>
"""


class ViewerHandler(BaseHTTPRequestHandler):
    tracking_path = TRACKING_PATH
    db_path = DB_PATH

    def log_message(self, format: str, *args) -> None:
        pass

    def _send(self, code: int, body: bytes, ctype: str) -> None:
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self) -> None:
        parsed = urlparse(self.path)
        path = parsed.path
        if path == "/":
            self._send(HTTPStatus.OK, HTML_PAGE.encode("utf-8"), "text/html; charset=utf-8")
        elif path == "/api/listings":
            payload = build_payload(self.tracking_path, self.db_path)
            self._send(HTTPStatus.OK, json.dumps(payload, ensure_ascii=False).encode("utf-8"), "application/json; charset=utf-8")
        elif path == "/api/search":
            qs = {k: v[0] for k, v in parse_qs(parsed.query).items() if v}
            tracking = json.loads(self.tracking_path.read_text(encoding="utf-8")).get("entries", [])
            payload = db_search.search_db(self.db_path, tracking, qs)
            self._send(HTTPStatus.OK, json.dumps(payload, ensure_ascii=False).encode("utf-8"), "application/json; charset=utf-8")
        else:
            self._send(HTTPStatus.NOT_FOUND, b'{"error":"not found"}', "application/json")

    def do_POST(self) -> None:
        path = urlparse(self.path).path
        length = int(self.headers.get("Content-Length") or 0)
        body = json.loads(self.rfile.read(length).decode("utf-8"))
        if path == "/api/verdict":
            updated = save_verdict(
                self.tracking_path,
                int(body["reported_no"]),
                str(body["status"]),
                str(body.get("verdict") or ""),
            )
            self._send(HTTPStatus.OK, json.dumps({"ok": True, "entry": updated}, ensure_ascii=False).encode("utf-8"), "application/json; charset=utf-8")
        elif path == "/api/track":
            entry = track_db_item(
                self.tracking_path,
                dict(body["item"]),
                str(body["status"]),
                str(body.get("verdict") or ""),
            )
            self._send(HTTPStatus.OK, json.dumps({"ok": True, "entry": entry}, ensure_ascii=False).encode("utf-8"), "application/json; charset=utf-8")
        else:
            self._send(HTTPStatus.NOT_FOUND, b'{"error":"not found"}', "application/json")


def main() -> None:
    ap = argparse.ArgumentParser(description="Interactive Tel Aviv sublet review viewer")
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=8765)
    args = ap.parse_args()
    srv = ThreadingHTTPServer((args.host, args.port), ViewerHandler)
    print(f"Sublet viewer listening on http://{args.host}:{args.port}", flush=True)
    srv.serve_forever()


if __name__ == "__main__":
    main()
