#!/usr/bin/env python3
"""Stand-in for `agy --model ... --output-format json --json-schema ... -p=...` used by runner tests."""
import json
import os
import sys
from pathlib import Path

if len(sys.argv) >= 5 and sys.argv[1:4] == ["conversations", "clean", "-y"]:
    log = os.environ.get("FAKE_AGY_CLEAN_LOG")
    if log:
        with open(log, "a", encoding="utf-8") as f:
            for cid in sys.argv[4:]:
                f.write(cid + "\n")
    sys.exit(0)

mode = os.environ.get("FAKE_AGY_MODE", "ok")
schema = sys.argv[sys.argv.index("--json-schema") + 1]
prompt_args = [a for a in sys.argv[1:] if a.startswith("-p=")]
assert len(prompt_args) == 1, f"missing -p= argument: {sys.argv}"
prompt = prompt_args[0][3:]
conv_id = "conv-1234-abcd-5678"

if '"theme"' in schema:
    print(json.dumps({
        "conversation_id": conv_id, "status": "SUCCESS", "response": "{}",
        "structured_output": {"theme": "居家厨房指南", "tags": ["居家", "器物"]},
        "usage": {"input_tokens": 500, "output_tokens": 40},
    }, ensure_ascii=False))
    sys.exit(0)

if "paragraphs" in schema:
    assert not list(Path(".").iterdir()), "no images needed for reflow"
    n = int(prompt.split("一共 ")[1].split(" 句")[0])
    paras = [{"from": 1, "to": n, "zh": "接好的一整段，\\n读起来通顺。"}]
    print(json.dumps({
        "conversation_id": conv_id, "status": "SUCCESS", "response": "{}",
        "structured_output": {"paragraphs": paras},
        "usage": {"input_tokens": 800, "output_tokens": 120},
    }, ensure_ascii=False))
    sys.exit(0)

assert all(Path(f).exists() for f in ("page.png", "top.png", "bottom.png")), "images missing"

if mode == "quota":
    print(json.dumps({
        "conversation_id": conv_id, "status": "ERROR", "response": "",
        "error": "RESOURCE_EXHAUSTED: Gemini five-hour quota exceeded",
        "usage": {"input_tokens": 0, "output_tokens": 0},
    }))
    sys.exit(1)

if mode == "auth":
    print(json.dumps({
        "conversation_id": conv_id, "status": "ERROR", "response": "",
        "error": "UNAUTHENTICATED: please run agy login",
        "usage": {"input_tokens": 0, "output_tokens": 0},
    }))
    sys.exit(1)

if mode == "prose":
    print(json.dumps({
        "conversation_id": conv_id, "status": "SUCCESS",
        "response": "这一页写着 Not logged in，请先登录。",
        "structured_output": None,
        "usage": {"input_tokens": 1000, "output_tokens": 80},
    }, ensure_ascii=False))
    sys.exit(0)

if mode == "empty_so":
    print(json.dumps({
        "conversation_id": conv_id, "status": "SUCCESS", "response": "{}",
        "structured_output": {},
        "usage": {"input_tokens": 1000, "output_tokens": 20},
    }))
    sys.exit(0)

if mode == "error_no_status":
    print(json.dumps({"error": "reached your quota for this model"}))
    sys.exit(1)

if mode == "cut_off":
    print("\r⠋ Working...\rwarning before crash")
    print('\r{"status":"SUCCESS","structured_output":{"blocks":[{"zh":"Not logged in')
    sys.exit(1)

if mode == "plain_err":
    print("⠋ Working...\rerror: rate limit exceeded", file=sys.stderr)
    sys.exit(1)

if mode == "cut":
    print(json.dumps({
        "conversation_id": conv_id, "status": "SUCCESS", "response": "{}",
        "usage": {"input_tokens": 15000, "output_tokens": 3000, "cache_read_tokens": 10000},
        "structured_output": {
            "page_kind": "article", "page_summary": "测试\\n概要", "new_terms": [],
            "blocks": [
                {"type": "body", "bbox": [0.1, 0.1, 0.9, 0.3], "note": "", "zh": "前些天老朋友从岐阜来了。我们去了澡堂，泡进池子",
                 "ja": "先日、高校時代の友人が岐阜からやってきた。駅の近くの「春の湯」へ行って、湯船"},
                {"type": "body", "bbox": [0.1, 0.32, 0.9, 0.5], "note": "", "zh": "（接上段）在里面聊起了往事。",
                 "ja": "のなかで懐かしい話をした。"},
            ],
        },
    }, ensure_ascii=False))
    sys.exit(0)

payload = json.dumps({
    "conversation_id": conv_id, "status": "SUCCESS", "response": "{}",
    "usage": {"input_tokens": 16000, "output_tokens": 4500, "cache_read_tokens": 12000},
    "structured_output": {
        "page_kind": "article", "page_summary": "测试\\n页",
        "blocks": [{"type": "body", "bbox": [0.1, 0.1, 0.5, 0.2],
                    "ja": "テスト\\n改行", "zh": "价格950日元\\n第二行", "note": ""}],
        "new_terms": [{"ja": "テスト", "zh": "测试", "kind": "other"}],
    },
}, ensure_ascii=False)
if mode == "spinner":
    print("\r\x1b[2K⠋ Working...\r" + payload + "\r\nUpdate available")
else:
    print(payload)
