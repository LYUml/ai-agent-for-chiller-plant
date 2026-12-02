#!/bin/sh
# Retry only when the linked browser or its page disappeared after login.
while true; do
  node --env-file-if-exists=.env src/whatsapp.js
  status=$?
  [ "$status" -eq 75 ] || exit "$status"
  echo 'WhatsApp browser closed. Reconnecting in 5 seconds.'
  sleep 5 || exit 1
done
