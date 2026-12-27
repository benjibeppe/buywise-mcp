"""Attiva il carrello Amazon.it su macOS per l'utente corrente."""

import json
import os
import plistlib
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent
LABEL = "com.pesji.buywise.cart"
BASE = Path.home() / "Library/Application Support/BuyWise"
BRIDGE = BASE / "bridge"
AGENT = Path.home() / "Library/LaunchAgents" / f"{LABEL}.plist"
OVERRIDE = ROOT / "compose.override.yaml"
PYTHON = ROOT / ".venv/bin/python"
WORKER = ROOT / "cart_worker.py"


def write_private(path: Path, data: bytes):
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as file:
        file.write(data)
    os.replace(file.name, path)


def main():
    if sys.platform != "darwin" or os.getuid() == 0:
        raise SystemExit("Esegui su macOS con il tuo account, senza sudo.")
    if not (BASE / "Chrome-Amazon-IT").is_dir():
        raise SystemExit("Prima esegui .venv/bin/python prova_sessione.py e accedi.")
    if not PYTHON.is_file() or not WORKER.is_file():
        raise SystemExit("Servono .venv/bin/python e cart_worker.py nel progetto.")
    subprocess.run(
        [str(PYTHON), "-I", "-B", "-c", "import playwright.sync_api, pydantic"],
        check=True,
    )
    os.umask(0o077)
    uid = os.getuid()
    override = f"""# Generato da setup_cart.py
services:
  mcp:
    user: "{uid}:{os.getgid()}"
    environment:
      BUYWISE_CART_DIR: /bridge
    volumes:
      - type: bind
        source: {json.dumps(str(BRIDGE).replace("$", "$$"))}
        target: /bridge
        bind:
          create_host_path: false
""".encode()
    if OVERRIDE.with_suffix(".yml").exists() or (
        OVERRIDE.exists() and OVERRIDE.read_bytes() != override
    ):
        raise SystemExit("Override Compose personalizzato. File lasciato invariato.")

    for directory in (BASE, BRIDGE):
        directory.mkdir(mode=0o700, exist_ok=True)
        if directory.is_symlink() or directory.stat().st_uid != uid:
            raise SystemExit("Cartella BuyWise non sicura. Controlla i permessi.")
        directory.chmod(0o700)

    agent = {
        "Label": LABEL,
        "ProgramArguments": [str(PYTHON), "-E", "-s", "-B", str(WORKER)],
        "WorkingDirectory": str(ROOT),
        "EnvironmentVariables": {"BUYWISE_CART_DIR": str(BRIDGE)},
        "RunAtLoad": True,
        "KeepAlive": True,
        "ThrottleInterval": 10,
        "Umask": 0o077,
        "StandardOutPath": "/dev/null",
        "StandardErrorPath": "/dev/null",
    }
    AGENT.parent.mkdir(parents=True, exist_ok=True)
    write_private(AGENT, plistlib.dumps(agent))
    domain = f"gui/{uid}"
    service = f"{domain}/{LABEL}"
    launchctl = "/bin/launchctl"
    current = subprocess.run(
        [launchctl, "print", service], capture_output=True, check=False
    )
    if current.returncode == 0:
        subprocess.run([launchctl, "bootout", service], check=True)
    # bootout può terminare prima che launchd abbia liberato il nome.
    for delay in (0, 0.3, 1, 2):
        time.sleep(delay)
        result = subprocess.run(
            [launchctl, "bootstrap", domain, str(AGENT)],
            check=False,
            capture_output=True,
        )
        if result.returncode == 0:
            break
        if result.returncode != 5:
            raise SystemExit(result.stderr.decode())
    else:
        raise SystemExit(result.stderr.decode())
    write_private(OVERRIDE, override)
    print("Servizio carrello registrato. Esegui docker compose up -d --build mcp")


if __name__ == "__main__":
    main()
