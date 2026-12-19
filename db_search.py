#!/usr/bin/env python3
"""Unified multi-source search & region facet engine over fb-search/cache.sqlite."""
from __future__ import annotations

import datetime
import json
import re
import sqlite3
from pathlib import Path

from marketplace_filter import compute_monthly_equiv, extract_city, extract_price
from telaviv_filter import (
    BROKER,
    COUPLE,
    OUTSIDE,
    RENT_ONLY,
    ROOM,
    SALE,
    SEEK,
    TARGET,
    TLV_YAFO_RE,
    WELCOME,
    bedrooms,
    extract_post_text,
    long_term,
    norm,
    parse_availability,
    pid_of,
    rooms_count,
    text_sig,
)

LANTA_SUBSTRINGS = ("koh.lanta", "967310942305022", "8434119129932926", "lanta")
PHONE_RE = re.compile(r"(?:\+?972[\-\s]?|0)(5\d(?:[\-\s]?\d){7})\b")

REGIONS_META = [
    {"id": "givatayim", "label": "All Givatayim (כל גבעתיים)", "group": "corridor"},
    {"id": "east_tlv", "label": "East TLV — Nahalat Yitzhak / Bitzaron / Yad Eliyahu / La Guardia", "group": "corridor"},
    {"id": "ramat_gan_border", "label": "All Ramat Gan (כל רמת גן)", "group": "corridor"},
    {"id": "sarona_midtown", "label": "Sarona / Midtown / Montefiore / Gindi TLV", "group": "corridor"},
    {"id": "center_north", "label": "City Center — Bograshov / Dizengoff / Gordon / Habima", "group": "tlv"},
    {"id": "old_north", "label": "Old North — Basel / Nordau / Hilton / TLV Port", "group": "tlv"},
    {"id": "new_north_bavli", "label": "New North / Kikar HaMedina / Bavli", "group": "tlv"},
    {"id": "north_of_yarkon", "label": "North of Yarkon — Ramat Aviv / Afeka / Hadar Yosef", "group": "tlv"},
    {"id": "rothschild_heart", "label": "Rothschild / Lev HaIr / Levontin", "group": "other_tlv"},
    {"id": "kerem_allenby_neve_tzedek", "label": "Kerem HaTeimanim / Carmel / Neve Tzedek", "group": "other_tlv"},
    {"id": "florentin_south", "label": "Florentin / Levinsky / Shapira / South TLV", "group": "other_tlv"},
    {"id": "jaffa_noga", "label": "Jaffa / Noga / Flea Market", "group": "other_tlv"},
    {"id": "unknown_tlv", "label": "Tel Aviv (Area Unspecified)", "group": "tlv"},
    {"id": "outside_tlv", "label": "Outside Corridor (Other Cities)", "group": "outside"},
]

SOURCES_META = [
    {"id": "facebook", "label": "FB Groups"},
    {"id": "roomers", "label": "Roomers"},
    {"id": "telavivsublets", "label": "TelAvivSublets"},
    {"id": "subletle", "label": "Subletle"},
    {"id": "facebook_marketplace", "label": "FB Marketplace"},
    {"id": "subletisrael", "label": "SubletIsrael"},
    {"id": "subletli", "label": "Subletli"},
    {"id": "homytlv", "label": "HOMY TLV"},
    {"id": "tlv2go", "label": "TLV2GO"},
    {"id": "holyguest", "label": "HolyGuest (direct)"},
    {"id": "feelhome", "label": "Feelhome (direct)"},
    {"id": "tellavista", "label": "Tellavista (direct)"},
    {"id": "cozyrentals", "label": "CozyRentals (TLV/RG/Giv)"},
    {"id": "myguesttlv", "label": "MyGuestTLV (direct)"},
    {"id": "israpart", "label": "IsrApart (TLV/RG)"},
    {"id": "seanrent", "label": "Sea N' Rent (direct)"},
    {"id": "yad2", "label": "Yad2"},
    {"id": "airbnb", "label": "Airbnb (-20% direct)"},
]

_REGION_PATTERNS: list[tuple[str, re.Pattern[str]]] = [
    ("givatayim", re.compile(
        r"(גבעתיים|giv'?atayim|giv'?ataim|מצולות\s*ים|כצנלסון|katznelson|בורוכוב|borochov|גבעת\s*רמב\"?ם|"
        r"תל\s*גנים|פועלי\s*הרכבת|שיכון\s*חברת\s*חשמל|כיכר\s*נוח|קניון\s*גבעתיים|תאטרון\s*גבעתיים|"
        r"רחוב\s*המאבק|אדמית|שטח\s*9|ניצנה[^\n]{0,20}גבעתיים|גבעתיים[^\n]{0,20}ניצנה|"
        r"שכונת\s*שיי?נקין|שיי?נקין[^\n]{0,20}גבעתיים|גבעתיים[^\n]{0,20}שיי?נקין|"
        r"ויצמן[^\n]{0,20}גבעתיים|גבעתיים[^\n]{0,20}ויצמן)",
        re.I,
    )),
    ("ramat_gan_border", re.compile(
        r"(רמת\s*גן|ר[\"״]ג\b|ramat\s*gan|הבורסה|borsa|נחלת\s*גנים|שכונת\s*הראשונים|קריניצי|"
        r"הרא\"ה|הרוא\"ה|מרום\s*נווה|רמת\s*חן|תל\s*בנימין|רמת\s*יצחק|שכונת\s*הגפן|חרוזים|נפוליאון|"
        r"נווה\s*יהושע|רמת\s*עמידר|רמת\s*שקמה|תל\s*יהודה|שיכון\s*ותיקים|יד\s*לבנים|הבילויים|מתחם\s*נגבה|"
        r"אלוף\s*שדה|אבא\s*הלל|קניון\s*איילון|הפארק\s*הלאומי|פנחס\s*רוטנברג|סנהדרין|כפר\s*אז\"?ר|תל\s*השומר|בר\s*אילן)",
        re.I,
    )),
    ("east_tlv", re.compile(
        r"(נחלת\s*יצחק|nahalat\s*yitzhak|יגאל\s*אלון|yigal\s*alon|יד\s*אליהו|yad\s*eliyahu|"
        r"לה\s*ג(?:ו{1,2})?אר?דיה|la\s*guardia|laguardia|ביצרון|בצרון|bitsaron|bitzaron|רמת\s*ישראל|תל\s*חיים|"
        r"דרך\s*השלום|derech\s*hashalom|השלושה|יגיע\s*כפיים|גוש\s*עציון|דרך\s*הגבורה|הפלמ[\"״]?ח|"
        r"עמק\s*ברכה|תוצרת\s*הארץ|המשביר)",
        re.I,
    )),
    ("sarona_midtown", re.compile(
        r"(שרונה|sarona|מידטאון|midtown|עזריאלי|azrieli|toha|טוהה|"
        r"גינדי\s*(?:tlv|פארק|אפרהאוס)|gindi\s*(?:tlv|park|upper|tower)|"
        r"קרליבך|carlebach|החשמונאים|hashmonaim|קפלן|kaplan|הארבעה|ha'?arbaa|"
        r"שכונת\s*מונטי?פיורי|מתחם\s*מונטי?פיורי|שד'?\s*יהודית|שדרות\s*יהודית|(?<!ארמון\s)הנצי[\"״]?ב|"
        r"תושיה|יצחק\s*שדה|ישראל\s*ב[\"״]?ק|בית\s*אלפא|ריב[\"״]?ל|השכל|דרך\s*בגין|menachem\s*begin|גני\s*שרונה|קרית\s*הממשלה)",
        re.I,
    )),
    ("outside_tlv", re.compile(
        r"(חולון|holon|פתח תקווה|petah\s*tikva|ראשל|ראשון לציון|rishon|"
        r"הרצליה|herzliya|בני ברק|bnei\s*brak|בת ים|bat\s*yam|רעננה|raanana|ra'anana|ירושלים|jerusalem|ממילא|מחנה יהודה|"
        r"חיפה|haifa|אילת|eilat|נתניה|netanya|באר שבע|beer\s*sheva|רחובות|rehovot|קיסריה|caesarea|כנרת|טבריה|"
        r"גליל|מצפה הילה|עפולה|קרית\s*(?:ביאליק|מוצקין|ים|אונו)|קריית\s*אונו|kiryat\s*ono|giv'?at\s*shmuel|גבעת\s*שמואל|mazor|מזור|ganei\s*tikva|גני\s*תקווה|or\s*yehuda|אור\s*יהודה|אופקים|אשקלון|רמת ישי|נהריה|יהוד|neve\s*tsuf|מודיעין|modi'?in|rishon\s*le-?tziyon|רמת\s*השרון|ramat\s*hasharon)",
        re.I,
    )),
    ("jaffa_noga", re.compile(
        r"(יפו|jaffa|yafo|נגה|נוגה|\bnega\b|\bnoga\b|שוק הפשפשים|flea\s*market|השוק היווני|עג'?מי|ajami|שדרות ירושלים|jerusalem\s*blvd|לואי\s*פסטר|louis\s*pasteur|רוסלן|russlan|צהלון|נחמה\b)",
        re.I,
    )),
    ("florentin_south", re.compile(
        r"(פלורנטין|florentin|לוינסקי|levinsky|שפירא|shapira|ויטל|vital|הקישון|hakishon|וושינגטון|washington|"
        r"נווה שאנן|neve\s*sha'?anan|קריית שלום|קרית שלום|kiryat\s*shalom|נווה עופר|שוק התקווה|התקווה|הרכבת\b|harakevet|"
        r"סלמה|דרך שלמה|salame|אליפלט|וולפסון|wolfson|קיבוץ גלויות|kibbutz\s*galuyot|דרום תל אביב|south\s*tel\s*aviv|"
        r"אבו כביר|ארלינגר|תאדור|תיאודור|שונצינו|מנדס פראנס|ניר אביב|הטייסים|לחי\b|מעפילי\s*אגוז|נווה\s*חן)",
        re.I,
    )),
    ("kerem_allenby_neve_tzedek", re.compile(
        r"(כרם התימנים|kerem\s*ha?teimanim|שוק הכרמל|carmel\s*market|shuk\s*ha?carmel|carmel\s*souk|הכרמל|כרמלית|carmelit|"
        r"נווה צדק|נוה צדק|neve\s*tzedek|neve\s*tsedek|שבזי|shabazi|אלעזר\s*רוקח|"
        r"נחלת בנימין|nachalat\s*binyamin|nahalat\s*binyamin|אלנבי|allenby|שפר\b|sheffer|קלישר|kalischer|kalisher|"
        r"מוהליבר|mohaliver|mohaliber|יונה הנביא|yona\s*ha?nevi|תבור|התבור|קהילת עדן|גרוזנברג|"
        r"גאולה|geula|יעבץ|yavetz|הכובשים|hakovshim|בננה\s*ביץ|banana\s*beach)",
        re.I,
    )),
    ("rothschild_heart", re.compile(
        r"(רוטשילד|rothschild|לב העיר|לב תל[\s\-]*אביב|heart\s*of\s*(?:tlv|tel\s*aviv)|יהודה הלוי|yehuda\s*halevi|"
        r"לבונטין|לבנטין|levontin|מזא\"?ה|mazeh|maze\b|מונטיפיורי|מונטפיורי|montefiore|פרץ פינת העלייה|"
        r"אחד העם|achad\s*ha'?am|ahad\s*ha'?am|בלפור|balfour|מלצ'?ט|melchet|שנקין|שיינקין|shenkin|sheinkin|"
        r"ביאליק|bialik|הרצל\b|herzl\b|נחמני|nahmani|לילינבלום|lilienblum|רש\"?י\b|rashi\b|מקווה\s*ישראל)",
        re.I,
    )),
    ("center_north", re.compile(
        r"(בוגרשוב|bograshov|bugrashov|פרישמן|frishman|גורדון|gordon|מאפו|mapu|טרומפלדור|trumpeldor|פינסקר|pinsker|"
        r"דיזנגוף\s*סנטר|כיכר\s*דיזנגוף|dizengoff\s*center|dizengoff\s*square|דיזנגוף\s*(?:[1-9]\d?|1[0-6]\d)\b|dizengoff\s*(?:st(?:reet)?\s*)?(?:[1-9]\d?|1[0-6]\d)\b|"
        r"בן\s*יהודה\s*(?:[1-9]\d?|1[0-2]\d)\b|ben\s*yehuda\s*(?:st(?:reet)?\s*)?(?:[1-9]\d?|1[0-2]\d)\b|"
        r"הבימה|habima|גן מאיר|gan\s*meir|כיכר רבין|rabin\s*square|שד'?\s*חן|שדרות\s*חן|chen\s*blvd|בן ציון|ben\s*zion|מרמורק|marmorek|"
        r"קינג ג'ורג|king\s*george|טשרניחובסקי|tchernihovsky|של\"ג|שלג|סירקין|sirkin|בר כוכבא|bar\s*kochba|ריינס|reines|"
        r"חובבי\s*ציון|hovevei\s*tsiyon|שפינוזה|spinoza|מנדלי\s*מוכר\s*ספרים|mendele|רחוב\s*הס\b|hess\s*st|זלמן\s*שניאור|zalman\s*shneour|זמנהוף|zamenhof|"
        r"המלך\s*דוד|king\s*david|רבנו\s*תם|ravno\s*tam|מרכז תל אביב|central\s*tel\s*aviv|center\s*tel\s*aviv|city\s*center|הצפון הישן\s*-\s*החלק הדרומי)",
        re.I,
    )),
    ("north_of_yarkon", re.compile(
        r"(רמת אביב|ramat\s*aviv|אזורי חן|azorei\s*chen|כוכב הצפון|kochav\s*hatzafon|תל ברוך|tel\s*baruch|"
        r"נאות אפקה|neot\s*afeka|הדר יוסף|hadar\s*yosef|רמת החייל|ramat\s*hahayal|צהלה|tzahala|"
        r"מעוז אביב|maoz\s*aviv|נווה אביבים|neve\s*avivim|שיכון דן|shikun\s*dan|תוכנית\s*ל|עבר\s*הירקון|north\s*of\s*yarkon)",
        re.I,
    )),
    ("new_north_bavli", re.compile(
        r"(צפון חדש|הצפון החדש|new\s*north|כיכר המדינה|kikar\s*hamedina|בבלי|bavli|"
        r"פנקס|pinkas|יהודה מכבי|yehuda\s*maccabi|צירלסון|tsirelson|פארק\s*צמרת|tzameret|יהודה\s*גור|דרך\s*נמיר|namir\b|"
        r"ויצמן[^\n]{0,20}(?:תל|tlv)|weizmann[^\n]{0,20}(?:tel|tlv))",
        re.I,
    )),
    ("old_north", re.compile(
        r"(הצפון הישן\s*-\s*החלק הצפוני|צפון ישן|הצפון הישן|old\s*north|בזל|basel|הילטון|hilton|נורדאו|nordau|ירמיהו|yirmiyahu|"
        r"נמל תל אביב|הנמל|tlv\s*port|tel\s*aviv\s*port|מציצים|metzitzim|ארלוזורוב|arlozorov|ז'בוטינסקי|זבוטינסקי|jabotin|"
        r"בן\s*גוריון|ben[\s\-]*gurion|דוד ילין|david\s*yelin|לואי מרשל|הורקנוס|רמברנדט|rembrandt|אדם\s*הכהן|adam\s*hacohen|"
        r"זלטופולסקי|zlatopolski|אמסטרדם|amsterdam\s*st|שמשון\s*הגיבור|shimshon\s*hagibor|"
        r"בן\s*יהודה\s*(?:1[3-9]\d|2\d\d)\b|ben\s*yehuda\s*(?:st(?:reet)?\s*)?(?:1[3-9]\d|2\d\d)\b|"
        r"דיזנגוף\s*(?:1[7-9]\d|2\d\d|3\d\d)\b|dizengoff\s*(?:st(?:reet)?\s*)?(?:1[7-9]\d|2\d\d|3\d\d)\b|"
        r"הירקון\s*(?:1[5-9]\d|2\d\d|3\d\d)|hayarkon\s*(?:1[5-9]\d|2\d\d)|אבן גבירול|ibn\s*gabirol)",
        re.I,
    )),
]

ROOMERS_AREA_MAP = {
    "main-old-north": "old_north",
    "main-port-hayarkon": "old_north",
    "main-new-north": "new_north_bavli",
    "main-ramat-aviv-university": "north_of_yarkon",
    "main-northeast": "north_of_yarkon",
    "main-sarona-montefiore": "sarona_midtown",
    "main-neve-tzedek-kerem": "kerem_allenby_neve_tzedek",
    "main-florentin-neve-shaanan": "florentin_south",
    "main-south-east": "east_tlv",
    "main-jaffa": "jaffa_noga",
    "main-south-jaffa": "jaffa_noga",
}


def _point_in_poly(lat: float, lng: float, poly: list[tuple[float, float]]) -> bool:
    """Standard ray-casting point-in-polygon check."""
    inside = False
    n = len(poly)
    j = n - 1
    for i in range(n):
        yi, xi = poly[i]
        yj, xj = poly[j]
        if ((yi > lat) != (yj > lat)) and (lng < (xj - xi) * (lat - yi) / (yj - yi + 1e-12) + xi):
            inside = not inside
        j = i
    return inside


_REGION_POLYGONS: list[tuple[str, list[tuple[float, float]]]] = [
    # Ordered from specific/outer municipal zones to central TLV zones
    ("givatayim", [
        (32.0605, 34.8015), (32.0605, 34.8190), (32.0825, 34.8190),
        (32.0825, 34.8030), (32.0750, 34.7995), (32.0660, 34.8005),
    ]),
    ("ramat_gan_border", [
        (32.0440, 34.8185), (32.0440, 34.8550), (32.1100, 34.8550),
        (32.1100, 34.7990), (32.0825, 34.7990), (32.0825, 34.8190), (32.0605, 34.8190),
    ]),
    ("east_tlv", [
        (32.0520, 34.7880), (32.0520, 34.8185), (32.0605, 34.8185),
        (32.0605, 34.8015), (32.0750, 34.7995), (32.0815, 34.7985),
        (32.0815, 34.7945), (32.0680, 34.7915),
    ]),
    ("sarona_midtown", [
        (32.0660, 34.7825), (32.0660, 34.7915), (32.0740, 34.7945),
        (32.0840, 34.7965), (32.0840, 34.7820), (32.0725, 34.7815),
    ]),
    ("north_of_yarkon", [
        (32.0985, 34.7650), (32.1000, 34.8500), (32.1450, 34.8500), (32.1450, 34.7650),
    ]),
    ("old_north", [
        (32.0825, 34.7650), (32.0840, 34.7820), (32.0985, 34.7825), (32.0985, 34.7650),
    ]),
    ("new_north_bavli", [
        (32.0840, 34.7820), (32.0840, 34.7990), (32.1000, 34.8020), (32.0985, 34.7825),
    ]),
    ("center_north", [
        (32.0725, 34.7630), (32.0725, 34.7815), (32.0840, 34.7820), (32.0825, 34.7650),
    ]),
    ("kerem_allenby_neve_tzedek", [
        (32.0585, 34.7580), (32.0585, 34.7685), (32.0660, 34.7705),
        (32.0725, 34.7705), (32.0725, 34.7620),
    ]),
    ("rothschild_heart", [
        (32.0600, 34.7685), (32.0600, 34.7880), (32.0660, 34.7880),
        (32.0660, 34.7825), (32.0725, 34.7815), (32.0725, 34.7705), (32.0660, 34.7705),
    ]),
    ("florentin_south", [
        (32.0430, 34.7640), (32.0430, 34.7950), (32.0520, 34.7950),
        (32.0520, 34.7880), (32.0600, 34.7880), (32.0600, 34.7685),
        (32.0585, 34.7685), (32.0585, 34.7640),
    ]),
    ("jaffa_noga", [
        (32.0250, 34.7420), (32.0250, 34.7640), (32.0585, 34.7640),
        (32.0585, 34.7580), (32.0500, 34.7450),
    ]),
]


def classify_region_by_coords(lat: float | None, lng: float | None) -> str:
    """Polygon-based GPS region classifier for Tel Aviv-Yafo, Givatayim & Ramat Gan."""
    if lat is None or lng is None:
        return "unknown_tlv"
    try:
        la, ln = float(lat), float(lng)
    except (TypeError, ValueError):
        return "unknown_tlv"
    for reg_id, poly in _REGION_POLYGONS:
        if _point_in_poly(la, ln, poly):
            return reg_id
    return "unknown_tlv"


def extract_phone(text: str) -> tuple[str | None, str | None]:
    m = PHONE_RE.search(text or "")
    if not m:
        return None, None
    digits = re.sub(r"\D+", "", m.group(1))
    if len(digits) != 9:
        return None, None
    return "0" + digits, "https://wa.me/972" + digits


def _collect_fb_media(items: list | None, urls: list[str]) -> None:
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
    _collect_fb_media(raw.get("attachments"), urls)
    sp = raw.get("sharedPost")
    if isinstance(sp, dict):
        _collect_fb_media(sp.get("attachments"), urls)
        _collect_fb_media(sp.get("media"), urls)
    return urls


def classify_region(area_hint: str, text_blob: str, roomers_area_id: str = "", city_hint: str = "") -> str:
    city_clean = TLV_YAFO_RE.sub("תל אביב", city_hint or "")
    if city_clean:
        if re.search(r"(גבעתיים|giv'?atayim|giv'?ataim)", city_clean, re.I):
            return "givatayim"
        if re.search(r"(רמת\s*גן|ramat\s*gan)", city_clean, re.I):
            return "ramat_gan_border"
        if not re.search(r"(תל[\s\-]*אביב|tel[\s\-]*aviv|\btlv\b)", city_clean, re.I):
            return "outside_tlv"

    if roomers_area_id in ROOMERS_AREA_MAP:
        return ROOMERS_AREA_MAP[roomers_area_id]

    area_clean = TLV_YAFO_RE.sub("תל אביב", area_hint or "")
    text_clean = TLV_YAFO_RE.sub("תל אביב", text_blob or "")

    for blob in (area_clean, text_clean):
        if not blob.strip():
            continue
        for reg_id, pat in _REGION_PATTERNS:
            if reg_id == "outside_tlv":
                if OUTSIDE.search(blob) and not re.search(r"(תל אביב|tel\s*aviv|\btlv\b|גבעתיים|רמת גן)", blob, re.I):
                    return "outside_tlv"
                if pat.search(blob):
                    if not any(p.search(blob) for rid, p in _REGION_PATTERNS if rid not in ("outside_tlv", "unknown_tlv")):
                        return "outside_tlv"
                    if re.search(r"(?:ב|in\s+)(הרצליה|בת ים|חולון|רעננה|ירושלים|חיפה|אילת|נתניה|באר שבע|רחובות|מצפה הילה)", blob, re.I):
                        return "outside_tlv"
            elif pat.search(blob):
                return reg_id

    if roomers_area_id == "main-city-center":
        return "rothschild_heart"
    return "unknown_tlv"


def _parse_iso(s: str | None) -> datetime.date | None:
    if not s:
        return None
    try:
        return datetime.date.fromisoformat(str(s)[:10])
    except ValueError:
        return None


def _compute_flags(full_text: str, rooms: float | None, br: int | None, start: datetime.date | None, end: datetime.date | None, extra_roommate: bool = False, extra_broker: bool = False, extra_couple: bool = False, extra_unrelated: bool = False) -> dict:
    t = norm(full_text)
    head = t[:160]
    is_seeking = bool(SEEK.search(head) and not re.search(r"(מסאבלט|מסבלט|משכיר|משכירה|subletting|הדירה שלי)", head, re.I))
    is_roommate = extra_roommate or bool(ROOM.search(t))
    is_broker = extra_broker or bool(
        (BROKER.search(t) and not re.search(r"(no broker|ללא תיווך)", t, re.I))
        or (RENT_ONLY.search(t) and not re.search(r"(סאבלט|סבלט|sublet|סבלאט|טווח קצר|short\s*term)", t, re.I))
        or re.search(r"לא מרוהט", t)
    )
    is_couple = extra_couple or bool(COUPLE.search(t) and not re.search(r"(family|משפחה)", t, re.I))
    is_long = bool(long_term(t, start, end))
    is_weekend = bool(re.search(r"(פנויה לסופ״ש|פנוי לסופ״ש|לסופ״ש הקרוב|לשבת הקרובה)", t[:120]))
    is_unrelated = extra_unrelated or bool(
        (SALE.search(t) and not re.search(r"(סאבלט|סבלט|sublet)", t[:80], re.I))
        or WELCOME.search(t)
        or re.search(r"לא רלוונטי", t[:40])
    )
    if br == 1 and rooms is None:
        rooms = 2.0
    return {
        "rooms": rooms,
        "bedrooms": br,
        "is_seeking": is_seeking,
        "is_roommate": is_roommate,
        "is_broker_or_rental": is_broker,
        "is_couple_only": is_couple,
        "is_long_term": is_long,
        "is_weekend_only": is_weekend,
        "is_unrelated": is_unrelated,
    }


def _estimate_fb_monthly(price_raw: str | None, full_text: str, start: datetime.date | None, end: datetime.date | None) -> tuple[int | None, int | None, str]:
    val = None
    if price_raw:
        m = re.search(r"([\d,]{2,7})", str(price_raw))
        if m:
            try:
                v = float(m.group(1).replace(",", ""))
                if v > 10:
                    val = v
            except ValueError:
                pass
    info = compute_monthly_equiv(val, full_text, start, end, [])
    m_ils, n_ils = info["monthly_ils"], info["nightly_ils"]
    if m_ils:
        return m_ils, n_ils, f"~{m_ils:,} ₪/mo (~{n_ils:,} ₪/n, {info['price_basis']})"
    return None, None, ""


_CACHE: dict = {"mtime": None, "items": []}


def load_all_items(db_path: Path) -> list[dict]:
    mtime = db_path.stat().st_mtime if db_path.exists() else 0
    if _CACHE["mtime"] == mtime and _CACHE["items"]:
        return _CACHE["items"]

    conn = sqlite3.connect(str(db_path))
    items: list[dict] = []

    # 1. FB Groups posts + OCR
    ocr_rows = {}
    try:
        for pid, otxt in conn.execute("SELECT post_id, ocr_text FROM post_image_ocr"):
            if otxt and otxt.strip():
                ocr_rows[pid] = otxt.strip()
    except sqlite3.Error:
        pass

    for pid, gurl, gname, url, author, posted_utc, posted_bkk, raw_json in conn.execute(
        "SELECT post_id, group_url, group_name, url, author_name, posted_at_utc, posted_at_bkk, raw_json FROM posts"
    ):
        gl = (gurl or "").lower()
        if any(s in gl for s in LANTA_SUBSTRINGS) or not url:
            continue
        try:
            raw = json.loads(raw_json)
        except Exception:
            continue
        if raw.get("error"):
            continue
        ocr_txt = ocr_rows.get(pid)
        full_text = extract_post_text(raw, ocr_text=ocr_txt)
        if not full_text.strip():
            continue
        if ocr_txt and ocr_txt not in (raw.get("text") or ""):
            if len((raw.get("text") or "").strip()) < 25:
                full_text = f"{full_text}\n\n[Includes Image OCR]"

        rc, br = rooms_count(full_text), bedrooms(full_text)
        if re.search(r"(סטודיו|studio|דירת חדר\b|דירת יחיד)", full_text, re.I) and not (rc and rc >= 3):
            rc = rc or 1.0
        elif rc is None and re.search(r"(^|\W)(שני חדרים|שני חד|2 ח קרקע)", full_text):
            rc = 2.0
        if br is None and re.search(r"(has a bedroom|יש חדר שינה(?! ו)|חדר שינה אחד)", full_text, re.I) and rc is None:
            br = 1
        if rc is None and br is not None:
            rc = float(br + 1)

        start, end, _ = parse_availability(full_text)
        m_ils, n_ils, price_str = _estimate_fb_monthly(raw.get("price"), full_text, start, end)
        region = classify_region(raw.get("location") or "", full_text)
        flags = _compute_flags(full_text, rc, br, start, end)
        imgs = extract_fb_images(raw)
        phone, wa = extract_phone(full_text)
        group_slug = (gurl or "").rstrip("/").split("/")[-1]
        items.append({
            "uid": f"fb:{pid}",
            "source": "facebook",
            "group": gname or group_slug,
            "permalink": url,
            "poster": author or "",
            "title": (raw.get("title") or "").strip(),
            "area": (raw.get("location") or "").strip() or group_slug,
            "region": region,
            "rooms": flags["rooms"],
            "bedrooms": flags["bedrooms"],
            "start_date": str(start) if start else None,
            "end_date": str(end) if end else None,
            "dates_str": f"{start or '?'} → {end or '?'}",
            "monthly_ils": m_ils,
            "nightly_ils": n_ils,
            "price_str": price_str,
            "posted_utc": posted_utc or "",
            "posted_bkk": posted_bkk or "",
            "full_text": full_text,
            "images": imgs,
            "phone": phone,
            "whatsapp_url": wa,
            **{k: flags[k] for k in ("is_seeking", "is_roommate", "is_broker_or_rental", "is_couple_only", "is_long_term", "is_weekend_only", "is_unrelated")},
        })

    # 2. Roomers
    for row in conn.execute(
        """
        SELECT listing_id, url, title, description, property_type, location,
               primary_main_area_id, primary_main_area_label, official_neighbourhood_name,
               rooms, bedrooms, max_guests, available_from, available_until,
               price, pricing_method, contact_name, publisher_name, contact_phone, listed_at, raw_json
        FROM roomers_listings
        """
    ):
        (lid, url, title, desc, ptype, loc, area_id, area_lbl, hood, rc, br, mg, af, au, price, pmethod, cname, pname, cphone, listed_at, raw_json) = row
        raw = json.loads(raw_json)
        full_text = norm(f"{title or ''}\n{desc or ''}".strip())
        start, end = _parse_iso(af), _parse_iso(au)
        m_ils, n_ils, price_str = None, None, ""
        if price:
            if pmethod == "per_night":
                n_ils = round(price)
                m_ils = round(price * 30)
                price_str = f"~{m_ils:,} ₪/mo ({n_ils:,} ₪/n)"
            elif pmethod == "per_month":
                m_ils = round(price)
                n_ils = round(price / 30)
                price_str = f"{m_ils:,} ₪/mo (~{n_ils:,} ₪/n)"
            else:
                info = compute_monthly_equiv(price, full_text, start, end, [])
                m_ils, n_ils = info["monthly_ils"], info["nightly_ils"]
                price_str = f"{round(price):,} ₪ ({pmethod or 'period'})" + (f" ≈ ~{m_ils:,} ₪/mo" if m_ils else "")
        area_str = " / ".join(p for p in (area_lbl, hood, loc) if p)
        region = classify_region(area_str, full_text, roomers_area_id=area_id or "")
        is_rm = (ptype or "").lower() in ("room", "shared") or (raw.get("roommates_num") or 0) > 0
        if ptype and "studio" in ptype.lower() and rc is None:
            rc = 1.0
        flags = _compute_flags(full_text, rc, br, start, end, extra_roommate=is_rm)
        phone, wa = extract_phone(str(cphone or "") + " " + full_text)
        items.append({
            "uid": f"roomers:{lid}",
            "source": "roomers",
            "group": "roomers.website",
            "permalink": url,
            "poster": (cname or pname or "").strip(),
            "title": title or "",
            "area": area_str,
            "region": region,
            "rooms": flags["rooms"],
            "bedrooms": flags["bedrooms"],
            "start_date": str(start) if start else None,
            "end_date": str(end) if end else None,
            "dates_str": f"{start or '?'} → {end or '?'}",
            "monthly_ils": m_ils,
            "nightly_ils": n_ils,
            "price_str": price_str,
            "posted_utc": listed_at or "",
            "posted_bkk": (listed_at or "")[:10],
            "full_text": full_text,
            "images": [u for u in (raw.get("images") or []) if isinstance(u, str) and u.startswith("http")],
            "phone": phone,
            "whatsapp_url": wa,
            **{k: flags[k] for k in ("is_seeking", "is_roommate", "is_broker_or_rental", "is_couple_only", "is_long_term", "is_weekend_only", "is_unrelated")},
        })

    # 3. TelAvivSublets
    for row in conn.execute(
        """
        SELECT listing_id, url, original_url, date_posted, start_date, end_date,
               rooms, neighborhood, street, price_per_night, price_per_month, price_total,
               is_sublet, roommates, realtor, raw_content, raw_json
        FROM telavivsublets_listings
        """
    ):
        (lid, url, orig_url, dpost, sd, ed, rc, hood, street, pn, pm, ptot, is_sub, rms, realtor, raw_c, raw_json) = row
        raw = json.loads(raw_json)
        full_text = norm(raw_c or "")
        start, end = _parse_iso(sd), _parse_iso(ed)
        if start is None and full_text:
            start, end2, _ = parse_availability(full_text)
            if end is None:
                end = end2
        m_ils, n_ils, price_str = None, None, ""
        if pm:
            m_ils, n_ils = round(pm), round(pm / 30)
            price_str = f"{m_ils:,} ₪/mo (~{n_ils:,} ₪/n)"
        elif pn:
            n_ils, m_ils = round(pn), round(pn * 30)
            price_str = f"~{m_ils:,} ₪/mo ({n_ils:,} ₪/n)"
        elif ptot:
            info = compute_monthly_equiv(ptot, full_text, start, end, [])
            m_ils, n_ils = info["monthly_ils"], info["nightly_ils"]
            price_str = f"{round(ptot):,} ₪ total" + (f" (~{m_ils:,} ₪/mo)" if m_ils else "")
        area_str = f"{hood or ''} {street or ''}".strip()
        region = classify_region(area_str, full_text)
        extra_rm = bool(rms and str(rms).lower() not in ("", "none", "0", "false", "no"))
        extra_brk = bool(realtor and str(realtor).lower() not in ("", "none", "false", "no")) or (is_sub == 0)
        br = bedrooms(full_text)
        flags = _compute_flags(full_text, rc, br, start, end, extra_roommate=extra_rm, extra_broker=extra_brk)
        phone, wa = extract_phone(full_text)
        items.append({
            "uid": f"tlvsub:{lid}",
            "source": "telavivsublets",
            "group": "telavivsublets.com",
            "permalink": orig_url or url,
            "poster": norm(raw.get("author") or "").strip(),
            "title": area_str or "TelAvivSublets",
            "area": area_str,
            "region": region,
            "rooms": flags["rooms"],
            "bedrooms": flags["bedrooms"],
            "start_date": str(start) if start else None,
            "end_date": str(end) if end else None,
            "dates_str": f"{start or '?'} → {end or '?'}",
            "monthly_ils": m_ils,
            "nightly_ils": n_ils,
            "price_str": price_str,
            "posted_utc": dpost or "",
            "posted_bkk": (dpost or "")[:10],
            "full_text": full_text,
            "images": [u for u in (raw.get("images") or []) if isinstance(u, str) and u.startswith("http")],
            "phone": phone,
            "whatsapp_url": wa,
            **{k: flags[k] for k in ("is_seeking", "is_roommate", "is_broker_or_rental", "is_couple_only", "is_long_term", "is_weekend_only", "is_unrelated")},
        })

    # 4. Subletle
    for row in conn.execute(
        """
        SELECT listing_id, url, city, neighborhood, type, rooms, roommates,
               start_date, end_date, price, period_price, is_broker, active,
               owner_name, created_at, raw_json
        FROM subletle_listings
        """
    ):
        (lid, url, city, hood, ptype, rc, rms, sd, ed, pn, pper, is_brk, active, owner, created, raw_json) = row
        raw = json.loads(raw_json)
        desc = "\n\n".join(p for p in [raw.get("description"), raw.get("notes")] if p)
        dates_txt = raw.get("dates") or f"{sd or '?'} → {ed or '?'}"
        full_text = norm(f"{city or ''} | {hood or ''} | {ptype or ''} | {dates_txt}\n{desc}".strip())
        start, end = _parse_iso(sd), _parse_iso(ed)
        if start is None and dates_txt:
            start, end2, _ = parse_availability(dates_txt)
            if end is None:
                end = end2
        m_ils, n_ils, price_str = None, None, ""
        if pn:
            n_ils, m_ils = round(pn), round(pn * 30)
            price_str = f"~{m_ils:,} ₪/mo ({n_ils:,} ₪/n)"
        elif pper:
            info = compute_monthly_equiv(pper, full_text, start, end, [])
            m_ils, n_ils = info["monthly_ils"], info["nightly_ils"]
            price_str = f"{round(pper):,} ₪ total" + (f" (~{m_ils:,} ₪/mo)" if m_ils else "")
        area_str = " ".join(p for p in (city, hood, raw.get("street")) if p)
        region = classify_region(area_str, full_text, city_hint=city or "")
        pt_low = (ptype or "").lower()
        if pt_low == "studio" and rc is None:
            rc = 1.0
        extra_rm = (pt_low == "room") or bool(rms)
        flags = _compute_flags(
            full_text, rc, bedrooms(full_text), start, end,
            extra_roommate=extra_rm, extra_broker=bool(is_brk), extra_unrelated=(not active),
        )
        imgs = [u for u in (raw.get("photos") or ([raw.get("img")] if raw.get("img") else [])) if isinstance(u, str) and u.startswith("http")]
        phone, wa = extract_phone(str(raw.get("phone") or "") + " " + full_text)
        items.append({
            "uid": f"subletle:{lid}",
            "source": "subletle",
            "group": "subletle.com",
            "permalink": url,
            "poster": (owner or "").strip(),
            "title": area_str or "Subletle",
            "area": area_str,
            "region": region,
            "rooms": flags["rooms"],
            "bedrooms": flags["bedrooms"],
            "start_date": str(start) if start else None,
            "end_date": str(end) if end else None,
            "dates_str": dates_txt,
            "monthly_ils": m_ils,
            "nightly_ils": n_ils,
            "price_str": price_str,
            "posted_utc": created or "",
            "posted_bkk": (created or "")[:10],
            "full_text": full_text,
            "images": imgs,
            "phone": phone,
            "whatsapp_url": wa,
            **{k: flags[k] for k in ("is_seeking", "is_roommate", "is_broker_or_rental", "is_couple_only", "is_long_term", "is_weekend_only", "is_unrelated")},
        })

    # 5. Facebook Marketplace
    for lid, url, title, desc, price, loc, seller, posted_at, raw_json in conn.execute(
        "SELECT listing_id, url, title, description, price, location, seller_name, posted_at, raw_json FROM marketplace_listings"
    ):
        raw = json.loads(raw_json)
        full_text = norm(f"{title or ''}\n{desc or ''}".strip())
        if not full_text:
            continue
        city = extract_city(raw) or loc or ""
        pv, p_raw = extract_price(raw)
        start, end, _ = parse_availability(full_text)
        pinfo = compute_monthly_equiv(pv, full_text, start, end, [])
        m_ils, n_ils = pinfo["monthly_ils"], pinfo["nightly_ils"]
        price_str = f"~{m_ils:,} ₪/mo (~{n_ils:,} ₪/n, {pinfo['price_basis']})" if m_ils else p_raw
        rc, br = rooms_count(full_text), bedrooms(full_text)
        if re.search(r"(סטודיו|studio|דירת חדר\b|דירת יחיד)", full_text, re.I) and not (rc and rc >= 3):
            rc = rc or 1.0
        elif rc is None and re.search(r"(^|\W)(שני חדרים|שני חד|2 ח קרקע|2 חדרים|2 חד'|דו חדרית)", full_text):
            rc = 2.0
        if br is None and re.search(r"(has a bedroom|יש חדר שינה(?! ו)|חדר שינה אחד|חדר שינה ו?סלון)", full_text, re.I) and rc is None:
            br = 1
        if rc is None and br is not None:
            rc = float(br + 1)
        region = classify_region(city, full_text, city_hint=city)
        extra_unrel = bool(raw.get("isSold") or raw.get("isHidden") or raw.get("isLive") is False)
        if not any(w in full_text.lower() for w in ("סאבלט", "סבלט", "sublet", "דירה", "דירת", "חדר", "להשכרה", "שכירות", "apartment", "flat", "room", "bedroom", "studio", "סטודיו", "פנטהאוז", "דופלקס", "יחידת")):
            extra_unrel = True
        flags = _compute_flags(full_text, rc, br, start, end, extra_unrelated=extra_unrel)
        imgs = []
        prim = ((raw.get("primaryListingPhoto") or {}).get("image") or {}).get("uri")
        if isinstance(prim, str) and prim.startswith("http"):
            imgs.append(prim)
        for p in raw.get("listingPhotos") or []:
            if isinstance(p, dict):
                cand = (p.get("image") or {}).get("uri") if isinstance(p.get("image"), dict) else None
                if isinstance(cand, str) and cand.startswith("http") and cand not in imgs:
                    imgs.append(cand)
        phone, wa = extract_phone(full_text)
        items.append({
            "uid": f"mp:{lid}",
            "source": "facebook_marketplace",
            "group": "FB Marketplace",
            "permalink": url,
            "poster": (seller or title or "").strip(),
            "title": title or "",
            "area": city,
            "region": region,
            "rooms": flags["rooms"],
            "bedrooms": flags["bedrooms"],
            "start_date": str(start) if start else None,
            "end_date": str(end) if end else None,
            "dates_str": f"{start or '?'} → {end or '?'}",
            "monthly_ils": m_ils,
            "nightly_ils": n_ils,
            "price_str": price_str,
            "posted_utc": posted_at or "",
            "posted_bkk": (posted_at or "")[:10],
            "full_text": full_text,
            "images": imgs,
            "phone": phone,
            "whatsapp_url": wa,
            **{k: flags[k] for k in ("is_seeking", "is_roommate", "is_broker_or_rental", "is_couple_only", "is_long_term", "is_weekend_only", "is_unrelated")},
        })

    # 6. Extra web sites (HOMY TLV, TLV2GO, SubletIsrael, Subletli, HolyGuest, Feelhome, Tellavista, CozyRentals, MyGuestTLV, IsrApart, Sea N' Rent)
    _EXTRA_GROUP_MAP = {
        "homytlv": ("homytlv.com", "HOMY TLV"),
        "tlv2go": ("tlv2go.com", "TLV2GO"),
        "subletisrael": ("subletisrael.co.il", "SubletIsrael"),
        "subletli": ("subletli.com", "Subletli"),
        "holyguest": ("booking.holyguest.com", "HolyGuest"),
        "feelhome": ("feelhome.co.il", "Feelhome"),
        "tellavista": ("tellavista.com", "Tellavista"),
        "cozyrentals": ("cozyrentals.co.il", "CozyRentals"),
        "myguesttlv": ("myguesttlv.com", "MyGuestTLV"),
        "israpart": ("israpart.com", "IsrApart"),
        "seanrent": ("booking.seanrent.com", "Sea N' Rent"),
    }
    try:
        for src, lid, url, title, area, rc, br, ptxt, dtxt, desc, imgs_j, raw_j in conn.execute(
            "SELECT source, listing_id, url, title, area, rooms, bedrooms, price_text, dates_text, description, images_json, raw_json FROM extra_web_listings WHERE source NOT IN ('telavivhome', 'staymaster')"
        ):
            raw_obj = {}
            try:
                raw_obj = json.loads(raw_j or "{}")
            except Exception:
                pass
            full_text = norm(f"{title or ''}\n{area or ''}\n{dtxt or ''}\n{ptxt or ''}\n{desc or ''}".strip())
            c_hint = raw_obj.get("city") or (area if re.search(r"(Eilat|Jerusalem|גבעתיים|רמת\s*גן|תל\s*אביב|ירושלים|חיפה|אילת|נתניה|בת\s*ים|הרצליה|רעננה|חולון|פתח\s*תקווה)", area or "", re.I) else ("Tel Aviv" if src in ("homytlv", "tlv2go", "holyguest", "feelhome", "tellavista", "myguesttlv", "telavivhome", "staymaster") else ""))
            # For subletisrael location taxonomies (e.g. "center, tel-aviv"), classify using clean title+area+price unless description mentions Givatayim/RG explicitly
            clean_desc_for_region = f"{title or ''} {area or ''}" if src == "subletisrael" else full_text
            hint_parts = f"{area or ''} {title or ''}" if src in ("holyguest", "feelhome", "tellavista", "cozyrentals", "myguesttlv", "israpart", "seanrent", "telavivhome", "staymaster") else f"{area or ''} {title or ''} {url or ''}"
            region = classify_region(hint_parts, clean_desc_for_region, city_hint=c_hint)
            if raw_obj.get("lat") is not None and raw_obj.get("lng") is not None and region not in ("givatayim", "ramat_gan_border") and (region == "unknown_tlv" or re.search(r"tel[\s\-]*aviv", c_hint or "", re.I)):
                try:
                    gps_reg = classify_region_by_coords(float(raw_obj["lat"]), float(raw_obj["lng"]))
                    if gps_reg != "unknown_tlv":
                        region = gps_reg
                except (TypeError, ValueError):
                    pass
            imgs = json.loads(imgs_j or "[]")
            start, end, _ = parse_availability(f"{dtxt or ''} {desc or ''}")
            if not start and raw_obj.get("start_date"):
                start = _parse_iso(raw_obj.get("start_date"))
            if not end and raw_obj.get("end_date"):
                end = _parse_iso(raw_obj.get("end_date"))
            if raw_obj.get("monthly_ils") or raw_obj.get("nightly_ils"):
                n_ils = round(float(raw_obj["nightly_ils"])) if raw_obj.get("nightly_ils") else round(float(raw_obj["monthly_ils"]) / 30)
                m_ils = round(float(raw_obj["monthly_ils"])) if raw_obj.get("monthly_ils") else round(n_ils * 30)
                price_str = ptxt or f"{m_ils:,} ₪/mo (~{n_ils:,} ₪/n)"
            else:
                m_ils, n_ils, price_str = _estimate_fb_monthly(ptxt, f"{ptxt or ''} {desc or ''}", start, end)
            if not price_str:
                price_str = ptxt or "Quote on site"
            if rc is None:
                rc = rooms_count(full_text)
            if br is None:
                br = bedrooms(full_text)
            flags = _compute_flags(full_text, rc, br, start, end)
            phone, wa = extract_phone(full_text)
            grp_lbl, poster_default = _EXTRA_GROUP_MAP.get(src, (src, src))
            dates_str = f"{start or '?'} → {end or '?'}" if (start or end) else (dtxt or "Check live booking")
            items.append({
                "uid": f"{src}:{lid}",
                "source": src,
                "group": grp_lbl,
                "permalink": url,
                "poster": raw_obj.get("poster") or poster_default,
                "title": title or "",
                "area": area or "",
                "region": region,
                "rooms": flags["rooms"],
                "bedrooms": flags["bedrooms"],
                "start_date": str(start) if start else None,
                "end_date": str(end) if end else None,
                "dates_str": dates_str,
                "monthly_ils": m_ils,
                "nightly_ils": n_ils,
                "price_str": price_str,
                "posted_utc": raw_obj.get("posted_at") or "",
                "posted_bkk": (raw_obj.get("posted_at") or "")[:10],
                "full_text": full_text,
                "images": imgs,
                "phone": phone,
                "whatsapp_url": wa,
                **{k: flags[k] for k in ("is_seeking", "is_roommate", "is_broker_or_rental", "is_couple_only", "is_long_term", "is_weekend_only", "is_unrelated")},
            })
    except sqlite3.Error:
        pass

    # 7. Yad2 listings (Apify nice_dev/yad2-listings-scraper)
    try:
        for lid, url, title, city, nb, street, rooms, price_ils, floor_s, sqm, ent, desc, seller, phone, imgs_j, posted_at, raw_j in conn.execute(
            "SELECT listing_id, url, title, city, neighborhood, street, rooms, price_ils, floor, sqm, entrance_date, description, seller_name, phone, images_json, posted_at, raw_json FROM yad2_listings"
        ):
            raw_obj = json.loads(raw_j or "{}")
            area = ", ".join(p for p in (street, nb, city) if p)
            full_text = norm(f"{title or ''} | {area}\n{desc or ''}".strip())
            start_d, end_d, _ = parse_availability(desc or "")
            if not start_d and ent:
                try:
                    start_d = datetime.date.fromisoformat(str(ent)[:10])
                except Exception:
                    pass
            p_type = str(raw_obj.get("propertyType") or "")
            is_sublet = "סאבלט" in p_type or "סאבלט" in (desc or "") or "סבלט" in (desc or "") or "טווח קצר" in (desc or "")
            m_ils = int(price_ils) if price_ils and price_ils >= 2500 else None
            n_ils = round(m_ils / 30.0) if m_ils else None
            if price_ils and price_ils < 2500:
                price_str = f"{price_ils:,} ₪ (check nightly/room)"
            elif m_ils:
                price_str = f"{m_ils:,} ₪/mo (~{n_ils:,} ₪/n)"
            else:
                price_str = "price unstated"
            region = classify_region(area, full_text, city_hint=city or "")
            if raw_obj.get("latitude") and raw_obj.get("longitude") and region not in ("givatayim", "ramat_gan_border", "outside_tlv"):
                gps_reg = classify_region_by_coords(raw_obj.get("latitude"), raw_obj.get("longitude"))
                if gps_reg != "unknown_tlv":
                    region = gps_reg
            flags = _compute_flags(full_text, rooms, None, start_d, end_d)
            if raw_obj.get("forRoommates"):
                flags["is_roommate"] = True
            if raw_obj.get("sellerType") == "agency":
                flags["is_broker_or_rental"] = True
            if raw_obj.get("isLongTermContract") and not is_sublet:
                flags["is_broker_or_rental"] = True
            if not is_sublet and raw_obj.get("isFurnished") is False:
                flags["is_broker_or_rental"] = True
            imgs = json.loads(imgs_j or "[]")
            ph, wa = extract_phone(f"{phone or ''}\n{desc or ''}")
            if not ph and phone:
                ph = phone
            items.append({
                "uid": f"yad2:{lid}",
                "source": "yad2",
                "group": "Yad2 Rent (private)",
                "permalink": url,
                "poster": seller or title or "Yad2 Seller",
                "title": f"{title or area} ({p_type})" if p_type else (title or area),
                "area": area,
                "region": region,
                "rooms": rooms,
                "bedrooms": flags["bedrooms"],
                "start_date": str(start_d) if start_d else None,
                "end_date": str(end_d) if end_d else None,
                "dates_str": f"{start_d or ent or '?'} → {end_d or '?'}",
                "monthly_ils": m_ils,
                "nightly_ils": n_ils,
                "price_str": price_str,
                "posted_utc": posted_at or "",
                "posted_bkk": (posted_at or "")[:10],
                "full_text": full_text,
                "images": imgs,
                "phone": ph,
                "whatsapp_url": wa,
                **{k: flags[k] for k in ("is_seeking", "is_roommate", "is_broker_or_rental", "is_couple_only", "is_long_term", "is_weekend_only", "is_unrelated")},
            })
    except sqlite3.Error:
        pass

    # 8. Airbnb listings (Apify, applying -20% direct-contact discount: 15% fee + 5% negotiation)
    try:
        for (
            lid, url, title, city, nb, room_type, br, beds, baths, max_g, lat, lng,
            ci, co, nights, lcurr, ltot, lnight, fx, ltot_ils, lmo_ils, dtot_ils, dmo_ils, dnight_ils,
            desc, imgs_j, host_name, rating, rev_cnt, scraped_at,
        ) in conn.execute(
            """
            SELECT listing_id, url, title, city, neighborhood, room_type, bedrooms, beds, bathrooms, max_guests,
                   lat, lng, checkin, checkout, nights, listed_currency, listed_total, listed_nightly, fx_to_ils,
                   listed_total_ils, listed_monthly_ils, direct_total_ils, direct_monthly_ils, direct_nightly_ils,
                   description, images_json, host_name, rating, reviews_count, scraped_at
            FROM airbnb_listings
            """
        ):
            area = ", ".join(p for p in (nb, city) if p)
            full_text = norm(f"{title or ''}\n{room_type or ''} · {br or '?'}BR / {beds or '?'} beds / {baths or '?'} bath / max {max_g or '?'} guests\n{area}\n{desc or ''}".strip())
            region = classify_region(area, f"{title or ''}\n{desc or ''}", city_hint=city or "")
            if lat is not None and lng is not None and region not in ("givatayim", "ramat_gan_border", "outside_tlv"):
                coord_reg = classify_region_by_coords(lat, lng)
                if coord_reg != "unknown_tlv":
                    region = coord_reg
            m_ils = int(round(dmo_ils)) if dmo_ils else None
            n_ils = int(round(dnight_ils)) if dnight_ils else None
            if dtot_ils and ltot_ils:
                fx_note = f" @ {fx:.2f}" if lcurr and lcurr != "ILS" else ""
                price_str = (
                    f"~{int(round(dtot_ils)):,} ₪ direct (-20% from {int(round(ltot_ils)):,} ₪{fx_note}) "
                    f"· ~{m_ils:,} ₪/mo (~{n_ils:,} ₪/n)"
                )
            else:
                price_str = "price unstated"
            rc = float(br + 1) if br else None
            imgs = json.loads(imgs_j or "[]")
            items.append({
                "uid": f"airbnb:{lid}",
                "source": "airbnb",
                "group": f"Airbnb (-20% direct{f' · ★{rating:.2f}' if rating else ''})",
                "permalink": url,
                "poster": host_name or f"Airbnb #{lid}",
                "title": title or area or f"Airbnb #{lid}",
                "area": area,
                "region": region,
                "rooms": rc,
                "bedrooms": br,
                "start_date": ci,
                "end_date": co,
                "dates_str": f"{ci or '?'} → {co or '?'} ({nights or 20}n)",
                "monthly_ils": m_ils,
                "nightly_ils": n_ils,
                "price_str": price_str,
                "posted_utc": scraped_at or "",
                "posted_bkk": (scraped_at or "")[:10],
                "full_text": full_text,
                "images": imgs,
                "phone": None,
                "whatsapp_url": None,
                "is_seeking": False,
                "is_roommate": bool("private room" in (room_type or "").lower() or "shared room" in (room_type or "").lower()),
                "is_broker_or_rental": False,
                "is_couple_only": False,
                "is_long_term": False,
                "is_weekend_only": False,
                "is_unrelated": False,
            })
    except sqlite3.Error:
        pass

    conn.close()
    _CACHE["mtime"] = mtime
    _CACHE["items"] = items
    return items


def _truthy(val, default: bool) -> bool:
    if val is None or val == "":
        return default
    if isinstance(val, bool):
        return val
    return str(val).strip().lower() in ("1", "true", "yes", "on")


def _tracking_lookup(tracking_entries: list[dict]) -> dict[str, tuple[int, str]]:
    out: dict[str, tuple[int, str]] = {}
    for e in tracking_entries:
        rno = e.get("reported_no")
        st = e.get("status") or "reported"
        for u in [e.get("permalink")] + (e.get("duplicate_permalinks") or []):
            if not u:
                continue
            out[u.strip()] = (rno, st)
            pid = pid_of(u)
            if pid:
                out[pid] = (rno, st)
    return out


def search_db(db_path: Path, tracking_entries: list[dict], params: dict) -> dict:
    all_items = load_all_items(db_path)
    trk_map = _tracking_lookup(tracking_entries)

    start_by = (params.get("start_by") or "").strip()
    end_at_least = (params.get("end_at_least") or "").strip()
    include_unclear_dates = _truthy(params.get("include_unclear_dates"), True)

    min_rooms_raw = (params.get("min_rooms") or "").strip()
    min_rooms = float(min_rooms_raw) if min_rooms_raw else None
    include_unclear_rooms = _truthy(params.get("include_unclear_rooms"), True)

    max_monthly_raw = (params.get("max_monthly") or "").strip()
    max_monthly = int(float(max_monthly_raw)) if max_monthly_raw else None
    include_unclear_price = _truthy(params.get("include_unclear_price"), True)

    hide_roommates = _truthy(params.get("hide_roommates"), True)
    hide_seeking = _truthy(params.get("hide_seeking"), True)
    hide_brokers = _truthy(params.get("hide_brokers"), True)
    hide_couple = _truthy(params.get("hide_couple"), True)
    hide_long = _truthy(params.get("hide_long"), False)
    hide_unrelated = _truthy(params.get("hide_unrelated"), True)
    hide_weekend = _truthy(params.get("hide_weekend"), True)
    hide_rejected = _truthy(params.get("hide_rejected"), True)
    dedup = _truthy(params.get("dedup"), True)

    q = (params.get("q") or "").strip().lower()
    sources_param = [s.strip() for s in (params.get("sources") or "").split(",") if s.strip()]
    sources_set = set(sources_param) if sources_param else None
    regions_param = [r.strip() for r in (params.get("regions") or "").split(",") if r.strip()]
    regions_set = set(regions_param) if regions_param else None

    sort_by = (params.get("sort") or "newest").strip()
    limit = min(max(int(params.get("limit") or 150), 1), 400)

    # First pass: apply all non-region / non-source filters to compute live facet counts
    pre_region: list[dict] = []
    seen_sigs: set[str] = set()

    for it in all_items:
        # Tracking lookup
        trk = trk_map.get(it["permalink"]) or trk_map.get(pid_of(it["permalink"]))
        trk_no, trk_status = trk if trk else (None, None)

        if hide_rejected and trk_status == "rejected":
            continue
        if hide_unrelated and it["is_unrelated"]:
            continue
        if hide_seeking and it["is_seeking"]:
            continue
        if hide_roommates and it["is_roommate"]:
            continue
        if hide_brokers and it["is_broker_or_rental"]:
            continue
        if hide_couple and it["is_couple_only"]:
            continue
        if hide_long and it["is_long_term"]:
            continue
        if hide_weekend and it["is_weekend_only"]:
            continue

        # Date checks
        sd, ed = it["start_date"], it["end_date"]
        if start_by:
            if sd:
                if sd > start_by:
                    continue
            elif not include_unclear_dates:
                continue
        if end_at_least:
            if ed:
                if ed < end_at_least:
                    continue
            elif sd is None and not include_unclear_dates:
                continue
            elif sd is not None and ed is None and not include_unclear_dates:
                continue

        # Rooms check
        rc = it["rooms"]
        if min_rooms is not None:
            if rc is not None:
                if rc < min_rooms:
                    continue
            elif not include_unclear_rooms:
                continue

        # Price check
        m_ils = it["monthly_ils"]
        if max_monthly is not None:
            if m_ils is not None:
                if m_ils > max_monthly:
                    continue
            elif not include_unclear_price:
                continue

        # Keyword search
        if q:
            hay = f"{it['title']}\n{it['area']}\n{it['poster']}\n{it['full_text']}".lower()
            if q not in hay:
                continue

        if dedup:
            sig = f"{it['source']}:{text_sig(it['full_text'])}" if it["source"] != "facebook" else f"fb:{text_sig(it['full_text'])}"
            if len(sig) > 18:
                if sig in seen_sigs:
                    continue
                seen_sigs.add(sig)

        item_out = dict(it)
        item_out["tracking_no"] = trk_no
        item_out["tracking_status"] = trk_status
        pre_region.append(item_out)

    # Facet counts (apply source filter when computing region_counts, and region filter when computing source_counts)
    region_counts: dict[str, int] = {r["id"]: 0 for r in REGIONS_META}
    for it in pre_region:
        if sources_set and it["source"] not in sources_set:
            continue
        region_counts[it["region"]] = region_counts.get(it["region"], 0) + 1

    source_counts: dict[str, int] = {s["id"]: 0 for s in SOURCES_META}
    for it in pre_region:
        if regions_set and it["region"] not in regions_set:
            continue
        source_counts[it["source"]] = source_counts.get(it["source"], 0) + 1

    matched = [
        it for it in pre_region
        if (not sources_set or it["source"] in sources_set)
        and (not regions_set or it["region"] in regions_set)
    ]

    if sort_by == "price_asc":
        matched.sort(key=lambda x: (x["monthly_ils"] is None, x["monthly_ils"] or 999999, -(len(x["posted_utc"]))))
    elif sort_by == "rooms_desc":
        matched.sort(key=lambda x: (x["rooms"] is None, -(x["rooms"] or 0), x["posted_utc"]), reverse=False)
    else:  # newest
        matched.sort(key=lambda x: x["posted_utc"] or "", reverse=True)

    return {
        "total_indexed": len(all_items),
        "total_matched": len(matched),
        "returned": min(len(matched), limit),
        "regions_meta": REGIONS_META,
        "sources_meta": SOURCES_META,
        "region_counts": region_counts,
        "source_counts": source_counts,
        "items": matched[:limit],
    }
