"""deploy/sync.sh takes the pictures a re-imported dispatch issue no longer uses off the server -- and nothing else.

The step is cut out of the script and run against a made-up server folder, with `ssh` and `sudo` replaced by
stand-ins that run the command on this machine."""
import json
import os
import subprocess
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
NEW = "img_0f7e94835a60.webp"


def _step() -> str:
    script = (ROOT / "deploy" / "sync.sh").read_text(encoding="utf-8")
    return script[script.index("# >>> prune-news"):script.index("# <<< prune-news")]


def _run(tmp_path: Path, fail: str = "") -> subprocess.CompletedProcess:
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir(exist_ok=True)
    # ssh <host> <command>: run the command here; SSH_FAIL=list|delete makes that call fail like a dropped connection
    (bin_dir / "ssh").write_text(
        '#!/bin/sh\nshift\n'
        'case "$SSH_FAIL:$*" in list:*find*|delete:*"sh -s"*) exit 255;; esac\n'
        'exec sh -c "$*"\n')
    (bin_dir / "sudo").write_text('#!/bin/sh\nshift 2\nexec "$@"\n')   # sudo -u maglens <command>
    for f in bin_dir.iterdir():
        f.chmod(0o755)
    env = dict(os.environ, PATH=f"{bin_dir}:{os.environ['PATH']}", HOST="nobody@nowhere", SSH_FAIL=fail,
               OUT=str(tmp_path / "dist"), DATA=str(tmp_path / "server"))
    return subprocess.run(["bash", "-c", "set -euo pipefail\n" + _step()], env=env, capture_output=True, text=True)


def _files(root: Path) -> set[str]:
    return {str(p.relative_to(root)) for p in root.rglob("*") if p.is_file()}


def _issue(path: Path, images: list[str], days_old: float) -> None:
    path.write_text(json.dumps({"cover": images[0], "sections": [{"items": [{"images": images}]}]}, indent=2))
    at = time.time() - days_old * 86400
    os.utime(path, (at, at))


def test_sync_prunes_only_pictures_an_exported_issue_no_longer_has(tmp_path):
    server, dist = tmp_path / "server" / "news", tmp_path / "dist" / "news"
    made = {
        server: [
            f"2026-11-27/{NEW}",                                                   # in use
            "2026-11-27/img_001.webp", "2026-11-27/img_002.webp", "2026-11-27/cover.jpg",   # left by an earlier import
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
    _issue(dist / "2026-11-27" / "issue.json", [NEW], 0)
    # the server still has the issue.json of before the re-import: the upload did not get through
    _issue(server / "2026-11-27" / "issue.json", ["img_001.webp", "img_002.webp", "cover.jpg"], 3)
    before = _files(server)

    r = _run(tmp_path)
    assert r.returncode == 0 and "删掉 0 个" in r.stdout and "另有 3 个先留着" in r.stdout, r.stdout + r.stderr
    assert _files(server) == before

    # the new issue.json is up, but only just: readers may still have the old one open
    _issue(server / "2026-11-27" / "issue.json", [NEW, "img_002.webp"], 0.5)
    r = _run(tmp_path)
    assert r.returncode == 0 and "删掉 0 个" in r.stdout, r.stdout + r.stderr
    assert _files(server) == before

    # the connection drops while listing, or while deleting: nothing is lost and the release goes on
    _issue(server / "2026-11-27" / "issue.json", [NEW, "img_002.webp"], 2)
    for fail in ("list", "delete"):
        r = _run(tmp_path, fail)
        assert r.returncode == 0 and "✗" in r.stdout, r.stdout + r.stderr
        assert _files(server) == before

    # a day on: what the server's issue.json no longer mentions goes; what it still mentions stays
    r = _run(tmp_path)
    assert r.returncode == 0 and "删掉 2 个，另有 1 个先留着" in r.stdout, r.stdout + r.stderr
    left = before - {"2026-11-27/img_001.webp", "2026-11-27/cover.jpg"}
    assert _files(server) == left
    assert _files(dist) == set(made[dist]) | {"2026-11-27/issue.json"}

    _issue(server / "2026-11-27" / "issue.json", [NEW], 2)
    r = _run(tmp_path)
    assert r.returncode == 0 and "删掉 1 个" in r.stdout and "先留着" not in r.stdout, r.stdout + r.stderr
    assert _files(server) == left - {"2026-11-27/img_002.webp"}

    r = _run(tmp_path)
    assert r.returncode == 0 and "没有要清理的" in r.stdout
    assert _files(server) == left - {"2026-11-27/img_002.webp"}


def test_sync_prune_does_nothing_without_a_news_folder(tmp_path):
    (tmp_path / "server").mkdir()
    r = _run(tmp_path)
    assert r.returncode == 0 and "没有要清理的" in r.stdout, r.stdout + r.stderr


def test_sync_stops_when_the_data_upload_fails():
    # the summary filter after the data rsync must not swallow rsync's own failure (the script runs with pipefail)
    script = (ROOT / "deploy" / "sync.sh").read_text(encoding="utf-8")
    upload = script[script.index('"$OUT"/ "$HOST:$DATA/"'):script.index('echo "== 重启"')]
    assert "| { grep -E" in upload and "|| true; }" in upload
    assert "set -euo pipefail" in script
