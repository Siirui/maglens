"""Reader behaviour, for improving the reader: what people do, not who they are.

The reader page sends small batches of events (POST /api/events); each is one line in
<data_dir>/events.jsonl (server-only, like access.jsonl: sync.sh never overwrites it). Only readers
and guests are recorded, never admins; a guest is known by its random session id, an account by its
name. No IPs, no page text.

`clean()` keeps only known events with small, typed properties, so a script can't fill the file with
junk; `summarize()` turns the log into what the admin's 数据 page (admin.html#data) shows.
"""
from __future__ import annotations

import statistics
from datetime import datetime, timedelta, timezone

from .auth import GUEST_PREFIX

EVENTS_MAX_BYTES = 30 * 1024 * 1024  # rotate events.jsonl -> events.jsonl.1 past this size
BATCH_MAX = 60                       # events per POST
FINISHED_MIN_PAGES = 5               # 翻到最后 counts only if they read this many pages of that issue
LOCAL = timedelta(hours=8)           # readers are in China: 「隔天」 means a Beijing day
DWELL_MAX_MS = 10 * 60 * 1000        # longer than this on one page: the reader walked away

# event -> {property: allowed values (a tuple), or a type}
SCHEMA: dict[str, dict] = {
    "session": {"device": ("phone", "desktop"), "browser": ("wechat", "xhs", "safari", "chrome", "edge", "firefox", "other"),
                "app": bool, "orient": ("portrait", "landscape"), "mode": ("zh", "bi", "ja"),
                "tap": ("sheet", "bubble"), "fs": int},
    "shelf": {},
    "chip": {},
    "topic": {},         # picked a topic on the shelf (its left side, or the chips on a phone)
    "open": {"mag": str},
    "page": {"mag": str, "page": int, "ms": int},
    "turn": {"how": ("swipe", "button", "key")},
    "mode": {"to": ("zh", "bi", "ja")},
    "tap": {"to": ("sheet", "bubble")},
    "fs": {"to": int},
    "toc": {"act": ("open", "jump")},
    "end": {"mag": str},
    "end_next": {"mag": str},
    "wish": {},
    "unlock": {},
    "unlock_join": {},   # went on from 解锁全部 to the sign-up form
    "inapp_close": {},
}


def clean(raw) -> tuple[str, dict] | None:
    """(event, properties) if `raw` is a known event with valid properties, else None."""
    if not isinstance(raw, dict) or raw.get("e") not in SCHEMA:
        return None
    spec, props = SCHEMA[raw["e"]], raw.get("p") or {}
    if not isinstance(props, dict):
        return None
    out = {}
    for k, want in spec.items():
        if k not in props:
            continue
        v = props[k]
        if isinstance(want, tuple):
            ok = v in want
        elif want is int:
            ok = isinstance(v, int) and not isinstance(v, bool) and 0 <= v <= 10 ** 9
        elif want is str:
            ok = isinstance(v, str) and 0 < len(v) <= 40
        else:
            ok = isinstance(v, want)
        if not ok:
            return None
        out[k] = min(v, DWELL_MAX_MS) if k == "ms" else v
    return raw["e"], out


AGO_MAX_MS = 60 * 60 * 1000  # a batch held back longer than this (offline): file it an hour back at most


def ago(raw) -> int:
    """How many ms before arriving the event happened (the reader sends it; bounded, never in the future)."""
    v = raw.get("ago") if isinstance(raw, dict) else None
    return min(max(v, 0), AGO_MAX_MS) if isinstance(v, int) and not isinstance(v, bool) else 0


def median(xs: list[float]) -> float:
    return round(statistics.median(xs), 1) if xs else 0


def summarize(entries, hours: int, now: datetime | None = None, *, ordered_desc: bool = False) -> dict:
    """What readers did in the last `hours` (entries from events.jsonl, any order; when `ordered_desc=True`,
    streams newest-first and stops past `cutoff - 2h` to avoid reading older history)."""
    now = now or datetime.now(timezone.utc)
    cutoff = now - timedelta(hours=hours)
    stop = cutoff - timedelta(hours=2) if ordered_desc else None  # ago() can shift an event back at most 1 hour
    rows = []
    stale_streak = 0
    for e in entries:
        try:
            t = datetime.fromisoformat(e["time"])
            user, sid, ev, p = str(e["user"]), str(e["sid"]), str(e["e"]), e.get("p") or {}
        except (KeyError, TypeError, ValueError):
            continue
        if t.tzinfo is None or not isinstance(p, dict):
            continue
        if stop is not None:
            if t < stop:
                stale_streak += 1
                if stale_streak >= 64:
                    break
                continue
            stale_streak = 0
        if t < cutoff:
            continue
        rows.append((t, user, sid, ev, p))
    rows.sort(key=lambda r: r[0])

    people, days = set(), {}            # who came, and on which days
    opened, ended, ends = set(), set(), []
    pages_by_user: dict[str, set] = {}
    sessions: dict[str, list] = {}      # sid -> [first, last, pages]
    dwell: list[int] = []
    mags: dict[str, dict] = {}          # mag -> readers, deepest page per reader, finished
    setting = {"mode": {}, "tap": {}, "fs": {}, "device": {}, "browser": {}, "app": {}, "orient": {}}
    uses = {k: set() for k in ("mode", "tap", "fs", "toc_open", "toc_jump", "end_next", "wish", "chip", "topic", "unlock",
                               "unlock_join", "inapp_close")}
    turns = {"swipe": 0, "button": 0, "key": 0}
    count = lambda d, k: d.__setitem__(k, d.get(k, 0) + 1)

    for t, user, sid, ev, p in rows:
        people.add(user)
        days.setdefault(user, set()).add((t.astimezone(timezone.utc) + LOCAL).date())
        s = sessions.setdefault((user, sid), [t, t, 0])  # a sid only counts within one person
        s[1] = t
        if ev == "session":
            for k in setting:
                if k in p:
                    count(setting[k], str(p[k]).lower())
        elif ev == "open":
            opened.add(user)
        elif ev == "page" and isinstance(p.get("mag"), str) and isinstance(p.get("page"), int) and not isinstance(p.get("page"), bool):
            ms = p.get("ms", 0)
            if isinstance(ms, (int, float)) and not isinstance(ms, bool) and ms >= 1000:
                # a flick or a jump (<1s): not reading time, not a page read, not a depth
                s[2] += 1
                dwell.append(ms)
                pages_by_user.setdefault(user, set()).add((p["mag"], p["page"]))
                m = mags.setdefault(p["mag"], {"readers": set(), "deepest": {}, "finished": set()})
                m["readers"].add(user)
                m["deepest"][user] = max(m["deepest"].get(user, -1), p["page"])
        elif ev == "end" and isinstance(p.get("mag"), str):
            ends.append((user, p["mag"]))
        elif ev == "turn" and p.get("how") in turns:
            turns[p["how"]] += 1
        elif ev in ("mode", "tap", "fs", "wish", "chip", "topic", "end_next", "unlock", "unlock_join", "inapp_close"):
            uses[ev].add(user)
        elif ev == "toc" and p.get("act") in ("open", "jump"):
            uses["toc_open" if p["act"] == "open" else "toc_jump"].add(user)

    # 翻到最后: reached the end card having actually read that issue, not just jumped to its last page
    for user, mag in ends:
        if sum(1 for m, _ in pages_by_user.get(user, ()) if m == mag) >= FINISHED_MIN_PAGES:
            ended.add(user)
            mags.setdefault(mag, {"readers": set(), "deepest": {}, "finished": set()})["finished"].add(user)
    read5 = {u for u, pg in pages_by_user.items() if len(pg) >= 5}
    guests = sum(1 for u in people if u.startswith(GUEST_PREFIX))
    minutes = [(b - a).total_seconds() / 60 for a, b, n in sessions.values() if n]
    per_mag = {}
    for mag, m in mags.items():
        deepest = sorted(m["deepest"].values())
        per_mag[mag] = {"readers": len(m["readers"] | m["finished"]), "finished": len(m["finished"]),
                        "median_deepest": median([d + 1 for d in deepest]),
                        "deepest": [d + 1 for d in deepest]}  # 1-based pages, for the drop-off chart
    return {
        "hours": hours,
        "funnel": {"people": len(people), "guests": guests, "opened": len(opened), "read5": len(read5),
                   "finished": len(ended), "returned": sum(1 for d in days.values() if len(d) >= 2)},
        "time": {"sessions": sum(1 for s in sessions.values() if s[2]), "median_minutes": median(minutes),
                 "median_page_seconds": median([ms / 1000 for ms in dwell]),
                 "median_pages": median([s[2] for s in sessions.values() if s[2]])},
        "settings": setting,
        "uses": {k: len(v) for k, v in uses.items()},
        "turns": turns,
        "mags": per_mag,
    }
