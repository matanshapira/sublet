#!/usr/bin/env python3
"""Local Hebrew+English OCR for captionless Facebook group posts with images."""
from __future__ import annotations

import datetime
import hashlib
import io
import json
import sqlite3
import subprocess
import tempfile
import urllib.request
from pathlib import Path

from PIL import Image, ImageOps

import telaviv_filter as tf

BKK_TZ = datetime.timezone(datetime.timedelta(hours=7))
LANTA_SUBSTRINGS = ("koh.lanta", "967310942305022", "8434119129932926", "lanta")
DEFAULT_TESSDATA = Path("fb-search/tessdata")


def collect_post_image_urls(raw_obj: dict, max_images: int = 5) -> list[str]:
    urls: list[str] = []

    def collect(items):
        for a in items or []:
            if not isinstance(a, dict):
                continue
            for cand in (
                (a.get("image") or {}).get("uri") if isinstance(a.get("image"), dict) else None,
                (a.get("photo_image") or {}).get("uri") if isinstance(a.get("photo_image"), dict) else None,
                a.get("thumbnail"),
            ):
                if isinstance(cand, str) and cand.startswith("http"):
                    if cand not in urls:
                        urls.append(cand)
                    break
            if len(urls) >= max_images:
                return

    collect(raw_obj.get("attachments"))
    sp = raw_obj.get("sharedPost")
    if isinstance(sp, dict) and len(urls) < max_images:
        collect(sp.get("attachments"))
        if len(urls) < max_images:
            collect(sp.get("media"))
    return urls[:max_images]


def _tesseract_ocr_png(png_path: Path, tessdata_dir: Path, psm: int) -> str:
    cmd = [
        "tesseract",
        str(png_path),
        "stdout",
        "--tessdata-dir",
        str(tessdata_dir),
        "-l",
        "heb+eng",
        "--psm",
        str(psm),
    ]
    res = subprocess.run(cmd, capture_output=True, text=True, timeout=30)
    if res.returncode != 0:
        return ""
    return (res.stdout or "").strip()


def ocr_image_bytes(raw_bytes: bytes, tessdata_dir: Path = DEFAULT_TESSDATA) -> str:
    """Run Tesseract heb+eng OCR on raw image bytes, picking better of psm 6 and psm 11."""
    img = Image.open(io.BytesIO(raw_bytes))
    img = ImageOps.exif_transpose(img).convert("RGB")
    if img.width < 900:
        scale = 2
        img = img.resize((img.width * scale, img.height * scale), Image.Resampling.LANCZOS)

    with tempfile.NamedTemporaryFile(suffix=".png", delete=True) as tmp:
        img.save(tmp.name, format="PNG")
        tmp_path = Path(tmp.name)
        txt6 = _tesseract_ocr_png(tmp_path, tessdata_dir, 6)
        if len(txt6) >= 20:
            return txt6
        txt11 = _tesseract_ocr_png(tmp_path, tessdata_dir, 11)
        return txt11 if len(txt11) > len(txt6) else txt6


def download_image(url: str, timeout: int = 12) -> bytes:
    """Download image over IPv4 (avoids IPv6 SYN_SENT hangs on some fbcdn edges)."""
    res = subprocess.run(
        ["curl", "-4", "-fsSL", "--max-time", str(timeout), "-A", "Mozilla/5.0", url],
        capture_output=True,
        timeout=timeout + 3,
    )
    if res.returncode != 0:
        err = (res.stderr or b"").decode("utf-8", errors="replace").strip()
        raise RuntimeError(err or f"curl exited {res.returncode}")
    return res.stdout


def run_ocr(
    db_path: str | Path = "fb-search/cache.sqlite",
    tessdata_dir: str | Path = DEFAULT_TESSDATA,
    force: bool = False,
    max_images: int = 5,
) -> dict:
    db_path = Path(db_path)
    tessdata_dir = Path(tessdata_dir)
    conn = sqlite3.connect(str(db_path))
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS post_image_ocr (
            post_id TEXT PRIMARY KEY,
            ocr_text TEXT,
            images_scanned INTEGER,
            images_ok INTEGER,
            engine TEXT,
            updated_at TEXT
        )
        """
    )
    conn.commit()

    existing = {
        r[0]: r[1]
        for r in conn.execute("SELECT post_id, engine FROM post_image_ocr").fetchall()
    }
    rows = conn.execute(
        "SELECT post_id, url, group_url, posted_at_bkk, author_name, raw_json FROM posts ORDER BY posted_at_utc DESC"
    ).fetchall()

    targets = []
    for pid, url, gurl, bkk, author, raw in rows:
        if any(s in (gurl or "").lower() for s in LANTA_SUBSTRINGS):
            continue
        if not force and pid in existing:
            continue
        obj = json.loads(raw)
        if len(tf.extract_post_text(obj).strip()) >= 25:
            continue
        imgs = collect_post_image_urls(obj, max_images=max_images)
        if imgs:
            targets.append((pid, url, bkk, author, imgs))

    sha_cache: dict[str, str] = {}
    scanned_posts = 0
    total_imgs = 0
    ok_imgs = 0
    extracted_posts = 0
    now_bkk = datetime.datetime.now(BKK_TZ).strftime("%Y-%m-%d %H:%M:%S +0700")

    for idx, (pid, url, bkk, author, imgs) in enumerate(targets, 1):
        scanned_posts += 1
        img_texts: list[str] = []
        p_ok = 0
        for u in imgs:
            total_imgs += 1
            try:
                raw_bytes = download_image(u)
                digest = hashlib.sha256(raw_bytes).hexdigest()
                if digest in sha_cache:
                    txt = sha_cache[digest]
                else:
                    txt = ocr_image_bytes(raw_bytes, tessdata_dir=tessdata_dir)
                    sha_cache[digest] = txt
                p_ok += 1
                ok_imgs += 1
                if txt and txt not in img_texts:
                    img_texts.append(txt)
            except Exception as exc:
                print(f"  [warn] {pid} img failed: {exc}", flush=True)

        combined = "\n".join(t for t in img_texts if t).strip()
        if len(combined) >= 25:
            extracted_posts += 1
        conn.execute(
            """
            INSERT OR REPLACE INTO post_image_ocr (
                post_id, ocr_text, images_scanned, images_ok, engine, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?)
            """,
            (pid, combined, len(imgs), p_ok, "tesseract-heb+eng", now_bkk),
        )
        conn.commit()
        if idx % 15 == 0 or idx == len(targets):
            print(f"  OCR progress: {idx}/{len(targets)} posts ({ok_imgs}/{total_imgs} imgs)", flush=True)
    conn.close()

    summary = {
        "posts_targeted": len(targets),
        "posts_scanned": scanned_posts,
        "images_attempted": total_imgs,
        "images_downloaded_ok": ok_imgs,
        "unique_images_ocrd": len(sha_cache),
        "posts_with_text_ge25": extracted_posts,
    }
    print(json.dumps(summary, ensure_ascii=False))
    return summary
