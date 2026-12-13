#!/usr/bin/env bash
# 本机 -> 服务器：导出已翻完的杂志，增量上传页面图 + 数据库 + 代码，然后重启服务。
#   deploy/sync.sh ubuntu@服务器IP              # 全部已翻完的杂志
#   deploy/sync.sh ubuntu@服务器IP 2026.12      # 只导出标题包含 2026.12 的（已上传的其他期不受影响）
#
# 要求：ssh 用户能免密 sudo（腾讯云/阿里云的 ubuntu 默认如此）。远端文件一律以 maglens 用户写入，
# 所以服务读写数据库不会有权限问题。auth.json（账号）、feedback.jsonl（读者反馈）、access.jsonl(.1)（访问记录）、events.jsonl(.1)（读者行为）和 reading.json(.guests)（每个账号 / 游客读到哪一页）只在服务器上维护，不会被覆盖。
set -euo pipefail
HOST=${1:?用法: deploy/sync.sh user@server [标题关键字...]}
shift
cd "$(dirname "$0")/.."
OUT=${MAGLENS_DIST:-$HOME/.maglens/dist}
APP=/opt/maglens/app
DATA=/opt/maglens/data

ssh "$HOST" 'sudo -n true' 2>/dev/null || { echo "✗ $HOST 上的用户不能免密 sudo"; exit 1; }

echo "== 导出"
if [ $# -gt 0 ]; then .venv/bin/python -m maglens.publish --out "$OUT" --only "$@"
else .venv/bin/python -m maglens.publish --out "$OUT"; fi

echo "== 上传代码"
# Allowlist only runtime code/assets: never upload docs/PRIVATE.md, ROADMAP.md, DEVLOG.md, .claude/, tests/, or PDFs.
rsync -az --delete --rsync-path "sudo -u maglens rsync" \
  --exclude='__pycache__/' --exclude='*.pyc' --exclude='*.pdf' --exclude='.DS_Store' \
  --include='/maglens/***' --include='/web/***' --include='/deploy/***' \
  --include='/run.py' --include='/config.toml' --include='/requirements.txt' \
  --exclude='*' \
  ./ "$HOST:$APP/"
REQ_SHA=$(shasum -a 256 requirements.txt | awk '{print $1}')
ssh "$HOST" "sudo -u maglens sh -c 'set -e
  if [ \"\$(cat $APP/.venv/.req-sha 2>/dev/null || true)\" != \"$REQ_SHA\" ]; then
    $APP/.venv/bin/pip install -q -r $APP/requirements.txt
    printf \"%s\n\" \"$REQ_SHA\" > $APP/.venv/.req-sha
  fi
  $APP/.venv/bin/python -m compileall -q $APP/maglens $APP/run.py
'"

# >>> forget-news  (tests/test_sync_prune.py runs this part on its own)
# The prune step at the end counts a day from its own note of each issue's issue.json (see there). Before the
# data goes up, the note of every issue whose issue.json is about to be replaced is thrown away, so that a
# sync cut short after the upload cannot leave a note standing for content the server no longer has.
prune_ok=1
PRUNE_FORGET='cd "$1" 2>/dev/null || exit 0
bad=
coming() {
  [ "$(cat "$1/.issue-seen" 2>/dev/null)" = "$2 $3" ] && return 0
  rm -f "$1/.issue-seen" 2>/dev/null
  [ ! -e "$1/.issue-seen" ] || bad=1
}'
forget=$(for j in "$OUT"/news/20*/issue.json; do
    d=${j%/issue.json}; d=${d##*/}
    [[ "$d" =~ ^20[0-9]{2}-[0-9]{2}-[0-9]{2}$ && -f "$j" ]] || continue
    printf 'coming %s %s\n' "$d" "$(cksum < "$j" | awk '{print $1 " " $2}')"
  done)
if [ -n "$forget" ]; then
  forget_news() {
    { printf '%s\n' "$PRUNE_FORGET"; printf '%s\n' "$forget"; echo '[ -z "$bad" ]'; } \
      | ssh "$HOST" "sudo -u maglens sh -s -- $DATA/news"
  }
  # tried twice: a note left standing over content that is about to change is what must not happen
  forget_news || { sleep 1; forget_news; } || prune_ok=
fi
# <<< forget-news

echo "== 上传页面图和数据库（增量）"
upload_ok=1
RSYNC_DATA_EXCLUDES=(--exclude '*.tmp' --exclude auth.json --exclude feedback.jsonl --exclude 'access.jsonl*' --exclude 'events.jsonl*' --exclude 'reading.json*')
# Upload images before maglens.sqlite3 and JSON manifests so a mid-upload drop never exposes issues with 404 images.
rsync -az --stats --rsync-path "sudo -u maglens rsync" "${RSYNC_DATA_EXCLUDES[@]}" \
  --exclude '/maglens.sqlite3' --exclude '/news/*/issue.json' --exclude '/wardrobe/*/episode.json' \
  "$OUT"/ "$HOST:$DATA/" \
  | { grep -E "Number of files transferred|Total transferred file size" || true; } || upload_ok=   # rsync failed (grep alone may come up empty)
if [ -n "$upload_ok" ]; then
  rsync -az --stats --rsync-path "sudo -u maglens rsync" "${RSYNC_DATA_EXCLUDES[@]}" \
    "$OUT"/ "$HOST:$DATA/" \
    | { grep -E "Number of files transferred|Total transferred file size" || true; } || upload_ok=
fi

echo "== 重启"
# the new code is up already, so the service is restarted even after a failed data upload; then both
# failures are said, and nothing is pruned
restart_ok=1
ssh "$HOST" 'sudo systemctl restart maglens && for i in 1 2 3 4 5 6 7 8 9 10; do
  systemctl is-active --quiet maglens && curl -fsS -o /dev/null --max-time 2 http://127.0.0.1:8765/api/me && echo active && exit 0
  sleep 0.5
done; exit 1' || restart_ok=
if [ -z "$upload_ok" ]; then echo "✗ 页面图和数据没传完（rsync 的报错在上面），再跑一次同步把数据补上。"; fi
if [ -z "$restart_ok" ]; then echo "✗ 服务没起来，到服务器上看日志：sudo journalctl -u maglens -n 50"; fi
if [ -z "$upload_ok" ] || [ -z "$restart_ok" ]; then exit 1; fi

# >>> prune-news  (tests/test_sync_prune.py runs this part on its own)
echo "== 清理日潮速报里不再用的图"
# An issue imported again gives its changed pictures new names, and the upload above never deletes, so the old
# files would stay on the server for good. A picture is removed only when all of these hold:
#   - the local export has its issue (with an issue.json) but no longer has this file;
#   - the issue.json now on the server does not mention it (a failed upload cannot cost a picture in use);
#   - that issue.json has been the same on the server for more than a day. Readers who have the issue open
#     still get the old pictures, and a bad re-import can still be put back. This step keeps the count
#     itself: on every sync it notes, in <issue>/.issue-seen on the server, the checksum of each issue.json
#     that is not the one noted there already; the note's file time is then when that content was first
#     seen (and the part before the upload throws a note away as soon as other content is on its way).
#     File times of issue.json itself say nothing: every export writes it anew and rsync touches it.
# So the sync that brings a changed issue never removes anything of it; a later one, a day on or more, does.
# Issues the local export does not have are left alone: taking a whole issue down is still done by hand.
# Only names an import can produce are looked at. If this step fails, the release itself is not affected.
# first call: note what each issue.json is now ("!<issue>" when that cannot be done), then list every issue's files
PRUNE_LIST='cd "$1" 2>/dev/null || exit 0
for j in 20*/issue.json; do
  [ -f "$j" ] || continue
  d=${j%/*}
  sum=$( { cksum < "$j"; } 2>/dev/null | awk "{print \$1 \" \" \$2}" )
  [ -n "$sum" ] || { echo "!$d"; continue; }
  [ "$(cat "$d/.issue-seen" 2>/dev/null)" = "$sum" ] && continue
  { printf "%s\n" "$sum" > "$d/.issue-seen"; } 2>/dev/null
  [ "$(cat "$d/.issue-seen" 2>/dev/null)" = "$sum" ] || echo "!$d"
done
find . -mindepth 2 -maxdepth 2 -type f'
# second call, "gone <date>/<file>" per candidate, sorted: prints the path when removed, "!" + path when it
# should go but could not be removed
PRUNE_REMOTE='cd "$1" || exit 1
last=; ok=
settled() {
  sum=$( { cksum < "$1/issue.json"; } 2>/dev/null | awk "{print \$1 \" \" \$2}" )
  [ -n "$sum" ] && [ "$(cat "$1/.issue-seen" 2>/dev/null)" = "$sum" ] || return 1
  [ -n "$(find "$1/.issue-seen" -mmin +1440 2>/dev/null)" ]
}
gone() {
  d=${1%%/*}; f=${1#*/}
  if [ "$d" != "$last" ]; then last=$d; if settled "$d"; then ok=1; else ok=; fi; fi
  [ -n "$ok" ] || return 0
  grep -qF "\"$f\"" "$d/issue.json"
  [ $? -eq 1 ] || return 0
  rm -f -- "$1" 2>/dev/null
  if [ -e "$1" ]; then echo "!$1"; else echo "$1"; fi
}'
if listed=$(printf '%s\n' "$PRUNE_LIST" | ssh "$HOST" "sudo -u maglens sh -s -- $DATA/news"); then
  nonote=$(printf '%s\n' "$listed" | grep -c '^!' || true)
  if [ "$nonote" -gt 0 ]; then echo "✗ 有 $nonote 期线上的数据读不了或记不下时间（看看线上速报目录的权限和磁盘），这几期的旧图不会清理"; fi
  stale=$(printf '%s\n' "$listed" | sed 's|^\./||' \
    | { grep -E '^20[0-9]{2}-[0-9]{2}-[0-9]{2}/[A-Za-z0-9_-]+\.(webp|jpg|jpeg|png)$' || true; } \
    | while IFS= read -r f; do
        if [ -f "$OUT/news/${f%%/*}/issue.json" ] && [ ! -e "$OUT/news/$f" ]; then printf '%s\n' "$f"; fi
      done | sort)
  if [ -z "$stale" ]; then echo "没有要清理的"
  elif [ -z "${prune_ok:-}" ]; then echo "✗ 上传前没能核对线上的记录，这次不清理，下次同步再试"
  else
    # a call that fails half-way still leaves what was printed so far: some may be gone already
    if removed=$({ printf '%s\n' "$PRUNE_REMOTE"; printf '%s\n' "$stale" | sed 's/^/gone /'; echo true; } \
        | ssh "$HOST" "sudo -u maglens sh -s -- $DATA/news"); then rc=0; else rc=$?; fi
    n=$(printf '%s\n' "$removed" | grep -c '^[^!]' || true)
    bad=$(printf '%s\n' "$removed" | grep -c '^!' || true)
    if [ "$rc" -eq 255 ]; then echo "✗ 清理中途断了：已删 $n 个，剩下的下次同步再删"
    elif [ "$rc" -ne 0 ]; then echo "✗ 清理没做完（线上返回 ${rc}，看看线上速报目录的权限）：已删 $n 个，剩下的下次同步再试"
    else
      kept=$(( $(printf '%s\n' "$stale" | wc -l) - n - bad ))
      msg="删掉 $n 个"
      if [ "$kept" -gt 0 ]; then msg="${msg}，另有 $kept 个先留着（这一期线上的数据一天内变过，或线上还在用），以后同步时再删"; fi
      if [ "$bad" -gt 0 ]; then msg="${msg}；✗ 有 $bad 个没删成（看看线上这些文件的权限）"; fi
      echo "$msg"
    fi
  fi
else
  echo "✗ 没读到线上的文件列表，这次不清理"
fi
# <<< prune-news

# >>> prune-wardrobe  (tests/test_sync_prune.py runs this part on its own)
# The upload never deletes, so an episode taken out of the export, and the pictures a re-import gave new names
# (each name carries a hash of the picture), would stay on the server for good. The user agreed on 2026-12-04
# that these go on every sync, at once: there is no day's wait as for the dispatch above, because an episode is
# put back by importing it again from the hand-drawn workspace, which gives its pictures the same names.
#   - an episode folder the export no longer has AND that was withdrawn on purpose (`python -m maglens.wardrobe
#     withdraw`, noted in the export's wardrobe/withdrawn.txt). One that merely went missing from the export is far
#     more likely a broken export (say a validation change that turns local episodes down) than a decision: it stays,
#     and the step says so;
#   - in an episode the export has (with its episode.json), a picture the export no longer has and the
#     episode.json now on the server does not name (a failed upload cannot cost a picture in use), and any
#     *.tmp an interrupted export left there before the upload stopped taking them.
# Readers who have such an episode open at that moment lose its old pictures until they reload.
# Without a wardrobe/ folder in the export nothing is touched. Only names the importer can produce are looked at.
if [ -d "$OUT/wardrobe" ]; then
  echo "== 清理电影衣橱里不再用的期和图"
  WD_LIST='cd "$1" 2>/dev/null || exit 0
find . -mindepth 1 -maxdepth 1 -type d | sed "s|^\./|d |"
find . -mindepth 2 -maxdepth 2 -type f | sed "s|^\./|f |"'
  # "ep <slug>" / "img <slug>/<file>" per line: prints the path when removed, "!" + path when it could not be
  WD_REMOTE='cd "$1" || exit 1
gone() {
  if [ -e "$1" ]; then echo "!$1"; else echo "$1"; fi
}
ep() {
  rm -rf -- "$1" 2>/dev/null
  gone "$1"
}
img() {
  [ -f "${1%%/*}/episode.json" ] || return 0
  grep -qF "\"${1#*/}\"" "${1%%/*}/episode.json" 2>/dev/null
  [ $? -eq 1 ] || return 0
  rm -f -- "$1" 2>/dev/null
  gone "$1"
}'
  WD_SLUG='[a-z0-9][a-z0-9_-]{0,47}'
  if wd_listed=$(printf '%s\n' "$WD_LIST" | ssh "$HOST" "sudo -u maglens sh -s -- $DATA/wardrobe"); then
    wd_eps=; wd_odd=
    for s in $(printf '%s\n' "$wd_listed" | sed -n 's/^d //p' | { grep -E "^${WD_SLUG}\$" || true; } | sort); do
      if [ -d "$OUT/wardrobe/$s" ]; then continue; fi
      if grep -qxF -- "$s" "$OUT/wardrobe/withdrawn.txt" 2>/dev/null; then wd_eps="${wd_eps}ep $s"$'\n'
      else wd_odd="${wd_odd} $s"; fi
    done
    wd_stale=$( {
      if [ -n "$wd_eps" ]; then printf '%s' "$wd_eps"; fi
      printf '%s\n' "$wd_listed" | sed -n 's/^f //p' \
        | { grep -E "^${WD_SLUG}/([A-Za-z0-9_-]{1,64}\.(webp|jpg|jpeg|png)|[A-Za-z0-9_.-]{1,80}\.tmp)\$" || true; } \
        | while IFS= read -r f; do
            if [ -f "$OUT/wardrobe/${f%%/*}/episode.json" ] && { [ ! -e "$OUT/wardrobe/$f" ] || [ "${f%.tmp}" != "$f" ]; }; then
              printf 'img %s\n' "$f"
            fi
          done
    } )
    if [ -z "$wd_stale" ]; then
      if [ -z "$wd_odd" ]; then echo "没有要清理的"; fi
    else
      if wd_removed=$({ printf '%s\n' "$WD_REMOTE"; printf '%s\n' "$wd_stale"; echo true; } \
          | ssh "$HOST" "sudo -u maglens sh -s -- $DATA/wardrobe"); then rc=0; else rc=$?; fi
      eps=$(printf '%s\n' "$wd_removed" | { grep -cE "^${WD_SLUG}\$" || true; })
      imgs=$(printf '%s\n' "$wd_removed" | { grep -cE "^${WD_SLUG}/" || true; })
      bad=$(printf '%s\n' "$wd_removed" | grep -c '^!' || true)
      if [ "$rc" -ne 0 ]; then echo "✗ 清理没做完（线上返回 ${rc}）：已删 $eps 期、$imgs 张图，剩下的下次同步再删"
      else
        kept=$(( $(printf '%s\n' "$wd_stale" | wc -l) - eps - imgs - bad ))
        msg="删掉 $eps 期、$imgs 张图"
        if [ "$kept" -gt 0 ]; then msg="${msg}，另有 $kept 张先留着（线上的 episode.json 还提到它们，或者还没传上去；下次同步再看）"; fi
        if [ "$bad" -gt 0 ]; then msg="${msg}；✗ 有 $bad 个没删成（看看线上电影衣橱目录的权限）"; fi
        echo "$msg"
      fi
    fi
    if [ -n "$wd_odd" ]; then
      echo "✗ 线上有导出包里没有的期：${wd_odd# }。没有用 withdraw 撤下，所以没删；多半是本机导入的数据现在通不过检查（python -m maglens.wardrobe list 看看）。真要撤下：python -m maglens.wardrobe withdraw <期>，再同步"
    fi
  else
    echo "✗ 没读到线上电影衣橱的文件列表，这次不清理"
  fi
fi
# <<< prune-wardrobe
echo "完成。"
