#!/bin/sh
# Import a film-wardrobe episode into a throwaway data folder and serve it on 127.0.0.1:8766.
# Drafts go here, never into ~/.maglens: everything in ~/.maglens/wardrobe goes live with the next sync.sh.
#
#   preview.sh <slug> <test_dir>      e.g. preview.sh ouatih "$SCRATCH/wdtest"
#
# Re-run it after each yaml edit: the import is redone and the running server picks the new data up
# (only a change to maglens/*.py needs the server restarted).
set -e
SLUG=$1
D=${2:?usage: preview.sh <slug> <test_dir>}
APP="$HOME/Projects/maglens"
WS="$HOME/Projects/maglens-hand-drawn"
mkdir -p "$D/data" "$D/mags"
D=$(cd "$D" && pwd)

"$APP/.venv/bin/python" -m maglens.wardrobe --data-dir "$D/data" import "$WS/episodes/$SLUG"

PID=$(lsof -nP -iTCP:8766 -sTCP:LISTEN -t 2>/dev/null | head -1)
if [ -n "$PID" ]; then
  ARGS=$(ps -o args= -p "$PID")
  case "$ARGS" in
    *"--data-dir $D/data"*) ;;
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
fi
echo "preview: http://127.0.0.1:8766/#/wardrobe/$SLUG   (data: $D/data)"
