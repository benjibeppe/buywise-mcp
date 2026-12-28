"""Scelta locale: leggere prezzo e taglia Amazon con il profilo Chrome dell'utente.

Spenta finché l'utente non la accende dal Terminale. Nessuno strumento MCP può cambiarla,
quindi neppure un annuncio che contiene istruzioni per l'assistente.
"""

# regions legge ~/.buywise/.env, che può indicare un'altra cartella dei dati.
from buywise.base import freno, regions  # noqa: F401

ACCENDI = "buywise carrello --taglie"
FILE = "taglie-con-account"


def _percorso():
    return freno._dati() / FILE


def attivo():
    """Solo sul Mac: il container non apre pagine Amazon per conto dell'utente."""
    try:
        return not freno.in_docker() and _percorso().read_text().strip() == "si"
    except (OSError, UnicodeDecodeError):
        return False


def imposta(acceso):
    percorso = _percorso()
    if not acceso:
        percorso.unlink(missing_ok=True)
        return
    percorso.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    percorso.touch(mode=0o600)
    percorso.write_text("si\n")
