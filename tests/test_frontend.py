"""Cheap checks on web/app.js that need no browser (skipped when node is not installed)."""
import json
import shutil
import subprocess
from pathlib import Path

import pytest

APP = Path(__file__).resolve().parent.parent / "web" / "app.js"

# Evaluate the reader's state object with an empty store and print it.
SCRIPT = r"""
const src = require("fs").readFileSync(process.argv[1], "utf8");
const m = src.match(/const S = \{[\s\S]*?\n\};/);
if (!m) { console.log("null"); process.exit(0); }
const store = { get: (k, d) => d };
eval(m[0].replace("const S", "var S"));
console.log(JSON.stringify(S));
"""


@pytest.mark.skipif(not shutil.which("node"), reason="node not installed")
def test_reader_state_has_every_field():
    # A comment pasted mid-line once swallowed `data`/`polls`, and every translation failed to load.
    out = subprocess.run(["node", "-e", SCRIPT, str(APP)], capture_output=True, text=True, check=True).stdout
    state = json.loads(out)
    assert state is not None, "const S = {...} not found in app.js"
    for key in ["mag", "page", "mode", "spread", "rtl", "boxes", "selecting", "data", "polls", "fit", "zoom", "tap"]:
        assert key in state, key
    assert state["rtl"] is False and state["data"] == {} and state["polls"] == {}


# The two helpers that let several paragraphs stand behind one box on the page.
MATES = r"""
const src = require("fs").readFileSync(process.argv[1], "utf8");
eval(src.match(/const boxKey = .*\n/)[0].replace("const", "var") + src.match(/const boxMates = .*\n/)[0].replace("const", "var"));
const blocks = [{ id: "b0", bbox: [0.1, 0.1, 0.9, 0.3] }, { id: "b0.1", bbox: [0.1, 0.1, 0.9, 0.3] },
  { id: "b1", bbox: [0.1, 0.32, 0.9, 0.5] }, { id: "b1.1", bbox: [0.1, 0.32, 0.9, 0.5] }, { id: "b2", bbox: [0.1, 0.6, 0.9, 0.7] },
  { id: "b7", bbox: [0, 0, 1, 1] }, { id: "b8", bbox: [0, 0, 1, 1] }];     // two blocks the model gave no box: not one box
console.log(JSON.stringify(["b0", "b0.1", "b1.1", "b2", "b8", "nope"].map(id => boxMates(blocks, id).map(b => b.id)).concat([boxMates(undefined, "b0")])));
"""


@pytest.mark.skipif(not shutil.which("node"), reason="node not installed")
def test_paragraphs_of_one_column_share_its_box():
    out = subprocess.run(["node", "-e", MATES, str(APP)], capture_output=True, text=True, check=True).stdout
    assert json.loads(out) == [["b0", "b0.1"], ["b0", "b0.1"], ["b1", "b1.1"], ["b2"], ["b8"], [], []]
    src = APP.read_text(encoding="utf-8")
    assert "drawn.has(boxKey(b))" in src        # one box drawn for them
    assert "(box && mates.length ? mates : [id])" in src    # pointing at it lights up all of them


# Which pages are on screen together, for each setting of the 跨页 button.
PAGES = r"""
const src = require("fs").readFileSync(process.argv[1], "utf8");
const pick = re => src.match(re)[0];
var WIDE = { matches: true };
var S = { page: 0, spread: "auto", mag: { pages: 8, skip: [5], spreads: { binding: "rb", pairs: [[1, 2], [4, 6], [3, 7]] } } };
eval(pick(/const autoSpread = .*\n/).replace("const", "var") + pick(/const spreadLayout = .*\n/).replace("const", "var"));
eval(pick(/const posOf = .*\n/).replace("const", "var"));
eval(pick(/function setOrder\(\) \{[\s\S]*?\n\}/) + pick(/function visiblePages\(\) \{[\s\S]*?\n\}/));
setOrder();
const at = (p, mode, wide = true) => { S.page = p; S.spread = mode; WIDE.matches = wide; const v = visiblePages(); return [v, spreadLayout(v)]; };
console.log(JSON.stringify([at(1, "auto"), at(2, "auto"), at(3, "auto"), at(6, "auto"), at(7, "auto"), at(1, "auto", false),
  at(2, "off"), at(0, "all"), at(2, "all"), at(3, "all")]));
S.mag.spreads = null; setOrder();
console.log(JSON.stringify([at(1, "auto"), at(2, "all")]));
"""


@pytest.mark.skipif(not shutil.which("node"), reason="node not installed")
def test_pages_that_are_one_picture_are_shown_together():
    out = subprocess.run(["node", "-e", PAGES, str(APP)], capture_output=True, text=True, check=True).stdout.split("\n")
    assert json.loads(out[0]) == [
        [[1, 2], True], [[1, 2], True],     # either page of a spread opens the spread, across the window
        [[3], False],                       # an ordinary page stays a page ([3, 7] do not follow each other)
        [[4, 6], True],                     # across a page left out of the reading order
        [[7], False],
        [[1], False],                       # not on a small screen
        [[2], False],                       # 关
        [[0], False], [[1, 2], False], [[3, 4], False]]     # 全部: every two pages, side by side as before
    assert json.loads(out[1]) == [[[1], False], [[1, 2], False]]    # an issue nobody looked at: as before
    src = APP.read_text(encoding="utf-8")
    assert 'store.get("spread", false) === true ? "all" : "auto"' in src    # the old on/off setting carries over
