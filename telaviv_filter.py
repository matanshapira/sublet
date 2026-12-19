#!/usr/bin/env python3
"""Tel Aviv sublet filter (learned from Matan's feedback on 17 Dec 2026).

Usage: python3 telaviv_filter.py RAW.json [RAW2.json ...] [--tracking telaviv-tracking.json] [--out results.json]

Rules (in order):
 1. image-only / empty text -> image_only
 2. seeking posts (people looking for a place) -> looking   [comments are checked separately]
 3. rooms / roommates / shared apartments -> rooms_roommates
 4. long-term rental / broker listing that is not a sublet -> rental_broker
 5. too small: studio, 1-2.5 rooms, or 3 rooms with only 1 bedroom -> too_small
 6. too far south: Kerem HaTeimanim, Allenby, Nachalat Binyamin, Sheffer, Neve Tzedek, Florentin,
    Jaffa, Levinsky, Shapira, and other south/east neighborhoods -> too_far_south
 7. described as for 1-2 people / a couple / single -> for_couple
 8. HARD: 4 Jan 2027 must be inside the offered availability; if dates can't be read -> kept, flagged UNCLEAR
 9. multi-month (>= ~2 months / until March or later / monthly minimum) -> bucket "long_sublet_probably_not"
10. duplicates of anything in the tracking log (same permalink, same poster+similar text, or same text) -> duplicate
Comments: a comment counts as an offer only if it clearly offers a place (offers wording + apartment detail)
and is not itself seeking.
"""
import argparse
import datetime
import json
import re
import sqlite3
import sys

TARGET = datetime.date(2027, 1, 4)
MIN_END = datetime.date(2027, 1, 20)

def norm(t):
    return (t or "").replace("\u200f", "").replace("\u200e", "")


TLV_YAFO_RE = re.compile(
    r"תל[\s\-]+אביב[\s\-–—]+יפו|tel[\s\-]+aviv[\s\-–—]+(?:yafo|jaffa)",
    re.I,
)
FB_UNAVAILABLE_SNIPPETS = (
    "This content isn't available right now",
    "When this happens, it's usually because",
)


def _join_sale_fields(obj):
    parts = []
    for k in ("title", "price", "location"):
        v = obj.get(k)
        if isinstance(v, str) and v.strip():
            parts.append(v.strip())
        elif isinstance(v, (int, float)):
            parts.append(str(v))
    return " | ".join(parts)


def _collect_attachment_text(atts, add):
    for a in atts or []:
        if not isinstance(a, dict):
            continue
        desc = a.get("description")
        if isinstance(desc, dict):
            add(desc.get("text"))
        elif isinstance(desc, str):
            add(desc)
        add(a.get("title"))


def extract_post_text(post, ocr_text=None):
    """Extract and deduplicate visible text across post, sale fields, sharedPost, attachments, and optional OCR."""
    parts = []

    def add(v):
        if not isinstance(v, str):
            return
        s = v.strip()
        if not s or any(u in s for u in FB_UNAVAILABLE_SNIPPETS):
            return
        if s not in parts:
            parts.append(s)

    add(post.get("text"))
    sale_line = _join_sale_fields(post)
    if sale_line:
        add(sale_line)

    sp = post.get("sharedPost")
    if isinstance(sp, dict):
        add(sp.get("text"))
        sp_meta = []
        for k in ("title", "price", "location", "previewTitle", "previewDescription"):
            v = sp.get(k)
            if isinstance(v, str) and v.strip():
                sp_meta.append(v.strip())
            elif isinstance(v, (int, float)):
                sp_meta.append(str(v))
        if sp_meta:
            add(" | ".join(sp_meta))
        _collect_attachment_text(sp.get("attachments"), add)

    _collect_attachment_text(post.get("attachments"), add)
    if ocr_text:
        add(ocr_text)
    return norm("\n".join(parts))

SALE = re.compile(r"(למכירה|for sale|\bSOLD\b|נמכרה|מבנה 7|מבנים זמינים|משרד יוקרתי|משרד ברמת|מזרן|ספה|sofa|צביעת קירות|מחסום|כתב אישום|עיסוי|leasy|קורת גג|בת ים|БАТ|Бат|באילת|מנהטן|manhattan|real estate|נדל״ן|נדל\"ן)", re.I)
OUTSIDE = re.compile(r"(חולון|holon|רמת גן|גבעתיים|פתח תקווה|ראשל|הרצליה|בני ברק|בת ים)", re.I)
SEEK = re.compile(r"(^|\n|\W)(מחפש|מחפשת|מחפשים|מחפשות|looking for|looking to|we'?re looking|i'?m looking|seeking|in search of|מחפש/ת|דרוש|דרושה)", re.I)
OFFER = re.compile(r"(מסאבלט|מסבלט|מסאבלטת|מסבלטת|מסבלטים|מסאבלטים|מסבלטת|להשכרה|משכיר|משכירה|משכירים|לסאבלט|סאבלט|סבלט|sublet|subletting|available|for rent|offering|פנויה|פנוי|מתפנה|מתפנית)", re.I)
WELCOME = re.compile(r"ברוכים הבאים לקהילה", re.I)
ROOM = re.compile(r"(שותף/שותפה|עם שותפה|נשאר חדר|חדר מאסטר בדירת|חדר מרווח ונעים בדירה|חדר בקומת|מסבלטת את החדר|מסאבלט את החדר|את החדר|balcony room|room mate|roommate lives|חדר ענק עם|שותפה, לא|looking for someone|מחפשת:\\s*שותפ|מתפנה חדר|חדר בדירת|חדר ב ?דירה|את \*?חדרי|החדר שלי|חדרי שב|דירת שותפ|דירת \d שותפ|נשאר(ת)? שותפ|שותף בדירה|שותפה בדירה|room in a|my room|subletting my room|roommate|shared apartment|שותפים נשארים|לחדר\b|להשכרת חדר|מסאבלט את \*?חדרי|סאבלט לחדר|חדר ענק בדירת|חדר נעים עם יציאה)", re.I)
BROKER = re.compile(r"(תיווך|מתיווך|brokerage|ניהול נכסים|property management|מתווך)", re.I)
RENT_ONLY = re.compile(r"(^\W*להשכרה|for rent)", re.I)

SOUTH = re.compile(r"(נגה|נוגה|nega|לב העיר|דרום תל אביב|פארק דרום|הירקון 4|לבונטין|לבנטין|העבודה|פרץ פינת העלייה|rothschild|רוטשילד|יהודה הלוי|yehuda halevi|מזא\"ה|כרם התימנים|kerem|allenby|אלנבי|נחלת בנימין|nachalat binyamin|sheffer|שפר\b|נווה צדק|neve tzedek|פלורנטין|florentin|יפו|jaffa|לוינסקי|levinsky|שפירא|shapira|יד אליהו|ביצרון|רמת ישראל|נוגה|שוק התקווה|התקווה|מונטיפיורי|הרצל|אליפלט|פלורנטין|קרית שלום|קריית שלום|סלמה|אבו כביר|נווה שאנן|התבור|יהודה הימית|ארלינגר|בן גוריון דרום|מנדס פראנס|שונצינו|תאדור|תיאודור)", re.I)
COUPLE = re.compile(r"(ליחיד,|מתאימה בעיקר לזוג|מתאימה? לזוג|אידיאלית ליחיד|מושלמת? ל(יחיד|זוג)|perfect for (one person or a couple|a couple|one person|1-2)|מתאימה? ליחיד או לזוג|מתאים לזוג|ליחיד או לזוג|לזוג או ליחיד|for a couple|לזוג בלבד|מתאימה לעד שני אנשים|מיטה זוגית בחדר השינה וספה)", re.I)

HEB_NUM = {"שלושה": 3, "שלשה": 3, "שלוש": 3, "ארבעה": 4, "ארבע": 4, "חמישה": 5}

def rooms_count(t):
    vals = []
    for m in re.finditer(r"(\d(?:\.\d)?)\s*(?:חדרים|חד'|חדרים|rooms?\b|room apartment)", t, re.I):
        vals.append(float(m.group(1)))
    for m in re.finditer(r"(שלושה|שלשה|ארבעה|חמישה)\s*חדרים", t):
        vals.append(float(HEB_NUM[m.group(1)]))
    for m in re.finditer(r"(\d)\s*[- ]?\s*bedroom", t, re.I):
        pass
    return max(vals) if vals else None

def bedrooms(t):
    b = []
    for m in re.finditer(r"(\d)\s*(?:חדרי שינה|bedrooms?|BR\b)", t, re.I):
        b.append(int(m.group(1)))
    if re.search(r"(חדר שינה אחד|one bedroom|1 bedroom)", t, re.I):
        b.append(1)
    return max(b) if b else None

MONTHS = {"jan":1,"january":1,"feb":2,"february":2,"mar":3,"march":3,"dec":12,"december":12,
          "ינואר":1,"פברואר":2,"מרץ":3,"דצמבר":12,"לינואר":1,"בדצמבר":12,"בינואר":1}
MON_RE = r"(jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|dec(?:ember)?|ינואר|פברואר|מרץ|דצמבר)"

def mk(d, m, default_month=None):
    if m is None: m = default_month
    if m is None: return None
    y = 2026 if m == 12 else 2027
    try: return datetime.date(y, m, d)
    except ValueError: return None

def parse_availability(t):
    """Return (start, end, note) or (None, None, reason)."""
    s = t.replace("–", "-").replace("—", "-").replace("−", "-")
    # numeric ranges: 4/1-2/2, 24.12.26 עד 4.2.27, 6.1-21.1
    num = r"(\d{1,2})[./](\d{1,2})(?:[./](\d{2,4}))?"
    m = re.search(num + r"\s*(?:-|עד|to|until|–)\s*(?:ה\s*)?" + num, s)
    if m:
        d1, m1, d2, m2 = int(m.group(1)), int(m.group(2)), int(m.group(4)), int(m.group(5))
        a, b = mk(d1, m1), mk(d2, m2)
        if a and b: return a, b, "range"
    # 16-23 בדצמבר / 17-24 בינואר / 17-29/12
    m = re.search(r"(\d{1,2})\s*-\s*(\d{1,2})[./](\d{1,2})", s)
    if m:
        mo = int(m.group(3)); a, b = mk(int(m.group(1)), mo), mk(int(m.group(2)), mo)
        if a and b: return a, b, "range"
    m = re.search(r"(\d{1,2})\s*(?:-|עד)\s*(\d{1,2})(?:\s*ל)?\s*(?:ב)?" + MON_RE, s, re.I)
    if m:
        mo = MONTHS[m.group(3).lower()]; a, b = mk(int(m.group(1)), mo), mk(int(m.group(2)), mo)
        if a and b: return a, b, "range"
    # English "December 31 - March 1" / "January 2nd for the entire month"
    m = re.search(MON_RE + r"\s*(\d{1,2})(?:st|nd|rd|th)?\s*(?:-|to|until)\s*" + MON_RE + r"\s*(\d{1,2})", s, re.I)
    if m:
        a = mk(int(m.group(2)), MONTHS[m.group(1).lower()]); b = mk(int(m.group(4)), MONTHS[m.group(3).lower()])
        if a and b: return a, b, "range"
    m = re.search(MON_RE + r"\s*(\d{1,2})(?:st|nd|rd|th)?\s*(?:-|to|until)\s*(\d{1,2})(?:st|nd|rd|th)?", s, re.I)
    if m:
        mo = MONTHS[m.group(1).lower()]; a, b = mk(int(m.group(2)), mo), mk(int(m.group(3)), mo)
        if a and b: return a, b, "range"
    # "from January 2nd for the entire month" / "מתחילת ינואר עד סוף אוגוסט" / "מה 1 ינואר עד תחילת אפריל / מאי"
    m = re.search(r"(?:from|starting|החל מ[- ]?|מתחילת|מ[- ]?|מה[- ]?)\s*(?:the\s*)?(?:(\d{1,2})[./](\d{1,2})|" + MON_RE + r"\s*(\d{1,2})|(?:(\d{1,2})\s*(?:ל)?)?" + MON_RE + ")", s, re.I)
    start = None
    mo_ord = re.search(r"(?:מתפנה|פנוי[ה]?|החל)?\s*ב?(עשירי|ראשון|שני|שלישי|רביעי|חמישי|שישי|שביעי|שמיני|תשיעי) ל(ינואר|פברואר|דצמבר)", s)
    ORD = {"ראשון":1,"שני":2,"שלישי":3,"רביעי":4,"חמישי":5,"שישי":6,"שביעי":7,"שמיני":8,"תשיעי":9,"עשירי":10}
    if mo_ord:
        start = mk(ORD[mo_ord.group(1)], MONTHS[mo_ord.group(2)])
    elif m:
        if m.group(1): start = mk(int(m.group(1)), int(m.group(2)))
        elif m.group(3): start = mk(int(m.group(4)), MONTHS[m.group(3).lower()])
        elif m.group(6):
            mo = MONTHS[m.group(6).lower()]
            if m.group(5): start = mk(int(m.group(5)), mo)
            else: start = mk(1, mo)  # "beginning of January"
    # end: עד סוף X / עד תחילת X / until March
    end = None
    me = re.search(r"(?:עד|until|through|to)\s*(?:סוף\s*|תחילת\s*|אמצע\s*|end of\s*|mid[- ]?)?" + MON_RE, s, re.I)
    if me:
        mo = MONTHS[me.group(1).lower()]
        end = mk(28 if mo == 2 else 30, mo)
    if start:
        return start, end, "start+end" if end else "start only"
    return None, None, "no dates read"

def long_term(t, start, end):
    if re.search(r"(סאבלט ארוך|סבלט ארוך|ארוך טווח)", t):
        return True
    if end and end >= datetime.date(2027, 3, 1) and (start is None or start <= TARGET):
        return True
    if start and end and (end - start).days >= 55:
        return True
    if re.search(r"(לטווח ארוך|long[- ]term|טווח ארוך|\d\s*(?:חודשים|months)|חודשים|months|מינימום חודש|minimum rental period|minimum stay)", t, re.I) and not re.search(r"(חודש וחצי|month and a half)", t, re.I):
        if end and start and (end - start).days < 55:
            return False
        return True
    return False

def text_sig(t):
    return re.sub(r"\W+", "", norm(t).lower())[:160]

def load_tracking(path):
    try: return json.load(open(path))["entries"]
    except Exception: return []

def pid_of(url):
    m = re.search(r"(?:permalink|posts)/(\d+)", url or "")
    return m.group(1) if m else (url or "")

def load_ocr_map(db_path):
    """Load cached post_id/permalink -> OCR text mapping from SQLite (empty dict if unavailable)."""
    if not db_path:
        return {}
    try:
        conn = sqlite3.connect(str(db_path))
        rows = conn.execute(
            """
            SELECT o.post_id, p.url, o.ocr_text
            FROM post_image_ocr o
            LEFT JOIN posts p ON p.post_id = o.post_id
            WHERE o.ocr_text IS NOT NULL AND trim(o.ocr_text) != ''
            """
        ).fetchall()
        conn.close()
    except Exception:
        return {}
    out = {}
    for pid, url, ocr_txt in rows:
        if pid:
            out[pid] = ocr_txt
        if url:
            out[url] = ocr_txt
            out[pid_of(url)] = ocr_txt
    return out


def _lookup_ocr(post, ocr_map):
    if not ocr_map:
        return None
    for k in (post.get("id"), post.get("url"), pid_of(post.get("url"))):
        if k and k in ocr_map:
            return ocr_map[k]
    return None


def classify(post, tracking, ocr_map=None):
    t = extract_post_text(post, ocr_text=_lookup_ocr(post, ocr_map))
    author = ((post.get("user") or {}).get("name") or "").strip()
    res = {"url": post.get("url"), "author": author, "time": post.get("time"), "flags": []}
    tracked_ids = {}
    for e in tracking:
        for u in [e.get("permalink")] + e.get("duplicate_permalinks", []):
            tracked_ids[pid_of(u)] = e
    if pid_of(post.get("url")) in tracked_ids:
        e = tracked_ids[pid_of(post.get("url"))]
        res.update(category="already_reported", reason=f"in tracking log #{e.get('reported_no', '?')} ({e['status']})")
        return res
    if SALE.search(t) and not re.search(r"(סאבלט|סבלט|sublet)", t[:80], re.I):
        res.update(category="unrelated", reason="sale/commercial/service/other city"); return res
    if OUTSIDE.search(t) and not re.search(r"(תל אביב|tel aviv|tlv)", t, re.I):
        res.update(category="too_far_south", reason="outside Tel Aviv: " + OUTSIDE.search(t).group(0)); return res
    if re.search(r"לא רלוונטי", t[:40]):
        res.update(category="unrelated", reason="poster marked 'לא רלוונטי'"); return res
    if len(t.strip()) < 45 or WELCOME.search(t):
        res.update(category="image_only" if len(t.strip()) < 25 else "unrelated", reason="no usable text" if len(t.strip()) < 25 else "group welcome post")
        return res
    head = t[:160]
    if SEEK.search(head) and not re.search(r"(מסאבלט|מסבלט|משכיר|משכירה|subletting|הדירה שלי)", head, re.I):
        res.update(category="looking", reason="seeking post"); return res
    if BROKER.search(t) and not re.search(r"(no broker|ללא תיווך)", t, re.I) or (RENT_ONLY.search(t) and not re.search(r"(סאבלט|סבלט|sublet|סבלאט)", t, re.I)):
        res.update(category="rental_broker", reason="long-term rental / broker listing, not a sublet"); return res
    if ROOM.search(t):
        res.update(category="rooms_roommates", reason="room/shared apartment"); return res
    rc, br = rooms_count(t), bedrooms(t)
    res["rooms"], res["bedrooms"] = rc, br
    if re.search(r"(סטודיו|studio|דירת חדר\b|דירת יחיד)", t, re.I) and not (rc and rc >= 3):
        res.update(category="too_small", reason="studio/1 room"); return res
    if rc is None and re.search(r"(^|\W)(שני חדרים|שני חד|2 ח קרקע)", t) :
        res.update(category="too_small", reason="2 rooms"); return res
    if rc is not None and rc < 3:
        res.update(category="too_small", reason=f"{rc:g} rooms"); return res
    if br is None and re.search(r"(has a bedroom|יש חדר שינה(?! ו)|חדר שינה אחד)", t, re.I) and rc is None:
        br = 1
    if br == 1:
        res.update(category="too_small", reason="3 rooms but only 1 bedroom"); return res
    t_for_south = TLV_YAFO_RE.sub("תל אביב", t)
    if SOUTH.search(t_for_south):
        res.update(category="too_far_south", reason="south of Allenby/Geula area: " + SOUTH.search(t_for_south).group(0)); return res
    if COUPLE.search(t) and not re.search(r"(family|משפחה)", t, re.I):
        res.update(category="for_couple", reason="described as for 1-2 people / couple"); return res
    start, end, note = parse_availability(t)
    res["availability"] = [str(start) if start else None, str(end) if end else None, note]
    if start:
        if start > TARGET or (end and end < MIN_END):
            res.update(category="wrong_dates", reason=f"must cover {TARGET}..{MIN_END}, got {start}..{end}"); return res
        if end is None:
            res["flags"].append("END DATE UNCLEAR")
    else:
        res["flags"].append("DATES UNCLEAR")
    if rc is None:
        res["flags"].append("ROOMS UNCLEAR")
    if long_term(t, start, end):
        res.update(category="long_sublet_probably_not", reason="offered for ~2 months or more"); return res
    res.update(category="match", reason="passes all rules"); return res

COMMENT_OFFER = re.compile(r"(יש לי|אצלי|דירה|דירת|apartment|studio|סטודיו|פנוי)", re.I)

def comment_offers(post):
    out = []
    for c in post.get("topComments") or []:
        if not isinstance(c, dict): continue
        ct = norm(c.get("text"))
        if SEEK.search(ct[:80]): continue
        # needs explicit offer wording; a bare "דירת 3 חדרים בבזל" reply on a seeking post is not treated as a clear offer
        if re.search(r"(יש לי|אצלי|מסאבלט|מסבלט|משכיר|להציע|subletting|available)", ct, re.I) and COMMENT_OFFER.search(ct):
            out.append({"comment_url": c.get("commentUrl"), "author": (c.get("author") or {}).get("name"), "text": ct, "post_url": post.get("url")})
    return out

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("files", nargs="+")
    ap.add_argument("--tracking", default="fb-search/telaviv-tracking.json")
    ap.add_argument("--db", default="fb-search/cache.sqlite")
    ap.add_argument("--out")
    ap.add_argument("--only-before", help="ISO time; ignore posts at/after this (for incremental ranges)")
    a = ap.parse_args()
    tracking = load_tracking(a.tracking)
    ocr_map = load_ocr_map(a.db)
    posts, seen = [], set()
    for f in a.files:
        for p in json.load(open(f)):
            k = p.get("id") or p.get("url")
            if k in seen: continue
            seen.add(k)
            if a.only_before and p.get("time", "") >= a.only_before: continue
            posts.append(p)
    results, comments = [], []
    sig_seen = {}
    for p in posts:
        r = classify(p, tracking, ocr_map=ocr_map)
        r["text"] = extract_post_text(p, ocr_text=_lookup_ocr(p, ocr_map))
        if r["category"] in ("match", "long_sublet_probably_not"):
            sig = text_sig(r["text"])
            if sig in sig_seen:
                r["category"] = "duplicate_in_batch"; r["reason"] = "same text as " + sig_seen[sig]
            else:
                sig_seen[sig] = r["url"]
            # duplicate of tracked listing by same poster
            for e in tracking:
                if e.get("poster","").split(" (")[0].strip() and e["poster"].split(" (")[0].strip() == r["author"] and r["category"] != "duplicate_in_batch":
                    r["flags"].append(f"same poster as tracking #{e.get('reported_no', '?')} - check duplicate")
        results.append(r)
        comments += comment_offers(p)
    counts = {}
    for r in results: counts[r["category"]] = counts.get(r["category"], 0) + 1
    summary = {"posts": len(results), "counts": counts}
    times = sorted(p.get("time", "") for p in posts if p.get("time"))
    if times: summary["oldest"], summary["newest"] = times[0], times[-1]
    out = {"summary": summary, "results": results, "comment_offers": comments}
    if a.out: json.dump(out, open(a.out, "w"), ensure_ascii=False, indent=1)
    print(json.dumps(summary, ensure_ascii=False))
    for r in results:
        if r["category"] in ("match", "long_sublet_probably_not", "already_reported", "duplicate_in_batch"):
            print(r["category"], "|", r["author"], "|", r["url"], "|", r.get("availability"), "|", r["flags"], "|", r["text"].replace("\n", " ")[:120])
    print("comment offers:", len(comments))
    for c in comments: print("  ", c["author"], "|", c["comment_url"], "|", c["text"].replace("\n", " ")[:120])

if __name__ == "__main__":
    main()
