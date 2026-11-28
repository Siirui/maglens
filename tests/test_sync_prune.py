"""deploy/sync.sh takes the pictures a re-imported dispatch issue no longer uses off the server -- and nothing else.

Parts of the script are cut out and run against a made-up server folder, with `ssh` and `sudo` replaced by
stand-ins that run the command on this machine."""
import json
import os
import shutil
import subprocess
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
NEW = "img_0f7e94835a60.webp"
OLD = {"2026-11-27/img_001.webp", "2026-11-27/img_002.webp", "2026-11-27/cover.jpg"}


def _part(start: str, end: str) -> str:
    script = (ROOT / "deploy" / "sync.sh").read_text(encoding="utf-8")
    return script[script.index(start):script.index(end)]


def _stand_ins(tmp_path: Path, **more: str) -> dict:
    """PATH with a stand-in ssh and sudo (and whatever `more` names) in front, plus the script's own variables."""
    bin_dir = tmp_path / "bin"
    shutil.rmtree(bin_dir, ignore_errors=True)
    bin_dir.mkdir()
    scripts = {
        # ssh <host> <command>: run the command here; SSH_FAIL=1|2 makes the first (listing) or the second
        # (deleting) call of a run fail like a dropped connection
        "ssh": '#!/bin/sh\nshift\n'
               'n=$(( $(cat "$0.calls" 2>/dev/null || echo 0) + 1 )); echo "$n" > "$0.calls"\n'
               '[ "$SSH_FAIL" != "$n" ] || exit 255\n'
               'exec sh -c "$*"\n',
        "sudo": '#!/bin/sh\nshift 2\nexec "$@"\n',   # sudo -u maglens <command>
        **more,
    }
    for name, text in scripts.items():
        (bin_dir / name).write_text(text)
        (bin_dir / name).chmod(0o755)
    return dict(os.environ, PATH=f"{bin_dir}:{os.environ['PATH']}", HOST="nobody@nowhere", SSH_FAIL="",
                OUT=str(tmp_path / "dist"), DATA=str(tmp_path / "server"))


def _bash(text: str, env: dict) -> subprocess.CompletedProcess:
    return subprocess.run(["bash", "-c", "set -euo pipefail\n" + text], env=env, capture_output=True,
                          encoding="utf-8", errors="replace")


def _prune(tmp_path: Path, fail: str = "", **more: str) -> subprocess.CompletedProcess:
    env = _stand_ins(tmp_path, **more)
    env["SSH_FAIL"] = fail
    return _bash(_part("# >>> prune-news", "# <<< prune-news"), env)


def _a_day_passes(tmp_path: Path) -> None:
    """The clock cannot be moved, so the step's own notes on the server are set back instead. Nothing but the
    step writes them (the last test shows an export and upload leave them alone), so this is what a day does."""
    then = time.time() - 2 * 86400
    for note in (tmp_path / "server" / "news").glob("*/.issue-seen"):
        os.utime(note, (then, then))


def _files(root: Path) -> set[str]:
    """Files under root, leaving out the step's own notes (.issue-seen)."""
    return {str(p.relative_to(root)) for p in root.rglob("*") if p.is_file() and not p.name.startswith(".")}


def _issue(path: Path, images: list[str]) -> None:
    path.write_text(json.dumps({"cover": images[0], "sections": [{"items": [{"images": images}]}]}, indent=2))


def _made_up_server(tmp_path: Path) -> tuple[Path, Path, set[str]]:
    server, dist = tmp_path / "server" / "news", tmp_path / "dist" / "news"
    made = {
        server: [
            f"2026-11-27/{NEW}",                                                   # in use
            *OLD,                                                                  # left by an earlier import
            "2026-11-27/note.txt", "2026-11-27/odd name.webp", "2026-11-27/sub/deep.webp",  # not ours to judge
            "2026-11-19/issue.json", "2026-11-19/img_001.webp",                    # an issue the export does not have
            "2026-11-21/issue.json", "2026-11-21/img_001.webp",                    # exported folder without issue.json
            "stray.webp",
        ],
        dist: [f"2026-11-27/{NEW}", "2026-11-21/img_9.webp"],
    }
    for root, names in made.items():
        for name in names:
            (root / name).parent.mkdir(parents=True, exist_ok=True)
            (root / name).write_bytes(b"x")
    _issue(dist / "2026-11-27" / "issue.json", [NEW])
    return server, dist, _files(dist)


def test_sync_prunes_only_pictures_the_server_no_longer_uses(tmp_path):
    server, dist, dist_before = _made_up_server(tmp_path)
    meta = server / "2026-11-27" / "issue.json"

    # the server still has the issue.json of before the re-import (the upload did not get through): all stay,
    # on the sync that first sees it and a day later as well
    _issue(meta, ["img_001.webp", "img_002.webp", "cover.jpg"])
    before = _files(server)
    for _ in range(2):
        r = _prune(tmp_path)
        assert r.returncode == 0 and "删掉 0 个，另有 3 个先留着" in r.stdout, r.stdout + r.stderr
        assert _files(server) == before
        _a_day_passes(tmp_path)

    # the new issue.json is up, but only just: readers may still have the old one open
    _issue(meta, [NEW, "img_002.webp"])
    for _ in range(2):   # the sync that brought it, and another soon after
        r = _prune(tmp_path)
        assert r.returncode == 0 and "删掉 0 个，另有 3 个先留着" in r.stdout, r.stdout + r.stderr
        assert _files(server) == before

    # a day on, but the connection drops while listing, or while deleting: nothing is lost, the release goes on
    _a_day_passes(tmp_path)
    for fail in ("1", "2"):
        r = _prune(tmp_path, fail)
        assert r.returncode == 0 and "✗" in r.stdout, r.stdout + r.stderr
        assert _files(server) == before

    # the check "does the server's issue.json mention it?" breaks down: no answer is not a no, so nothing goes
    broken = f'#!/bin/sh\n[ "$1" != "-qF" ] || exit 2\nexec {shutil.which("grep")} "$@"\n'
    r = _prune(tmp_path, grep=broken)
    assert r.returncode == 0 and "删掉 0 个，另有 3 个先留着" in r.stdout, r.stdout + r.stderr
    assert _files(server) == before

    if os.geteuid() != 0:
        # the server's issue.json cannot be read: the same
        meta.chmod(0)
        r = _prune(tmp_path)
        meta.chmod(0o644)
        assert r.returncode == 0 and "删掉 0 个" in r.stdout and "没删成" not in r.stdout, r.stdout + r.stderr
        assert _files(server) == before
        # the pictures cannot be removed: said as such, not passed off as "kept for now"
        meta.parent.chmod(0o555)
        r = _prune(tmp_path)
        meta.parent.chmod(0o755)
        assert r.returncode == 0 and "删掉 0 个，另有 1 个先留着" in r.stdout and "有 2 个没删成" in r.stdout, r.stdout + r.stderr
        assert _files(server) == before

    # what the server's issue.json no longer mentions goes; what it still mentions stays
    r = _prune(tmp_path)
    assert r.returncode == 0 and "删掉 2 个，另有 1 个先留着" in r.stdout and "没删成" not in r.stdout, r.stdout + r.stderr
    left = before - {"2026-11-27/img_001.webp", "2026-11-27/cover.jpg"}
    assert _files(server) == left and _files(dist) == dist_before

    # the issue changes again: the day starts over for what it has just dropped
    _issue(meta, [NEW])
    r = _prune(tmp_path)
    assert r.returncode == 0 and "删掉 0 个，另有 1 个先留着" in r.stdout, r.stdout + r.stderr
    assert _files(server) == left
    _a_day_passes(tmp_path)
    r = _prune(tmp_path)
    assert r.returncode == 0 and "删掉 1 个" in r.stdout and "先留着" not in r.stdout, r.stdout + r.stderr
    left -= {"2026-11-27/img_002.webp"}
    assert _files(server) == left

    r = _prune(tmp_path)
    assert r.returncode == 0 and "没有要清理的" in r.stdout
    assert _files(server) == left

    # the issue gains a picture (nothing to remove: the sync only notes the change), then goes back to what it
    # was before. That content was first seen long ago, but it has only just come back: the day starts over
    added = "img_aaaaaaaaaaaa.webp"
    _a_day_passes(tmp_path)
    for where in (server, dist):
        (where / "2026-11-27" / added).write_bytes(b"x")
        _issue(where / "2026-11-27" / "issue.json", [NEW, added])
    r = _prune(tmp_path)
    assert r.returncode == 0 and "没有要清理的" in r.stdout
    (dist / "2026-11-27" / added).unlink()
    for where in (server, dist):
        _issue(where / "2026-11-27" / "issue.json", [NEW])
    r = _prune(tmp_path)
    assert r.returncode == 0 and "删掉 0 个，另有 1 个先留着" in r.stdout, r.stdout + r.stderr
    assert (server / "2026-11-27" / added).is_file()
    _a_day_passes(tmp_path)
    r = _prune(tmp_path)
    assert r.returncode == 0 and "删掉 1 个" in r.stdout, r.stdout + r.stderr
    assert _files(server) == left

    # the step never wrote anything where it has no issue.json to go by
    assert {str(p.relative_to(server)) for p in server.rglob(".*")} == {"2026-11-19/.issue-seen", "2026-11-21/.issue-seen",
                                                                       "2026-11-27/.issue-seen"}


def test_sync_prune_does_nothing_without_a_news_folder(tmp_path):
    (tmp_path / "server").mkdir()
    r = _prune(tmp_path)
    assert r.returncode == 0 and "没有要清理的" in r.stdout, r.stdout + r.stderr
    assert not list((tmp_path / "server").iterdir())


def test_sync_stops_when_the_data_upload_fails(tmp_path):
    """The summary filter after the data rsync must not swallow rsync's own failure: neither the restart nor
    the prune may run against a server that did not get the new data."""
    upload = _part('echo "== 上传页面图和数据库（增量）"', 'echo "== 重启"') + "\necho REACHED\n"
    assert "rsync" in upload
    stats = 'echo "Number of files transferred: 3"; echo "Total transferred file size: 9 B"'
    for rsync, reached in ((f"{stats}; exit 0", True), ("exit 0", True), (f"{stats}; exit 23", False), ("exit 12", False)):
        r = _bash(upload, _stand_ins(tmp_path, rsync=f"#!/bin/sh\n{rsync}\n"))
        assert (r.returncode == 0) is reached and ("REACHED" in r.stdout) is reached, (rsync, r.stdout + r.stderr)


@pytest.mark.skipif(not shutil.which("rsync"), reason="needs rsync")
def test_reimported_issue_keeps_its_old_pictures_until_a_later_sync(tmp_path):
    """The whole round with the real export and a real upload: import, export, upload; import again with another
    picture, export, upload. The old picture stays through that sync and through any sync soon after -- an
    export and upload that change nothing do not start the day over -- and goes once a day has passed."""
    from PIL import Image
    from maglens import news

    src = tmp_path / "digest"
    hero = src / "assets" / "2026-11-27" / "hero.jpg"
    hero.parent.mkdir(parents=True)
    md = src / "2026-11-27.md"
    md.write_text(
        "# 日潮一手情报简报 · 2026-11-27\n\n> 模式：AI 提炼 (x)\n\n## 本期核心风向\n\n1. **风向**：测试。\n\n"
        "## 🔥 重点关注品牌与重磅发售\n\n* **[A × B](https://example.com/a/)** — Example\n  正文。\n\n"
        "  ![A](assets/2026-11-27/hero.jpg)\n", encoding="utf-8")
    local, dist, server = tmp_path / "local" / "news", tmp_path / "dist", tmp_path / "server"
    server.mkdir()
    issue_dir = server / "news" / "2026-11-27"

    def upload() -> None:
        news.sync_news(local, dist / "news")
        subprocess.run(["rsync", "-a", f"{dist}/", f"{server}/"], check=True)   # as sync.sh does: no --delete

    def release(colour) -> str:
        # rsync takes a file of the same size and the same second for unchanged, and an issue.json keeps its
        # size when one picture name replaces another: imports are never that close together in real use
        time.sleep(1.1)
        Image.new("RGB", (800, 600), colour).save(hero, "JPEG")
        name = news.import_markdown_digest(md, local)["sections"][0]["items"][0]["images"][0]
        upload()
        return name

    def pictures() -> set[str]:
        return {f.name for f in issue_dir.iterdir() if f.suffix == ".webp"}

    first = release((40, 60, 50))
    assert "没有要清理的" in _prune(tmp_path).stdout
    _a_day_passes(tmp_path)
    second = release((200, 30, 30))
    assert first != second and pictures() == {first, second}

    # the sync that brought the change: the old picture is still there
    r = _prune(tmp_path)
    assert r.returncode == 0 and "删掉 0 个，另有 1 个先留着" in r.stdout, r.stdout + r.stderr
    seen = (issue_dir / ".issue-seen").stat().st_mtime_ns
    # a sync soon after that changes nothing (the export writes issue.json anew all the same): still there,
    # and the day does not start over
    time.sleep(1.1)
    upload()
    r = _prune(tmp_path)
    assert "删掉 0 个，另有 1 个先留着" in r.stdout and pictures() == {first, second}, r.stdout + r.stderr
    assert (issue_dir / ".issue-seen").stat().st_mtime_ns == seen

    # a day on, again after an export and upload that change nothing
    _a_day_passes(tmp_path)
    upload()
    r = _prune(tmp_path)
    assert r.returncode == 0 and "删掉 1 个" in r.stdout, r.stdout + r.stderr
    assert pictures() == {second}
    assert json.loads((issue_dir / "issue.json").read_text())["sections"][0]["items"][0]["images"] == [second]

    # imported once more: the picture just replaced gets its own day
    third = release((30, 30, 200))
    r = _prune(tmp_path)
    assert "删掉 0 个，另有 1 个先留着" in r.stdout and pictures() == {second, third}, r.stdout + r.stderr
    _a_day_passes(tmp_path)
    r = _prune(tmp_path)
    assert "删掉 1 个" in r.stdout and pictures() == {third}, r.stdout + r.stderr
