"""Topics for the shelf: one line saying what each issue is about, and a few tags from a fixed list.

New readers don't know the magazines, and a cover says its theme in Japanese. So every card on the shelf gets a
Chinese line naming the issue's special ("古着大发现", "THIS IS LONDON 伦敦特集"), and the shelf's left side (a
row of chips on phones) lists the tags by group, so one can pick by interest across magazines: denim, London,
books. Made offline from what is already translated (the cover page's summary and the issue's headlines), one
`claude -p` call per issue; the server only reads them (table `issue_tags`, exported by maglens.publish).

    python -m maglens.cli_runner --tags                    # ask about finished issues that have no tags yet
    python -m maglens.tags                                 # what each issue has
    python -m maglens.tags --set <id> --theme 古着大发现 --tags 古着,美式休闲    # by hand: never asked again
    python -m maglens.tags --clear <id>                    # ask about it again on the next --tags run

The tags are a fixed list (GROUPS), so the shelf's list stays short and the same from month to month; changing
it means raising VERSION, and the next `--tags` run asks again about every issue not set by hand.
"""
from __future__ import annotations

import argparse
import re
import sys

VERSION = 1  # of the list and of what is asked: answers to an older one are asked again

# (group, tags) in the order the shelf lists them. Short words a reader would look for, each meant to cover
# a few issues; what makes an issue itself goes in its theme line.
GROUPS: list[tuple[str, list[str]]] = [
    ("穿搭", ["街拍", "基础款", "季节穿搭", "牛仔", "鞋靴", "配饰", "古着", "美式休闲", "工装", "学院风", "女装"]),
    ("生活", ["居家", "吃喝", "车", "工作", "器物", "收藏"]),
    ("城市", ["东京", "巴黎伦敦", "日本各地"]),
    ("文化", ["书", "电影", "艺术", "漫画"]),
]
TAGS = [t for _, ts in GROUPS for t in ts]
GUIDE = {  # what each tag means, for the model (and for whoever reads this)
    "街拍": "街头抓拍普通人的穿搭（WORLD SNAP、巴黎伦敦街拍、STYLE SAMPLE 之类）",
    "基础款": "经典单品、衣橱必需品、基础穿搭规则",
    "季节穿搭": "以某个季节（春夏 / 初夏 / 秋冬）的穿搭为主题",
    "牛仔": "牛仔裤、丹宁",
    "鞋靴": "皮靴、绒面革、帆布鞋、皮鞋等鞋类",
    "配饰": "眼镜、帽子、手表、包、首饰",
    "古着": "古着、二手、复古年代（70 年代等）",
    "美式休闲": "Amekaji、美式传统、Heritage、Americana、棒球风",
    "工装": "工装外套、Coverall、Work wear、保养和手工活",
    "学院风": "Preppy、Trad、学院风、常春藤",
    "女装": "以女生穿搭为主（FUDGE 的期几乎都算）",
    "居家": "室内、家具、椅子、住宅、居住空间",
    "吃喝": "美食、拉面、酒馆、咖啡",
    "车": "汽车、开车",
    "工作": "工作、职业、金钱、理财",
    "器物": "日用品、手工艺、器物、玩具设计",
    "收藏": "收藏、玩具、矿物、宝石",
    "东京": "以东京的街区、店铺为主",
    "巴黎伦敦": "以巴黎或伦敦为主",
    "日本各地": "东京以外的日本地方（神奈川、关西、全国各地）",
    "书": "书、书店、书架、读书",
    "电影": "电影",
    "艺术": "艺术、博物馆、美术馆、国宝、摄影、设计",
    "漫画": "漫画、动画、插画角色（史努比、花生漫画等）、搞笑段子",
}
THEME_MAX = 24   # characters in the theme line (English words count letter by letter; cards show two lines)
MAX_TAGS = 4

SCHEMA = {
    "type": "object",
    "properties": {
        "theme": {"type": "string", "description": f"本期主题，一句中文短语，不超过 {THEME_MAX} 个字"},
        "tags": {"type": "array", "items": {"type": "string", "enum": TAGS}, "minItems": 1, "maxItems": MAX_TAGS,
                 "uniqueItems": True},
    },
    "required": ["theme", "tags"],
    "additionalProperties": False,
}
SYSTEM = ("你在给一本日本杂志的某一期写书架上的简介。读者是中国大陆的年轻人，多数不认识这本杂志，"
          "只看封面上的日文也不知道这期讲什么。只按给你的材料回答，不要编造。")


def material(store, mag: dict) -> dict:
    """What the model is shown: the summaries of the first non-promo pages (the cover, usually, which names
    the special) and the issue's headlines, all already translated."""
    from .server import inserted_pages
    rows = store.all_pages(mag["id"])
    skip = set(inserted_pages(store, mag["id"], rows))
    covers, heads = [], []
    for row in rows:
        if row["page"] in skip:
            continue
        data = row["data"] or {}
        if len(covers) < 3 and data.get("page_summary"):
            covers.append(data["page_summary"].strip()[:300])
        for b in data.get("blocks", []):
            z = re.sub(r"\s+", " ", b.get("zh") or "").strip()
            if b.get("type") == "title" and 3 < len(z) <= 30 and z not in heads:
                heads.append(z)
    return {"covers": covers, "heads": heads[:40]}


def ask_text(mag: dict, mat: dict) -> str:
    groups = "\n".join(f"- {g}：" + "；".join(f"{t}（{GUIDE[t]}）" for t in ts) for g, ts in GROUPS)
    return (f"杂志：{mag['series']}；这一期：{mag['title'].strip()}\n\n"
            "前几页的内容摘要（第一页通常是封面，会写本期特集）：\n"
            + "\n".join(f"- {c}" for c in mat["covers"]) +
            "\n\n本期的文章标题（已译成中文）：\n" + "\n".join(f"- {h}" for h in mat["heads"]) +
            f"\n\n请给出：\n1. theme：本期的主题，一句中文短语，不超过 {THEME_MAX} 个字，说清楚这期讲什么，"
            "比如「古着大发现」「THIS IS LONDON 伦敦特集」「开始用钱」「好酒馆之旅」。特集名是英文的可以保留英文再加中文。"
            "不要写杂志名、期号和日期，不要写「本期」「特辑」以外的套话。\n"
            f"2. tags：从下面的标签里选 1 到 {MAX_TAGS} 个最贴切的（只能用这些词，原样照抄），"
            "按贴切程度排，选能帮读者按兴趣找到这期的，不确定就少选：\n" + groups)


def check(answer) -> tuple[str, list[str]] | None:
    """(theme, tags in the list's order) when the answer can be used as it is, else None (ask again)."""
    if not isinstance(answer, dict):
        return None
    theme, tags = answer.get("theme"), answer.get("tags")
    if not isinstance(theme, str) or not isinstance(tags, list):
        return None
    theme = re.sub(r"\s+", " ", re.sub(r'[“”"]', "", theme)).strip().strip("「」'。")   # quotes: often half a pair
    if not theme or len(theme) > THEME_MAX:
        return None
    if not tags or len(tags) > MAX_TAGS or len(set(tags)) != len(tags) or not all(t in TAGS for t in tags):
        return None
    return theme, sorted(tags, key=TAGS.index)


def todo(store, mags: list[dict]) -> list[dict]:
    """Finished issues to ask about: no tags yet, or from an older VERSION (never one set by hand)."""
    from .store import available
    have = store.issue_tags()
    return [m for m in mags if available(m)
            and (m["id"] not in have or (have[m["id"]]["source"] == "model" and have[m["id"]]["version"] < VERSION))]


def main(argv=None):
    from .config import load_config
    from .store import Store
    ap = argparse.ArgumentParser(description="每期的主题和标签（书架左边按标签找杂志）")
    ap.add_argument("--data-dir")
    act = ap.add_mutually_exclusive_group()
    act.add_argument("--set", metavar="ID", help="手动设一期（以后不再问模型）")
    act.add_argument("--clear", metavar="ID", help="删掉一期的主题和标签（下次 cli_runner --tags 重新问）")
    ap.add_argument("--theme", help="和 --set 一起：主题")
    ap.add_argument("--tags", help="和 --set 一起：标签，逗号分隔，只能用固定的那几个词")
    a = ap.parse_args(argv)
    cfg = load_config(data_dir=a.data_dir)
    store = Store(cfg.db_path, recover=False)
    mags = {m["id"]: m for m in store.magazines()}
    if a.set or a.clear:
        mag_id = a.set or a.clear
        if mag_id not in mags:
            sys.exit(f"没有这一期：{mag_id}（python -m maglens.tags 列出所有期的 id）")
        if a.clear:
            store.clear_issue_tags(mag_id)
            print(f"已删掉 {mags[mag_id]['title'].strip()} 的主题和标签")
            return
        tags = [t.strip() for t in (a.tags or "").replace("，", ",").split(",") if t.strip()]
        ok = check({"theme": a.theme or "", "tags": tags})
        if not ok:
            sys.exit(f"主题要 1–{THEME_MAX} 个字；标签 1–{MAX_TAGS} 个，不重复，只能用：{'、'.join(TAGS)}")
        store.set_issue_tags(mag_id, ok[0], ok[1], "hand", VERSION)
        print(f"{mags[mag_id]['title'].strip()}：{ok[0]} · {'、'.join(ok[1])}")
        return
    have = store.issue_tags()
    for m in sorted(mags.values(), key=lambda m: (m["series"], m["title"])):
        t = have.get(m["id"])
        print(f"{m['id']}  {m['series']:12} {m['title'].strip()[:24]:24} "
              + (f"{t['theme']} · {'、'.join(t['tags'])}" + ("（手动）" if t["source"] == "hand" else "") if t else "—"))
    counts = {t: sum(t in v["tags"] for v in have.values()) for t in TAGS}
    print("\n" + "  ".join(f"{t} {counts[t]}" for t in TAGS))


if __name__ == "__main__":
    main()
