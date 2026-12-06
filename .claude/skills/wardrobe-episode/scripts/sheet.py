"""Lay candidate pictures out on contact sheets, numbered, to pick from and to spot look-alikes.

    python sheet.py <out_prefix> <dir or file>... [--cols 6] [--tile 260] [--per-sheet 48]

Writes <out_prefix>_0.jpg, _1.jpg, ... Each tile is labelled with its number, file name and pixel size,
so a pick can be named back ("#12 s138.jpg") and a too-small picture shows up before it is chosen.
"""
import argparse
import re
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

EXTS = {".jpg", ".jpeg", ".png", ".webp"}


def natural(p: Path):
    return [int(t) if t.isdigit() else t.lower() for t in re.split(r"(\d+)", p.name)]


def font(size: int):
    for name in ("/System/Library/Fonts/Hiragino Sans GB.ttc", "/System/Library/Fonts/Helvetica.ttc"):
        try:
            return ImageFont.truetype(name, size)
        except OSError:
            continue
    return ImageFont.load_default()


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("out_prefix")
    ap.add_argument("sources", nargs="+", type=Path)
    ap.add_argument("--cols", type=int, default=6)
    ap.add_argument("--tile", type=int, default=260, help="tile width in pixels")
    ap.add_argument("--per-sheet", type=int, default=48)
    a = ap.parse_args()

    files = []
    for s in a.sources:
        if not s.exists():
            raise SystemExit(f"not found: {s}")
        files += sorted((p for p in s.iterdir() if p.suffix.lower() in EXTS), key=natural) if s.is_dir() else [s]
    if not files:
        raise SystemExit("no pictures found")
    W, H, label_h = a.tile, round(a.tile * 1.5), 34
    f = font(15)
    for k in range(0, len(files), a.per_sheet):
        chunk = files[k:k + a.per_sheet]
        rows = (len(chunk) + a.cols - 1) // a.cols
        sheet = Image.new("RGB", (a.cols * W, rows * (H + label_h)), "white")
        d = ImageDraw.Draw(sheet)
        for j, path in enumerate(chunk):
            x, y = (j % a.cols) * W, (j // a.cols) * (H + label_h)
            try:
                im = Image.open(path)
                size = f"{im.width}x{im.height}"
                im = im.convert("RGB")
                im.thumbnail((W - 8, H - 8))
                sheet.paste(im, (x + (W - im.width) // 2, y + (H - im.height) // 2))
            except OSError:
                size = "unreadable"
            d.text((x + 6, y + H + 4), f"#{k + j} {path.name}  {size}", fill="black", font=f)
        out = Path(f"{a.out_prefix}_{k // a.per_sheet}.jpg")
        out.parent.mkdir(parents=True, exist_ok=True)
        sheet.save(out, quality=85)
        print(out, len(chunk), "pictures")


if __name__ == "__main__":
    main()
