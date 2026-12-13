#!/usr/bin/env bash
# Server -> this Mac: back up the files that exist only on the server (accounts, reader feedback, access log, reading positions).
#   deploy/backup.sh admin@<server>      # into ~/.maglens/server-backup/, keeps the newest 30
# auth.json holds password hashes and the session signing key: the backup dir is 700; keep it out of
# iCloud and other synced folders.
set -euo pipefail
HOST=${1:?usage: deploy/backup.sh user@server}
DEST=${MAGLENS_BACKUP_DIR:-$HOME/.maglens/server-backup}
KEEP=${MAGLENS_BACKUP_KEEP:-30}
mkdir -p "$DEST" && chmod 700 "$DEST"
OUT="$DEST/maglens-$(date +%Y%m%d-%H%M%S).tgz"
umask 077
trap 'rm -f "${OUT}.part"' EXIT          # never leave a half-written copy of auth.json behind
ssh "$HOST" 'sudo -n true' 2>/dev/null || { echo "✗ ${HOST}: sudo needs a password"; exit 1; }
# GNU tar exits 1 when live logs or guest files change while reading; only >=2 is a real tar error.
ssh "$HOST" 'sudo -n sh -c "cd /opt/maglens/data && files=\$(ls -d auth.json feedback.jsonl access.jsonl access.jsonl.1 events.jsonl events.jsonl.1 reading.json reading.json.guests 2>/dev/null || true) && [ -n \"\$files\" ] && { tar --warning=no-file-changed --warning=no-file-removed -czf - \$files; rc=\$?; [ \$rc -eq 0 ] || [ \$rc -eq 1 ]; }"' > "${OUT}.part"
# Check auth.json without piping tar -tzf into grep -q (which triggers SIGPIPE/141 under pipefail on big archives).
tar -tzf "${OUT}.part" auth.json >/dev/null 2>&1 || { echo "✗ auth.json missing from the backup, giving up"; exit 1; }
mv "${OUT}.part" "$OUT"
SUMMARY=$(tar -tzf "$OUT" | awk -F/ '
  $1 == "reading.json.guests" { if ($2 != "") g++; next }
  { top[$1] = 1 }
  END {
    for (k in top) printf "%s ", k
    if (g > 0) printf "reading.json.guests(%d)", g
  }')
echo "backed up -> ${OUT} (${SUMMARY% })"
i=0
while IFS= read -r old; do
  i=$((i + 1))
  if [ "$i" -gt "$KEEP" ]; then rm -f -- "$old"; fi
done < <(ls -1t "$DEST"/maglens-*.tgz 2>/dev/null || true)
