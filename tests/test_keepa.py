"""Risposte Keepa sintetiche. Nessuna chiamata a pagamento."""

import os
import unittest
from unittest.mock import patch

import httpx

from buywise.siti import keepa

ASIN = "B0FHHV6YR5"


class KeepaTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.enterContext(patch.dict(keepa.COUNTRIES, amazon="IT"))
        self.enterContext(patch.dict(os.environ, KEEPA_API_KEY="test-locale"))
        self.calls = []
        self.reply = httpx.Response(200, json={})

        def handle(request):
            self.calls.append(request)
            return self.reply

        self.enterContext(
            patch("httpx.AsyncHTTPTransport", return_value=httpx.MockTransport(handle))
        )

    async def test_invalid_args(self):
        for asin, days in [(ASIN + "," + ASIN, 90), ("", 90), (ASIN, 0), (ASIN, 366)]:
            with self.assertRaises(ValueError):
                await keepa.history(asin, days)
        self.assertFalse(self.calls)

    async def test_no_access(self):
        os.environ.pop("KEEPA_API_KEY")
        row = await keepa.history(ASIN.lower())
        self.assertEqual(row["grafico"], f"https://keepa.com/#!product/8-{ASIN}")
        self.assertIn("limite", row)
        keepa.COUNTRIES["amazon"] = "AU"
        self.assertIsNone(keepa.chart_url(ASIN))
        self.assertIn("limite", await keepa.history(ASIN))
        self.assertFalse(self.calls)

    async def test_one_query(self):
        product = {
            "asin": ASIN,
            "domainId": 8,
            "lastUpdate": 1440,
            "stats": {
                "current": [900, -1, 200],
                "avg": [1000, -1],
                "minInInterval": [[1, 850], None, [-1, -1]],
                "maxInInterval": [[240, 1200]],
                "min": [[2, 650]],
            },
        }
        self.reply = httpx.Response(
            200, json={"tokensConsumed": 1, "products": [product]}
        )
        with self.assertNoLogs("httpx", level="INFO"):
            row = await keepa.history(ASIN, 30)
        (request,) = self.calls
        self.assertEqual(request.url.host, "api.keepa.com")
        self.assertEqual(request.url.params["domain"], "8")
        self.assertEqual(request.url.params["stats"], "30")
        self.assertEqual(request.url.params["update"], "-1")
        self.assertEqual(request.url.params["history"], "0")
        self.assertNotIn("offers", request.url.params)
        self.assertEqual(row["aggiornamento_keepa"], "2011-01-02T00:00:00+00:00")
        self.assertEqual(row["valuta"], "EUR")
        self.assertEqual(row["tokensConsumed"], 1)
        self.assertNotIn("nuovo", row["serie"])
        self.assertIsNone(row["serie"]["usato"]["minimo"])
        amazon = row["serie"]["amazon"]
        self.assertEqual(amazon["ultimo"], 900)
        self.assertEqual(amazon["minimo"]["prezzo"], 850)
        self.assertEqual(amazon["minimo_storico"]["prezzo"], 650)
        self.assertEqual(amazon["massimo"]["prezzo"], 1200)
        self.assertEqual(amazon["media_ponderata"], 1000)

    async def test_no_redirect_or_retry_or_secrets(self):
        for status in (301, 401, 429, 500):
            self.reply = httpx.Response(
                status, headers={"Location": "https://example.org"}, text="test-locale"
            )
            row = await keepa.history(ASIN)
            self.assertEqual(row["http"], status)
            self.assertNotIn("test-locale", str(row))
        self.assertEqual(len(self.calls), 4)

    async def test_wrong_market_or_asin(self):
        keepa.COUNTRIES["amazon"] = "US"
        for code, domain in [(ASIN, 8), ("B000000000", 1)]:
            self.reply = httpx.Response(
                200,
                json={
                    "products": [
                        {"asin": code, "domainId": domain, "stats": {"current": [1]}}
                    ]
                },
            )
            row = await keepa.history(ASIN)
            self.assertEqual(row["valuta"], "USD")
            self.assertNotIn("serie", row)
            self.assertIn("limite", row)

    async def test_network_failure(self):
        with patch(
            "buywise.siti.keepa._request",
            side_effect=httpx.TimeoutException("test-locale"),
        ):
            row = await keepa.history(ASIN)
            self.assertNotIn("test-locale", str(row))
            self.assertIn("limite", row)


class SummaryTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        keepa._cache.clear()
        self.addCleanup(keepa._cache.clear)
        self.enterContext(patch.dict(keepa.COUNTRIES, amazon="IT"))
        self.enterContext(patch.dict(os.environ, KEEPA_API_KEY="test-locale"))
        self.amazon = {
            "offerte": [
                {
                    "url": f"https://www.amazon.it/dp/B00000000{i}",
                    "prezzo": 8000,
                    "valuta": "EUR",
                }
                for i in range(3)
            ]
        }

    async def test_limit_cache_and_reprice(self):
        result = {
            "valuta": "EUR",
            "serie": {"nuovo": {"media_ponderata": 10000, "minimo": {"prezzo": 8000}}},
        }
        with patch.object(keepa, "history", return_value=result) as lookup:
            await keepa.enrich(self.amazon)
            first, _, third = self.amazon["offerte"]
            self.assertEqual(first["keepa_90g"]["scarto_percento"], -20)
            self.assertEqual(first["keepa_90g"]["esito"], "al minimo rilevato")
            self.assertNotIn("keepa_90g", third)
            first["prezzo"] = 11000
            await keepa.enrich(self.amazon)
            self.assertEqual(first["keepa_90g"]["esito"], "sopra media")
            self.assertEqual(lookup.await_count, 2)

    async def test_no_key_no_requests(self):
        os.environ.pop("KEEPA_API_KEY")
        with patch.object(keepa, "history") as lookup:
            await keepa.enrich(self.amazon)
            self.assertIn("8-B000000000", self.amazon["offerte"][0]["grafico"])
            lookup.assert_not_awaited()

    async def test_unavailable_keeps_prices(self):
        with patch.object(keepa, "history", side_effect=TimeoutError):
            await keepa.enrich(self.amazon)
            self.assertEqual(self.amazon["offerte"][0]["keepa_90g"], "Timeout Keepa")
            self.assertEqual(self.amazon["offerte"][0]["prezzo"], 8000)


class SearchTests(unittest.IsolatedAsyncioTestCase):
    async def test_compact_search_with_automatic_history(self):
        from unittest.mock import AsyncMock

        from buywise import server
        from buywise.base.offers import Offer

        items = [
            Offer(
                titolo="Mouse",
                prezzo=8000,
                url=f"https://www.amazon.it/dp/B00000000{i}",
            )
            for i in range(3)
        ]
        stats = {"valuta": "EUR", "serie": {"nuovo": {"media_ponderata": 10000}}}
        with (
            patch.dict(os.environ, KEEPA_API_KEY="test-locale"),
            patch.object(
                server, "fetch", AsyncMock(return_value=(items, {"schede": 3}))
            ),
            patch.object(keepa, "_recent", AsyncMock(return_value=stats)) as lookup,
        ):
            data = await server.cerca("mouse", siti=["amazon"])
        rows = data["siti"]["amazon"]["offerte"]
        self.assertEqual(len(rows), 2)
        self.assertEqual(lookup.await_count, 2)
        self.assertEqual(rows[0]["spedizione"], "non dichiarata")
        self.assertEqual(rows[0]["keepa_90g"]["scarto_percento"], -20)
