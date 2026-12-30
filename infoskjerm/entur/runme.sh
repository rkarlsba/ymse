#!/usr/bin/env bash

# macOS / Linux
ET_CLIENT_NAME="min-kollektivapp" NOMINATIM_USER_AGENT="TheisenBot (kontakt: roy@karlsbakk.net)" uvicorn main:app --reload

