"""Film wardrobe posters: how episode.yaml's posters, pins and character intros are imported and read back."""
import json

import pytest
from PIL import Image

from maglens import wardrobe

YAML = """\
film:
  zh: 某部电影
  synopsis: ["第一段。", "", 5, "第二段。", Note: 第三段]
characters:
  ann:
    name: Ann
    actor: 某演员
    intro: 介绍一下 Ann。
    style_line: 一句话说穿搭
    portrait: assets/film1/posters/b.jpg
    looks:
      - id: day
        annotations:
          - {title: 外套, sticker: ann_coat}
          - {title: 裙子, id: skirt}
      - id: night
        poster_only: true
        annotations:
          - {title: 墨镜, sticker: ann_shades}
  bob:
    name: Bob
    portrait: ../outside.jpg
    looks:
      - id: suit
        annotations:
          - {title: 西装, sticker: bob_suit}
          - {title: 帽子}
posters:
  - id: duo
    file: assets/film1/posters/a.jpg
    label: 双人
    kind: official
    source: https://www.impawards.com/2019/x.html
    cast: {ann: day, bob: suit}
    pins:
      - {item: ann_coat, at: [0.2, 0.3]}
      - {item: skirt, at: [0.2, 0.6], zoom: 99}
      - {item: ann_shades, at: [0.2, 0.1], zoom: 2}
      - {item: bob_suit, at: [0.7, 0.4], zoom: big}
      - {item: nope, at: [0.5, 0.5]}
      - {item: ann_coat, at: [1.5, 0.5]}
  - id: shot
    file: assets/film1/posters/b.jpg
    kind: still
    cast: {ann: day}
    pins: [{item: bob_suit, at: [0.5, 0.5]}]
  - id: odd
    file: assets/film1/posters/a.jpg
    kind: teaser
    cast: {ann: night}
  - id: old
    file: assets/film1/posters/a.jpg
    kind: character
    cast: {bob: suit}
  - id: away
    file: ../outside.jpg
    cast: {ann: day}
  - id: nobody
    file: assets/film1/posters/a.jpg
    cast: {carl: day}
  - id: Duo
    file: assets/film1/posters/a.jpg
    cast: {ann: day}
"""


def _import(tmp_path, text=YAML):
    proj = tmp_path / "hd"
    ep = proj / "episodes" / "film1"
    ep.mkdir(parents=True, exist_ok=True)
    posters = proj / "assets" / "film1" / "posters"
    posters.mkdir(parents=True, exist_ok=True)
    Image.new("RGB", (1000, 2000), (200, 150, 90)).save(posters / "a.jpg")
    Image.new("RGB", (300, 600), (90, 150, 200)).save(posters / "b.jpg")
    Image.new("RGB", (100, 100)).save(tmp_path / "outside.jpg")
    (ep / "episode.yaml").write_text(text, encoding="utf-8")
    warned: list[str] = []
    w_dir = tmp_path / "data" / "wardrobe"
    return wardrobe.import_episode(ep, w_dir, warn=warned.append), w_dir, warned


def test_a_large_portrait_stays_sharp_on_a_card(tmp_path):
    """A person card shows its picture up to ~380px wide on a desktop: a big portrait is kept to 1200px on its long
    edge (sharp on a 2x screen), not shrunk to the rail's small 640px pictures."""
    ep, w_dir, _ = _import(tmp_path, YAML.replace("portrait: assets/film1/posters/b.jpg", "portrait: assets/film1/posters/a.jpg"))
    with Image.open(w_dir / "film1" / ep["characters"][0]["portrait"]) as im:
        assert im.size == (wardrobe.PORTRAIT_EDGE // 2, wardrobe.PORTRAIT_EDGE) == (600, 1200)
    with Image.open(w_dir / "film1" / ep["posters"][0]["thumb"]) as im:   # the same picture in the rail stays small
        assert max(im.size) == wardrobe.THUMB_EDGE


def test_posters_pins_and_intros_import(tmp_path):
    """Posters come in with their pins resolved to (character, look, garment); a pin may name a garment of the
    same character's other look; zoom is kept in range; every poster or pin that cannot be used is reported."""
    ep, w_dir, warned = _import(tmp_path)
    assert [p["id"] for p in ep["posters"]] == ["duo", "odd", "old", "shot"]   # grouped by kind, yaml order within
    duo, odd, old, shot = ep["posters"]
    assert [(p["character"], p["look"], p["item"], p["zoom"]) for p in duo["pins"]] == [
        ("ann", "day", 0, 3.0), ("ann", "day", 1, 6.0), ("ann", "night", 0, 2.0), ("bob", "suit", 0, 3.0)]
    assert duo["cast"] == [{"character": "ann", "look": "day"}, {"character": "bob", "look": "suit"}]
    assert shot["kind"] == "still" and shot["pins"] == []                # Bob is not in this still
    assert odd["kind"] == "official" and old["kind"] == "official"       # an unknown kind falls back
    assert any("old" in w and "character 不再用了" in w for w in warned)    # ...and the old one says where it went
    for word in ("nope", "at", "bob_suit", "kind", "away", "nobody", "重名"):
        assert any(word in w for w in warned), word
    assert any("帽子" in w and "看不到" in w for w in warned)            # a garment no poster has a pin on
    assert any("bob" in w and "找不到人物卡的头像" in w for w in warned)   # a portrait outside the workspace
    assert not any("不再写海报 id" in w for w in warned)                   # ...is not taken for the old form
    assert any("第 3 段" in w for w in warned) and any("第 5 段" in w for w in warned)   # not read as text
    assert any("ann/day" in w and "缺人物图" in w for w in warned)          # not drawn: on the posters only
    assert not any("ann/night" in w and "缺人物图" in w for w in warned)    # poster_only: never has one
    assert not any("缺单品图" in w for w in warned)                         # the posters show the garments

    # No figures and no garment drawings anywhere: the looks are still in, shown through the posters.
    ann, bob = ep["characters"]
    assert [lk["id"] for lk in ann["looks"]] == ["day", "night"] and ann["looks"][0]["figure"] is None
    assert all(a["sticker"] is None for lk in ann["looks"] for a in lk["annotations"])
    assert ann["actor"] == "某演员" and ann["intro"] == "介绍一下 Ann。" and bob["portrait"] is None
    # the person card's picture is its own small WebP, kept by the cleanup like the posters
    assert ann["portrait"].startswith("face_ann")
    with Image.open(w_dir / "film1" / ann["portrait"]) as im:
        assert im.size == (300, 600)
    assert ep["film"]["synopsis"] == ["第一段。", "第二段。"]

    # The pictures: the poster (long edge at most 1600) and a small one for the rail (640); no drawing yet.
    with Image.open(w_dir / "film1" / duo["poster"]) as im:
        assert im.size == (800, 1600)
    with Image.open(w_dir / "film1" / duo["thumb"]) as im:
        assert im.size == (320, 640)
    assert duo["drawing"] is None
    stored = (w_dir / "film1" / "episode.json").read_text(encoding="utf-8")
    assert "assets/film1" not in stored and "outside" not in stored and str(tmp_path) not in stored


def test_posters_read_back_for_the_page(tmp_path):
    """What the page gets: posters with their sizes, intros, a portrait only when its picture is there, pins only
    on garments of characters on that poster, and zoom kept in range even if episode.json says otherwise."""
    _, w_dir, _ = _import(tmp_path)
    meta = json.loads((w_dir / "film1" / "episode.json").read_text(encoding="utf-8"))
    duo = meta["posters"][0]
    duo["file"] = "/Users/secret/poster.jpg"
    duo["pins"][0]["zoom"] = 50
    duo["pins"].append({"character": "carl", "look": "day", "item": 0, "at": [0.5, 0.5]})
    duo["pins"].append({"character": "ann", "look": "day", "item": 9, "at": [0.5, 0.5]})
    meta["characters"][1]["portrait"] = duo["thumb"]          # any picture of the episode will do
    meta["characters"][0]["portrait"] = "../../etc"
    meta["posters"].append({**meta["posters"][3], "id": "drawn", "poster": None, "drawing": duo["thumb"], "pins": []})
    (w_dir / "film1" / "episode.json").write_text(json.dumps(meta), encoding="utf-8")

    ep = wardrobe.load_episode(w_dir, "film1")
    duo = ep["posters"][0]
    assert "file" not in duo and duo["poster_size"] == [800, 1600] and duo["source_label"] == "IMP Awards"
    assert len(duo["pins"]) == 4 and duo["pins"][0]["zoom"] == 6.0
    assert ep["characters"][0]["portrait"] is None and ep["characters"][1]["portrait"] == duo["thumb"]
    listed = wardrobe.list_episodes(w_dir)[0]
    # posters and stills counted apart; a still with only its drawing so far is still one
    assert listed["poster_count"] == 3 and listed["still_count"] == 2 and listed["poster_thumb"] == duo["thumb"]
    # the catalog's card can have the same poster in full (srcset), with its size; none when the card's small
    # picture was made from a drawing over the poster
    assert listed["poster_full"] == duo["poster"] and listed["poster_size"] == [800, 1600]
    meta["posters"][0]["drawing"] = duo["thumb"]
    (w_dir / "film1" / "episode.json").write_text(json.dumps(meta), encoding="utf-8")
    listed = wardrobe.list_episodes(w_dir)[0]
    assert listed["poster_thumb"] == duo["thumb"] and listed["poster_full"] is None and listed["poster_size"] is None


def test_without_posters_a_look_needs_its_figure(tmp_path):
    """No poster: the page shows each look on its figure, so a look without one is skipped and said, as before,
    and so is a garment drawing that is missing. A synopsis written as one string is one paragraph."""
    text = """\
film:
  zh: 某部电影
  synopsis: 一段话写成一个字符串。
characters:
  ann:
    name: Ann
    looks:
      - id: day
        annotations: [{title: 外套, sticker: ann_coat}, {title: 帽子, sticker: "ann hat"}]
      - id: night
        annotations: [{title: 裙子, sticker: ann_skirt}]
      - id: set
        poster_only: true
        annotations: [{title: 戏服}]
      - id: odd
        figure: "Ann Odd"
        annotations: [{title: 披肩}]
"""
    proj = tmp_path / "hd"
    stickers = proj / "out" / "film1" / "stickers"
    stickers.mkdir(parents=True)
    Image.new("RGBA", (300, 900), (140, 80, 50, 255)).save(stickers / "figure_ann_day.png")
    Image.new("RGBA", (200, 200), (10, 80, 50, 255)).save(stickers / "ann_skirt.png")
    ep, w_dir, warned = _import(tmp_path, text)
    assert [lk["id"] for lk in ep["characters"][0]["looks"]] == ["day"]
    assert any("ann/night" in w and "缺人物图" in w and "跳过" in w for w in warned)
    assert any("ann/set" in w and "没有海报" in w and "跳过" in w for w in warned)   # poster_only, but no poster
    assert any("ann/odd" in w and "'Ann Odd'" in w and "不能用" in w for w in warned)  # a figure name no file has
    order = [w.split("：")[0] for w in warned if "这套造型先跳过" in w]
    assert order == ["ann/night", "ann/set", "ann/odd"]                  # in yaml order
    assert any("ann_coat" in w and "缺单品图" in w for w in warned)
    assert any("ann hat" in w and "只能用" in w for w in warned)            # a name no file can have
    assert not any("ann_skirt" in w for w in warned)                     # its look is gone anyway
    # ...and so is the garment picture copied for it: nothing the page cannot show is exported
    on_disk = {f.name for f in (w_dir / "film1").iterdir()}
    assert on_disk == {"episode.json", ep["characters"][0]["looks"][0]["figure"]}
    assert ep["film"]["synopsis"] == ["一段话写成一个字符串。"] and ep["posters"] == []


def test_what_the_limits_leave_out_is_said(tmp_path):
    """Garments past the limit, a synopsis too long, a garment name no file can have (posters or not) and a
    portrait written the old way (a poster id) or not a picture are reported, not cut without a word."""
    items = "".join(f"\n          - {{title: 单品{i}}}" for i in range(10))
    text = (YAML.replace("          - {title: 裙子, id: skirt}", "          - {title: 裙子, id: skirt}" + items)
            .replace("          - {title: 帽子}", '          - {title: 帽子, sticker: "bob hat"}')
            .replace('synopsis: ["第一段。", "", 5, "第二段。", Note: 第三段]', "synopsis: [一, 二, 三, 四, 五, 六]")
            .replace("portrait: ../outside.jpg", "portrait: 7")      # yaml reads it as a number
            .replace("  - id: away\n", "  - {id: 7, file: assets/film1/posters/a.jpg}\n  - id: away\n")
            .replace("portrait: assets/film1/posters/b.jpg", "portrait: assets/film1/posters/bad.jpg"))
    bad = tmp_path / "hd" / "assets" / "film1" / "posters"
    bad.mkdir(parents=True)
    (bad / "bad.jpg").write_bytes(b"not a picture")
    ep, _, warned = _import(tmp_path, text)
    assert len(ep["characters"][0]["looks"][0]["annotations"]) == 8
    assert any("ann/day" in w and "只放了 8 件" in w for w in warned)
    assert any("synopsis" in w and "最多 5 段" in w for w in warned)
    assert any("bob/suit" in w and "'bob hat'" in w and "不能用" in w for w in warned)
    assert any("bob" in w and "不再写海报 id" in w for w in warned)       # the old way of naming a portrait
    assert any("bad.jpg" in w and "读不了" in w for w in warned)          # a file that is not a picture: said, not fatal
    assert ep["characters"][0]["portrait"] is None


@pytest.mark.parametrize("error, said", [
    (SyntaxError("not a TIFF file"), "不是图片或者坏了：SyntaxError"),   # broken EXIF, as Pillow says it
    (KeyError(274), "不是图片或者坏了：KeyError"),                       # a bad orientation tag
    (OSError(5, "Input/output error"), "硬盘或网络盘"),                   # the disk, not the picture
])
def test_a_portrait_that_breaks_late_is_left_out(tmp_path, monkeypatch, error, said):
    """A portrait that opens but fails later on (its EXIF, when it is turned upright, or the disk under it) is left
    out and said; the import goes on. An error that is a bug of ours still stops it."""
    from PIL import ImageOps
    real = ImageOps.exif_transpose
    raised = [error]

    def broken_for_the_portrait(im, *a, **kw):
        if str(getattr(im, "filename", "")).endswith("c.jpg"):   # only the portrait's file
            raise raised[0]
        return real(im, *a, **kw)

    monkeypatch.setattr(wardrobe.ImageOps, "exif_transpose", broken_for_the_portrait)
    faces = tmp_path / "hd" / "assets" / "film1" / "posters"
    faces.mkdir(parents=True)
    Image.new("RGB", (41, 61)).save(faces / "c.jpg")
    text = YAML.replace("portrait: assets/film1/posters/b.jpg", "portrait: assets/film1/posters/c.jpg")
    ep, _, warned = _import(tmp_path, text)
    assert ep["characters"][0]["portrait"] is None and len(ep["posters"]) == 4
    assert any("ann" in w and "c.jpg" in w and said in w for w in warned)
    raised[0] = TypeError("a bug of ours")
    with pytest.raises(TypeError):
        wardrobe.import_episode(tmp_path / "hd" / "episodes" / "film1", tmp_path / "data2", warn=lambda m: None)


@pytest.mark.parametrize("url, label", [
    ("https://www.themoviedb.org/movie/466272-once-upon-a-time-in-hollywood/images/backdrops", "TMDB"),
    ("https://image.tmdb.org/t/p/original/x.jpg", "TMDB"),
    ("https://m.themoviedb.org/movie/466272", "TMDB"),
    ("https://film-grab.com/2020/08/21/once-upon-a-time-in-hollywood/", "FILMGRAB"),
    ("https://screenmusings.org/movie/blu-ray/x/pages/x-001.htm", "Screenmusings"),
    ("https://www2.impawards.com/2019/x.html", "IMP Awards"),
    ("https://amp.indiewire.com/a", "IndieWire"),
    ("https://www.yahoo.com/a", "Yahoo"),
    ("https://news.yahoo.com/a", "Yahoo"),          # Yahoo carries many outlets' stories: never named for one
    ("https://uk.news.yahoo.com/a", "Yahoo"),
    ("https://finance.yahoo.com/news/a", "Yahoo"),
    ("https://notbamfstyle.com/a", "notbamfstyle.com"),
    ("https://digital.copcomm.com/i/1", "digital.copcomm.com"),   # a site we don't know: its domain as it is
    ("https://someblog.wordpress.com/a", "someblog.wordpress.com"),
    ("https://www.gov.uk/a", "gov.uk"),
    ("https://news.yahoo.co.jp/a", "news.yahoo.co.jp"),
    ("https://1.2.3.4/a", "1.2.3.4"),
    ("http://", ""),
    ("http://[abc/x", ""),
    ("https://m.someblog.com/a", "m.someblog.com"),        # as written: no guessing what to drop
    ("https://www.com/a", "www.com"),
    ("https://www.co.uk/a", "co.uk"),   # not a site anyone links to: no list of country domains for it
    ("https://averylongblogname-about-costumes1.wordpress.com/a", "averylongblogname-about-costumes1.wordpress.com"),
    ("https://www.xn--80ak6aa92e.com/", "xn--80ak6aa92e.com"),   # not decoded into look-alike letters
    ("https://www.bbc.co.uk/a", "bbc.co.uk"),
    ("https://example.org/a", "example.org"),
    ("https://localhost/a", "localhost"),
])
def test_still_sources_are_named(url, label):
    assert wardrobe._source_label(url) == label
    assert wardrobe._source_label(url, "剧照") == "剧照"


def test_a_character_keeps_twelve_looks_and_says_so_past_that(tmp_path):
    looks = "".join(f"\n      - id: extra{i}\n        poster_only: true\n        annotations: [{{title: 单品{i}}}]"
                    for i in range(12))
    text = YAML.replace("          - {title: 墨镜, sticker: ann_shades}", "          - {title: 墨镜, sticker: ann_shades}" + looks)
    ep, _, warned = _import(tmp_path, text)
    ann = next(c for c in ep["characters"] if c["id"] == "ann")
    assert len(ann["looks"]) == wardrobe.MAX_LOOKS == 12
    assert [lk["id"] for lk in ann["looks"]][-1] == "extra9"
    assert any("ann/extra10" in w and "最多 12 套" in w for w in warned)
    assert any("ann/extra11" in w and "最多 12 套" in w for w in warned)


@pytest.mark.parametrize("raw, kept", [
    ("https://bamfstyle.com/a", "https://bamfstyle.com/a"),
    ("http://", ""),                 # no site: no link to nowhere
    ("http://[abc/x", ""),
    ("javascript:alert(1)", ""),
    ("http://./", ""),
    ("http://a b.com/", ""),
    ("http://ドメイン.テスト/a", "http://ドメイン.テスト/a"),
    ("http://[::1]/x", "http://[::1]/x"),
    ("https://www.bbc.co.uk./a", "https://www.bbc.co.uk./a"),
])
def test_a_source_link_needs_a_site(raw, kept):
    assert wardrobe._clean_url(raw) == kept


def test_a_source_the_page_cannot_link_is_said(tmp_path):
    text = (YAML.replace("    source: https://www.impawards.com/2019/x.html", "    source: http://www.example .com/x")
            .replace("          - {title: 外套, sticker: ann_coat}", "          - {title: 外套, sticker: ann_coat, source: 'http://./'}"))
    _, _, warned = _import(tmp_path, text)
    assert any("海报 duo" in w and "不是能打开的网址" in w for w in warned)
    assert any("ann/day" in w and "外套" in w and "不是能打开的网址" in w for w in warned)
    stored = json.loads((tmp_path / "data" / "wardrobe" / "film1" / "episode.json").read_text(encoding="utf-8"))
    assert next(p for p in stored["posters"] if p["id"] == "duo")["source"] == ""          # stored as the page shows it
    assert stored["characters"][0]["looks"][0]["annotations"][0]["source"] == ""


def test_an_untitled_item_is_not_warned_about_its_link(tmp_path):
    text = YAML.replace("          - {title: 裙子, id: skirt}",
                        "          - {title: 裙子, id: skirt, source: bar}\n          - {source: foo}\n          - {title: '  ', source: baz}")
    _, _, warned = _import(tmp_path, text)
    assert any("「裙子」" in w and "出处 bar 不是能打开的网址" in w for w in warned)    # a kept item is warned about
    assert not any("出处 foo" in w or "出处 baz" in w for w in warned)                 # items that are left out are not


def test_an_untitled_item_does_not_move_the_pins(tmp_path):
    """The page drops an item without a title; the import drops it too, so a pin still opens the right garment."""
    text = YAML.replace("          - {title: 外套, sticker: ann_coat}",
                        "          - {sticker: 'ann hat!'}\n          - {title: '  '}\n          - {title: 外套, sticker: ann_coat}\n"
                        "          - {title: 123, id: num}")
    _, w_dir, warned = _import(tmp_path, text)
    assert any("ann/day：第 1 件单品（ann hat!）没写 title" in w for w in warned)
    assert any("ann/day：第 2 件单品没写 title" in w for w in warned)
    assert not any("不能用" in w and "ann hat!" in w for w in warned)   # no "bad drawing name" for an item left out
    ep = wardrobe.load_episode(w_dir, "film1")
    day = ep["characters"][0]["looks"][0]
    pins = {(p["look"], day["annotations"][p["item"]]["title"]) for p in ep["posters"][0]["pins"] if p["character"] == "ann"}
    assert ("day", "外套") in pins and ("day", "裙子") in pins
    stored = json.loads((w_dir / "film1" / "episode.json").read_text(encoding="utf-8"))
    num = next(a for a in stored["characters"][0]["looks"][0]["annotations"] if a["id"] == "num")
    assert num["title"] == "123"                                  # stored as text, as the page reads it


def test_wardrobe_pin_prefers_worn_look_and_rejects_bad_anchors(tmp_path):
    """A poster pin matches any cast member's worn look before another cast member's unworn look,
    and _clean_anchor rejects bool / NaN."""
    assert wardrobe._clean_anchor([True, 0.5]) is None
    assert wardrobe._clean_anchor([float("nan"), 0.5]) is None
    assert wardrobe._clean_anchor([0.5, 0.5]) == [0.5, 0.5]
    # Give ann an unworn 'night' look with id=shared_item and bob's worn 'suit' look with id=shared_item
    text = YAML.replace(
        "      - id: day\n        annotations:\n          - {title: 外套, sticker: ann_coat}\n          - {title: 裙子, id: dress}\n",
        "      - id: day\n        annotations:\n          - {title: 外套, sticker: ann_coat}\n          - {title: 裙子, id: dress}\n"
        "      - id: night\n        annotations:\n          - {title: 墨镜(安), id: shared_item}\n",
    ).replace(
        "      - id: suit\n        annotations: [{title: 西装, id: suit}]\n",
        "      - id: suit\n        annotations: [{title: 西装, id: suit}, {title: 墨镜(鲍勃), id: shared_item}]\n",
    ).replace(
        "      - {item: suit, at: [0.7, 0.5]}\n",
        "      - {item: suit, at: [0.7, 0.5]}\n      - {item: shared_item, at: [0.65, 0.25]}\n",
    )
    _, w_dir, _ = _import(tmp_path, text)
    ep = wardrobe.load_episode(w_dir, "film1")
    pin = ep["posters"][0]["pins"][-1]
    assert pin["character"] == "bob" and pin["look"] == "suit"
