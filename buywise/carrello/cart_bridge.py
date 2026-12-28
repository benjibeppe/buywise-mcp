"""Coda privata tra il server Docker e un solo processo Chrome sul Mac."""

import asyncio
import json
import os
import re
import stat
import time
from collections.abc import Callable
from contextlib import suppress
from pathlib import Path
from typing import Literal, Self, get_args
from uuid import uuid4

from pydantic import BaseModel, ConfigDict, Field, model_validator

from buywise.base.offers import Condition

START_TIMEOUT = 5
RESULT_TIMEOUT = 50
POLL = 0.2
AZIONI = "azioni.json"  # Operazioni che il servizio sa fare, scritte quando parte.
UNKNOWN = {"errore": "Esito sconosciuto. Leggi il carrello prima di riprovare."}
UNAVAILABLE = {
    "errore": "Servizio carrello spento o occupato sul Mac. Richiesta non eseguita. "
    "Riprova con una sola operazione alla volta."
}


class Job(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, frozen=True)
    action: Literal["read", "preview", "variant_preview", "add", "remove"]
    asin: str | None = Field(default=None, pattern=r"^[A-Z0-9]{10}$")
    quantita: int | None = Field(default=None, ge=1, le=10)
    prezzo_massimo: int | None = Field(default=None, gt=0)
    venditore: str | None = Field(
        default=None, min_length=1, max_length=120, pattern=r"\S"
    )
    condizione: Condition | None = None
    prime: bool | None = None
    # Istante dopo il quale chi ha chiesto non aspetta più: nessuna pagina si apre tardi.
    scade: float | None = Field(default=None, gt=0, allow_inf_nan=False)

    @model_validator(mode="after")
    def check_fields(self) -> Self:
        fields = set(self.model_dump(exclude_none=True)) - {"action"}
        expected = {
            "read": set(),
            "preview": {"asin"},
            "variant_preview": {"asin", "scade"},
            "remove": {"asin", "quantita"},
            "add": {"asin", "quantita", "prezzo_massimo", "venditore"},
        }[self.action]
        if self.action == "add":
            fields.discard("condizione")
        if self.action == "variant_preview":
            fields.discard("prime")
        if fields != expected:
            raise ValueError("Campi incompatibili con l'operazione sul carrello")
        return self


def _directory() -> Path:
    path = Path(os.environ.get("BUYWISE_CART_DIR", ""))
    if (
        not path.is_absolute()
        or path.is_symlink()
        or not path.is_dir()
        or path.stat().st_mode & 0o077
    ):
        raise OSError("Cartella privata del carrello assente")
    return path


def _publish(path: Path, data: bytes):
    temp = path.with_suffix("." + uuid4().hex + ".tmp")
    with os.fdopen(
        os.open(temp, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600), "wb"
    ) as file:
        file.write(data)
    os.replace(temp, path)


def _read(path: Path, limit: int) -> bytes:
    with os.fdopen(
        os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb"
    ) as file:
        info = os.fstat(file.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_size > limit:
            raise ValueError("File non valido")
        return file.read(limit)


def _azioni() -> list[str]:
    return list(get_args(Job.model_fields["action"].annotation))


def supporta(azione: str) -> bool:
    """Vero se il servizio attivo conosce l'operazione. Una versione precedente la
    ignorerebbe e chi aspetta perderebbe tutto il tempo."""
    try:
        return azione in json.loads(_read(_directory() / AZIONI, 4096))
    except (OSError, TypeError, ValueError):
        return False


async def submit(job: Job, tempo: float = RESULT_TIMEOUT) -> dict:
    """Annulla solo richieste non ancora prese in carico. Mai ripetere una scrittura.
    Dopo tempo secondi l'esito resta sconosciuto: l'operazione può essere in corso."""
    try:
        request = _directory() / (uuid4().hex + ".request")
        response = request.with_suffix(".response")
        # I servizi precedenti rifiutano anche un campo sconosciuto impostato a null.
        _publish(request, job.model_dump_json(exclude_none=True).encode())
    except OSError:
        return UNAVAILABLE
    started = time.monotonic()
    try:
        while time.monotonic() - started < tempo:
            if response.exists():
                result = json.loads(_read(response, 256 * 1024))
                return result if isinstance(result, dict) else UNKNOWN
            if time.monotonic() - started >= START_TIMEOUT and request.exists():
                # Se il worker ha già spostato la richiesta aspettiamo l'esito.
                try:
                    request.unlink()
                    return UNAVAILABLE
                except FileNotFoundError:
                    pass
            await asyncio.sleep(POLL)
        if job.action == "variant_preview":
            return {
                "errore": "Attesa della risposta Amazon scaduta",
                "causa": "timeout",
                "fase": "attesa_risposta",
            }
        return UNKNOWN
    except (OSError, ValueError):
        return UNKNOWN
    finally:
        with suppress(OSError):
            request.unlink(missing_ok=True)
            response.unlink(missing_ok=True)


def _process(request: Path, handler: Callable[[Job], dict]):
    # Una richiesta presa in carico non viene mai rimessa in coda, anche dopo un crash.
    work = request.with_suffix(".work")
    request.rename(work)
    try:
        if not -1 <= time.time() - work.lstat().st_mtime <= START_TIMEOUT:
            _publish(request.with_suffix(".response"), json.dumps(UNAVAILABLE).encode())
            return
        job = Job.model_validate_json(_read(work, 4096))
    finally:
        work.unlink(missing_ok=True)
    try:
        result = json.dumps(handler(job), allow_nan=False).encode()
    except Exception:  # noqa: BLE001
        # Gli errori Chrome possono includere dati personali e URL della sessione.
        failure = UNKNOWN
        if job.action == "variant_preview":
            failure = {
                "errore": "Errore del servizio taglie Amazon",
                "causa": "servizio",
                "fase": "errore_servizio",
            }
        result = json.dumps(failure).encode()
    _publish(request.with_suffix(".response"), result)


def serve(handler: Callable[[Job], dict]):
    directory = _directory()
    _publish(directory / AZIONI, json.dumps(_azioni()).encode())
    while True:
        for path in directory.iterdir():
            if not re.fullmatch(r"[a-f0-9]{32}\.(request|response|work)", path.name):
                continue
            try:
                if path.suffix == ".request":
                    _process(path, handler)
                elif time.time() - path.lstat().st_mtime > RESULT_TIMEOUT * 2:
                    path.unlink()
            except (OSError, ValueError):
                continue
        time.sleep(POLL)
