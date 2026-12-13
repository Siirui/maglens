"""Scan a directory for magazine PDFs."""
from __future__ import annotations

import hashlib
import re
from pathlib import Path

import pymupdf

from . import render
from .store import Store


def file_id(path: Path) -> str:
    """Stable id from size + head/tail bytes (fast even for 200MB PDFs, survives renames)."""
    h = hashlib.sha1()
    size = path.stat().st_size
    h.update(str(size).encode())
    with path.open("rb") as f:
        h.update(f.read(1 << 20))
        if size > 2 << 20:
            f.seek(-(1 << 20), 2)
            h.update(f.read())
    return h.hexdigest()[:12]


def guess_series(title: str) -> str:
    """'POPEYE 2026年1月号' -> 'popeye', '2nd 2026.11' -> '2nd', '&Premium 2027.01' -> '&premium'."""
    m = re.match(r"\s*(\d+(?:st|nd|rd|th))(?![A-Za-z])", title, re.I)  # names that start with a number
    if m:
        return m.group(1).lower()
    m = re.match(
        r"\s*([A-Za-z&][A-Za-z&'. -]*?)"
        r"(?:[\s_]+(?:(?:No|vol)\.?\s*\d|第)|[\s_\-]*(?:\d|[^\x00-\x7f]|[（(]|$))",
        title, re.I,
    )
    if m and m.group(1).strip():
        return m.group(1).strip().lower()
    return re.split(r"[\s_\-\d（(]", title.strip(), maxsplit=1)[0].lower() or title.lower()


def issue_key(title: str) -> tuple[int, int, int]:
    """'popeye2026.11' / 'POPEYE 2026.08' / '2026年 06月号' -> (2026, 11, 0); 'BRUTUS No.1061' -> (0, 0, 1061).
    Neither (specials) -> (0, 0, 0). Sorting descending puts the newest issue first. Keep in step with
    issueKey/issueNo in web/app.js."""
    m = re.search(r"(20\d\d)(?:年\s*|[-._/\s])?(0?[1-9]|1[0-2])(?!\d)", title)
    if m:
        return int(m.group(1)), int(m.group(2)), 0
    n = re.search(r"(?<![A-Za-z])No\.?\s*(\d+)", title, re.I)
    return 0, 0, int(n.group(1)) if n else 0


def newest_first(mags: list[dict]) -> list[dict]:
    """Newest issue first, the one order everyone uses (the trial account's issue, shelf placeholders)."""
    by_title = sorted(mags, key=lambda m: m["title"])          # ties: title A→Z, like byIssue in web/app.js
    return sorted(by_title, key=lambda m: issue_key(m["title"]), reverse=True)  # stable


IMAGE_EXT = {".jpg", ".jpeg", ".png"}


def _nat_key(p: Path):
    return [int(s) if s.isdigit() else s for s in re.split(r"(\d+)", p.name.lower())]


def convert_image_folders(directory: Path, out_dir: Path) -> list[Path]:
    """Turn folders of page images (e.g. a scanned issue as IMG_0001.JPG...) into PDFs in out_dir.

    The source folder is left untouched; images are embedded without re-encoding.
    """
    made = []
    if not directory.exists():
        return made
    for d in sorted(p for p in directory.iterdir() if p.is_dir() and not p.name.startswith(".")):
        imgs = sorted((f for f in d.iterdir() if f.suffix.lower() in IMAGE_EXT and not f.name.startswith(".")),
                      key=_nat_key)
        if len(imgs) < 4:
            continue
        out = out_dir / f"{d.name}.pdf"
        if out.exists() and out.stat().st_mtime >= max(f.stat().st_mtime for f in imgs):
            continue
        out_dir.mkdir(parents=True, exist_ok=True)
        tmp = out.with_suffix(".pdf.tmp")  # does not end in .pdf, so an interrupted run is never scanned
        try:
            with pymupdf.open() as doc:
                for f in imgs:
                    with pymupdf.open(f) as im:
                        rect = im[0].rect
                    page = doc.new_page(width=rect.width, height=rect.height)
                    page.insert_image(page.rect, filename=str(f))
                doc.save(tmp, garbage=3, deflate=True)
            tmp.replace(out)
            made.append(out)
        except Exception as e:
            tmp.unlink(missing_ok=True)
            print(f"[library] image folder {d} failed: {e}")
    return made


def scan_all(cfg, store: Store) -> list[dict]:
    """Scan the library dir plus PDFs converted from image folders."""
    converted = cfg.data_dir / "converted"
    try:
        convert_image_folders(cfg.library_dir, converted)
    except Exception as e:
        print(f"[library] image folder conversion failed: {e}")
    scan(converted, store)
    return scan(cfg.library_dir, store)


def scan(directory: Path, store: Store) -> list[dict]:
    if directory.exists():
        by_path = {m["path"]: m["mtime"] for m in store.magazines() if m.get("path")}
        for p in sorted(directory.rglob("*.pdf")):
            if p.name.startswith("."):
                continue
            try:
                sp = str(p)
                mtime = p.stat().st_mtime
                if sp in by_path and by_path[sp] == mtime:
                    continue  # unchanged PDF at same path: skip 2 MB head/tail read
                mid = file_id(p)
                known = store.magazine(mid)
                if known and known["path"] == sp:
                    continue
                n = render.page_count(p)
                w, h = render.page_size(p, 0)
                store.upsert_magazine({
                    "id": mid, "path": sp, "title": p.stem, "series": guess_series(p.stem),
                    "pages": n, "aspect": round(w / h, 4), "mtime": mtime,
                })
            except Exception as e:  # corrupt/encrypted PDFs shouldn't kill the scan
                print(f"[library] skip {p}: {e}")
    return store.magazines()
