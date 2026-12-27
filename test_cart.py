"""Preventivi sintetici, con schede Amazon simulate."""

import os
import unittest
from unittest.mock import patch

import httpx
from mcp.server.fastmcp import FastMCP
from mcp.server.fastmcp.exceptions import ToolError
from pydantic import ValidationError

import cart
from server import register_cart_tools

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
        self.enterContext(patch.dict(cart.COUNTRIES, amazon="IT"))
        self.product = self.enterContext(
            patch.object(cart, "product", return_value=ITEM)
        )

    async def test_quote_only(self):
        quote = await cart.prepara_carrello_amazon([article(qty=2)])
        self.assertEqual(quote["subtotale_centesimi"], 2198)
        self.assertNotIn("link_carrello", quote)
        self.assertNotIn("codice", quote)

    async def test_multiple_products(self):
        self.product.side_effect = [
            ITEM,
            {**ITEM, "asin": OTHER, "titolo": "&other=bad"},
        ]
        quote = await cart.prepara_carrello_amazon([article(), article(OTHER, 3)])
        self.assertEqual([r["asin"] for r in quote["articoli"]], [ASIN, OTHER])
        self.assertEqual([r["qty"] for r in quote["articoli"]], [1, 3])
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

    async def test_condition_required(self):
        item = article()
        item.condizione = "nuovo"
        quote = await cart.prepara_carrello_amazon([item])
        self.assertIn("errori", quote)
        self.assertNotIn("articoli", quote)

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
                self.assertNotIn("articoli", result)
                self.assertEqual([x["asin"] for x in result["errori"]], [OTHER])


class CartToolTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.submit = self.enterContext(patch("cart.submit", return_value={"ok": True}))
        self.enterContext(patch.dict(os.environ, BUYWISE_CART_DIR="/bridge"))
        self.enterContext(patch.dict(cart.COUNTRIES, amazon="IT"))
        self.server = FastMCP("test")
        register_cart_tools(self.server)

    async def test_registration(self):
        tools = {t.name: t for t in await self.server.list_tools()}
        self.assertTrue(tools["prepara_carrello_amazon"].annotations.readOnlyHint)
        preview = tools["offerta_account_amazon"]
        self.assertTrue(preview.annotations.readOnlyHint)
        self.assertEqual(preview.inputSchema["required"], ["asin"])
        self.assertTrue(tools["leggi_carrello_amazon"].annotations.readOnlyHint)
        add = tools["aggiungi_al_carrello_amazon"]
        remove = tools["rimuovi_dal_carrello_amazon"]
        self.assertFalse(add.annotations.readOnlyHint)
        self.assertFalse(remove.annotations.readOnlyHint)
        self.assertTrue(remove.annotations.destructiveHint)
        self.assertEqual(
            set(add.inputSchema["required"]),
            {"asin", "quantita", "prezzo_massimo", "venditore"},
        )
        self.assertEqual(set(remove.inputSchema["required"]), {"asin", "quantita"})

    async def test_requires_configured_bridge_and_it(self):
        for country, directory in [("IT", ""), ("DE", "/bridge")]:
            with self.subTest(country=country):
                cart.COUNTRIES["amazon"] = country
                os.environ["BUYWISE_CART_DIR"] = directory
                server = FastMCP("test")
                register_cart_tools(server)
                names = {t.name for t in await server.list_tools()}
                expected = (
                    {"scheda_amazon", "prepara_carrello_amazon"}
                    if country == "IT"
                    else set()
                )
                self.assertEqual(names, expected)

    async def test_mcp_dispatch(self):
        add = {**article().model_dump(), "condizione": "nuovo"}
        for tool, action, args in [
            ("offerta_account_amazon", "preview", {"asin": ASIN}),
            ("leggi_carrello_amazon", "read", {}),
            ("aggiungi_al_carrello_amazon", "add", add),
            ("rimuovi_dal_carrello_amazon", "remove", {"asin": ASIN, "quantita": 1}),
        ]:
            with self.subTest(tool=tool):
                self.submit.reset_mock()
                await self.server.call_tool(tool, args)
                self.submit.assert_awaited_once_with(cart.Job(action=action, **args))

    async def test_invalid_requests_never_sent(self):
        for changes in [
            {"asin": "https://example.org"},
            {"quantita": True},
            {"prezzo_massimo": 0},
            {"venditore": ""},
            {"venditore": "   "},
            {"condizione": "altro"},
        ]:
            with self.subTest(changes=changes), self.assertRaises(ToolError):
                await self.server.call_tool(
                    "aggiungi_al_carrello_amazon", {**article().model_dump(), **changes}
                )
        self.submit.assert_not_awaited()
