#!/usr/bin/env python3
"""Filter cached Facebook Marketplace listings for Matan's Tel Aviv sublet criteria."""
from __future__ import annotations

import argparse
import json
import re
from pathlib import Path

from telaviv_filter import (
    BROKER,
    COUPLE,
    MIN_END,
    OUTSIDE,
    ROOM,
    SALE,
    SEEK,
    SOUTH,
    TARGET,
    bedrooms,
    load_tracking,
    long_term,
    norm,
    parse_availability,
    pid_of,
    rooms_count,
    text_sig,
)


MAX_MONTHLY_ILS = 16500


def strip_tlv_yafo(s: str) -> str:
    return re.sub(r"תל[\s\-]*אביב[\s\-]*יפו|tel[\s\-]*aviv[\s\-]*(?:yafo|jaffa)", "תל אביב", s, flags=re.I)


def compute_monthly_equiv(price_val: float | None, full_text: str, start, end, flags: list[str]) -> dict:
    """Estimate monthly & nightly ILS equivalents from price_val or text + availability."""
    val = price_val
    if val is None or val <= 10:
        m = re.search(
            r"(?:₪\s*([\d,]{3,6})|([\d,]{3,6})\s*(?:₪|ש\"ח|ש״ח|שח|nis|ils))",
            full_text,
            re.I,
        )
        if m:
            raw_num = (m.group(1) or m.group(2)).replace(",", "")
            try:
                val = float(raw_num)
            except ValueError:
                val = None
    if val is None or val <= 10:
        return {"price_basis": "unclear", "monthly_ils": None, "nightly_ils": None}

    is_nightly = bool(re.search(r"(ללילה|/\s*לילה|per\s*night|/night|\bdaily\b|ליום)", full_text, re.I))
    is_monthly = bool(re.search(r"(לחודש|per\s*month|/\s*mo\b|monthly|לכל החודש|entire\s*month|month\s*long)", full_text, re.I))
    is_period = bool(re.search(r"(לכל התקופה|לשבועיים|ל-?\d+\s*לילות|\btotal\b|entire\s*period)", full_text, re.I))

    span_days = (end - start).days if (start and end and end > start) else None
    nights_match = re.search(r"ל-?(\d+)\s*לילות", full_text)

    if is_nightly or (100 <= val <= 1500 and not is_monthly):
        nightly = round(val)
        monthly = round(val * 30)
        basis = "nightly"
    elif is_monthly:
        monthly = round(val)
        nightly = round(val / 30)
        basis = "monthly"
    elif is_period or (span_days is not None and 5 <= span_days <= 26):
        if nights_match:
            nights = int(nights_match.group(1))
        elif re.search(r"לשבועיים", full_text):
            nights = 14
        elif span_days and span_days > 0:
            nights = span_days
        else:
            nights = 21
        nightly = round(val / max(nights, 1))
        monthly = round(nightly * 30)
        basis = f"period ({nights}n)"
    else:
        monthly = round(val)
        nightly = round(val / 30)
        basis = "monthly (assumed)"
        flags.append("PRICE BASIS UNCLEAR (assumed monthly)")

    if monthly > MAX_MONTHLY_ILS:
        flags.append(f"OVER BUDGET (~{monthly:,} ₪/mo / ~{nightly:,} ₪/night)")

    return {"price_basis": basis, "monthly_ils": monthly, "nightly_ils": nightly}


def extract_city(item: dict) -> str:
    loc = item.get("location")
    if isinstance(loc, dict):
        rev = loc.get("reverse_geocode_detailed") or loc.get("reverse_geocode") or {}
        if isinstance(rev, dict):
            return norm(rev.get("city") or (rev.get("city_page") or {}).get("display_name") or "")
    return ""


def extract_price(item: dict) -> tuple[float | None, str]:
    lp = item.get("listingPrice") or item.get("listing_price") or {}
    if isinstance(lp, dict):
        amt = lp.get("amount")
        cur = lp.get("currency") or "ILS"
        try:
            return float(amt), f"{float(amt):g} {cur}"
        except (TypeError, ValueError):
            return None, str(lp.get("formatted_amount") or "")
    return None, str(lp or "")


def classify(item: dict, tracking: list[dict]) -> dict:
    lid = str(item.get("id") or "")
    url = item.get("itemUrl") or item.get("url") or f"https://www.facebook.com/marketplace/item/{lid}/"
    title = norm(item.get("listingTitle") or "")
    desc_obj = item.get("description")
    desc = norm(desc_obj.get("text") if isinstance(desc_obj, dict) else desc_obj)
    full_text = f"{title}\n{desc}".strip()
    city = extract_city(item)
    price_val, price_str = extract_price(item)

    res = {
        "id": lid,
        "url": url,
        "title": title,
        "text": desc,
        "city": city,
        "price": price_str,
        "price_val": price_val,
        "flags": [],
    }

    tracked_ids = {}
    for e in tracking:
        for u in [e.get("permalink")] + (e.get("duplicate_permalinks") or []):
            if u:
                tracked_ids[pid_of(u)] = e
                tracked_ids[u] = e
    if lid in tracked_ids or url in tracked_ids:
        e = tracked_ids.get(lid) or tracked_ids.get(url)
        res.update(category="already_reported", reason=f"in tracking log #{e.get('reported_no', '?')} ({e.get('status')})")
        return res

    if item.get("isSold") or item.get("isHidden") or item.get("isLive") is False:
        res.update(category="unrelated", reason="sold/hidden/not live")
        return res

    if len(full_text.strip()) < 25:
        res.update(category="image_only", reason="no usable text")
        return res

    if city and not re.search(r"(תל[\s\-]*אביב|tel[\s\-]*aviv)", city, re.I):
        res.update(category="too_far_south", reason=f"outside Tel Aviv city={city}")
        return res

    if OUTSIDE.search(full_text) and not re.search(r"(תל אביב|tel aviv|tlv)", strip_tlv_yafo(full_text), re.I):
        res.update(category="too_far_south", reason="outside Tel Aviv: " + OUTSIDE.search(full_text).group(0))
        return res

    if SALE.search(full_text) and not re.search(r"(סאבלט|סבלט|sublet)", full_text[:100], re.I):
        res.update(category="unrelated", reason="sale/commercial/other city")
        return res

    if SEEK.search(full_text[:160]) and not re.search(r"(מסאבלט|מסבלט|משכיר|משכירה|subletting|הדירה שלי)", full_text[:160], re.I):
        res.update(category="looking", reason="seeking post")
        return res

    if (BROKER.search(full_text) and not re.search(r"(no broker|ללא תיווך)", full_text, re.I)) or re.search(r"לא מרוהט", full_text):
        res.update(category="rental_broker", reason="broker or unfurnished rental")
        return res

    if ROOM.search(full_text):
        res.update(category="rooms_roommates", reason="room/shared apartment")
        return res

    rc, br = rooms_count(full_text), bedrooms(full_text)
    res["rooms"], res["bedrooms"] = rc, br
    if re.search(r"(סטודיו|studio|דירת חדר\b|דירת יחיד)", full_text, re.I) and not (rc and rc >= 3):
        res.update(category="too_small", reason="studio/1 room")
        return res
    if rc is None and re.search(r"(^|\W)(שני חדרים|שני חד|2 ח קרקע|2 חדרים|2 חד'|דו חדרית)", full_text):
        res.update(category="too_small", reason="2 rooms")
        return res
    if rc is not None and rc < 3:
        res.update(category="too_small", reason=f"{rc:g} rooms")
        return res
    if br is None and re.search(r"(has a bedroom|יש חדר שינה(?! ו)|חדר שינה אחד|חדר שינה ו?סלון)", full_text, re.I) and rc is None:
        br = 1
    if br == 1:
        res.update(category="too_small", reason="only 1 bedroom")
        return res

    clean = strip_tlv_yafo(full_text)
    if SOUTH.search(clean):
        res.update(category="too_far_south", reason="south/excluded area: " + SOUTH.search(clean).group(0))
        return res

    if COUPLE.search(full_text) and not re.search(r"(family|משפחה)", full_text, re.I):
        res.update(category="for_couple", reason="described as for 1-2 people / couple")
        return res

    start, end, note = parse_availability(full_text)
    res["availability"] = [str(start) if start else None, str(end) if end else None, note]
    if start:
        if start > TARGET or (end and end < MIN_END):
            res.update(category="wrong_dates", reason=f"must cover {TARGET}..{MIN_END}, got {start}..{end}")
            return res
        if end is None:
            res["flags"].append("END DATE UNCLEAR")
    else:
        res["flags"].append("DATES UNCLEAR")

    if rc is None and br is None:
        res["flags"].append("ROOMS UNCLEAR")

    price_info = compute_monthly_equiv(price_val, full_text, start, end, res["flags"])
    res.update(price_info)

    if long_term(full_text, start, end):
        res.update(category="long_sublet_probably_not", reason="offered for ~2 months or more")
        return res

    res.update(category="match", reason="passes all rules")
    return res


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("files", nargs="+")
    ap.add_argument("--tracking", default="fb-search/telaviv-tracking.json")
    ap.add_argument("--out", default="fb-search/filter-marketplace.json")
    args = ap.parse_args()

    tracking = load_tracking(args.tracking)
    items, seen = [], set()
    for f in args.files:
        for it in json.load(open(f, encoding="utf-8")):
            lid = str(it.get("id") or "")
            if not lid or lid in seen:
                continue
            seen.add(lid)
            items.append(it)

    results = []
    sig_seen: dict[str, str] = {}
    for it in items:
        r = classify(it, tracking)
        if r["category"] in ("match", "long_sublet_probably_not"):
            sig = text_sig(r["title"] + " " + r["text"])
            if sig in sig_seen:
                r["category"] = "duplicate_in_batch"
                r["reason"] = "same text as " + sig_seen[sig]
            else:
                sig_seen[sig] = r["url"]
        results.append(r)

    counts: dict[str, int] = {}
    for r in results:
        counts[r["category"]] = counts.get(r["category"], 0) + 1
    summary = {"listings": len(results), "counts": counts}
    out = {"summary": summary, "results": results}
    Path(args.out).write_text(json.dumps(out, ensure_ascii=False, indent=1), encoding="utf-8")
    print(json.dumps(summary, ensure_ascii=False))
    for r in results:
        if r["category"] in ("match", "long_sublet_probably_not", "already_reported", "duplicate_in_batch"):
            mo = f"~{r['monthly_ils']:,}₪/mo (~{r['nightly_ils']:,}₪/n, {r.get('price_basis')})" if r.get("monthly_ils") else r["price"]
            print(r["category"], "|", r["city"], "|", mo, "|", r.get("availability"), "|", r["flags"], "|", r["url"], "|", r["title"], "::", r["text"].replace("\n", " ")[:140])


if __name__ == "__main__":
    main()
