"""Per-account reading position ("继续阅读"), so it follows the account across devices.

Kept in <data_dir>/reading.json, which only exists on the server (sync.sh never uploads or
overwrites it, backup.sh copies it):

    {"<account name>": {"last": {"mag_id": "...", "page": 12, "at": "2026-11-11T08:00:00+00:00"},
                        "pages": {"<mag id>": {"page": 12, "at": "..."}, ...}}, ...}

`page` is 0-based like everywhere else in the API; `at` is server time (UTC). "pages" is in write
order (oldest first) and each account keeps its MAX_MAGS most recently written issues. The file is
re-read on every call (it is small) and replaced atomically while holding a thread lock plus an
flock on reading.json.lock, so request threads and the `maglens.users` CLI (removing an account)
neither leave it half-written nor lose each other's updates.
"""
from __future__ import annotations

import contextlib
import fcntl
import hashlib
import json
import os
import sys
import tempfile
import threading
import time
from pathlib import Path

MAX_MAGS = 50


class ReadingState:
    def __init__(self, path: Path, max_mags: int = MAX_MAGS):
        self.path, self.max_mags = path, max_mags
        self.lock = threading.Lock()

    @contextlib.contextmanager
    def _locked(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.lock, open(self.path.with_name(self.path.name + ".lock"), "a") as f:
            fcntl.flock(f, fcntl.LOCK_EX)  # other processes too; released when the file is closed
            yield

    def _load(self) -> dict:
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return {}
        except ValueError:
            # Hand-edited or damaged: keep a copy for inspection and start over rather than fail every
            # request. Reading positions are a convenience, not something worth blocking readers for.
            bad = self.path.with_name(self.path.name + ".bad")
            print(f"{self.path} is not valid JSON, moved to {bad}", file=sys.stderr)
            self.path.replace(bad)
            return {}
        return data if isinstance(data, dict) else {}

    def _save(self, data: dict):
        fd, tmp = tempfile.mkstemp(prefix=self.path.name + ".", suffix=".tmp", dir=self.path.parent)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                json.dump(data, f, ensure_ascii=False, separators=(",", ":"))
                f.flush()
                os.fsync(f.fileno())
            os.replace(tmp, self.path)
        except BaseException:
            Path(tmp).unlink(missing_ok=True)
            raise

    @staticmethod
    def _pages(entry) -> dict[str, dict]:
        """An account's {mag_id: {page, at}}, keeping only well-formed entries (the file may be hand-edited)."""
        pages = entry.get("pages") if isinstance(entry, dict) else None
        if not isinstance(pages, dict):
            return {}
        return {k: {"page": v["page"], "at": v["at"]} for k, v in pages.items()
                if isinstance(v, dict) and isinstance(v.get("page"), int) and not isinstance(v.get("page"), bool)
                and v["page"] >= 0 and isinstance(v.get("at"), str)}

    def get(self, user: str) -> dict[str, dict]:
        """{mag_id: {"page", "at"}} for one account, newest first."""
        with self._locked():
            pages = self._pages(self._load().get(user))
        return dict(reversed(pages.items()))

    def put(self, user: str, mag_id: str, page: int, at: str):
        with self._locked():
            data = self._load()
            pages = self._pages(data.get(user))
            pages.pop(mag_id, None)
            pages[mag_id] = {"page": page, "at": at}  # kept oldest -> newest write, so the cap keeps the tail
            data[user] = {"last": {"mag_id": mag_id, "page": page, "at": at},
                          "pages": dict(list(pages.items())[-self.max_mags:])}
            self._save(data)

    def put_all(self, user: str, pages: dict[str, dict]):
        """Several places at once ({mag_id: {page, at}}, newest first, as get() gives them): one write."""
        if not pages:
            return
        with self._locked():
            data = self._load()
            mine = self._pages(data.get(user))
            for mag_id, e in reversed(list(pages.items())):  # oldest first, so the newest ends up last
                mine.pop(mag_id, None)
                mine[mag_id] = {"page": e["page"], "at": e["at"]}
            if not mine:
                return
            newest = next(reversed(mine))
            data[user] = {"last": {"mag_id": newest, **mine[newest]}, "pages": dict(list(mine.items())[-self.max_mags:])}
            self._save(data)

    def forget(self, user: str):
        """Drop a removed account's positions, so a new account with the same name starts fresh."""
        with self._locked():
            data = self._load()
            if data.pop(user, None) is not None:
                self._save(data)


class GuestReading:
    """Guests' positions: one small file per guest under reading.json.guests/, so a guest's read or write
    never touches anyone else's and the number of guests doesn't slow anything. Same get / put as
    ReadingState. Files nobody wrote for max_age_days are swept now and then (a guest session lasts 30
    days). At most max_files guests: past that, a new guest's place stays in its browser only, while
    guests already here keep theirs, so minting lots of guests can neither fill the disk nor push real
    guests' places out.

    It helps where a browser drops what the page stored but keeps the login cookie (iOS Safari clears
    script storage after 7 days without a visit). An in-app browser that wipes cookies too starts a new
    guest, and only an account can follow that."""

    def __init__(self, folder: Path, max_mags: int = 20, max_age_days: int = 31, sweep_every: float = 3600,
                 max_files: int = 20000):
        self.folder, self.max_mags, self.max_files = folder, max_mags, max_files
        self.max_age, self.sweep_every = max_age_days * 86400, sweep_every
        self.lock, self.sweeping = threading.Lock(), threading.Lock()
        self._swept = 0.0
        self._count = None  # files on disk, counted once, then kept up to date

    def _file(self, user: str) -> Path:
        # guest names are "游客·" + 12 hex digits; anything else maps to a hash, never a path
        gid = user.rsplit("·", 1)[-1]
        if not (len(gid) == 12 and all(c in "0123456789abcdef" for c in gid)):
            gid = hashlib.sha256(user.encode()).hexdigest()[:16]
        return self.folder / f"{gid}.json"

    def get(self, user: str) -> dict[str, dict]:
        try:
            entry = json.loads(self._file(user).read_text(encoding="utf-8"))
        except (FileNotFoundError, ValueError):
            return {}
        return dict(reversed(ReadingState._pages(entry).items()))

    def put(self, user: str, mag_id: str, page: int, at: str):
        f = self._file(user)
        with self.lock:
            self.folder.mkdir(parents=True, exist_ok=True)
            if self._count is None:
                self._count = sum(1 for _ in self.folder.glob("*.json"))
            try:
                pages = ReadingState._pages(json.loads(f.read_text(encoding="utf-8")))
                new = False
            except FileNotFoundError:
                pages, new = {}, True
            except ValueError:
                pages, new = {}, False
            if new and self._count >= self.max_files:
                return  # full: this guest's place stays in its browser
            pages.pop(mag_id, None)
            pages[mag_id] = {"page": page, "at": at}
            body = json.dumps({"last": {"mag_id": mag_id, "page": page, "at": at},
                               "pages": dict(list(pages.items())[-self.max_mags:])}, ensure_ascii=False)
            fd, tmp = tempfile.mkstemp(prefix=f.name + ".", suffix=".tmp", dir=self.folder)
            try:
                with os.fdopen(fd, "w", encoding="utf-8") as out:
                    out.write(body)
                    out.flush()
                    os.fsync(out.fileno())  # never a half-written file after a crash
                os.replace(tmp, f)
            except BaseException:
                Path(tmp).unlink(missing_ok=True)
                raise
            if new:
                self._count += 1
        self._maybe_sweep()

    def _maybe_sweep(self):
        """Schedule a background sweep when due (never stalls a guest's PUT /api/reading).
        When sweep_every <= 0 (tests), runs synchronously for deterministic behaviour."""
        now = time.time()
        if now - self._swept < self.sweep_every or not self.sweeping.acquire(blocking=False):
            return
        self._swept = now
        if self.sweep_every <= 0:
            self._sweep_run(now)
            return
        try:
            threading.Thread(target=self._sweep_run, args=(now,), daemon=True).start()
        except RuntimeError:
            self.sweeping.release()

    def _sweep(self):
        """Synchronous sweep (used directly by tests)."""
        now = time.time()
        if now - self._swept < self.sweep_every or not self.sweeping.acquire(blocking=False):
            return
        self._swept = now
        self._sweep_run(now)

    def _sweep_run(self, now: float):
        """Drop files (and stray temp files from a killed write) nobody touched for max_age_days.
        Re-checks mtime under self.lock before unlinking so a returning guest's fresh write is never deleted."""
        try:
            stale: list[Path] = []
            try:
                with os.scandir(self.folder) as it:
                    for ent in it:
                        if not (ent.name.endswith(".json") or ent.name.endswith(".tmp")):
                            continue
                        try:
                            if now - ent.stat().st_mtime > self.max_age:
                                stale.append(Path(ent.path))
                        except OSError:
                            pass
            except OSError:
                return
            for old in stale:
                with self.lock:
                    try:
                        if now - old.stat().st_mtime > self.max_age:
                            old.unlink()
                    except OSError:
                        pass
            try:
                with os.scandir(self.folder) as it:
                    count = sum(1 for ent in it if ent.name.endswith(".json"))
            except OSError:
                return
            with self.lock:
                self._count = count
        finally:
            self.sweeping.release()
