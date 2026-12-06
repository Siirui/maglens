#!/bin/sh
# Import a film-wardrobe episode into a throwaway data folder and serve it on 127.0.0.1:8766.
# Drafts go here, never into ~/.maglens: everything in ~/.maglens/wardrobe goes live with the next sync.sh.
#
#   preview.sh <folder> <test_dir>      e.g. preview.sh ouatih "$SCRATCH/wdtest"
#
# <folder> is episodes/<folder> in the workspace. The site names the episode by the yaml's episode_id: keep the
# two the same (when they differ the script says so and prints the URL with episode_id).
# Re-run it after each yaml edit: the import is redone and the running server picks the new data up
# (only a change to maglens/*.py needs the server restarted).
set -e
FOLDER=${1:?usage: preview.sh <folder> <test_dir>}
D=${2:?usage: preview.sh <folder> <test_dir>}
APP="$HOME/Projects/maglens"
WS="$HOME/Projects/maglens-hand-drawn"
PY="$APP/.venv/bin/python"
mkdir -p "$D/data" "$D/mags"
D=$(cd "$D" && pwd)

OUT=$("$PY" -m maglens.wardrobe --data-dir "$D/data" import "$WS/episodes/$FOLDER" 2>&1) || {
  printf '%s\n' "$OUT"; echo "!! the import failed"; exit 1; }
printf '%s\n' "$OUT"
# the slug the import really used, from its own last line: 已导入电影衣橱：<slug> · 《…》…
SLUG=$(printf '%s\n' "$OUT" | sed -n 's/^已导入电影衣橱：\([a-z0-9_-]*\) · .*/\1/p' | tail -1)
[ -n "$SLUG" ] || { echo "!! could not read the episode's slug from the import's output"; exit 1; }
[ "$SLUG" = "$FOLDER" ] || echo "!! the site calls this episode $SLUG, not $FOLDER (episode_id): use $SLUG with pinsheet.py and shots.py"

PID=$(lsof -nP -iTCP:8766 -sTCP:LISTEN -t 2>/dev/null | head -1)
if [ -n "$PID" ]; then
  ARGS=$(ps -ww -o args= -p "$PID")   # -ww: never cut a long data path short
  case "$ARGS" in
    *"--data-dir $D/data "*|*"--data-dir $D/data") ;;
    *) echo "!! 8766 is already served from another data folder:"; echo "   $ARGS"
       echo "   import there instead (--data-dir), or stop that server first if it is yours"; exit 1 ;;
  esac
else
  (cd "$APP" && nohup .venv/bin/python run.py --manual --data-dir "$D/data" --dir "$D/mags" \
     --port 8766 --no-browser > "$D/server.log" 2>&1 &)
  for _ in 1 2 3 4 5 6 7 8 9 10 11 12 13 14 15; do
    curl -s -o /dev/null http://127.0.0.1:8766/ && break
    sleep 1
  done
  if ! curl -s -o /dev/null http://127.0.0.1:8766/; then
    echo "!! the preview server did not come up; the end of $D/server.log:"
    tail -20 "$D/server.log"
    exit 1
  fi
fi
echo "preview: http://127.0.0.1:8766/#/wardrobe/$SLUG   (data: $D/data)"
