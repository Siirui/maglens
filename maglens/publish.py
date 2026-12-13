"""Build a deployable data directory: pre-rendered WebP pages + a slim DB, no PDFs.

    python -m maglens.publish --out dist            # every magazine whose translation is finished
    python -m maglens.publish --out dist --only 2026.11

Layout of the output (point the server's --data-dir at it):

    dist/maglens.sqlite3                 magazines (path=""), finished pages, glossary — no costs
    dist/pages/<mag_id>/<page>_<w>.webp  w = 360 / 1600 / 2400
    dist/auth.json                       accounts (kept across publishes; manage with maglens.users)

Re-running is incremental: images that already exist are skipped and the DB is rebuilt.
"""
from __future__ import annotations

import argparse
import io
import json
import os
import sqlite3
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from PIL import Image

from . import boxfix, library, news, render, spreads, wardrobe
from .config import load_config
from .server import WIDTHS
from .store import SCHEMA, Store, available

WEBP_QUALITY = {360: 70, 1600: 80, 2400: 82}


def render_webp(pdf: Path, n: int, w: int, out: Path):
    if out.exists():
        return False
    png = render.render_png(pdf, n, w)
    im = Image.open(io.BytesIO(png)).convert("RGB")
    fd, tmp = tempfile.mkstemp(prefix=out.name + ".", suffix=".tmp", dir=out.parent)
    os.close(fd)
    try:
        im.save(tmp, "WEBP", quality=WEBP_QUALITY[w], method=4)
        os.chmod(tmp, 0o644)
        os.replace(tmp, out)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise
    return True


def render_page_webps(pdf: Path, n: int, out_dir: Path) -> int:
    """Render all missing widths for one page from a single MuPDF RGB rasterization (3-5x faster)."""
    missing = [(w, out_dir / f"{n:04d}_{w}.webp") for w in WIDTHS if not (out_dir / f"{n:04d}_{w}.webp").exists()]
    if not missing:
        return 0
    max_w = max(w for w, _ in missing)
    pw, ph, samples = render.render_rgb(pdf, n, max_w)
    base = Image.frombytes("RGB", (pw, ph), samples)
    made = 0
    for w, out in sorted(missing, reverse=True):
        if w == max_w:
            im = base
        else:
            scale = w / float(max(pw, ph))
            im = base.resize((max(1, round(pw * scale)), max(1, round(ph * scale))), Image.Resampling.LANCZOS)
        fd, tmp = tempfile.mkstemp(prefix=out.name + ".", suffix=".tmp", dir=out.parent)
        os.close(fd)
        try:
            im.save(tmp, "WEBP", quality=WEBP_QUALITY[w], method=4)
            os.chmod(tmp, 0o644)
            os.replace(tmp, out)
        except BaseException:
            Path(tmp).unlink(missing_ok=True)
            raise
        made += 1
    return made


def rendered(d: Path, pages: int) -> bool:
    """Every page image of an issue is in `d` (a run can be interrupted halfway)."""
    return all((d / f"{n:04d}_{w}.webp").exists() for n in range(pages) for w in WIDTHS)


def build_db(src: Store, mags: list[dict], dest: Path, catalog: list[dict] = ()):
    """`catalog`: issues not exported (not translated, or not rendered yet). Only their names go in, so the
    shelf can list them as "即将上线"."""
    dest.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=dest.name + ".", suffix=".tmp", dir=dest.parent)
    os.close(fd)
    tmp = Path(tmp_name)
    db = sqlite3.connect(tmp)
    try:
        db.executescript(SCHEMA)
        for m in mags:
            db.execute("INSERT INTO magazines (id,path,title,series,pages,aspect,mtime) VALUES (?,?,?,?,?,?,?)",
                       (m["id"], "", m["title"].strip(), m["series"], m["pages"], m["aspect"], m["mtime"]))
            for row in src.all_pages(m["id"]):
                data = row["data"] or {}
                meta = dict(data.get("meta") or {})
                for k in ("usage", "bbox_model", "boxfix", boxfix.TALL, "blocks_cut", "reflow", "engine", "seconds"):
                    meta.pop(k, None)
                data = {**data, "meta": meta}
                data.pop("new_terms", None)
                db.execute("INSERT INTO pages (mag_id,page,status,data,error,cost,model,prompt_ver,updated) "
                           "VALUES (?,?,?,?,?,?,?,?,?)",
                           (m["id"], row["page"], "done", json.dumps(data, ensure_ascii=False), None, 0, "",
                            row["prompt_ver"], row["updated"]))
            for p, s in src.page_statuses(m["id"]).items():
                if s == "error":
                    db.execute("INSERT INTO pages (mag_id,page,status,error,cost,updated) VALUES (?,?,?,?,0,?)",
                               (m["id"], p, "error", "no translation", 0))
            sp = src.spreads(m["id"])
            if sp:
                db.execute("INSERT INTO spreads (mag_id,data) VALUES (?,?)", (m["id"], json.dumps(sp)))
        tagged = src.issue_tags()  # the shelf's theme line and tags (maglens.tags), for the issues that go online
        untagged = [m["title"].strip() for m in mags if m["id"] not in tagged]
        if untagged:
            print(f"提醒：{len(untagged)} 期还没有主题和标签（书架上只显示期号）：{'、'.join(untagged[:5])}"
                  + ("……" if len(untagged) > 5 else "") + "。运行 python -m maglens.cli_runner --tags 补上")
        for m in mags:
            if m["id"] in tagged:
                t = tagged[m["id"]]
                db.execute("INSERT INTO issue_tags (mag_id,theme,tags,source,version,updated) VALUES (?,?,?,?,?,?)",
                           (m["id"], t["theme"], json.dumps(t["tags"], ensure_ascii=False), t["source"], t["version"], 0))
        for m in catalog:
            db.execute("INSERT OR REPLACE INTO catalog (id,title,series,pages) VALUES (?,?,?,?)",
                       (m["id"], m["title"].strip(), m["series"], m["pages"]))
        for series in sorted({m["series"] for m in mags}):
            for t in src.glossary(series):
                db.execute("INSERT OR REPLACE INTO glossary VALUES (?,?,?,?,?,?)",
                           (series, t["ja"], t["zh"], t["kind"], t["locked"], 0))
        db.commit()
    except BaseException:
        db.close()
        tmp.unlink(missing_ok=True)
        raise
    db.close()
    os.chmod(tmp, 0o644)
    tmp.replace(dest)


def main(argv=None):
    ap = argparse.ArgumentParser(description="导出可部署的数据目录（预渲染页面 + 精简数据库，不含 PDF）")
    ap.add_argument("--out", required=True)
    ap.add_argument("--dir", help="杂志目录（默认读 config.toml）")
    ap.add_argument("--data-dir", help="源数据目录（默认读 config.toml）")
    ap.add_argument("--only", nargs="*", help="只导出标题包含这些字样的杂志")
    ap.add_argument("--include-unfinished", action="store_true", help="没翻完的杂志也导出")
    ap.add_argument("--workers", type=int, default=4)
    a = ap.parse_args(argv)

    cfg = load_config(library_dir=a.dir, data_dir=a.data_dir)
    # Never flip in-flight cli_runner pages to 'error' while exporting finished issues.
    src = Store(cfg.db_path, recover=False)
    everything = library.scan_all(cfg, src)
    # The deploy database is rebuilt whole every time: it holds every finished issue (plus, with
    # --include-unfinished, the unfinished ones being rendered now) and names the rest in `catalog`.
    # --only just limits which issues get their page images rendered this run, so syncing one new issue
    # never drops the others; those must already be fully rendered here, checked before rendering anything.
    keep = (lambda m: True) if a.include_unfinished else available
    mags = [m for m in everything if keep(m)]
    if a.only:
        mags = [m for m in mags if any(s.lower() in m["title"].lower() for s in a.only)]
        if not mags:
            print(f"提示：--only {' '.join(a.only)!r} 没有匹配任何已完成杂志，本次不渲染新页面图。")
    now = {m["id"] for m in mags}
    ship = [m for m in everything if m["id"] in now or (a.only and available(m))]
    shipped = {m["id"] for m in ship}
    names = [m for m in everything if m["id"] not in shipped]
    out = Path(a.out).expanduser()
    if a.only:
        missing = [m["title"].strip() for m in ship
                   if m["id"] not in now and not rendered(out / "pages" / m["id"], m["pages"])]
        if missing:
            raise SystemExit(f"{out} 里这些已翻完的期页面图不全：{'、'.join(missing)}。"
                             "先跑一次不带 --only 的完整导出（deploy/sync.sh 不加关键字），免得它们在线上变成「即将上线」。")
    if names:
        print("跳过未完成（只导出名字）：" + "、".join(m["title"].strip() for m in names))

    (out / "pages").mkdir(parents=True, exist_ok=True)
    for m in mags:
        pdf, d = Path(m["path"]), out / "pages" / m["id"]
        d.mkdir(exist_ok=True)
        t0 = time.time()
        with ThreadPoolExecutor(a.workers) as pool:  # render_rgb serialises MuPDF; Pillow resize+WebP runs in parallel
            made = sum(pool.map(lambda n: render_page_webps(pdf, n, d), range(m["pages"])))
        size = sum(f.stat().st_size for f in d.iterdir()) / 1e6
        print(f"{m['title'].strip()}: {m['pages']} 页，新渲染 {made} 张，{size:.0f} MB，{time.time() - t0:.0f}s")
    # Pages translated since the last time get their text boxes corrected (only where the helper has been
    # built: see maglens.boxfix). It is a nicety: whatever goes wrong there, the export goes on.
    try:
        boxfix.run(cfg.data_dir, src, ship, out / "pages", build=False, say=lambda line: print("文字框 · " + line))
    except Exception as e:  # noqa: BLE001
        print(f"文字框这次没校正（不影响导出）：{type(e).__name__}: {e}")
    # Which pages are one picture across both: looked for once per issue, in the images just made (and
    # in the page numbers among the text boxfix has just read).
    try:
        if spreads.run(src, ship, out / "pages", say=lambda line: print("跨页 · " + line), data_dir=cfg.data_dir) is None:
            print("跨页这次没找（本机没装 numpy，不影响导出）")
    except Exception as e:  # noqa: BLE001
        print(f"跨页这次没找（不影响导出）：{type(e).__name__}: {e}")
    build_db(src, ship, out / "maglens.sqlite3", names)
    news_count, news_imgs = news.sync_news(cfg.data_dir / "news", out / "news")
    w_count, w_imgs = wardrobe.sync_wardrobe(cfg.data_dir / "wardrobe", out / "wardrobe")
    total = sum(f.stat().st_size for f in (out / "pages").rglob("*.webp")) / 1e9
    extras = []
    if news_count:
        extras.append(f"日潮速报 {news_count} 期（新同步 {news_imgs} 张图）")
    if w_count:
        extras.append(f"电影衣橱 {w_count} 期（新同步 {w_imgs} 张图）")
    extra = ("，" + "，".join(extras)) if extras else ""
    print(f"完成：可读 {len(ship)} 本（这次渲染 {len(mags)} 本），只有名字 {len(names)} 本{extra} → {out}（页面图共 {total:.2f} GB）")


if __name__ == "__main__":
    main()
