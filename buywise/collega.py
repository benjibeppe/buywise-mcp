"""Collega BuyWise all'app Claude e a Codex per l'utente corrente."""

import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
from pathlib import Path

CLAUDE = Path.home() / "Library/Application Support/Claude/claude_desktop_config.json"
CODEX = Path(os.getenv("CODEX_HOME") or Path.home() / ".codex") / "config.toml"
# Una lista nel carrello può superare i 60 secondi che Codex concede di solito.
CODEX_TIMEOUT = 120
DOCKER_PATHS = (
    "/usr/local/bin/docker",
    "/opt/homebrew/bin/docker",
    str(Path.home() / ".docker/bin/docker"),
    "/Applications/Docker.app/Contents/Resources/bin/docker",
)
# Un container per ogni sessione: con docker exec il collegamento cadeva a ogni
# docker compose up che ricreava buywise-mcp. --rm lo elimina alla chiusura.
DOCKER_ARGS = [
    "compose",
    "--project-directory",
    str(Path(__file__).resolve().parents[1]),
    "run",
    "--rm",
    "-T",
    "--no-deps",
    "mcp",
    "python",
    "-m",
    "buywise.server",
    "--stdio",
]
TIMEOUT = 60


def find_docker() -> str:
    # L'app Claude non eredita il PATH del Terminale, serve il percorso assoluto.
    for path in (shutil.which("docker"), *DOCKER_PATHS):
        if path and os.access(path, os.X_OK):
            return os.path.abspath(path)
    raise SystemExit("Docker non trovato. Installa o avvia Docker Desktop.")


def find_buywise() -> str:
    """Il comando installato accanto a questo Python, che resta lì dopo gli aggiornamenti."""
    path = Path(sys.executable).with_name("buywise")
    if not path.is_file():
        raise SystemExit("Installa prima BuyWise con sh installa.sh.")
    return str(path)


def list_tools(command: list[str]) -> list[str]:
    """Apre una sessione MCP come farebbe Claude ed elenca gli strumenti."""
    process = subprocess.Popen(
        command, stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True
    )
    timer = threading.Timer(TIMEOUT, process.kill)
    timer.start()

    def send(**message):
        process.stdin.write(json.dumps({"jsonrpc": "2.0", **message}) + "\n")
        process.stdin.flush()

    def receive(number):
        for line in process.stdout:
            message = json.loads(line)
            if message.get("id") == number:
                return message["result"]
        raise OSError("Nessuna risposta dal server")

    try:
        send(
            id=1,
            method="initialize",
            params={
                "protocolVersion": "2025-06-18",
                "capabilities": {},
                "clientInfo": {"name": "collega", "version": "1"},
            },
        )
        receive(1)
        send(method="notifications/initialized")
        send(id=2, method="tools/list")
        return [tool["name"] for tool in receive(2)["tools"]]
    finally:
        timer.cancel()
        process.kill()
        process.communicate()


def _save(path: Path, original: bytes, text: str):
    """Sostituisce il file in un colpo solo. Accanto restano la versione di partenza, mai
    sovrascritta, e quella precedente."""
    if original:
        backup = path.with_name(path.name + ".buywise-backup")
        if backup.exists():
            backup = path.with_name(path.name + ".buywise-backup-precedente")
        backup.touch(mode=0o600)
        backup.chmod(0o600)  # Il file può esistere già, con permessi più larghi.
        backup.write_bytes(original)
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as file:
        file.write(text.encode())
    os.replace(file.name, path)


# Campi che descrivono il collegamento, da sostituire. Gli altri li ha scelti l'utente.
COLLEGAMENTO = {"command", "args", "type", "url"}


def _scelte(old):
    """Impostazioni da conservare. Da un collegamento via indirizzo passano solo quelle
    che non possono contenere credenziali."""
    if not isinstance(old, dict):
        return {}
    if "command" not in old:
        safe = {"enabled", "disabled", "tools", "enabled_tools", "disabled_tools"}
        safe |= {"startup_timeout_sec", "startup_timeout_ms", "tool_timeout_sec"}
        return {k: v for k, v in old.items() if k in safe}
    return {k: v for k, v in old.items() if k not in COLLEGAMENTO}


def link_claude(path: Path, command: str, args: list[str]) -> bool:
    """Aggiunge BuyWise conservando il resto. Restituisce False se era già presente."""
    path = path.resolve()
    original = path.read_bytes() if path.exists() else b""
    config = json.loads(original) if original.strip() else {}
    if not isinstance(config, dict) or not isinstance(
        config.setdefault("mcpServers", {}), dict
    ):
        raise ValueError("Struttura inattesa")
    old = config["mcpServers"].get("buywise")
    entry = {"command": command, "args": args, **_scelte(old)}
    if old == entry:
        return False
    config["mcpServers"]["buywise"] = entry
    _save(path, original, json.dumps(config, indent=2, ensure_ascii=False) + "\n")
    return True


def _toml(value):
    if isinstance(value, dict):
        rows = (f"{json.dumps(k)} = {_toml(v)}" for k, v in value.items())
        return "{ " + ", ".join(rows) + " }"
    try:
        return json.dumps(value, ensure_ascii=False)
    except TypeError as error:
        raise ValueError("Valore inatteso") from error


def link_codex(path: Path, command: str, args: list[str]) -> bool:
    """Come link_claude. Sostituisce solo il collegamento e conserva commenti e permessi."""
    # Con Docker questo file gira anche sul Python di macOS, che non ha tomllib.
    import tomllib

    path = path.resolve()
    original = path.read_bytes() if path.exists() else b""
    text = original.decode()
    config = tomllib.loads(text)
    servers = config.setdefault("mcp_servers", {})
    old = servers.get("buywise", {})
    entry = {"command": command, "args": args, **_scelte(old)}
    entry["tool_timeout_sec"] = max(CODEX_TIMEOUT, entry.get("tool_timeout_sec", 0))
    if old == entry:
        return False
    servers["buywise"] = entry
    kept, skip = [], False
    for line in text.splitlines(keepends=True):
        if line.lstrip().startswith("["):
            skip = re.match(
                r"""\s*\[\s*mcp_servers\.["']?buywise["']?(?!\.tools\b)[\].]""", line
            )
        if not skip or line.lstrip().startswith("#"):
            kept.append(line)
    values = {k: v for k, v in entry.items() if k != "tools"}
    lines = [f"{json.dumps(k)} = {_toml(v)}" for k, v in values.items()]
    section = "\n".join(["[mcp_servers.buywise]", *lines])
    text = "".join(kept).rstrip() + "\n\n" + section + "\n"
    if tomllib.loads(text) != config:
        raise ValueError("Struttura inattesa")
    _save(path, original, text.lstrip())
    return True


def _link(name: str, path: Path, link, *command) -> bool:
    if not path.parent.is_dir():
        print(f"{name}: non trovato su questo computer, saltato.")
        return False
    try:
        added = link(path, *command)
    except ValueError as error:
        raise SystemExit(
            f"Configurazione di {name} non leggibile, lasciata invariata: {path}"
        ) from error
    print(f"{name}: {'collegato' if added else 'già collegato'}.")
    return True


def main(docker=False):
    command, args = (
        (find_docker(), DOCKER_ARGS) if docker else (find_buywise(), ["server"])
    )
    try:
        tools = list_tools([command, *args])
    except (OSError, ValueError, KeyError) as error:
        fix = "docker compose up -d --build" if docker else "di nuovo sh installa.sh"
        raise SystemExit(f"BuyWise non risponde. Esegui {fix} e riprova.") from error
    print(f"BuyWise risponde con {len(tools)} strumenti.")
    claude = _link("App Claude", CLAUDE, link_claude, command, args)
    # Con Docker Codex usa l'indirizzo HTTP del container, vedi README.
    codex = not docker and _link("Codex", CODEX, link_codex, command, args)
    if claude:
        print("Chiudi Claude con Cmd+Q e riaprilo.")
    if codex:
        print("In Codex apri una nuova sessione. Riavvia l'app ChatGPT se è aperta.")


if __name__ == "__main__":
    main(docker="--docker" in sys.argv[1:])
