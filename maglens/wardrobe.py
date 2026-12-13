"""Film Wardrobe ("电影衣橱"): read-only illustrated lookbook store under <data_dir>/wardrobe/.

Episodes are researched and drawn offline in a separate hand-drawn workspace (never on the server), imported
here, and synced by `maglens.publish`:

    <data_dir>/wardrobe/<slug>/
      episode.json      sanitized film / character / look / garment data (no prompts, models, costs or paths)
      *.webp            RGBA cutouts and RGB scene illustrations (long edge <= 1600px)

A character has one or more looks (outfits). Each look has its own figure, numbered garments with sources,
and a "how to wear it today" tip.

    python -m maglens.wardrobe import <hand-drawn>/episodes/<slug>
    python -m maglens.wardrobe list
"""
from __future__ import annotations

import argparse
import contextlib
import functools
import hashlib
import io
import json
import math
import os
import re
import shutil
import struct
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable
from urllib.parse import urlparse

from PIL import Image, ImageOps

from . import tags as mag_tags_mod
from .config import load_config

SLUG_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,47}$")
IMG_RE = re.compile(r"^[a-zA-Z0-9_-]{1,64}\.(?:webp|jpg|jpeg|png)$")
HTTP_RE = re.compile(r"^https?://", re.I)
HEX_RE = re.compile(r"^#[0-9a-fA-F]{6}$")
VALID_TIERS = {"confirmed", "inferred", "style"}
WEBP_MAX_EDGE = 1600
WEBP_QUALITY = 86
MAX_LOOKS = 12   # looks are reached from the pins on the pictures, so more of them crowd nothing
MAX_ITEMS = 8
MAX_POSTERS = 30
MAX_PINS = 16
MAX_PARAGRAPHS, PARAGRAPH_LEN = 5, 200   # the film synopsis
DEFAULT_ZOOM = 3.0
THUMB_EDGE = 640          # a poster's small picture: the poster rail and the catalog card
PORTRAIT_EDGE = 1200      # a person card's picture: up to ~380px wide on a desktop card, sharp on a 2x screen
POSTER_KINDS = ("official", "regional", "still", "in_film")   # the rail shows them in this order, yaml order within
ITEM_ID_RE = re.compile(r"^[a-zA-Z0-9_-]{1,64}$")

# Where a garment sits on a head-to-toe figure (fraction of the figure's height), for pins given as a body
# region instead of exact coordinates. The x comes from the figure itself (see _region_anchor).
REGIONS = {"face": 0.075, "neck": 0.16, "chest": 0.27, "waist": 0.45, "legs": 0.62, "feet": 0.94}
SIDES = {"left": 0.3, "center": 0.5, "right": 0.7}


def valid_slug(slug: str) -> bool:
    return bool(isinstance(slug, str) and SLUG_RE.fullmatch(slug))


def valid_image_name(name: str) -> bool:
    return bool(isinstance(name, str) and IMG_RE.fullmatch(name))


@functools.lru_cache(maxsize=4096)
def _size_at(path: str, stamp: int) -> tuple[int, int]:
    try:
        with Image.open(path) as im:
            w, h = im.size
            turned = im.format in ("JPEG", "MPO") and im.getexif().get(0x0112) in (5, 6, 7, 8)
            return (h, w) if turned else (w, h)
    except Exception:
        return 0, 0


def _img_info(ep_dir: Path, name: Any) -> tuple[str | None, list[int]]:
    if not isinstance(name, str):
        return None, [0, 0]
    clean = name.strip()
    if not valid_image_name(clean):
        return None, [0, 0]
    p = ep_dir / clean
    try:
        st = p.stat()
    except OSError:
        return None, [0, 0]
    if not p.is_file():
        return None, [0, 0]
    return clean, list(_size_at(str(p), st.st_mtime_ns))


def _text(raw: Any, limit: int) -> str:
    return str(raw or "").strip()[:limit]


def _clean_url(raw: Any) -> str:
    url = str(raw or "").strip()
    if not (url and HTTP_RE.match(url)):
        return ""
    try:
        host = urlparse(url).hostname or ""
    except ValueError:   # http://[abc
        return ""
    # a link needs a site: a name (any script) or an IPv6 address, not http://, http://./ or "a b.com"
    return url if re.fullmatch(r"[\w-]+(?:\.[\w-]+)*\.?|[0-9a-f.]*:[0-9a-f:.]*", host) else ""


# Sites a garment note or a picture comes from, by domain; a subdomain counts as its site (image.tmdb.org is
# TMDB). Yahoo carries other outlets' stories, so it is only ever "Yahoo": a note quoting IndieWire through
# Yahoo says so in its own source_label.
KNOWN_SOURCES = {
    "bamfstyle.com": "BAMF Style",
    "filmmakermagazine.com": "Filmmaker Magazine",
    "wmagazine.com": "W Magazine",
    "theartofcostume.com": "The Art of Costume",
    "impawards.com": "IMP Awards",
    "screenmusings.org": "Screenmusings",
    "themoviedb.org": "TMDB",
    "tmdb.org": "TMDB",
    "film-grab.com": "FILMGRAB",
    "yahoo.com": "Yahoo",
    "indiewire.com": "IndieWire",
}


def _check_source(raw: Any, what: str, warn: Callable[[str], None]) -> None:
    """Say so when a written source is not a link the page will show (a typo, a stray space)."""
    if str(raw or "").strip() and not _clean_url(raw):
        warn(f"{what}：出处 {str(raw).strip()[:80]} 不是能打开的网址，网站上不放这个链接")


def _source_label(url: str, explicit: Any = "") -> str:
    s = str(explicit or "").strip()
    if s:
        return s[:40]
    try:
        host = (urlparse(url).hostname or "").lower().rstrip(".") if url else ""
    except ValueError:   # a broken address, like http://[abc
        return ""
    parts = [x for x in host.split(".") if x]
    if not parts:
        return ""
    for i in range(len(parts) - 1):          # the host itself first, then each parent domain
        label = KNOWN_SOURCES.get(".".join(parts[i:]))
        if label:
            return label
    # A site we don't know: its domain as written, only without "www.". No shortening or decoding: dropping
    # subdomains lands on co.uk or wordpress.com, and decoding xn-- shows look-alike letters.
    return host[4:] if host.startswith("www.") and host.count(".") >= 2 else host   # www.com stays www.com


def _clean_anchor(raw: Any) -> list[float] | None:
    if not isinstance(raw, (list, tuple)) or len(raw) != 2:
        return None
    if any(isinstance(v, bool) for v in raw):
        return None
    try:
        fx, fy = float(raw[0]), float(raw[1])
    except (TypeError, ValueError):
        return None
    if not (math.isfinite(fx) and math.isfinite(fy)):
        return None
    return [round(min(0.96, max(0.04, fx)), 4), round(min(0.96, max(0.04, fy)), 4)]


def _clean_palette(raw: Any) -> list[str]:
    out: list[str] = []
    for c in raw or []:
        s = str(c or "").strip()
        if HEX_RE.fullmatch(s):
            out.append(s.upper())
        if len(out) >= 6:
            break
    return out


def _clean_story(raw: Any) -> dict[str, Any] | None:
    if not isinstance(raw, dict):
        return None
    heading = _text(raw.get("heading"), 48)
    lines = [_text(x, 120) for x in (raw.get("lines") or []) if str(x).strip()][:5]
    return {"heading": heading, "lines": lines} if heading or lines else None


def _clean_how_to_wear(raw: Any) -> dict[str, Any]:
    raw = raw if isinstance(raw, dict) else {}
    keywords = [_text(k, 32) for k in (raw.get("keywords") or []) if str(k).strip()][:6]
    return {"tip": _text(raw.get("tip"), 280), "keywords": keywords}


def _clean_annotation(raw: Any, ep_dir: Path) -> dict[str, Any] | None:
    if not isinstance(raw, dict):
        return None
    title = _text(raw.get("title"), 80)
    if not title:
        return None
    tier = str(raw.get("tier") or "confirmed").strip().lower()
    if tier not in VALID_TIERS:
        tier = "confirmed"
    src_url = _clean_url(raw.get("source"))
    st_name, st_size = _img_info(ep_dir, raw.get("sticker"))
    item_id = str(raw.get("id") or "").strip()
    return {
        "id": item_id if ITEM_ID_RE.fullmatch(item_id) else "",
        "title": title,
        "tier": tier,
        "anchor": _clean_anchor(raw.get("anchor")),
        "note": _text(raw.get("note"), 320),
        "source": src_url,
        "source_label": _source_label(src_url, raw.get("source_label")),
        "sticker": st_name,
        "sticker_size": st_size if st_name else None,
    }


def _clean_look(raw: Any, ep_dir: Path) -> dict[str, Any] | None:
    if not isinstance(raw, dict):
        return None
    lid = str(raw.get("id") or "").strip().lower()
    if not valid_slug(lid):
        return None
    fig_name, fig_size = _img_info(ep_dir, raw.get("figure"))
    annotations = [a for a in (_clean_annotation(x, ep_dir) for x in (raw.get("annotations") or [])) if a][:MAX_ITEMS]
    if not (fig_name or annotations):
        return None
    return {
        "id": lid,
        "label": _text(raw.get("label"), 24),
        "when": _text(raw.get("when"), 60),
        "timecode": _text(raw.get("timecode"), 24),
        "vibe": _text(raw.get("vibe"), 80),
        "formula": _text(raw.get("formula"), 160),
        "palette": _clean_palette(raw.get("palette")),
        "figure": fig_name,
        "figure_size": fig_size if fig_name else None,
        "poster_only": bool(raw.get("poster_only")),
        "annotations": annotations,
        "story_note": _clean_story(raw.get("story_note")),
        "how_to_wear": _clean_how_to_wear(raw.get("how_to_wear")),
    }


def _clean_character(raw: Any, ep_dir: Path) -> dict[str, Any] | None:
    if not isinstance(raw, dict):
        return None
    cid = str(raw.get("id") or "").strip().lower()
    name = _text(raw.get("name"), 60)
    if not (valid_slug(cid) and name):
        return None
    looks, seen = [], set()
    for x in raw.get("looks") or []:
        look = _clean_look(x, ep_dir)
        if look and look["id"] not in seen:
            seen.add(look["id"])
            looks.append(look)
        if len(looks) >= MAX_LOOKS:
            break
    if not looks:
        return None
    return {
        "id": cid, "name": name, "zh_role": _text(raw.get("zh_role"), 60),
        "actor": _text(raw.get("actor"), 40), "intro": _text(raw.get("intro"), 200),
        "style_line": _text(raw.get("style_line"), 80),
        "portrait": _img_info(ep_dir, raw.get("portrait"))[0],   # the person card's picture
        "looks": looks,
    }


def _paragraphs(raw: Any) -> list[str]:
    """A few paragraphs: a list of strings, or one string written on its own."""
    if isinstance(raw, str):
        return [raw]
    return [x for x in raw if isinstance(x, str)] if isinstance(raw, list) else []


def _clean_zoom(raw: Any) -> float:
    """How many times a garment's small picture enlarges the poster around its pin."""
    if isinstance(raw, bool) or not isinstance(raw, (int, float)) or raw != raw:
        return DEFAULT_ZOOM
    return round(min(6.0, max(1.2, float(raw))), 2)


def _clean_poster(raw: Any, ep_dir: Path, characters: list[dict[str, Any]]) -> dict[str, Any] | None:
    """A poster and the drawing made from it (one of them may still be missing), who wears which look on it, and
    its numbered pins: each points at one garment of a look in its cast, at the same spot on both pictures."""
    if not isinstance(raw, dict):
        return None
    pid = str(raw.get("id") or "").strip().lower()
    if not valid_slug(pid):
        return None
    poster, poster_size = _img_info(ep_dir, raw.get("poster"))
    drawing, drawing_size = _img_info(ep_dir, raw.get("drawing"))
    if not (poster or drawing):
        return None
    thumb, _ = _img_info(ep_dir, raw.get("thumb"))
    looks = {(c["id"], lk["id"]): lk for c in characters for lk in c["looks"]}
    cast: list[dict[str, str]] = []
    for x in raw.get("cast") or []:
        if not isinstance(x, dict):
            continue
        key = (str(x.get("character") or ""), str(x.get("look") or ""))
        if key in looks and not any(c["character"] == key[0] for c in cast):
            cast.append({"character": key[0], "look": key[1]})
    if not cast:
        return None
    on_it = {c["character"] for c in cast}
    pins: list[dict[str, Any]] = []
    for x in raw.get("pins") or []:
        if not isinstance(x, dict):
            continue
        key = (str(x.get("character") or ""), str(x.get("look") or ""))
        i, at = x.get("item"), _clean_anchor(x.get("at"))
        if (key[0] in on_it and key in looks and at and isinstance(i, int) and not isinstance(i, bool)
                and 0 <= i < len(looks[key]["annotations"])):
            pins.append({"character": key[0], "look": key[1], "item": i, "at": at, "zoom": _clean_zoom(x.get("zoom"))})
        if len(pins) >= MAX_PINS:
            break
    kind = str(raw.get("kind") or "").strip()
    src_url = _clean_url(raw.get("source"))
    return {
        "id": pid,
        "label": _text(raw.get("label"), 24),
        "kind": kind if kind in POSTER_KINDS else "official",
        "note": _text(raw.get("note"), 240),
        "source": src_url,
        "source_label": _source_label(src_url, raw.get("source_label")),
        "poster": poster,
        "poster_size": poster_size if poster else None,
        "drawing": drawing,
        "drawing_size": drawing_size if drawing else None,
        "thumb": thumb,
        "cast": cast,
        "pins": pins,
    }


def load_episode(wardrobe_dir: Path, slug: str) -> dict[str, Any] | None:
    """Load and sanitize one episode. Never exposes prompts, models, costs, or local paths."""
    if not valid_slug(slug):
        return None
    ep_dir = wardrobe_dir / slug
    return _load_meta(ep_dir / "episode.json", ep_dir, slug)


def _load_meta(meta_path: Path, ep_dir: Path, slug: str) -> dict[str, Any] | None:
    if not meta_path.is_file():
        return None
    try:
        raw = json.loads(meta_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(raw, dict):
        return None

    film_raw = raw.get("film") if isinstance(raw.get("film"), dict) else {}
    zh = _text(film_raw.get("zh"), 60)
    if not zh:
        return None
    year = film_raw.get("year")
    year_int = year if isinstance(year, int) and 1900 <= year <= 2100 else None

    cover_name, cover_size = _img_info(ep_dir, raw.get("cover"))
    scene_raw = raw.get("scene") if isinstance(raw.get("scene"), dict) else None
    scene = None
    if scene_raw:
        sc_name, sc_size = _img_info(ep_dir, scene_raw.get("image"))
        if sc_name:
            scene = {"image": sc_name, "size": sc_size, "caption": _text(scene_raw.get("caption"), 80)}

    characters, seen = [], set()
    for c in raw.get("characters") or []:
        cleaned = _clean_character(c, ep_dir)
        if cleaned and cleaned["id"] not in seen:
            seen.add(cleaned["id"])
            characters.append(cleaned)
    if not characters:
        return None
    posters: list[dict[str, Any]] = []
    for x in raw.get("posters") or []:
        cleaned = _clean_poster(x, ep_dir, characters)
        if cleaned and not any(p["id"] == cleaned["id"] for p in posters):
            posters.append(cleaned)
        if len(posters) >= MAX_POSTERS:
            break
    posters.sort(key=lambda p: POSTER_KINDS.index(p["kind"]))
    synopsis = [_text(x, PARAGRAPH_LEN) for x in _paragraphs(film_raw.get("synopsis")) if x.strip()][:MAX_PARAGRAPHS]

    valid_tags = set(mag_tags_mod.TAGS)
    mag_tags = [str(t).strip() for t in (raw.get("mag_tags") or []) if str(t).strip() in valid_tags][:6]
    highlights = [_text(h, 80) for h in (raw.get("highlights") or []) if str(h).strip()][:5]
    palette = _clean_palette(raw.get("palette"))
    if not palette:
        for ch in characters:
            for hx in ch["looks"][0]["palette"]:
                if hx not in palette and len(palette) < 5:
                    palette.append(hx)

    return {
        "slug": slug,
        "issue_no": _text(raw.get("issue_no"), 24),
        "published_at": _text(raw.get("published_at"), 32),
        "film": {
            "zh": zh,
            "en": _text(film_raw.get("en"), 100),
            "year": year_int,
            "setting": _text(film_raw.get("setting"), 80),
            "director": _text(film_raw.get("director"), 60),
            "costume_designer": _text(film_raw.get("costume_designer"), 60),
            "subtitle": _text(film_raw.get("subtitle"), 120),
            "synopsis": synopsis,
        },
        "cover": cover_name,
        "cover_size": cover_size if cover_name else None,
        "scene": scene,
        "highlights": highlights,
        "palette": palette,
        "mag_tags": mag_tags,
        "characters": characters,
        "posters": posters,
    }


_INDEX_CACHE: dict[Path, tuple[tuple, list[dict[str, Any]]]] = {}


def _wardrobe_stamp(wardrobe_dir: Path) -> tuple | None:
    try:
        entries = []
        for child in sorted(wardrobe_dir.iterdir(), key=lambda p: p.name):
            if not child.is_dir() or not valid_slug(child.name):
                continue
            meta = child / "episode.json"
            try:
                mst = meta.stat()
                dst = child.stat()
                entries.append((child.name, mst.st_ino, mst.st_mtime_ns, mst.st_size, dst.st_mtime_ns))
            except OSError:
                continue
        return tuple(entries)
    except OSError:
        return None


def list_episodes(wardrobe_dir: Path) -> list[dict[str, Any]]:
    """Return lightweight index metadata for every valid episode, newest first (cached by episode.json & dir mtimes)."""
    if not wardrobe_dir.is_dir():
        return []
    key = wardrobe_dir.resolve()
    stamp = _wardrobe_stamp(wardrobe_dir)
    cached = _INDEX_CACHE.get(key)
    if stamp is not None and cached is not None and cached[0] == stamp:
        return [dict(x) for x in cached[1]]
    loaded: list[dict[str, Any]] = []
    for child in wardrobe_dir.iterdir():
        if not child.is_dir() or not valid_slug(child.name):
            continue
        ep = load_episode(wardrobe_dir, child.name)
        if ep:
            loaded.append(ep)
    loaded.sort(key=lambda e: (e["published_at"], e["issue_no"], e["slug"]), reverse=True)
    out = [_summary(ep) for ep in loaded]
    if stamp is not None:
        if len(_INDEX_CACHE) > 32:
            _INDEX_CACHE.clear()
        _INDEX_CACHE[key] = (stamp, out)
    return [dict(x) for x in out]


def _summary(ep: dict[str, Any]) -> dict[str, Any]:
    """An issue as the catalog and the shelf list it."""
    first = _first_thumb(ep)
    return {
        "slug": ep["slug"],
        "issue_no": ep["issue_no"],
        "published_at": ep["published_at"],
        "film": ep["film"],
        "cover": ep["cover"],
        "cover_size": ep["cover_size"],
        "scene": ep["scene"],
        "palette": ep["palette"],
        "mag_tags": ep["mag_tags"],
        "character_names": [c["name"] for c in ep["characters"]],
        "character_count": len(ep["characters"]),
        "poster_count": sum(p["kind"] != "still" for p in ep["posters"]),   # each has a poster or a drawing
        "still_count": sum(p["kind"] == "still" for p in ep["posters"]),
        "poster_thumb": first.get("thumb"),
        # the same picture in full, for a catalog card wider than the small one is sharp for (app.js srcset);
        # not when the small one was made from a drawing over it
        "poster_full": None if first.get("drawing") else first.get("poster"),
        "poster_size": None if first.get("drawing") else first.get("poster_size"),
        "look_count": sum(len(c["looks"]) for c in ep["characters"]),
        "item_count": sum(len(lk["annotations"]) for c in ep["characters"] for lk in c["looks"]),
    }


def _first_thumb(ep: dict[str, Any]) -> dict[str, Any]:
    """The first picture with a small version: the catalog's card."""
    return next((p for p in ep["posters"] if p["thumb"]), {})


def image_path(wardrobe_dir: Path, slug: str, name: str) -> Path | None:
    if not valid_slug(slug) or not valid_image_name(name):
        return None
    p = (wardrobe_dir / slug / name).resolve()
    root = (wardrobe_dir / slug).resolve()
    if p.parent != root or not p.is_file():
        return None
    return p


def _referenced_images(ep: dict[str, Any]) -> set[str]:
    refs: set[str] = set()
    if ep.get("cover"):
        refs.add(ep["cover"])
    if ep.get("scene") and ep["scene"].get("image"):
        refs.add(ep["scene"]["image"])
    for ch in ep.get("characters") or []:
        if ch.get("portrait"):
            refs.add(ch["portrait"])
        for look in ch.get("looks") or []:
            if look.get("figure"):
                refs.add(look["figure"])
            for a in look.get("annotations") or []:
                if a.get("sticker"):
                    refs.add(a["sticker"])
    for po in ep.get("posters") or []:
        refs.update(n for n in (po.get("poster"), po.get("drawing"), po.get("thumb")) if n)
    return refs


WITHDRAWN = "withdrawn.txt"   # episodes taken down on purpose; deploy/sync.sh removes these, and only these, online


def withdrawn(wardrobe_dir: Path) -> set[str]:
    """Slugs noted in <wardrobe_dir>/withdrawn.txt (one a line)."""
    try:   # hand-edited: a BOM is fine; a damaged file (another encoding) loses only the lines that are not slugs
        lines = (wardrobe_dir / WITHDRAWN).read_text(encoding="utf-8-sig", errors="replace").splitlines()
    except OSError:
        return set()
    return {s.strip() for s in lines if valid_slug(s.strip())}


def _write_withdrawn(wardrobe_dir: Path, slugs: set[str]) -> None:
    path = wardrobe_dir / WITHDRAWN
    if not slugs:
        path.unlink(missing_ok=True)
        return
    tmp = path.with_name(f"{WITHDRAWN}.{os.getpid()}.tmp")
    try:
        tmp.write_text("".join(f"{s}\n" for s in sorted(slugs)), encoding="utf-8")
        tmp.replace(path)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise


def withdraw_episode(wardrobe_dir: Path, slug: str) -> bool:
    """Take an episode down on purpose: the note goes in first, then the imported copy is deleted. The next export
    carries the note, and deploy/sync.sh then removes the episode online too; an episode that merely went missing
    from the export (say it no longer passes the checks) is never removed there. Importing it again lifts the note.
    Like the other offline tools, run one at a time (two at once can lose one of the notes).
    Returns whether there was an imported copy to delete."""
    if not valid_slug(slug):
        raise ValueError(f"期号 {slug!r} 不合规：只能用小写字母、数字、- 和 _")
    if not wardrobe_dir.is_dir():
        # creating it would make the next export take "no wardrobe/ folder" (leave the export alone) for
        # "every episode is gone" and empty the export
        raise ValueError(f"{wardrobe_dir} 不存在：数据目录对吗？（--data-dir）。数据目录没错、只是 wardrobe/ 整个删了的话，"
                         f"先建一个空的 wardrobe/ 再撤下（这样导出时导出包里的期也会跟着删）")
    _write_withdrawn(wardrobe_dir, withdrawn(wardrobe_dir) | {slug})
    ep_dir = wardrobe_dir / slug
    if not ep_dir.is_dir():
        return False
    shutil.rmtree(ep_dir)
    return True


def sync_wardrobe(src_dir: Path, dst_dir: Path) -> tuple[int, int]:
    """Incrementally copy sanitized episodes (episode.json + referenced WebPs) into dist/wardrobe/.

    An episode taken out of `src_dir` (or no longer valid) leaves the export, the last one too; the note of episodes
    withdrawn on purpose (withdraw_episode) goes along as dist/wardrobe/withdrawn.txt. With no `src_dir` at all (a
    wrong --data-dir, another machine) the export is left as it is, as news.sync_news does.

    Returns (episode_count, image_files_copied).
    """
    if not src_dir.is_dir():
        if dst_dir.is_dir() and any(d.is_dir() for d in dst_dir.iterdir()):
            print(f"电影衣橱：{src_dir} 不存在，导出包里的电影衣橱没动（数据目录对吗？）")
        return 0, 0
    valid_slugs = {e["slug"] for e in list_episodes(src_dir)}
    noted = withdrawn(src_dir)
    if dst_dir.is_dir():
        for old in sorted(dst_dir.iterdir()):
            if old.is_dir() and valid_slug(old.name) and old.name not in valid_slugs:
                if old.name in noted:
                    print(f"电影衣橱：{old.name} 已撤下，从导出包里删掉（同步时线上也会删）")
                elif (src_dir / old.name).exists():
                    print(f"电影衣橱：{old.name} 导入的数据通不过检查，先从导出包里拿掉，线上那一期不动；"
                          f"修好重新导入就回来（python -m maglens.wardrobe list 看看）")
                else:
                    print(f"电影衣橱：{old.name} 已经不在数据目录里，从导出包里删掉；"
                          f"线上那一期不会删，真要撤下用 python -m maglens.wardrobe withdraw {old.name}")
                shutil.rmtree(old, ignore_errors=True)
    gone = noted - valid_slugs
    if gone or (dst_dir / WITHDRAWN).exists():
        dst_dir.mkdir(parents=True, exist_ok=True)
        _write_withdrawn(dst_dir, gone)
    if not valid_slugs:
        return 0, 0
    dst_dir.mkdir(parents=True, exist_ok=True)
    copied_imgs = 0
    for slug in sorted(valid_slugs):
        s_dir, d_dir = src_dir / slug, dst_dir / slug
        d_dir.mkdir(parents=True, exist_ok=True)
        ep = load_episode(src_dir, slug)
        if not ep:
            continue
        refs = _referenced_images(ep)
        for img_name in sorted(refs):
            sp, dp = s_dir / img_name, d_dir / img_name
            if not dp.exists() or dp.stat().st_size != sp.stat().st_size:
                tmp = dp.with_suffix(dp.suffix + ".tmp")
                shutil.copy2(sp, tmp)
                tmp.replace(dp)
                copied_imgs += 1
        for f in list(d_dir.iterdir()):
            if f.is_file() and f.name != "episode.json" and f.name not in refs:
                f.unlink(missing_ok=True)
        meta_text = json.dumps(ep, ensure_ascii=False, indent=2)
        meta_path = d_dir / "episode.json"
        try:
            old_meta = meta_path.read_text(encoding="utf-8") if meta_path.is_file() else None
        except (OSError, UnicodeDecodeError):
            old_meta = None
        if old_meta != meta_text:
            tmp_meta = d_dir / "episode.json.tmp"
            tmp_meta.write_text(meta_text, encoding="utf-8")
            tmp_meta.replace(meta_path)
    return len(valid_slugs), copied_imgs


# ------------------------------------------------------------------ offline importer (hand-drawn workspace)

def _encode_webp(src: Path, prefix: str, out_dir: Path, max_edge: int = WEBP_MAX_EDGE) -> str | None:
    if not src.is_file():
        return None
    return _write_webp(_webp_bytes(src, max_edge), prefix, out_dir)


# What a broken picture can make Pillow raise, from opening it to its EXIF (bad tags alone give KeyError, IndexError,
# SyntaxError, struct.error...) to the WebP it becomes. Not TypeError, NameError and the like: those are our bugs.
DECODE_ERRORS = (OSError, ValueError, SyntaxError, struct.error, KeyError, IndexError, ZeroDivisionError, EOFError,
                 Image.DecompressionBombError)


def _webp_bytes(src: Path, max_edge: int = WEBP_MAX_EDGE) -> bytes:
    """The picture as WebP, long edge at most max_edge, turned upright."""
    with Image.open(src) as im:
        im = ImageOps.exif_transpose(im)
        has_alpha = im.mode in ("RGBA", "LA") or (im.mode == "P" and "transparency" in im.info)
        im = im.convert("RGBA" if has_alpha else "RGB")
        w, h = im.size
        long_edge = max(w, h)
        if long_edge > max_edge:
            scale = max_edge / long_edge
            im = im.resize((max(1, round(w * scale)), max(1, round(h * scale))), Image.Resampling.LANCZOS)
        buf = io.BytesIO()
        im.save(buf, "WEBP", quality=WEBP_QUALITY, method=4)
        return buf.getvalue()


def _write_webp(raw: bytes, prefix: str, out_dir: Path) -> str:
    """Write WebP bytes into out_dir under a name made from their content; the name."""
    digest = hashlib.sha1(raw).hexdigest()[:10]
    safe_prefix = re.sub(r"[^a-zA-Z0-9_-]+", "_", prefix).strip("_")[:32] or "img"
    name = f"{safe_prefix}_{digest}.webp"
    dest = out_dir / name
    if not dest.exists() or dest.stat().st_size != len(raw):
        tmp = dest.with_suffix(".webp.tmp")
        tmp.write_bytes(raw)
        tmp.replace(dest)
    return name


def _region_anchor(fig_path: Path, region: str, side: str = "center") -> list[float] | None:
    """Place a pin on a body region of a cut-out figure: the y is a fixed share of the figure's height, the x
    sits inside the widest solid run of pixels on that row (the torso, a leg, a boot), shifted by `side`."""
    y_frac = REGIONS.get(str(region or "").strip().lower())
    if y_frac is None:
        return None
    try:
        with Image.open(fig_path) as im:
            im = ImageOps.exif_transpose(im)
            alpha = im.convert("RGBA").getchannel("A")
    except DECODE_ERRORS:
        return None
    w, h = alpha.size
    row = list(alpha.crop((0, int(h * y_frac), w, int(h * y_frac) + 1)).tobytes())
    best: tuple[int, int] | None = None
    start = None
    for x, v in enumerate(row + [0]):
        if v > 128 and start is None:
            start = x
        elif v <= 128 and start is not None:
            if best is None or x - start > best[1] - best[0]:
                best = (start, x)
            start = None
    lo, hi = best or (0, w)
    x = (lo + (hi - lo) * SIDES.get(str(side or "center").strip().lower(), 0.5)) / max(1, w)
    return _clean_anchor([x, y_frac])


def _in_workspace(root: Path, rel: Any) -> Path | None:
    """A file the yaml names, relative to the workspace, if it is there and inside it."""
    if not isinstance(rel, str) or not rel.strip():
        return None
    path = (root / rel.strip()).resolve()
    return path if path.is_relative_to(root.resolve()) and path.is_file() else None


def _import_posters(raw_posters: Any, project_root: Path, slug: str, characters: list[dict[str, Any]],
                    put_img: Callable[..., str | None], warn: Callable[[str], None]) -> list[dict[str, Any]]:
    """The episode's posters: the poster file (inside the workspace), the drawing film_gen.py made from it
    (out/<slug>/posters/<id>.png, until then the poster is shown alone), a small picture of whichever is the
    drawing if there is one, and pins resolved to (character, look, garment number) of the looks in its cast."""
    root = project_root.resolve()
    out: list[dict[str, Any]] = []
    for n, raw in enumerate(raw_posters or [], 1):
        if not isinstance(raw, dict) or not isinstance(raw.get("id"), str):
            warn(f"第 {n} 张海报：没写 id（或 yaml 把它读成了数字），先跳过")
            continue
        pid = raw["id"].strip().lower()
        if not valid_slug(pid):
            warn(f"海报 {raw['id']}：id 只能用小写字母、数字、- 和 _，先跳过")
            continue
        if any(p["id"] == pid for p in out):
            warn(f"海报 {pid}：和前面的海报重名，先跳过")
            continue
        poster_path = _in_workspace(root, raw.get("file"))
        if raw.get("file") and not poster_path:
            warn(f"海报 {pid}：找不到海报文件 {raw.get('file')}（要放在工作区里）")
        drawing_path = root / "out" / slug / "posters" / f"{pid}.png"
        poster_img = put_img(poster_path, f"poster_{pid}") if poster_path else None
        drawing_img = put_img(drawing_path, f"draw_{pid}")
        if not (poster_img or drawing_img):
            warn(f"海报 {pid}：海报和手绘都没有，先跳过")
            continue
        thumb = put_img(drawing_path if drawing_img else poster_path, f"thumb_{pid}", THUMB_EDGE)

        cast_raw = raw.get("cast") if isinstance(raw.get("cast"), dict) else {}
        cast: list[dict[str, str]] = []
        for cid_raw, lid_raw in cast_raw.items():
            cid, lid = str(cid_raw).strip().lower(), str(lid_raw).strip().lower()
            ch = next((c for c in characters if c["id"] == cid), None)
            if not ch or not any(lk["id"] == lid for lk in ch["looks"]):
                warn(f"海报 {pid}：{cid_raw} 的造型 {lid_raw} 没导入（或没有这套），这个人先不标")
                continue
            cast.append({"character": cid, "look": lid})
        if not cast:
            warn(f"海报 {pid}：cast 里没有一个能用的角色造型，先跳过")
            continue

        pins: list[dict[str, Any]] = []
        for pin in raw.get("pins") or []:
            item = str(pin.get("item") or "").strip() if isinstance(pin, dict) else ""
            # Check every cast member's worn look on this poster first, then fall back to their other looks
            # (so an earlier cast member's unworn look never steals a pin from a later cast member's worn look).
            hit = next(((c["character"], lk["id"], i)
                        for worn in (True, False)
                        for c in cast
                        for ch in characters if ch["id"] == c["character"]
                        for lk in ch["looks"] if (lk["id"] == c["look"]) is worn
                        for i, a in enumerate(lk["annotations"]) if item and a.get("id") == item), None)
            raw_at = pin.get("at") if isinstance(pin, dict) else None
            on_picture = (isinstance(raw_at, (list, tuple)) and len(raw_at) == 2   # off it is a typo: say so
                          and all(isinstance(v, (int, float)) and not isinstance(v, bool) and 0 <= v <= 1 for v in raw_at))
            at = _clean_anchor(raw_at) if on_picture else None
            if not hit or not at:
                warn(f"海报 {pid}：圆点 {item or '?'} " + ("在 cast 的造型里找不到这件单品" if not hit else "的 at 要写 [x, y]（0–1）")
                     + "，先不标")
                continue
            pins.append({"character": hit[0], "look": hit[1], "item": hit[2], "at": at, "zoom": _clean_zoom(pin.get("zoom"))})
        kind = str(raw.get("kind") or "official").strip()
        if kind == "character":   # the old kind: a character poster is now a person card's portrait
            warn(f"海报 {pid}：kind: character 不再用了（角色海报写进人物的 portrait，当人物卡的头像），先当 official")
            kind = "official"
        elif kind not in POSTER_KINDS:
            warn(f"海报 {pid}：kind 只能是 {' / '.join(POSTER_KINDS)}，先当 official")
            kind = "official"
        _check_source(raw.get("source"), f"海报 {pid}", warn)
        out.append({
            "id": pid, "label": str(raw.get("label") or ""), "kind": kind, "note": str(raw.get("note") or ""),
            "source": _clean_url(raw.get("source")), "source_label": str(raw.get("source_label") or ""),
            "poster": poster_img, "drawing": drawing_img, "thumb": thumb, "cast": cast, "pins": pins,
        })
    return out


def _report_left_out(payload: dict[str, Any], loaded: dict[str, Any], warn: Callable[[str], None]) -> None:
    """Name what the episode as readers get it lost against what was imported: past a limit, or failing a check.
    (Its pictures are not kept: an import leaves only the pictures the page can show.)"""
    kept = {c["id"]: {lk["id"]: lk for lk in c["looks"]} for c in loaded["characters"]}
    for c in payload["characters"]:
        if c["id"] not in kept:
            warn(f"{c['id']}：导入后没通过检查，这个角色没放进去")
            continue
        for lk in c["looks"]:
            got = kept[c["id"]].get(lk["id"])
            if not got:
                warn(f"{c['id']}/{lk['id']}：没放进去（每个角色最多 {MAX_LOOKS} 套，或没通过检查）")
            elif len(got["annotations"]) < len(lk["annotations"]):
                warn(f"{c['id']}/{lk['id']}：只放了 {len(got['annotations'])} 件单品"
                     f"（{len(lk['annotations'])} 件里，最多 {MAX_ITEMS} 件）")
    posters = {p["id"]: p for p in loaded["posters"]}
    for p in payload["posters"]:
        if p["id"] not in posters:
            warn(f"海报 {p['id']}：没放进去（最多 {MAX_POSTERS} 张，或没通过检查）")
        elif len(posters[p["id"]]["pins"]) < len(p["pins"]):
            warn(f"海报 {p['id']}：只放了 {len(posters[p['id']]['pins'])} 个圆点（最多 {MAX_PINS} 个）")
    paras = [x for x in payload["film"]["synopsis"] if x.strip()]
    if len(paras) > MAX_PARAGRAPHS or any(len(x.strip()) > PARAGRAPH_LEN for x in paras):
        warn(f"film.synopsis 最多 {MAX_PARAGRAPHS} 段、每段 {PARAGRAPH_LEN} 个字，多出来的没放进去")


def import_episode(source: Path, wardrobe_dir: Path, slug_override: str | None = None,
                   warn: Callable[[str], None] = print) -> dict[str, Any]:
    """Import an episode from a hand-drawn workspace (`episodes/<slug>/episode.yaml`) into `<wardrobe_dir>/<slug>/`.

    Images come from `<workspace>/out/<slug>/stickers/<name>.png` (cut-outs), `.../raw/nano_banana/` (scenes) and
    the poster files the yaml names. A look marked `draft: true`, or with neither a figure nor a garment, is
    skipped. With posters, a missing figure or garment drawing only leaves it without that picture (the posters
    show the clothes); without any, the page shows each look on its figure, so a look with none is skipped and a
    missing garment drawing is reported. Each is reported through `warn`, and so is a garment no poster has a pin
    on, and anything the checks or the limits left out. Only the pictures the page can show are kept.
    """
    import yaml

    src = source.expanduser().resolve()
    yaml_path = src / "episode.yaml" if src.is_dir() else src
    if not yaml_path.is_file():
        raise FileNotFoundError(f"找不到 episode.yaml：{yaml_path}")
    try:
        ep_yaml = yaml.safe_load(yaml_path.read_text(encoding="utf-8"))
    except yaml.YAMLError as e:
        raise ValueError(f"episode.yaml 格式不对：{e}") from None
    if not isinstance(ep_yaml, dict):
        raise ValueError("episode.yaml 格式不对：最外层应该是「键: 值」")

    slug = (slug_override or str(ep_yaml.get("episode_id") or yaml_path.parent.name)).strip().lower()
    if not valid_slug(slug):
        raise ValueError(f"期号只能用小写字母、数字、- 和 _：{slug!r}")
    for key, kind in (("film", dict), ("characters", dict), ("assets", dict), ("highlights", list), ("mag_tags", list),
                      ("posters", list)):
        if ep_yaml.get(key) is not None and not isinstance(ep_yaml[key], kind):
            raise ValueError(f"episode.yaml 里 {key} 应该是{'「键: 值」' if kind is dict else '列表'}")
    if not ep_yaml.get("characters"):
        raise ValueError("episode.yaml 里没有角色（characters）")

    project_root = yaml_path.parent.parent.parent      # <workspace>/episodes/<slug>/episode.yaml
    stickers_dir = project_root / "out" / slug / "stickers"
    raw_dir = project_root / "out" / slug / "raw" / "nano_banana"

    out_dir = wardrobe_dir / slug
    new_parent = not wardrobe_dir.exists()             # a failed first import leaves no empty wardrobe/ behind
    out_dir.mkdir(parents=True, exist_ok=True)
    before = load_episode(wardrobe_dir, slug)          # what readers see now: left alone if this import fails
    existed = {f.name for f in out_dir.iterdir()}      # a failed import takes away only files it made
    kept_imgs: set[str] = set()

    def put_img(path: Path, prefix: str, max_edge: int = WEBP_MAX_EDGE) -> str | None:
        name = _encode_webp(path, prefix, out_dir, max_edge)
        if name:
            kept_imgs.add(name)
        return name

    def put_extra(path: Path, prefix: str, what: str) -> str | None:
        """A picture the page can do without (a portrait): one that cannot be decoded is left out and said, the
        import goes on. Writing it is not caught: a full disk stops the import as for any picture."""
        try:
            raw = _webp_bytes(path, PORTRAIT_EDGE)   # all in memory: nothing written yet, so it can be let go
        except DECODE_ERRORS as e:
            if isinstance(e, PermissionError):
                why = "没有权限读"
            elif isinstance(e, OSError) and e.errno is not None:   # the system's own read failed: the disk or share
                why = f"读文件出错，硬盘或网络盘的问题：{type(e).__name__}"
            else:   # Pillow's own errors carry no errno: the picture itself
                why = f"不是图片或者坏了：{type(e).__name__}"
            warn(f"{what} 读不了（{why}），先不放")
            return None
        name = _write_webp(raw, prefix, out_dir)
        kept_imgs.add(name)
        return name

    def bad_name(name: Any) -> str:
        return f"图的名字 {str(name)!r} 不能用（只能用字母、数字、- 和 _，最长 64 个字）"

    def sticker_png(name: Any) -> Path | None:
        n = str(name or "").strip()
        return stickers_dir / f"{n}.png" if re.fullmatch(r"[a-zA-Z0-9_-]{1,64}", n) else None

    tmp_meta = out_dir / "episode.json.tmp"
    try:
        cover_name = None
        if ep_yaml.get("cover"):
            cover_png = sticker_png(ep_yaml["cover"])
            cover_name = put_img(cover_png, "cover") if cover_png else None
            if not cover_name:
                warn(f"缺封面图：{cover_png}")

        scene_obj = None
        scenes = [s for s in ((ep_yaml.get("assets") or {}).get("scenes") or []) if isinstance(s, dict)]
        hero = str(ep_yaml.get("hero_scene") or "").strip()
        scene = next((s for s in scenes if str(s.get("id")) == hero), None) if hero else (scenes[0] if scenes else None)
        if scene:
            sc_id = str(scene.get("id") or "scene")
            sc_img = put_img(raw_dir / f"scene_{sc_id}.png", f"scene_{sc_id}")
            if sc_img:
                scene_obj = {"image": sc_img, "caption": str(scene.get("caption") or "").strip()}
            else:
                warn(f"缺场景图：{raw_dir / f'scene_{sc_id}.png'}")

        characters_out: list[dict[str, Any]] = []
        raw_posters = ep_yaml.get("posters") if isinstance(ep_yaml.get("posters"), list) else []
        poster_ids = {str(p["id"]).strip().lower() for p in raw_posters if isinstance(p, dict) and p.get("id") is not None}
        missing_figs: list[tuple[str, str, str]] = []           # (character, look, what is wrong)
        missing_sts: list[tuple[str, str, str, str, bool]] = []  # (character, look, garment, what is wrong, a bad name)
        for cid_raw, cdata in ep_yaml["characters"].items():
            if not isinstance(cid_raw, str):   # 007: or yes: read as a number / true by yaml
                warn(f"{cid_raw}：yaml 把这个角色名读成了数字或是非，照原样加上引号再导入，这个角色先跳过")
                continue
            cid = cid_raw.strip().lower()
            if not valid_slug(cid):
                warn(f"{cid_raw}：角色名只能用小写字母、数字、- 和 _，这个角色先跳过")
                continue
            if any(c["id"] == cid for c in characters_out):
                warn(f"{cid_raw}：和前面的角色重名（不分大小写），先跳过")
                continue
            if not isinstance(cdata, dict) or not str(cdata.get("name") or "").strip():
                warn(f"{cid}：没写 name，这个角色先跳过")
                continue
            if not isinstance(cdata.get("looks"), list):
                warn(f"{cid}：looks 应该是一个列表，这个角色先跳过")
                continue
            looks_out: list[dict[str, Any]] = []
            for n, look in enumerate(cdata["looks"], 1):
                if not isinstance(look, dict):
                    continue
                if look.get("id") is not None and not isinstance(look["id"], str):
                    warn(f"{cid} 的第 {n} 套造型：yaml 把 id 读成了数字或是非，照原样加上引号再导入，先跳过")
                    continue
                lid_raw = str(look.get("id") or "").strip()
                lid = lid_raw.lower()
                if not valid_slug(lid):
                    warn(f"{cid} 的第 {n} 套造型：id 只能用小写字母、数字、- 和 _，先跳过")
                    continue
                if any(lk["id"] == lid for lk in looks_out):
                    warn(f"{cid}/{lid_raw}：和前面的造型重名（不分大小写），先跳过")
                    continue
                if look.get("draft"):
                    warn(f"{cid}/{lid}：草稿，这次不导入")
                    continue
                # A figure of its own is optional: the posters show the look (poster_only: it never gets one).
                poster_only = bool(look.get("poster_only"))
                fig_name = None if poster_only else str(look.get("figure") or f"figure_{cid_raw.strip()}_{lid_raw}")
                fig_png = sticker_png(fig_name) if fig_name else None
                fig_img = put_img(fig_png, f"fig_{cid}_{lid}") if fig_png else None
                if not fig_img and not any(isinstance(a, dict) and str(a.get("title") or "").strip()
                                           for a in look.get("annotations") or []):
                    warn(f"{cid}/{lid}：没有人物图，也没有单品，这套造型先跳过")
                    continue
                if fig_name and not fig_img:
                    missing_figs.append((cid, lid, f"缺人物图 {fig_png}" if fig_png else bad_name(fig_name)))
                anns_out: list[dict[str, Any]] = []
                for n_ann, ann in enumerate(look.get("annotations") or [], 1):
                    if not isinstance(ann, dict):
                        continue
                    # The page leaves out an item without a title, so leave it out here too: the pins count
                    # the items in this list, and one more here would point them at the wrong garment.
                    title = str(ann.get("title") or "").strip()
                    if not title:
                        named = str(ann.get("id") or ann.get("sticker") or "").strip()   # as the pins name it
                        warn(f"{cid}/{lid}：第 {n_ann} 件单品" + (f"（{named}）" if named else "") + "没写 title，先跳过")
                        continue
                    st_img = None
                    if ann.get("sticker"):   # a drawing of the garment, if one was made (posters show it anyway)
                        st_png = sticker_png(ann["sticker"])
                        st_img = put_img(st_png, f"st_{ann['sticker']}") if st_png and st_png.is_file() else None
                        if not st_img:
                            missing_sts.append((cid, lid, title,
                                                f"缺单品图 {st_png}" if st_png else bad_name(ann["sticker"]), not st_png))
                    _check_source(ann.get("source"), f"{cid}/{lid}：「{title}」", warn)
                    anchor = ann.get("anchor")
                    if anchor is None and ann.get("region") and fig_png:
                        anchor = _region_anchor(fig_png, ann["region"], ann.get("side", "center"))
                    anns_out.append({
                        "id": str(ann.get("id") or ann.get("sticker") or ""),
                        "title": title,
                        "tier": ann.get("tier", "confirmed"),
                        "anchor": anchor,
                        "note": ann.get("note", ""),
                        "source": _clean_url(ann.get("source")),
                        "source_label": ann.get("source_label", ""),
                        "sticker": st_img,
                    })
                looks_out.append({
                    "id": lid,
                    "label": look.get("label", ""),
                    "when": look.get("when", ""),
                    "timecode": look.get("timecode", ""),
                    "vibe": look.get("vibe", ""),
                    "formula": look.get("formula", ""),
                    "palette": look.get("palette", []),
                    "figure": fig_img,
                    "poster_only": poster_only,
                    "annotations": anns_out,
                    "story_note": look.get("story_note"),
                    "how_to_wear": look.get("how_to_wear", {}),
                })
            face = None
            portrait = cdata.get("portrait")
            if portrait:   # the person card's picture: a file in the workspace (a character poster)
                face_path = _in_workspace(project_root, portrait)
                if face_path is None and str(portrait).strip().lower() in poster_ids:   # the old form: a poster id
                    warn(f"{cid}：portrait 现在写工作区里的图片路径（比如 assets/<期号>/posters/x.jpg），"
                         f"不再写海报 id {portrait}，人物卡先不放头像")
                elif face_path is None:
                    warn(f"{cid}：找不到人物卡的头像 {portrait}（要放在工作区里），先不放")
                else:
                    face = put_extra(face_path, f"face_{cid}", f"{cid}：人物卡的头像 {portrait}")
            if looks_out:
                characters_out.append({
                    "id": cid, "name": cdata.get("name", ""), "zh_role": cdata.get("zh_role", ""),
                    "actor": cdata.get("actor", ""), "intro": cdata.get("intro", ""),
                    "style_line": cdata.get("style_line", ""), "portrait": face, "looks": looks_out,
                })
            else:
                warn(f"{cid}：没有可导入的造型，这个角色先不出现")

        posters_out = _import_posters(ep_yaml.get("posters"), project_root, slug, characters_out, put_img, warn)
        posters_out.sort(key=lambda p: POSTER_KINDS.index(p["kind"]))
        if posters_out:
            # The posters show the clothes: a missing drawing is only worth a word (a misspelt name, say).
            for cid, lid, why in missing_figs:
                warn(f"{cid}/{lid}：{why}，先只在海报上出现（只在海报上的造型写 poster_only: true）")
            for cid, lid, title, why, bad in missing_sts:
                if bad:
                    warn(f"{cid}/{lid}：「{title}」{why}")
        else:
            # No poster: the page shows each look on its figure, so a look without one cannot be seen.
            what = {(cid, lid): why for cid, lid, why in missing_figs}
            gone = [(c["id"], lk["id"]) for c in characters_out for lk in c["looks"] if not lk["figure"]]
            for cid, lid in gone:
                warn(f"{cid}/{lid}：{what.get((cid, lid), '没有人物图，这一期也没有海报')}，这套造型先跳过")
            for c in characters_out:
                c["looks"] = [lk for lk in c["looks"] if (c["id"], lk["id"]) not in gone]
            for c in [c for c in characters_out if not c["looks"]]:
                warn(f"{c['id']}：没有可导入的造型，这个角色先不出现")
            characters_out = [c for c in characters_out if c["looks"]]
            for cid, lid, title, why, _ in missing_sts:
                if (cid, lid) not in gone:
                    warn(f"{cid}/{lid}：「{title}」{why}")
        if posters_out:   # the page shows garments through the pins on posters: one with no pin is not seen
            pinned = {(p["character"], p["look"], p["item"]) for b in posters_out for p in b["pins"]}
            for c in characters_out:
                for lk in c["looks"]:
                    left = [a["title"] for i, a in enumerate(lk["annotations"]) if (c["id"], lk["id"], i) not in pinned]
                    if left and len(left) == len(lk["annotations"]):
                        warn(f"{c['id']}/{lk['id']}：这套造型没在任何海报上标出来，网站上看不到")
                    elif left:
                        warn(f"{c['id']}/{lk['id']}：{len(left)} 件单品没在海报上标出来（{'、'.join(left)}），网站上看不到")

        film = ep_yaml.get("film") or {}
        if film.get("synopsis") is not None and not isinstance(film["synopsis"], (str, list)):
            warn("film.synopsis 要写成几段话（列表），这次先不放")
        for n, x in enumerate(film.get("synopsis") if isinstance(film.get("synopsis"), list) else [], 1):
            if not isinstance(x, str):
                warn(f"film.synopsis 第 {n} 段 yaml 没读成文字（带冒号的话加上引号），这段先不放")
        payload = {
            "slug": slug,
            "issue_no": str(ep_yaml.get("issue_no") or ""),
            "published_at": str(ep_yaml.get("published_at") or datetime.now(timezone.utc).strftime("%Y-%m-%d")),
            "film": {k: film.get(k, "") for k in ("zh", "en", "setting", "director", "costume_designer", "subtitle")}
            | {"year": film.get("year"), "synopsis": _paragraphs(film.get("synopsis"))},
            "cover": cover_name,
            "scene": scene_obj,
            "highlights": ep_yaml.get("highlights") or [],
            "mag_tags": ep_yaml.get("mag_tags") or [],
            "characters": characters_out,
            "posters": posters_out,
        }
        for key in ("highlights", "mag_tags"):
            if not payload[key]:
                warn(f"episode.yaml 没写 {key}")

        # Check the new episode as readers would get it before it replaces the old one.
        tmp_meta.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        loaded = _load_meta(tmp_meta, out_dir, slug)
        if loaded:
            _report_left_out(payload, loaded, warn)
        if not loaded:
            why = "没有中文片名" if not _text(payload["film"].get("zh"), 60) else "没有一套能用的造型"
            raise ValueError(f"导入失败（{why}）：{slug}" + ("，之前导入的那一份没动" if before else ""))
    except BaseException:
        # Nothing of this import stays: the pictures it added go (the new ones sit beside the old ones until
        # here, their names carry their content's hash so none was overwritten), the folder is left as it was.
        # A step of this that fails is passed over, so that the error reported is the one that stopped the import.
        with contextlib.suppress(OSError):
            tmp_meta.unlink(missing_ok=True)
        for f in [out_dir / n for n in kept_imgs - existed] + list(out_dir.glob("*.tmp")):
            with contextlib.suppress(OSError):
                f.unlink(missing_ok=True)
        for d in ([out_dir] if not before else []) + ([wardrobe_dir] if new_parent else []):
            with contextlib.suppress(OSError):
                d.rmdir()   # only if nothing else is in it
        raise
    tmp_meta.replace(out_dir / "episode.json")
    if slug in (gone := withdrawn(wardrobe_dir)):
        _write_withdrawn(wardrobe_dir, gone - {slug})   # back on: no longer to be removed online

    shown = _referenced_images(loaded)   # a picture copied for a look that was dropped after all goes too
    for old in list(out_dir.iterdir()):
        if old.is_file() and old.name != "episode.json" and old.name not in shown:
            old.unlink(missing_ok=True)
    return loaded


def main(argv=None):
    ap = argparse.ArgumentParser(description="电影衣橱（离线导入到 MagLens 数据目录）")
    ap.add_argument("--data-dir", help="MagLens 数据目录（默认读 config.toml）")
    sub = ap.add_subparsers(dest="cmd", required=True)
    p_imp = sub.add_parser("import", help="导入一期电影衣橱（目录或 episode.yaml）")
    p_imp.add_argument("source", type=Path)
    p_imp.add_argument("--slug", help="覆盖期号 slug")
    sub.add_parser("list", help="列出已导入的电影衣橱专题")
    p_wd = sub.add_parser("withdraw", help="撤下一期：删掉导入的数据，下次导出、同步时线上也删掉")
    p_wd.add_argument("slug")
    a = ap.parse_args(argv)

    cfg = load_config(data_dir=a.data_dir)
    w_dir = cfg.data_dir / "wardrobe"
    if a.cmd == "import":
        try:
            ep = import_episode(a.source, w_dir, slug_override=a.slug, warn=lambda m: print(f"  ! {m}"))
        except (OSError, ValueError, Image.DecompressionBombError) as e:
            raise SystemExit(str(e))
        looks = sum(len(c["looks"]) for c in ep["characters"])
        imgs = len(_referenced_images(ep))
        print(f"已导入电影衣橱：{ep['slug']} · 《{ep['film']['zh']}》（{len(ep['characters'])} 位角色，"
              f"{looks} 套造型，{imgs} 张 WebP）→ {w_dir / ep['slug']}")
    elif a.cmd == "withdraw":
        try:
            had = withdraw_episode(w_dir, a.slug)
        except (OSError, ValueError) as e:
            raise SystemExit(str(e))
        print(f"已撤下电影衣橱：{a.slug}{'' if had else '（本机本来就没有导入的数据）'}。"
              "导出、同步以后线上也会删掉；要放回来，重新导入就行。")
    else:
        eps = list_episodes(w_dir)
        if not eps:
            print("还没有导入电影衣橱专题。")
        for ep in eps:
            print(f"{ep['slug']:16s} {ep['issue_no']:8s} 《{ep['film']['zh']}》 "
                  f"({ep['character_count']} 角色 · {ep['look_count']} 套 · {ep['item_count']} 件单品)")


if __name__ == "__main__":
    main()
