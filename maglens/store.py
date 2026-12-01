"""SQLite persistence: magazines, per-page results, glossary, batches."""
from __future__ import annotations

import json
import sqlite3
import threading
import time
from pathlib import Path

SCHEMA = """
CREATE TABLE IF NOT EXISTS magazines (
  id TEXT PRIMARY KEY, path TEXT, title TEXT, series TEXT,
  pages INTEGER, aspect REAL, mtime REAL
);
CREATE TABLE IF NOT EXISTS pages (
  mag_id TEXT, page INTEGER, status TEXT, data TEXT, error TEXT,
  cost REAL DEFAULT 0, model TEXT, prompt_ver TEXT, updated REAL,
  PRIMARY KEY (mag_id, page)
);
CREATE TABLE IF NOT EXISTS glossary (
  series TEXT, ja TEXT, zh TEXT, kind TEXT, locked INTEGER DEFAULT 0, updated REAL,
  PRIMARY KEY (series, ja)
);
CREATE TABLE IF NOT EXISTS batches (
  id TEXT PRIMARY KEY, mag_id TEXT, status TEXT, created REAL, pages TEXT
);
-- Published deployments only: issues that exist but aren't exported yet (no pages, no images), so the
-- shelf can still show every magazine and how many issues it has.
CREATE TABLE IF NOT EXISTS catalog (
  id TEXT PRIMARY KEY, title TEXT, series TEXT, pages INTEGER
);
-- Which neighbouring pages of an issue are one picture printed across both (maglens.spreads).
CREATE TABLE IF NOT EXISTS spreads (
  mag_id TEXT PRIMARY KEY, data TEXT
);
-- What an issue is about, for the shelf (maglens.tags): a theme line and tags (a JSON list) from a fixed list.
-- source: "model" (cli_runner --tags) or "hand" (never asked again); version: maglens.tags.VERSION.
CREATE TABLE IF NOT EXISTS issue_tags (
  mag_id TEXT PRIMARY KEY, theme TEXT, tags TEXT, source TEXT, version INTEGER, updated REAL
);
"""



def available(m: dict) -> bool:
    """Every page has a final result (translated, or failed for good): readers may open it."""
    return m["done"] + m.get("errors", 0) >= m["pages"]


class Store:
    def __init__(self, path: Path, pages_dir: Path | None = None, recover: bool = True):
        """`recover=False`: for a tool that runs beside whatever is translating (pages in "running" are
        somebody's work in progress, not the leftovers of a crash)."""
        self.pages_dir = pages_dir  # pre-rendered page images (published deployments have no PDFs)
        self._lock = threading.RLock()
        self._db = sqlite3.connect(str(path), check_same_thread=False, timeout=30)
        self._db.row_factory = sqlite3.Row
        self._db.executescript(SCHEMA)
        if recover:
            # A crashed run may leave pages stuck in "running".
            self._db.execute("UPDATE pages SET status='error', error='interrupted' "
                             "WHERE status IN ('running','queued')")
        self._db.commit()

    def _q(self, sql: str, args=(), one=False, commit=False):
        with self._lock:
            cur = self._db.execute(sql, args)
            if commit:
                self._db.commit()
            rows = cur.fetchall()
        rows = [dict(r) for r in rows]
        return (rows[0] if rows else None) if one else rows

    # magazines -----------------------------------------------------------
    def upsert_magazine(self, m: dict):
        self._q("INSERT INTO magazines (id,path,title,series,pages,aspect,mtime) VALUES "
                "(:id,:path,:title,:series,:pages,:aspect,:mtime) ON CONFLICT(id) DO UPDATE SET "
                "path=excluded.path, title=excluded.title, mtime=excluded.mtime", m, commit=True)

    def set_series(self, mag_id: str, series: str):
        self._q("UPDATE magazines SET series=? WHERE id=?", (series, mag_id), commit=True)

    def magazines(self) -> list[dict]:
        rows = self._q("SELECT m.*, (SELECT COUNT(*) FROM pages p WHERE p.mag_id=m.id AND "
                       "p.status='done') AS done, (SELECT COUNT(*) FROM pages p WHERE p.mag_id=m.id "
                       "AND p.status='error') AS errors, (SELECT COALESCE(SUM(cost),0) FROM pages p "
                       "WHERE p.mag_id=m.id) AS cost FROM magazines m ORDER BY title")
        return [r for r in rows if (r["path"] and Path(r["path"]).exists())
                or (self.pages_dir and (self.pages_dir / r["id"]).is_dir())]

    def catalog(self, have: set[str] | None = None) -> list[dict]:
        """Issues known only by name (published deployments): never openable, shown as not translated yet.
        `have`: ids of self.magazines() if the caller already has them."""
        have = {m["id"] for m in self.magazines()} if have is None else have
        return [r for r in self._q("SELECT id, title, series, pages FROM catalog ORDER BY title") if r["id"] not in have]

    def covers(self) -> dict[str, int]:
        """Front-cover page per magazine: page 0 if the model called it a cover, otherwise the first
        'cover' page that carries the masthead (scans sometimes start elsewhere; back covers are
        labelled 'cover' too)."""
        rows = self._q("SELECT mag_id, page, (data LIKE '%ISSUE%' OR data LIKE '%Magazine for%') AS mast "
                       "FROM pages WHERE status='done' AND json_extract(data,'$.page_kind')='cover' "
                       "ORDER BY mag_id, page")
        out: dict[str, tuple[int, bool]] = {}
        for r in rows:
            cur = out.get(r["mag_id"])
            if cur is None or (cur[0] != 0 and (r["page"] == 0 or (r["mast"] and not cur[1]))):
                out[r["mag_id"]] = (r["page"], bool(r["mast"]))
        return {k: v[0] for k, v in out.items()}

    def magazine(self, mag_id: str) -> dict | None:
        return self._q("SELECT * FROM magazines WHERE id=?", (mag_id,), one=True)

    # pages ---------------------------------------------------------------
    def page(self, mag_id: str, page: int) -> dict | None:
        r = self._q("SELECT * FROM pages WHERE mag_id=? AND page=?", (mag_id, page), one=True)
        if r and r["data"]:
            r["data"] = json.loads(r["data"])
        return r

    def page_statuses(self, mag_id: str) -> dict[int, str]:
        rows = self._q("SELECT page, status FROM pages WHERE mag_id=?", (mag_id,))
        return {r["page"]: r["status"] for r in rows}

    def set_status(self, mag_id: str, page: int, status: str, error: str | None = None):
        self._q("INSERT INTO pages (mag_id,page,status,error,updated) VALUES (?,?,?,?,?) "
                "ON CONFLICT(mag_id,page) DO UPDATE SET status=excluded.status, "
                "error=excluded.error, updated=excluded.updated",
                (mag_id, page, status, error, time.time()), commit=True)

    def save_page(self, mag_id: str, page: int, data: dict, cost: float, model: str,
                  prompt_ver: str, add_cost: bool = False):
        prev = self._q("SELECT cost FROM pages WHERE mag_id=? AND page=?", (mag_id, page), one=True)
        if add_cost and prev:
            cost += prev["cost"] or 0
        self._q("INSERT INTO pages (mag_id,page,status,data,error,cost,model,prompt_ver,updated) "
                "VALUES (?,?,?,?,?,?,?,?,?) ON CONFLICT(mag_id,page) DO UPDATE SET "
                "status=excluded.status, data=excluded.data, error=NULL, cost=excluded.cost, "
                "model=excluded.model, prompt_ver=excluded.prompt_ver, updated=excluded.updated",
                (mag_id, page, "done", json.dumps(data, ensure_ascii=False), None, cost, model,
                 prompt_ver, time.time()), commit=True)

    @staticmethod
    def marks(data) -> tuple:
        """What the offline tools did to a page, as it was read: (meta["boxfix"], meta["reflow"])."""
        meta = data.get("meta") if isinstance(data, dict) else None
        meta = meta if isinstance(meta, dict) else {}
        return tuple(v if isinstance(v, (int, str)) else None for v in (meta.get("boxfix"), meta.get("reflow")))

    def set_page_data(self, mag_id: str, page: int, data: dict, updated: float, marks=(None, None)) -> bool:
        """Replace a finished page's data as it is (boxes corrected, or cut paragraphs joined, offline), unless
        the page changed since it was read: translated again (`updated` is the value that came with it), or
        its boxes or paragraphs done or put back by another run (`marks`: Store.marks of the page as read).
        `updated` stays as it is: the page was not translated again.
        -> whether it was written"""
        with self._lock:
            cur = self._db.execute("UPDATE pages SET data=? WHERE mag_id=? AND page=? AND status='done' "
                                   "AND updated IS ? AND json_extract(data, '$.meta.boxfix') IS ? "
                                   "AND json_extract(data, '$.meta.reflow') IS ?",
                                   (json.dumps(data, ensure_ascii=False), mag_id, page, updated, *marks))
            self._db.commit()
            return cur.rowcount == 1

    def all_pages(self, mag_id: str) -> list[dict]:
        rows = self._q("SELECT * FROM pages WHERE mag_id=? AND status='done' ORDER BY page",
                       (mag_id,))
        for r in rows:
            r["data"] = json.loads(r["data"]) if r["data"] else None
        return rows

    def spreads(self, mag_id: str) -> dict | None:
        r = self._q("SELECT data FROM spreads WHERE mag_id=?", (mag_id,), one=True)
        return json.loads(r["data"]) if r and r["data"] else None

    def set_spreads(self, mag_id: str, data: dict):
        self._q("INSERT OR REPLACE INTO spreads (mag_id, data) VALUES (?,?)",
                (mag_id, json.dumps(data, ensure_ascii=False)), commit=True)

    def issue_tags(self) -> dict[str, dict]:
        """mag_id -> {theme, tags, source, version}."""
        return {r["mag_id"]: {"theme": r["theme"], "tags": json.loads(r["tags"] or "[]"), "source": r["source"],
                              "version": r["version"] or 0}
                for r in self._q("SELECT * FROM issue_tags")}

    def set_issue_tags(self, mag_id: str, theme: str, tags: list[str], source: str, version: int):
        self._q("INSERT OR REPLACE INTO issue_tags (mag_id, theme, tags, source, version, updated) VALUES (?,?,?,?,?,?)",
                (mag_id, theme, json.dumps(tags, ensure_ascii=False), source, version, time.time()), commit=True)

    def clear_issue_tags(self, mag_id: str):
        self._q("DELETE FROM issue_tags WHERE mag_id=?", (mag_id,), commit=True)

    def total_cost(self) -> float:
        r = self._q("SELECT COALESCE(SUM(cost),0) AS c FROM pages", one=True)
        return r["c"]

    # glossary ------------------------------------------------------------
    def glossary(self, series: str) -> list[dict]:
        return self._q("SELECT ja, zh, kind, locked FROM glossary WHERE series=? ORDER BY kind, ja",
                       (series,))

    def add_terms(self, series: str, terms: list[dict]):
        """Add auto-discovered terms; never overwrite an existing (esp. user-edited) entry."""
        now = time.time()
        with self._lock:
            for t in terms:
                ja, zh = (t.get("ja") or "").strip(), (t.get("zh") or "").strip()
                if not ja or not zh:
                    continue
                self._db.execute("INSERT OR IGNORE INTO glossary (series,ja,zh,kind,locked,updated)"
                                 " VALUES (?,?,?,?,0,?)", (series, ja, zh, t.get("kind", ""), now))
            self._db.commit()

    def replace_glossary(self, series: str, terms: list[dict]):
        now = time.time()
        with self._lock:
            self._db.execute("DELETE FROM glossary WHERE series=?", (series,))
            for t in terms:
                ja, zh = (t.get("ja") or "").strip(), (t.get("zh") or "").strip()
                if ja and zh:
                    self._db.execute("INSERT OR REPLACE INTO glossary VALUES (?,?,?,?,?,?)",
                                     (series, ja, zh, t.get("kind", ""), int(t.get("locked", 1)), now))
            self._db.commit()

    # batches -------------------------------------------------------------
    def add_batch(self, batch_id: str, mag_id: str, pages: list[int]):
        self._q("INSERT INTO batches VALUES (?,?,?,?,?)",
                (batch_id, mag_id, "in_progress", time.time(), json.dumps(pages)), commit=True)

    def open_batches(self) -> list[dict]:
        return self._q("SELECT * FROM batches WHERE status='in_progress'")

    def close_batch(self, batch_id: str, status: str = "ended"):
        self._q("UPDATE batches SET status=? WHERE id=?", (status, batch_id), commit=True)
