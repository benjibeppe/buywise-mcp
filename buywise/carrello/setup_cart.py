"""Attiva il carrello Amazon.it su macOS per l'utente corrente."""

import json
import os
import plistlib
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
LABEL = "com.pesji.buywise.cart"
BASE = Path.home() / "Library/Application Support/BuyWise"
BRIDGE = BASE / "bridge"
AGENT = Path.home() / "Library/LaunchAgents" / f"{LABEL}.plist"
OVERRIDE = ROOT / "compose.override.yaml"
PROFILE = BASE / "Chrome-Amazon-IT"
WORKER = "buywise.carrello.cart_worker"


def write_private(path: Path, data: bytes):
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as file:
        file.write(data)
    os.replace(file.name, path)


# Prime righe dei file generati, compresa quella delle versioni precedenti.
GENERATI = (b"# Generato da buywise carrello --docker", b"# Generato da setup_cart.py")


def personalizzato(data):
    """Vero se il file contiene qualcosa che BuyWise non ha scritto."""
    first, _, rest = data.partition(b"\n")
    return first not in GENERATI or rest != override_text().partition(b"\n")[2]


def override_text():
    return f"""# Generato da buywise carrello --docker
services:
  mcp:
    user: "{os.getuid()}:{os.getgid()}"
    environment:
      BUYWISE_CART_DIR: /bridge
    volumes:
      - type: bind
        source: {json.dumps(str(BRIDGE).replace("$", "$$"))}
        target: /bridge
        bind:
          create_host_path: false
""".encode()


def main(login=False, docker=False):
    if sys.platform != "darwin" or os.getuid() == 0:
        raise SystemExit("Esegui su macOS con il tuo account, senza sudo.")
    if login or not PROFILE.is_dir():
        from buywise.carrello import prova_sessione

        try:
            confirmed = prova_sessione.main()
        except prova_sessione.Error as exc:
            # Il messaggio originale può contenere percorsi e dati della sessione.
            missing = "is not found" in str(exc)
            raise SystemExit(
                "Google Chrome non trovato. Installalo da google.com/chrome e riprova."
                if missing
                else "Chrome non si è avviato o si è chiuso. Chiudi la finestra di "
                "BuyWise, se è aperta, e riprova."
            ) from None
        if not confirmed:
            raise SystemExit(
                "Accesso non confermato. Ripeti buywise carrello --accesso."
            )
    os.umask(0o077)
    uid = os.getuid()
    if docker and (
        OVERRIDE.with_suffix(".yml").exists()
        or (OVERRIDE.exists() and personalizzato(OVERRIDE.read_bytes()))
    ):
        raise SystemExit("Override Compose personalizzato. File lasciato invariato.")

    for directory in (BASE, BRIDGE):
        directory.mkdir(mode=0o700, exist_ok=True)
        if directory.is_symlink() or directory.stat().st_uid != uid:
            raise SystemExit("Cartella BuyWise non sicura. Controlla i permessi.")
        directory.chmod(0o700)

    agent = {
        "Label": LABEL,
        "ProgramArguments": [sys.executable, "-E", "-s", "-B", "-m", WORKER],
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
    print("Carrello attivo.")
    if docker:
        write_private(OVERRIDE, override_text())
        print("Esegui docker compose up -d --build mcp")
    print("Chiudi e riapri Claude. In Codex apri una nuova sessione.")


if __name__ == "__main__":
    main(login="--accesso" in sys.argv[1:], docker="--docker" in sys.argv[1:])
