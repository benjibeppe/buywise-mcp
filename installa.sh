#!/bin/sh
# Installa o aggiorna BuyWise e lo collega a Claude e Codex.
# Da una cartella scaricata usa quel codice, altrimenti prende l'ultima versione da GitHub.
set -eu

url="https://github.com/benjibeppe/buywise-mcp/archive/refs/heads/main.zip"
raw="https://raw.githubusercontent.com/benjibeppe/buywise-mcp/main"
here=$(cd "$(dirname "$0")" && pwd)

uv=$(command -v uv || echo "$HOME/.local/bin/uv")
if [ ! -x "$uv" ]; then
  echo "Installo uv, che scarica Python e le librerie."
  curl -LsSf https://astral.sh/uv/install.sh | sh
fi

# Le stesse versioni di uv.lock, comprese le librerie indirette.
work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT
limits="$work/librerie.txt"
export_limits() {
  "$uv" export --project "$1" --frozen --no-dev --no-emit-project --no-hashes -q -o "$limits"
}

if [ -f "$here/installa.sh" ] && [ -f "$here/pyproject.toml" ]; then
  export_limits "$here"
  "$uv" tool install --python 3.12 --reinstall-package buywise-mcp \
    --constraints "$limits" --editable "$here"
else
  for file in pyproject.toml uv.lock; do
    curl -fLsS "$raw/$file" -o "$work/$file"
  done
  export_limits "$work"
  "$uv" tool install --python 3.12 --refresh-package buywise-mcp \
    --reinstall-package buywise-mcp --constraints "$limits" "buywise-mcp @ $url"
fi

"$("$uv" tool dir --bin)/buywise" collega
command -v buywise >/dev/null || "$uv" tool update-shell
