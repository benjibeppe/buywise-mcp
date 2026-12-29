"""Pagine artificiali. Nessun accesso ad Amazon."""

import asyncio
import contextlib
import os
import unittest
from unittest.mock import patch

import httpx
from bs4 import BeautifulSoup

from buywise.base import diagnostica, freno
from buywise.siti import amazon_chrome
from buywise.siti.amazon import controlla
from tests.test_ambiente import freno_nuovo, leggi_stato
from tests.test_taglia_amazon import RICERCA

ROTTA = RICERCA.replace("a-offscreen", "prezzo-nuovo")
CLIENT = httpx.AsyncClient


class LetturaTests(unittest.TestCase):
    def test_distingue_le_pagine_senza_offerte(self):
        senza = RICERCA.replace("90,00 €", "Non disponibile")
        for html, letti, atteso in (
            (RICERCA, 1, None),
            (ROTTA, 0, "righe"),
            (RICERCA.replace("/dp/", "/x/"), 0, "righe"),
            (senza, 0, None),
            ("", 0, "pagina"),
            ("<p>Nessun risultato per xyz</p>", 0, None),
            (RICERCA + 3 * ROTTA, 1, "parziale"),
            (RICERCA + 3 * senza, 1, None),
        ):
            with self.subTest(html=html[:60], letti=letti):
                soup = BeautifulSoup(html, "html.parser")
                self.assertEqual(controlla(soup, letti), atteso)


@unittest.skipUnless(os.getenv("BUYWISE_TEST_CHROME") == "1", "Chrome locale")
class FrenoChromeTests(unittest.IsolatedAsyncioTestCase):
    async def test_una_pagina_interrotta_ferma_tutti(self):
        async def serve(reader, writer):
            with contextlib.suppress(ConnectionError, asyncio.IncompleteReadError):
                path = (await reader.readuntil(b"\r\n\r\n")).split()[1]
                if b"200" in path:
                    writer.write(b"HTTP/1.1 200 OK\r\nContent-Length: 99\r\n\r\n<p>")
                    await writer.drain()
                    await reader.read()
                if b"503" in path:
                    writer.write(b"HTTP/1.1 503 X\r\nContent-Length: 99\r\n\r\n<p>")
                    await writer.drain()
                    await reader.read()
            writer.close()

        server = await asyncio.start_server(serve, "127.0.0.1", 0)
        self.addCleanup(server.close)
        porta = server.sockets[0].getsockname()[1]
        spento = await asyncio.start_server(serve, "127.0.0.1", 0)
        chiusa = spento.sockets[0].getsockname()[1]
        spento.close()
        self.enterContext(patch.object(amazon_chrome, "ammessa", return_value=True))
        for url, errore, causa in (
            (f"http://127.0.0.1:{porta}/503", freno.Bloccato, "verifica"),
            (f"http://127.0.0.1:{porta}/200", httpx.ReadTimeout, "interrotta"),
            (f"http://127.0.0.1:{porta}/chiusa", httpx.ReadError, "interrotta"),
            (f"http://127.0.0.1:{chiusa}/spento", httpx.ConnectError, None),
        ):
            with self.subTest(url):
                folder = freno_nuovo(self)
                (folder / "amazon-chrome").touch()
                async with CLIENT() as client:
                    with self.assertRaises(errore):
                        await freno.invia(client, client.build_request("GET", url))
                stato = leggi_stato(folder)
                self.assertEqual(bool(stato["fermo"] or stato["in_corso"]), bool(causa))
                cause = [e["causa"] for e in diagnostica.leggi(folder)]
                self.assertEqual(cause, [causa] if causa else [])
                if causa:
                    with self.assertRaises(freno.Bloccato), freno.turno_carrello(0):
                        self.fail("fermo assente")
                if causa == "verifica":
                    evento = diagnostica.leggi(folder)[0]
                    self.assertEqual(
                        (evento["http"], evento["corpo"]), (503, "lettura non riuscita")
                    )
