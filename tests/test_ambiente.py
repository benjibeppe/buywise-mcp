"""Isola i test: turno e fermo di Amazon vanno in una cartella temporanea.

Blocca anche la rete vera. Va importato per primo nei test che possono aprire pagine Amazon simulate, altrimenti un
rifiuto finto fermerebbe BuyWise davvero.
"""

import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import httpx

from buywise.base import freno

_CARTELLA = tempfile.TemporaryDirectory()
os.environ["BUYWISE_DATA_DIR"] = _CARTELLA.name
os.environ.pop("BUYWISE_CART_DIR", None)
os.environ.pop("BUYWISE_DOCKER", None)


class ReteVera(RuntimeError):
    """Un test ha dimenticato le pagine finte."""


def _vietata(self, request):
    raise ReteVera(f"Un test ha provato a contattare {request.url.host}")


async def _vietata_async(self, request):
    _vietata(self, request)


_VERA = httpx.AsyncHTTPTransport.handle_async_request


async def RETE_LOCALE(self, request):
    """Per i test con un sito finto su questo computer."""
    if request.url.host != "127.0.0.1":
        _vietata(self, request)
    return await _VERA(self, request)


# Vale per tutta la suite: senza pagine finte la richiesta fallisce e non parte.
httpx.HTTPTransport.handle_request = _vietata
httpx.AsyncHTTPTransport.handle_async_request = _vietata_async


def freno_nuovo(test):
    """Cartella vuota e nessuna pausa per il singolo test."""
    folder = test.enterContext(tempfile.TemporaryDirectory())
    test.enterContext(patch.dict(os.environ, BUYWISE_DATA_DIR=folder))
    test.enterContext(patch.object(freno, "PAUSA", 0))
    test.enterContext(patch.object(freno, "CONTROLLO", 0.001))
    return Path(folder)


def scrivi_stato(folder, **stato):
    (folder / "amazon-turno").write_text(json.dumps(stato))


def leggi_stato(folder):
    file = folder / "amazon-turno"
    return json.loads(file.read_text()) if file.exists() else {}


class IsolamentoTests(unittest.IsolatedAsyncioTestCase):
    async def test_real_network_is_never_used(self):
        with self.assertRaises(ReteVera):
            httpx.get("https://sito.test/")
        async with httpx.AsyncClient() as client:
            with self.assertRaises(ReteVera):
                await client.get("https://sito.test/")

    def test_real_folder_is_never_used(self):
        self.assertNotEqual(freno._dati(), Path.home() / ".buywise")


if __name__ == "__main__":
    unittest.main()
