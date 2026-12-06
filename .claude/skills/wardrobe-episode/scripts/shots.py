"""Screenshot a film-wardrobe episode at the sizes the site must work at, with a pin picked on each picture.

    python shots.py <out_dir> --slug ouatih [--base http://127.0.0.1:8766] [--sizes d1440,phone]
                    [--pics 0,3,last | all] [--pin 0]

Needs Playwright (in the MagLens venv). For each size it saves <size>_top.png (the film and the people) and
<size>_<nn>.png for each chosen picture with pin --pin picked (the first pin when that picture has no such
pin), and prints script errors, sideways overflow (on any of the screenshots) and the picture labels.
Look at every screenshot before saying the page is fine.
"""
import argparse
import time
from pathlib import Path

from playwright.sync_api import Error as PlaywrightError
from playwright.sync_api import TimeoutError as PlaywrightTimeout
from playwright.sync_api import sync_playwright

OVERFLOW = ("(() => { const w = document.querySelector('#wardrobe'), d = document.documentElement;"
            " return (!!w && w.scrollWidth > w.clientWidth + 1) || d.scrollWidth > d.clientWidth + 1; })()")
SETTLE = ("new Promise(done => { const w = document.querySelector('#wardrobe'); let last = -1, still = 0;"
          " const t = setInterval(() => { const y = w ? w.scrollTop : 0; still = y === last ? still + 1 : 0; last = y;"
          " if (still >= 3) { clearInterval(t); done(); } }, 80); setTimeout(() => { clearInterval(t); done(); }, 2000); })")
SIZES = {   # name: (width, height, colour scheme)
    "d1440": (1440, 900, "light"), "d1280": (1280, 800, "dark"), "d1100": (1100, 800, "light"),
    "d1024": (1024, 768, "light"), "t768": (768, 1024, "light"), "phone": (375, 812, "light"),
    "android": (360, 780, "dark"),
}


def settle(page, where: str, timeout: int = 30000) -> None:
    """Wait until the pictures in the frame have loaded and the fonts are in, so a slow preview doesn't pass
    for a broken layout. The page adds its <img> tags itself, after the load event, so wait for them directly."""
    # polled from here with evaluate: the site's CSP forbids the eval that wait_for_function uses
    ready = ("[...document.querySelectorAll('#wp-frame img')].every(i => i.complete)"
             " && document.fonts.status === 'loaded'")
    end = time.monotonic() + timeout / 1000
    while not page.evaluate(ready):
        if time.monotonic() > end:
            print(f"  {where}: picture or fonts still loading after {timeout // 1000}s; the screenshot may show gaps")
            return
        page.wait_for_timeout(100)


def pick_list(spec: str, n: int | None) -> list[int]:
    """Picture numbers from --pics; with n None, only the spelling is checked."""
    picks, top = [], n if n is not None else float("inf")
    have = f"0..{n - 1}" if n is not None else "numbers"
    for x in (t.strip() for t in spec.split(",")):
        if not x:
            continue
        if x == "last":
            picks.append(n - 1 if n is not None else -1)
        elif x.isascii() and x.isdigit() and int(x) < top:
            picks.append(int(x))
        else:
            raise SystemExit(f"--pics {spec!r}: {x!r} is not a picture; use {have} or 'last', or 'all' on its own")
    if not picks:
        raise SystemExit(f"--pics {spec!r}: no pictures named")
    return picks


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("out_dir", type=Path)
    ap.add_argument("--slug", required=True)
    ap.add_argument("--base", default="http://127.0.0.1:8766", help="the preview server (default: the test copy)")
    ap.add_argument("--sizes", default="d1440,d1280,d1024,phone,android", help=f"any of {','.join(SIZES)}")
    ap.add_argument("--pics", default="0,last", help="picture numbers in page order, 'last', or 'all'")
    ap.add_argument("--pin", type=int, default=0, help="which pin to pick on each picture (0 = the first)")
    a = ap.parse_args()
    sizes = [x for x in a.sizes.split(",") if x]
    bad = [x for x in sizes if x not in SIZES]
    if bad or not sizes:
        ap.error(f"unknown size {', '.join(bad) or '(none)'}; use any of {','.join(SIZES)}")
    a.pics = a.pics.strip()
    if a.pin < 0:
        ap.error("--pin counts from 0")
    if a.pics != "all":
        pick_list(a.pics, None)   # catch a typo before the browser starts; the real count is checked per page
    a.out_dir.mkdir(parents=True, exist_ok=True)

    labels = []
    with sync_playwright() as p:
        browser = p.chromium.launch()
        for name in sizes:
            w, h, scheme = SIZES[name]
            touch = w < 800
            page = browser.new_page(viewport={"width": w, "height": h}, color_scheme=scheme,
                                    device_scale_factor=2 if touch else 1, has_touch=touch, is_mobile=touch)
            thrown, console = [], []   # the page scripts' own exceptions; errors logged to the console
            page.on("pageerror", lambda e: thrown.append(str(e)))
            page.on("console", lambda m: m.type == "error" and console.append(m.text))
            try:
                page.goto(f"{a.base}/#/wardrobe/{a.slug}", wait_until="domcontentloaded")
            except PlaywrightTimeout:
                raise SystemExit(f"{name}: {a.base} did not answer in time; is the preview busy or stuck?")
            except PlaywrightError as e:
                raise SystemExit(f"{name}: nothing at {a.base}: start the preview first ({str(e).splitlines()[0]})")
            try:
                page.wait_for_selector("#wp-frame", timeout=15000)
            except PlaywrightTimeout:
                raise SystemExit(f"{name}: episode {a.slug!r} did not show on {a.base} (wrong slug, or not imported there?)"
                                 + (f"; script errors: {thrown}" if thrown else "")
                                 + (f"; console: {console}" if console else ""))
            settle(page, f"{name} top")
            page.wait_for_timeout(800)
            n = page.evaluate("WD.boards.length")   # the page's own list (a one-picture episode has no rail)
            if n == 0:
                raise SystemExit(f"{name}: the page shows no pictures for {a.slug}; check the import's messages"
                                 + (f" (script errors: {thrown})" if thrown else "")
                                 + (f" (console: {console})" if console else ""))
            labels = page.evaluate("WD.boards.map(b => b.label || b.id)")
            picks = list(range(n)) if a.pics == "all" else pick_list(a.pics, n)   # before any screenshot
            picks = list(dict.fromkeys(picks))   # 0,last on a one-picture episode is one picture
            page.screenshot(path=str(a.out_dir / f"{name}_top.png"))
            overflow = page.evaluate(OVERFLOW)
            for i in picks:
                page.evaluate(f"wardrobeShowPoster({i})")   # the page picks the picture's first pin itself
                page.wait_for_timeout(450)
                settle(page, f"{name} picture {i}")
                page.evaluate("document.querySelector('#wx').scrollIntoView()")
                page.wait_for_timeout(200)
                # the pins the episode lists for this picture, and the buttons the page really drew
                # (an old figure-only episode has no posters: its list is the drawn one, so this is loose there)
                listed, drawn = page.evaluate(f"""[WD.current.posters?.[{i}]?.pins?.length ?? WD.boards[{i}].pins.length,
                    [...document.querySelectorAll('#wp-frame .w-pin')].map(b => +b.dataset.wpin)]""")
                if len(drawn) < listed:
                    print(f"  {name} picture {i}: only {len(drawn)} of its {listed} pins are drawn;"
                          " check that each pin's item names a garment of that look in episode.yaml")
                clicked, want = False, a.pin
                if drawn and want not in drawn:
                    print(f"  {name} picture {i}: no pin {want} (drawn: {drawn}); picking pin {drawn[0]} instead")
                    want = drawn[0]
                pin = page.query_selector(f'#wp-frame .w-pin[data-wpin="{want}"]') if drawn else None
                if not drawn:
                    print(f"  {name} picture {i}: no pins on this picture")
                elif pin is not None:
                    try:
                        pin.click(timeout=5000)
                        clicked = True
                        page.wait_for_timeout(400)
                    except PlaywrightError as e:
                        if not isinstance(e, PlaywrightTimeout) and not ("attached" in str(e) or "detached" in str(e)):
                            raise SystemExit(f"{name} picture {i}: clicking pin {want} broke the page: "
                                             f"{str(e).splitlines()[0]}" + (f"; script errors: {thrown}" if thrown else "")
                                             + (f"; console: {console}" if console else ""))
                        # covered, off screen, or redrawn as it was clicked: say so and go on
                        print(f"  {name} picture {i}: could not click pin {want}: {str(e).splitlines()[0]}")
                else:
                    print(f"  {name} picture {i}: pin {want} not found on the page (redrawn, or not drawn); nothing picked")
                if touch and clicked:   # a pick on a phone scrolls the card into view itself, smoothly
                    page.evaluate(SETTLE)
                else:
                    page.evaluate("document.querySelector('#wx').scrollIntoView()")
                    page.wait_for_timeout(150)
                page.screenshot(path=str(a.out_dir / f"{name}_{i:02d}.png"))
                overflow = overflow or page.evaluate(OVERFLOW)
            print(f"{name} {w}x{h} {scheme}: errors={(thrown + console) or 'none'} sideways-overflow={overflow}")
            page.close()
        browser.close()
    print("pictures in page order:", " | ".join(f"{i} {t}" for i, t in enumerate(labels)))
    print("saved to", a.out_dir)


if __name__ == "__main__":
    main()
