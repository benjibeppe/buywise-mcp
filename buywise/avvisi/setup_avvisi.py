"""Controllo periodico delle ricerche salvate, con notifica su macOS.

    buywise avvisi                       attiva
    buywise avvisi --prova               mostra una notifica di prova
    buywise avvisi --disattiva
    python3 -m buywise.avvisi.setup_avvisi --docker   attiva, se BuyWise gira in Docker

macOS lo avvia ogni ora. BuyWise interroga i siti solo per le ricerche scadute.
"""

import json
import os
import plistlib
import subprocess
import sys
import tempfile
import time
from pathlib import Path

from buywise.collega import find_docker

ROOT = Path(__file__).resolve().parents[2]
LABEL = "com.pesji.buywise.avvisi"
AGENT = Path.home() / "Library/LaunchAgents" / f"{LABEL}.plist"
LAUNCHCTL = "/bin/launchctl"
HOUR = 3600


def notify(title, text):
    # Il testo passa come argomento, quindi non può diventare codice AppleScript.
    script = (
        "on run argv",
        "display notification (item 2 of argv) with title (item 1 of argv)",
        "end run",
    )
    lines = [part for line in script for part in ("-e", line)]
    subprocess.run(["/usr/bin/osascript", *lines, title, text], check=True, timeout=30)


def message(row):
    count = row["annunci"]
    one = "1 annuncio nuovo o ribassato"
    what = one if count == 1 else f"{count} annunci nuovi o ribassati"
    price = f"{row['minimo'] / 100:.2f}".replace(".", ",")
    return (
        f"BuyWise: {row['nome']}",
        f"{what}, da {price} {row['valuta']}."
        " Chiedi a Claude o Codex le novità di BuyWise.",
    )


def command(docker):
    """BuyWise gira con lo stesso Python di questo script oppure nel container acceso."""
    if not docker:
        return [sys.executable, "-B", "-m", "buywise.avvisi.avvisi"]
    compose = [find_docker(), "compose", "--project-directory", str(ROOT)]
    return [*compose, "exec", "-T", "mcp", "python", "-m", "buywise.avvisi.avvisi"]


def _run(docker, *args, text=None):
    result = subprocess.run(
        [*command(docker), *args],
        cwd=ROOT,
        input=text,
        capture_output=True,
        text=True,
        timeout=900,
        check=False,
    )
    if result.returncode:
        raise SystemExit("Il controllo non è riuscito. Riprovo tra un'ora.")
    return result.stdout


def check(docker=False):
    """Esegue il controllo e notifica. Se non riesce, macOS riprova tra un'ora."""
    lost = 0
    for row in json.loads(_run(docker)):
        try:
            notify(*message(row))
        except (OSError, subprocess.SubprocessError):
            lost += 1  # Resta da avvisare: meglio un doppione che un avviso perso.
            continue
        _run(docker, "--conferma", text=json.dumps([row]))
    if lost:
        raise SystemExit("Una notifica non è partita. Riprovo tra un'ora.")


def enable(docker=False):
    if not docker:
        ready = subprocess.run(
            [sys.executable, "-c", "import buywise.avvisi.avvisi"],
            cwd=ROOT,
            capture_output=True,
            check=False,
        )
        if ready.returncode:
            raise SystemExit("Usa «buywise avvisi», oppure --docker. Vedi README.")
    agent = {
        "Label": LABEL,
        "ProgramArguments": [
            sys.executable,
            "-B",
            "-m",
            "buywise.avvisi.setup_avvisi",
            "--controlla",
            *(["--docker"] if docker else []),
        ],
        "WorkingDirectory": str(ROOT),
        "RunAtLoad": True,
        "StartInterval": HOUR,
        "ProcessType": "Background",
        "StandardOutPath": "/dev/null",
        "StandardErrorPath": "/dev/null",
    }
    AGENT.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=AGENT.parent, delete=False) as file:
        file.write(plistlib.dumps(agent))
    os.replace(file.name, AGENT)
    domain = f"gui/{os.getuid()}"
    subprocess.run(
        [LAUNCHCTL, "bootout", f"{domain}/{LABEL}"], capture_output=True, check=False
    )
    # bootout può terminare prima che launchd abbia liberato il nome.
    for delay in (0, 0.3, 1, 2):
        time.sleep(delay)
        result = subprocess.run(
            [LAUNCHCTL, "bootstrap", domain, str(AGENT)],
            capture_output=True,
            text=True,
            check=False,
        )
        if result.returncode == 0:
            return
    raise SystemExit(result.stderr)


def disable():
    subprocess.run(
        [LAUNCHCTL, "bootout", f"gui/{os.getuid()}/{LABEL}"],
        capture_output=True,
        check=False,
    )
    AGENT.unlink(missing_ok=True)


def main(args):
    if sys.platform != "darwin" or os.getuid() == 0:
        raise SystemExit("Esegui su macOS con il tuo account, senza sudo.")
    docker = "--docker" in args
    args = [arg for arg in args if arg != "--docker"]
    if args == ["--controlla"]:
        check(docker)
    elif args == ["--disattiva"]:
        disable()
        print("Avvisi disattivati. Le ricerche salvate restano.")
    elif args == ["--prova"]:
        notify("BuyWise", "Le notifiche funzionano.")
        print("Notifica inviata. Se non la vedi controlla Impostazioni, Notifiche.")
    elif not args:
        enable(docker)
        print("Avvisi attivi. Per vedere una notifica di prova aggiungi --prova.")
    else:
        raise SystemExit(__doc__)


if __name__ == "__main__":
    main(sys.argv[1:])
