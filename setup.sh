#!/bin/sh
# Create the virtual environment and install KoboSync's dependencies.
set -e
cd "$(dirname "$0")"
PY="${PYTHON:-python3}"
"$PY" -m venv .venv
.venv/bin/pip install --upgrade pip
.venv/bin/pip install -r requirements.txt
.venv/bin/python -c "import kobosync.app, kobosync.kobo_api; print('KoboSync OK')"
command -v kepubify >/dev/null || [ -x /opt/homebrew/bin/kepubify ] || [ -x /usr/local/bin/kepubify ] || \
  echo "Note: kepubify not found. EPUBs will be sent as plain EPUB until you run: brew install kepubify"
echo "Done. Start KoboSync with ./run.sh"
