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
rsync -az --delete --rsync-path "sudo -u maglens rsync" \
  --exclude .git --exclude .venv --exclude __pycache__ --exclude .pytest_cache --exclude tests --exclude '*.pdf' --exclude .DS_Store \
  ./ "$HOST:$APP/"
ssh "$HOST" "sudo -u maglens $APP/.venv/bin/pip install -q -r $APP/requirements.txt"

echo "== 上传页面图和数据库（增量）"
rsync -az --stats --rsync-path "sudo -u maglens rsync" --exclude auth.json --exclude feedback.jsonl --exclude 'access.jsonl*' --exclude 'events.jsonl*' --exclude 'reading.json*' "$OUT"/ "$HOST:$DATA/" \
  | { grep -E "Number of files transferred|Total transferred file size" || true; }   # only grep may come up empty: a failed upload stops here

echo "== 重启"
ssh "$HOST" 'sudo systemctl restart maglens && sleep 1 && systemctl is-active maglens'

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
#     seen. File times of issue.json itself say nothing: every export writes it anew and rsync touches it.
# So the sync that brings a changed issue never removes anything of it; a later one, a day on or more, does.
# Issues the local export does not have are left alone: taking a whole issue down is still done by hand.
# Only names an import can produce are looked at. If this step fails, the release itself is not affected.
# first call: note what each issue.json is now, then list the files of every issue
PRUNE_LIST='cd "$1" 2>/dev/null || exit 0
for j in 20*/issue.json; do
  [ -f "$j" ] || continue
  sum=$( { cksum < "$j"; } 2>/dev/null ) && [ -n "$sum" ] || continue
  [ "$(cat "${j%/*}/.issue-seen" 2>/dev/null)" = "$sum" ] || printf "%s\n" "$sum" > "${j%/*}/.issue-seen"
done 2>/dev/null
find . -mindepth 2 -maxdepth 2 -type f'
# second call, "gone <date>/<file>" per candidate, sorted: prints the path when removed, "!" + path when it
# should go but could not be removed
PRUNE_REMOTE='cd "$1" || exit 1
last=; ok=
settled() {
  sum=$( { cksum < "$1/issue.json"; } 2>/dev/null ) && [ -n "$sum" ] || return 1
  [ "$(cat "$1/.issue-seen" 2>/dev/null)" = "$sum" ] || return 1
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
  stale=$(printf '%s\n' "$listed" | sed 's|^\./||' \
    | { grep -E '^20[0-9]{2}-[0-9]{2}-[0-9]{2}/[A-Za-z0-9_-]+\.(webp|jpg|jpeg|png)$' || true; } \
    | while IFS= read -r f; do
        if [ -f "$OUT/news/${f%%/*}/issue.json" ] && [ ! -e "$OUT/news/$f" ]; then printf '%s\n' "$f"; fi
      done | sort)
  if [ -z "$stale" ]; then echo "没有要清理的"
  elif removed=$({ printf '%s\n' "$PRUNE_REMOTE"; printf '%s\n' "$stale" | sed 's/^/gone /'; echo true; } \
      | ssh "$HOST" "sudo -u maglens sh -s -- $DATA/news"); then
    n=$(printf '%s\n' "$removed" | grep -c '^[^!]' || true)
    bad=$(printf '%s\n' "$removed" | grep -c '^!' || true)
    kept=$(( $(printf '%s\n' "$stale" | wc -l) - n - bad ))
    msg="删掉 $n 个"
    if [ "$kept" -gt 0 ]; then msg="${msg}，另有 $kept 个先留着（这一期线上的数据一天内变过，或线上还在用），以后同步时再删"; fi
    if [ "$bad" -gt 0 ]; then msg="${msg}；✗ 有 $bad 个没删成（看看线上这些文件的权限）"; fi
    echo "$msg"
  else echo "✗ 没删成，下次同步再试"; fi
else
  echo "✗ 没读到线上的文件列表，这次不清理"
fi
# <<< prune-news
echo "完成。"
