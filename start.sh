#!/bin/sh
cd "$(dirname "$0")" || exit 1
[ -x .venv/bin/python ] || { echo "Run: python3 install.py"; exit 1; }
exec .venv/bin/python app/server.py "$@"
