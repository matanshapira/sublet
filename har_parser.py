#!/usr/bin/env python3
"""Parse Chrome sanitized .har exports of Facebook groups into Apify-compatible JSON + SQLite."""
from __future__ import annotations

import datetime
import json
import re
import sqlite3
from pathlib import Path
from typing import Any

GROUP_URL_RE = re.compile(r"(https?://(?:www\.)?facebook\.com/groups/[^/?#]+)")


def _unix_to_utc_iso(ts: int | float | None) -> str:
    if not isinstance(ts, (int, float)) or ts < 1_500_000_000:
        return ""
    return datetime.datetime.fromtimestamp(ts, datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _norm_group_prefix(url: str | None) -> str:
    if not url:
        return ""
    m = GROUP_URL_RE.match(url.strip())
    return (m.group(1) + "/") if m else ""


def _extract_story_text(story: dict[str, Any]) -> str:
    parts: list[str] = []

    def add(val: Any) -> None:
        if isinstance(val, str):
            s = val.strip()
            if s and s not in parts:
                parts.append(s)

    def walk(obj: Any, depth: int = 0) -> None:
        if depth > 12:
            return
        if isinstance(obj, dict):
            msg = obj.get("message")
            if isinstance(msg, dict):
                add(msg.get("text"))
            if "story_attachment_style" in obj or "target" in obj or "title_with_entities" in obj:
                tw = obj.get("title_with_entities")
                if isinstance(tw, dict):
                    add(tw.get("text"))
                desc = obj.get("description")
                if isinstance(desc, dict):
                    add(desc.get("text"))
            for k, v in obj.items():
                if k in ("feedback", "comments", "comment_rendering_instance"):
                    continue
                walk(v, depth + 1)
        elif isinstance(obj, list):
            for v in obj:
                walk(v, depth + 1)

    walk(story)
    return "\n".join(parts)


def _extract_story_meta(story: dict[str, Any]) -> tuple[int | None, str, str, str, list[str], dict[str, str], list[dict]]:
    ct: int | None = story.get("creation_time") if isinstance(story.get("creation_time"), int) else None
    author = ""
    gname = ""
    gurl = ""
    imgs: list[str] = []
    commerce: dict[str, str] = {}
    comments: list[dict] = []
    seen_cmts: set[str] = set()

    def walk(obj: Any, depth: int = 0, in_feedback: bool = False) -> None:
        nonlocal ct, author, gname, gurl
        if depth > 15:
            return
        if isinstance(obj, dict):
            if not in_feedback:
                if not ct and isinstance(obj.get("creation_time"), int) and obj["creation_time"] > 1_600_000_000:
                    ct = obj["creation_time"]
                if not author and isinstance(obj.get("actors"), list) and obj["actors"]:
                    a0 = obj["actors"][0]
                    if isinstance(a0, dict) and isinstance(a0.get("name"), str):
                        author = a0["name"].strip()
                tg = obj.get("target_group") or (
                    obj.get("to") if isinstance(obj.get("to"), dict) and obj["to"].get("__typename") == "Group" else None
                )
                if isinstance(tg, dict):
                    if not gname and isinstance(tg.get("name"), str):
                        gname = tg["name"].strip()
                    if not gurl and isinstance(tg.get("url"), str):
                        gurl = _norm_group_prefix(tg["url"])
                if not commerce.get("title") and isinstance(obj.get("marketplace_listing_title"), str):
                    commerce["title"] = obj["marketplace_listing_title"].strip()
                fp = obj.get("formatted_price")
                if not commerce.get("price") and isinstance(fp, dict) and isinstance(fp.get("text"), str):
                    commerce["price"] = fp["text"].strip()
                lt = obj.get("location_text")
                if not commerce.get("location") and isinstance(lt, dict) and isinstance(lt.get("text"), str):
                    commerce["location"] = lt["text"].strip()
                for ik in ("photo_image", "image", "viewer_image"):
                    im = obj.get(ik)
                    if isinstance(im, dict):
                        uri = im.get("uri")
                        if isinstance(uri, str) and uri.startswith("http") and "scontent" in uri and uri not in imgs:
                            if len(imgs) < 12:
                                imgs.append(uri)

            # Collect embedded top-level comments if present
            if obj.get("__typename") == "Comment":
                body = (obj.get("body") or {}).get("text") if isinstance(obj.get("body"), dict) else None
                c_auth = (obj.get("author") or {}).get("name") if isinstance(obj.get("author"), dict) else ""
                if isinstance(body, str) and body.strip():
                    sig = f"{c_auth}:{body.strip()[:80]}"
                    if sig not in seen_cmts:
                        seen_cmts.add(sig)
                        comments.append({
                            "id": obj.get("id") or sig,
                            "authorName": c_auth or "",
                            "profileName": c_auth or "",
                            "text": body.strip(),
                        })

            for k, v in obj.items():
                walk(v, depth + 1, in_feedback or (k in ("feedback", "comments")))
        elif isinstance(obj, list):
            for v in obj:
                walk(v, depth + 1, in_feedback)

    walk(story)
    return ct, author, gname, gurl, imgs, commerce, comments


def extract_posts_from_har(har_path: Path) -> list[dict[str, Any]]:
    """Extract deduplicated Apify-compatible Facebook group posts from a Chrome HAR export."""
    har = json.loads(har_path.read_text(encoding="utf-8", errors="replace"))
    entries = (har.get("log") or {}).get("entries") or []
    by_pid: dict[str, dict[str, Any]] = {}

    def walk_root(obj: Any, depth: int = 0) -> None:
        if depth > 22:
            return
        if isinstance(obj, dict):
            pid = obj.get("post_id")
            purl = obj.get("permalink_url") or obj.get("wwwURL")
            if pid and purl and "/groups/" in str(purl) and ("comet_sections" in obj or "message" in obj):
                pid_s = str(pid)
                txt = _extract_story_text(obj)
                ct, auth, gn, gu, imgs, comm, cmts = _extract_story_meta(obj)
                gurl = gu or _norm_group_prefix(str(purl))
                prev = by_pid.get(pid_s)
                if prev is None:
                    by_pid[pid_s] = {
                        "id": str(obj.get("id") or pid_s),
                        "post_id": pid_s,
                        "url": str(purl),
                        "facebookUrl": gurl,
                        "groupTitle": gn,
                        "time": _unix_to_utc_iso(ct),
                        "user": {"name": auth} if auth else {},
                        "text": txt,
                        "attachments": [{"image": {"uri": u}} for u in imgs],
                        "topComments": cmts,
                        "commentsCount": len(cmts),
                        "source": "chrome_har_sanitized",
                        **comm,
                    }
                else:
                    if len(txt) > len(prev["text"]):
                        prev["text"] = txt
                    if ct and not prev["time"]:
                        prev["time"] = _unix_to_utc_iso(ct)
                    if auth and not (prev.get("user") or {}).get("name"):
                        prev["user"] = {"name": auth}
                    if gn and not prev["groupTitle"]:
                        prev["groupTitle"] = gn
                    if gurl and not prev["facebookUrl"]:
                        prev["facebookUrl"] = gurl
                    if len(imgs) > len(prev["attachments"]):
                        prev["attachments"] = [{"image": {"uri": u}} for u in imgs]
                    if len(cmts) > len(prev["topComments"]):
                        prev["topComments"] = cmts
                        prev["commentsCount"] = len(cmts)
                    for ck, cv in comm.items():
                        if cv and not prev.get(ck):
                            prev[ck] = cv
            for v in obj.values():
                walk_root(v, depth + 1)
        elif isinstance(obj, list):
            for v in obj:
                walk_root(v, depth + 1)

    for entry in entries:
        # Read ONLY response content of GraphQL / FB group document requests; never touch cookies/headers.
        req_url = ((entry.get("request") or {}).get("url")) or ""
        resp_content = ((entry.get("response") or {}).get("content")) or {}
        body = resp_content.get("text") or ""
        if not body:
            continue
        if "/api/graphql" in req_url:
            for line in body.splitlines():
                s = line.strip()
                if s.startswith("{"):
                    try:
                        walk_root(json.loads(s))
                    except Exception:
                        pass
        elif "facebook.com/groups/" in req_url and "text/html" in (resp_content.get("mimeType") or ""):
            for m in re.finditer(r'<script[^>]*type="application/json"[^>]*>(.*?)</script>', body, re.S):
                blob = m.group(1)
                if "post_id" in blob and "comet_sections" in blob:
                    try:
                        walk_root(json.loads(blob))
                    except Exception:
                        pass

    posts = list(by_pid.values())
    # Backfill groupTitle across posts sharing the same group URL
    titles_by_gurl = {p["facebookUrl"]: p["groupTitle"] for p in posts if p.get("facebookUrl") and p.get("groupTitle")}
    for p in posts:
        if not p.get("groupTitle") and p.get("facebookUrl") in titles_by_gurl:
            p["groupTitle"] = titles_by_gurl[p["facebookUrl"]]
    posts.sort(key=lambda p: p.get("time") or "", reverse=True)
    return posts


def import_har_files(
    har_paths: list[Path],
    db_path: Path,
    fb_dir: Path,
    log_path: Path,
) -> list[dict[str, Any]]:
    """Parse HAR files, save clean JSON in fb-search/, log $0 runs, and ingest into SQLite."""
    import fb_cache

    fb_dir.mkdir(parents=True, exist_ok=True)
    stamp = datetime.datetime.now(fb_cache.BKK_TZ).strftime("%Y%m%d-%H%M%S")
    now_bkk = datetime.datetime.now(fb_cache.BKK_TZ).strftime("%Y-%m-%d %H:%M:%S +0700")
    log_data = json.loads(log_path.read_text(encoding="utf-8")) if log_path.exists() else {"entries": []}

    conn = sqlite3.connect(str(db_path))
    fb_cache.init_db(conn)
    results: list[dict[str, Any]] = []

    for idx, har_path in enumerate(har_paths, 1):
        posts = extract_posts_from_har(har_path)
        slug = re.sub(r"[^A-Za-z0-9]+", "-", har_path.stem).strip("-").lower() or f"group{idx}"
        out_file = fb_dir / f"har-{slug}-{stamp}-{idx}.json"
        out_file.write_text(json.dumps(posts, ensure_ascii=False, indent=1), encoding="utf-8")

        times = sorted(fb_cache.parse_utc_to_bkk(p.get("time"))[1] for p in posts if p.get("time"))
        gurls = sorted({p["facebookUrl"] for p in posts if p.get("facebookUrl")})
        gnames = sorted({p["groupTitle"] for p in posts if p.get("groupTitle")})
        run_id = fb_cache.infer_run_id(out_file)

        log_data.setdefault("entries", []).append({
            "group_url": ", ".join(gurls) if gurls else f"(har:{har_path.name})",
            "group_name": ", ".join(gnames) if gnames else har_path.stem,
            "method": "chrome_har_sanitized",
            "actor_id": "local-har-parser",
            "run_id": run_id,
            "scraped_at": now_bkk,
            "requested_range": f"Chrome sanitized HAR import ({har_path.name})",
            "post_count": len(posts),
            "oldest_post": times[0] if times else None,
            "newest_post": times[-1] if times else None,
            "comments_included": "yes (embedded feedback if loaded)",
            "cost_usd_estimate": 0.0,
            "raw_data_file": str(out_file),
            "raw_data_available": True,
            "status": "ok" if posts else "empty",
            "reason": None,
        })
        fb_cache.ingest_raw_files(conn, fb_dir, [out_file])
        results.append({
            "har_file": str(har_path),
            "out_file": str(out_file),
            "run_id": run_id,
            "group_names": gnames,
            "group_urls": gurls,
            "post_count": len(posts),
            "with_text": sum(1 for p in posts if (p.get("text") or "").strip()),
            "oldest_post": times[0] if times else None,
            "newest_post": times[-1] if times else None,
        })

    log_path.write_text(json.dumps(log_data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    fb_cache.ingest_runs(conn, log_path)
    conn.close()
    return results
