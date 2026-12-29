"""Indizi locali sui blocchi Amazon. Mai copiare testo, URL o intestazioni nel registro."""

import asyncio
import json
import math
import re
import tempfile
import zlib
from email.utils import parsedate_to_datetime
from pathlib import Path

import httpx

LIMITE = 32768
STORICO = 20
NOME = "amazon-blocchi.json"


def attesa(valore, ora):
    if not valore:
        return None
    if re.fullmatch(r"[0-9]{1,9}", valore):
        return int(valore)
    try:
        data = parsedate_to_datetime(valore)
        if data.tzinfo and data.year < 9999:
            return max(0, round(data.timestamp() - ora))
    except (ValueError, TypeError, OverflowError, OSError):
        pass
    return None


def segnali(testo):
    testo = testo[:LIMITE].lower()
    return [
        nome
        for nome, parole in (
            ("modulo_captcha", ("captchacharacters", "validatecaptcha")),
            (
                "controllo_robot",
                (
                    "robot check",
                    "not a robot",
                    "non sei un robot",
                    "automated access to amazon",
                ),
            ),
            ("accesso_negato", ("access denied", "accesso negato")),
            ("troppe_richieste", ("too many requests", "troppe richieste")),
            (
                "servizio_non_disponibile",
                ("service unavailable", "servizio non disponibile"),
            ),
            ("accesso_account", ("ap_password", "ap_email", "amazon sign-in")),
        )
        if any(p in testo for p in parole)
    ]


async def campione(response):
    """Solo la risposta in corso. Limita anche l'uscita del decompressore."""
    if response.is_stream_consumed:
        return response.content[:LIMITE], len(response.content) > LIMITE
    codifica = response.headers.get("content-encoding", "identity").lower()
    if codifica not in ("identity", "gzip", "deflate"):
        return None, True
    dati = bytearray()
    incompleto = False
    try:
        async with asyncio.timeout(0.25):
            async for parte in response.aiter_raw():
                dati.extend(parte[: LIMITE - len(dati)])
                if len(dati) >= LIMITE:
                    break
    except (httpx.HTTPError, httpx.StreamError, OSError):
        if not dati:
            raise
        incompleto = True
    if codifica != "identity":
        decoder = zlib.decompressobj(47)
        dati = decoder.decompress(dati, LIMITE)
        return dati, incompleto or not decoder.eof
    return dati, incompleto or len(dati) >= LIMITE


async def esamina(response, evento):
    # La diagnosi è facoltativa. Una lettura fallita non deve cambiare il rifiuto.
    if not response.extensions.get("corpo_letto", True):
        evento["corpo"] = "lettura non riuscita"
        return
    try:
        dati, parziale = await campione(response)
        if dati is None:
            evento["corpo"] = "codifica non supportata"
            return
        evento["corpo"] = "parziale" if parziale else "completo" if dati else "vuoto"
        evento["segnali"] += segnali(dati.decode("utf-8", "replace"))
    except (httpx.HTTPError, httpx.StreamError, OSError, zlib.error, ValueError):
        evento["corpo"] = "lettura non riuscita"


def valido(e):
    """I dati possono appartenere a un’altra versione. Mai mostrare testo libero."""
    return (
        isinstance(e, dict)
        and e.get("operazione")
        in ("ricerca", "scheda", "altra pagina", "carrello", "taglie")
        and e.get("causa") in ("verifica", "accesso", "interrotta")
        and e.get("corpo")
        in (
            "non esaminato",
            "lettura non riuscita",
            "codifica non supportata",
            "parziale",
            "completo",
            "vuoto",
        )
        and isinstance(e.get("segnali"), list)
        and all(
            x
            in (
                "modulo_captcha",
                "destinazione_captcha",
                "controllo_robot",
                "accesso_negato",
                "troppe_richieste",
                "servizio_non_disponibile",
                "accesso_account",
            )
            for x in e["segnali"]
        )
        and all(
            type(e.get(k)) in (int, float)
            and 0 <= e[k] < 253402000000
            and math.isfinite(e[k])
            for k in ("ora", "fine_fermo", "durata_ms", "aperture_60s")
        )
        and all(
            e.get(k) is None or type(e[k]) is int and 0 <= e[k] <= 999999999
            for k in ("http", "retry_after_s")
        )
    )


def leggi(cartella):
    try:
        dati = json.loads((cartella / NOME).read_text(encoding="utf-8"))
    except FileNotFoundError:
        return []
    if not isinstance(dati, list):
        raise TypeError("Registro non valido")
    return [e for e in dati if valido(e)][:STORICO]


def registra(cartella, evento, docker=False):
    """Chiamata sotto il blocco del turno, dopo aver salvato il fermo."""
    temporaneo = None
    try:
        eventi = [evento, *leggi(cartella)][:STORICO]
        with tempfile.NamedTemporaryFile(dir=cartella, delete=False, mode="w") as file:
            temporaneo = Path(file.name)
            json.dump(eventi, file)
        if docker:
            temporaneo.chmod(0o644)
        temporaneo.replace(cartella / NOME)
    finally:
        if temporaneo:
            temporaneo.unlink(missing_ok=True)
