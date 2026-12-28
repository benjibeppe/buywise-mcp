"""Il servizio che legge le taglie: coda, consenso, freno e Chrome, con pagine finte.

Nessuna prova usa il profilo personale: le cartelle sono temporanee e la rete è chiusa.
"""

import asyncio
import contextlib
import importlib.util
import io
import json
import os
import re
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import MagicMock, Mock, patch

from pydantic import ValidationError

from buywise import cli
from buywise.base import freno
from buywise.carrello import cart_bridge as bridge
from buywise.carrello import consenso
from buywise.carrello.cart_bridge import Job
from buywise.siti.amazon_product import immagine, parse_product, variante_diversa
from tests.test_ambiente import freno_nuovo, leggi_stato, scrivi_stato

if importlib.util.find_spec("playwright"):
    from playwright.sync_api import Route

    from buywise.carrello import cart_worker

ASIN, ALTRO = "B000000N42", "B000000N44"
MAPPA = {ASIN: ["42 EU", "Nero"], ALTRO: ["44 EU", "Nero"]}
BASE = "items[0.base]"


def lettura(asin=ASIN, secondi=30):
    return Job(action="variant_preview", asin=asin, scade=time.time() + secondi)


def pagina(asin=ASIN, scelta=("42 EU", "Nero"), prezzo="59.00", extra="", codice=None):
    """Una scheda con l'accesso fatto. codice: l'ASIN dentro il modulo."""
    shown = prezzo and f"{prezzo.replace('.', ',')} €"
    form = f"""<div id="buybox"><span class="a-price">
    <span class="a-offscreen">{shown}</span></span>
    <form id="addToCart" method="post"><input name="ASIN" value="{codice or asin}">
    <input name="{BASE}[asin]" value="{codice or asin}">
    <input name="offerListingID" value="letta"><input name="quantity" value="1">
    <input name="{BASE}[customerVisiblePrice][currencyCode]" value="EUR">
    <input name="{BASE}[customerVisiblePrice][amount]" value="{prezzo}">
    <input name="{BASE}[customerVisiblePrice][displayString]" value="{shown}">
    <input type="submit" id="add-to-cart-button" name="submit.add-to-cart"
    formaction="/cart/add-to-cart/ref=dp_start-bbf_1_glance"></form></div>"""
    labels = "".join(
        f'<div id="variation_{n}"><span class="selection">{v}</span></div>'
        for n, v in enumerate(scelta)
    )
    return f"""<a id="nav-item-signout"></a><span id="glow-ingress-line2">Mario 20100</span>
    <input id="ASIN" value="{asin}"><span id="productTitle">Gazelle</span>
    <img id="landingImage" src="https://m.media-amazon.com/images/I/{asin}.jpg">
    <script type="text/javascript">var dataToReturn = {{
    "dimensions" : ["size_name","color_name"],
    "dimensionValuesDisplayData" : {json.dumps(MAPPA)} }};</script>{labels}
    <div id="availability">Disponibilità immediata</div>
    <div id="sellerProfileTriggerId">Negozio</div>{form if prezzo else ""}{extra}"""


class CodaTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.data = freno_nuovo(self)
        self.queue = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.dict(os.environ, BUYWISE_CART_DIR=str(self.queue)))
        self.enterContext(patch.object(bridge, "POLL", 0.01))

    async def test_old_worker_receives_only_legacy_fields(self):
        for action, args in (
            ("read", {}),
            ("preview", {"asin": ASIN}),
            ("remove", {"asin": ASIN, "quantita": 1}),
            (
                "add",
                {
                    "asin": ASIN,
                    "quantita": 1,
                    "venditore": "Test",
                    "prezzo_massimo": 100,
                },
            ),
        ):

            def receive(path, data, action=action, args=args):
                self.assertEqual(json.loads(data), {"action": action, **args})
                path.with_suffix(".response").write_text("{}")

            with self.subTest(action=action), patch.object(bridge, "_publish", receive):
                await bridge.submit(Job(action=action, **args))

    async def test_attesa_scaduta_solo_per_taglie(self):
        risposta = await bridge.submit(lettura(), 0)
        self.assertEqual(risposta["fase"], "attesa_risposta")
        self.assertEqual(risposta["causa"], "timeout")
        self.assertEqual(await bridge.submit(Job(action="read"), 0), bridge.UNKNOWN)

    async def test_errore_interno_senza_testo_privato(self):
        def guasto(_):
            raise RuntimeError("dati simulati riservati")

        def invia(path, data):
            path.write_bytes(data)
            bridge._process(path, guasto)

        with patch.object(
            bridge,
            "_publish",
            side_effect=lambda path, data: (
                invia(path, data)
                if path.suffix == ".request"
                else path.write_bytes(data)
            ),
        ):
            risposta = await bridge.submit(lettura())
        self.assertEqual(risposta["fase"], "errore_servizio")
        self.assertNotIn("riservati", str(risposta))

    def test_only_an_asin_and_a_deadline(self):
        lettura()
        Job(action="variant_preview", asin=ASIN, scade=1.5, prime=True)
        good = {"action": "variant_preview", "asin": ASIN, "scade": 1.5}
        for change in (
            {"asin": None},
            {"scade": None},
            {"scade": float("inf")},
            {"scade": -1.0},
            {"asin": "../../cart"},
            {"quantita": 1},
            {"prezzo_massimo": 1},
            {"venditore": "x"},
            {"prime": "sì"},
            {"url": "https://example.com"},
            {"selettore": "#x"},
            {"action": "preview"},
        ):
            with self.subTest(change=change), self.assertRaises(ValidationError):
                Job(**{k: v for k, v in (good | change).items() if v is not None})

    def test_an_old_service_is_recognised(self):
        self.assertFalse(bridge.supporta("variant_preview"))
        for content, known in (
            ('["read","preview","add","remove"]', False),
            ("rotto", False),
            ("3", False),
            (json.dumps(bridge._azioni()), True),
        ):
            (self.queue / bridge.AZIONI).write_text(content)
            with self.subTest(content=content):
                self.assertIs(bridge.supporta("variant_preview"), known)

    async def test_two_clients_are_served_one_at_a_time(self):
        """Il servizio vero della coda, con un lettore finto, su due richieste insieme."""
        active, most, stop = [], [], threading.Event()

        class Fine(BaseException):
            pass

        def handler(job):
            active.append(job.asin)
            most.append(len(active))
            time.sleep(0.02)
            active.remove(job.asin)
            return {"asin": job.asin}

        def pause(_):
            if stop.is_set():
                raise Fine
            time.sleep(0.005)

        def run():
            with contextlib.suppress(Fine):
                bridge.serve(handler)

        module = Mock(wraps=time, sleep=pause)
        with patch.object(bridge, "time", module):
            worker = threading.Thread(target=run)
            worker.start()
            try:
                replies = await asyncio.gather(
                    bridge.submit(lettura(ASIN), 5), bridge.submit(lettura(ALTRO), 5)
                )
            finally:
                stop.set()
                await asyncio.to_thread(worker.join)
        self.assertEqual([r["asin"] for r in replies], [ASIN, ALTRO])
        self.assertEqual(most, [1, 1])
        self.assertTrue(bridge.supporta("variant_preview"))

    def test_the_choice_is_off_until_the_user_turns_it_on(self):
        def run(*args):
            with (
                patch("sys.argv", ["buywise", *args]),
                contextlib.redirect_stdout(io.StringIO()) as out,
            ):
                cli.main()
            return out.getvalue()

        self.assertFalse(consenso.attivo())
        self.assertIn("accesa", run("carrello", "--taglie"))
        self.assertTrue(consenso.attivo())
        self.assertEqual((self.data / consenso.FILE).stat().st_mode & 0o077, 0)
        with patch.dict(os.environ, BUYWISE_DOCKER="1"):
            self.assertFalse(consenso.attivo())
        self.assertIn("spenta", run("carrello", "--senza-taglie"))
        self.assertFalse(consenso.attivo())
        run("carrello", "--senza-taglie")
        (self.data / consenso.FILE).write_text("no")
        self.assertFalse(consenso.attivo())


class PaginaTests(unittest.TestCase):
    def test_selected_variant_must_match(self):
        group = {"valori": MAPPA}
        for shown, different in (
            ("42 EU / Nero", False),
            ("Nero", True),
            (None, True),
            ("41 EU / Rosso", True),
            ("42 EU / Nero / Rosso", True),
            ("44 EU / Nero", True),
        ):
            with self.subTest(shown=shown):
                self.assertIs(variante_diversa(group, ASIN, shown), different)

    def test_photo_only_from_amazon(self):
        tag = '<img id="landingImage" src="{}">'
        good = "https://m.media-amazon.com/images/I/x.jpg"
        self.assertEqual(immagine(tag.format(good)), good)
        self.assertIsNone(immagine(tag.format("https://example.com/images/x.jpg")))
        self.assertIsNone(immagine("<p>"))


@unittest.skipUnless(importlib.util.find_spec("playwright"), "Richiede playwright")
class LetturaTests(unittest.TestCase):
    """handle senza Chrome: la pagina è un oggetto finto."""

    def setUp(self):
        self.data = freno_nuovo(self)
        consenso.imposta(True)
        self.enterContext(patch.object(cart_worker, "PROFILE", self.data))
        self.enterContext(patch.object(cart_worker, "TURN_TIMEOUT", 0))
        self.chrome = self.enterContext(patch.object(cart_worker, "sync_playwright"))
        self.launch = self.enterContext(patch.object(cart_worker, "launch"))
        self.cart = self.enterContext(patch.object(cart_worker, "read_cart"))
        self.page = MagicMock()
        self.page.content.return_value = ""
        browser = self.launch.return_value.__enter__.return_value
        browser.new_page.return_value = self.page
        self.page.goto.side_effect = self.goto
        self.opened, self.status, self.found = [], 200, "Sessione riconosciuta"
        self.enterContext(
            patch.object(cart_worker, "state", side_effect=lambda _: self.found)
        )

    def goto(self, url, **_):
        self.opened.append(url)
        self.page.url = url
        return Mock(status=self.status)

    def leggi(self, *pagine):
        """handle con pagine finte. Una pagina per ogni lettura del contenuto."""
        self.page.content.side_effect = list(pagine) * (2 if len(pagine) == 1 else 1)

        def offerta(page, gate):
            dati = parse_product(page.content(), gate.job.asin, "IT")
            if not dati["prezzo"]:
                raise cart_worker.Stop("Offerta singola non verificabile.")
            return dati, None

        with patch.object(cart_worker, "read_offer", offerta):
            return cart_worker.handle(lettura())

    def test_1a_taglia_nella_tendina(self):
        tendina = """<div id="variation_size_name">
        <select id="native_dropdown_selected_size_name"><option>41 EU</option>
        <option selected>42 EU</option></select></div>
        <div id="variation_color_name"><span class="selection">Nero</span></div>"""
        esito = self.leggi(pagina(scelta=(), extra=tendina))
        self.assertEqual(esito["valori"], MAPPA)
        self.assertEqual(esito["offerta"]["prezzo"], 5900)

    def test_1b_taglia_ancora_da_scegliere(self):
        esito = self.leggi(pagina(scelta=("Nero",), prezzo=""))
        self.assertEqual(esito["valori"], MAPPA)
        self.assertIsNone(esito["offerta"])
        self.assertEqual(esito["motivo"], "selezione_incompleta")

    def test_menu_ambiguo_o_in_contrasto(self):
        for valori, valida in [
            (("Seleziona",), True),
            (("42 EU", "41 EU"), True),
            (("41 EU",), False),
        ]:
            voci = "".join(f"<option selected>{v}</option>" for v in valori)
            html = pagina(
                scelta=("Nero",),
                extra=f'<select id="native_dropdown_selected_size_name">{voci}</select>',
            )
            esito = self.leggi(html)
            self.assertIsNone(esito["offerta"])
            self.assertEqual(bool(esito["valori"]), valida)

    def test_vita_lunghezza(self):
        for vita, lunghezza, ok in [
            ("32", "34", True),
            ("34", "32", False),
            ("32", "32", True),
        ]:
            valori = ["32", "32" if vita == lunghezza else "34"]
            menu = "".join(
                f'<select id="native_dropdown_selected_{nome}"><option selected>{v}</option></select>'
                for nome, v in (("length", lunghezza), ("waist", vita))
            )
            html = (
                pagina(scelta=(), extra=menu)
                .replace('"size_name","color_name"', '"waist","length"')
                .replace(json.dumps(MAPPA), json.dumps({ASIN: valori}))
            )
            self.assertEqual(bool(self.leggi(html)["offerta"]), ok)
        self.assertTrue(
            variante_diversa({"valori": {ASIN: ["32", "34"]}}, ASIN, "34 / 32")
        )

    def test_titolo_cambiato(self):
        self.assertIsNone(
            self.leggi(pagina(), pagina().replace("Gazelle", "Gazelle Bianche"))[
                "offerta"
            ]
        )

    def test_accesso_su_404(self):
        self.status, self.found = 404, "Accesso non confermato"
        self.assertEqual(cart_worker.handle(lettura())["causa"], "accesso")

    def test_3_scheda_rimossa(self):
        self.status, self.found = 404, "Pagina non riconosciuta"
        esito = cart_worker.handle(lettura())
        self.assertEqual(esito.get("causa"), "scheda_assente")

    def test_7_condizione_cambiata_fra_due_letture(self):
        nuovo, usato = (
            pagina(extra=f'<div id="condition-value">{c}</div>')
            for c in ("Nuovo", "Usato")
        )
        esito = self.leggi(nuovo, usato)
        self.assertIsNone(esito["offerta"])
        self.assertEqual(esito["motivo"], "offerta_cambiata")

    def test_nothing_opens_without_consent_time_or_turn(self):
        def blocked():
            scrivi_stato(self.data, fermo=time.time() - 60)

        def full():
            scrivi_stato(self.data, aperture=[time.time()] * freno.PER_MINUTO)

        for prepare, seconds, cause in (
            (lambda: consenso.imposta(False), 30, "consenso"),
            (lambda: None, -1, "timeout"),
            (blocked, 30, "verifica"),
            (full, 30, "limite_minuto"),
        ):
            with self.subTest(cause=cause):
                consenso.imposta(True)
                (self.data / "amazon-turno").unlink(missing_ok=True)
                prepare()
                self.assertEqual(
                    cart_worker.handle(lettura(secondi=seconds))["causa"], cause
                )
        consenso.imposta(True)
        (self.data / "amazon-turno").unlink()
        with freno.turno_carrello(0):
            self.assertEqual(cart_worker.handle(lettura())["causa"], "occupato")
        self.chrome.assert_not_called()

    def test_the_cart_keeps_its_exemption(self):
        scrivi_stato(self.data, aperture=[time.time()] * freno.PER_MINUTO)
        with freno.turno_carrello(0) as turn:
            turn.prossima()
            turn.libera()
        with (
            self.assertRaises(freno.Attesa),
            freno.turno_carrello(0, limitata=True),
        ):
            pass

    def test_consent_revoked_during_launch_or_pause(self):
        def revoke(*args, **kwargs):
            consenso.imposta(False)
            return self.launch.return_value

        for during_launch in (True, False):
            consenso.imposta(True)
            self.launch.side_effect = revoke if during_launch else None
            with patch.object(
                freno.time, "sleep", side_effect=None if during_launch else revoke
            ):
                result = cart_worker.handle(lettura())
            self.assertEqual((result["causa"], self.opened), ("consenso", []))
            self.assertEqual(leggi_stato(self.data).get("in_corso", 0), 0)

    def test_late_start_of_chrome_opens_no_page(self):
        now = time.time()
        clock = [now]
        self.enterContext(
            patch.object(cart_worker, "time", Mock(wraps=time, time=lambda: clock[0]))
        )

        def slow(*_, **__):
            clock[0] = now + 31
            return self.launch.return_value

        self.launch.side_effect = slow
        reply = cart_worker.handle(lettura())
        self.assertEqual((reply["causa"], self.opened), ("timeout", []))
        self.assertEqual(reply["fase"], "prima_navigazione")

    def test_reads_one_page_and_never_the_cart(self):
        self.page.content.return_value = pagina()
        with patch.object(
            cart_worker,
            "read_offer",
            return_value=(
                {
                    "prezzo": 5900,
                    "venditore": "Negozio",
                    "variante": "42 EU / Nero",
                    "titolo": "Gazelle",
                    "condizione": None,
                },
                None,
            ),
        ):
            reply = cart_worker.handle(lettura())
        self.assertEqual(self.opened, [f"https://www.amazon.it/dp/{ASIN}?th=1&psc=1"])
        self.assertEqual(reply["valori"], MAPPA)
        self.assertEqual(reply["offerta"]["prezzo"], 5900)
        self.assertNotIn("Mario", json.dumps(reply))
        self.assertLessEqual(
            set(reply["offerta"]),
            {
                "titolo",
                "prezzo",
                "valuta",
                "venditore",
                "condizione",
                "spedizione",
                "foto",
            },
        )
        self.cart.assert_not_called()
        self.assertEqual(leggi_stato(self.data)["in_corso"], 0)

    def test_doubts_give_no_offer(self):
        sold_out = pagina(prezzo="").replace(
            "Disponibilità immediata", "Non disponibile"
        )
        for name, html, group, sold in (
            ("senza pulsante", pagina(prezzo=""), True, None),
            ("passata alla 44", pagina(scelta=("44 EU", "Nero")), False, None),
            (
                "altro ASIN",
                pagina().replace(
                    f'id="ASIN" value="{ASIN}"', f'id="ASIN" value="{ALTRO}"'
                ),
                False,
                None,
            ),
            ("esaurita", sold_out, True, True),
        ):
            with self.subTest(name):
                self.page.content.return_value = html
                self.page.locator.return_value.count.return_value = 0
                reply = cart_worker.handle(lettura())
                self.assertIsNone(reply["offerta"])
                self.assertEqual(bool(reply["valori"]), group)
                self.assertEqual(reply.get("esaurita"), sold)
                if name == "senza pulsante":
                    self.assertEqual(reply["motivo"], "pulsante_non_verificabile")

    def test_every_refusal_stops_everyone(self):
        captcha = '<form action="/errors_page/validateCaptcha"></form>'
        for name, status, found, html in (
            ("503", 503, "Pagina non riconosciuta", ""),
            (
                "verifica nel titolo con 404",
                404,
                "Pagina non riconosciuta",
                "<title>Robot Check</title>",
            ),
            ("captcha con 404", 404, "Verifica CAPTCHA richiesta", ""),
            ("captcha con 200", 200, "Verifica CAPTCHA richiesta", ""),
            ("captcha nel testo", 200, "Sessione riconosciuta", captcha),
        ):
            with self.subTest(name):
                (self.data / "amazon-turno").unlink(missing_ok=True)
                self.opened.clear()
                self.status, self.found = status, found
                self.page.content.return_value = html
                for _ in range(2):
                    reply = cart_worker.handle(lettura())
                    self.assertEqual(reply["causa"], "verifica")
                self.assertEqual(len(self.opened), 1)
                self.assertTrue(leggi_stato(self.data)["fermo"])


@unittest.skipUnless(
    os.getenv("BUYWISE_TEST_CHROME") == "1" and importlib.util.find_spec("playwright"),
    "Chrome opzionale",
)
class ChromeTests(unittest.TestCase):
    def test_real_browser_on_fake_pages(self):
        """Tutto il percorso del servizio in Chrome, con un profilo vuoto e senza rete."""
        data = freno_nuovo(self)
        consenso.imposta(True)
        profile = self.enterContext(tempfile.TemporaryDirectory())
        post = """<script>fetch("/cart/add-to-cart/ref=dp_start-bbf_1_glance",
            {method: "POST", body: new URLSearchParams({ASIN: "x"})}).catch(() => {});
            fetch("/cart").catch(() => {});</script>"""
        pages = {
            ASIN: pagina(extra=post),
            ALTRO: pagina(
                ALTRO,
                ("Nero",),
                "74.90",
                '<select id="native_dropdown_selected_size_name"><option selected>44 EU</option></select>',
            ),
        }
        served, blocked = [], []
        real_abort = Route.abort

        def fulfil(route):
            url = route.request.url
            served.append((route.request.method, url))
            code = re.search(r"/dp/(\w+)", url)
            body = pages[code[1]] if code else ""
            route.fulfill(content_type="text/html; charset=utf-8", body=body)

        def abort(route, *args):
            blocked.append((route.request.method, route.request.url))
            real_abort(route, *args)

        def launch(browser, *, headless):
            self.assertTrue(headless)
            return browser.launch_persistent_context(
                profile,
                channel="chrome",
                headless=True,
                service_workers="block",
                chromium_sandbox=True,
                args=["--host-resolver-rules=MAP * ~NOTFOUND"],
            )

        with (
            patch.object(cart_worker, "PROFILE", Path(profile)),
            patch.object(cart_worker, "launch", launch),
            patch.object(Route, "continue_", fulfil),
            patch.object(Route, "abort", abort),
            patch.object(Route, "fetch", side_effect=AssertionError("POST inviato")),
        ):
            first = cart_worker.handle(lettura())
            second = cart_worker.handle(lettura(ALTRO))
            pages[ALTRO] = pagina(ALTRO, ("41 EU", "Rosso"), "74.90")
            wrong = cart_worker.handle(lettura(ALTRO))
            pages[ALTRO] = pagina(ALTRO, ("44 EU", "Nero"), "74.90", codice=ASIN)
            changed = cart_worker.handle(lettura(ALTRO))
        self.assertEqual(first["offerta"]["prezzo"], 5900)
        self.assertEqual(second["offerta"]["prezzo"], 7490)
        self.assertEqual(second["offerta"]["venditore"], "Negozio")
        self.assertIsNone(changed["offerta"])
        self.assertIsNone(wrong["offerta"])
        self.assertEqual({method for method, _ in served}, {"GET"})
        self.assertFalse([url for _, url in served if "/cart" in url])
        self.assertIn("POST", {method for method, _ in blocked})
        state = leggi_stato(data)
        self.assertEqual((state["fermo"], state["in_corso"]), (0, 0))
        self.assertEqual(len(state["aperture"]), 4)


if __name__ == "__main__":
    unittest.main()
