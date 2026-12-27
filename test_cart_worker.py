"""Simula Chrome con risposte in memoria, senza account e senza rete."""

import importlib.util
import os
import unittest
from unittest.mock import Mock, patch

from cart_bridge import Job

if importlib.util.find_spec("playwright"):
    from playwright.sync_api import Route, sync_playwright

    from cart_worker import ADD, BASE, CART, HOME, Gate, Stop, allowed_post, execute

ASIN = "B000000001"
ADD_JOB = Job(
    action="add", asin=ASIN, quantita=1, prezzo_massimo=664, venditore="Negozio"
)
REMOVE_JOB = Job(action="remove", asin=ASIN, quantita=1)


@unittest.skipUnless(
    importlib.util.find_spec("playwright"), "Richiede requirements-browser.txt"
)
class WorkerTest(unittest.TestCase):
    def test_gate(self):
        fields = {
            "ASIN": [ASIN],
            BASE + "[asin]": [ASIN],
            "quantity": ["1"],
            BASE + "[quantity]": ["1"],
            BASE + "[customerVisiblePrice][currencyCode]": ["EUR"],
            "submit.add-to-cart": ["yes"],
        }
        url = HOME.rstrip("/") + ADD
        self.assertTrue(allowed_post(ADD_JOB, url, fields, None))
        for flag in ("1", "true", ""):
            self.assertFalse(
                allowed_post(ADD_JOB, url, {**fields, "isBuyNow": [flag]}, None)
            )
        for target in [
            HOME + "checkout",
            HOME + "gp/buy/one-click",
            url + "?checkout=1",
            url.replace("amazon.it", "amazon.it.example.org"),
        ]:
            self.assertFalse(allowed_post(ADD_JOB, target, fields, None))
        for key in [
            "ASIN",
            "quantity",
            "submit.buy-now",
            "submit.checkout",
            "items[1.base][asin]",
            "payment",
        ]:
            self.assertFalse(allowed_post(ADD_JOB, url, {**fields, key: ["2"]}, None))
        self.assertFalse(
            allowed_post(
                REMOVE_JOB,
                HOME + "cart",
                {"submit.delete.other": ["1"]},
                "submit.delete.test",
            )
        )

    @unittest.skipUnless(os.getenv("BUYWISE_TEST_CHROME") == "1", "Chrome opzionale")
    def test_cycle(self):
        product = f"""
        <div id="productTitle">Test</div><div id="availability">Disponibile</div>
        <div id="sellerProfileTriggerId">Negozio</div>
        <div id="buybox"><span class="a-price"><span class="a-offscreen">6,64 €</span></span>
        <form id="addToCart" method="post">
        <input name="ASIN" value="{ASIN}"><input name="{BASE}[asin]" value="{ASIN}">
        <input name="quantity" value="1"><input name="{BASE}[quantity]" value="1">
        <input name="{BASE}[customerVisiblePrice][currencyCode]" value="EUR">
        <input name="{BASE}[customerVisiblePrice][amount]" value="6.64">
        <input type="submit" id="add-to-cart-button" name="submit.add-to-cart" formaction="{ADD}">
        </form></div>"""
        row = f"""<form action="/cart" method="post"><div class="sc-list-item" data-asin="{ASIN}" data-quantity="1"><input type="submit" name="submit.delete.test"></div></form>"""
        sent = []

        def fake_post(route, **kwargs):
            self.assertEqual(
                kwargs, {"max_redirects": 0, "max_retries": 0, "timeout": 10000}
            )
            sent.append(route.request.url)
            return Mock()

        with (
            sync_playwright() as pw,
            pw.chromium.launch(channel="chrome", chromium_sandbox=True) as browser,
            patch.object(Route, "fetch", fake_post),
        ):
            page = browser.new_page()

            def offline(route):
                if route.request.method == "GET":
                    full = len(sent) == 1
                    cart = (
                        f'<span id="nav-cart-count">{int(full)}</span><div id="sc-active-cart">'
                        + (row if full else '<div id="sc-empty-cart"></div>')
                        + "</div>"
                    )
                    return route.fulfill(
                        content_type="text/html; charset=utf-8",
                        body='<a id="nav-item-signout"></a>'
                        + (cart if route.request.url == CART else product),
                    )
                return gate.route(route)

            page.route("**/*", offline)
            for change in (
                {"prezzo_massimo": 663},
                {"venditore": "Altro"},
                {"condizione": "nuovo"},
            ):
                gate = Gate(ADD_JOB.model_copy(update=change))
                with self.assertRaises(Stop):
                    execute(page, gate)
            self.assertEqual(sent, [])
            gate = Gate(ADD_JOB)
            self.assertEqual(execute(page, gate)["stato"], "Aggiunto")
            for job in (ADD_JOB, REMOVE_JOB.model_copy(update={"quantita": 2})):
                gate = Gate(job)
                with self.assertRaises(Stop):
                    execute(page, gate)
            gate = Gate(REMOVE_JOB)
            self.assertEqual(execute(page, gate), {"stato": "Rimosso", "articoli": []})
            self.assertEqual(sent, [HOME.rstrip("/") + ADD, HOME + "cart"])
