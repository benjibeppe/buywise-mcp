import asyncio
import os
import unittest
from unittest.mock import AsyncMock, patch

import httpx

from buywise.base import freno
from buywise.siti import amazon_chrome
from tests.test_ambiente import freno_nuovo


class ChromeTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.cartella = freno_nuovo(self)
        (self.cartella / "amazon-chrome").touch()

    def test_solo_pagine_pubbliche(self):
        for url in (
            "http://www.amazon.it/s",
            "https://www.amazon.it:9999/s",
            "https://www.amazon.it/cart",
            "https://www.amazon.it.attacker.test/s",
            "https://a@www.amazon.it/s",
        ):
            self.assertFalse(amazon_chrome.ammessa(httpx.Request("GET", url)))
        for path in ("/s?k=mouse", "/dp/B000000001"):
            url = "https://www.amazon.it" + path
            self.assertTrue(amazon_chrome.ammessa(httpx.Request("GET", url)))
            self.assertFalse(amazon_chrome.ammessa(httpx.Request("POST", url)))

    async def test_un_canale_solo(self):
        async def risposta(request, ricevuta):
            ricevuta(503, {})
            return httpx.Response(503, text="Robot Check", request=request)

        client = AsyncMock()
        req = httpx.Request("GET", "https://www.amazon.it/s?k=test")
        with patch.object(amazon_chrome, "invia", side_effect=risposta) as chrome:
            for _ in range(2):
                with self.assertRaises(freno.Bloccato) as err:
                    await freno.invia(client, req)
                self.assertEqual(err.exception.evento["canale"], "Chrome pubblico")
            chrome.assert_awaited_once()
            client.send.assert_not_awaited()

    async def test_chrome_assente_non_simula_un_blocco(self):
        client = AsyncMock()
        req = httpx.Request("GET", "https://www.amazon.it/s?k=test")
        with (
            patch.object(
                amazon_chrome, "invia", side_effect=amazon_chrome.NonDisponibile
            ),
            self.assertRaises(freno.Attesa) as err,
        ):
            await freno.invia(client, req)
        self.assertEqual(err.exception.causa, "chrome")
        self.assertFalse((self.cartella / "amazon-blocchi.json").exists())
        client.send.assert_not_awaited()

    @unittest.skipUnless(os.getenv("BUYWISE_TEST_CHROME") == "1", "Chrome locale")
    async def test_chrome_solo_documento(self):
        from playwright.async_api import async_playwright

        chiamate = []

        async def server(reader, writer):
            path = (await reader.readuntil(b"\r\n\r\n")).split()[1]
            chiamate.append(path)
            risposta = (
                b"302 Found\r\nLocation: /vietato" if path == b"/redir" else b"200 OK"
            )
            writer.write(
                b"HTTP/1.1 "
                + risposta
                + b"\r\nContent-Type: text/html\r\nConnection: close\r\n\r\n<img src='/extra'>"
            )
            await writer.drain()
            writer.close()
            await writer.wait_closed()

        async with (
            await asyncio.start_server(server, "127.0.0.1", 0) as sito,
            async_playwright() as pw,
        ):
            base = f"http://127.0.0.1:{sito.sockets[0].getsockname()[1]}"
            async with await pw.chromium.launch(
                channel="chrome", chromium_sandbox=True
            ) as browser:
                for path, code in (("/s?k=a+b", 200), ("/redir", 302)):
                    ricevute = []
                    stato, _, _ = await amazon_chrome.documento(
                        browser,
                        base + path,
                        lambda s, h, elenco=ricevute: elenco.append(s),
                    )
                    self.assertEqual((stato, ricevute), (code, [code]))
        self.assertEqual(chiamate, [b"/s?k=a+b", b"/redir"])
