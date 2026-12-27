"""Preventivi e liste sintetici, con schede e carrello Amazon simulati."""

import asyncio
import os
import unittest
from unittest.mock import patch

import httpx
from mcp.server.fastmcp import FastMCP
from mcp.server.fastmcp.exceptions import ToolError
from pydantic import ValidationError

from buywise.carrello import cart
from buywise.carrello.cart_bridge import UNAVAILABLE, UNKNOWN
from buywise.server import register_cart_tools
from tests.test_ambiente import freno_nuovo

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
        freno_nuovo(self)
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
        self.assertEqual([r["quantita"] for r in quote["articoli"]], [1, 3])
        self.assertEqual(quote["subtotale_centesimi"], 4396)

    async def test_no_session_or_mutating_requests(self):
        with (
            patch("buywise.carrello.cart.product", new=original_product),
            patch("buywise.carrello.cart.parse_product", return_value=ITEM),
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
        self.submit = self.enterContext(
            patch("buywise.carrello.cart.submit", return_value={"ok": True})
        )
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
        many = tools["aggiungi_lista_al_carrello_amazon"]
        self.assertEqual(many.annotations, add.annotations)
        self.assertEqual(many.inputSchema["properties"]["articoli"]["maxItems"], 10)
        self.assertEqual(
            set(many.inputSchema["$defs"]["ArticoloLista"]["required"]),
            {"asin", "prezzo_massimo", "venditore"},
        )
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


class AccountPrimeTests(unittest.IsolatedAsyncioTestCase):
    async def test_saved_prime_reaches_the_account_offer(self):
        note = "Circa 3,99 € a ordine senza Prime, gratis con Prime"
        for prime, shipping, expected in [
            (True, {"spedizione_stimata": 399, "spedizione_nota": note}, 0),
            (None, {"spedizione_stimata": 399, "spedizione_nota": note}, 399),
        ]:
            reply = {"asin": ASIN, "spedizione": dict(shipping)}
            with (
                self.subTest(prime=prime),
                patch("buywise.carrello.cart.submit", return_value=reply),
                patch("buywise.carrello.cart.prime_salvato", return_value=prime),
            ):
                result = await cart.offerta_account_amazon(ASIN)
                self.assertEqual(result["spedizione"]["spedizione_stimata"], expected)


def added(*asins):
    return {
        "stato": "Aggiunto",
        "articoli": [{"asin": a, "quantita": 1} for a in asins],
    }


class ListTests(unittest.IsolatedAsyncioTestCase):
    THIRD = "B234567890"

    def setUp(self):
        self.submit = self.enterContext(patch("buywise.carrello.cart.submit"))
        self.items = [
            cart.ArticoloLista(asin=a, prezzo_massimo=1099, venditore="Esempio")
            for a in (ASIN, OTHER, self.THIRD)
        ]

    async def run_list(self, *replies):
        self.submit.side_effect = replies
        return await cart.aggiungi_lista_al_carrello_amazon(self.items)

    def sent(self):
        return [call.args[0].asin for call in self.submit.await_args_list]

    async def test_all_added_in_order(self):
        self.items[1].condizione = "nuovo"
        last = added(ASIN, OTHER, self.THIRD)
        result = await self.run_list(added(ASIN), added(ASIN, OTHER), last)
        self.assertEqual(self.sent(), [ASIN, OTHER, self.THIRD])
        expected = cart.Job(action="add", **self.items[1].model_dump())
        self.assertEqual(self.submit.await_args_list[1].args[0], expected)
        self.assertEqual([r["asin"] for r in result["aggiunti"]], self.sent())
        self.assertEqual(result["carrello"], last["articoli"])
        for key in ("gia_presenti", "non_aggiunti", "rimanenti"):
            self.assertEqual(result[key], [])
        self.assertNotIn("avviso", result)

    async def test_answer_arrives_before_the_client_gives_up(self):
        clock = iter([0, 0, 24])
        with patch("buywise.carrello.cart.monotonic", lambda: next(clock, 60)):
            result = await self.run_list(added(ASIN), added(ASIN, OTHER))
        waits = [call.args[1] for call in self.submit.await_args_list]
        self.assertEqual(waits, [50, 31])
        self.assertEqual([r["asin"] for r in result["rimanenti"]], [self.THIRD])

    async def test_never_parallel(self):
        active = 0

        async def slow(job, tempo):
            nonlocal active
            active += 1
            self.assertEqual(active, 1)
            await asyncio.sleep(0)
            active -= 1
            return added(job.asin)

        self.submit.side_effect = slow
        result = await cart.aggiungi_lista_al_carrello_amazon(self.items)
        self.assertEqual(len(result["aggiunti"]), 3)

    async def test_refusal_continues(self):
        reason = "Prezzo, venditore o condizione non corrispondono alla richiesta."
        result = await self.run_list(
            added(ASIN), {"errore": reason}, added(ASIN, self.THIRD)
        )
        self.assertEqual(result["non_aggiunti"], [{"asin": OTHER, "motivo": reason}])
        self.assertEqual([r["asin"] for r in result["aggiunti"]], [ASIN, self.THIRD])
        self.assertEqual(result["rimanenti"], [])

    async def test_repeated_list_reports_items_already_present(self):
        present = {"errore": "ASIN già presente. Quantità invariata."}
        result = await self.run_list(present, present, added(ASIN, OTHER, self.THIRD))
        self.assertEqual(result["gia_presenti"], [ASIN, OTHER])
        self.assertEqual([r["asin"] for r in result["aggiunti"]], [self.THIRD])
        self.assertEqual((result["non_aggiunti"], result["rimanenti"]), ([], []))

    async def test_guide_only_when_nothing_is_missing(self):
        complete = added(ASIN, OTHER, self.THIRD)
        present = {"errore": "ASIN già presente. Quantità invariata."}
        refused = {"errore": "Offerta singola non verificabile."}
        for replies, wanted, guide in (
            ([added(ASIN), added(ASIN, OTHER), complete], 1, True),
            ([present, added(ASIN, OTHER), complete], 1, True),
            ([present, added(ASIN, OTHER), complete], 2, False),
            ([refused, added(OTHER), added(OTHER, self.THIRD)], 1, False),
            ([added(ASIN), added(ASIN, OTHER), UNKNOWN], 1, False),
        ):
            with self.subTest(replies=replies, wanted=wanted):
                self.items[0].quantita = wanted
                result = await self.run_list(*replies)
                self.assertIs("come_mostrare" in result, guide)
        few = await self.run_list(present, added(ASIN, OTHER), complete)
        self.assertNotIn("quantita_da_controllare", few)
        self.items[0].quantita = 2
        few = await self.run_list(present, added(ASIN, OTHER), complete)
        self.assertEqual(
            few["quantita_da_controllare"],
            [
                {
                    "asin": ASIN,
                    "chiesti": 2,
                    "nel_carrello": 1,
                    "motivo": "meno pezzi di quelli chiesti",
                }
            ],
        )

    async def test_quantity_when_nothing_was_added(self):
        """Il servizio restituisce le righe lette anche se non aggiunge nulla."""

        def present(*rows):
            rows = [{"asin": a, "quantita": q} for a, q in rows]
            text = "ASIN già presente. Quantità invariata."
            return {"errore": text, "articoli": rows}

        both = ((OTHER, 1), (self.THIRD, 1))
        for rows, wanted, reason in (
            (((ASIN, 1), *both), 1, None),
            (((ASIN, 3), *both), 2, None),
            (((ASIN, 1), *both), 2, "meno pezzi"),
            (((ASIN, 3), (ASIN, 1), *both), 3, "più righe"),
            (((ASIN, 1), (ASIN, 3), *both), 3, "più righe"),
        ):
            with self.subTest(rows=rows, wanted=wanted):
                self.items[0].quantita = wanted
                result = await self.run_list(*[present(*rows)] * 3)
                self.assertEqual(len(result["gia_presenti"]), 3)
                self.assertIs("come_mostrare" in result, reason is None)
                if reason:
                    (row,) = result["quantita_da_controllare"]
                    self.assertIn(reason, row["motivo"])
        # Senza una lettura non si inventa una quantità.
        result = await self.run_list(*[{"errore": "ASIN già presente."}] * 3)
        for row in result["quantita_da_controllare"]:
            self.assertEqual(row["motivo"], "quantità non letta")
            self.assertNotIn("nel_carrello", row)

    async def test_unknown_stops_without_retry(self):
        after = [{"asin": ASIN, "quantita": 1}]
        for reply in (UNKNOWN, {**UNKNOWN, "articoli": after}, {}):
            with self.subTest(reply=reply):
                self.submit.reset_mock()
                result = await self.run_list(added(ASIN), reply)
                self.assertEqual(self.sent(), [ASIN, OTHER])
                self.assertEqual(result["incerto"], OTHER)
                self.assertEqual(result["avviso"], UNKNOWN["errore"])
                self.assertEqual(result["carrello"], after)
                self.assertEqual(result["non_aggiunti"], [])
                self.assertEqual([r["asin"] for r in result["rimanenti"]], [self.THIRD])

    async def test_service_or_login_problem_stops(self):
        for error in (
            UNAVAILABLE["errore"],
            "Accedi prima nel profilo BuyWise.",
            "Accesso non confermato. Controlla la sessione Amazon o il CAPTCHA sul Mac.",
        ):
            with self.subTest(error=error):
                self.submit.reset_mock()
                result = await self.run_list(added(ASIN), {"errore": error})
                self.assertEqual(self.sent(), [ASIN, OTHER])
                self.assertEqual(result["avviso"], error)
                self.assertNotIn("incerto", result)
                self.assertEqual(
                    [r["asin"] for r in result["rimanenti"]], [OTHER, self.THIRD]
                )

    async def test_time_limit_returns_reusable_items(self):
        with patch("buywise.carrello.cart.monotonic", side_effect=[0, 0, 24, 25]):
            result = await self.run_list(added(ASIN), added(ASIN, OTHER))
        self.assertEqual(self.sent(), [ASIN, OTHER])
        self.assertIn("avviso", result)
        again = [cart.ArticoloLista(**r) for r in result["rimanenti"]]
        self.assertEqual(again, self.items[2:])

    async def test_cancel_does_not_start_or_repeat(self):
        waiting = asyncio.Event()

        async def second_hangs(job, tempo):
            if job.asin == ASIN:
                return added(ASIN)
            waiting.set()
            await asyncio.Event().wait()

        self.submit.side_effect = second_hangs
        task = asyncio.create_task(cart.aggiungi_lista_al_carrello_amazon(self.items))
        await waiting.wait()
        task.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await task
        await asyncio.sleep(0)
        self.assertEqual(
            [call.args[0].asin for call in self.submit.call_args_list], [ASIN, OTHER]
        )

    async def test_invalid_list_sends_nothing(self):
        server = FastMCP("test")
        with (
            patch.dict(os.environ, BUYWISE_CART_DIR="/bridge"),
            patch.dict(cart.COUNTRIES, amazon="IT"),
        ):
            register_cart_tools(server)
        good = self.items[0].model_dump(exclude_none=True)
        no_seller = {k: v for k, v in good.items() if k != "venditore"}
        many = [{**good, "asin": f"B0000000{n:02}"} for n in range(11)]
        for rows in (
            [],
            many,
            [good, {**good, "quantita": 2}],
            [good, {**no_seller, "asin": OTHER}],
            [good, {**good, "asin": OTHER, "venditore": " "}],
            [good, {**good, "asin": OTHER, "prezzo_massimo": 0}],
        ):
            with self.subTest(rows=rows), self.assertRaises(ToolError):
                await server.call_tool(
                    "aggiungi_lista_al_carrello_amazon", {"articoli": rows}
                )
        self.submit.assert_not_awaited()
