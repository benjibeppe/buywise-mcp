"""Preventivi sintetici, con trasporto ASGI locale e schede Amazon simulate."""

import unittest
from unittest.mock import patch

import httpx
from pydantic import ValidationError

import cart
from server import mcp

ASIN = "B012345678"
OTHER = "B123456789"
ITEM = {
    "asin": ASIN,
    "titolo": "Mouse",
    "venditore": "Esempio",
    "prezzo": 1099,
    "valuta": "EUR",
    "disponibile": True,
}
ORIGIN = "chrome-extension://" + "a" * 32
HOST = "127.0.0.1:18431"
PATH = "/buywise-cart"


def article(asin=ASIN, qty=1):
    return cart.Articolo(
        asin=asin, quantita=qty, prezzo_massimo=1099, venditore="Esempio"
    )


class CartTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.cache = self.enterContext(patch.object(cart, "_cache", {}))
        self.clock = self.enterContext(
            patch.object(cart, "monotonic", return_value=1000)
        )
        self.product = self.enterContext(
            patch.object(cart, "product", return_value=ITEM)
        )
        transport = httpx.ASGITransport(app=mcp.streamable_http_app())
        self.client = await self.enterAsyncContext(
            httpx.AsyncClient(transport=transport, base_url="http://" + HOST)
        )

    async def plan(self, code, origin=ORIGIN, host=HOST):
        headers = {"Host": host, "X-BuyWise-Code": code}
        if origin is not None:
            headers["Origin"] = origin
        return await self.client.post(PATH, headers=headers)

    async def test_valid_plan_then_expiry(self):
        quote = await cart.prepara_carrello_amazon([article(qty=2)])
        self.assertEqual(quote["subtotale_centesimi"], 2198)
        code = quote["codice"]
        self.assertEqual((await self.plan("")).status_code, 404)
        self.assertEqual((await self.plan(code + "x")).status_code, 404)
        response = await self.plan(code)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.headers["cache-control"], "no-store")
        self.assertEqual(
            response.json(),
            {
                "items": [
                    {
                        "asin": ASIN,
                        "title": "Mouse",
                        "seller": "Esempio",
                        "qty": 2,
                        "price": 1099,
                    }
                ],
                "remaining": quote["validita_secondi"],
            },
        )
        self.assertEqual((await self.plan(code)).status_code, 404)
        code = (await cart.prepara_carrello_amazon([article()]))["codice"]
        self.clock.return_value += quote["validita_secondi"]
        expired = await self.plan(code)
        self.assertEqual(expired.status_code, 404)
        self.assertEqual(expired.json(), {})

    async def test_origin_host_and_method(self):
        code = (await cart.prepara_carrello_amazon([article()]))["codice"]
        for origin, host in [
            (None, HOST),
            ("null", HOST),
            ("https://example.org", HOST),
            (ORIGIN + ".example.org", HOST),
            (ORIGIN[:-1], HOST),
            ("chrome-extension://" + "z" * 32, HOST),
            (ORIGIN, "example.org:18431"),
            (ORIGIN, "127.0.0.1:18432"),
        ]:
            with self.subTest(origin=origin, host=host):
                result = await self.plan(code, origin, host)
                self.assertEqual(result.status_code, 403)
                self.assertEqual(result.json(), {})
        self.assertEqual((await self.client.get(PATH)).status_code, 405)

    async def test_duplicate_asin_rejected_before_fetch(self):
        with self.assertRaises(ValueError):
            await cart.prepara_carrello_amazon([article(), article(qty=2)])
        self.product.assert_not_called()
        self.assertFalse(self.cache)

    async def test_invalid_item_rejected(self):
        for changes in [
            {"quantita": 0},
            {"quantita": 11},
            {"quantita": True},
            {"prezzo_massimo": 0},
            {"prezzo_massimo": 1.99},
            {"asin": "../example"},
            {"cookie": "invalid"},
        ]:
            with self.subTest(changes=changes), self.assertRaises(ValidationError):
                cart.Articolo.model_validate({**article().model_dump(), **changes})

    async def test_any_unverified_item_blocks_entire_plan(self):
        second = {**ITEM, "asin": OTHER}
        for problem in [
            {"asin": ASIN},
            {"titolo": ""},
            {"venditore": None},
            {"venditore": "Altro"},
            {"disponibile": False},
            {"disponibile": None},
            {"prezzo": 1100},
            {"prezzo": 0},
            {"prezzo": None},
            {"valuta": "USD"},
            httpx.ReadTimeout("timeout"),
        ]:
            with self.subTest(problem=problem):
                bad = {**second, **problem} if isinstance(problem, dict) else problem
                self.product.side_effect = [ITEM, bad]
                result = await cart.prepara_carrello_amazon([article(), article(OTHER)])
                self.assertNotIn("codice", result)
                self.assertEqual([x["asin"] for x in result["errori"]], [OTHER])
                self.assertFalse(self.cache)
