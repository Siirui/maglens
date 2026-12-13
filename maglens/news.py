"""Tokyo fashion dispatch ("日潮速报"): read-only JSON + local WebP store under <data_dir>/news/.

Issues are generated offline on the local machine (never on the server) and synced via `maglens.publish`:

    <data_dir>/news/
      2026-11-18/
        issue.json     # structured sections, items, trends, local WebP image names (no model/cost/paths)
        01.webp        # HD WebP (long edge <= 1600px)
"""
from __future__ import annotations

import functools
import hashlib
import json
import re
import shutil
from pathlib import Path
from typing import Any

from PIL import Image, ImageOps

DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
IMG_RE = re.compile(r"^[a-zA-Z0-9_-]{1,64}\.(?:webp|jpg|jpeg|png)$")
HTTP_RE = re.compile(r"^https?://", re.I)

VALID_KINDS = {
    "quiet_craft", "city_boy", "amekaji_ivy", "tech_outdoor", "street_sneaker", "avant_designer",
    "drops", "shops", "briefs", "media",
}
WEBP_MAX_EDGE = 1600
WEBP_QUALITY = 84


def valid_date(issue_id: str) -> bool:
    return bool(isinstance(issue_id, str) and DATE_RE.fullmatch(issue_id))


def valid_image_name(name: str) -> bool:
    return bool(isinstance(name, str) and IMG_RE.fullmatch(name))


@functools.lru_cache(maxsize=4096)
def _size_at(path: str, stamp: int) -> tuple[int, int]:
    """Width and height of a picture, read from its header; (0, 0) when it cannot be read.
    `stamp` is the file's modification time, so a replaced picture is measured again. Every picture of every
    issue is asked for each time the issue list is built, so nothing is dropped from the cache (an entry is
    a path and two numbers)."""
    try:
        with Image.open(path) as im:
            w, h = im.size
            # a JPEG stored on its side with a note to turn it: browsers show it turned
            turned = im.format in ("JPEG", "MPO") and im.getexif().get(0x0112) in (5, 6, 7, 8)
            return (h, w) if turned else (w, h)
    except Exception:
        return 0, 0


def _clean_item(raw: Any, issue_dir: Path) -> dict[str, Any] | None:
    if not isinstance(raw, dict):
        return None
    title = str(raw.get("title") or "").strip()
    if not title:
        return None
    url = str(raw.get("url") or "").strip()
    if url and not HTTP_RE.match(url):
        url = ""
    sources = []
    for s in raw.get("sources") or []:
        if isinstance(s, dict):
            sname = str(s.get("name") or "").strip()
            surl = str(s.get("url") or "").strip()
            if sname:
                sources.append({"name": sname, "url": surl if HTTP_RE.match(surl) else ""})
        elif isinstance(s, str) and s.strip():
            sources.append({"name": s.strip(), "url": ""})
    # `sizes` goes with `images`, one [width, height] each: the page shapes each photo frame after its picture
    # instead of cutting every picture to one fixed shape
    images, sizes = [], []
    for name in raw.get("images") or []:
        if not valid_image_name(name):
            continue
        path = issue_dir / name
        try:
            st = path.stat()
        except OSError:
            continue
        if path.is_file():
            images.append(name)
            sizes.append(list(_size_at(str(path), st.st_mtime_ns)))
    tags = [str(t).strip() for t in (raw.get("tags") or []) if str(t).strip()][:6]
    return {
        "title": title,
        "url": url,
        "sources": sources,
        "body": str(raw.get("body") or "").strip(),
        "tags": tags,
        "images": images,
        "sizes": sizes,
        "is_video": bool(raw.get("is_video", False)),
    }


def load_issue(news_dir: Path, issue_id: str) -> dict[str, Any] | None:
    """Load and sanitize one issue. Never exposes admin/model/local-path fields."""
    if not valid_date(issue_id):
        return None
    issue_dir = news_dir / issue_id
    meta_path = issue_dir / "issue.json"
    if not meta_path.is_file():
        return None
    try:
        raw = json.loads(meta_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(raw, dict):
        return None

    trends: list[dict[str, str]] = []
    for t in raw.get("trends") or []:
        if isinstance(t, dict) and str(t.get("text") or t.get("lead") or "").strip():
            trends.append({
                "lead": str(t.get("lead") or "").strip(),
                "text": str(t.get("text") or "").strip(),
            })
        elif isinstance(t, str) and t.strip():
            trends.append({"lead": "", "text": t.strip()})

    sections: list[dict[str, Any]] = []
    total_items = 0
    first_cover: str | None = None
    for idx, sec in enumerate(raw.get("sections") or []):
        if not isinstance(sec, dict):
            continue
        items = []
        for it in sec.get("items") or []:
            cleaned = _clean_item(it, issue_dir)
            if cleaned:
                if first_cover is None and cleaned["images"]:
                    first_cover = cleaned["images"][0]
                items.append(cleaned)
        if not items:
            continue
        kind = str(sec.get("kind") or "briefs")
        if kind not in VALID_KINDS:
            kind = "briefs"
        sections.append({
            "id": str(sec.get("id") or f"sec-{idx}"),
            "title": str(sec.get("title") or "").strip() or "精选情报",
            "kind": kind,
            "items": items,
        })
        total_items += len(items)

    cover = str(raw.get("cover") or "").strip()
    if not (valid_image_name(cover) and (issue_dir / cover).is_file()):
        cover = first_cover or ""

    return {
        "date": issue_id,
        "title": str(raw.get("title") or f"日潮速报 · {issue_id}").strip(),
        "cover": cover or None,
        "trends": trends[:5],
        "sections": sections,
        "item_count": total_items,
    }


_INDEX_CACHE: dict[Path, tuple[tuple, list[dict[str, Any]]]] = {}


def _news_stamp(news_dir: Path) -> tuple | None:
    try:
        entries = []
        for child in sorted(news_dir.iterdir(), key=lambda p: p.name, reverse=True):
            if not child.is_dir() or not valid_date(child.name):
                continue
            meta = child / "issue.json"
            try:
                mst = meta.stat()
                dst = child.stat()
                entries.append((child.name, mst.st_ino, mst.st_mtime_ns, mst.st_size, dst.st_mtime_ns))
            except OSError:
                continue
        return tuple(entries)
    except OSError:
        return None


def list_issues(news_dir: Path) -> list[dict[str, Any]]:
    """Return lightweight metadata for every valid issue, newest first (cached by issue.json & dir mtimes)."""
    if not news_dir.is_dir():
        return []
    key = news_dir.resolve()
    stamp = _news_stamp(news_dir)
    cached = _INDEX_CACHE.get(key)
    if stamp is not None and cached is not None and cached[0] == stamp:
        return [dict(x) for x in cached[1]]
    out: list[dict[str, Any]] = []
    for child in sorted(news_dir.iterdir(), key=lambda p: p.name, reverse=True):
        if not child.is_dir() or not valid_date(child.name):
            continue
        issue = load_issue(news_dir, child.name)
        if not issue or issue["item_count"] == 0:
            continue
        out.append({
            "date": issue["date"],
            "title": issue["title"],
            "cover": issue["cover"],
            "item_count": issue["item_count"],
            "trends": issue["trends"][:3],
        })
    if stamp is not None:
        if len(_INDEX_CACHE) > 32:
            _INDEX_CACHE.clear()
        _INDEX_CACHE[key] = (stamp, out)
    return [dict(x) for x in out]


def image_path(news_dir: Path, issue_id: str, name: str) -> Path | None:
    if not valid_date(issue_id) or not valid_image_name(name):
        return None
    p = (news_dir / issue_id / name).resolve()
    root = (news_dir / issue_id).resolve()
    if p.parent != root or not p.is_file():
        return None
    return p


def sync_news(src_dir: Path, dst_dir: Path) -> tuple[int, int]:
    """Incrementally copy valid issues (issue.json + referenced images) into dist/news/.

    Returns (issue_count, image_files_copied).
    """
    if not src_dir.is_dir():
        return 0, 0
    valid_ids = {i["date"] for i in list_issues(src_dir)}
    if not valid_ids:
        return 0, 0
    dst_dir.mkdir(parents=True, exist_ok=True)
    # Remove issues no longer present in source
    for old in list(dst_dir.iterdir()):
        if old.is_dir() and valid_date(old.name) and old.name not in valid_ids:
            shutil.rmtree(old, ignore_errors=True)
    copied_imgs = 0
    for issue_id in sorted(valid_ids):
        s_dir, d_dir = src_dir / issue_id, dst_dir / issue_id
        d_dir.mkdir(parents=True, exist_ok=True)
        issue = load_issue(src_dir, issue_id)
        if not issue:
            continue
        referenced = set()
        if issue["cover"]:
            referenced.add(issue["cover"])
        for sec in issue["sections"]:
            for it in sec["items"]:
                referenced.update(it["images"])
        # Copy only referenced images (skip unchanged)
        for img_name in sorted(referenced):
            sp, dp = s_dir / img_name, d_dir / img_name
            if not dp.exists() or dp.stat().st_size != sp.stat().st_size:
                tmp = dp.with_suffix(dp.suffix + ".tmp")
                shutil.copy2(sp, tmp)
                tmp.replace(dp)
                copied_imgs += 1
        # Prune unreferenced images in dest
        for f in list(d_dir.iterdir()):
            if f.is_file() and f.name != "issue.json" and f.name not in referenced:
                f.unlink(missing_ok=True)
        # Write clean sanitized issue.json atomically only when changed (preserves mtime for rsync)
        meta_text = json.dumps(issue, ensure_ascii=False, indent=2)
        meta_path = d_dir / "issue.json"
        try:
            old_meta = meta_path.read_text(encoding="utf-8") if meta_path.is_file() else None
        except (OSError, UnicodeDecodeError):
            old_meta = None
        if old_meta != meta_text:
            tmp_meta = d_dir / "issue.json.tmp"
            tmp_meta.write_text(meta_text, encoding="utf-8")
            tmp_meta.replace(meta_path)
    return len(valid_ids), copied_imgs


# ------------------------------------------------------------------ Markdown -> structured issue importer

def _section_kind(heading: str) -> tuple[str, str]:
    h = heading.strip()
    clean = re.sub(r"^[^\w\u4e00-\u9fff]+", "", h).strip() or h
    low = h.lower()
    if any(k in h for k in ("极简", "质感", "静奢", "工艺")):
        return "quiet_craft", clean
    if "city boy" in low or "都市通勤" in h:
        return "city_boy", clean
    if any(k in h for k in ("阿美咔叽", "美式复古", "军工装")) or "ivy" in low:
        return "amekaji_ivy", clean
    if any(k in h for k in ("机能", "山系", "户外")):
        return "tech_outdoor", clean
    if any(k in h for k in ("街头", "球鞋")):
        return "street_sneaker", clean
    if any(k in h for k in ("先锋", "设计师", "秀场", "时装")):
        return "avant_designer", clean
    if any(k in h for k in ("重磅", "重点", "发售", "品牌")):
        return "drops", clean
    if any(k in h for k in ("选物", "买手", "店铺")):
        return "shops", clean
    if any(k in h for k in ("视频", "阅读", "播客", "专访")):
        return "media", clean
    return "briefs", clean


def _convert_to_webp(src: Path, dst: Path) -> bool:
    try:
        with Image.open(src) as im:
            try:
                im = ImageOps.exif_transpose(im)   # a photo stored on its side with a note to turn it: turn it
            except Exception:
                pass                               # the note cannot be read: keep the picture as stored
            has_alpha = im.mode in ("RGBA", "LA", "PA") or (im.mode == "P" and "transparency" in im.info)
            if has_alpha:
                rgba = im.convert("RGBA")
                bg = Image.new("RGB", rgba.size, (255, 255, 255))
                bg.paste(rgba, mask=rgba.split()[3])
                im = bg
            elif im.mode != "RGB":
                im = im.convert("RGB")
            w, h = im.size
            long_edge = max(w, h)
            if long_edge > WEBP_MAX_EDGE:
                scale = WEBP_MAX_EDGE / float(long_edge)
                im = im.resize((max(1, int(w * scale)), max(1, int(h * scale))), Image.Resampling.LANCZOS)
            tmp = dst.with_suffix(".webp.tmp")
            im.save(tmp, "WEBP", quality=WEBP_QUALITY, method=4)
            tmp.replace(dst)
        return True
    except Exception:
        dst.with_suffix(".webp.tmp").unlink(missing_ok=True)   # a half-written file must not stay behind
        return False


def _split_inline_body(rest: str) -> tuple[str, str]:
    """Split `Source / [S2](url)：inline_body` on the first Chinese/ASCII colon outside Markdown links."""
    depth_sq = 0
    depth_pa = 0
    for idx, ch in enumerate(rest):
        if ch == "[":
            depth_sq += 1
        elif ch == "]" and depth_sq > 0:
            depth_sq -= 1
        elif ch == "(" and depth_sq == 0:
            depth_pa += 1
        elif ch == ")" and depth_pa > 0:
            depth_pa -= 1
        elif depth_sq == 0 and depth_pa == 0:
            if ch == "：" or (ch == ":" and rest[idx:idx + 3] != "://"):
                return rest[:idx].strip(), rest[idx + 1:].strip()
    return rest.strip(), ""


def _parse_headline(headline: str) -> tuple[str, str, list[dict[str, str]], str]:
    """Parse `- **[Title](url)** — Source / [Source2](url2)：inline_body`."""
    m = re.match(r"^\*\*\[(.+?)\]\((https?://[^)\s]+)\)\*\*(.*)$", headline.strip())
    if not m:
        m = re.match(r"^\[(.+?)\]\((https?://[^)\s]+)\)(.*)$", headline.strip())
    if not m:
        return re.sub(r"\*\*?", "", headline).strip(), "", [], ""

    title, main_url, rest = m.group(1).strip(), m.group(2).strip(), m.group(3).strip()
    inline_body = ""
    # Split optional "— Source：body"
    rest = re.sub(r"^[—–\-·\s]+", "", rest).strip()
    sources: list[dict[str, str]] = []
    if rest:
        src_part, inline_body = _split_inline_body(rest)
        # Split multiple sources separated by " / " (never splitting URL slashes)
        for chunk in re.split(r"\s+/\s+", src_part):
            chunk = chunk.strip().strip("*").strip()
            if not chunk:
                continue
            lm = re.match(r"^\[(.+?)\]\((https?://[^)\s]+)\)$", chunk)
            if lm:
                sources.append({"name": lm.group(1).strip(), "url": lm.group(2).strip()})
            else:
                sources.append({"name": chunk, "url": main_url if not sources else ""})
    return title, main_url, sources, inline_body


def import_markdown_digest(md_path: Path, news_dir: Path, issue_id: str | None = None) -> dict[str, Any]:
    """Convert a jp-fashion-digest Markdown file + relative assets into <news_dir>/<date>/issue.json + WebP."""
    md_path = md_path.expanduser().resolve()
    raw = md_path.read_text(encoding="utf-8")
    if issue_id is None:
        dm = re.search(r"(20\d{2}-\d{2}-\d{2})", md_path.stem) or re.search(r"(20\d{2}-\d{2}-\d{2})", raw)
        if not dm:
            raise ValueError("Cannot infer YYYY-MM-DD issue date from digest filename or header")
        issue_id = dm.group(1)
    if not valid_date(issue_id):
        raise ValueError(f"Invalid issue date: {issue_id}")

    # Strip trailing source-health footer if present
    cut = raw.find("### 本期数据源健康状态")
    if cut != -1:
        raw = raw[:cut]

    issue_dir = news_dir / issue_id
    issue_dir.mkdir(parents=True, exist_ok=True)
    img_cache: dict[str, str] = {}
    img_counter = 0

    def register_image(rel_or_abs: str) -> str | None:
        nonlocal img_counter
        if rel_or_abs in img_cache:
            return img_cache[rel_or_abs]
        src = Path(rel_or_abs)
        if not src.is_absolute():
            src = (md_path.parent / rel_or_abs).resolve()
        if not src.is_file():
            return None
        img_counter += 1
        fresh = issue_dir / f"new_{img_counter:03d}.webp"
        if not _convert_to_webp(src, fresh):
            return None
        # The name is a mark of the picture itself. Browsers keep these files for a day, so an issue imported
        # again with other pictures must not hand them out under the old names; and a picture that has not
        # changed keeps its name wherever it now sits in the issue, so it is not uploaded and fetched again.
        out_name = f"img_{hashlib.sha1(fresh.read_bytes()).hexdigest()[:12]}.webp"
        fresh.replace(issue_dir / out_name)
        img_cache[rel_or_abs] = out_name
        return out_name

    trends: list[dict[str, str]] = []
    sections: list[dict[str, Any]] = []
    cur_sec: dict[str, Any] | None = None
    in_trends = False

    lines = raw.splitlines()
    i = 0
    while i < len(lines):
        line = lines[i].strip()
        if not line or line.startswith("# ") or line.startswith("> ") or line in ("---", "***"):
            i += 1
            continue
        if line.startswith("## "):
            heading = line[3:].strip()
            if "核心风向" in heading:
                in_trends = True
                cur_sec = None
            else:
                in_trends = False
                kind, clean_title = _section_kind(heading)
                cur_sec = {"id": f"{kind}-{len(sections)}", "title": clean_title, "kind": kind, "items": []}
                sections.append(cur_sec)
            i += 1
            continue

        if in_trends and re.match(r"^\d+\.\s+", line):
            content = re.sub(r"^\d+\.\s+", "", line).strip()
            tm = re.match(r"^\*\*([^*]+)\*\*[：:\s]*(.*)$", content)
            if tm:
                trends.append({"lead": tm.group(1).strip(), "text": tm.group(2).strip()})
            else:
                trends.append({"lead": "", "text": re.sub(r"\*\*", "", content)})
            i += 1
            continue

        if cur_sec is not None and re.match(r"^[-*]\s+", line):
            headline = re.sub(r"^[-*]\s+", "", line)
            title, url, sources, inline_body = _parse_headline(headline)
            body_parts = [inline_body] if inline_body else []
            item_imgs: list[str] = []
            i += 1
            while i < len(lines):
                nxt = lines[i].strip()
                if not nxt:
                    # Peek ahead: images often follow a blank line inside the same bullet block
                    j = i + 1
                    while j < len(lines) and not lines[j].strip():
                        j += 1
                    if j < len(lines) and lines[j].strip().startswith("!["):
                        i = j
                        continue
                    break
                if re.match(r"^[-*]\s+", nxt) or nxt.startswith("## ") or nxt in ("---", "***"):
                    break
                im_m = re.match(r"^!\[[^\]]*\]\(([^)]+)\)$", nxt)
                if im_m:
                    saved = register_image(im_m.group(1).strip())
                    if saved and saved not in item_imgs:
                        item_imgs.append(saved)
                elif nxt.startswith("> "):
                    body_parts.append(nxt[2:].strip())
                else:
                    body_parts.append(nxt)
                i += 1

            is_video = ("youtube.com/" in url or "youtu.be/" in url or any("YouTube" in s["name"] for s in sources))
            cur_sec["items"].append({
                "title": title,
                "url": url,
                "sources": sources,
                "body": " ".join(p for p in body_parts if p).strip(),
                "tags": [],
                "images": item_imgs,
                "is_video": is_video,
            })
            continue
        i += 1

    # Remove empty sections and clean up stale webp files
    sections = [s for s in sections if s["items"]]
    if not sections:
        raise ValueError(f"{md_path.name} 没有解析出任何有效条目，放弃覆盖已有数据")
    referenced = {img for s in sections for it in s["items"] for img in it["images"]}
    cover = next((it["images"][0] for s in sections for it in s["items"] if it["images"]), None)

    payload = {
        "date": issue_id,
        "title": f"日潮速报 · {issue_id}",
        "cover": cover,
        "trends": trends,
        "sections": sections,
        "item_count": sum(len(s["items"]) for s in sections),
    }
    tmp = issue_dir / "issue.json.tmp"
    tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(issue_dir / "issue.json")
    # pictures of an earlier import that this one no longer uses (after the new issue.json is in place)
    for f in list(issue_dir.iterdir()):
        if f.is_file() and ((f.name.endswith(".webp") and f.name not in referenced) or f.name.endswith(".tmp")):
            f.unlink(missing_ok=True)
    return load_issue(news_dir, issue_id) or payload


def main(argv=None):
    import argparse
    from .config import load_config

    ap = argparse.ArgumentParser(description="导入或查看日潮速报数据（<data_dir>/news/）")
    ap.add_argument("--data-dir", help="数据目录（默认读 config.toml）")
    sub = ap.add_subparsers(dest="cmd", required=True)
    p_imp = sub.add_parser("import", help="把 Markdown 简报及本地配图转码导入为 MagLens 速报")
    p_imp.add_argument("md_path", help="Markdown 简报路径（如 ~/jp-fashion-digest/output/2026-11-18.md）")
    p_imp.add_argument("--date", help="指定期号日期 YYYY-MM-DD（默认从文件名提取）")
    sub.add_parser("list", help="列出已导入的速报期号")
    a = ap.parse_args(argv)

    cfg = load_config(data_dir=a.data_dir)
    news_dir = cfg.data_dir / "news"
    if a.cmd == "import":
        res = import_markdown_digest(Path(a.md_path), news_dir, issue_id=a.date)
        img_n = sum(len(it["images"]) for s in res["sections"] for it in s["items"])
        print(f"已导入 {res['date']}：{res['item_count']} 篇，{len(res['sections'])} 栏目，{img_n} 张高清 WebP → {news_dir / res['date']}")
    else:
        issues = list_issues(news_dir)
        for it in issues:
            print(f"{it['date']}  {it['item_count']} 篇  cover={it['cover'] or '-'}")
        if not issues:
            print("暂无速报。")


if __name__ == "__main__":
    main()
