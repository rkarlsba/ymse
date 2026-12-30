#!/usr/bin/env bash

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
exec python -m uvicorn main:app --reload
