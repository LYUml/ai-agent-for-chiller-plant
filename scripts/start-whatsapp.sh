#!/bin/sh
# Retry only when the linked browser or its page disappeared after login.
while true; do
  node --env-file-if-exists=.env src/whatsapp.js
  status=$?
  [ "$status" -eq 75 ] || exit "$status"
  echo 'WhatsApp 浏览器已关闭，5 秒后重新连接。'
  sleep 5 || exit 1
done
