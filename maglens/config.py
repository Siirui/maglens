"""Configuration loading (config.toml + CLI overrides)."""
from __future__ import annotations

import tomllib
from dataclasses import dataclass, field
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


@dataclass
class Config:
    library_dir: Path = Path("~/Magazines/2026").expanduser()
    data_dir: Path = Path("~/.maglens").expanduser()
    model: str = "claude-opus-5-5"
    effort: str = "medium"
    fallbacks: bool = True
    concurrency: int = 3
    prefetch: int = 2
    style: str = "mainland_lifestyle"
    cny_rate: float = 0.047
    show_cny: bool = True
    render_long_edge: int = 2000
    coverage_threshold: float = 0.92
    reader_show_incomplete: bool = True  # readers see unfinished issues as "即将上线" (not openable)
    # trial accounts and guests: how many of the newest finished issues of each magazine they may open
    trial_issues: int = 1
    trial_series: dict = field(default_factory=dict)  # series -> count (0: not in the trial), overrides trial_issues
    signup: bool = False  # sign-up with an invite code (/api/register): on = the admin can make codes; off unless config says so
    # the shelf: these series first, in this order (lowercase, as the shelf groups them); the rest by how many
    # people read them in the last shelf_days days (from the access log)
    shelf_first: list = field(default_factory=list)
    shelf_days: int = 30
    shelf_about: dict = field(default_factory=dict)  # series -> one line under its name on the shelf
    mock: bool = False
    manual: bool = False  # don't process pages; results are written to the DB by hand
    extra: dict = field(default_factory=dict)

    @property
    def db_path(self) -> Path:
        return self.data_dir / "maglens.sqlite3"

    @property
    def cache_dir(self) -> Path:
        return self.data_dir / "cache"


def _count(name: str, v) -> int:
    """A whole number of issues, 0 or more (0 keeps a magazine out of the trial)."""
    if isinstance(v, bool) or not isinstance(v, int) or v < 0:
        raise ValueError(f"config.toml 的 {name} 要写成 0 或更大的整数，现在是 {v!r}")
    return v


def load_config(path: Path | None = None, **overrides) -> Config:
    path = path or ROOT / "config.toml"
    raw: dict = {}
    if path.exists():
        raw = tomllib.loads(path.read_text(encoding="utf-8"))
    lib, mdl, tr, ex, rd, tl, su, sh = (raw.get(k, {}) for k in
                                        ("library", "model", "translate", "extract", "reader", "trial", "signup", "shelf"))
    first = sh.get("first", [])
    if not isinstance(first, list) or not all(isinstance(x, str) for x in first):
        raise ValueError(f"config.toml 的 [shelf] first 要写成系列名的列表，比如 [\"popeye\", \"fudge\"]，现在是 {first!r}")
    about = sh.get("about", {})
    if not isinstance(about, dict) or not all(isinstance(v, str) for v in about.values()):
        raise ValueError("config.toml 的 [shelf.about] 要写成 系列名 = \"一句介绍\"")
    days = sh.get("days", 30)
    if isinstance(days, bool) or not isinstance(days, int) or not 1 <= days <= 365:
        raise ValueError(f"config.toml 的 [shelf] days 要写成 1–365 的整数，现在是 {days!r}")
    cfg = Config(
        library_dir=Path(lib.get("dir", "~/Magazines/2026")).expanduser(),
        data_dir=Path(lib.get("data_dir", "~/.maglens")).expanduser(),
        model=mdl.get("name", "claude-opus-5-5"),
        effort=mdl.get("effort", "medium"),
        fallbacks=bool(mdl.get("fallbacks", True)),
        concurrency=int(mdl.get("concurrency", 3)),
        prefetch=int(mdl.get("prefetch", 2)),
        style=tr.get("style", "mainland_lifestyle"),
        cny_rate=float(tr.get("cny_rate", 0.047)),
        show_cny=bool(tr.get("show_cny", True)),
        render_long_edge=int(ex.get("render_long_edge", 2000)),
        coverage_threshold=float(ex.get("coverage_threshold", 0.92)),
        reader_show_incomplete=bool(rd.get("show_incomplete", True)),
        trial_issues=_count("[trial] issues", tl.get("issues", 1)),
        trial_series={str(k).lower(): _count(f"[trial.series] {k}", v) for k, v in (tl.get("series") or {}).items()},
        signup=bool(su.get("enabled", False)),
        shelf_first=list(dict.fromkeys(x.strip().lower() for x in first)),  # each once, in the order written
        shelf_days=days,
        shelf_about={str(k).strip().lower(): v.strip() for k, v in about.items() if v.strip()},
    )
    for k, v in overrides.items():
        if v is None:
            continue
        if k in ("library_dir", "data_dir"):
            v = Path(v).expanduser()
        setattr(cfg, k, v)
    cfg.data_dir.mkdir(parents=True, exist_ok=True)
    cfg.cache_dir.mkdir(parents=True, exist_ok=True)
    return cfg
