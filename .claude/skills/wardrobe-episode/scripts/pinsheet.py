"""Draw an imported episode's pins back onto its pictures, to check each one sits on its garment.

    python pinsheet.py <data_dir> <slug> <out_prefix> [--only id,id] [--per-row 3] [--width 560]

Reads <data_dir>/wardrobe/<slug>/episode.json (what the site shows, after the import), so run it after
`python -m maglens.wardrobe --data-dir <data_dir> import ...`. Each pin is drawn as a yellow dot with its
number and garment title. Pins that would overlap on the narrowest phone the site is checked at (360x780) are
listed: there a picture is at most 328px wide and min(66vh, 620px) tall, and a pin is 28px across on a poster and
24px on a still (style.css, the touch rules). Dots closer than that overlap and are hard to tap.
"""
import argparse
import json
import math
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

PHONE_W, PHONE_H = 328, 0.66 * 780   # the most a picture gets on a 360x780 phone, in px
POSTER_DOT, STILL_DOT = 28, 24        # a pin's diameter there; a still is a picture wider than 1.2:1


def font(size: int):
    for name in ("/System/Library/Fonts/Hiragino Sans GB.ttc", "/System/Library/Fonts/PingFang.ttc"):
        try:
            return ImageFont.truetype(name, size)
        except OSError:
            continue
    return ImageFont.load_default()


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("data_dir", type=Path)
    ap.add_argument("slug")
    ap.add_argument("out_prefix")
    ap.add_argument("--only", default="", help="comma-separated picture ids")
    ap.add_argument("--per-row", type=int, default=3)
    ap.add_argument("--width", type=int, default=560)
    a = ap.parse_args()

    root = a.data_dir.expanduser() / "wardrobe" / a.slug
    ep = json.loads((root / "episode.json").read_text(encoding="utf-8"))
    looks = {(c["id"], lk["id"]): lk for c in ep["characters"] for lk in c["looks"]}
    only = {x for x in a.only.split(",") if x}
    f, small = font(24), font(20)
    tiles, close = [], []
    for p in ep["posters"]:
        if only and p["id"] not in only:
            continue
        im = Image.open(root / (p.get("poster") or p["drawing"])).convert("RGB")
        shown_w = min(PHONE_W, PHONE_H * im.width / im.height)
        shown_h = shown_w * im.height / im.width
        dot = STILL_DOT if im.width / im.height > 1.2 else POSTER_DOT
        im = im.resize((a.width, round(a.width * im.height / im.width)))
        d = ImageDraw.Draw(im)
        for i, pin in enumerate(p["pins"]):
            x, y = pin["at"][0] * im.width, pin["at"][1] * im.height
            ann = looks[(pin["character"], pin["look"])]["annotations"][pin["item"]]
            d.ellipse((x - 11, y - 11, x + 11, y + 11), fill="yellow", outline="black", width=3)
            label = f"{i + 1} {ann['title']}"
            lw = d.textlength(label, font=small)
            lx = x + 14 if x + 14 + lw <= im.width else max(0, x - 14 - lw)   # flip left near the right edge
            d.text((lx, y - 14), label, fill="black", font=small, stroke_width=3, stroke_fill="white")
            for j, q in enumerate(p["pins"][:i]):
                gap = math.hypot((pin["at"][0] - q["at"][0]) * shown_w, (pin["at"][1] - q["at"][1]) * shown_h)
                if gap < dot:
                    close.append(f"{p['id']}: pins {j + 1} and {i + 1} are {gap:.0f}px apart on a phone "
                                 f"(a pin is {dot}px there)")
        d.text((8, 8), f"{p['id']} · {p['kind']}", fill="red", font=f, stroke_width=3, stroke_fill="white")
        tiles.append(im)
    if not tiles:
        raise SystemExit("no pictures matched")
    for k in range(0, len(tiles), a.per_row):
        row = tiles[k:k + a.per_row]
        out = Image.new("RGB", (sum(t.width for t in row) + 10 * (len(row) - 1), max(t.height for t in row)), "white")
        x = 0
        for t in row:
            out.paste(t, (x, 0))
            x += t.width + 10
        path = Path(f"{a.out_prefix}_{k // a.per_row}.jpg")
        path.parent.mkdir(parents=True, exist_ok=True)
        out.save(path, quality=84)
        print(path)
    print("\n".join(close) if close else "no pins overlap on a phone")


if __name__ == "__main__":
    main()
