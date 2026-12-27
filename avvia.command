#!/bin/bash
set -eu
cd "$(dirname "$0")"
command -v docker >/dev/null || { echo "Docker non trovato nel PATH."; exit 1; }
docker info >/dev/null || { echo "Motore Docker non disponibile. Attendi il termine dell'aggiornamento e avvia Docker Desktop."; exit 1; }
docker compose up --build
