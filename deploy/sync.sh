#!/usr/bin/env bash
# 本机 -> 服务器：导出已翻完的杂志，增量上传页面图 + 数据库 + 代码，然后重启服务。
#   deploy/sync.sh ubuntu@服务器IP              # 全部已翻完的杂志
#   deploy/sync.sh ubuntu@服务器IP 2026.12      # 只导出标题包含 2026.12 的（已上传的其他期不受影响）
#
# 要求：ssh 用户能免密 sudo（腾讯云/阿里云的 ubuntu 默认如此）。远端文件一律以 maglens 用户写入，
# 所以服务读写数据库不会有权限问题。auth.json（账号）、feedback.jsonl（读者反馈）、access.jsonl(.1)（访问记录）、events.jsonl(.1)（读者行为）和 reading.json(.guests)（每个账号 / 游客读到哪一页）只在服务器上维护，不会被覆盖。
# 上传数据不带删除，线上多出来的东西都留着；唯一的例外是日潮速报里重新导入后不再用的图（见最后一步）。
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
  | grep -E "Number of files transferred|Total transferred file size" || true

echo "== 重启"
ssh "$HOST" 'sudo systemctl restart maglens && sleep 1 && systemctl is-active maglens'

# >>> prune-news（tests/test_sync_prune.py 单独拿这一段出来跑）
echo "== 清理日潮速报里不再用的图"
# 一期重新导入后图会换名字，旧文件线上没人引用了却还在（上面的上传不带删除）。只删「本机导出里有这一期
# （有 issue.json）、却没有这个文件」的 .webp；本机没有的整期不动——下线一整期仍然要单独删。
# 文件名只认导入时会起的那种（日期目录 / 字母数字下划线连字符 .webp）。这一步没做成不影响这次发布。
if listed=$(ssh "$HOST" "sudo -u maglens sh -c 'cd $DATA/news 2>/dev/null && find . -mindepth 2 -maxdepth 2 -type f -name \"*.webp\" || true'"); then
  stale=$(printf '%s\n' "$listed" | sed 's|^\./||' | { grep -E '^20[0-9]{2}-[0-9]{2}-[0-9]{2}/[A-Za-z0-9_-]+\.webp$' || true; } | while IFS= read -r f; do
    if [ -f "$OUT/news/${f%%/*}/issue.json" ] && [ ! -e "$OUT/news/$f" ]; then printf '%s\n' "$f"; fi
  done)
  if [ -z "$stale" ]; then echo "没有要清理的"
  elif printf '%s\n' "$stale" | ssh "$HOST" "sudo -u maglens sh -c 'cd $DATA/news && xargs rm -f --'"; then
    echo "删掉 $(printf '%s\n' "$stale" | wc -l | tr -d ' ') 个"
  else echo "✗ 没删成，下次同步再试"; fi
else
  echo "✗ 没读到线上的文件列表，这次不清理"
fi
# <<< prune-news
echo "完成。"
