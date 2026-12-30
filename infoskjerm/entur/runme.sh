#!/usr/bin/env bash

# exec python -m uvicorn main:app --reload --host 0.0.0.0 --port 8000
export NOMINATIM_USER_AGENT="infoskjerm-entur/1.0 (kontakt: roy@karlsbakk.net)"

LISTEN_HOST="127.0.0.1"
LISTEN_PORT="4097"

set -euo pipefail

# Kjør alltid fra mappa der dette skriptet ligger.
cd "$(dirname "$0")"

VENV_DIR="$PWD/.venv"

if [[ -z "${VIRTUAL_ENV:-}" ]]; then
    if [[ ! -f "$VENV_DIR/bin/activate" ]]; then
        echo "Oppretter virtuelt miljø i .venv/ ..."
        python3 -m venv "$VENV_DIR"
    fi

    echo "Aktiverer .venv/ ..."
    # shellcheck disable=SC1091
    source "$VENV_DIR/bin/activate"
else
    echo "Bruker aktivt venv: $VIRTUAL_ENV"
fi

echo "Installerer avhengigheter ..."
python -m pip install -r requirements.txt

echo "Starter FastAPI-appen ..."
# exec python -m uvicorn main:app --reload
# exec python -m uvicorn main:app --reload --host $LISTEN_HOST --port $LISTEN_PORT

exec python -m uvicorn main:app \
    --host $LISTEN_HOST \
    --port $LISTEN_PORT \
    --root-path /entur \
    --proxy-headers \
    --forwarded-allow-ips=127.0.0.1

