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
DAY = "2026-11-27"
NEW = "img_0f7e94835a60.webp"
OLD = {f"{DAY}/img_001.webp", f"{DAY}/img_002.webp", f"{DAY}/cover.jpg"}
FORGET = ("# >>> forget-news", "# <<< forget-news")   # before the upload
PRUNE = ("# >>> prune-news", "# <<< prune-news")      # at the end


def _part(start: str, end: str) -> str:
    script = (ROOT / "deploy" / "sync.sh").read_text(encoding="utf-8")
    return script[script.index(start):script.index(end)]


def _stand_ins(tmp_path: Path, **more: str) -> dict:
    """PATH with a stand-in ssh and sudo (and whatever `more` names) in front, plus the script's own variables."""
    bin_dir = tmp_path / "bin"
    shutil.rmtree(bin_dir, ignore_errors=True)
    bin_dir.mkdir()
    scripts = {
        # ssh <host> <command>: run the command here. SSH_FAIL="2" or "1 2" makes those calls of a run fail,
        # with SSH_RC (255: a dropped connection). A whole sync makes three calls: before the upload (once
        # more when that fails), listing, deleting
        "ssh": '#!/bin/sh\nshift\n'
               'n=$(( $(cat "$0.calls" 2>/dev/null || echo 0) + 1 )); echo "$n" > "$0.calls"\n'
               'case " $SSH_FAIL " in *" $n "*) exit "$SSH_RC";; esac\n'
               'exec sh -c "$*"\n',
        "sudo": '#!/bin/sh\nshift 2\nexec "$@"\n',   # sudo -u maglens <command>
        **more,
    }
    for name, text in scripts.items():
        (bin_dir / name).write_text(text)
        (bin_dir / name).chmod(0o755)
    return dict(os.environ, PATH=f"{bin_dir}:{os.environ['PATH']}", HOST="nobody@nowhere", SSH_FAIL="", SSH_RC="255",
                OUT=str(tmp_path / "dist"), DATA=str(tmp_path / "server"))


def _bash(text: str, env: dict) -> subprocess.CompletedProcess:
    return subprocess.run(["bash", "-c", "set -euo pipefail\n" + text], env=env, capture_output=True,
                          encoding="utf-8", errors="replace")


def _sync(tmp_path: Path, fail: str = "", upload: str = "", rc: int = 255, **more: str) -> subprocess.CompletedProcess:
    """The two parts of a sync that have to do with pruning, in the script's order: the part before the upload,
    `upload` (a shell line; where there is none, the test has put the server's files in place by hand), the prune."""
    env = _stand_ins(tmp_path, **more)
    env.update(SSH_FAIL=fail, SSH_RC=str(rc))
    return _bash(_part(*FORGET) + "\n" + upload + "\n" + _part(*PRUNE), env)


def _sync_cut_short(tmp_path: Path) -> None:
    """A sync that got as far as the upload and no further: only the part before the upload runs."""
    r = _bash(_part(*FORGET), _stand_ins(tmp_path))
    assert r.returncode == 0, r.stdout + r.stderr


def _a_day_passes(tmp_path: Path) -> None:
    """The clock cannot be moved, so the step's own notes on the server are set back instead. Nothing but the
    script writes them (the last test shows an export and upload leave them alone), so this is what a day does."""
    then = time.time() - 2 * 86400
    for note in (tmp_path / "server" / "news").glob("*/.issue-seen"):
        os.utime(note, (then, then))


def _files(root: Path) -> set[str]:
    """Files under root, leaving out the script's own notes (.issue-seen)."""
    return {str(p.relative_to(root)) for p in root.rglob("*") if p.is_file() and not p.name.startswith(".")}


def _issue(path: Path, images: list[str]) -> None:
    path.write_text(json.dumps({"cover": images[0], "sections": [{"items": [{"images": images}]}]}, indent=2))


def _made_up_server(tmp_path: Path) -> tuple[Path, Path]:
    server, dist = tmp_path / "server" / "news", tmp_path / "dist" / "news"
    made = {
        server: [
            f"{DAY}/{NEW}",                                                        # in use
            *OLD,                                                                  # left by an earlier import
            f"{DAY}/note.txt", f"{DAY}/odd name.webp", f"{DAY}/sub/deep.webp",     # not ours to judge
            "2026-11-19/issue.json", "2026-11-19/img_001.webp",                    # an issue the export does not have
            "2026-11-21/issue.json", "2026-11-21/img_001.webp",                    # exported folder without issue.json
            "stray.webp",
        ],
        dist: [f"{DAY}/{NEW}", "2026-11-21/img_9.webp"],
    }
    for root, names in made.items():
        for name in names:
            (root / name).parent.mkdir(parents=True, exist_ok=True)
            (root / name).write_bytes(b"x")
    return server, dist


def test_sync_prunes_only_pictures_the_server_no_longer_uses(tmp_path):
    server, dist = _made_up_server(tmp_path)
    on_server, exported = server / DAY / "issue.json", dist / DAY / "issue.json"

    def both(images: list[str]) -> None:   # exported, and the upload got through
        _issue(exported, images)
        _issue(on_server, images)

    # exported anew, but the server still has the issue.json of before (the upload did not get through):
    # all stay, on that sync and a day later as well
    _issue(exported, [NEW])
    _issue(on_server, ["img_001.webp", "img_002.webp", "cover.jpg"])
    before, dist_before = _files(server), _files(dist)
    for _ in range(2):
        r = _sync(tmp_path)
        assert r.returncode == 0 and "删掉 0 个，另有 3 个先留着" in r.stdout, r.stdout + r.stderr
        assert _files(server) == before
        _a_day_passes(tmp_path)

    # the new issue.json is up, but only just: readers may still have the old one open
    both([NEW, "img_002.webp"])
    for fail in ("", "", "1"):   # the sync that brought it, another soon after, one whose first call needs a second try
        r = _sync(tmp_path, fail)
        assert r.returncode == 0 and "删掉 0 个，另有 3 个先留着" in r.stdout and "✗" not in r.stdout, r.stdout + r.stderr
        assert _files(server) == before

    # a day on, but the connection drops before the upload (both tries), while listing, or while deleting, or
    # the deleting fails on the server: nothing is lost, the release goes on, and what went wrong is said
    _a_day_passes(tmp_path)
    for fail, rc, said in (("1 2", 255, "上传前没能核对"), ("2", 255, "没读到"), ("3", 255, "中途断了"), ("3", 1, "线上返回 1")):
        r = _sync(tmp_path, fail, rc=rc)
        assert r.returncode == 0 and "✗" in r.stdout and said in r.stdout and "删掉" not in r.stdout, r.stdout + r.stderr
        assert _files(server) == before

    # the check "does the server's issue.json mention it?" breaks down: no answer is not a no, so nothing goes
    broken = f'#!/bin/sh\n[ "$1" != "-qF" ] || exit 2\nexec {shutil.which("grep")} "$@"\n'
    r = _sync(tmp_path, grep=broken)
    assert r.returncode == 0 and "删掉 0 个，另有 3 个先留着" in r.stdout, r.stdout + r.stderr
    assert _files(server) == before

    if os.geteuid() != 0:
        # the server's issue.json cannot be read: the same, and said
        on_server.chmod(0)
        try:
            r = _sync(tmp_path)
        finally:
            on_server.chmod(0o644)
        assert r.returncode == 0 and "删掉 0 个" in r.stdout and "✗ 有 1 期" in r.stdout, r.stdout + r.stderr
        assert _files(server) == before
        # the pictures cannot be removed: said as such, not passed off as "kept for now"
        on_server.parent.chmod(0o555)
        try:
            r = _sync(tmp_path)
        finally:
            on_server.parent.chmod(0o755)
        assert r.returncode == 0 and "删掉 0 个，另有 1 个先留着" in r.stdout and "有 2 个没删成" in r.stdout, r.stdout + r.stderr
        assert _files(server) == before

    # what the server's issue.json no longer mentions goes; what it still mentions stays
    r = _sync(tmp_path)
    assert r.returncode == 0 and "删掉 2 个，另有 1 个先留着" in r.stdout and "✗" not in r.stdout, r.stdout + r.stderr
    left = before - {f"{DAY}/img_001.webp", f"{DAY}/cover.jpg"}
    assert _files(server) == left and _files(dist) == dist_before

    # the issue changes again: the day starts over for what it has just dropped
    both([NEW])
    r = _sync(tmp_path)
    assert r.returncode == 0 and "删掉 0 个，另有 1 个先留着" in r.stdout, r.stdout + r.stderr
    assert _files(server) == left
    _a_day_passes(tmp_path)
    r = _sync(tmp_path)
    assert r.returncode == 0 and "删掉 1 个" in r.stdout and "先留着" not in r.stdout, r.stdout + r.stderr
    left -= {f"{DAY}/img_002.webp"}
    assert _files(server) == left

    r = _sync(tmp_path)
    assert r.returncode == 0 and "没有要清理的" in r.stdout
    assert _files(server) == left

    # the issue gains a picture (nothing to remove: the sync only notes the change), then goes back to what it
    # was before. That content was first seen long ago, but it has only just come back: the day starts over
    added = "img_aaaaaaaaaaaa.webp"
    _a_day_passes(tmp_path)
    for where in (server, dist):
        (where / DAY / added).write_bytes(b"x")
    both([NEW, added])
    r = _sync(tmp_path)
    assert r.returncode == 0 and "没有要清理的" in r.stdout
    (dist / DAY / added).unlink()
    both([NEW])
    r = _sync(tmp_path)
    assert r.returncode == 0 and "删掉 0 个，另有 1 个先留着" in r.stdout, r.stdout + r.stderr
    assert (server / DAY / added).is_file()
    _a_day_passes(tmp_path)
    r = _sync(tmp_path)
    assert r.returncode == 0 and "删掉 1 个" in r.stdout, r.stdout + r.stderr
    assert _files(server) == left

    # the same, but the sync that brought the extra picture never got past the upload, so the prune step never
    # saw that content: its note of the old content must not stand, or the picture would go the moment the old
    # content is back
    _a_day_passes(tmp_path)
    (dist / DAY / added).write_bytes(b"x")
    _issue(exported, [NEW, added])
    _sync_cut_short(tmp_path)
    (server / DAY / added).write_bytes(b"x")
    _issue(on_server, [NEW, added])
    (dist / DAY / added).unlink()
    both([NEW])
    r = _sync(tmp_path)
    assert r.returncode == 0 and "删掉 0 个，另有 1 个先留着" in r.stdout, r.stdout + r.stderr
    assert (server / DAY / added).is_file()
    _a_day_passes(tmp_path)
    r = _sync(tmp_path)
    assert r.returncode == 0 and "删掉 1 个" in r.stdout, r.stdout + r.stderr
    assert _files(server) == left and _files(dist) == dist_before

    # notes are kept next to an issue.json and nowhere else
    assert {str(p.relative_to(server)) for p in server.rglob(".*")} == {
        "2026-11-19/.issue-seen", "2026-11-21/.issue-seen", f"{DAY}/.issue-seen"}


@pytest.mark.skipif(os.geteuid() == 0, reason="root can write anywhere")
def test_sync_prune_says_so_when_it_cannot_keep_its_note(tmp_path):
    """A note that cannot be written means the day never passes: that must not look like "changed today"."""
    server, dist = _made_up_server(tmp_path)
    for meta in (server / DAY / "issue.json", dist / DAY / "issue.json"):
        _issue(meta, [NEW])
    before = _files(server)
    (server / DAY).chmod(0o555)
    try:
        for _ in range(2):
            r = _sync(tmp_path)
            assert r.returncode == 0 and "✗ 有 1 期" in r.stdout and "删掉 0 个" in r.stdout, r.stdout + r.stderr
            _a_day_passes(tmp_path)
    finally:
        (server / DAY).chmod(0o755)
    assert _files(server) == before and not (server / DAY / ".issue-seen").exists()


def test_sync_script_braces_variables_that_run_into_chinese_text():
    """bash 3.2 (the one macOS ships) takes the first byte of a full-width character as part of a variable's
    name: "$n，" is read as an unset variable and stops the script. Such a variable must be written "${n}，"."""
    import re
    script = (ROOT / "deploy" / "sync.sh").read_bytes()
    assert re.findall(rb"\$[A-Za-z_][A-Za-z0-9_]*[\x80-\xff]", script) == []


def test_sync_prune_does_nothing_without_a_news_folder(tmp_path):
    (tmp_path / "server").mkdir()
    r = _sync(tmp_path)
    assert r.returncode == 0 and "没有要清理的" in r.stdout, r.stdout + r.stderr
    assert not list((tmp_path / "server").iterdir())


def test_sync_restarts_and_then_fails_when_the_data_upload_fails(tmp_path):
    """The code is already on the server when the data goes up, so a failed data upload must still restart
    the service -- and then stop with an error, before anything is pruned. The summary filter after the data
    rsync must not swallow rsync's own failure."""
    upload = _part('echo "== 上传页面图和数据库（增量）"', PRUNE[0]) + "\necho REACHED\n"
    assert "rsync" in upload and "systemctl restart" in upload
    # the parts are run here under these settings; the script itself must have them (pipefail is what lets
    # rsync's failure through the summary filter)
    assert "\nset -euo pipefail\n" in (ROOT / "deploy" / "sync.sh").read_text(encoding="utf-8")
    stats = 'echo "Number of files transferred: 3"; echo "Total transferred file size: 9 B"'
    for rsync, up in ((f"{stats}; exit 0", True), ("exit 0", True), (f"{stats}; exit 23", False), ("exit 12", False)):
        for restart in (0, 3):   # and the service comes up, or does not
            said = f"#!/bin/sh\necho \"SSH $*\"\nexit {restart}\n"
            r = _bash(upload, _stand_ins(tmp_path, rsync=f"#!/bin/sh\n{rsync}\n", ssh=said))
            ok, case = up and not restart, (rsync, restart, r.stdout + r.stderr)
            assert "SSH" in r.stdout and "systemctl restart maglens" in r.stdout, case
            assert (r.returncode == 0) is ok and ("REACHED" in r.stdout) is ok, case
            assert ("数据没传完" in r.stdout) is not up and ("服务没起来" in r.stdout) is bool(restart), case


@pytest.mark.skipif(not shutil.which("rsync"), reason="needs rsync")
def test_reimported_issue_keeps_its_old_pictures_until_a_later_sync(tmp_path):
    """The whole round with the real export and a real upload: import, export, upload; import again with another
    picture, export, upload. The old picture stays through that sync and through any sync soon after -- an
    export and upload that change nothing do not start the day over -- and goes once a day has passed."""
    from PIL import Image
    from maglens import news

    src = tmp_path / "digest"
    hero = src / "assets" / DAY / "hero.jpg"
    hero.parent.mkdir(parents=True)
    md = src / f"{DAY}.md"
    md.write_text(
        f"# 日潮一手情报简报 · {DAY}\n\n> 模式：AI 提炼 (x)\n\n## 本期核心风向\n\n1. **风向**：测试。\n\n"
        "## 🔥 重点关注品牌与重磅发售\n\n* **[A × B](https://example.com/a/)** — Example\n  正文。\n\n"
        f"  ![A](assets/{DAY}/hero.jpg)\n", encoding="utf-8")
    local, dist, server = tmp_path / "local" / "news", tmp_path / "dist", tmp_path / "server"
    server.mkdir()
    issue_dir = server / "news" / DAY

    def sync() -> str:
        """Export, then the script's parts around a real upload (as sync.sh does it: no --delete)."""
        news.sync_news(local, dist / "news")
        r = _sync(tmp_path, upload='rsync -a "$OUT"/ "$DATA"/')
        assert r.returncode == 0, r.stdout + r.stderr
        return r.stdout

    def reimport(colour) -> str:
        # rsync takes a file of the same size and the same second for unchanged, and an issue.json keeps its
        # size when one picture name replaces another: imports are never that close together in real use
        time.sleep(1.1)
        Image.new("RGB", (800, 600), colour).save(hero, "JPEG")
        return news.import_markdown_digest(md, local)["sections"][0]["items"][0]["images"][0]

    def pictures() -> set[str]:
        return {f.name for f in issue_dir.iterdir() if f.suffix == ".webp"}

    first = reimport((40, 60, 50))
    assert "没有要清理的" in sync()
    _a_day_passes(tmp_path)
    second = reimport((200, 30, 30))

    # the sync that brings the change: the old picture is still there
    assert "删掉 0 个，另有 1 个先留着" in sync()
    assert first != second and pictures() == {first, second}
    seen = (issue_dir / ".issue-seen").stat().st_mtime_ns
    # a sync soon after that changes nothing (the export writes issue.json anew all the same): still there,
    # and the day does not start over
    time.sleep(1.1)
    assert "删掉 0 个，另有 1 个先留着" in sync()
    assert pictures() == {first, second} and (issue_dir / ".issue-seen").stat().st_mtime_ns == seen

    # a day on
    _a_day_passes(tmp_path)
    assert "删掉 1 个" in sync()
    assert pictures() == {second}
    assert json.loads((issue_dir / "issue.json").read_text())["sections"][0]["items"][0]["images"] == [second]

    # imported once more: the picture just replaced gets its own day
    third = reimport((30, 30, 200))
    assert "删掉 0 个，另有 1 个先留着" in sync()
    assert pictures() == {second, third}
    _a_day_passes(tmp_path)
    assert "删掉 1 个" in sync()
    assert pictures() == {third}


# ------------------------------------------------------------------ film wardrobe
WARDROBE = ("# >>> prune-wardrobe", "# <<< prune-wardrobe")


def _wardrobe_prune(tmp_path: Path, fail: str = "", rc: int = 255) -> subprocess.CompletedProcess:
    env = _stand_ins(tmp_path)
    env.update(SSH_FAIL=fail, SSH_RC=str(rc))
    return _bash(_part(*WARDROBE), env)


def _episode(folder: Path, images: list[str], files: list[str] | None = None) -> None:
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "episode.json").write_text(json.dumps({"slug": folder.name, "cover": images[0], "images": images}))
    for name in images if files is None else files:
        (folder / name).write_bytes(b"x")


def _made_up_wardrobe(tmp_path: Path) -> tuple[Path, Path]:
    server, dist = tmp_path / "server" / "wardrobe", tmp_path / "dist" / "wardrobe"
    _episode(dist / "ouatih", ["fig_a1.webp"])
    (dist / "half").mkdir(parents=True)                                       # an export folder without episode.json
    _episode(server / "ouatih", ["fig_a1.webp", "still_b2.webp"],              # still named by the server's episode.json
             ["fig_a1.webp", "still_b2.webp", "fig_old.webp", "odd name.webp", "note.txt"])
    (server / "ouatih" / "sub").mkdir()
    (server / "ouatih" / "sub" / "deep.webp").write_bytes(b"x")
    _episode(server / "gone-ep", ["fig_x.webp"])                               # withdrawn on purpose
    (dist / "withdrawn.txt").write_text("gone-ep\n")
    _episode(server / "half", ["fig_h.webp"], ["fig_h.webp", "fig_h_old.webp"])
    _episode(server / "Not_A_Slug", ["fig_n.webp"])                            # no name an import gives
    (server / "stray.webp").write_bytes(b"x")
    return server, dist


def test_sync_prunes_wardrobe_episodes_and_pictures_the_export_no_longer_has(tmp_path):
    server, _ = _made_up_wardrobe(tmp_path)
    before = _files(server)
    r = _wardrobe_prune(tmp_path)
    assert r.returncode == 0, r.stdout + r.stderr
    assert "删掉 1 期、1 张图，另有 1 张先留着" in r.stdout, r.stdout
    gone = {"ouatih/fig_old.webp", "gone-ep/episode.json", "gone-ep/fig_x.webp"}
    assert _files(server) == before - gone
    assert not (server / "gone-ep").exists()
    # nothing more on the next sync; the picture the server's episode.json names is still left alone
    r = _wardrobe_prune(tmp_path)
    assert r.returncode == 0 and "删掉 0 期、0 张图，另有 1 张先留着" in r.stdout, r.stdout + r.stderr
    assert _files(server) == before - gone


def test_sync_removes_only_wardrobe_episodes_withdrawn_on_purpose(tmp_path):
    """An episode that merely went missing from the export is far more likely a broken export (say a validation
    change that turns local episodes down) than a decision: it stays online, and the step says so. Only episodes
    noted in the export's withdrawn.txt (python -m maglens.wardrobe withdraw) go, the last ones too."""
    server, dist = _made_up_wardrobe(tmp_path)
    _episode(server / "lost", ["fig_l.webp"])
    r = _wardrobe_prune(tmp_path)
    assert r.returncode == 0 and "删掉 1 期、1 张图" in r.stdout, r.stdout + r.stderr
    assert "线上有导出包里没有的期：lost。" in r.stdout and "withdraw" in r.stdout
    assert (server / "lost" / "fig_l.webp").exists() and not (server / "gone-ep").exists()

    # an export that lost every episode: nothing goes, and it does not say there was nothing to do
    shutil.rmtree(dist)
    dist.mkdir()
    before = _files(server)
    r = _wardrobe_prune(tmp_path)
    assert r.returncode == 0 and "线上有导出包里没有的期：half lost ouatih。" in r.stdout, r.stdout + r.stderr
    assert "没有要清理的" not in r.stdout and _files(server) == before

    # every one withdrawn: all of them go
    (dist / "withdrawn.txt").write_text("half\nlost\nouatih\n")
    r = _wardrobe_prune(tmp_path)
    assert r.returncode == 0 and "删掉 3 期、0 张图" in r.stdout and "导出包里没有的期" not in r.stdout, r.stdout
    assert sorted(p.name for p in server.iterdir()) == ["Not_A_Slug", "stray.webp"]


def test_sync_wardrobe_prune_leaves_an_episode_without_its_json_alone_and_drops_leftover_tmp(tmp_path):
    server, dist = _made_up_wardrobe(tmp_path)
    _episode(dist / "bare", ["fig_b.webp"])
    (server / "bare").mkdir()
    (server / "bare" / "fig_b_old.webp").write_bytes(b"x")              # its episode.json never got there
    for name in ("fig_a1.webp.tmp", "episode.json.tmp"):
        (server / "ouatih" / name).write_bytes(b"x")
    (dist / "ouatih" / "fig_a1.webp.tmp").write_bytes(b"x")              # left in the export as well
    r = _wardrobe_prune(tmp_path)
    assert r.returncode == 0 and "删掉 1 期、3 张图，另有 2 张先留着" in r.stdout, r.stdout + r.stderr
    assert "No such file" not in r.stderr, r.stderr
    assert (server / "bare" / "fig_b_old.webp").exists()
    assert not list((server / "ouatih").glob("*.tmp"))
    # and the upload never takes them up in the first place
    assert "--exclude '*.tmp'" in _part('echo "== 上传页面图和数据库（增量）"', PRUNE[0])


def test_sync_leaves_the_wardrobe_alone_without_an_export_folder(tmp_path):
    server, dist = _made_up_wardrobe(tmp_path)
    shutil.rmtree(dist)
    before = _files(server)
    r = _wardrobe_prune(tmp_path)
    assert r.returncode == 0 and r.stdout == "", r.stdout + r.stderr
    assert _files(server) == before
    # and a server that has no wardrobe yet is fine too
    shutil.rmtree(server)
    dist.mkdir()
    r = _wardrobe_prune(tmp_path)
    assert r.returncode == 0 and "没有要清理的" in r.stdout, r.stdout + r.stderr


@pytest.mark.parametrize("fail,rc,said", [("1", 255, "没读到线上电影衣橱的文件列表"), ("2", 255, "清理没做完"),
                                          ("2", 1, "清理没做完（线上返回 1）")])
def test_sync_wardrobe_prune_says_so_when_the_server_cannot_be_reached(tmp_path, fail, rc, said):
    server, _ = _made_up_wardrobe(tmp_path)
    before = _files(server)
    r = _wardrobe_prune(tmp_path, fail, rc)
    assert r.returncode == 0 and said in r.stdout, r.stdout + r.stderr
    assert _files(server) == before


@pytest.mark.skipif(hasattr(os, "geteuid") and os.geteuid() == 0, reason="root can delete anyway")
def test_sync_wardrobe_prune_says_what_it_could_not_delete(tmp_path):
    server, _ = _made_up_wardrobe(tmp_path)
    (server / "ouatih").chmod(0o555)
    try:
        r = _wardrobe_prune(tmp_path)
    finally:
        (server / "ouatih").chmod(0o755)
    assert r.returncode == 0, r.stdout + r.stderr
    assert "删掉 1 期、0 张图" in r.stdout and "有 1 个没删成" in r.stdout, r.stdout
    assert (server / "ouatih" / "fig_old.webp").exists() and not (server / "gone-ep").exists()


def test_sync_code_rsync_allowlist_and_two_stage_data_upload(tmp_path):
    """Code sync only ships runtime files (never docs/PRIVATE.md, DEVLOG.md, .claude/, tests/, PDFs),
    and data sync uploads images before maglens.sqlite3 / manifests."""
    dst = tmp_path / "app"
    r = subprocess.run([
        "rsync", "-az",
        "--exclude=__pycache__/", "--exclude=*.pyc", "--exclude=*.pdf", "--exclude=.DS_Store",
        "--include=/maglens/***", "--include=/web/***", "--include=/deploy/***",
        "--include=/run.py", "--include=/config.toml", "--include=/requirements.txt",
        "--exclude=*",
        f"{ROOT}/", f"{dst}/",
    ], capture_output=True, encoding="utf-8")
    assert r.returncode == 0, r.stderr
    assert (dst / "maglens" / "server.py").is_file()
    assert (dst / "web" / "fonts" / "DelaGothicOne-subset.woff2").is_file()
    assert (dst / "web" / "about" / "og.jpg").is_file()
    assert (dst / "run.py").is_file() and (dst / "config.toml").is_file() and (dst / "requirements.txt").is_file()
    for forbidden in ("docs", ".claude", "tests", ".git", ".venv"):
        assert not (dst / forbidden).exists(), forbidden
    assert not list(dst.rglob("*.pdf")) and not list(dst.rglob("__pycache__"))

    # sync.sh itself contains the allowlist and excludes maglens.sqlite3 + manifests in pass 1
    script = (ROOT / "deploy" / "sync.sh").read_text(encoding="utf-8")
    assert "--include='/maglens/***'" in script and "--exclude='*'" in script
    upload_part = _part('echo "== 上传页面图和数据库（增量）"', 'echo "== 重启"')
    assert "--exclude '/maglens.sqlite3'" in upload_part
    assert "--exclude '/news/*/issue.json'" in upload_part
    assert "--exclude '/wardrobe/*/episode.json'" in upload_part


def test_backup_handles_live_tar_rc1_many_guests_and_spaces_in_dir(tmp_path):
    """backup.sh accepts GNU tar rc=1 (live writes), avoids SIGPIPE on large guest archives, summarizes
    guest files instead of dumping thousands of paths on one line, and handles spaces in DEST."""
    import re
    import tarfile
    dest = tmp_path / "my backups"
    sample_tgz = tmp_path / "sample.tgz"
    with tarfile.open(sample_tgz, "w:gz") as tf:
        def _add(name: str, data: bytes = b"{}"):
            import io
            info = tarfile.TarInfo(name)
            info.size = len(data)
            tf.addfile(info, io.BytesIO(data))
        _add("auth.json", b'{"secret":"00","users":[]}')
        _add("access.jsonl", b'{"t":1}\n')
        for i in range(1800):  # > 64 KiB tar -tzf listing: previously triggered SIGPIPE under pipefail
            _add(f"reading.json.guests/{i:012x}.json", b'{"pages":{}}')

    # Stand-in ssh: accepts `sudo -n true`, and for the backup command streams sample.tgz cleanly (simulating
    # remote subshell that accepted GNU tar exit 1 and exited 0).
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    ssh = bin_dir / "ssh"
    ssh.write_text(
        "#!/bin/sh\n"
        "case \"$*\" in\n"
        "  *'sudo -n true'*) exit 0 ;;\n"
        f"  *'tar '*) cat '{sample_tgz}'; exit 0 ;;\n"
        "esac\nexit 1\n",
        encoding="utf-8",
    )
    ssh.chmod(0o755)
    # Seed 2 older backups with KEEP=2 so rotation deletes 1
    dest.mkdir(parents=True)
    for idx in (1, 2):
        f = dest / f"maglens-2026010{idx}-000000.tgz"
        f.write_bytes(b"old")
        os.utime(f, (idx * 1000, idx * 1000))

    env = dict(os.environ, PATH=f"{bin_dir}:{os.environ['PATH']}",
               MAGLENS_BACKUP_DIR=str(dest), MAGLENS_BACKUP_KEEP="2")
    r = subprocess.run(["bash", str(ROOT / "deploy" / "backup.sh"), "admin@example"],
                       env=env, capture_output=True, encoding="utf-8")
    assert r.returncode == 0, r.stdout + r.stderr
    assert "reading.json.guests(1800)" in r.stdout and "000000000001.json" not in r.stdout
    kept = sorted(p.name for p in dest.glob("maglens-*.tgz"))
    assert len(kept) == 2 and "maglens-20260101-000000.tgz" not in kept

    # Execute backup.sh's actual remote sh snippet in a dir that has ONLY auth.json (optional files absent)
    backup_src = (ROOT / "deploy" / "backup.sh").read_text(encoding="utf-8")
    m = re.search(r"sudo -n sh -c \"(.+)\"' >", backup_src)
    assert m, "remote sh -c snippet not found in backup.sh"
    remote_cmd = m.group(1).replace("\\$", "$").replace('\\"', '"')
    only_auth = tmp_path / "only_auth"
    only_auth.mkdir()
    (only_auth / "auth.json").write_text('{"secret":"00","users":[]}', encoding="utf-8")
    local_cmd = remote_cmd.replace("/opt/maglens/data", str(only_auth))
    local_cmd = local_cmd.replace("--warning=no-file-changed --warning=no-file-removed ", "")
    out_tgz = tmp_path / "only_auth.tgz"
    r2 = subprocess.run(["sh", "-c", local_cmd], capture_output=True,
                        env=dict(os.environ, COPYFILE_DISABLE="1"))
    assert r2.returncode == 0, r2.stderr.decode("utf-8", "replace")
    out_tgz.write_bytes(r2.stdout)
    with tarfile.open(out_tgz, "r:gz") as tf:
        assert "auth.json" in tf.getnames()

    # sync.sh runs remote pip install + compileall under `set -e` so pip failures are not masked
    sync_src = (ROOT / "deploy" / "sync.sh").read_text(encoding="utf-8")
    assert "sudo -u maglens sh -c 'set -e" in sync_src
