"""Preventivi sintetici, con schede Amazon simulate."""

import unittest
from unittest.mock import patch

import httpx
from pydantic import ValidationError

import cart
from server import mcp

original_product = cart.product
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


def article(asin=ASIN, qty=1):
    return cart.Articolo(
        asin=asin, quantita=qty, prezzo_massimo=1099, venditore="Esempio"
    )


class CartTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.product = self.enterContext(
            patch.object(cart, "product", return_value=ITEM)
        )

    async def test_link_single(self):
        quote = await cart.prepara_carrello_amazon([article(qty=2)])
        self.assertEqual(quote["subtotale_centesimi"], 2198)
        self.assertEqual(
            quote["link_carrello"],
            "https://www.amazon.it/gp/aws/cart/add.html?ASIN.1=B012345678&Quantity.1=2",
        )
        self.assertNotIn("codice", quote)

    async def test_only_asin_and_quantity(self):
        self.product.side_effect = [
            ITEM,
            {**ITEM, "asin": OTHER, "titolo": "&other=bad"},
        ]
        quote = await cart.prepara_carrello_amazon([article(), article(OTHER, 3)])
        self.assertEqual(
            quote["link_carrello"],
            "https://www.amazon.it/gp/aws/cart/add.html?ASIN.1=B012345678&Quantity.1=1&ASIN.2=B123456789&Quantity.2=3",
        )
        self.assertEqual(quote["subtotale_centesimi"], 4396)

    async def test_no_session_or_mutating_requests(self):
        with (
            patch("cart.product", new=original_product),
            patch("cart.parse_product", return_value=ITEM),
            patch(
                "httpx.AsyncClient.send",
                return_value=httpx.Response(
                    200, request=httpx.Request("GET", "https://www.amazon.it")
                ),
            ) as send,
        ):
            await cart.prepara_carrello_amazon([article()])
            send.assert_awaited_once()
            req = send.await_args.args[0]
            self.assertEqual(req.method, "GET")
            self.assertEqual(str(req.url), "https://www.amazon.it/dp/" + ASIN)
            self.assertNotIn("cookie", req.headers)
            self.assertNotIn("authorization", req.headers)
        tools = {t.name: t for t in await mcp.list_tools()}
        self.assertTrue(tools["prepara_carrello_amazon"].annotations.readOnlyHint)

    async def test_condition_required(self):
        item = article()
        item.condizione = "nuovo"
        quote = await cart.prepara_carrello_amazon([item])
        self.assertNotIn("link_carrello", quote)

    async def test_duplicate_asin_rejected_before_fetch(self):
        with self.assertRaises(ValueError):
            await cart.prepara_carrello_amazon([article(), article(qty=2)])
        self.product.assert_not_called()

    async def test_invalid_item_rejected(self):
        for changes in [
            {"quantita": 0},
            {"quantita": 11},
            {"quantita": True},
            {"prezzo_massimo": 0},
            {"prezzo_massimo": 1.99},
            {"asin": "../example"},
            {"cookie": "invalid"},
            {"asin": "B012345678&action=checkout"},
            {"url": "https://example.org/"},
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
                self.assertNotIn("link_carrello", result)
                self.assertEqual([x["asin"] for x in result["errori"]], [OTHER])
