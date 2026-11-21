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
