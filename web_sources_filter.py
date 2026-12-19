#!/usr/bin/env python3
"""Filter cached telavivsublets.com and subletle.com listings for Matan's Tel Aviv criteria."""
from __future__ import annotations

import argparse
import datetime
import json
import re
from pathlib import Path

from telaviv_filter import (
    BROKER,
    COUPLE,
    MIN_END,
    OUTSIDE,
    ROOM,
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


def strip_tlv_yafo(s: str) -> str:
    return re.sub(r"תל[\s\-]*אביב[\s\-]*יפו|tel[\s\-]*aviv[\s\-]*(?:yafo|jaffa)", "תל אביב", s, flags=re.I)


def parse_iso_date(val: str | None) -> datetime.date | None:
    if not val:
        return None
    try:
        return datetime.date.fromisoformat(str(val)[:10])
    except ValueError:
        return None


def is_tracked(urls: list[str | None], post_id: str | None, author: str, text: str, tracking: list[dict]) -> dict | None:
    ids = set()
    for u in urls:
        if u:
            ids.add(u.strip())
            pid = pid_of(u)
            if pid:
                ids.add(pid)
    if post_id:
        ids.add(str(post_id))
    for e in tracking:
        t_urls = [e.get("permalink")] + (e.get("duplicate_permalinks") or [])
        for tu in t_urls:
            if not tu:
                continue
            if tu.strip() in ids or pid_of(tu) in ids:
                return e
    # Author + street/text match fallback
    a_low = (author or "").strip().lower()
    t_low = text.lower()
    if a_low and len(a_low) >= 4:
        for e in tracking:
            poster = (e.get("poster") or "").split("(")[0].strip().lower()
            summary = (e.get("summary") or "").lower()
            if poster and (poster == a_low or (len(poster) >= 5 and poster in a_low)):
                if any(w in t_low and w in summary for w in ("פנקס", "pinkas", "ירמיהו", "yirmiyahu", "רבנו תם", "בוגרשוב", "בבלי", "בן גוריון", "ארלוזורוב", "נחלת יצחק", "כרם", "שפר", "sheffer", "אלנבי", "allenby")):
                    return e
    return None


def classify_telavivsublets(item: dict, tracking: list[dict]) -> dict:
    lid = str(item.get("id") or "")
    post_id = str(item.get("postId") or "")
    orig_url = item.get("originalUrl") or ""
    site_url = f"https://www.telavivsublets.com/rental/{lid}"
    author = norm(item.get("author")).strip()
    raw = norm(item.get("rawContent") or item.get("sanitizedContent") or "")
    hood = norm(item.get("neighborhoodHe") or item.get("neighborhood") or "")
    street = norm(item.get("streetHe") or item.get("street") or "")
    rooms = item.get("rooms")
    start = parse_iso_date(item.get("startDate"))
    end = parse_iso_date(item.get("endDate"))
    if start is None and raw:
        start, end2, _ = parse_availability(raw)
        if end is None:
            end = end2

    res = {
        "source": "telavivsublets",
        "id": lid,
        "url": orig_url or site_url,
        "site_url": site_url,
        "original_url": orig_url,
        "author": author,
        "date": item.get("date") or item.get("datePosted"),
        "neighborhood": hood,
        "street": street,
        "rooms": rooms,
        "bedrooms": bedrooms(raw),
        "availability": [str(start) if start else None, str(end) if end else None, item.get("rentalPeriodHe") or item.get("rentalPeriod")],
        "price_night": item.get("pricePerNight"),
        "price_month": item.get("pricePerMonth"),
        "price_total": item.get("priceTotal"),
        "includes_bills": item.get("includesBills"),
        "flags": [],
        "text": raw,
    }

    trk = is_tracked([orig_url, site_url], post_id, author, raw, tracking)
    if trk:
        res.update(category="already_reported", reason=f"in tracking log #{trk.get('reported_no', '?')} ({trk.get('status')})")
        return res

    if SEEK.search(raw[:160]) and not re.search(r"(מסאבלט|מסבלט|משכיר|משכירה|subletting|הדירה שלי)", raw[:160], re.I):
        res.update(category="looking", reason="seeking post")
        return res

    if str(item.get("roommates")).lower() == "yes" or ROOM.search(raw):
        res.update(category="rooms_roommates", reason="room/shared apartment")
        return res

    if str(item.get("realtor")).lower() == "yes" or (BROKER.search(raw) and not re.search(r"(no broker|ללא תיווך)", raw, re.I)) or re.search(r"לא מרוהט", raw):
        res.update(category="rental_broker", reason="realtor/broker or unfurnished")
        return res

    rc = rooms if rooms is not None else rooms_count(raw)
    br = res["bedrooms"]
    if re.search(r"(סטודיו|studio|דירת חדר\b|דירת יחיד)", raw, re.I) and not (rc and rc >= 3):
        res.update(category="too_small", reason="studio/1 room")
        return res
    if rc is not None and rc < 3:
        res.update(category="too_small", reason=f"{rc:g} rooms")
        return res
    if br is None and re.search(r"(has a bedroom|יש חדר שינה(?! ו)|חדר שינה אחד|חדר שינה ו?סלון)", raw, re.I) and rc is None:
        br = 1
    if br == 1:
        res.update(category="too_small", reason="only 1 bedroom")
        return res

    if item.get("isTelAviv") is False:
        res.update(category="too_far_south", reason="outside Tel Aviv")
        return res
    if item.get("isFlorentin") or item.get("isJaffa") or item.get("isNeveTzedek") or item.get("isKeremHaTeimanim") or item.get("neighborhood") in ("Florentin", "Jaffa", "Neve Tzedek", "Kerem HaTeimanim"):
        res.update(category="too_far_south", reason=f"south neighborhood: {hood}")
        return res
    loc_clean = strip_tlv_yafo(f"{street}\n{hood}\n{raw}")
    if SOUTH.search(loc_clean):
        res.update(category="too_far_south", reason="south/excluded area: " + SOUTH.search(loc_clean).group(0))
        return res

    if COUPLE.search(raw) and not re.search(r"(family|משפחה)", raw, re.I):
        res.update(category="for_couple", reason="described as for 1-2 people / couple")
        return res

    if start and start > TARGET:
        res.update(category="wrong_dates", reason=f"starts {start} > {TARGET}")
        return res
    if end and end < MIN_END:
        res.update(category="wrong_dates", reason=f"ends {end} < {MIN_END}")
        return res
    if start is None:
        res["flags"].append("DATES UNCLEAR")
    elif end is None:
        res["flags"].append("END DATE UNCLEAR")

    pm = item.get("pricePerMonth")
    pn = item.get("pricePerNight")
    if (pm and pm > 16500) or (pn and pn > 550):
        res.update(category="over_budget", reason=f"price {pm}/mo or {pn}/night > ~16k/mo (~530/night)")
        return res

    if rc is None:
        res["flags"].append("ROOMS UNCLEAR")

    if long_term(raw, start, end):
        res.update(category="long_sublet_probably_not", reason="offered for ~2 months or more")
        return res

    res.update(category="match", reason="passes all rules")
    return res


def classify_subletle(item: dict, tracking: list[dict]) -> dict:
    lid = str(item.get("id") or "")
    url = f"https://www.subletle.com/listing/{lid}"
    city = norm(item.get("city") or item.get("city_en") or "")
    hood = norm(item.get("neighborhood") or item.get("neighborhood_en") or "")
    ptype = (item.get("type") or "").strip().lower()
    rooms = item.get("rooms")
    start = parse_iso_date(item.get("start_date"))
    end = parse_iso_date(item.get("end_date"))
    dates_text = norm(item.get("dates") or "")
    if start is None and dates_text:
        start, end2, _ = parse_availability(dates_text)
        if end is None:
            end = end2

    res = {
        "source": "subletle",
        "id": lid,
        "url": url,
        "author": norm(item.get("owner_name") or "").strip(),
        "date": item.get("created_at"),
        "city": city,
        "neighborhood": hood,
        "type": ptype,
        "rooms": rooms,
        "availability": [str(start) if start else None, str(end) if end else None, dates_text],
        "price_night": item.get("price"),
        "period_price": item.get("period_price"),
        "flex_dates": item.get("flex_dates"),
        "flags": [],
        "text": f"{city} | {hood} | {ptype} | {dates_text}",
    }

    trk = is_tracked([url], lid, res["author"], res["text"], tracking)
    if trk:
        res.update(category="already_reported", reason=f"in tracking log #{trk.get('reported_no', '?')} ({trk.get('status')})")
        return res

    if not item.get("active", True) or item.get("is_draft"):
        res.update(category="unrelated", reason="inactive/draft")
        return res

    if ptype == "room" or item.get("roommates"):
        res.update(category="rooms_roommates", reason=f"room/shared (type={ptype}, roommates={item.get('roommates')})")
        return res

    if item.get("is_broker"):
        res.update(category="rental_broker", reason="broker listing")
        return res

    if ptype == "studio":
        res.update(category="too_small", reason="studio")
        return res
    if rooms is not None and rooms < 3:
        res.update(category="too_small", reason=f"{rooms:g} rooms")
        return res

    if not re.search(r"(תל[\s\-]*אביב|tel[\s\-]*aviv)", city, re.I):
        res.update(category="too_far_south", reason=f"outside Tel Aviv: city={city}")
        return res

    hood_clean = strip_tlv_yafo(hood)
    if SOUTH.search(hood_clean):
        res.update(category="too_far_south", reason="south/excluded area: " + SOUTH.search(hood_clean).group(0))
        return res

    if start and start > TARGET:
        res.update(category="wrong_dates", reason=f"starts {start} > {TARGET}")
        return res
    if end and end < MIN_END:
        res.update(category="wrong_dates", reason=f"ends {end} < {MIN_END}")
        return res
    if start is None:
        res["flags"].append("DATES UNCLEAR")
    elif end is None:
        res["flags"].append("END DATE UNCLEAR")

    pn = item.get("price")
    if pn and not item.get("nightly_hidden") and pn > 550:
        res.update(category="over_budget", reason=f"nightly price {pn} > 550")
        return res

    if rooms is None:
        res["flags"].append("ROOMS UNCLEAR")

    if long_term(dates_text, start, end) or (item.get("nights") and item["nights"] >= 55):
        res.update(category="long_sublet_probably_not", reason="offered for ~2 months or more")
        return res

    res.update(category="match", reason="passes all rules")
    return res


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("file")
    ap.add_argument("--source", choices=["auto", "telavivsublets", "subletle"], default="auto")
    ap.add_argument("--tracking", default="fb-search/telaviv-tracking.json")
    ap.add_argument("--out", required=True)
    args = ap.parse_args()

    data = json.load(open(args.file, encoding="utf-8"))
    source = args.source
    if source == "auto":
        if data and isinstance(data[0], dict) and "initialRentals" not in data[0]:
            source = "telavivsublets" if "rawContent" in data[0] or "originalUrl" in data[0] else "subletle"

    tracking = load_tracking(args.tracking)
    fn = classify_telavivsublets if source == "telavivsublets" else classify_subletle

    results = []
    sig_seen: dict[str, str] = {}
    for it in data:
        r = fn(it, tracking)
        if r["category"] in ("match", "long_sublet_probably_not"):
            sig = text_sig(r["text"])
            if len(sig) > 20 and sig in sig_seen:
                r["category"] = "duplicate_in_batch"
                r["reason"] = "same text as " + sig_seen[sig]
            elif len(sig) > 20:
                sig_seen[sig] = r["url"]
        results.append(r)

    counts: dict[str, int] = {}
    for r in results:
        counts[r["category"]] = counts.get(r["category"], 0) + 1
    summary = {"source": source, "listings": len(results), "counts": counts}
    Path(args.out).write_text(json.dumps({"summary": summary, "results": results}, ensure_ascii=False, indent=1), encoding="utf-8")
    print(json.dumps(summary, ensure_ascii=False))
    for r in results:
        if r["category"] in ("match", "long_sublet_probably_not", "already_reported", "over_budget"):
            print(r["category"], "|", r.get("author"), "|", r.get("neighborhood"), "|", f"rooms={r.get('rooms')}", "|", r.get("availability"), "|", r.get("price_night"), r.get("price_month"), "|", r["url"], "|", r["flags"])


if __name__ == "__main__":
    main()
