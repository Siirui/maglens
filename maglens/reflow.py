"""Put back together the paragraphs that were cut where the text runs on into the next column.

A page of vertical text set in two or three tiers comes back from the model as one block per tier. The
paragraph that runs from the last column of one tier into the first column of the next is cut in the
middle of a sentence, each half is translated on its own, and the second half reads as the start of
whatever follows it. The same happens between the columns of horizontal text.

The Japanese is all there, in order; only the blocks are wrong. So nothing is read from the page again:
    1. `chains` finds blocks that may be one text in pieces (cheap, and wrong more often than right: a
       caption that just has no full stop looks the same);
    2. the model is shown their sentences, numbered, and answers with paragraphs as ranges of those
       numbers and a translation of each (`ask_text`, `SCHEMA`): it decides what is one text, and cannot
       change a letter of the Japanese;
    3. `rebuild` checks the answer and makes the paragraphs the blocks, where pieces were in fact joined.
The blocks as the model first gave them are kept in meta["blocks_cut"]; `restore` puts them back.

    python -m maglens.reflow                # apply the answers `cli_runner --reflow` has collected
    python -m maglens.reflow --restore      # back to the blocks as they were
"""
from __future__ import annotations

import argparse
import copy
import fcntl
import hashlib
import json
import os
import re
from pathlib import Path

from . import boxfix, library
from .extract import add_cny
from .config import load_config
from .store import Store

VERSION = 1                     # of what is asked and how the answer is used
OFF = "off"                     # meta["reflow"] of a page whose blocks were put back on purpose
TRIES = 2                       # answers that cannot be gone by, to one question, before it is let be
FLOW = ("body", "lead", "sidebar", "caption", "quote", "other")     # running text; one kind does not run on
_END = "。．.!！?？」』）)】〉》…♪"                                     # into another
_STOP = re.compile(r"[。！？!?]+[」』）)”’\"]*[ \t　]*\n*|\n+")
_HIRA = re.compile(r"[ぁ-ゖ]")
_KATA = re.compile(r"[ァ-ヺー]")
_KANJI = re.compile(r"[㐀-鿿々]")
# A polite ending is the end of a sentence with or without a full stop (memos and captions leave it out).
# Only what cannot be anything else: 「続けます」「選びました」「貴重です」, not 「目を覚ます」「見ます」.
_OVER = re.compile(r"(?:[いきしちにひみりぎじびえけせてねへめれげべでぜ]ま(?:す|した|せん|しょう)|です|でした|でしょう)$")
# What may hang on to such an ending (「…ます」「が、」, 「…ません」「でした」, 「…です」「よね」, its full stop);
# anything else starts another text. Wide on purpose: when in doubt the page is asked about, as before.
_HANGS_ON = re.compile(r"(?:[がけのでかよねとっらなわにぞぜもんー〜♪…‥―─（(。．、，！？!?」』）)”’\"]|し(?!て))")

SCHEMA = {
    "type": "object",
    "properties": {"paragraphs": {"type": "array", "items": {
        "type": "object",
        "properties": {"from": {"type": "integer"}, "to": {"type": "integer"}, "zh": {"type": "string"}},
        "required": ["from", "to", "zh"], "additionalProperties": False}}},
    "required": ["paragraphs"],
    "additionalProperties": False,
}


def pieces(text: str) -> list[str]:
    """The text in sentences (and lines); joined they are the text again."""
    out, at = [], 0
    for m in _STOP.finditer(text):
        out.append(text[at:m.end()])
        at = m.end()
    if at < len(text):
        out.append(text[at:])
    return out


def _cut(a: dict, b: dict) -> bool:
    """May `b` be how `a` goes on? `a` is prose that stops short of a full stop, and `b` starts as no
    passage would (or as one might, when both are long)."""
    ta, tb = (a.get("ja") or "").rstrip(), (b.get("ja") or "").lstrip()
    if len(ta) < 30 or len(tb) < 5 or ta[-1] in _END:
        return False
    if ta[-1] in "、，":
        return True
    if _OVER.search(ta) and not _HANGS_ON.match(tb):
        return False            # nothing is missing: the next block is another text (or a scrap of one)
    if "。" not in ta:
        return False            # lists, addresses, prices: nothing there ends on a full stop
    tail = pieces(ta)[-1]
    if _HIRA.match(tb) or ta[-1] in "をにがはでとのなもへや":     # (a particle: more is to come)
        return True
    if _KATA.match(ta[-1]) and _KATA.match(tb):
        return True             # a word in katakana broken in two
    return bool(len(ta) >= 120 and len(tb) >= 60 and len(tail) >= 8 and _HIRA.search(tail)
                and (_KANJI.match(ta[-1]) or _HIRA.match(ta[-1])) and _KANJI.match(tb))


def chains(blocks: list[dict]) -> list[list[int]]:
    """Runs of blocks (by their place in `blocks`) that may be one text cut in pieces, in reading order.
    Blocks of other kinds may lie between them (a heading set into the column)."""
    out = []
    for kind in FLOW:
        idx = [i for i, b in enumerate(blocks) if isinstance(b, dict) and b.get("type") == kind
               and b.get("id") and not str(b["id"]).startswith("r")]
        run: list[int] = []
        for i, j in zip(idx, idx[1:]):
            if _cut(blocks[i], blocks[j]):
                run = run or [i]
                run.append(j)
            elif run:
                out.append(run)
                run = []
        if run:
            out.append(run)
    return sorted(out)


def numbered(blocks: list[dict], found: list[list[int]]) -> list[tuple[int, str]]:
    """Every sentence of the chains, in the order they are numbered from 1: (place of its block, text)."""
    return [(i, p) for run in found for i in run for p in pieces(blocks[i].get("ja") or "") if p.strip()]


def key(blocks: list[dict], found: list[list[int]]) -> str:
    """What the answer was given for: another text, or other rules, is another question."""
    said = [[(blocks[i].get("id"), blocks[i].get("type"), blocks[i].get("ja")) for i in run] for run in found]
    return hashlib.sha1(json.dumps([VERSION, said], ensure_ascii=False).encode()).hexdigest()[:16]


def ask_text(blocks: list[dict], found: list[list[int]], glossary: list[dict], title: str, page_no: int) -> str:
    from . import prompts
    lines, n = [], 0
    for k, run in enumerate(found):
        if k:
            lines.append("———— 下面是这一页上的另一组，和上面的不相干，不能接在一起 ————")
        for i in run:
            b = blocks[i]
            lines.append("【块】")
            for p in pieces(b.get("ja") or ""):
                if p.strip():
                    n += 1
                    lines.append(f"{n} {p.strip()}")
            lines.append("原译文（仅供参考）：" + " ".join((b.get("zh") or "").split()))
    text = "".join(blocks[i].get("ja") or "" for run in found for i in run)
    terms = [t for t in glossary if t.get("ja") and t["ja"] in text]
    return (f"杂志：{title}　第 {page_no} 页\n\n术语表（必须遵守）：\n" + prompts.glossary_text(terms)
            + "\n\n<blocks>\n" + "\n".join(lines) + f"\n</blocks>\n\n一共 {n} 句。请按要求输出重新分好的段落。")


class Unusable(ValueError):
    """An answer that cannot be gone by: sentences left out or out of order, texts joined that are not
    neighbours in a chain, a translation that cannot be one."""


def rebuild(blocks: list[dict], found: list[list[int]], answer: dict) -> list[dict] | None:
    """The blocks with the cut paragraphs joined, as the answer has it. None: nothing was cut after all, or
    the answer cannot be used (see usable).

    Only where blocks were in fact joined does anything change: those blocks become the answer's
    paragraphs, each in the place, and with the box and kind, of the block it starts in. A box is the
    column or tier, so paragraphs that start in the same one share it. A translator's note goes with the
    paragraph that the start of its block is in."""
    try:
        return _rebuild(blocks, found, answer)
    except Unusable:
        return None


def usable(blocks: list[dict], found: list[list[int]], answer) -> bool:
    """Whether the answer can be gone by (it may well say that nothing was cut). One that cannot is asked
    for again."""
    try:
        _rebuild(blocks, found, answer)
        return True
    except Unusable:
        return False


def _rebuild(blocks: list[dict], found: list[list[int]], answer: dict) -> list[dict] | None:
    sents = numbered(blocks, found)
    paras = answer.get("paragraphs") if isinstance(answer, dict) else None
    if not sents or not isinstance(paras, list) or not paras:
        raise Unusable
    at = 1
    for p in paras:             # every sentence once, in order
        if (not isinstance(p, dict) or isinstance(p.get("from"), bool) or p.get("from") != at
                or isinstance(p.get("to"), bool) or not isinstance(p.get("to"), int) or p["to"] < at):
            raise Unusable
        at = p["to"] + 1
    if at != len(sents) + 1:
        raise Unusable
    nxt = {i: j for run in found for i, j in zip(run, run[1:])}     # what may follow what
    group = {i: i for run in found for i in run}                    # joined blocks -> the first of them

    def first(i):
        while group[i] != i:
            i = group[i]
        return i
    for p in paras:
        own = [sents[k][0] for k in range(p["from"] - 1, p["to"])]
        for i, j in zip(own, own[1:]):
            if i != j:
                if nxt.get(i) != j:
                    raise Unusable
                group[first(j)] = first(i)
    joined = {i for i in group if any(first(j) == first(i) for j in group if j != i)}
    if not joined:
        return None
    new: dict[int, list[dict]] = {i: [] for i in joined}
    for p in paras:
        own = sents[p["from"] - 1:p["to"]]
        src = own[0][0]
        if src not in joined:
            continue
        ja, notes = "", []
        for k, (i, s) in enumerate(own):
            ja = (ja.rstrip() + s.lstrip()) if k and own[k - 1][0] != i else ja + s
            at = p["from"] - 1 + k
            if (at == 0 or sents[at - 1][0] != i) and blocks[i].get("note"):    # where block i starts: its note
                notes.append(str(blocks[i]["note"]).strip())
        ja, zh = ja.strip(), (p.get("zh") or "").strip() if isinstance(p.get("zh"), str) else ""
        if not zh or len(zh) > 3 * len(ja) + 20 or len(zh) * 6 < len(ja):
            raise Unusable
        b = blocks[src]
        new[src].append({**{k: v for k, v in b.items() if k != "note"}, "ja": ja, "zh": zh,
                         "id": b["id"] if not new[src] else f"{b['id']}.{len(new[src])}",
                         "note": " ".join(dict.fromkeys(n for n in notes if n))})
    out = []
    for i, b in enumerate(blocks):
        out += new[i] if i in joined else [b]
    return out


def restore(data: dict) -> bool:
    """Put the blocks back as they were before `apply`. -> whether there was anything to put back.
    (Blocks drawn by hand since then are kept; the boxes are the model's again, to be corrected anew.)"""
    meta = data.get("meta") or {}
    was = meta.pop("blocks_cut", None)
    meta.pop("reflow", None)
    if not isinstance(was, list):
        return False
    drawn = [b for b in data.get("blocks") or [] if isinstance(b, dict) and str(b.get("id")).startswith("r")
             and all(b.get("id") != o.get("id") for o in was)]
    _model_boxes(data)
    data["blocks"] = was + drawn
    return True


def _model_boxes(data: dict):
    """The model's own boxes again, to be corrected anew by maglens.boxfix for the blocks as they will be.
    (A page whose boxes were put back on purpose stays marked as that: it is not to be corrected.)"""
    off = boxfix._mark(data) == boxfix.OFF
    boxfix.restore(data)
    if off:
        data["meta"]["boxfix"] = boxfix.OFF


def apply(data: dict, answer: dict, cny: float | None = None) -> bool:
    """Join the cut paragraphs of one page in place. -> whether anything changed.
    `cny`: the rate, where prices carry what they come to in RMB (as extract.finish_page adds it to every
    translation; the paragraphs written anew get it the same way)."""
    page = copy.deepcopy(data)
    _model_boxes(page)
    blocks = page.get("blocks") or []
    out = rebuild(blocks, chains(blocks), answer)
    if out is None:
        return False
    if cny:
        for b in out:
            if not any(b is o for o in blocks):
                b["zh"] = add_cny(b["zh"], cny)
    data.clear()
    data.update(page)
    meta = data["meta"] = data.get("meta") or {}
    meta.setdefault("blocks_cut", blocks)       # joined before (older rules): what the model gave stays the undo
    meta["reflow"] = VERSION
    data["blocks"] = out
    return True


# ------------------------------------------------------------------------------- answers kept on disk
def answers(cache: Path) -> dict[int, dict]:
    """{page: {"key", "answer", "tries"}}: the last answer written down for each page, and how many there
    have been to that same question."""
    out: dict[int, dict] = {}
    if cache.exists():
        for line in cache.read_text(encoding="utf-8", errors="replace").split("\n"):
            try:
                r = json.loads(line)
                n, was = int(r["page"]), out.get(int(r["page"]))
                out[n] = {"key": r["key"], "answer": r["answer"],
                          "tries": was["tries"] + 1 if was and was["key"] == r["key"] else 1}
            except (ValueError, KeyError, TypeError):
                continue        # a line cut off by an interrupted run
    return out


def keep(cache: Path, page: int, k: str, answer: dict):
    """One line per answer, written in one go and on a line of its own: a run killed in the middle of a
    line, or two runs writing at once (a batch beside `--reflow`), cost that one line at most."""
    cache.parent.mkdir(parents=True, exist_ok=True)
    rec = (json.dumps({"page": page, "key": k, "answer": answer}, ensure_ascii=False) + "\n").encode("utf-8")
    fd = os.open(cache, os.O_RDWR | os.O_APPEND | os.O_CREAT, 0o644)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        size = os.fstat(fd).st_size
        if size and os.pread(fd, 1, size - 1) != b"\n":
            rec = b"\n" + rec
        os.write(fd, rec)
    finally:
        os.close(fd)


def cache_of(data_dir: Path, mag_id: str) -> Path:
    return data_dir / "reflow" / f"reflow_{mag_id}.jsonl"


def todo(data: dict, had: dict | None = None) -> tuple[list[dict], list[list[int]], str] | None:
    """What to ask about a page: (its blocks, the chains in them, the key of the question), or None when
    there is nothing to ask (no chains, done already or put back on purpose, or `had`: the answer kept
    for the page is to this very question, and can be gone by; or could not TRIES times: see given_up)."""
    if not isinstance(data, dict) or (data.get("meta") or {}).get("reflow") in (VERSION, OFF):
        return None
    blocks = data.get("blocks") or []
    found = chains(blocks)
    if not found:
        return None
    k = key(blocks, found)
    if had and had.get("key") == k and (usable(blocks, found, had.get("answer")) or had.get("tries", 1) >= TRIES):
        return None
    return blocks, found, k


def given_up(data: dict, had: dict | None) -> bool:
    """Whether the page was asked about TRIES times and no answer could be gone by: it stays as it is."""
    if not had or not isinstance(data, dict) or (data.get("meta") or {}).get("reflow") in (VERSION, OFF):
        return False
    blocks = data.get("blocks") or []
    found = chains(blocks)
    return (bool(found) and had.get("key") == key(blocks, found)
            and had.get("tries", 1) >= TRIES and not usable(blocks, found, had.get("answer")))


def run(data_dir: Path, store: Store, mags: list[dict], say=None, cny: float | None = None) -> int:
    """Apply the answers collected so far to every page they were given for. -> pages changed
    `cny`: see apply."""
    total = 0
    for m in mags:
        had = answers(cache_of(data_dir, m["id"]))
        changed = 0
        for r in store.all_pages(m["id"]):
            d, a = r["data"], had.get(r["page"])
            if not a or not isinstance(d, dict) or (d.get("meta") or {}).get("reflow") in (VERSION, OFF):
                continue
            try:
                if key(d.get("blocks") or [], chains(d.get("blocks") or [])) != a["key"]:
                    continue    # translated again since it was asked
                was = Store.marks(d)
                if apply(d, a["answer"], cny) and store.set_page_data(m["id"], r["page"], d, r["updated"], was):
                    changed += 1
            except Exception:   # noqa: BLE001 - a page that is not what it should be: that page only
                continue
        total += changed
        if say and changed:
            say(f"{m['title'].strip()}：接好了 {changed} 页上被切断的段落")
    return total


def restore_all(store: Store, mags: list[dict], pages: set[int] | None = None) -> int:
    """Put pages back as they were cut, never to be joined again. `pages`: only these (counted from 0)."""
    n = 0
    for m in mags:
        for r in store.all_pages(m["id"]):
            d = r["data"]
            if not isinstance(d, dict) or "blocks_cut" not in (d.get("meta") or {}):
                continue
            if pages is not None and r["page"] not in pages:
                continue
            was = Store.marks(d)
            if restore(d):
                d["meta"]["reflow"] = OFF
                n += bool(store.set_page_data(m["id"], r["page"], d, r["updated"], was))
    return n


def unasked(data_dir: Path, store: Store, mags: list[dict]) -> tuple[int, int]:
    """-> (pages that may hold cut paragraphs and are still to be asked about: translated since the last
    `--reflow`, the second call for them did not get through, or what came back cannot be used;
    pages let be because nothing that came back could be used)"""
    left = lost = 0
    for m in mags:
        had = answers(cache_of(data_dir, m["id"]))
        for r in store.all_pages(m["id"]):
            if todo(r["data"], had.get(r["page"])):
                left += 1
            elif given_up(r["data"], had.get(r["page"])):
                lost += 1
    return left, lost


def main(argv=None):
    ap = argparse.ArgumentParser(description="把换栏时被切断的段落接回去（用 cli_runner --reflow 问到的结果，这一步不调用模型）")
    ap.add_argument("--dir", help="杂志目录（默认读 config.toml）")
    ap.add_argument("--data-dir", help="数据目录（默认读 config.toml）")
    ap.add_argument("--only", nargs="*", help="只处理标题包含这些字样的杂志")
    ap.add_argument("--restore", action="store_true", help="恢复成原来的分块和译文，以后不再处理这些页")
    ap.add_argument("--page", nargs="+", type=int, metavar="N",
                    help="和 --restore、--only 一起用：只恢复这一期的这几页（阅读页上的页码）")
    a = ap.parse_args(argv)
    if a.page and not a.restore:
        ap.error("--page 只能和 --restore 一起用")
    cfg = load_config(library_dir=a.dir, data_dir=a.data_dir)
    store = Store(cfg.db_path, recover=False)
    mags = library.scan_all(cfg, store)
    if a.only:
        mags = [m for m in mags if any(s.lower() in m["title"].lower() for s in a.only)]
    if a.restore:
        if a.page and len(mags) != 1:   # a page number means one page of one issue
            ap.error(f"--page 要用 --only 指定到一期杂志（现在匹配到 {len(mags)} 期）")
        print(f"恢复了 {restore_all(store, mags, {n - 1 for n in a.page} if a.page else None)} 页")
        return
    n = run(cfg.data_dir, store, mags, say=print, cny=cfg.cny_rate if cfg.show_cny else None)
    print(f"完成：{n} 页的段落接好了。文字框要重新校正（导出时会自动做），上线要再跑一次导出和同步。")
    left, lost = unasked(cfg.data_dir, store, mags)
    if left:
        print(f"还有 {left} 页可能有被切断的段落，还没问过、或者回答用不上：先跑 python -m maglens.cli_runner --reflow，再跑一次这个。")
    if lost:
        print(f"另有 {lost} 页问了 {TRIES} 次，回答都用不上，保持原样。")


if __name__ == "__main__":
    main()
