"""Translate whole magazines in the background through Claude Code (`claude -p`) or Antigravity (`agy -p`).

This path needs no API key: each page is one CLI call running under the user's own subscription
(Claude Code by default, or `--cli agy` for Antigravity models such as Gemini Hydrogen / Sonnet).

    python -m maglens.cli_runner --series popeye --model haiku                  # 杂志目录默认读 config.toml
    python -m maglens.cli_runner --cli agy --model gemini-4-hydrogen-medium     # 走 Antigravity CLI

Magazines are processed newest issue first, one at a time; pages within an issue run
concurrently. Progress is written to the shared SQLite DB (the web UI picks it up) and to
<data_dir>/runner.json. Machine-readable events go to stdout, one per line:

    MAG_START <title> | todo=<n>
    MAG_DONE  <title> | done=<d>/<pages> errors=<e> cost=$<c> time=<mm:ss>
    PAUSED    <title> p<n>: <reason> | <what happens next>
    ALL_DONE  done=<d>/<pages> cost=$<c>

`--tags` asks, for every finished issue without them, for a theme line and a few tags for the shelf
(maglens.tags): one call per issue, from what is already translated; nothing is read from the pages again.

`--reflow` goes over the pages already translated instead: where running text was cut at the end of a
column (see reflow.py) it asks, in a small call without images, how the paragraphs really go. The answers
are kept in <data_dir>/reflow/ (REFLOW_START / REFLOW_DONE lines, progress in <data_dir>/reflow.json);
`python -m maglens.reflow` then puts them into the pages. New pages get this as part of their translation.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

from . import library, prompts, reflow, render, tags
from .config import load_config
from .extract import coverage, finish_page, text_layer_usable
from .store import Store

CLI_PASS = "cli"
CALL_TIMEOUT = 600  # seconds of wall-clock time per CLI call
LIMIT_PAT = re.compile(
    r"usage limit|rate.?limit|hit your limit|limit reached|spend limit|(?:http|status|code|error)\D{0,10}429(?!\d)|overloaded"
    r"|quota.{0,40}(?:exceeded|exhausted|limit|reached)|(?:exceeded|exhausted|reached|out of).{0,20}quota"
    r"|resource.?exhausted|too many requests",
    re.I,
)
# The login the CLI runs under has expired. Nothing is wrong with the page and retrying at once
# cannot help: wait like for a limit, until the user has logged in again.
AUTH_PAT = re.compile(
    r"failed to authenticate|oauth (session|token)\b.{0,40}(expired|revoked|invalid)"
    r"|authentication_error|not logged in|invalid api key|please run /login"
    r"|unauthenticated|please run [`'\"]?agy login[`'\"]?",
    re.I,
)
CONV_ID_PAT = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{7,127}$")
_ANSI_CSI = re.compile(r"\x1b\[[0-9;?]*[ -/]*[@-~]")


class LimitError(RuntimeError):
    """Plan / spend / rate limit: pause everything and retry later."""


class LoginError(LimitError):
    """Expired login: paused the same way, but only the user logging in again ends it."""


class PageError(RuntimeError):
    answered = False    # True: the model replied (just not with a usable page), so the login and plan are in order


def failure(text: str, status=None, own: bool = True) -> RuntimeError:
    """The exception for a failed CLI call (`claude -p` or `agy -p`). `own` is False when the words are a
    reply the model wrote (a result without structured output), which may quote anything on the page:
    those are never read as a login or limit error unless an HTTP status says so. When `own` is True,
    CLI notices are searched across the full text (no middle blind spot); the message kept is the first
    300 characters."""
    seen = " ".join(text.split())
    msg = seen[:300]
    if status == 401 or (own and AUTH_PAT.search(seen)):
        return LoginError(msg)
    if status in (429, 529) or (own and LIMIT_PAT.search(seen)):
        return LimitError(msg)
    return PageError(msg)


def _cr_tail(line: str) -> str:
    """Keep the final non-empty carriage-return segment of a terminal line, stripping ANSI CSI escapes."""
    parts = [_ANSI_CSI.sub("", p) for p in line.split("\r")]
    parts = [p for p in parts if p.strip()]
    return parts[-1].lstrip() if parts else ""


def _unescape_newlines(obj):
    """Gemini structured output occasionally double-escapes line breaks as literal `\\n`."""
    if isinstance(obj, str):
        return obj.replace("\\n", "\n")
    if isinstance(obj, list):
        return [_unescape_newlines(x) for x in obj]
    if isinstance(obj, dict):
        return {k: _unescape_newlines(v) for k, v in obj.items()}
    return obj


def page_prompt(mag: dict, n: int, glossary: list[dict], prev_summary: str | None,
                text_layer: str | None, cli: str = "claude") -> str:
    base = prompts.main_user_text(text_layer=text_layer, glossary=glossary, prev_summary=prev_summary,
                                  title=mag["title"], page_no=n + 1, total=mag["pages"])
    tool = "Read" if cli == "claude" else "read_file"
    return (base + f"\n\n请先用 {tool} 工具依次查看当前目录下的三张图：page.png（整页）、"
            "top.png（上半部 y 0–0.55 的放大图）、bottom.png（下半部 y 0.45–1 的放大图）。"
            "放大图只用来看清小字，bbox 一律按整页 0–1 坐标给出。然后按 JSON schema 输出这一页全部文本块。")


class Runner:
    def __init__(self, cfg, store: Store, model: str, concurrency: int, claude_bin: str, cli: str = "claude"):
        if cli not in ("claude", "agy"):
            raise ValueError(f"unsupported cli backend: {cli}")
        self.cfg, self.store, self.model, self.cli = cfg, store, model, cli
        self.concurrency, self.claude = concurrency, claude_bin
        self.status_file = cfg.data_dir / "runner.json"
        self.lock = threading.RLock()   # write_status takes it too, also from inside a locked section
        self.clean_lock = threading.Lock()
        self._clean_queue: list[str] = []
        self._batch_clean = False
        self._probe_lock = threading.Lock()
        self.pause_until = 0.0
        self.limit_pause = 15 * 60  # seconds to wait after hitting a plan limit
        self.pause_reason = None    # "limit" / "login" from the first pause until a page succeeds after it
        self.stop = False
        self.started = time.time()
        self.run_done = 0
        self.run_cost = 0.0
        self.state = {"pid": os.getpid(), "state": "starting", "cli": cli, "model": model,
                      "concurrency": concurrency, "started": self.started}
        self.schema = json.dumps(prompts.PAGE_SCHEMA, ensure_ascii=False)
        self.reflow_schema = json.dumps(reflow.SCHEMA, ensure_ascii=False)
        self.tags_schema = json.dumps(tags.SCHEMA, ensure_ascii=False)
        self.gone: set = set()      # `--reflow`: the pages dealt with in this run
        self.tagged = 0             # issues given a theme line and tags (not pages: kept out of run_done)

    # ------------------------------------------------------------------ status
    def emit(self, line: str):
        print(line, flush=True)

    def write_status(self, **kw):
        with self.lock:
            self.state.update(kw)
            elapsed = time.time() - self.started
            self.state.update(run_done=self.run_done, run_cost=round(self.run_cost, 4),
                              elapsed=round(elapsed), updated=time.time())
            remaining = self.state.get("remaining_pages")
            if self.run_done >= 3 and remaining is not None:
                self.state["eta_sec"] = round(elapsed / self.run_done * remaining)
            self.status_file.parent.mkdir(parents=True, exist_ok=True)
            fd, tmp = tempfile.mkstemp(prefix=self.status_file.name + ".", suffix=".tmp", dir=self.status_file.parent)
            try:
                with os.fdopen(fd, "w", encoding="utf-8") as f:
                    json.dump(self.state, f, ensure_ascii=False)
                os.replace(tmp, self.status_file)
            except BaseException:
                Path(tmp).unlink(missing_ok=True)
                raise

    def remaining(self, order: list[dict]) -> int:
        n = 0
        for m in order:
            st = self.store.page_statuses(m["id"])
            n += sum(1 for p in range(m["pages"]) if st.get(p) != "done")
        return n

    # ------------------------------------------------------------------ one page
    def _run_cmd(self, cmd: list[str], workdir: Path) -> tuple[int, str, str]:
        # Wall-clock timeout: subprocess's own timeout uses a monotonic clock that stops while the
        # Mac sleeps, so a connection that died during sleep could hang forever. start_new_session lets us
        # kill the entire process group (sandboxed child processes too) without leaving orphans.
        with (tempfile.TemporaryFile("w+", encoding="utf-8", errors="replace") as fo,
              tempfile.TemporaryFile("w+", encoding="utf-8", errors="replace") as fe):
            proc = subprocess.Popen(cmd, cwd=workdir, stdin=subprocess.DEVNULL, stdout=fo, stderr=fe,
                                    text=True, encoding="utf-8", errors="replace", start_new_session=True)
            deadline = time.time() + CALL_TIMEOUT
            while True:
                try:
                    proc.wait(timeout=1)
                    break
                except subprocess.TimeoutExpired:
                    if time.time() > deadline or self.stop:
                        try:
                            os.killpg(proc.pid, signal.SIGKILL)
                        except OSError:
                            proc.kill()
                        proc.wait()
                        raise PageError(f"{self.cli} -p timed out after {CALL_TIMEOUT // 60} min"
                                        if not self.stop else "stopped")
            fo.seek(0); fe.seek(0)
            return proc.returncode, fo.read(), fe.read()

    def _run_agy_clean(self, ids: list[str]):
        if not ids:
            return
        try:
            subprocess.run([self.claude, "conversations", "clean", "-y", *ids],
                           stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                           stderr=subprocess.DEVNULL, timeout=30)
        except Exception:  # noqa: BLE001 - best-effort disk cleanup, never worth failing a page
            pass

    def _flush_agy_clean(self):
        with self.clean_lock:
            batch = self._clean_queue[:]
            self._clean_queue.clear()
        if batch:
            self._run_agy_clean(batch)

    def _clean_agy_conversation(self, conv_id: str | None):
        if not isinstance(conv_id, str) or not CONV_ID_PAT.match(conv_id):
            return
        with self.clean_lock:
            if not self._batch_clean:
                self._run_agy_clean([conv_id])
                return
            self._clean_queue.append(conv_id)
            if len(self._clean_queue) < 20:
                return
            batch = self._clean_queue[:]
            self._clean_queue.clear()
        self._run_agy_clean(batch)

    def call_agy(self, workdir: Path, prompt: str, system: str = prompts.SYSTEM, schema: str | None = None) -> dict:
        full_prompt = f"{system}\n\n---\n\n{prompt}" if system else prompt
        cmd = [self.claude, "--model", self.model, "--output-format", "json",
               "--disable-slash-commands", "--sandbox",
               "--json-schema", schema or self.schema, f"-p={full_prompt}"]
        rc, proc_out, proc_err = self._run_cmd(cmd, workdir)
        out_lines = [_cr_tail(ln) for ln in proc_out.split("\n")]
        err_lines = [_cr_tail(ln) for ln in proc_err.split("\n")]
        res = {}
        for tail in reversed(out_lines):
            if tail.startswith("{"):
                try:
                    res = json.loads(tail)
                except ValueError:
                    continue
                if isinstance(res, dict) and ("status" in res or "error" in res):
                    break
                res = {}
        conv_id = res.get("conversation_id") if isinstance(res, dict) else None
        try:
            if not res:
                plain = "\n".join(ln for ln in out_lines if ln and not ln.startswith("{"))
                err_plain = "\n".join(ln for ln in err_lines if ln)
                said = "\n".join(t for t in (err_plain, plain) if t)
                if not said:
                    # Fallback if CLI emitted a non-standard JSON error object (e.g. {"code": 429, "message": ...})
                    raw_out = "\n".join(ln for ln in out_lines if ln)
                    said = raw_out[:600]
                raise failure(said or f"exit {rc}")
            status = res.get("status")
            so = res.get("structured_output")
            if status != "SUCCESS" or not isinstance(so, dict) or not so:
                u = res.get("usage") if isinstance(res.get("usage"), dict) else {}
                text = str(res.get("error") or res.get("response") or status or "no structured output")
                own = (status != "SUCCESS") or bool(res.get("error")) or not u.get("output_tokens")
                err = failure(text, own=own)
                if isinstance(err, PageError):
                    err.answered = not own
                raise err
            u = res.get("usage") if isinstance(res.get("usage"), dict) else {}
            return {
                "structured_output": _unescape_newlines(so),
                "total_cost_usd": 0.0,
                "modelUsage": {self.model: {}},
                "usage": {
                    # agy's input_tokens already includes cache_read_tokens
                    "input_tokens": u.get("input_tokens") or 0,
                    "cache_read_input_tokens": 0,
                    "cache_creation_input_tokens": 0,
                    "output_tokens": u.get("output_tokens") or 0,
                },
            }
        finally:
            self._clean_agy_conversation(conv_id)

    def call_claude(self, workdir: Path, prompt: str, system: str = prompts.SYSTEM, schema: str | None = None,
                    tools: str = "Read") -> dict:
        if self.cli == "agy":
            return self.call_agy(workdir, prompt, system=system, schema=schema)
        cmd = [self.claude, "-p", "--model", self.model,
               "--tools", tools, *(["--allowedTools", tools] if tools else []),
               "--system-prompt", system, "--json-schema", schema or self.schema,
               "--output-format", "json", "--no-session-persistence", "--strict-mcp-config",
               "--max-budget-usd", "0.25", prompt]
        rc, proc_out, proc_err = self._run_cmd(cmd, workdir)
        out = proc_out.strip()
        # The result is the last line of stdout that is a JSON object; a notice printed after it must not
        # hide it. Split at "\n" only: splitlines() would also break the JSON at a U+2028 inside a block.
        res = {}
        for ln in reversed(out.split("\n")):
            if ln.lstrip().startswith("{"):
                try:
                    res = json.loads(ln)
                except ValueError:
                    continue        # cut off half-way
                if isinstance(res, dict) and res.get("type") in ("result", "error"):
                    break
                res = {}            # some other event (session info, …): not what the call came to
        if not res:
            # No result at all: go by what it printed. Lines of JSON on stdout (a result cut off half-way)
            # hold the page's text, not a message from the CLI, so those are left out unless nothing else exists.
            plain = "\n".join(ln for ln in out.split("\n") if not ln.lstrip().startswith("{"))
            said = "\n".join(t for t in (proc_err.strip(), plain.strip()) if t)    # a warning on stderr
            if not said and out and not any(k in out for k in ('"blocks"', '"structured_output"')):
                said = out[:600]
            raise failure(said or f"exit {rc}")                                    # must not hide stdout
        if res.get("is_error") or not res.get("structured_output"):
            if res["type"] == "error":      # an API error object instead of a result: its kind and message
                err = res.get("error") if isinstance(res.get("error"), dict) else {}
                text = f"{err.get('type', 'error')}: {err.get('message', '')}"
            else:
                text = str(res.get("result") or res.get("subtype") or "no structured output")
            # A reply the model wrote always costs something; a result at no cost is the CLI's own message
            # (the login notice never reaches the model), whether or not it is flagged as an error.
            own = bool(res.get("is_error")) or not res.get("total_cost_usd")
            err = failure(text, res.get("api_error_status"), own=own)
            if isinstance(err, PageError):
                err.answered = not own      # an error result (connection, 5xx) never reached the model
            raise err
        return res

    def do_page(self, mag: dict, n: int):
        path = Path(mag["path"])
        spans = render.text_spans(path, n)
        usable = text_layer_usable(spans)
        layer = "\n".join(s["text"] for s in spans) if usable else None
        prev = self.store.page(mag["id"], n - 1) if n > 0 else None
        prev_summary = ((prev or {}).get("data") or {}).get("page_summary") if prev else None
        glossary = self.store.glossary(mag["series"])
        self.store.set_status(mag["id"], n, "running")

        work_root = self.cfg.data_dir / "cli_work"
        work_root.mkdir(parents=True, exist_ok=True)
        workdir = Path(tempfile.mkdtemp(prefix=f"p{n:04d}_", dir=work_root))
        try:
            (workdir / "page.png").write_bytes(render.render_png(path, n, 2000))
            (workdir / "top.png").write_bytes(render.render_png(path, n, 2000, clip=(0, 0, 1, 0.55)))
            (workdir / "bottom.png").write_bytes(render.render_png(path, n, 2000, clip=(0, 0.45, 1, 1)))
            t0 = time.time()
            res = self.call_claude(workdir, page_prompt(mag, n, glossary, prev_summary, layer, self.cli))
        finally:
            shutil.rmtree(workdir, ignore_errors=True)

        data = res["structured_output"]
        blocks, terms = data.get("blocks", []), data.get("new_terms", [])
        cov = coverage(spans, blocks)[0] if usable else None
        page = finish_page(self.cfg, data, blocks, terms, [CLI_PASS], cov, usable)
        cost = float(res.get("total_cost_usd") or 0)
        model = next(iter(res.get("modelUsage") or {}), self.model)
        u = res.get("usage") or {}
        engine = "claude-code" if self.cli == "claude" else "agy"
        page["meta"].update(engine=engine, seconds=round(time.time() - t0, 1), usage=[{
            "model": model, "in": (u.get("input_tokens") or 0) + (u.get("cache_read_input_tokens") or 0)
            + (u.get("cache_creation_input_tokens") or 0), "out": u.get("output_tokens"), "cost": round(cost, 5)}])
        try:    # running text cut at the end of a column: a second, small call puts the paragraphs together
            # (with the names this page itself brought in: they are not in the glossary yet)
            answer, more = self.rejoin(mag, n, page, glossary + [t for t in terms if isinstance(t, dict)
                                                                 and t.get("ja") and t.get("zh")])
            cost += more
            if answer:
                reflow.apply(page, answer, self.cfg.cny_rate if self.cfg.show_cny else None)
        except Exception as e:  # noqa: BLE001 - the page stands without it (a limit shows at the next page)
            if not self.stop:   # ... and is not marked as looked at: `--reflow` asks again another time
                self.emit(f"REFLOW_LATER {mag['title']} p{n + 1}: {type(e).__name__}: {e}"[:300])
        self.store.add_terms(mag["series"], terms)
        self.store.save_page(mag["id"], n, page, cost, model, prompts.PROMPT_VERSION)
        with self.lock:
            self.run_done += 1
            self.run_cost += cost

    def rejoin(self, mag: dict, n: int, data: dict, glossary: list[dict], had: dict | None = None):
        """Ask how the paragraphs of a page go whose running text may have been cut, and keep the answer.
        -> (the answer, what it cost); (None, 0.0) when there is nothing to ask."""
        q = reflow.todo(data, had)
        if not q:
            return None, 0.0
        blocks, found, k = q
        work_root = self.cfg.data_dir / "cli_work"
        work_root.mkdir(parents=True, exist_ok=True)
        workdir = Path(tempfile.mkdtemp(prefix=f"r{n:04d}_", dir=work_root))
        try:
            res = self.call_claude(workdir, reflow.ask_text(blocks, found, glossary, mag["title"], n + 1),
                                   system=prompts.REFLOW_SYSTEM, schema=self.reflow_schema, tools="")
        finally:
            shutil.rmtree(workdir, ignore_errors=True)
        answer = res["structured_output"]
        with self.lock:
            reflow.keep(reflow.cache_of(self.cfg.data_dir, mag["id"]), n, k, answer)
        return answer, float(res.get("total_cost_usd") or 0)

    def ask_page(self, mag: dict, n: int, had: dict | None = None):
        """`--reflow`: one page already translated. Only the answer is kept; the page is not touched."""
        row = self.store.page(mag["id"], n)
        answer, cost = None, 0.0
        if row and row["status"] == "done":
            answer, cost = self.rejoin(mag, n, row["data"], self.store.glossary(mag["series"]), had)
        with self.lock:
            self.run_done += answer is not None     # pages asked, not pages gone through
            self.run_cost += cost
            self.gone.add((mag["id"], n))

    def page_worker(self, mag: dict, n: int, errors: list, work=None):
        """`work`: what to do with the page instead of translating it (it is then not marked as failed when
        that does not work out: it is a finished page)."""
        # A plan limit or an expired login is not the page's fault: wait it out (retrying every 15 min, for
        # as long as it takes) without using up the page's attempts, so neither leaves holes in an issue.
        failures = 0
        while True:
            while time.time() < self.pause_until and not self.stop:
                time.sleep(5)
            if self.stop:
                return
            # After a pause expires, probe with one worker first so all workers don't stampede an exhausted quota.
            probing = self.pause_reason is not None and time.time() >= self.pause_until
            if probing:
                self._probe_lock.acquire()
            try:
                if probing:
                    if time.time() < self.pause_until or self.stop:
                        continue
                    if self.pause_reason is None:  # another worker already proved quota/login is back
                        self._probe_lock.release()
                        probing = False
                (work or self.do_page)(mag, n)
            except LimitError as e:
                login = isinstance(e, LoginError)
                with self.lock:
                    fresh = time.time() >= self.pause_until
                    if fresh:
                        self.pause_until = time.time() + self.limit_pause
                    # one report per pause; a login error during a limit's pause takes over, because
                    # that one needs the user
                    if fresh or (login and self.pause_reason != "login"):
                        self.pause_reason = "login" if login else "limit"
                        mins = round(self.limit_pause / 60)
                        who = "Claude Code" if self.cli == "claude" else "Antigravity (agy login)"
                        self.emit(f"PAUSED    {mag['title']} p{n + 1}: {e} | " + (
                            f"log in to {who} again; checking every {mins} min" if login
                            else f"retry in {mins} min"))
                        self.write_status(state="paused", last_error=str(e), resume_at=self.pause_until,
                                          pause_reason=self.pause_reason)
            except Exception as e:  # noqa: BLE001 - keep the run going, record the page as failed
                if self.stop:       # killed by the stop, not a failure of the page
                    return
                if getattr(e, "answered", False):   # the page's own failure: the call itself got through
                    self.resumed()                  # (a timeout or a render error says nothing about that)
                failures += 1
                if failures == 3:
                    if not work:
                        self.store.set_status(mag["id"], n, "error", f"{type(e).__name__}: {e}"[:500])
                    errors.append(n)
                    self.write_status(last_error=f"{mag['title']} p{n + 1}: {e}"[:300])
                    return
                time.sleep(10)
            else:                   # done; outside the try, so a failed status write is not the page's failure
                self.resumed()
                return
            finally:
                if probing:
                    self._probe_lock.release()

    def resumed(self):
        """A call got past the limit or the login check: a pause that has run out is over. (A page that was
        already in flight when the pause began ends nothing.)"""
        with self.lock:
            if self.pause_reason is not None and time.time() >= self.pause_until:
                self.pause_reason = None    # say so right away, in the same step as deciding it
                try:
                    self.write_status(state="running", resume_at=None, pause_reason=None)
                except OSError:             # the status file is for the progress bar: never worth a page
                    pass

    # ------------------------------------------------------------------ run
    def run(self, order: list[dict]):
        rem_start = self.remaining(order)
        self.write_status(state="running", order=[{"id": m["id"], "title": m["title"]} for m in order],
                          remaining_pages=rem_start)
        self._batch_clean = True
        try:
            for mag in order:
                if self.stop:
                    break
                st = self.store.page_statuses(mag["id"])
                todo = [p for p in range(mag["pages"]) if st.get(p) != "done"]
                if not todo:
                    continue
                t0, cost0, errors = time.time(), self.run_cost, []
                self.emit(f"MAG_START {mag['title']} | todo={len(todo)}")
                with self.lock:     # a pause the last issue ended in is reported again if it is still on
                    self.pause_reason = None
                    self.write_status(state="running", resume_at=None, pause_reason=None,
                                      current={"id": mag["id"], "title": mag["title"], "pages": mag["pages"]})
                with ThreadPoolExecutor(self.concurrency) as pool:
                    futs = [pool.submit(self.page_worker, mag, n, errors) for n in todo]
                    for f in as_completed(futs):
                        f.result()
                        with self.lock:     # still paused until a page gets through (page_worker says when)
                            waiting = time.time() < self.pause_until or self.pause_reason is not None
                            remaining = max(0, rem_start - self.run_done)
                            self.write_status(state="paused" if waiting else "running", remaining_pages=remaining)
                done = sum(1 for s in self.store.page_statuses(mag["id"]).values() if s == "done")
                mins, secs = divmod(int(time.time() - t0), 60)
                self.emit(f"MAG_DONE  {mag['title']} | done={done}/{mag['pages']} errors={len(errors)} "
                          f"cost=${self.run_cost - cost0:.2f} time={mins}:{secs:02d}")
                self.tag_if_finished(mag)
                self._flush_agy_clean()
            total = sum(1 for m in order for s in self.store.page_statuses(m["id"]).values() if s == "done")
            pages = sum(m["pages"] for m in order)
            self.write_status(state="stopped" if self.stop else "done", current=None, resume_at=None,
                              pause_reason=None, remaining_pages=self.remaining(order))
            self.emit(f"ALL_DONE  done={total}/{pages} cost=${self.run_cost:.2f}")
        finally:
            self._batch_clean = False
            self._flush_agy_clean()


    def tag_if_finished(self, mag: dict):
        """A freshly finished issue gets its theme line and tags for the shelf right away (one more call), so a
        new issue never shows up untagged. Best effort: a failure here leaves it to the next `--tags` run."""
        full = next((m for m in self.store.magazines() if m["id"] == mag["id"]), None)
        if self.stop or not full or not tags.todo(self.store, [full]):
            return
        errors: list = []
        try:
            self.page_worker(full, 0, errors, lambda m, _n: self.tag_issue(m))
        except Exception as e:  # noqa: BLE001 - never worth stopping a translation run
            errors.append(e)
        if errors:  # (page_worker has tried three times)
            self.emit(f"TAGS_FAIL {mag['title']} | no theme / tags yet: python -m maglens.cli_runner --tags")

    def tag_issue(self, mag: dict):
        """`--tags`: ask about one issue and keep the answer (a wrong one is asked again, as a failed page is)."""
        work_root = self.cfg.data_dir / "cli_work"
        work_root.mkdir(parents=True, exist_ok=True)
        workdir = Path(tempfile.mkdtemp(prefix="tags_", dir=work_root))
        try:
            res = self.call_claude(workdir, tags.ask_text(mag, tags.material(self.store, mag)),
                                   system=tags.SYSTEM, schema=self.tags_schema, tools="")
        finally:
            shutil.rmtree(workdir, ignore_errors=True)
        cost = float(res.get("total_cost_usd") or 0)
        with self.lock:
            self.run_cost += cost
        ok = tags.check(res.get("structured_output"))
        if not ok:  # the model answered (the call got through): a pause before it is over
            err = PageError(f"tags not usable: {json.dumps(res.get('structured_output'), ensure_ascii=False)[:200]}")
            err.answered = True
            raise err
        self.store.set_issue_tags(mag["id"], ok[0], ok[1], "model", tags.VERSION)
        with self.lock:
            self.tagged += 1
        self.emit(f"TAGS      {mag['title'].strip()} | {ok[0]} | {'、'.join(ok[1])}")

    def tag_all(self, order: list[dict]):
        """`--tags`: every finished issue without a theme line and tags yet (maglens.tags.todo)."""
        self.status_file = self.cfg.data_dir / "tags.json"    # not the translation's progress bar
        full = {m["id"]: m for m in self.store.magazines()}  # with how many pages are done (finished issues only)
        todo = tags.todo(self.store, [full[m["id"]] for m in order if m["id"] in full])
        errors: list = []
        self.write_status(state="running", remaining_pages=len(todo))
        self.emit(f"TAGS_START issues={len(todo)}")
        self._batch_clean = True
        try:
            with ThreadPoolExecutor(self.concurrency) as pool:
                futs = [pool.submit(self.page_worker, m, 0, errors, lambda m, _n: self.tag_issue(m)) for m in todo]
                for f in as_completed(futs):
                    f.result()
            self.write_status(state="stopped" if self.stop else "done", remaining_pages=len(todo) - self.tagged)
            self.emit(f"ALL_DONE  tagged={self.tagged}/{len(todo)} errors={len(errors)} cost=${self.run_cost:.2f}")
        finally:
            self._batch_clean = False
            self._flush_agy_clean()

    def rejoin_all(self, order: list[dict]):
        """`--reflow`: ask about every finished page whose running text may have been cut."""
        self.status_file = self.cfg.data_dir / "reflow.json"    # not the translation's progress bar
        jobs = []
        for mag in order:
            had = reflow.answers(reflow.cache_of(self.cfg.data_dir, mag["id"]))
            pages = [r["page"] for r in self.store.all_pages(mag["id"]) if reflow.todo(r["data"], had.get(r["page"]))]
            if pages:
                jobs.append((mag, pages, had))
        todo = sum(len(pages) for _, pages, _ in jobs)
        self.gone = set()       # pages dealt with (a run that is stopped leaves the rest for the next one)
        failed = 0
        left = lambda: todo - len(self.gone)    # noqa: E731
        self.write_status(state="running", remaining_pages=todo)
        self._batch_clean = True
        try:
            for mag, pages, had in jobs:
                if self.stop:
                    break
                t0, cost0, done0, errors = time.time(), self.run_cost, self.run_done, []
                self.emit(f"REFLOW_START {mag['title']} | todo={len(pages)}")
                with self.lock:
                    self.pause_reason = None
                    self.write_status(state="running", resume_at=None, pause_reason=None,
                                      current={"id": mag["id"], "title": mag["title"], "pages": mag["pages"]})
                with ThreadPoolExecutor(self.concurrency) as pool:
                    futs = [pool.submit(self.page_worker, mag, n, errors,
                                        lambda m, n: self.ask_page(m, n, had.get(n))) for n in pages]
                    for f in as_completed(futs):
                        f.result()
                        with self.lock:
                            waiting = time.time() < self.pause_until or self.pause_reason is not None
                            self.write_status(state="paused" if waiting else "running", remaining_pages=left())
                mins, secs = divmod(int(time.time() - t0), 60)
                failed += len(errors)
                self.emit(f"REFLOW_DONE  {mag['title']} | asked={self.run_done - done0}/{len(pages)} "
                          f"errors={len(errors)} cost=${self.run_cost - cost0:.2f} time={mins}:{secs:02d}")
                self._flush_agy_clean()
            self.write_status(state="stopped" if self.stop else "done", current=None, resume_at=None,
                              pause_reason=None, remaining_pages=left())
            self.emit(f"ALL_DONE  asked={self.run_done} errors={failed} cost=${self.run_cost:.2f}")
        finally:
            self._batch_clean = False
            self._flush_agy_clean()


def main(argv=None):
    ap = argparse.ArgumentParser(description="用 Claude Code（claude -p）或 Antigravity（agy -p）后台批量翻译整本杂志")
    ap.add_argument("--dir", help="杂志目录（默认读 config.toml）")
    ap.add_argument("--data-dir")
    ap.add_argument("--cli", choices=("claude", "agy"), default="claude",
                    help="调用的命令行工具（claude 或 agy，默认 claude）")
    ap.add_argument("--model", help="模型名（claude 默认 haiku；agy 默认 gemini-4-hydrogen-medium）")
    ap.add_argument("--concurrency", type=int, default=4)
    ap.add_argument("--series", help="把所选杂志都归入这个系列（共用术语表），如 popeye")
    ap.add_argument("--only", nargs="*", help="只跑标题包含这些字样的杂志")
    ap.add_argument("--reflow", action="store_true",
                    help="不翻新页：检查已翻好的页里换栏时被切断的段落，把模型的回答存下来（之后用 python -m maglens.reflow 写进页面）")
    ap.add_argument("--tags", action="store_true",
                    help="不翻新页：给还没有主题和标签的已翻完的期各问一次（书架左边按标签找杂志；python -m maglens.tags 查看、手改）")
    ap.add_argument("--claude", default=shutil.which("claude") or "claude")
    ap.add_argument("--agy", default=shutil.which("agy") or "agy")
    a = ap.parse_args(argv)
    model = a.model or ("haiku" if a.cli == "claude" else "gemini-4-hydrogen-medium")
    cli_bin = a.claude if a.cli == "claude" else a.agy

    cfg = load_config(library_dir=a.dir, data_dir=a.data_dir, model=model)
    store = Store(cfg.db_path, recover=not (a.reflow or a.tags))    # these may run beside a translation batch
    mags = library.scan_all(cfg, store)
    if a.only:
        mags = [m for m in mags if any(s.lower() in m["title"].lower() for s in a.only)]
    if a.series:
        for m in mags:
            if m["series"] != a.series:
                store.set_series(m["id"], a.series)
                m["series"] = a.series
    order = library.newest_first(mags)

    runner = Runner(cfg, store, model, a.concurrency, cli_bin, cli=a.cli)

    def on_signal(*_):
        runner.stop = True  # signal-safe: never print() inside a signal handler (reentrant io.BufferedWriter)
    signal.signal(signal.SIGTERM, on_signal)
    signal.signal(signal.SIGINT, on_signal)

    if a.reflow:
        return runner.rejoin_all(order)
    if a.tags:
        return runner.tag_all(order)
    runner.emit("ORDER     " + " > ".join(m["title"].strip() for m in order))
    runner.run(order)


if __name__ == "__main__":
    sys.exit(main())
