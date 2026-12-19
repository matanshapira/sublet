#!/usr/bin/env python3
"""Filter cached Roomers (roomers.website) sublet listings for Matan's Tel Aviv criteria."""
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
    SOUTH,
    TARGET,
    load_tracking,
    long_term,
    norm,
    text_sig,
)

SOUTH_AREA_IDS = {
    "main-florentin-neve-shaanan",
    "main-jaffa",
    "main-south-jaffa",
    "main-neve-tzedek-kerem",
    "main-south-east",
}


def strip_tlv_yafo(s: str) -> str:
    return re.sub(r"תל[\s\-]*אביב[\s\-]*יפו|tel[\s\-]*aviv[\s\-]*(?:yafo|jaffa)", "תל אביב", s, flags=re.I)
def parse_iso_date(val: str | None) -> datetime.date | None:
    if not val:
        return None
    try:
        return datetime.date.fromisoformat(str(val)[:10])
    except ValueError:
        return None


def norm_phone(p: str | None) -> str:
    digits = re.sub(r"\D+", "", p or "")
    if digits.startswith("972"):
        digits = "0" + digits[3:]
    return digits


def find_tracking_match(item: dict, tracking: list[dict]) -> dict | None:
    lid = str(item.get("id") or "")
    url = f"https://roomers.website/SubletDetails?id={lid}"
    phone = norm_phone(item.get("contact_phone"))
    contact_fb = (item.get("contact_facebook") or "").strip().lower()
    names = {
        (item.get("contact_name") or "").strip().lower(),
        (item.get("publisher_name") or "").strip().lower(),
    } - {""}
    desc = norm((item.get("title") or "") + " " + (item.get("description") or "")).lower()

    for e in tracking:
        urls = [e.get("permalink")] + (e.get("duplicate_permalinks") or [])
        if any(u and (u == url or (lid and lid in u)) for u in urls):
            return e
        if contact_fb and any(u and contact_fb in u.lower() for u in urls):
            return e
        poster = (e.get("poster") or "").split("(")[0].strip().lower()
        summary = (e.get("summary") or "").lower()
        if phone and len(phone) >= 9 and phone in re.sub(r"\D+", "", e.get("poster", "") + " " + summary):
            return e
        if poster and any(poster == n or (len(poster) >= 5 and poster in n) for n in names):
            # Cross-check street/date overlap before calling same poster a duplicate
            av_from = (item.get("available_from") or "")[:10]
            if av_from and any(tok in summary for tok in (av_from[8:10].lstrip("0") + " jan", av_from[8:10].lstrip("0") + "/1", "21 dec", "31 dec", "4 jan")):
                return e
            if any(w in desc and w in summary for w in ("פנקס", "pinkas", "ירמיהו", "yirmiyahu", "רבנו תם", "בוגרשוב", "בבלי", "בן גוריון", "ארלוזורוב")):
                return e
    return None


def classify(item: dict, tracking: list[dict]) -> dict:
    lid = str(item.get("id") or "")
    url = f"https://roomers.website/SubletDetails?id={lid}"
    title = norm(item.get("title"))
    desc = norm(item.get("description"))
    full_text = f"{title}\n{desc}".strip()
    location = norm(item.get("location"))
    hood = norm(item.get("official_neighbourhood_name"))
    area_id = item.get("primary_main_area_id") or ""
    area_label = item.get("primary_main_area_label") or ""
    poster = (item.get("contact_name") or item.get("publisher_name") or "").strip()

    res = {
        "id": lid,
        "url": url,
        "author": poster,
        "listed_at": item.get("listed_at"),
        "area_id": area_id,
        "area_label": area_label,
        "neighbourhood": hood,
        "location": location,
        "rooms": item.get("rooms"),
        "bedrooms": item.get("bedrooms"),
        "max_guests": item.get("max_guests"),
        "price": item.get("price"),
        "pricing_method": item.get("pricing_method"),
        "availability": [item.get("available_from"), item.get("available_until"), bool(item.get("dates_flexible"))],
        "flags": [],
        "title": title,
        "text": desc,
    }

    trk = find_tracking_match(item, tracking)
    if trk:
        res.update(category="already_reported", reason=f"in tracking log #{trk.get('reported_no', '?')} ({trk.get('status')})")
        return res

    if item.get("status") not in (None, "available") or item.get("unavailable_at") or item.get("unavailable_reason"):
        res.update(category="unavailable", reason=f"status={item.get('status')} reason={item.get('unavailable_reason')}")
        return res

    ptype = (item.get("property_type") or "").strip()
    if ptype == "חדר" or item.get("women_only") or ROOM.search(full_text):
        res.update(category="rooms_roommates", reason=f"room/shared ({ptype or 'text'})")
        return res

    if (BROKER.search(full_text) and not re.search(r"(no broker|ללא תיווך)", full_text, re.I)) or re.search(r"לא מרוהט", full_text):
        res.update(category="rental_broker", reason="broker or unfurnished rental")
        return res

    rooms = item.get("rooms")
    bedrooms = item.get("bedrooms")
    max_guests = item.get("max_guests")
    if ptype == "סטודיו" or re.search(r"(סטודיו|studio|דירת חדר\b|דירת יחיד)", full_text, re.I) and not (rooms and rooms >= 3):
        res.update(category="too_small", reason="studio/1 room")
        return res
    if rooms is not None and rooms < 3:
        res.update(category="too_small", reason=f"{rooms:g} rooms")
        return res
    if bedrooms is not None and bedrooms < 2:
        res.update(category="too_small", reason=f"{bedrooms} bedroom(s)")
        return res
    if max_guests is not None and max_guests < 2:
        res.update(category="too_small", reason=f"max_guests={max_guests} < 2")
        return res

    loc_clean = strip_tlv_yafo(location)
    title_clean = strip_tlv_yafo(title)
    desc_clean = strip_tlv_yafo(desc)
    loc_blob = f"{loc_clean}\n{hood}\n{title_clean}\n{desc_clean}"
    if area_id in SOUTH_AREA_IDS:
        res.update(category="too_far_south", reason=f"area_id={area_id} ({hood or area_label})")
        return res
    if OUTSIDE.search(loc_blob) and not re.search(r"(תל אביב|tel aviv|tlv)", loc_blob, re.I):
        res.update(category="too_far_south", reason="outside Tel Aviv: " + OUTSIDE.search(loc_blob).group(0))
        return res
    if SOUTH.search(f"{loc_clean}\n{hood}\n{title_clean}") or SOUTH.search(desc_clean):
        m = SOUTH.search(f"{loc_clean}\n{hood}\n{title_clean}") or SOUTH.search(desc_clean)
        res.update(category="too_far_south", reason="south/excluded area: " + m.group(0))
        return res

    if COUPLE.search(full_text) and not re.search(r"(family|משפחה)", full_text, re.I):
        res.update(category="for_couple", reason="described as for 1-2 people / couple")
        return res

    start = parse_iso_date(item.get("available_from"))
    end = parse_iso_date(item.get("available_until"))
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

    if rooms is None:
        res["flags"].append("ROOMS UNCLEAR")
    if bedrooms is None:
        res["flags"].append("BEDROOMS UNCLEAR")
    if max_guests is None:
        res["flags"].append("MAX GUESTS UNCLEAR")
    elif max_guests < 4:
        res["flags"].append(f"LISTED MAX_GUESTS={max_guests} (CONFIRM 4 GUESTS)")

    if long_term(full_text, start, end):
        res.update(category="long_sublet_probably_not", reason="offered for ~2 months or more")
        return res

    res.update(category="match", reason="passes all rules")
    return res


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("files", nargs="+")
    ap.add_argument("--tracking", default="fb-search/telaviv-tracking.json")
    ap.add_argument("--out", default="fb-search/filter-roomers.json")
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
    times = sorted(it.get("listed_at") or "" for it in items if it.get("listed_at"))
    summary = {
        "listings": len(results),
        "counts": counts,
        "oldest_listed_at": times[0] if times else None,
        "newest_listed_at": times[-1] if times else None,
    }
    out = {"summary": summary, "results": results}
    Path(args.out).write_text(json.dumps(out, ensure_ascii=False, indent=1), encoding="utf-8")
    print(json.dumps(summary, ensure_ascii=False))
    for r in results:
        if r["category"] in ("match", "long_sublet_probably_not", "already_reported", "duplicate_in_batch"):
            print(
                r["category"], "|", r["author"], "|", r["area_label"], "|",
                f"{r['rooms']}r/{r['bedrooms']}br/g{r['max_guests']}", "|",
                r["availability"], "|", r["price"], r["pricing_method"], "|",
                r["url"], "|", r["flags"],
            )


if __name__ == "__main__":
    main()
