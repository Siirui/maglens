#!/usr/bin/env python3
"""Stand-in for `claude -p --output-format json --json-schema ...` used by the runner tests."""
import json, os, sys
from pathlib import Path

mode = os.environ.get("FAKE_CLAUDE_MODE", "ok")
assert all(Path(f).exists() for f in ("page.png", "top.png", "bottom.png")), "images missing"
if mode == "limit":
    print(json.dumps({"type": "result", "is_error": True, "api_error_status": 429,
                      "result": "Claude AI usage limit reached"}))
    sys.exit(1)
if mode == "limit_then_notice":     # something printed after the result must not hide it
    print(json.dumps({"type": "result", "is_error": True, "api_error_status": 429,
                      "result": "You've hit your 5-hour limit"}))
    print("A new version is available")
    sys.exit(1)
if mode == "auth_after_warning":    # a long warning on stderr, the notice on stdout
    print("(node:1) DeprecationWarning: " + "x" * 400, file=sys.stderr)
    print("Invalid API key · Please run /login")
    sys.exit(1)
if mode == "error_object":          # an API error object where the result should be
    print(json.dumps({"type": "error", "error": {"type": "authentication_error",
                                                  "message": "OAuth token has expired"}}))
    sys.exit(1)
if mode == "limit_unflagged":   # a notice from the CLI that is not marked as an error: no status, no cost
    print(json.dumps({"type": "result", "subtype": "success", "is_error": False,
                      "result": "Claude AI usage limit reached|1763600000"}))
    sys.exit(0)
if mode == "auth":      # what `claude -p` answered for two days in November 2026
    print(json.dumps({"type": "result", "is_error": True,
                      "result": "Failed to authenticate: OAuth session expired and could not be refreshed"}))
    sys.exit(1)
if mode == "auth_plain":    # no JSON at all, just the notice
    print("Invalid API key · Please run /login")
    sys.exit(1)
if mode == "prose":         # the model answered in words instead of the schema, quoting the page
    print(json.dumps({"type": "result", "subtype": "success", "is_error": False, "total_cost_usd": 0.004,
                      "result": "这一页是一个网站截图，写着 Not logged in，请先登录。"}))
    sys.exit(0)
if mode == "cut_off":       # killed while writing its result: half a JSON line that quotes the page
    print("a warning before the result")
    print('{"type": "result", "is_error": false, "structured_output": {"blocks": [{"zh": "Not logged in')
    sys.exit(1)
if mode == "bare_string":   # valid JSON on the last line, but not a result
    print('"Please run /login"')
    sys.exit(1)
sep = "\u2028" if mode == "u2028" else ""     # JSON may carry this raw; str.splitlines() breaks on it
print("a warning before the result")
print(json.dumps({
    "type": "result", "subtype": "success", "is_error": False, "total_cost_usd": 0.0071,
    "usage": {"input_tokens": 4, "cache_read_input_tokens": 4000, "cache_creation_input_tokens": 16000,
              "output_tokens": 7000},
    "modelUsage": {"claude-haiku-5-5": {"costUSD": 0.0071}},
    "structured_output": {"page_kind": "article", "page_summary": "测试页",
                          "blocks": [{"type": "body", "bbox": [0.1, 0.1, 0.5, 0.2], "ja": "テスト",
                                      "zh": "价格950日元", "note": sep and "Not logged in" + sep}],
                          "new_terms": [{"ja": "テスト", "zh": "测试", "kind": "other"}]},
}, ensure_ascii=False))
