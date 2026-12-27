"""Prova reale di trova_capi via HTTP. Salva i provini in prove/, esclusa da Git,
o nella cartella indicata."""

import base64
import json
import sys
from pathlib import Path

import httpx

URL = "http://127.0.0.1:18431/mcp"
HEADERS = {"Accept": "application/json, text/event-stream"}
CASES = {
    "jeans": {
        "ricerche": ["Levi's 501", "jeans dritti vita alta"],
        "colore": "bianco",
        "taglia": "W32",
        "genere": "uomo",
        "budget": 4000,
        "priorita": "risparmio",
        "ordine": "prezzo",
    },
    "maglione": {
        "ricerche": ["maglione trecce girocollo", "maglione girocollo"],
        "colore": "blu scuro",
        "materiale": "lana",
        "taglia": "M",
        "genere": "donna",
    },
}


def call(method, params):
    body = {"jsonrpc": "2.0", "id": 1, "method": method, "params": params}
    response = httpx.post(URL, json=body, headers=HEADERS, timeout=90)
    response.raise_for_status()
    return response.json()["result"]


folder = Path(sys.argv[1] if sys.argv[1:] else Path(__file__).parents[1] / "prove")
folder.mkdir(parents=True, exist_ok=True)
print(sorted(t["name"] for t in call("tools/list", {})["tools"]))
for name, arguments in CASES.items():
    result = call("tools/call", {"name": "trova_capi", "arguments": arguments})
    for part in result["content"]:
        if part["type"] == "image":
            data = base64.b64decode(part["data"])
            (folder / f"{name}.jpg").write_bytes(data)
            print(name, "provino", len(data), "byte")
        else:
            (folder / f"{name}.json").write_text(part["text"], encoding="utf-8")
            print(
                name,
                json.dumps(json.loads(part["text"])["siti"])
                if part["text"].startswith("{")
                else part["text"][:300],
            )
