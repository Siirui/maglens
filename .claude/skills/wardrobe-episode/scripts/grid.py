"""Draw a 5% grid over a picture so pin positions can be read off it (0-1 fractions of width and height).

    python grid.py <picture> <out.jpg> [--height 900]

Red lines every 10% (labelled 10..90), pink lines in between. Read a garment's centre as e.g. x 0.35, y 0.62.
"""
import argparse
from pathlib import Path

from PIL import Image, ImageDraw


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("picture", type=Path)
    ap.add_argument("out", type=Path)
    ap.add_argument("--height", type=int, default=900, help="output height in pixels (default 900)")
    a = ap.parse_args()

    im = Image.open(a.picture).convert("RGB")
    im = im.resize((round(im.width * a.height / im.height), a.height))
    d = ImageDraw.Draw(im)
    for i in range(1, 20):
        x, y, major = im.width * i / 20, im.height * i / 20, i % 2 == 0
        col = (255, 0, 0) if major else (255, 170, 170)
        d.line([(x, 0), (x, im.height)], fill=col, width=1)
        d.line([(0, y), (im.width, y)], fill=col, width=1)
        if major:
            for at, label in (((x + 3, 3), f"{i * 5}"), ((3, y + 3), f"{i * 5}")):
                d.text(at, label, fill=(255, 255, 0), stroke_width=2, stroke_fill=(0, 0, 0))
    a.out.parent.mkdir(parents=True, exist_ok=True)
    im.save(a.out, quality=90)
    print(a.out, im.size)


if __name__ == "__main__":
    main()
