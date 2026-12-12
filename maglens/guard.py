"""Anti-scraping guard for readers: sliding-window rate limits + an append-only access log.

Everything is in memory (limits) or in <data_dir>/access.jsonl (log); both are server-only. The
clock and the rules are plain attributes so tests can shrink them instead of sleeping.
"""
from __future__ import annotations

import ipaddress
import json
import math
import threading
import time
from collections import deque
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Callable

from .auth import GUEST_PREFIX

# Reading pace these numbers are built around (web/app.js): a reader turns a page every few
# seconds; desktop spreads show 2 pages and prefetch the next 2 spreads (4 images), phones show 1
# and prefetch 2; images are browser-cached for a day, so only new pages cost a request, while the
# page data (translation JSON) is fetched again every time a page is shown. An issue is ~180 pages.
#
# Large images (w > 360) and page data, per (account, IP):
#   120 / minute - skimming spreads at one turn per second for a whole minute (2 new pages per
#                  turn), e.g. hunting for an article. Steady reading (a page every few seconds) is
#                  far below this. Bursts aren't what makes scraping cheap, so this is loose; the
#                  hourly rule is the one that bites.
#   600 / hour   - reading a whole issue in an hour, even with zooming to 2400 or flipping back and
#                  forth, stays around 200-400. A scraper needs ~180 pages x 1 width per issue, so
#                  this caps it at about 3 issues' worth per hour per IP - and leaves a trail.
# Thumbnails (w <= 360), per (account, IP):
#   400 / 10 minutes - the desktop strip lazy-loads every page of an issue (~180) plus the shelf
#                  covers; even opening two issues and scrolling both strips end to end fits.
#                  Thumbnails are too small to be worth scraping, so one loose rule is enough.
# Large images and page data per account, all IPs together:
#   3000 / hour  - the public trial account is shared, so the per-IP rules alone could be farmed
#                  from many IPs. 3000/h is ~10 people reading at full speed at the same time;
#                  more than that on one account means it is being farmed, not read.
# Saving the reading position (PUT /api/reading), per (account, IP):
#   60 / minute  - the reader saves once it has stayed on a page for ~1.5 s (plus once when the tab is
#                  hidden), so even page-by-page skimming stays around 40/min. Each save rewrites a
#                  small file on disk, so a script must not be able to make it spin.
# IPv6 clients are keyed by their /64 (see client_key), since one host can rotate through a /64.
MINUTE, HOUR, DAY = 60, 60 * 60, 24 * 60 * 60
RULES: dict[str, list[tuple[int, float]]] = {  # bucket -> [(max hits, window seconds)]
    "img": [(120, MINUTE), (600, HOUR)],
    "thumb": [(400, 10 * MINUTE)],
    "data": [(120, MINUTE), (600, HOUR)],
    "img_account": [(3000, HOUR)],
    "data_account": [(3000, HOUR)],
    "reading": [(60, MINUTE)],
    # behaviour events (maglens/analytics.py): the reader sends a batch every ~15 s, more when it is hidden
    "events": [(20, MINUTE), (400, HOUR)],
    # Guests (login page 「先随便看看」): each guest is limited like a reader above, and on top of that all
    # guests behind one IP together. What a guest can open (the newest few issues of each magazine, config [trial]) is a few thousand
    # requests in all, so these can't stop a determined scraper; they keep one address from flooding the
    # server. Generous: carrier NAT puts thousands of phones on one address (the 小红书 audience). There
    # is deliberately no cap over all guests together: anyone with a few addresses (or one IPv6 range)
    # could fill it and lock every real visitor out.
    "img_guests_ip": [(20000, HOUR)],
    "data_guests_ip": [(20000, HOUR)],
    "thumb_guests_ip": [(20000, 10 * MINUTE)],
    "reading_guests_ip": [(1000, MINUTE)],
    "events_guests_ip": [(1000, MINUTE)],
    "guest_new": [(2000, HOUR)],  # new guest sessions handed out per IP
    # signing up with an invite code: accounts made per IP, and attempts per IP (codes can't be guessed)
    "register_ip": [(3, DAY)],
    "register_try_ip": [(20, HOUR)],
    "feedback_guests_ip": [(20, HOUR)],  # all guests on one IP: fresh guest cookies don't buy more
    # wrong passwords (login, and the old password when changing it): per IP, and per account from all IPs
    # together, so a botnet can't take turns on one account. Only failures are counted.
    "login_fail_ip": [(10, 15 * MINUTE)],
    "login_fail_shared_ip": [(60, 15 * MINUTE)],  # typos on an account whose password is posted (see server)
    "login_fail_pair": [(5, HOUR)],      # how many one IP adds to an account's count: locking one takes 6+ IPs
    "login_fail_account": [(30, HOUR)],
    # opening / using a set-your-password link (tokens are 192 random bits: this is only against floods)
    "setup_try_ip": [(30, HOUR)],
}
PRUNE_EVERY = 60.0  # seconds between sweeps that drop keys with no hit inside their longest window
MAX_KEYS = 50_000   # cap active rate-limit keys against distributed flood memory growth
# A client hammering after its 429 isn't counted (see RateLimiter), so without this every refused
# request would add a log line: log at most one "limited" line per (bucket, key) per this many seconds.
NOTE_EVERY = 10.0
TOO_FAST = "看得太快了，休息一下再继续"

ACCESS_MAX_BYTES = 20 * 1024 * 1024  # rotate access.jsonl -> access.jsonl.1 past this size
SUMMARY_DEFAULT_HOURS, SUMMARY_MAX_HOURS, SUMMARY_RECENT_LIMITED = 24, 24 * 30, 20
ACTIVE_DAYS = 7  # 用户 page: pages read in the last this many days
BEIJING = timedelta(hours=8)  # readers are in China: days are Beijing days (as in analytics.py)


def client_key(ip: str) -> str:
    """The rate-limit key for a client address: IPv4 as is, IPv6 by its /64 network."""
    try:
        addr = ipaddress.ip_address(ip)
    except ValueError:
        return ip
    if addr.version == 6 and addr.ipv4_mapped is None:
        return str(ipaddress.ip_network(f"{addr}/64", strict=False))
    return str(getattr(addr, "ipv4_mapped", None) or addr)


def _trim(q: deque, rules: list[tuple[int, float]], now: float) -> float:
    """Drop hits no window of `rules` needs any more; returns the longest window."""
    longest = max(w for _, w in rules)
    while q and now - q[0] >= longest:
        q.popleft()
    return longest


class RateLimiter:
    """Thread-safe sliding windows keyed by (bucket, key). Only allowed hits are recorded, so a
    client that keeps hammering after a 429 is let in again as soon as its old hits age out."""

    def __init__(self, rules: dict[str, list[tuple[int, float]]] | None = None,
                 clock: Callable[[], float] = time.monotonic):
        self.rules = rules if rules is not None else {k: list(v) for k, v in RULES.items()}
        self.clock = clock
        self._hits: dict[tuple[str, tuple], deque[float]] = {}
        self._noted: dict[tuple[str, tuple], float] = {}  # (bucket, key) -> last logged refusal
        self._lock = threading.Lock()
        self._last_prune = clock()

    def hit(self, checks: list[tuple[str, tuple]], record: bool = True) -> tuple[str, int, bool] | None:
        """Count one request against every (bucket, key) in `checks`, all or nothing.
        Returns None when allowed, else (first bucket over its limit, Retry-After seconds, whether
        this refusal should be logged - see NOTE_EVERY). record=False only checks: for work that can
        still fail afterwards, call again with record=True once it has succeeded."""
        with self._lock:
            now = self.clock()
            if now - self._last_prune >= PRUNE_EVERY:
                self._prune(now)
            over, over_key, wait = None, None, 0.0
            for bucket, key in checks:
                rules = self.rules[bucket]  # an unknown bucket is a bug: fail loudly, never "unlimited"
                q = self._hits.get((bucket, key))
                if not q:
                    continue
                longest = _trim(q, rules, now)
                for limit, window in rules:
                    if window == longest:  # everything left is inside it: no scan (per-IP guest
                        n = len(q)         # buckets can hold tens of thousands of hits)
                    else:
                        n = 0
                        for t in reversed(q):  # newest first; stop at the window edge
                            if now - t >= window:
                                break
                            n += 1
                    if n >= limit:
                        # wait until enough old hits leave the window to get back under the limit
                        oldest = q[len(q) - limit]  # the hit whose expiry brings n below limit
                        if over is None:
                            over, over_key = bucket, key
                        wait = max(wait, oldest + window - now)
            if over:
                last = self._noted.get((over, over_key))
                note = last is None or now - last >= NOTE_EVERY
                if note:
                    self._noted[(over, over_key)] = now
                return over, max(1, math.ceil(wait)), note
            if not record:
                return None
            for bucket, key in checks:
                if (bucket, key) not in self._hits and len(self._hits) >= MAX_KEYS:
                    self._prune(now)
                    if len(self._hits) >= MAX_KEYS:
                        # drop the oldest-inserted key so memory stays bounded under distributed floods
                        self._hits.pop(next(iter(self._hits)), None)
                q = self._hits.setdefault((bucket, key), deque())
                q.append(now)
                _trim(q, self.rules[bucket], now)
            return None

    def _prune(self, now: float):
        for k in [k for k, q in self._hits.items()
                  if not q or now - q[-1] >= max(w for _, w in self.rules[k[0]])]:
            del self._hits[k]
        for k in [k for k, t in self._noted.items() if now - t >= NOTE_EVERY]:
            del self._noted[k]
        self._last_prune = now

    def __len__(self):
        return len(self._hits)


class JsonlFile:
    """Append-only JSON-lines file shared by request threads (feedback.jsonl, access.jsonl)."""

    def __init__(self, path: Path, max_bytes: int | None = None):
        self.path, self.max_bytes = path, max_bytes
        self.lock = threading.Lock()

    @property
    def old(self) -> Path:
        return self.path.with_name(self.path.name + ".1")

    def append(self, entry: dict):
        self.append_lines(json.dumps(entry, ensure_ascii=False) + "\n")

    def append_lines(self, line: str):
        with self.lock:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            if self.max_bytes is not None:
                try:
                    if self.path.stat().st_size > self.max_bytes:
                        self.path.replace(self.old)  # keep exactly one old file
                except FileNotFoundError:
                    pass
            with self.path.open("ab+") as f:
                if f.tell():  # a write cut short earlier must not swallow this entry too
                    f.seek(-1, 2)
                    if f.read(1) != b"\n":
                        line = "\n" + line
                f.write(line.encode("utf-8"))

    def append_many(self, entries: list[dict]):
        """Several entries in one write (one lock, one open: a batch never splits across a rotation)."""
        if entries:
            self.append_lines("".join(json.dumps(e, ensure_ascii=False) + "\n" for e in entries))

    def entries(self, include_old: bool = False, newest: int | None = None) -> list[dict]:
        """Readable entries, newest first (at most `newest` of them); truncated or hand-edited
        lines are skipped. Reads without the lock so a big read never stalls appends: a line
        being written at that moment is incomplete and simply skipped."""
        out = []
        for entry in self.newest_first(include_old):
            out.append(entry)
            if newest is not None and len(out) >= newest:
                break
        return out

    @staticmethod
    def _lines_reversed(path: Path, chunk_size: int = 65536):
        """Yield lines from `path` newest-first in fixed-size byte chunks (low memory, tolerates truncated UTF-8).
        Splits on 0x0A only so U+2028 / U+0085 inside JSON strings stay intact."""
        with path.open("rb") as f:
            f.seek(0, 2)
            pos = f.tell()
            tail = b""
            while pos > 0:
                take = min(chunk_size, pos)
                pos -= take
                f.seek(pos)
                buf = f.read(take) + tail
                parts = buf.split(b"\n")
                tail = parts[0]
                for raw in reversed(parts[1:]):
                    if raw:
                        yield raw.decode("utf-8", errors="replace")
            if tail:
                yield tail.decode("utf-8", errors="replace")

    def oldest_time(self, include_old: bool = False) -> datetime | None:
        """Timestamp of the earliest readable entry (O(1) read from the head of the oldest file)."""
        files = ([self.old] if include_old else []) + [self.path]
        for p in files:
            try:
                with p.open("rb") as f:
                    for raw in f:
                        try:
                            entry = json.loads(raw.decode("utf-8", errors="replace"))
                            if isinstance(entry, dict) and "time" in entry:
                                t = datetime.fromisoformat(entry["time"])
                                if t.tzinfo is not None:
                                    return t
                        except (TypeError, ValueError):
                            continue
            except FileNotFoundError:
                continue
        return None

    def newest_first(self, include_old: bool = False):
        """The same entries as entries(), one at a time: a caller that stops early (once it is past the time it
        wants) never reads or parses the rest."""
        for p in [self.path] + ([self.old] if include_old else []):
            try:
                lines = self._lines_reversed(p)
                for line in lines:
                    try:
                        entry = json.loads(line)
                    except ValueError:
                        continue
                    if isinstance(entry, dict):
                        yield entry
            except FileNotFoundError:
                continue


def utc_now(ms: bool = False) -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds" if ms else "seconds")


# the row all guests are added up under: GUEST_PREFIX contains 「·」, which no account name can, so a real
# account (even one called 「游客」) never lands in it
GUESTS = GUEST_PREFIX


def summarize(entries, hours: int, now: datetime | None = None, *,
              ordered_desc: bool = False, oldest_time: datetime | None = None) -> dict:
    """Totals over the last `hours` of access-log entries: per account (`users`), all guests together
    (`guests`, plus how many different guests and how many came in), per issue (`mags`: page views and
    how many people read it), the most recent 429s, and sign-ups with an invite code (`signups`: in all, and per
    Beijing day). When `ordered_desc=True` (newest_first stream), stops past `cutoff - 1d`."""
    cutoff = (now or datetime.now(timezone.utc)) - timedelta(hours=hours)
    stop = cutoff - timedelta(days=1) if ordered_desc else None
    signup_days: dict[str, int] = {}
    oldest = oldest_time
    users: dict[str, dict] = {}
    pages: dict[str, set] = {}
    ips: dict[str, set] = {}
    people: set[str] = set()  # different guests seen
    arrived = 0               # guest sessions handed out (「先随便看看」)
    mags: dict[str, dict] = {}
    readers: dict[str, set] = {}
    limited = []
    stale_streak = 0
    for e in entries:
        try:
            t = datetime.fromisoformat(e["time"])
            user, event = str(e["user"]), str(e["event"])
        except (KeyError, TypeError, ValueError):
            continue
        if t.tzinfo is None:
            continue
        if oldest_time is None:
            oldest = t if oldest is None or t < oldest else oldest
        if stop is not None:
            if t < stop:
                stale_streak += 1
                if stale_streak >= 64:
                    break
                continue
            stale_streak = 0
        if t < cutoff:
            continue
        if event == "register":
            day = (t.astimezone(timezone.utc) + BEIJING).date().isoformat()
            signup_days[day] = signup_days.get(day, 0) + 1
        if event in ("register", "setup"):  # making an account isn't reading: no row of its own in 账号
            continue
        guest = user.startswith(GUEST_PREFIX)
        row = GUESTS if guest else user
        ips.setdefault(row, set()).add(str(e.get("ip")))  # str(): a hand-edited list mustn't 500
        if guest:
            people.add(user)
            if event == "guest":  # came in (「先随便看看」); counted even if they never open a page
                arrived += 1
                continue
        u = users.setdefault(row, {"views": 0, "distinct_pages": 0, "ips": 0, "last_seen": None,
                                   "limited": 0})
        if u["last_seen"] is None or t > datetime.fromisoformat(u["last_seen"]):
            u["last_seen"] = e["time"]
        if event == "view":
            u["views"] += 1
            mag = str(e.get("mag_id"))
            pages.setdefault(row, set()).add((mag, str(e.get("page"))))
            mags.setdefault(mag, {"views": 0, "readers": 0})["views"] += 1
            readers.setdefault(mag, set()).add(user)
        elif event.startswith("limited:"):
            u["limited"] += 1
            # no guest session ids in the list; 「（游客）」 can't be an account name, so it isn't mistaken for one
            limited.append((t, {**e, "user": "（游客）"} if guest else e))
    for row, u in users.items():
        u["distinct_pages"], u["ips"] = len(pages.get(row, ())), len(ips[row])
    for mag, m in mags.items():
        m["readers"] = len(readers[mag])
    guests = users.pop(GUESTS, {"views": 0, "distinct_pages": 0, "ips": 0, "last_seen": None, "limited": 0})
    guests["ips"] = len(ips.get(GUESTS, ()))  # also when they only came in, so no row was made
    limited.sort(key=lambda x: x[0], reverse=True)
    return {"hours": hours, "users": users, "guests": {**guests, "people": len(people), "arrived": arrived},
            "mags": mags, "recent_limited": [e for _, e in limited[:SUMMARY_RECENT_LIMITED]],
            "signups": {"total": sum(signup_days.values()), "days": signup_days},
            # the log starts inside the range (a new server, or older lines rotated away): totals cover less
            "since": oldest.isoformat(timespec="seconds") if oldest and oldest > cutoff else None}


def series_readers(entries, series_of: dict[str, str], days: int, now: datetime | None = None) -> dict[str, int]:
    """How many different people read each series (any page of any of its issues) in the last `days` days: an
    account is one person, so is each guest session (someone who comes back as a guest in another browser counts
    again). For ordering the shelf: who came, not how many pages they turned. `entries`: newest first (the log's
    order); counting stops a day past the cutoff, so the rest of a big log is never parsed."""
    cutoff = (now or datetime.now(timezone.utc)) - timedelta(days=days)
    stop = cutoff - timedelta(days=1)  # lines are written in time order; a day's slack for clocks and rotation
    people: dict[str, set] = {}
    for e in entries:
        try:
            t = datetime.fromisoformat(e["time"])
        except (KeyError, TypeError, ValueError):
            continue
        if t.tzinfo is None:
            continue
        if t < stop:
            break
        if t < cutoff or e.get("event") != "view":
            continue
        series, user = series_of.get(e.get("mag_id")), e.get("user")
        if series is not None and isinstance(user, str):
            people.setdefault(series, set()).add(user)
    return {s: len(p) for s, p in people.items()}


def activity(entries, names: dict[str, float], now: datetime | None = None) -> dict[str, dict]:
    """Per account in `names` (name -> when it was made, 0 if not known; lines from before then belong to an
    earlier account of the same name and are left out; guests are not accounts): when it was last seen (any
    logged request), how many
    pages it read in the last ACTIVE_DAYS days, and when it signed up with an invite code (the earliest
    "register" line: for accounts from before auth.json kept a creation time; a "setup" line is not a sign-up,
    it may be a reset). Only accounts the log mentions are in the result."""
    cutoff = (now or datetime.now(timezone.utc)) - timedelta(days=ACTIVE_DAYS)
    out: dict[str, dict] = {}
    for e in entries:
        user = e.get("user")
        if not isinstance(user, str) or user not in names:
            continue
        try:
            t = datetime.fromisoformat(e["time"])
        except (KeyError, TypeError, ValueError):
            continue
        if t.tzinfo is None or t.timestamp() < names[user]:
            continue
        a = out.setdefault(user, {"last_seen": None, "views": 0, "joined": None})
        if a["last_seen"] is None or t > datetime.fromisoformat(a["last_seen"]):
            a["last_seen"] = t.isoformat(timespec="seconds")
        event = e.get("event")
        if event == "view" and t >= cutoff:
            a["views"] += 1
        elif event == "register" and (a["joined"] is None or t < datetime.fromisoformat(a["joined"])):
            a["joined"] = t.isoformat(timespec="seconds")
    return out
