#!/bin/zsh -f
cd -- "${0:A:h}" || exit 1
export PATH="/opt/homebrew/bin:/usr/local/bin:$PATH"

umask 077
mkdir -p data && touch data/.whatsapp-launch.lock || exit 1
zmodload zsh/system || exit 1
zsystem flock -t 0 data/.whatsapp-launch.lock 2>/dev/null || exit 0

# Keep the terminal available only for pairing. Errors stay in the local data directory.
exec 3>&1 >/dev/null 2>data/whatsapp-bot.log
export WA_QR_FD=3
if ! node -e 'process.exit(Number(process.versions.node.split(".")[0]) >= 24 ? 0 : 1)'; then
  print -u2 'Node.js 24 or newer is required.'
  exit 1
fi
/bin/sh scripts/start-whatsapp.sh
exit $?
