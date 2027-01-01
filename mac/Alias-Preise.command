#!/bin/zsh
cd "$HOME/alias-scraper" || exit 1
if ! curl -sf "http://127.0.0.1:8765/api/status" >/dev/null; then
  /usr/bin/python3 "$HOME/alias-scraper/app.py" >/tmp/alias-preise.log 2>&1 &
  sleep 1
fi
open "http://127.0.0.1:8765"
