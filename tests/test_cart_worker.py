"""Simula Chrome con risposte in memoria, senza account e senza rete."""

import importlib.util
import json
import os
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest.mock import MagicMock, Mock, patch
from urllib.parse import urlencode

from buywise.base import freno
from buywise.carrello.cart_bridge import UNKNOWN, Job
from tests.test_ambiente import freno_nuovo, leggi_stato

if importlib.util.find_spec("playwright"):
    from playwright.sync_api import Route, sync_playwright

    from buywise.carrello import cart_worker
    from buywise.carrello.cart_worker import (
        ADD,
        BASE,
        CART,
        CART_ACTIONS,
        HOME,
        Gate,
        Stop,
        allowed_post,
        execute,
    )

ASIN = "B000000001"


def answer(status=200, location="", text=""):
    """La risposta finta di Amazon a un invio."""
    text = text if callable(text) else lambda text=text: text
    return Mock(status=status, headers={"location": location}, text=text)


ADD_JOB = Job(
    action="add", asin=ASIN, quantita=1, prezzo_massimo=664, venditore="Negozio"
)
REMOVE_JOB = Job(action="remove", asin=ASIN, quantita=1)


@unittest.skipUnless(importlib.util.find_spec("playwright"), "Richiede playwright")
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

    def test_buy_now_is_blocked(self):
        fields = {
            "ASIN": [ASIN],
            BASE + "[asin]": [ASIN],
            "quantity": ["1"],
            BASE + "[quantity]": ["1"],
            BASE + "[customerVisiblePrice][currencyCode]": ["EUR"],
            "submit.add-to-cart": ["yes"],
        }
        url = HOME.rstrip("/") + ADD
        for flag, allowed in (("0", True), ("false", True), ("1", False)):
            with self.subTest(flag=flag):
                body = {**fields, "isBuyNow": [flag]}
                self.assertIs(allowed_post(ADD_JOB, url, body, None), allowed)
        buy = {k: v for k, v in fields.items() if k != "submit.add-to-cart"}
        for body in (buy, fields):
            body = {**body, "submit.buy-now": ["1"], "isBuyNow": ["0"]}
            self.assertFalse(allowed_post(ADD_JOB, url, body, None))

    def test_second_item_is_blocked(self):
        fields = {
            "ASIN": [ASIN],
            BASE + "[asin]": [ASIN],
            "quantity": ["1"],
            BASE + "[quantity]": ["1"],
            BASE + "[customerVisiblePrice][currencyCode]": ["EUR"],
            "submit.add-to-cart": ["yes"],
        }
        url = HOME.rstrip("/") + ADD
        for key in ("ASIN.2", "quantity.2", "attachAsin.2", "offerListingID.1"):
            with self.subTest(key=key):
                body = {**fields, key: ["B000000002"]}
                self.assertFalse(allowed_post(ADD_JOB, url, body, None))
                self.assertTrue(allowed_post(ADD_JOB, url, {**fields, key: [""]}, None))
        for key in ("offerListingID", "merchantID", "isAddon", "session-id"):
            body = {**fields, key: ["x"]}
            self.assertTrue(allowed_post(ADD_JOB, url, body, None), key)

    def test_gate_keeps_the_checked_offer(self):
        fields = {
            "ASIN": ASIN,
            BASE + "[asin]": ASIN,
            "quantity": "1",
            BASE + "[quantity]": "1",
            BASE + "[customerVisiblePrice][currencyCode]": "EUR",
            BASE + "[customerVisiblePrice][amount]": "9.7",
            "submit.add-to-cart": "yes",
        }
        read, other = {"offerListingID": ["letta"]}, BASE + "[offerListingId]"
        for offer, extra, sent in (
            (read, {"offerListingID": "letta"}, True),
            (read, {"offerListingID": "letta", other: ""}, True),
            (read, {"offerListingID": "altra"}, False),
            (read, {"offerListingID": ""}, False),
            (read, {}, False),
            (read, {"offerListingID": "letta", other: "altra"}, False),
            (read, {"offerListingID": ["letta", "letta"]}, False),
            ({}, {"offerListingID": "altra"}, False),
            ({"offerListingID": ["  "]}, {"offerListingID": "  "}, False),
            ({"offerListingID": ["a", "b"]}, {"offerListingID": ["a", "b"]}, False),
            ({"myOfferListingIDs": ["a"]}, {"myOfferListingIDs": "a"}, False),
            (read, {"offerListingID": "letta", "myOfferListingIDs": "a"}, False),
            (read, {"offerListingID": "letta "}, False),
            (
                {"offerListingID": ["a"], other: ["b"]},
                {"offerListingID": "a", other: "b"},
                False,
            ),
            (
                {"offerListingID": ["a"], other: ["a"]},
                {"offerListingID": "a", other: "a"},
                True,
            ),
            ({"offeringID.1": ["a"]}, {"offeringID.1": "a"}, False),
            ({}, {}, False),
        ):
            gate = Gate(ADD_JOB)
            gate.price, gate.armed = "9.7", True
            gate.offer = offer
            route = Mock()
            route.fetch.return_value = answer()
            route.request.method = "POST"
            route.request.url = HOME.rstrip("/") + ADD
            route.request.headers = {
                "content-type": "application/x-www-form-urlencoded"
            }
            route.request.post_data = urlencode({**fields, **extra}, doseq=True)
            with self.subTest(offer=offer, extra=extra):
                gate.route(route)
                self.assertIs(gate.sent, sent)

    def test_a_refused_change_stops_everything(self):
        """Il rifiuto arriva con l'invio: niente rilettura e nessun nuovo tentativo."""
        login = "https://www.amazon.it/ap/signin?x=1"
        broken = Mock(side_effect=cart_worker.Error("corpo illeggibile"))
        captcha = '<form action="/errors_page/validateCaptcha"></form>'
        for response, cause in (
            (answer(403), "verifica"),
            (answer(429), "verifica"),
            (answer(503), "verifica"),
            (answer(302, "/errors/validateCaptcha"), "verifica"),
            (answer(200, text=captcha), "verifica"),
            (answer(302, login), "accesso"),
            (answer(200, text='<input id="ap_email">'), "accesso"),
            (answer(200, text=broken), "interrotta"),
            (cart_worker.Error("tempo scaduto a metà risposta"), "interrotta"),
            (answer(302, "/cart/smart-wagon?newItems=1"), None),
            (answer(200, text="<title>Carrello</title>"), None),
        ):
            for job in (ADD_JOB, REMOVE_JOB):
                with self.subTest(response=response, action=job.action):
                    reads, folder = [], freno_nuovo(self)
                    row = {"asin": ASIN, "quantita": 1}
                    before = [] if job.action == "add" else [row]
                    after = [row] if job.action == "add" else []

                    def read(page, gate, reads=reads, before=before, after=after):
                        reads.append(gate.sent)
                        return after if gate.sent else before

                    route = Mock()
                    route.fetch.side_effect = [response]
                    route.request.method = "POST"
                    route.request.headers = {
                        "content-type": "application/x-www-form-urlencoded"
                    }
                    page, button = MagicMock(), Mock()
                    chosen = page.locator.return_value.locator.return_value
                    chosen.count.return_value = 1
                    chosen.get_attribute.return_value = "submit.delete.riga-1"
                    with freno.turno_carrello(0) as turn:
                        gate = Gate(job, turn)
                        gate.price = "6.64"

                        def click(gate=gate, route=route, **_):
                            route.request.url = HOME + "cart"
                            if gate.job.action == "add":
                                route.request.url = HOME.rstrip("/") + ADD
                            with (
                                patch(
                                    "buywise.carrello.cart_worker.allowed_post",
                                    return_value=True,
                                ),
                                patch.object(gate, "same_offer", return_value=True),
                            ):
                                route.request.post_data = urlencode(
                                    {BASE + "[customerVisiblePrice][amount]": "6.64"}
                                )
                                gate.route(route)

                        button.click = chosen.click = click
                        with (
                            patch("buywise.carrello.cart_worker.read_cart", read),
                            patch(
                                "buywise.carrello.cart_worker.offer",
                                return_value=({}, button),
                            ),
                        ):
                            result = execute(page, gate)
                    route.fetch.assert_called_once()
                    if cause:
                        self.assertEqual(result["errore"], UNKNOWN["errore"])
                        self.assertEqual(result["motivo"], freno.MESSAGGI[cause])
                        self.assertEqual(reads, [False])
                    else:
                        self.assertIn(result["stato"], ("Aggiunto", "Rimosso"))
                        self.assertEqual(reads, [False, True])
                    state = leggi_stato(folder)
                    stopped = bool(state["fermo"] or state["in_corso"])
                    self.assertIs(stopped, cause in ("verifica", "interrotta"))

    def add_two(self, script, offer="letta"):
        """Aggiunge 2 unità su una pagina finta. Restituisce l'esito e gli invii."""
        product = f"""<div id="productTitle">Test</div>
        <div id="availability">Disponibile</div>
        <div id="sellerProfileTriggerId">Negozio</div><div id="buybox">
        <span class="a-price"><span class="a-offscreen">6,64 €</span></span>
        <form id="addToCart" method="post">
        <input name="ASIN" value="{ASIN}"><input name="{BASE}[asin]" value="{ASIN}">
        <input name="offerListingID" value="{offer}">
        <select name="quantity"><option>1</option><option>2</option></select>
        <input name="{BASE}[quantity]" value="1">
        <input name="{BASE}[customerVisiblePrice][currencyCode]" value="EUR">
        <input name="{BASE}[customerVisiblePrice][amount]" value="6.64">
        <input type="submit" id="add-to-cart-button" name="submit.add-to-cart"
        formaction="{ADD}"></form></div><script>{script}</script>"""
        sent = []
        gate = Gate(ADD_JOB.model_copy(update={"quantita": 2}))

        def fake_post(route, **_):
            sent.append(route.request.post_data)
            return answer()

        def offline(route):
            if route.request.method != "GET":
                return gate.route(route)
            row = (
                f'<div class="sc-list-item" data-asin="{ASIN}" data-quantity="2">'
                if sent
                else '<div id="sc-empty-cart">'
            )
            cart = (
                f'<span id="nav-cart-count">{2 * len(sent)}</span>'
                f'<div id="sc-active-cart">{row}</div></div>'
            )
            return route.fulfill(
                content_type="text/html; charset=utf-8",
                body='<a id="nav-item-signout"></a>'
                + (cart if route.request.url == CART else product),
            )

        with (
            sync_playwright() as pw,
            pw.chromium.launch(channel="chrome", chromium_sandbox=True) as browser,
            patch.object(Route, "fetch", fake_post),
        ):
            page = browser.new_page()
            page.route("**/*", offline)
            try:
                return execute(page, gate), sent
            except Stop as exc:
                return str(exc), sent

    # Il modulo ha due quantità, quella scelta e quella interna.
    ALIGN = """document.querySelector('[name="quantity"]').addEventListener("change",
        e => { document.querySelector('[name="items[0.base][quantity]"]').value =
        e.target.value; });"""

    @unittest.skipUnless(os.getenv("BUYWISE_TEST_CHROME") == "1", "Chrome opzionale")
    def test_two_units(self):
        result, sent = self.add_two(self.ALIGN)
        self.assertEqual((result["stato"], len(sent)), ("Aggiunto", 1))

    @unittest.skipUnless(os.getenv("BUYWISE_TEST_CHROME") == "1", "Chrome opzionale")
    def test_unidentified_offer_is_never_sent(self):
        second = 'letta"><input name="{}" value="altra'
        for offer in (
            "",
            "   ",
            second.format("offerListingID"),
            second.format("myOfferListingIDs"),
            second.format(BASE + "[offerListingId]"),
            second.format("offeringID.1"),
        ):
            with self.subTest(offer=offer):
                result, sent = self.add_two(self.ALIGN, offer=offer)
                self.assertIn("Offerta non verificabile", result)
                self.assertEqual(sent, [])

    @unittest.skipUnless(os.getenv("BUYWISE_TEST_CHROME") == "1", "Chrome opzionale")
    def test_two_units_not_aligned(self):
        result, sent = self.add_two("")
        self.assertIn("bloccato", result)
        self.assertEqual(sent, [])

    @unittest.skipUnless(os.getenv("BUYWISE_TEST_CHROME") == "1", "Chrome opzionale")
    def test_offer_changed_at_the_click(self):
        swap = """document.querySelector("form").addEventListener("submit", () => {
            document.querySelector('[name="offerListingID"]').value = "altra"; });"""
        result, sent = self.add_two(self.ALIGN + swap)
        self.assertIn("bloccato", result)
        self.assertEqual(sent, [])

    def test_delete_active_row_only(self):
        name = "submit.delete-active.riga-1"

        def action(kind="DELETE_START", **change):
            payload = {
                "itemId": "riga-1",
                "list": "activeItems",
                "relatedItemIds": [],
                "isPrimeAsin": False,
            }
            return {"type": kind, "payload": {**payload, **change}}

        def body(*actions, **extra):
            return {
                "actionPayload": [json.dumps(actions)],
                "pageAction": ["cart-actions"],
                "submit.cart-actions": ["1"],
                **{
                    key: [""]
                    for key in (
                        "activeItems",
                        "addressId",
                        "addressZip",
                        "displayedSavedItemNum",
                        "hasMoreItems",
                        "savedItems",
                    )
                },
                **extra,
            }

        url = HOME.rstrip("/") + CART_ACTIONS
        good = body(action())
        self.assertTrue(allowed_post(REMOVE_JOB, url, good, name))
        blocked = {
            "altra riga": body(action(itemId="riga-2")),
            "salva per dopo": body(action("SAVE_FOR_LATER_START")),
            "quantità": body(action("UPDATE_QUANTITY_START", quantity=2)),
            "campo aggiunto": body(action(quantity=2)),
            "articoli salvati": body(action(list="savedItems")),
            "righe collegate": body(action(relatedItemIds=["riga-2"])),
            "due azioni": body(action(), action(itemId="riga-2")),
            "nessuna azione": body(),
            "non JSON": {**good, "actionPayload": ["x"]},
            "azione doppia": {**good, "actionPayload": good["actionPayload"] * 2},
            "altra pagina": {**good, "pageAction": ["altro"]},
            "acquisto": {**good, "submit.buy-now": ["1"]},
            "checkout": {**good, "proceedToCheckout": ["1"]},
            "pagamento": {**good, "paymentMethod": ["1"]},
            "salva come invio": {**good, "submit.save-for-later.riga-1": ["1"]},
        }
        for case, fields in blocked.items():
            with self.subTest(case=case):
                self.assertFalse(allowed_post(REMOVE_JOB, url, fields, name))
        for target in (
            HOME + "cart",
            HOME + "cart/ref=ord_cart_shr",
            HOME + "checkout",
            HOME + "gp/buy/one-click",
            url + "?x=1",
        ):
            with self.subTest(target=target):
                self.assertFalse(allowed_post(REMOVE_JOB, target, good, name))
        self.assertFalse(allowed_post(ADD_JOB, url, good, name))
        for other in (None, "submit.delete.riga-1", "submit.save-for-later.riga-1"):
            self.assertFalse(allowed_post(REMOVE_JOB, url, good, other))

    def test_gate_keeps_original_amount(self):
        amount = BASE + "[customerVisiblePrice][amount]"
        fields = {
            "ASIN": ASIN,
            BASE + "[asin]": ASIN,
            "quantity": "1",
            BASE + "[quantity]": "1",
            BASE + "[customerVisiblePrice][currencyCode]": "EUR",
            "submit.add-to-cart": "yes",
        }
        for value, sent in (("9.7", True), ("9.70", False), ("9.8", False)):
            gate = Gate(ADD_JOB)
            gate.price, gate.armed = "9.7", True
            gate.offer = {"offerListingID": ["letta"]}
            route = Mock()
            route.fetch.return_value = answer()
            route.request.method = "POST"
            route.request.url = HOME.rstrip("/") + ADD
            route.request.headers = {
                "content-type": "application/x-www-form-urlencoded"
            }
            route.request.post_data = urlencode(
                {**fields, amount: value, "offerListingID": "letta"}
            )
            gate.route(route)
            self.assertIs(gate.sent, sent)
            self.assertIs(route.fetch.called, sent)
            self.assertIs(route.abort.called, not sent)

    @unittest.skipUnless(os.getenv("BUYWISE_TEST_CHROME") == "1", "Chrome opzionale")
    def test_refusal_seen_before_the_page_loads(self):
        """Un sito finto locale manda lo stato e poi non finisce mai la pagina."""
        done = threading.Event()

        class Slow(BaseHTTPRequestHandler):
            def do_GET(self):
                moved = self.path == "/moved"
                self.send_response(302 if moved else 429)
                if moved:
                    self.send_header("Location", "/errors/validateCaptcha")
                self.send_header("Content-Type", "text/html")
                self.send_header("Content-Length", "0" if moved else "5000")
                self.end_headers()
                if not moved:
                    self.wfile.write(b"<p>")
                    self.wfile.flush()
                    done.wait(30)

            def log_message(self, *_):
                pass

        server = ThreadingHTTPServer(("127.0.0.1", 0), Slow)
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        self.addCleanup(done.set)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        with (
            sync_playwright() as pw,
            pw.chromium.launch(channel="chrome", chromium_sandbox=True) as browser,
        ):
            for path in ("/moved", "/slow"):
                folder = freno_nuovo(self)
                with self.subTest(path=path), freno.turno_carrello(0) as turn:
                    gate = Gate(Job(action="read"), turn)
                    page = browser.new_page()
                    page.route("**/*", gate.route)
                    with self.assertRaises(Stop):
                        cart_worker.visit(
                            page, gate, f"http://127.0.0.1:{server.server_port}{path}"
                        )
                    self.assertEqual(leggi_stato(folder)["causa"], "verifica")
                    page.unroute_all()

    @unittest.skipUnless(os.getenv("BUYWISE_TEST_CHROME") == "1", "Chrome opzionale")
    def test_accordion_preview(self):
        def row(name, price, amount, active, extra=""):
            radio = "active" if active else "inactive"
            hidden = "" if active else "hidden"
            return f"""<div id="{name}">
            <i class="a-accordion-radio a-icon-radio-{radio}"></i>
            <span class="a-price"><span class="a-offscreen">{price}</span></span>
            <span class="a-price a-text-price apex-priceperunit-value">
            <span class="a-offscreen">€0.49</span></span>{extra}
            <form id="addToCart" method="post" {hidden}>
            <input name="ASIN" value="{ASIN}"><input name="{BASE}[asin]" value="{ASIN}">
            <input name="{BASE}[customerVisiblePrice][currencyCode]" value="EUR">
            <input name="{BASE}[customerVisiblePrice][amount]" value="{amount}">
            <input type="submit" id="add-to-cart-button" name="submit.add-to-cart" formaction="{ADD}">
            </form></div>"""

        details = """<div id="availability">In stock</div>
        <div id="merchantInfoFeature_feature_div">
        <span class="offer-display-feature-text-message">Shipped and sold by Amazon</span>
        </div>"""
        other = row("snsAccordionRowMiddle", "€8.73", "8.73", False)
        head = '<a id="nav-item-signout"></a><div id="productTitle">Test</div>'
        with (
            sync_playwright() as pw,
            pw.chromium.launch(channel="chrome", chromium_sandbox=True) as browser,
        ):
            page = browser.new_page()
            html = ""
            page.route(
                "**/*",
                lambda route: route.fulfill(
                    content_type="text/html; charset=utf-8", body=html
                ),
            )
            field = '<input name="{}" value="{}">'
            good = field.format("offerListingID", "letta")
            base_id = BASE + "[offerListingId]"
            opened = []
            page.on("request", lambda r: opened.append(r.url))
            # Taglia ancora da scegliere: il modulo ha il codice del gruppo.
            html = head + '<div id="buybox">' + row("a", "€9.70", "9.7", True, details)
            html = html.replace(f'value="{ASIN}"', 'value="B0PADRE001"') + "</div>"
            with self.assertRaisesRegex(Stop, "Scegli taglia"):
                execute(page, Gate(Job(action="preview", asin=ASIN)))
            self.assertEqual(opened, [f"{HOME}dp/{ASIN}?th=1&psc=1"])
            for shown, valid, ids, identified in (
                ("€9.70", True, "", False),
                ("€9.70", True, good, True),
                ("€9.70", True, field.format("offerListingID", "  "), False),
                ("€9.70", True, good + field.format("offerListingID", "b"), False),
                ("€9.70", True, field.format("myOfferListingIDs", "a"), False),
                ("€9.70", True, field.format("offeringID.1", "a"), False),
                ("€9.70", True, good + field.format(base_id, "letta"), True),
                ("€9.70", True, good + field.format(base_id, "altra"), False),
                ("€9.90", False, good, None),
            ):
                body = row("newAccordionRow_0", shown, "9.7", True, details)
                most = 10 if identified else None
                select = "<select name=quantity><option>1<option>10</select>"
                body = body.replace(
                    "</form>", ids + (select if most else "") + "</form>"
                )
                html = head + '<div id="buybox">' + body + other + "</div>"
                gate = Gate(Job(action="preview", asin=ASIN))
                if not valid:
                    with self.assertRaises(Stop):
                        execute(page, gate)
                    continue
                data = execute(page, gate)
                self.assertEqual((data["prezzo"], data["venditore"]), (970, "Amazon"))
                self.assertEqual(gate.price, "9.7")
                self.assertIs(data["offerta_identificata"], identified)
                self.assertEqual(data.get("quantita_massima"), most)

    @unittest.skipUnless(os.getenv("BUYWISE_TEST_CHROME") == "1", "Chrome opzionale")
    def test_cycle(self):
        product = f"""
        <div id="productTitle">Test</div><div id="availability">Disponibile</div>
        <div id="sellerProfileTriggerId">Negozio</div>
        <div id="buybox"><span class="a-price"><span class="a-offscreen">6,64 €</span></span>
        <form id="addToCart" method="post">
        <input name="ASIN" value="{ASIN}"><input name="{BASE}[asin]" value="{ASIN}">
        <input name="offerListingID" value="letta">
        <input name="quantity" value="1"><input name="{BASE}[quantity]" value="1">
        <input name="{BASE}[customerVisiblePrice][currencyCode]" value="EUR">
        <input name="{BASE}[customerVisiblePrice][amount]" value="6.64">
        <input type="hidden" name="isBuyNow" value="1">
        <input type="submit" id="add-to-cart-button" name="submit.add-to-cart" formaction="{ADD}">
        </form></div>"""
        row = f"""<form action="/cart/ref=ord_cart_shr" method="post">
        <div class="sc-list-item" data-asin="{ASIN}" data-quantity="1" data-itemid="riga-1">
        <input type="submit" name="submit.save-for-later.riga-1" value="Save">
        <input type="submit" id="delete" name="submit.delete-active.riga-1" value="Delete">
        </div></form><script>
        document.getElementById("delete").addEventListener("click", event => {{
          event.preventDefault();
          const body = new URLSearchParams({{
            actionPayload: JSON.stringify([{{type: "DELETE_START", payload: {{
              itemId: "riga-1", list: "activeItems", relatedItemIds: [],
              isPrimeAsin: false}}}}]),
            activeItems: "", addressId: "", addressZip: "", displayedSavedItemNum: "0",
            hasMoreItems: "false", pageAction: "cart-actions", savedItems: "",
            "submit.cart-actions": "1"}});
          fetch("{CART_ACTIONS}", {{method: "POST", body}});
        }});</script>"""
        sent = []

        def fake_post(route, **kwargs):
            self.assertEqual(
                kwargs, {"max_redirects": 0, "max_retries": 0, "timeout": 10000}
            )
            if route.request.url.endswith(ADD):
                self.assertIn("isBuyNow=0", route.request.post_data)
                self.assertNotIn("isBuyNow=1", route.request.post_data)
            sent.append(route.request.url)
            return answer()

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
            again = execute(page, Gate(ADD_JOB))
            self.assertIn("già presente", again["errore"])
            self.assertEqual(again["articoli"], [{"asin": ASIN, "quantita": 1}])
            with self.assertRaises(Stop):
                execute(page, Gate(REMOVE_JOB.model_copy(update={"quantita": 2})))
            gate = Gate(REMOVE_JOB)
            self.assertEqual(execute(page, gate), {"stato": "Rimosso", "articoli": []})
            self.assertEqual(
                sent, [HOME.rstrip("/") + ADD, HOME.rstrip("/") + CART_ACTIONS]
            )
