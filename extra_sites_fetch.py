#!/usr/bin/env python3
"""Fetch and cache free Tel Aviv sublet/apartment websites ($0.00, non-Apify)."""
from __future__ import annotations

import concurrent.futures
import datetime
import html as html_lib
import json
import re
import sqlite3
import ssl
import subprocess
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

_SSL_CTX = ssl.create_default_context()
_SSL_CTX.check_hostname = False
_SSL_CTX.verify_mode = ssl.CERT_NONE
_HTTP_HDR = {"User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 Chrome/120.0.0.0 Safari/537.36"}
TARGET_CHECK_IN = "2027-01-04"
TARGET_CHECK_OUT = "2027-01-22"
TARGET_NIGHTS = 18


def http_get_text(url: str, timeout: int = 15) -> str:
    try:
        req = urllib.request.Request(url, headers=_HTTP_HDR)
        with urllib.request.urlopen(req, timeout=timeout, context=_SSL_CTX) as r:
            return r.read().decode("utf-8", errors="ignore")
    except Exception:
        return ""


def http_post_json(url: str, payload: dict, timeout: int = 15) -> dict:
    try:
        hdr = {**_HTTP_HDR, "Content-Type": "application/json"}
        req = urllib.request.Request(url, data=json.dumps(payload).encode("utf-8"), headers=hdr, method="POST")
        with urllib.request.urlopen(req, timeout=timeout, context=_SSL_CTX) as r:
            return json.loads(r.read().decode("utf-8", errors="ignore"))
    except Exception:
        return {}

BKK_TZ = datetime.timezone(datetime.timedelta(hours=7))


def fetch_url(url: str, timeout: int = 15) -> str:
    res = subprocess.run(
        ["curl", "-4", "-fsSL", "--max-time", str(timeout), "-A", "Mozilla/5.0", url],
        capture_output=True,
        text=True,
    )
    if res.returncode != 0:
        return ""
    return res.stdout


def strip_html(raw_html: str) -> str:
    s = re.sub(r"<(script|style|svg|noscript|header|nav|footer)[^>]*>.*?</\1>", " ", raw_html, flags=re.I | re.S)
    s = re.sub(r"<[^>]+>", " ", s)
    s = html_lib.unescape(s)
    return re.sub(r"\s+", " ", s).strip()


def ensure_table(conn: sqlite3.Connection) -> None:
    conn.execute(
        """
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
        )
        """
    )
    conn.commit()


def upsert_rows(conn: sqlite3.Connection, rows: list[dict]) -> int:
    ensure_table(conn)
    n = 0
    for r in rows:
        conn.execute(
            """
            INSERT OR REPLACE INTO extra_web_listings (
                source, listing_id, url, title, area, rooms, bedrooms,
                price_text, dates_text, description, images_json, raw_json
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                r["source"],
                str(r["listing_id"]),
                r["url"],
                r.get("title") or "",
                r.get("area") or "",
                r.get("rooms"),
                r.get("bedrooms"),
                r.get("price_text") or "",
                r.get("dates_text") or "",
                r.get("description") or "",
                json.dumps(r.get("images") or [], ensure_ascii=False),
                json.dumps(r.get("raw") or r, ensure_ascii=False),
            ),
        )
        n += 1
    conn.commit()
    return n


def append_log(log_path: Path, entry: dict) -> None:
    data = json.loads(log_path.read_text(encoding="utf-8")) if log_path.exists() else {"entries": []}
    data.setdefault("entries", []).append(entry)
    log_path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def parse_br_rooms(text: str) -> tuple[int | None, float | None]:
    br = None
    m_br = re.search(r"\b(\d)\s*(?:BR|bedroom|bedrooms|חדרי שינה)\b", text, re.I)
    if m_br:
        br = int(m_br.group(1))
    rm = None
    m_rm = re.search(r"\b(\d(?:\.\d)?)\s*(?:rooms?|חדרים)\b", text, re.I)
    if m_rm:
        rm = float(m_rm.group(1))
    elif br is not None:
        rm = float(br + 1)
    return br, rm


def fetch_homytlv() -> list[dict]:
    raw_list = json.loads(fetch_url("https://homytlv.com/wp-json/wp/v2/apartments?per_page=100") or "[]")
    out: list[dict] = []
    for item in raw_list:
        lid = str(item.get("id") or "")
        url = item.get("link") or ""
        slug = (item.get("slug") or "").lower()
        title = html_lib.unescape((item.get("title") or {}).get("rendered") or "")
        yoast = item.get("yoast_head_json") or {}
        og_title = html_lib.unescape(yoast.get("og_title") or "")
        br, rm = parse_br_rooms(f"{title} {slug} {og_title}")
        # Only fetch full HTML for 2+ BR or ambiguous family-sized units to keep requests fast
        desc = ""
        imgs: list[str] = []
        for og in yoast.get("og_image") or []:
            if isinstance(og, dict) and og.get("url"):
                imgs.append(og["url"])
        if br is None or br >= 2 or "family" in f"{title} {slug}".lower():
            page_html = fetch_url(url)
            if page_html:
                clean = strip_html(page_html)
                # capture main description snippet after property title
                desc = clean[:2500]
                if br is None:
                    br, rm = parse_br_rooms(f"{og_title} {clean[:1500]}")
                for img_u in re.findall(r"https://homytlv\.com/wp-content/uploads/[^\s\"'<>]+?\.(?:jpg|jpeg|png|webp)", page_html, re.I):
                    if "logo" not in img_u.lower() and img_u not in imgs:
                        imgs.append(img_u)
                        if len(imgs) >= 12:
                            break
        area = ""
        m_area = re.search(r"(?:in|near)\s+([A-Za-z0-9\s\-']+?)(?:,\s*Tel Aviv|\||$)", og_title, re.I)
        if m_area:
            area = m_area.group(1).strip()
        elif any(k in url.lower() for k in ("ibn-gabirol", "basel", "hayarkon", "king-george", "allenby", "kalischer", "levinski", "florentin", "mohaliver", "mohaliber", "yona-hanevi", "shefer")):
            area = slug
        out.append({
            "source": "homytlv",
            "listing_id": lid,
            "url": url,
            "title": og_title or title,
            "area": area,
            "rooms": rm,
            "bedrooms": br,
            "price_text": "Managed operator — quote via SimpleBooking",
            "dates_text": "Check live availability Jan 4–24",
            "description": desc or og_title or title,
            "images": imgs,
            "raw": {"wp_id": lid, "title": title, "og_title": og_title, "slug": slug, "link": url},
        })
    return out


def fetch_tlv2go() -> list[dict]:
    sm = fetch_url("https://tlv2go.com/property-apartments-sitemap.xml")
    urls = [u for u in re.findall(r"<loc>([^<]+)</loc>", sm) if "lang=he" not in u and "-he" not in u]
    out: list[dict] = []
    for idx, url in enumerate(urls, 1):
        page_html = fetch_url(url)
        if not page_html:
            continue
        m_t = re.search(r"<title[^>]*>(.*?)</title>", page_html, re.I | re.S)
        title = html_lib.unescape(re.sub(r"\s+", " ", m_t.group(1)).strip()) if m_t else url
        clean = strip_html(page_html)
        imgs: list[str] = []
        for iu in re.findall(r"https://tlv2go\.com/wp-content/uploads/[^\s\"'<>]+?\.(?:jpg|jpeg|png|webp)", page_html, re.I):
            if "logo" not in iu.lower() and iu not in imgs:
                imgs.append(iu)
                if len(imgs) >= 12:
                    break
        br, rm = parse_br_rooms(f"{title} {clean[:3000]}")
        # Note: tlv2go property pages cover buildings with multiple unit sizes (1BR/2BR/3BR)
        city_area = "Eilat" if "eilat" in title.lower() else ("Jerusalem" if "jerusalem" in title.lower() or "agrippa" in url.lower() else "Tel Aviv")
        out.append({
            "source": "tlv2go",
            "listing_id": url.rstrip("/").split("/")[-1] or str(idx),
            "url": url,
            "title": title,
            "area": city_area,
            "rooms": rm,
            "bedrooms": br,
            "price_text": "Managed operator — check rate per dates",
            "dates_text": "Check live availability Jan 4–24",
            "description": clean[:2500],
            "images": imgs,
            "raw": {"url": url, "title": title},
        })
    return out


def fetch_subletisrael() -> list[dict]:
    """Fetch SubletIsrael property cards across Israel & center city pages ($0.00)."""
    seen: dict[str, dict] = {}
    pages = [
        "https://subletisrael.co.il/",
        "https://subletisrael.co.il/rentals/sublet/location-givatayim/",
        "https://subletisrael.co.il/rentals/sublet/location-ramat-gan/",
        "https://subletisrael.co.il/rentals/sublet/location-tel-aviv/",
    ]
    for page_url in pages:
        h = fetch_url(page_url, timeout=20)
        if not h:
            continue
        for pid, cls, body in re.findall(r'<article id="post-(\d+)"[^>]*class="([^"]+)"[^>]*>(.*?)</article>', h, re.S):
            if pid in seen:
                continue
            locs = re.findall(r"location-([a-z0-9\-]+)", cls)
            prop_url = f"https://subletisrael.co.il/property/{pid}/"
            imgs = sorted(set(re.findall(r"https://subletisrael\.co\.il/wp-content/uploads/[^\s\"'<>\\]+?\.(?:jpg|jpeg|png|webp)", body, re.I)))
            clean_card = strip_html(re.sub(r'\[\{"u":.*?\}\]', " ", body))
            m_price = re.search(r"₪\s*([\d,]+)\s*/\s*(לילה|חודש)", clean_card)
            price_text = f"₪{m_price.group(1)} / {m_price.group(2)}" if m_price else ""
            m_br = re.search(r"חדרי שינה:\s*(\d+)", clean_card)
            br = int(m_br.group(1)) if m_br else None
            rm = float(br + 1) if br is not None else None
            m_rm = re.search(r"(\d+(?:\.\d)?)\s*חד(?:רים|')", clean_card)
            if m_rm:
                rm = float(m_rm.group(1))
            area = ", ".join(locs)
            # Fetch full property page for Center/TLV/RG/Givatayim candidates
            desc = clean_card
            posted_at = ""
            if any(k in locs for k in ("tel-aviv", "givatayim", "ramat-gan", "florentine", "ramat-aviv", "herzliya")):
                phtml = fetch_url(prop_url, timeout=15)
                if phtml:
                    m_mod = re.search(r'article:modified_time"\s+content="([^"]+)"', phtml)
                    if m_mod:
                        posted_at = m_mod.group(1)
                    pclean = strip_html(phtml)
                    desc = f"{clean_card}\n\n{pclean[:2000]}"
            seen[pid] = {
                "source": "subletisrael",
                "listing_id": pid,
                "url": prop_url,
                "title": clean_card[:140],
                "area": area,
                "rooms": rm,
                "bedrooms": br,
                "price_text": price_text,
                "dates_text": "Check owner via WhatsApp",
                "description": desc,
                "images": imgs[:12],
                "raw": {"pid": pid, "locations": locs, "posted_at": posted_at, "city": area},
            }
    return list(seen.values())


def fetch_subletli() -> list[dict]:
    """Fetch Subletli listings via sitemap & city pages ($0.00)."""
    ids: list[str] = []
    for u in (
        "https://www.subletli.com/sitemap.xml",
        "https://www.subletli.com/",
        "https://www.subletli.com/sublet/givatayim",
        "https://www.subletli.com/sublet/ramat-gan",
        "https://www.subletli.com/sublet/tel-aviv",
    ):
        txt = fetch_url(u, timeout=15)
        for lid in re.findall(r"/listing/([a-zA-Z0-9\-]{8,})", txt):
            if lid not in ids:
                ids.append(lid)
    out: list[dict] = []
    for lid in ids:
        lurl = f"https://www.subletli.com/listing/{lid}"
        lh = fetch_url(lurl, timeout=15)
        if not lh:
            continue
        m_t = re.search(r"<title[^>]*>(.*?)</title>", lh, re.I | re.S)
        title = html_lib.unescape(re.sub(r"\s+", " ", m_t.group(1)).strip()) if m_t else lurl
        clean = strip_html(lh)
        br, rm = parse_br_rooms(f"{title} {clean[:1500]}")
        m_price = re.search(r"₪\s*([\d,]+)\s*(לחודש|ללילה)", clean)
        price_text = f"₪{m_price.group(1)} {m_price.group(2)}" if m_price else ""
        imgs = sorted(set(re.findall(r"https://[^\s\"'<>\\]+supabase\.co/storage/[^\s\"'<>\\]+\.(?:jpg|jpeg|png|webp)", lh, re.I)))
        area = "גבעתיים" if "גבעתיים" in clean[:600] else ("רמת גן" if "רמת גן" in clean[:600] else ("תל אביב" if "תל אביב" in clean[:600] else title))
        out.append({
            "source": "subletli",
            "listing_id": lid,
            "url": lurl,
            "title": title,
            "area": area,
            "rooms": rm,
            "bedrooms": br,
            "price_text": price_text,
            "dates_text": clean[:250],
            "description": clean[:2500],
            "images": imgs[:12],
            "raw": {"lid": lid, "title": title, "city": area},
        })
    return out


def fetch_sublets_co_il() -> dict:
    raw = fetch_url("https://api.sublets.co.il/api/properties")
    try:
        data = json.loads(raw) if raw else {}
    except Exception:
        data = {"raw": raw[:300]}
    return data


def fetch_thelocalstay_tlv() -> list[dict]:
    html = fetch_url("https://thelocalstay.com/search.aspx?lid=6835")
    pids = sorted(set(re.findall(r"details\.aspx\?PropertyID=(\d+)", html)))
    # Verify whether search.aspx?lid=6835 actually returned Tel Aviv properties or defaulted to NYC
    tlv_items = []
    for pid in pids[:15]:
        block_m = re.search(rf"PropertyID={pid}.*?</div>\s*</div>\s*</div>", html, re.S)
        txt = strip_html(block_m.group(0)) if block_m else ""
        if "tel aviv" in txt.lower() or "israel" in txt.lower():
            tlv_items.append({"pid": pid, "url": f"https://thelocalstay.com/details.aspx?PropertyID={pid}", "text": txt})
    return tlv_items


def fetch_holyguest() -> list[dict]:
    """Fetch all HolyGuest Tel Aviv listings + live Jan 4-24 availability & exact ILS quotes ($0.00)."""
    data = json.loads(http_get_text("https://booking.holyguest.com/api/listings", timeout=25) or "{}")
    raw_list = data.get("listings") or []
    tlv_list = [
        x for x in raw_list
        if re.search(r"tel\s*aviv|giv'?atayim|ramat\s*gan", x.get("city") or "", re.I)
    ]
    ids = [x["id"] for x in tlv_list if x.get("id")]
    available_ids: set[str] = set()
    for i in range(0, len(ids), 50):
        chunk = ids[i:i + 50]
        res = http_post_json(
            "https://booking.holyguest.com/api/availability",
            {"listingIds": chunk, "checkIn": TARGET_CHECK_IN, "checkOut": TARGET_CHECK_OUT},
            timeout=20,
        )
        for aid in res.get("available") or []:
            available_ids.add(aid)

    # Fetch live exact 20-night quotes for available family-sized units (br>=2, acc>=4, basePrice<=900)
    to_quote = [
        x["id"] for x in tlv_list
        if x.get("id") in available_ids
        and (x.get("bedrooms") or 0) >= 2
        and (x.get("accommodates") or 0) >= 4
        and (x.get("basePrice") or 999999) <= 900
    ]

    def _quote(lid: str) -> tuple[str, dict]:
        res = http_post_json(
            "https://booking.holyguest.com/api/quote",
            {
                "listingId": lid,
                "checkIn": TARGET_CHECK_IN,
                "checkOut": TARGET_CHECK_OUT,
                "guests": 4,
                "adults": 2,
                "children": 2,
                "currency": "ILS",
            },
            timeout=15,
        )
        return lid, (res.get("quote") or {}) if res.get("ok") else {}

    quotes: dict[str, dict] = {}
    if to_quote:
        with concurrent.futures.ThreadPoolExecutor(max_workers=4) as ex:
            for lid, q in ex.map(_quote, to_quote):
                if q:
                    quotes[lid] = q

    out: list[dict] = []
    for x in tlv_list:
        lid = str(x.get("id") or "")
        is_avail = lid in available_ids
        q = quotes.get(lid) or {}
        br = int(x["bedrooms"]) if x.get("bedrooms") is not None else None
        rm = float(br + 1) if br is not None else None
        acc = x.get("accommodates")
        base_n = float(x["basePrice"]) if x.get("basePrice") is not None else None
        q_total = float(q["total"]) if q.get("total") is not None else None
        q_nightly_allin = round(q_total / TARGET_NIGHTS) if q_total else None
        nightly_ils = q_nightly_allin if q_nightly_allin else (round(base_n) if base_n else None)
        monthly_ils = round(nightly_ils * 30) if nightly_ils else None
        if q_total:
            price_text = f"{round(q_total):,} ₪ / 20n quote (~{q_nightly_allin:,} ₪/n, ~{monthly_ils:,} ₪/mo)"
        elif base_n:
            price_text = f"from {round(base_n):,} ₪/n (~{monthly_ils:,} ₪/mo base)"
        else:
            price_text = "Quote on site"
        if is_avail:
            dates_text = f"Available {TARGET_CHECK_IN} → {TARGET_CHECK_OUT} ({TARGET_NIGHTS}n)"
        else:
            dates_text = f"Unavailable {TARGET_CHECK_IN} → {TARGET_CHECK_OUT} (check other dates)"
        safe_room = "MAMAD" if x.get("hasSafeRoom") else ""
        rating_str = f"★{x['rating']} ({x.get('reviewsCount') or 0})" if x.get("rating") else ""
        meta_bits = [
            f"{br}BR" if br is not None else "",
            f"max {acc} guests" if acc else "",
            f"{x.get('bathrooms')} bath" if x.get("bathrooms") else "",
            safe_room,
            rating_str,
        ]
        desc = " | ".join(b for b in meta_bits if b)
        if q_total:
            desc += f" | Live quote: {round(q_total):,} ₪ incl. cleaning ({round(q.get('cleaningFee') or 0)} ₪) & taxes ({round(q.get('taxes') or 0)} ₪)"
        raw_desc = (x.get("description") or "").strip()
        if raw_desc:
            desc = f"{desc}\n{raw_desc[:1200]}"
        url = (
            f"https://booking.holyguest.com/listings/{lid}"
            f"?checkIn={TARGET_CHECK_IN}&checkOut={TARGET_CHECK_OUT}&adults=2&children=2&currency=ILS"
        )
        imgs = (x.get("images") or [])[:6]
        area = x.get("address") or x.get("neighborhood") or x.get("city") or "Tel Aviv"
        out.append({
            "source": "holyguest",
            "listing_id": lid,
            "url": url,
            "title": (x.get("title") or "").strip(),
            "area": area,
            "rooms": rm,
            "bedrooms": br,
            "price_text": price_text,
            "dates_text": dates_text,
            "description": desc,
            "images": imgs,
            "raw": {
                "city": x.get("city") or "Tel Aviv",
                "lat": x.get("lat"),
                "lng": x.get("lng"),
                "accommodates": acc,
                "bathrooms": x.get("bathrooms"),
                "has_safe_room": bool(x.get("hasSafeRoom")),
                "available_target": is_avail,
                "base_nightly_ils": base_n,
                "quote_total_ils": q_total,
                "quote_nightly_ils": q_nightly_allin,
                "quote_cleaning_ils": q.get("cleaningFee"),
                "quote_taxes_ils": q.get("taxes"),
                "nightly_ils": nightly_ils,
                "monthly_ils": monthly_ils,
                "rating": x.get("rating"),
                "reviews_count": x.get("reviewsCount"),
                "start_date": TARGET_CHECK_IN if is_avail else None,
                "end_date": TARGET_CHECK_OUT if is_avail else None,
                "poster": "HolyGuest (direct)",
            },
        })
    return out


def fetch_feelhome() -> list[dict]:
    """Fetch Feelhome Tel Aviv apartments from EN sitemap + Schema.org JSON-LD ($0.00)."""
    sm = http_get_text("https://www.feelhome.co.il/olb-sitemap/?lang=EN", timeout=20)
    urls = [
        u for u in dict.fromkeys(re.findall(r"<loc>(.*?)</loc>", sm))
        if "/rentals/apartment-" in u
        and not any(x in u.lower() for x in ("jerusalem", "herzliya", "eilat", "netanya", "ashdod", "haifa"))
    ]

    def _parse(u: str) -> dict | None:
        page = http_get_text(u, timeout=15)
        if not page:
            return None
        lds = re.findall(r'<script[^>]*ld\+json[^>]*>(.*?)</script>', page, re.I | re.S)
        prod, bc = {}, {}
        for l in lds:
            try:
                obj = json.loads(l)
            except Exception:
                continue
            if obj.get("@type") == "Product":
                prod = obj
            elif obj.get("@type") == "BreadcrumbList":
                bc = obj
        m_id = re.search(r"-(\d+)\.html", u)
        lid = str(prod.get("identifier") or (m_id.group(1) if m_id else u))
        title = html_lib.unescape(prod.get("name") or "")
        desc_raw = html_lib.unescape(prod.get("description") or "")
        imgs = prod.get("image") or []
        if isinstance(imgs, str):
            imgs = [imgs]
        nb = ""
        for el in (bc.get("itemListElement") or []):
            if el.get("position") == 3:
                nb = el.get("name") or ""
        m_price = re.search(r'class=["\']precioDesde["\'][^>]*>\s*₪?\s*([\d,.]+)', page)
        if not m_price:
            m_price = re.search(r'₪\s*([\d,.]+)\s*</span>.*?/ night', page, re.S)
        nightly_ils = int(float(m_price.group(1).replace(",", ""))) if m_price else None
        monthly_ils = nightly_ils * 30 if nightly_ils else None
        price_text = f"from {nightly_ils:,} ₪/n (~{monthly_ils:,} ₪/mo base)" if nightly_ils else "Quote on site"
        txt = strip_html(page)
        m_br = re.search(r"\b(\d)\s*Bedrooms?\b", f"{title} {txt}", re.I)
        br = int(m_br.group(1)) if m_br else None
        rm = float(br + 1) if br is not None else None
        m_ppl = re.search(r"\b(\d+)\s*(?:people|guests)\b", txt, re.I)
        acc = int(m_ppl.group(1)) if m_ppl else None
        m_sqm = re.search(r"\b(\d+)\s*m²", txt)
        sqm = int(m_sqm.group(1)) if m_sqm else None
        has_mamad = bool(re.search(r"mamad|safe\s*room", f"{title} {txt}", re.I))
        m_lat = re.search(r'(?:lat|latitude)["\']?\s*[:=]\s*["\']?(32\.\d+)', page, re.I)
        m_lng = re.search(r'(?:lng|lon|longitude)["\']?\s*[:=]\s*["\']?(34\.\d+)', page, re.I)
        lat = float(m_lat.group(1)) if m_lat else None
        lng = float(m_lng.group(1)) if m_lng else None
        meta_bits = [
            f"{br}BR" if br is not None else "",
            f"max {acc} guests" if acc else "",
            f"{sqm} sqm" if sqm else "",
            "MAMAD" if has_mamad else "",
        ]
        desc = " | ".join(b for b in meta_bits if b)
        if desc_raw:
            desc = f"{desc}\n{desc_raw[:1200]}"
        area = f"{nb}, Tel Aviv" if nb else "Tel Aviv"
        return {
            "source": "feelhome",
            "listing_id": lid,
            "url": u,
            "title": title,
            "area": area,
            "rooms": rm,
            "bedrooms": br,
            "price_text": price_text,
            "dates_text": "Check live availability (direct operator)",
            "description": desc,
            "images": imgs[:6],
            "raw": {
                "city": "Tel Aviv",
                "neighborhood": nb,
                "lat": lat,
                "lng": lng,
                "accommodates": acc,
                "sqm": sqm,
                "has_safe_room": has_mamad,
                "nightly_ils": nightly_ils,
                "monthly_ils": monthly_ils,
                "poster": "Feelhome (direct)",
            },
        }

    out: list[dict] = []
    with concurrent.futures.ThreadPoolExecutor(max_workers=6) as ex:
        for item in ex.map(_parse, urls):
            if item:
                out.append(item)
    return out


def fetch_tellavista() -> list[dict]:
    """Fetch Tellavista English Tel Aviv apartments from sitemap.xml ($0.00)."""
    sm = http_get_text("https://www.tellavista.com/sitemap.xml", timeout=20)
    urls = [
        u for u in dict.fromkeys(re.findall(r"<loc>(.*?)</loc>", sm))
        if re.match(r"https://www\.tellavista\.com/tel-aviv-yafo-apartments/\d+", u)
    ]

    def _parse(u: str) -> dict | None:
        page = http_get_text(u, timeout=15)
        if not page:
            return None
        m_id = re.search(r"/tel-aviv-yafo-apartments/(\d+)-", u)
        lid = m_id.group(1) if m_id else u
        m_h1 = re.search(r"<h1[^>]*>(.*?)</h1>", page, re.I | re.S)
        title = html_lib.unescape(re.sub(r"<[^>]+>", "", m_h1.group(1))).strip() if m_h1 else ""
        title = re.sub(r",\s*Tel\s*Aviv-?Yafo\s*$", "", title, flags=re.I).strip()
        m_meta = re.search(r'<meta[^>]+name=["\']description["\'][^>]+content=["\']([^"\']+)', page, re.I)
        desc_raw = html_lib.unescape(m_meta.group(1)).strip() if m_meta else ""
        m_addr = re.search(r"located on\s+([^,]+),\s*Tel\s*Aviv", desc_raw, re.I)
        street = m_addr.group(1).strip() if m_addr else ""
        m_sum = re.search(r"Entire Apartment(.*?)floor", page, re.I | re.S)
        sum_txt = strip_html(m_sum.group(0)) if m_sum else ""
        m_rm = re.search(r"(\d+(?:\.\d)?)\s*Rooms?", sum_txt, re.I)
        m_gst = re.search(r"(\d+)\s*Guests?", sum_txt, re.I)
        m_ba = re.search(r"(\d+(?:\.\d)?)\s*Bathrooms?", sum_txt, re.I)
        m_br_t = re.search(r"\b(\d)\s*(?:BR|BD|BDR|bedrooms?)\b", f"{title} {desc_raw}", re.I)
        rm = float(m_rm.group(1)) if m_rm else None
        br = int(m_br_t.group(1)) if m_br_t else (int(max(1, rm - 1)) if rm and rm >= 2 else None)
        acc = int(m_gst.group(1)) if m_gst else None
        m_lat = re.search(r'(?:lat|latitude)[^\d]{0,15}(32\.\d+)', page, re.I)
        m_lng = re.search(r'(?:lng|longitude)[^\d]{0,15}(34\.\d+)', page, re.I)
        lat = float(m_lat.group(1)) if m_lat else None
        lng = float(m_lng.group(1)) if m_lng else None
        imgs = list(dict.fromkeys(re.findall(r'https://www\.tellavista\.com/[^\s"\']+\.(?:jpg|jpeg|webp)', page, re.I)))[:6]
        m_rev = re.search(r"Reviews\s*\((\d+)\)", page, re.I)
        rev_cnt = int(m_rev.group(1)) if m_rev else 0
        area = f"{street}, Tel Aviv-Yafo" if street else "Tel Aviv-Yafo"
        meta_bits = [
            f"{br}BR" if br is not None else "",
            f"{rm:g} rooms" if rm is not None else "",
            f"max {acc} guests" if acc else "",
            f"{m_ba.group(1)} bath" if m_ba else "",
            f"{rev_cnt} reviews" if rev_cnt else "",
        ]
        desc = " | ".join(b for b in meta_bits if b)
        if desc_raw:
            desc = f"{desc}\n{desc_raw[:1000]}"
        return {
            "source": "tellavista",
            "listing_id": lid,
            "url": f"{u}?from_date=04-01-2027&to_date=24-01-2027&total_adults=4",
            "title": title,
            "area": area,
            "rooms": rm,
            "bedrooms": br,
            "price_text": "Quote on site",
            "dates_text": "Check live quote (Jan 4–24)",
            "description": desc,
            "images": imgs,
            "raw": {
                "city": "Tel Aviv",
                "lat": lat,
                "lng": lng,
                "accommodates": acc,
                "reviews_count": rev_cnt,
                "poster": "Tellavista (direct)",
            },
        }

    out: list[dict] = []
    with concurrent.futures.ThreadPoolExecutor(max_workers=6) as ex:
        for item in ex.map(_parse, urls):
            if item:
                out.append(item)
    return out


def fetch_cozyrentals() -> list[dict]:
    """Fetch CozyRentals Givatayim, Ramat Gan & Tel Aviv-Yafo listings via /api/v1/properties ($0.00)."""
    target_cities = ("givatayim", "ramat-gan", "tel-aviv-yafo")
    raw_items: list[dict] = []
    seen_ids: set[str] = set()
    for city_slug in target_cities:
        page = 1
        while True:
            txt = http_get_text(
                f"https://cozyrentals.co.il/api/v1/properties?city={city_slug}&per_page=50&page={page}",
                timeout=20,
            )
            if not txt:
                break
            data = json.loads(txt)
            batch = data.get("data") or []
            for x in batch:
                lid = str(x.get("id") or "")
                if lid and lid not in seen_ids:
                    seen_ids.add(lid)
                    raw_items.append(x)
            last_page = ((data.get("meta") or {}).get("last_page") or 1) if isinstance(data.get("meta"), dict) else (data.get("last_page") or 1)
            if page >= int(last_page) or not batch:
                break
            page += 1

    def _enrich(x: dict) -> dict:
        slug = x.get("slug") or ""
        detail = {}
        if slug:
            quoted = urllib.parse.quote(slug, safe="-")
            dtxt = http_get_text(f"https://cozyrentals.co.il/api/v1/properties/{quoted}", timeout=15)
            if dtxt:
                try:
                    dj = json.loads(dtxt)
                    detail = dj.get("data", dj) if isinstance(dj, dict) else {}
                except Exception:
                    detail = {}
        obj = {**x, **detail} if detail else x
        lid = str(obj.get("id") or "")
        city_obj = obj.get("city") or {}
        city_en = city_obj.get("name_en") or ""
        city_he = city_obj.get("name") or ""
        city_name = city_en or city_he or ""
        addr = (obj.get("address") or "").strip()
        area = ", ".join(p for p in (addr, city_en or city_he) if p) or city_name
        title = (obj.get("title") or obj.get("title_en") or "").strip()
        if obj.get("title_en") and obj.get("title") and obj["title_en"] != obj["title"]:
            title = f"{obj['title']} ({obj['title_en']})"
        rooms_val = float(obj["rooms"]) if obj.get("rooms") not in (None, "") else None
        beds_val = obj.get("beds")
        sqm = obj.get("sqm")
        max_g = obj.get("max_guests")
        # Estimate bedrooms conservatively from rooms/layout
        br = None
        if rooms_val is not None:
            br = int(max(1, round(rooms_val - 1))) if rooms_val >= 2 else 1
        base_price = float(obj["price"]) if obj.get("price") not in (None, "") else None
        wk_night = float(obj["price_per_week_night"]) if obj.get("price_per_week_night") not in (None, "") else None
        mo_night = float(obj["price_per_month_night"]) if obj.get("price_per_month_night") not in (None, "") else None
        period = (obj.get("period") or "night").lower()
        nightly_ils = None
        monthly_ils = None
        if base_price:
            if "month" in period:
                monthly_ils = round(base_price)
                nightly_ils = round(base_price / 30)
            else:
                eff_n = wk_night or base_price
                nightly_ils = round(eff_n)
                monthly_ils = round((mo_night or eff_n) * 30)
        price_bits = []
        if base_price:
            if "month" in period:
                price_bits.append(f"{round(base_price):,} ₪/mo (~{nightly_ils:,} ₪/n)")
            else:
                p_lbl = f"{round(base_price):,} ₪/n"
                if wk_night and wk_night != base_price:
                    p_lbl += f" (wk: {round(wk_night):,} ₪/n)"
                if mo_night:
                    p_lbl += f" (mo: {round(mo_night):,} ₪/n)"
                p_lbl += f" (~{monthly_ils:,} ₪/mo)"
                price_bits.append(p_lbl)
        price_text = " · ".join(price_bits) if price_bits else "Quote on site"
        min_n = obj.get("min_nights")
        avail_from = obj.get("available_from") or ""
        dates_text = f"Min {min_n} nights" if min_n else "Check live availability"
        if avail_from:
            dates_text = f"From {avail_from} · {dates_text}"
        host_name = (obj.get("host") or {}).get("name") or "CozyRentals host"
        desc_body = (obj.get("description") or obj.get("description_en") or "").strip()
        meta_bits = [
            f"{obj.get('type') or ''}".strip(),
            f"{rooms_val:g}r" if rooms_val else "",
            f"{beds_val} beds" if beds_val else "",
            f"max {max_g} guests" if max_g else "",
            f"{sqm} sqm" if sqm else "",
            f"★{obj['rating']} ({obj.get('rating_count') or 0})" if obj.get("rating") else "",
        ]
        desc = " | ".join(b for b in meta_bits if b)
        if desc_body:
            desc = f"{desc}\n{desc_body[:1200]}"
        imgs: list[str] = []
        for c in ([obj.get("cover")] if isinstance(obj.get("cover"), str) else []):
            if c.startswith("http"):
                imgs.append(c)
        for im in (obj.get("images") or obj.get("gallery") or []):
            u = im.get("url") if isinstance(im, dict) else (im if isinstance(im, str) else "")
            if u and u.startswith("http") and u not in imgs:
                imgs.append(u)
        url = f"https://cozyrentals.co.il/listing/{urllib.parse.quote(slug, safe='-')}/" if slug else f"https://cozyrentals.co.il/search/?city={city_obj.get('slug') or ''}"
        return {
            "source": "cozyrentals",
            "listing_id": lid,
            "url": url,
            "title": title,
            "area": area,
            "rooms": rooms_val,
            "bedrooms": br,
            "price_text": price_text,
            "dates_text": dates_text,
            "description": desc,
            "images": imgs[:6],
            "raw": {
                "city": city_en or city_he,
                "city_slug": city_obj.get("slug") or "",
                "lat": obj.get("lat"),
                "lng": obj.get("lng"),
                "accommodates": max_g,
                "beds": beds_val,
                "sqm": sqm,
                "min_nights": min_n,
                "base_nightly_ils": base_price if "month" not in period else None,
                "price_per_week_night": wk_night,
                "price_per_month_night": mo_night,
                "nightly_ils": nightly_ils,
                "monthly_ils": monthly_ils,
                "rating": obj.get("rating"),
                "reviews_count": obj.get("rating_count"),
                "listing_type": obj.get("type"),
                "poster": f"{host_name} (CozyRentals)",
            },
        }

    out: list[dict] = []
    with concurrent.futures.ThreadPoolExecutor(max_workers=6) as ex:
        for item in ex.map(_enrich, raw_items):
            out.append(item)
    return out


def fetch_myguesttlv() -> list[dict]:
    """Fetch MyGuestTLV apartments from properties-sitemap.xml ($0.00)."""
    sm = http_get_text("https://myguesttlv.com/properties-sitemap.xml", timeout=20)
    urls = [
        u for u in dict.fromkeys(re.findall(r"<loc>(.*?)</loc>", sm))
        if u.rstrip("/") != "https://myguesttlv.com/appartments"
        and "/appartments/" in u
    ]

    def _parse(u: str) -> dict | None:
        page = http_get_text(u, timeout=15)
        if not page:
            return None
        slug = u.rstrip("/").split("/")[-1]
        m_h1 = re.search(r"<h1[^>]*>(.*?)</h1>", page, re.I | re.S)
        title = html_lib.unescape(re.sub(r"<[^>]+>", "", m_h1.group(1))).strip() if m_h1 else slug
        txt = strip_html(page)
        # Address usually sits right after <h1>: "Dizengoff St 290, Tel Aviv-Yafo, Israel"
        m_addr = re.search(re.escape(title) + r"\s+([^|\n]{4,70}?,\s*Tel\s*Aviv[-–\s]*(?:Yafo|Jaffa)(?:,\s*Israel)?)", txt, re.I)
        if not m_addr:
            m_addr = re.search(r"([A-Za-zא-ת0-9\-\.'\"]+(?:\s+[A-Za-zא-ת0-9\-\.'\"]+){0,4},\s*Tel\s*Aviv[-–\s]*(?:Yafo|Jaffa))", txt, re.I)
        area = m_addr.group(1).strip() if m_addr else "Tel Aviv"
        if "My Guest" in area or "Menu" in area or "bath" in area.lower():
            area = "Tel Aviv"
        m_br = re.search(r"\b(\d)\s*bedrooms?\b", f"{title} {txt}", re.I)
        m_bed = re.search(r"\b(\d)\s*beds?\b", txt, re.I)
        m_ba = re.search(r"\b(\d(?:\.\d)?)\s*baths?\b", txt, re.I)
        m_gst = re.search(r"\b(\d+)\s*guests?\b", txt, re.I)
        m_sqm = re.search(r"\b(\d+)\s*(?:m²|sqm)\b", txt, re.I)
        br = int(m_br.group(1)) if m_br else None
        rm = float(br + 1) if br is not None else None
        acc = int(m_gst.group(1)) if m_gst else None
        beds = int(m_bed.group(1)) if m_bed else None
        sqm = int(m_sqm.group(1)) if m_sqm else None
        m_desc = re.search(r"Description\s*:\s*(.{30,1500})", txt, re.I)
        desc_body = m_desc.group(1).strip() if m_desc else ""
        # Clean trailing duplicate nav/footer noise if present
        desc_body = re.split(r"(?:Amenities|Check-in|Location|Reviews|Book now|Related listings)", desc_body, maxsplit=1)[0].strip()
        m_lat = re.search(r'(?:lat|latitude)["\']?\s*[:=]\s*["\']?(32\.\d+)', page, re.I)
        m_lng = re.search(r'(?:lng|lon|longitude)["\']?\s*[:=]\s*["\']?(34\.\d+)', page, re.I)
        lat = float(m_lat.group(1)) if m_lat else None
        lng = float(m_lng.group(1)) if m_lng else None
        imgs = list(dict.fromkeys(re.findall(r'https://myguesttlv\.com/wp-content/uploads/[^\s"\']+\.(?:jpg|jpeg|webp)', page, re.I)))
        # Skip thumbnail duplicates like -150x150
        imgs = [i for i in imgs if not re.search(r"-\d+x\d+\.", i)][:6]
        meta_bits = [
            f"{br}BR" if br is not None else "",
            f"{beds} beds" if beds else "",
            f"max {acc} guests" if acc else "",
            f"{m_ba.group(1)} baths" if m_ba else "",
            f"{sqm} sqm" if sqm else "",
        ]
        desc = " | ".join(b for b in meta_bits if b)
        if desc_body:
            desc = f"{desc}\n{desc_body[:1000]}"
        return {
            "source": "myguesttlv",
            "listing_id": slug,
            "url": u,
            "title": title,
            "area": area,
            "rooms": rm,
            "bedrooms": br,
            "price_text": "Quote on site",
            "dates_text": "Check live quote (direct operator)",
            "description": desc,
            "images": imgs,
            "raw": {
                "city": "Tel Aviv",
                "lat": lat,
                "lng": lng,
                "accommodates": acc,
                "beds": beds,
                "sqm": sqm,
                "poster": "MyGuestTLV (direct)",
            },
        }

    out: list[dict] = []
    with concurrent.futures.ThreadPoolExecutor(max_workers=6) as ex:
        for item in ex.map(_parse, urls):
            if item:
                out.append(item)
    return out


def fetch_israpart() -> list[dict]:
    """Fetch IsrApart English accommodation pages from mphb_room_type-sitemap.xml ($0.00)."""
    sm = http_get_text("https://israpart.com/mphb_room_type-sitemap.xml", timeout=20)
    urls = [
        u for u in dict.fromkeys(re.findall(r"<loc>(.*?)</loc>", sm))
        if re.match(r"https://israpart\.com/accommodation/[^/]+/$", u)
    ]

    city_pats = [
        ("Bat Yam", r"\bin\s+bat\s*yam\b|\bbat\s*yam\b|בת\s*ים"),
        ("Holon", r"\bin\s+holon\b|\bholon\b|חולון"),
        ("Eilat", r"\bin\s+eilat\b|\beilat\b|אילת"),
        ("Raanana", r"\bin\s+ra'?anana\b|\bra'?anana\b|רעננה"),
        ("Herzliya", r"\bin\s+herzliya\b|\bherzliya\b|הרצליה"),
        ("Netanya", r"\bin\s+netanya\b|\bnetanya\b|נתניה"),
        ("Jerusalem", r"\bin\s+jerusalem\b|\bjerusalem\b|ירושלים"),
        ("Haifa", r"\bin\s+haifa\b|\bhaifa\b|חיפה"),
        ("Givatayim", r"\bgiv'?atayim\b|גבעתיים"),
        ("Ramat Gan", r"\bramat\s*gan\b|רמת\s*גן"),
        ("Tel Aviv", r"\b(?:tel[\s\-]*aviv|jaffa|yafo)\b|תל[\s\-]*אביב|יפו"),
    ]

    def _parse(u: str) -> dict | None:
        page = http_get_text(u, timeout=15)
        if not page:
            return None
        slug = u.rstrip("/").split("/")[-1]
        m_h1 = re.search(r"<h1[^>]*>(.*?)</h1>", page, re.I | re.S)
        title = html_lib.unescape(re.sub(r"<[^>]+>", "", m_h1.group(1))).strip() if m_h1 else slug
        txt = strip_html(page)
        body_start = txt.find(title)
        body = txt[body_start:] if body_start != -1 else txt
        body = re.split(r"(?:Reservation Form|Check-in|Availability|Related|All rights reserved)", body, maxsplit=1)[0].strip()
        city = ""
        search_txt = f"{title} {body[:350]}"
        for cname, pat in city_pats:
            if re.search(pat, search_txt, re.I):
                city = cname
                break
        if city == "Tel Aviv" and re.search(r"\bjaffa\b", search_txt, re.I):
            area_lbl = "Jaffa, Tel Aviv"
        else:
            area_lbl = city or "Israel"
        m_br = re.search(r"\b(\d)\s*[-\s]*bedrooms?\b", body, re.I)
        m_ad = re.search(r"\b(\d+)\s*(?:adults?|guests?|people)\b", body, re.I)
        m_sqm = re.search(r"\b(\d+)\s*m²", body, re.I)
        br = int(m_br.group(1)) if m_br else (0 if "studio" in title.lower() else None)
        rm = float(br + 1) if br is not None else None
        acc = int(m_ad.group(1)) if m_ad else None
        sqm = int(m_sqm.group(1)) if m_sqm else None
        m_price = re.search(r"(?:₪|ILS)\s*([\d,.]+)|([\d,.]+)\s*(?:₪|ILS)", body, re.I)
        nightly_ils = int(float((m_price.group(1) or m_price.group(2)).replace(",", ""))) if m_price else None
        monthly_ils = nightly_ils * 30 if nightly_ils else None
        price_text = f"from {nightly_ils:,} ₪/n (~{monthly_ils:,} ₪/mo base)" if nightly_ils else "Quote on site"
        imgs = list(dict.fromkeys(re.findall(r'https://israpart\.com/wp-content/uploads/[^\s"\']+\.(?:jpg|jpeg|webp)', page, re.I)))
        imgs = [i for i in imgs if not re.search(r"-\d+x\d+\.", i)][:6]
        meta_bits = [
            city or "Unknown city",
            f"{br}BR" if br is not None else "",
            f"max {acc} guests" if acc else "",
            f"{sqm} sqm" if sqm else "",
        ]
        desc = " | ".join(b for b in meta_bits if b) + "\n" + body[:1100]
        return {
            "source": "israpart",
            "listing_id": slug,
            "url": u,
            "title": title,
            "area": area_lbl,
            "rooms": rm,
            "bedrooms": br,
            "price_text": price_text,
            "dates_text": "Check live availability (direct operator)",
            "description": desc,
            "images": imgs,
            "raw": {
                "city": city,
                "accommodates": acc,
                "sqm": sqm,
                "nightly_ils": nightly_ils,
                "monthly_ils": monthly_ils,
                "poster": "IsrApart (direct)",
            },
        }

    out: list[dict] = []
    with concurrent.futures.ThreadPoolExecutor(max_workers=6) as ex:
        for item in ex.map(_parse, urls):
            if item:
                out.append(item)
    return out


def fetch_seanrent() -> list[dict]:
    """Fetch Sea N' Rent Tel Aviv/Givatayim/Ramat Gan listings via sitemap.xml + VacationRental JSON-LD ($0.00)."""
    sm = http_get_text("https://booking.seanrent.com/sitemap.xml", timeout=20)
    urls = [
        u for u in dict.fromkeys(re.findall(r"<loc>(.*?)</loc>", sm))
        if "/en-US/l/" in u
    ]

    def _parse(u: str) -> dict | None:
        page = http_get_text(u, timeout=15)
        if not page:
            return None
        m_id = re.search(r"/en-US/l/([a-f0-9]+)", u)
        lid = m_id.group(1) if m_id else u
        lds = re.findall(r'<script[^>]*ld\+json[^>]*>(.*?)</script>', page, re.I | re.S)
        vr = {}
        for l in lds:
            try:
                obj = json.loads(l)
            except Exception:
                continue
            if obj.get("@type") == "VacationRental":
                vr = obj
                break
        if not vr:
            return None
        addr_obj = vr.get("address") or {}
        city = (addr_obj.get("addressLocality") or "").strip()
        street = (addr_obj.get("streetAddress") or "").strip()
        # Keep only TLV / Givatayim / Ramat Gan (skip Haifa, Nahariya, Netanya, Herzliya, Ramat HaSharon, etc.)
        if city and not re.search(r"tel[\s\-]*aviv|jaffa|yafo|giv'?atayim|ramat\s*gan", city, re.I):
            return None
        title = html_lib.unescape(vr.get("name") or "").strip()
        desc_raw = html_lib.unescape(vr.get("description") or "").strip()
        geo = vr.get("geo") or {}
        lat = geo.get("latitude")
        lng = geo.get("longitude")
        cp = vr.get("containsPlace") or {}
        occ = (cp.get("occupancy") or {}).get("value") if isinstance(cp.get("occupancy"), dict) else None
        txt = strip_html(page)
        m_br = re.search(r"\b(\d)\s*(?:BR|Bedrooms?)\b", f"{title} {txt}", re.I)
        m_ba = re.search(r"\b(\d(?:\.\d)?)\s*Bathrooms?\b", txt, re.I)
        br = int(m_br.group(1)) if m_br else (0 if "studio" in title.lower() else None)
        rm = float(br + 1) if br is not None else None
        has_mamad = bool(re.search(r"\bmamad\b|safe\s*room", f"{title} {desc_raw}", re.I))
        ag = vr.get("aggregateRating") or {}
        rating = ag.get("ratingValue")
        rev_cnt = ag.get("reviewCount") or 0
        imgs = vr.get("image") or []
        if isinstance(imgs, str):
            imgs = [imgs]
        meta_bits = [
            f"{br}BR" if br is not None else "",
            f"max {occ} guests" if occ else "",
            f"{m_ba.group(1)} bath" if m_ba else "",
            "MAMAD" if has_mamad else "",
            f"★{rating} ({rev_cnt})" if rating else "",
        ]
        desc = " | ".join(b for b in meta_bits if b)
        if desc_raw:
            desc = f"{desc}\n{desc_raw[:1200]}"
        area = street or city or "Tel Aviv"
        book_url = f"{u}?checkIn={TARGET_CHECK_IN}&checkOut={TARGET_CHECK_OUT}&guests=4&currency=ILS"
        return {
            "source": "seanrent",
            "listing_id": lid,
            "url": book_url,
            "title": title,
            "area": area,
            "rooms": rm,
            "bedrooms": br,
            "price_text": "Quote on site",
            "dates_text": "Check live quote (Jan 4–24)",
            "description": desc,
            "images": imgs[:6],
            "raw": {
                "city": city or "Tel Aviv",
                "lat": float(lat) if lat is not None else None,
                "lng": float(lng) if lng is not None else None,
                "accommodates": int(occ) if occ else None,
                "has_safe_room": has_mamad,
                "rating": rating,
                "reviews_count": rev_cnt,
                "poster": "Sea N' Rent (direct)",
            },
        }

    out: list[dict] = []
    with concurrent.futures.ThreadPoolExecutor(max_workers=6) as ex:
        for item in ex.map(_parse, urls):
            if item:
                out.append(item)
    return out


def fetch_telavivhome() -> list[dict]:
    """Fetch Tel Aviv Home apartments from /apartments + Schema.org JSON-LD ($0.00)."""
    idx_html = http_get_text("https://www.telavivhome.com/apartments", timeout=20)
    paths = sorted(set(
        p for p in re.findall(
            r'href=["\'](/[a-z0-9-]+-(?:apartment|studio|pool|parking|view|loft|penthouse|suite|flat|room|home|beach|tower|tel-aviv|tlv)[a-z0-9-]*)["\']',
            idx_html,
            re.I,
        )
        if not p.startswith("/property-management")
    ))

    def _parse(path: str) -> dict | None:
        url = "https://www.telavivhome.com" + path
        page = http_get_text(url, timeout=15)
        if not page:
            return None
        lds = re.findall(r'<script[^>]*ld\+json[^>]*>(.*?)</script>', page, re.I | re.S)
        main_ld = {}
        for l in lds:
            try:
                obj = json.loads(l)
            except Exception:
                continue
            if obj.get("@type") != "BreadcrumbList":
                main_ld = obj
                break
        txt = strip_html(page)
        title = html_lib.unescape(main_ld.get("name") or "").strip()
        if not title:
            m_h1 = re.search(r"<h1[^>]*>(.*?)</h1>", page, re.I | re.S)
            title = html_lib.unescape(re.sub(r"<[^>]+>", "", m_h1.group(1))).strip() if m_h1 else path.strip("/")
        desc_raw = html_lib.unescape(main_ld.get("description") or "").strip()
        m_br = re.search(r"\b(\d)\s*(?:BR|bedrooms?|bedroom)\b", f"{path} {title} {txt}", re.I)
        m_ba = re.search(r"\b(\d(?:\.\d)?)\s*bathrooms?\b", txt, re.I)
        m_sqm = re.search(r"\b(\d+)\s*(?:m²|sqm|m2)\b", txt, re.I)
        m_gst = re.search(r"\b(\d+)\s*guests?\b", txt, re.I)
        br = int(m_br.group(1)) if m_br else (0 if "studio" in path.lower() else None)
        rm = float(br + 1) if br is not None else None
        sqm = int(m_sqm.group(1)) if m_sqm else None
        acc = int(m_gst.group(1)) if m_gst else None
        m_lat = re.search(r'(?:lat|latitude)[^\d]{0,12}(32\.\d+)', page, re.I)
        m_lng = re.search(r'(?:lng|longitude)[^\d]{0,12}(34\.\d+)', page, re.I)
        lat = float(m_lat.group(1)) if m_lat else None
        lng = float(m_lng.group(1)) if m_lng else None
        imgs = main_ld.get("image") or []
        if isinstance(imgs, str):
            imgs = [imgs]
        city = "Ramat Hasharon" if "ramat-hasharon" in path.lower() else "Tel Aviv"
        meta_bits = [
            f"{br}BR" if br is not None else "",
            f"{m_ba.group(1)} bath" if m_ba else "",
            f"{sqm} sqm" if sqm else "",
            f"max {acc} guests" if acc else "",
        ]
        desc = " | ".join(b for b in meta_bits if b)
        if desc_raw:
            desc = f"{desc}\n{desc_raw[:1000]}"
        return {
            "source": "telavivhome",
            "listing_id": path.strip("/"),
            "url": url,
            "title": title,
            "area": f"{title}, {city}",
            "rooms": rm,
            "bedrooms": br,
            "price_text": "Quote on site (Cloudbeds)",
            "dates_text": "Check live quote (direct operator)",
            "description": desc,
            "images": imgs[:6],
            "raw": {
                "city": city,
                "lat": lat,
                "lng": lng,
                "sqm": sqm,
                "accommodates": acc,
                "poster": "Tel Aviv Home (direct)",
            },
        }

    out: list[dict] = []
    with concurrent.futures.ThreadPoolExecutor(max_workers=6) as ex:
        for item in ex.map(_parse, paths):
            if item:
                out.append(item)

    # Enrich with live Cloudbeds availability & tax-inclusive 18-night quotes (2027-01-04 -> 2027-01-22, 2A+2C)
    cb_url = (
        f"https://hotels.cloudbeds.com/booking-agents/v1/availability"
        f"?propertyCode=5WvcOp&checkIn={TARGET_CHECK_IN}&checkOut={TARGET_CHECK_OUT}&adults=2&children=2"
    )
    cb_txt = http_get_text(cb_url, timeout=15)
    eur_ils = 3.55
    try:
        fx_txt = http_get_text("https://open.er-api.com/v6/latest/EUR", timeout=10)
        if fx_txt:
            eur_ils = float(json.loads(fx_txt)["rates"]["ILS"])
    except Exception:
        pass
    avail_by_key: dict[str, dict] = {}
    if cb_txt:
        try:
            cb_data = json.loads(cb_txt)
            for p in cb_data.get("containsPlace") or []:
                nm = (p.get("name") or [{}])[0].get("@value") if isinstance(p.get("name"), list) else (p.get("name") or "")
                rid_url = p.get("@id") or ""
                max_occ = (p.get("occupancy") or {}).get("maxValue")
                best_eur = None
                for o in p.get("offers") or []:
                    ps = o.get("priceSpecification") or {}
                    if ps.get("price") is not None:
                        pr = float(ps["price"])
                        if best_eur is None or pr < best_eur:
                            best_eur = pr
                if best_eur is not None:
                    ils_tot = round(best_eur * eur_ils)
                    ils_n = round(ils_tot / TARGET_NIGHTS)
                    ils_mo = round(ils_n * 30)
                    key = nm.lower()
                    avail_by_key[key] = {
                        "name": nm,
                        "rid_url": f"{rid_url}&checkin={TARGET_CHECK_IN}&checkout={TARGET_CHECK_OUT}&adults=2&kids=2",
                        "max_occ": max_occ,
                        "eur_tot": round(best_eur),
                        "ils_tot": ils_tot,
                        "ils_n": ils_n,
                        "ils_mo": ils_mo,
                    }
        except Exception:
            pass

    matched_keys: set[str] = set()
    for it in out:
        slug_l = it["listing_id"].lower()
        match_q = None
        if "rothschild-3-bedroom" in slug_l:
            for k, v in avail_by_key.items():
                if "rotchild" in k or "rothschild" in k:
                    match_q = v
                    matched_keys.add(k)
                    break
        elif "orchid" in slug_l:
            for k, v in avail_by_key.items():
                if "orchid" in k:
                    match_q = v
                    matched_keys.add(k)
                    break
        if match_q:
            it["price_text"] = f"{match_q['ils_tot']:,} ₪ / {TARGET_NIGHTS}n ({match_q['eur_tot']:,} EUR tax-incl. · ~{match_q['ils_n']:,} ₪/n, ~{match_q['ils_mo']:,} ₪/mo)"
            it["dates_text"] = f"Available {TARGET_CHECK_IN} → {TARGET_CHECK_OUT} ({TARGET_NIGHTS}n)"
            it["description"] = f"LIVE Cloudbeds quote ({TARGET_CHECK_IN}→{TARGET_CHECK_OUT}): {it['price_text']} | Tel: 054-454-9472\n" + it["description"]
            it["raw"].update({
                "available_target": True,
                "quote_total_ils": match_q["ils_tot"],
                "nightly_ils": match_q["ils_n"],
                "monthly_ils": match_q["ils_mo"],
                "start_date": TARGET_CHECK_IN,
                "end_date": TARGET_CHECK_OUT,
                "cloudbeds_url": match_q["rid_url"],
                "fx_eur_ils": round(eur_ils, 4),
            })
        elif avail_by_key:
            it["dates_text"] = f"Unavailable {TARGET_CHECK_IN} → {TARGET_CHECK_OUT} on Cloudbeds (check directly: 054-454-9472)"
            it["raw"]["available_target"] = False

    # Add any Cloudbeds-only available rooms (e.g. Orchid)
    for k, v in avail_by_key.items():
        if k in matched_keys:
            continue
        rid_m = re.search(r"roomId=(\d+)", v["rid_url"])
        lid = f"cloudbeds-{rid_m.group(1)}" if rid_m else k.replace(" ", "-")
        ptxt = f"{v['ils_tot']:,} ₪ / {TARGET_NIGHTS}n ({v['eur_tot']:,} EUR tax-incl. · ~{v['ils_n']:,} ₪/n, ~{v['ils_mo']:,} ₪/mo)"
        out.append({
            "source": "telavivhome",
            "listing_id": lid,
            "url": v["rid_url"],
            "title": f"{v['name']} (Cloudbeds)",
            "area": "Tel Aviv",
            "rooms": None,
            "bedrooms": None,
            "price_text": ptxt,
            "dates_text": f"Available {TARGET_CHECK_IN} → {TARGET_CHECK_OUT} ({TARGET_NIGHTS}n)",
            "description": f"LIVE Cloudbeds quote ({TARGET_CHECK_IN}→{TARGET_CHECK_OUT}): {ptxt} | max {v['max_occ']} guests | Tel: 054-454-9472 (confirm bedrooms/beds)",
            "images": [],
            "raw": {
                "city": "Tel Aviv",
                "accommodates": v["max_occ"],
                "available_target": True,
                "quote_total_ils": v["ils_tot"],
                "nightly_ils": v["ils_n"],
                "monthly_ils": v["ils_mo"],
                "start_date": TARGET_CHECK_IN,
                "end_date": TARGET_CHECK_OUT,
                "cloudbeds_url": v["rid_url"],
                "fx_eur_ils": round(eur_ils, 4),
                "poster": "Tel Aviv Home (direct)",
            },
        })
    return out


def fetch_staymaster() -> list[dict]:
    """Fetch Stay Master Tel Aviv apartment types from page-sitemap.xml ($0.00)."""
    sm = http_get_text("https://www.stay-master.com/page-sitemap.xml", timeout=20)
    urls = sorted(set(
        u for u in re.findall(r"<loc>(.*?)</loc>", sm)
        if "/tel-aviv/" in u and "/apartments/" in u
    ))
    word_num = {"one": 1, "two": 2, "three": 3, "four": 4, "five": 5}

    def _parse(u: str) -> dict | None:
        page = http_get_text(u, timeout=15)
        if not page:
            return None
        parts = u.rstrip("/").split("/")
        building = parts[-3]  # master-shenkin or mazeh-tel-aviv
        unit_slug = parts[-1]
        lid = f"{building}__{unit_slug}"
        m_h1 = re.search(r"<h1[^>]*>(.*?)</h1>", page, re.I | re.S)
        unit_title = html_lib.unescape(re.sub(r"<[^>]+>", "", m_h1.group(1))).strip() if m_h1 else unit_slug
        bld_label = "master Shenkin" if "shenkin" in building else ("Mazeh Tel Aviv" if "mazeh" in building else building)
        title = f"{bld_label} — {unit_title}"
        txt = strip_html(page)
        body_idx = txt.find(unit_title)
        body = txt[body_idx:body_idx + 1200] if body_idx != -1 else txt[:1200]
        m_br = re.search(r"\b(\d)\s*Bedrooms?\b", body, re.I)
        br = int(m_br.group(1)) if m_br else None
        if br is None:
            for w, n in word_num.items():
                if f"{w}-bedroom" in unit_slug.lower() or f"{w} bedroom" in unit_title.lower():
                    br = n
                    break
        rm = float(br + 1) if br is not None else None
        m_gst = re.search(r"\b(\d+)\s*Guests?\b", body, re.I)
        m_sqm = re.search(r"\b(\d+)\s*(?:m2|m²|sqm)\b", body, re.I)
        acc = int(m_gst.group(1)) if m_gst else None
        sqm = int(m_sqm.group(1)) if m_sqm else None
        imgs = list(dict.fromkeys(re.findall(r'https://www\.stay-master\.com/wp-content/uploads/[^\s"\']+\.(?:jpg|jpeg|webp)', page, re.I)))
        imgs = [i for i in imgs if not re.search(r"-\d+x\d+\.", i)][:6]
        area = "Shenkin St, Tel Aviv" if "shenkin" in building else ("Maze St, Tel Aviv" if "mazeh" in building else "Tel Aviv")
        meta_bits = [
            f"{br}BR" if br is not None else "",
            f"max {acc} guests" if acc else "",
            f"{sqm} sqm" if sqm else "",
        ]
        desc = " | ".join(b for b in meta_bits if b) + "\n" + body[:900]
        return {
            "source": "staymaster",
            "listing_id": lid,
            "url": u,
            "title": title,
            "area": area,
            "rooms": rm,
            "bedrooms": br,
            "price_text": "Quote on site (reserve-online)",
            "dates_text": "Check live quote (direct operator)",
            "description": desc,
            "images": imgs,
            "raw": {
                "city": "Tel Aviv",
                "accommodates": acc,
                "sqm": sqm,
                "poster": f"Stay Master ({bld_label})",
            },
        }

    out: list[dict] = []
    with concurrent.futures.ThreadPoolExecutor(max_workers=6) as ex:
        for item in ex.map(_parse, urls):
            if item:
                out.append(item)
    return out


def main() -> None:
    import argparse

    ap = argparse.ArgumentParser(description="Fetch free Israeli sublet/apartment websites ($0.00)")
    ap.add_argument(
        "--sources",
        nargs="+",
        default=["homytlv", "tlv2go", "sublets_co_il", "thelocalstay"],
        choices=[
            "homytlv", "tlv2go", "subletisrael", "subletli", "sublets_co_il",
            "thelocalstay", "holyguest", "feelhome", "tellavista",
            "cozyrentals", "myguesttlv", "israpart",
            "seanrent", "telavivhome", "staymaster", "all",
        ],
    )
    args = ap.parse_args()
    selected = set(args.sources)
    if "all" in selected:
        selected = {
            "homytlv", "tlv2go", "subletisrael", "subletli", "sublets_co_il",
            "thelocalstay", "holyguest", "feelhome", "tellavista",
            "cozyrentals", "myguesttlv", "israpart",
            "seanrent", "telavivhome", "staymaster",
        }

    now_dt = datetime.datetime.now(BKK_TZ)
    stamp = now_dt.strftime("%Y%m%d-%H%M%S")
    now_bkk = now_dt.strftime("%Y-%m-%d %H:%M:%S +0700")
    fb_dir = Path("fb-search")
    log_path = fb_dir / "scrape-log.json"
    conn = sqlite3.connect(str(fb_dir / "cache.sqlite"))
    summary: dict[str, int] = {}

    if "homytlv" in selected:
        homy = fetch_homytlv()
        homy_file = fb_dir / f"homytlv-api-{stamp}.json"
        homy_file.write_text(json.dumps(homy, ensure_ascii=False, indent=1), encoding="utf-8")
        upsert_rows(conn, homy)
        append_log(log_path, {
            "group_url": "https://homytlv.com/", "group_name": "HOMY TLV (homytlv.com)",
            "method": "wp_rest_plus_html", "actor_id": "direct-homytlv",
            "run_id": f"homytlv-{stamp}", "scraped_at": now_bkk,
            "requested_range": "All active WP apartment pages", "post_count": len(homy),
            "oldest_post": None, "newest_post": None, "comments_included": "n/a",
            "cost_usd_estimate": 0.0, "raw_data_file": str(homy_file),
            "raw_data_available": True, "status": "ok", "reason": None,
        })
        summary["homytlv"] = len(homy)

    if "tlv2go" in selected:
        t2g = fetch_tlv2go()
        t2g_file = fb_dir / f"tlv2go-api-{stamp}.json"
        t2g_file.write_text(json.dumps(t2g, ensure_ascii=False, indent=1), encoding="utf-8")
        upsert_rows(conn, t2g)
        append_log(log_path, {
            "group_url": "https://tlv2go.com/", "group_name": "TLV2GO (tlv2go.com)",
            "method": "sitemap_html", "actor_id": "direct-tlv2go",
            "run_id": f"tlv2go-{stamp}", "scraped_at": now_bkk,
            "requested_range": "All English property-apartments pages", "post_count": len(t2g),
            "oldest_post": None, "newest_post": None, "comments_included": "n/a",
            "cost_usd_estimate": 0.0, "raw_data_file": str(t2g_file),
            "raw_data_available": True, "status": "ok", "reason": None,
        })
        summary["tlv2go"] = len(t2g)

    if "subletisrael" in selected:
        sis = fetch_subletisrael()
        sis_file = fb_dir / f"subletisrael-api-{stamp}.json"
        sis_file.write_text(json.dumps(sis, ensure_ascii=False, indent=1), encoding="utf-8")
        upsert_rows(conn, sis)
        append_log(log_path, {
            "group_url": "https://subletisrael.co.il/", "group_name": "SubletIsrael (subletisrael.co.il)",
            "method": "direct_html", "actor_id": "direct-subletisrael",
            "run_id": f"subletisrael-{stamp}", "scraped_at": now_bkk,
            "requested_range": "Homepage + Givatayim/Ramat-Gan/Tel-Aviv location pages", "post_count": len(sis),
            "oldest_post": None, "newest_post": None, "comments_included": "n/a",
            "cost_usd_estimate": 0.0, "raw_data_file": str(sis_file),
            "raw_data_available": True, "status": "ok", "reason": None,
        })
        summary["subletisrael"] = len(sis)

    if "subletli" in selected:
        sli = fetch_subletli()
        sli_file = fb_dir / f"subletli-api-{stamp}.json"
        sli_file.write_text(json.dumps(sli, ensure_ascii=False, indent=1), encoding="utf-8")
        upsert_rows(conn, sli)
        append_log(log_path, {
            "group_url": "https://www.subletli.com/", "group_name": "Subletli (subletli.com)",
            "method": "direct_html", "actor_id": "direct-subletli",
            "run_id": f"subletli-{stamp}", "scraped_at": now_bkk,
            "requested_range": "Sitemap + homepage + Givatayim/Ramat-Gan/Tel-Aviv pages", "post_count": len(sli),
            "oldest_post": None, "newest_post": None, "comments_included": "n/a",
            "cost_usd_estimate": 0.0, "raw_data_file": str(sli_file),
            "raw_data_available": True, "status": "ok", "reason": None,
        })
        summary["subletli"] = len(sli)

    if "sublets_co_il" in selected:
        sub_il = fetch_sublets_co_il()
        sub_file = fb_dir / f"sublets-co-il-{stamp}.json"
        sub_file.write_text(json.dumps(sub_il, ensure_ascii=False, indent=1), encoding="utf-8")
        sub_cnt = len(sub_il.get("data") or [])
        append_log(log_path, {
            "group_url": "https://www.sublets.co.il/", "group_name": "Sublets.co.il",
            "method": "direct_api", "actor_id": "direct-sublets-co-il",
            "run_id": f"sublets-co-il-{stamp}", "scraped_at": now_bkk,
            "requested_range": "GET https://api.sublets.co.il/api/properties", "post_count": sub_cnt,
            "oldest_post": None, "newest_post": None, "comments_included": "n/a",
            "cost_usd_estimate": 0.0, "raw_data_file": str(sub_file),
            "raw_data_available": True, "status": "ok" if sub_cnt else "empty",
            "reason": None if sub_cnt else "Public /api/properties returned 0 listings (empty or auth-gated)",
        })
        summary["sublets_co_il"] = sub_cnt

    if "thelocalstay" in selected:
        tls = fetch_thelocalstay_tlv()
        tls_file = fb_dir / f"thelocalstay-{stamp}.json"
        tls_file.write_text(json.dumps(tls, ensure_ascii=False, indent=1), encoding="utf-8")
        append_log(log_path, {
            "group_url": "https://thelocalstay.com/search.aspx?lid=6835", "group_name": "The Local Stay (Tel Aviv)",
            "method": "direct_html", "actor_id": "direct-thelocalstay",
            "run_id": f"thelocalstay-{stamp}", "scraped_at": now_bkk,
            "requested_range": "Tel Aviv lid=6835 search page", "post_count": len(tls),
            "oldest_post": None, "newest_post": None, "comments_included": "n/a",
            "cost_usd_estimate": 0.0, "raw_data_file": str(tls_file),
            "raw_data_available": True, "status": "ok" if tls else "empty",
            "reason": None if tls else "search.aspx?lid=6835 rendered NYC inventory instead of Tel Aviv (0 Tel Aviv listings)",
        })
        summary["thelocalstay_tlv"] = len(tls)

    if "holyguest" in selected:
        hg = fetch_holyguest()
        hg_file = fb_dir / f"holyguest-api-{stamp}.json"
        hg_file.write_text(json.dumps(hg, ensure_ascii=False, indent=1), encoding="utf-8")
        upsert_rows(conn, hg)
        avail_cnt = sum(1 for r in hg if (r.get("raw") or {}).get("available_target"))
        quote_cnt = sum(1 for r in hg if (r.get("raw") or {}).get("quote_total_ils"))
        append_log(log_path, {
            "group_url": "https://booking.holyguest.com/", "group_name": "HolyGuest (booking.holyguest.com)",
            "method": "direct_json_api", "actor_id": "direct-holyguest",
            "run_id": f"holyguest-{stamp}", "scraped_at": now_bkk,
            "requested_range": f"All TLV listings + live availability/quote {TARGET_CHECK_IN}→{TARGET_CHECK_OUT} ({avail_cnt} avail, {quote_cnt} quoted)",
            "post_count": len(hg),
            "oldest_post": None, "newest_post": None, "comments_included": "n/a",
            "cost_usd_estimate": 0.0, "raw_data_file": str(hg_file),
            "raw_data_available": True, "status": "ok", "reason": None,
        })
        summary["holyguest"] = len(hg)
        summary["holyguest_available"] = avail_cnt
        summary["holyguest_quoted"] = quote_cnt

    if "feelhome" in selected:
        fh = fetch_feelhome()
        fh_file = fb_dir / f"feelhome-api-{stamp}.json"
        fh_file.write_text(json.dumps(fh, ensure_ascii=False, indent=1), encoding="utf-8")
        upsert_rows(conn, fh)
        append_log(log_path, {
            "group_url": "https://www.feelhome.co.il/", "group_name": "Feelhome (feelhome.co.il)",
            "method": "sitemap_html_ldjson", "actor_id": "direct-feelhome",
            "run_id": f"feelhome-{stamp}", "scraped_at": now_bkk,
            "requested_range": "All English Tel Aviv apartment pages from olb-sitemap",
            "post_count": len(fh),
            "oldest_post": None, "newest_post": None, "comments_included": "n/a",
            "cost_usd_estimate": 0.0, "raw_data_file": str(fh_file),
            "raw_data_available": True, "status": "ok", "reason": None,
        })
        summary["feelhome"] = len(fh)

    if "tellavista" in selected:
        tv = fetch_tellavista()
        tv_file = fb_dir / f"tellavista-api-{stamp}.json"
        tv_file.write_text(json.dumps(tv, ensure_ascii=False, indent=1), encoding="utf-8")
        upsert_rows(conn, tv)
        append_log(log_path, {
            "group_url": "https://www.tellavista.com/", "group_name": "Tellavista (tellavista.com)",
            "method": "sitemap_html", "actor_id": "direct-tellavista",
            "run_id": f"tellavista-{stamp}", "scraped_at": now_bkk,
            "requested_range": "All English Tel Aviv apartment pages from sitemap.xml",
            "post_count": len(tv),
            "oldest_post": None, "newest_post": None, "comments_included": "n/a",
            "cost_usd_estimate": 0.0, "raw_data_file": str(tv_file),
            "raw_data_available": True, "status": "ok", "reason": None,
        })
        summary["tellavista"] = len(tv)

    if "cozyrentals" in selected:
        cr = fetch_cozyrentals()
        cr_file = fb_dir / f"cozyrentals-api-{stamp}.json"
        cr_file.write_text(json.dumps(cr, ensure_ascii=False, indent=1), encoding="utf-8")
        upsert_rows(conn, cr)
        append_log(log_path, {
            "group_url": "https://cozyrentals.co.il/", "group_name": "CozyRentals (cozyrentals.co.il)",
            "method": "direct_json_api", "actor_id": "direct-cozyrentals",
            "run_id": f"cozyrentals-{stamp}", "scraped_at": now_bkk,
            "requested_range": "All Givatayim, Ramat Gan & Tel Aviv-Yafo listings via /api/v1/properties",
            "post_count": len(cr),
            "oldest_post": None, "newest_post": None, "comments_included": "n/a",
            "cost_usd_estimate": 0.0, "raw_data_file": str(cr_file),
            "raw_data_available": True, "status": "ok", "reason": None,
        })
        summary["cozyrentals"] = len(cr)

    if "myguesttlv" in selected:
        mg = fetch_myguesttlv()
        mg_file = fb_dir / f"myguesttlv-api-{stamp}.json"
        mg_file.write_text(json.dumps(mg, ensure_ascii=False, indent=1), encoding="utf-8")
        upsert_rows(conn, mg)
        append_log(log_path, {
            "group_url": "https://myguesttlv.com/", "group_name": "MyGuestTLV (myguesttlv.com)",
            "method": "sitemap_html", "actor_id": "direct-myguesttlv",
            "run_id": f"myguesttlv-{stamp}", "scraped_at": now_bkk,
            "requested_range": "All apartment pages from properties-sitemap.xml",
            "post_count": len(mg),
            "oldest_post": None, "newest_post": None, "comments_included": "n/a",
            "cost_usd_estimate": 0.0, "raw_data_file": str(mg_file),
            "raw_data_available": True, "status": "ok", "reason": None,
        })
        summary["myguesttlv"] = len(mg)

    if "israpart" in selected:
        ia = fetch_israpart()
        ia_file = fb_dir / f"israpart-api-{stamp}.json"
        ia_file.write_text(json.dumps(ia, ensure_ascii=False, indent=1), encoding="utf-8")
        upsert_rows(conn, ia)
        append_log(log_path, {
            "group_url": "https://israpart.com/", "group_name": "IsrApart (israpart.com)",
            "method": "sitemap_html", "actor_id": "direct-israpart",
            "run_id": f"israpart-{stamp}", "scraped_at": now_bkk,
            "requested_range": "All English accommodation pages from mphb_room_type-sitemap.xml",
            "post_count": len(ia),
            "oldest_post": None, "newest_post": None, "comments_included": "n/a",
            "cost_usd_estimate": 0.0, "raw_data_file": str(ia_file),
            "raw_data_available": True, "status": "ok", "reason": None,
        })
        summary["israpart"] = len(ia)

    if "seanrent" in selected:
        sr = fetch_seanrent()
        sr_file = fb_dir / f"seanrent-api-{stamp}.json"
        sr_file.write_text(json.dumps(sr, ensure_ascii=False, indent=1), encoding="utf-8")
        upsert_rows(conn, sr)
        append_log(log_path, {
            "group_url": "https://booking.seanrent.com/", "group_name": "Sea N' Rent (booking.seanrent.com)",
            "method": "sitemap_ldjson", "actor_id": "direct-seanrent",
            "run_id": f"seanrent-{stamp}", "scraped_at": now_bkk,
            "requested_range": "All Tel Aviv/Givatayim/Ramat Gan listings from sitemap.xml (VacationRental JSON-LD)",
            "post_count": len(sr),
            "oldest_post": None, "newest_post": None, "comments_included": "n/a",
            "cost_usd_estimate": 0.0, "raw_data_file": str(sr_file),
            "raw_data_available": True, "status": "ok", "reason": None,
        })
        summary["seanrent"] = len(sr)

    if "telavivhome" in selected:
        tvh = fetch_telavivhome()
        tvh_file = fb_dir / f"telavivhome-api-{stamp}.json"
        tvh_file.write_text(json.dumps(tvh, ensure_ascii=False, indent=1), encoding="utf-8")
        upsert_rows(conn, tvh)
        append_log(log_path, {
            "group_url": "https://www.telavivhome.com/", "group_name": "Tel Aviv Home (telavivhome.com)",
            "method": "direct_html_ldjson", "actor_id": "direct-telavivhome",
            "run_id": f"telavivhome-{stamp}", "scraped_at": now_bkk,
            "requested_range": "All apartment pages from /apartments",
            "post_count": len(tvh),
            "oldest_post": None, "newest_post": None, "comments_included": "n/a",
            "cost_usd_estimate": 0.0, "raw_data_file": str(tvh_file),
            "raw_data_available": True, "status": "ok", "reason": None,
        })
        summary["telavivhome"] = len(tvh)

    if "staymaster" in selected:
        sm = fetch_staymaster()
        sm_file = fb_dir / f"staymaster-api-{stamp}.json"
        sm_file.write_text(json.dumps(sm, ensure_ascii=False, indent=1), encoding="utf-8")
        upsert_rows(conn, sm)
        append_log(log_path, {
            "group_url": "https://www.stay-master.com/", "group_name": "Stay Master (stay-master.com)",
            "method": "sitemap_html", "actor_id": "direct-staymaster",
            "run_id": f"staymaster-{stamp}", "scraped_at": now_bkk,
            "requested_range": "All /tel-aviv/*/apartments/* pages from page-sitemap.xml",
            "post_count": len(sm),
            "oldest_post": None, "newest_post": None, "comments_included": "n/a",
            "cost_usd_estimate": 0.0, "raw_data_file": str(sm_file),
            "raw_data_available": True, "status": "ok", "reason": None,
        })
        summary["staymaster"] = len(sm)

    conn.close()
    print(json.dumps(summary))


if __name__ == "__main__":
    main()
