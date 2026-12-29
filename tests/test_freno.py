"""Un solo freno per Amazon, con pagine finte e processi veri."""

import asyncio
import contextlib
import os
import re
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import MagicMock, Mock, patch
from urllib.parse import urlencode

import httpx

from buywise import server
from buywise.base import diagnostica, freno
from buywise.carrello import cart
from buywise.carrello.cart_bridge import UNKNOWN, Job
from buywise.ricerca import markets, prezzi
from buywise.siti.amazon_product import parse_product
from buywise.vestiti import capi
from tests.test_ambiente import RETE_LOCALE, freno_nuovo, leggi_stato, scrivi_stato
from tests.test_taglia_amazon import RICERCA, scheda

ROOT = Path(__file__).parents[1]
CAPTCHA = '<form action="/errors_page/validateCaptcha"></form>'
CLIENT = httpx.AsyncClient
ASINS = [f"B00000000{n}" for n in range(5)]


class FrenoTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.folder = freno_nuovo(self)
        markets._ricordate.clear()
        self.enterContext(patch.dict(cart.COUNTRIES, amazon="IT"))
        self.opened, self.active, self.most = [], 0, 0
        self.answer = lambda request: httpx.Response(200, text=RICERCA)

    def client(self):
        async def handler(request):
            if request.url.host != "www.amazon.it":
                return httpx.Response(200, text="")
            self.opened.append(request.url.path)
            self.active += 1
            self.most = max(self.most, self.active)
            await asyncio.sleep(0.01)
            self.active -= 1
            return self.answer(request)

        return CLIENT(transport=httpx.MockTransport(handler))

    def refuse(self, request):
        return httpx.Response(200, text=CAPTCHA)

    def use_client(self):
        """httpx è lo stesso modulo per tutti: vale anche per ricerche e prezzi."""
        self.enterContext(patch("httpx.AsyncClient", lambda **_: self.client()))

    async def good_page(self):
        async with freno.turno() as turn:
            turn.libera()

    async def test_searches_wait_for_each_other(self):
        async with self.client() as client:
            results = await asyncio.gather(
                *(markets.fetch(client, "amazon", f"scarpe {n}") for n in range(4))
            )
        self.assertEqual((len(self.opened), self.most), (4, 1))
        self.assertTrue(all(items for items, _ in results))

    async def test_quote_opens_one_page_at_a_time(self):
        self.answer = lambda r: httpx.Response(200, text=scheda(r.url.path[4:]))
        self.use_client()
        items = [cart.Articolo(asin=a, prezzo_massimo=99999) for a in ASINS]
        await cart.prepara_carrello_amazon(items)
        self.assertEqual((self.opened, self.most), ([f"/dp/{a}" for a in ASINS], 1))

    async def test_a_block_stops_every_tool(self):
        self.answer = self.refuse
        async with self.client() as client:
            _, status = await markets.fetch(client, "amazon", "mouse")
            self.assertIn(freno.VERIFICA, status["limite"])
            _, status = await markets.fetch(client, "amazon", "tastiera")
            self.assertIn(freno.VERIFICA, status["limite"])
            with self.assertRaisesRegex(ValueError, "verifica"):
                await cart.product(client, ASINS[0])
        self.use_client()
        quote = await cart.prepara_carrello_amazon(
            [cart.Articolo(asin=a, prezzo_massimo=999) for a in ASINS]
        )
        self.assertEqual(len(quote["errori"]), len(ASINS))
        for error in quote["errori"]:
            self.assertIn(freno.VERIFICA, error["motivo"])
        result = await server.cerca("mouse nuovo", siti=["amazon"])
        self.assertIn(freno.VERIFICA, result["siti"]["amazon"]["limite"])
        (data,) = await capi.trova_capi(["felpa"], "uomo", "M", siti=["amazon"])
        self.assertIn(freno.VERIFICA, data["siti"]["amazon"]["limite"])
        result = await prezzi.valuta_prezzo("mouse")
        self.assertIn(freno.VERIFICA, result["siti_mancanti"]["amazon"])
        self.assertIn("Non ha risposto", result["siti_mancanti"]["vinted"])
        result = await prezzi.valuta_prezzo(
            "mouse", annunci=[f"https://www.amazon.it/dp/{ASINS[0]}"]
        )
        self.assertIn(freno.VERIFICA, result["annunci"][0]["limite"])
        self.assertEqual(result["annunci"][0]["causa"], "verifica")
        self.assertEqual(result["cause_siti_mancanti"]["amazon"], "verifica")
        self.assertEqual(len(self.opened), 1)

    async def test_a_block_during_a_quote_leaves_the_rest_closed(self):
        self.answer = self.refuse
        self.use_client()
        await cart.prepara_carrello_amazon(
            [cart.Articolo(asin=a, prezzo_massimo=999) for a in ASINS]
        )
        self.assertEqual(len(self.opened), 1)

    async def test_every_refusal_counts_but_a_missing_page_does_not(self):
        captcha = {"location": "https://www.amazon.it/errors/validateCaptcha"}
        login = {"location": "https://www.amazon.it/ap/signin?x=1"}
        for cause, response in (
            ("verifica", httpx.Response(403)),
            ("verifica", httpx.Response(429)),
            ("verifica", httpx.Response(503)),
            ("verifica", httpx.Response(302, headers=captcha)),
            ("verifica", httpx.Response(200, text="<title>Ci dispiace</title>")),
            ("accesso", httpx.Response(302, headers=login)),
            ("accesso", httpx.Response(200, text='<form name="signIn"></form>')),
            (None, httpx.Response(302, headers={"location": "/dp/B000000001"})),
            (None, httpx.Response(404)),
            (None, httpx.Response(200, text="<script>captcha signin</script>")),
        ):
            with self.subTest(response=response, cause=cause):
                (self.folder / "amazon-turno").unlink(missing_ok=True)
                self.answer = lambda _, response=response: response
                async with self.client() as client:
                    request = client.build_request("GET", "https://www.amazon.it/x")
                    if cause:
                        with self.assertRaises(freno.Bloccato) as error:
                            await freno.invia(client, request)
                        self.assertEqual(error.exception.causa, cause)
                    else:
                        await freno.invia(client, request)
                state = leggi_stato(self.folder)
                self.assertEqual(
                    (bool(state["fermo"]), state["causa"]), (bool(cause), cause)
                )
                self.assertEqual(state["in_corso"], 0)

    async def test_the_block_expires(self):
        now = time.time()
        for state in ({"fermo": now - 60}, {"in_corso": now - 60}):
            scrivi_stato(self.folder, **state)
            with self.assertRaisesRegex(freno.Bloccato, "tra 14 minuti"):
                async with freno.turno():
                    pass
        old = now - freno.FERMO - 1
        for state in ({"fermo": old}, {"in_corso": old}):
            scrivi_stato(self.folder, **state)
            async with freno.turno():
                pass

    async def test_partial_results_keep_the_reason(self):
        """Una ricerca riuscita non nasconde che la seconda è stata rifiutata."""
        self.answer = lambda _: (
            httpx.Response(200, text=RICERCA)
            if len(self.opened) == 1
            else httpx.Response(503)
        )
        filters = (None, None, "uomo", "scarpe", None, None)
        async with self.client() as client:
            report, found = await capi.search(
                client, ["gazelle", "scarpe adidas"], ["amazon"], None, filters
            )
        self.assertEqual(len(found["amazon"]), 1)
        self.assertEqual(report["amazon"]["causa"], "verifica")
        self.assertIn(freno.VERIFICA, report["amazon"]["limite"])

    async def test_docker_linked_to_the_mac_never_opens_amazon(self):
        bridge = self.enterContext(tempfile.TemporaryDirectory())
        with patch.dict(os.environ, BUYWISE_DOCKER="1", BUYWISE_CART_DIR=bridge):
            self.use_client()
            result = await server.cerca("mouse nero", siti=["amazon", "vinted"])
            self.assertEqual(result["siti"]["amazon"]["limite"], freno.SOLO_MAC)
            self.assertNotEqual(result["siti"]["vinted"].get("causa"), "solo_mac")
            with self.assertRaisesRegex(ValueError, "Mac"):
                await cart.scheda_amazon(ASINS[0])
            self.assertEqual(self.opened, [])
        # Docker da solo e il Mac con il carrello continuano a funzionare.
        for env in ({"BUYWISE_DOCKER": "1"}, {"BUYWISE_CART_DIR": bridge}):
            with patch.dict(os.environ, env):
                await self.good_page()

    async def test_waiting_pages_see_a_new_block(self):
        self.answer = self.refuse
        async with self.client() as client:
            await asyncio.gather(
                *(markets.fetch(client, "amazon", f"scarpe {n}") for n in range(4))
            )
        self.assertEqual(len(self.opened), 1)

    async def test_pause_starts_when_the_page_ends(self):
        moments = []

        async def slow(request):
            moments.append(time.monotonic())
            await asyncio.sleep(0.3)
            moments.append(time.monotonic())
            return httpx.Response(200, text="")

        with patch.object(freno, "PAUSA", 0.2):
            async with CLIENT(transport=httpx.MockTransport(slow)) as client:
                request = client.build_request("GET", "https://www.amazon.it/x")
                await asyncio.gather(*(freno.invia(client, request) for _ in range(3)))
        for end, start in ((1, 2), (3, 4)):
            self.assertGreaterEqual(moments[start] - moments[end], 0.19)

    async def test_cart_pages_are_spaced_too(self):
        with patch.object(freno, "PAUSA", 0.2), freno.turno_carrello(0) as turn:
            turn.prossima()
            time.sleep(0.3)
            turn.finita()
            turn.libera()
            ended = time.monotonic()
            turn.prossima()
            self.assertGreaterEqual(time.monotonic() - ended, 0.19)
        self.assertEqual(len(leggi_stato(self.folder)["aperture"]), 2)

    async def test_limit_per_minute(self):
        with patch.object(freno, "PER_MINUTO", 3):
            for _ in range(3):
                await self.good_page()
            with self.assertRaisesRegex(freno.Attesa, "minuto"):
                async with freno.turno():
                    pass
            # Un'aggiunta approvata non si ferma per le ricerche di prima.
            with freno.turno_carrello(0) as turn:
                turn.prossima()

    async def test_no_connection_gives_the_turn_back(self):
        def offline(_):
            raise httpx.ConnectError("rete spenta")

        self.answer = offline
        async with self.client() as client:
            request = client.build_request("GET", "https://www.amazon.it/x")
            with self.assertRaises(httpx.ConnectError):
                await freno.invia(client, request)
        await self.good_page()

    async def test_unknown_errors_keep_the_block(self):
        """Un errore di httpx può arrivare dopo la risposta, come con una porta rotta."""
        broken = "https://example.invalid:bad/errors/validateCaptcha"
        for answer in (
            lambda _: httpx.Response(302, headers={"location": broken}),
            lambda _: httpx.Response(
                302, headers={"location": "/errors/validateCaptcha"}
            ),
            Mock(side_effect=httpx.ReadTimeout("fase ignota")),
        ):
            (self.folder / "amazon-turno").unlink(missing_ok=True)
            self.opened.clear()
            self.answer = answer
            async with self.client() as client:
                request = client.build_request("GET", "https://www.amazon.it/x")
                with self.assertRaises((httpx.HTTPError, freno.Bloccato)):
                    await freno.invia(client, request)
                with self.assertRaises(freno.Bloccato):
                    await freno.invia(client, request)
            self.assertEqual(len(self.opened), 1)

    async def test_real_connection_knows_if_an_answer_arrived(self):
        """Un sito finto locale, con la rete vera di httpx al posto delle pagine finte."""
        replies = {
            "/muto": b"",
            "/rifiuto": b"HTTP/1.1 429 No\r\nContent-Length: 50\r\n\r\n<p>",
            "/porta": b"HTTP/1.1 302 Via\r\nContent-Length: 0\r\nLocation: "
            b"https://example.invalid:bad/errors/validateCaptcha\r\n\r\n",
            "/rotta": b"HTTP/1.1 302 Via\r\nContent-Length: 0\r\nLocation: "
            b"https://example.invalid:bad/altro\r\n\r\n",
            "/corpo": b"HTTP/1.1 200 OK\r\nContent-Length: 50\r\n\r\n<p>",
        }

        async def serve(reader, writer):
            path = (await reader.readuntil(b"\r\n\r\n")).split()[1].decode()
            writer.write(replies[path])
            with contextlib.suppress(ConnectionError):
                await writer.drain()
                await reader.read()  # Resta aperta finché il client non chiude.
            writer.close()

        server = await asyncio.start_server(serve, "127.0.0.1", 0)
        self.addCleanup(server.close)
        base = "http://127.0.0.1:%d" % server.sockets[0].getsockname()[1]
        self.enterContext(
            patch.object(httpx.AsyncHTTPTransport, "handle_async_request", RETE_LOCALE)
        )
        for path, cause in (
            ("/muto", None),
            ("/rifiuto", "verifica"),
            ("/porta", "verifica"),
            ("/rotta", "interrotta"),
            ("/corpo", "interrotta"),
        ):
            for cancel in (False, True):
                with self.subTest(path, cancel=cancel):
                    (self.folder / "amazon-turno").unlink(missing_ok=True)
                    async with CLIENT(timeout=5 if cancel else 0.2) as client:
                        request = client.build_request("GET", base + path)
                        with self.assertRaises(
                            (TimeoutError, httpx.HTTPError, freno.Bloccato)
                        ):
                            await asyncio.wait_for(freno.invia(client, request), 0.3)
                    state = leggi_stato(self.folder)
                    expected = "verifica" if cause == "verifica" else None
                    self.assertEqual(state["causa"], expected)
                    self.assertIs(bool(state["in_corso"]), cause == "interrotta")

    async def test_a_page_without_an_outcome_stops_everyone(self):
        """Il fermo è la regola: lo toglie solo un esito dichiarato."""
        async with freno.turno():
            pass
        with self.assertRaises(freno.Bloccato) as error:
            await self.good_page()
        self.assertEqual(error.exception.causa, "interrotta")
        (self.folder / "amazon-turno").unlink()
        with self.assertRaises(freno.Bloccato), freno.turno_carrello(0) as turn:
            turn.prossima()
            turn.prossima()

    async def test_cancel_never_loses_a_refusal(self):
        """Prima un 429 seguito da un annullamento lasciava aprire un'altra pagina."""
        captcha = '<form action="/errors/validateCaptcha"></form>'
        menu = '<a id="nav-link-accountList"></a>'

        async def never(*_):
            await asyncio.Event().wait()

        class SlowBody(httpx.AsyncByteStream):
            def __init__(self, text=""):
                self.text = text

            async def __aiter__(self):
                yield self.text.encode()
                await never()

        class SlowClose(SlowBody):
            async def __aiter__(self):
                yield b""

            async def aclose(self):
                await never()

        for name, response, cause in (
            (
                "429, corpo mai arrivato",
                lambda: httpx.Response(429, stream=SlowBody()),
                "verifica",
            ),
            (
                "429, chiusura lenta",
                lambda: httpx.Response(429, stream=SlowClose()),
                "verifica",
            ),
            (
                "302 a verifica, chiusura lenta",
                lambda: httpx.Response(
                    302,
                    headers={"location": "/errors/validateCaptcha"},
                    stream=SlowClose(),
                ),
                "verifica",
            ),
            (
                "200, verifica a metà corpo",
                lambda: httpx.Response(200, stream=SlowBody(captcha)),
                "verifica",
            ),
            ("200 con verifica", lambda: httpx.Response(200, text=captcha), "verifica"),
            (
                "200 con accesso",
                lambda: httpx.Response(200, text='<input id="ap_email">'),
                "accesso",
            ),
            ("200 normale", lambda: httpx.Response(200, text="<p>signin</p>"), None),
            (
                "200, corpo mai arrivato",
                lambda: httpx.Response(200, stream=SlowBody()),
                "interrotta",
            ),
            (
                "200, menu solo citato",
                lambda: httpx.Response(200, stream=SlowBody("nav-link-accountList")),
                "interrotta",
            ),
            (
                "200 normale a metà",
                lambda: httpx.Response(200, stream=SlowBody(menu)),
                None,
            ),
        ):
            with self.subTest(name):
                (self.folder / "amazon-turno").unlink(missing_ok=True)
                self.opened.clear()
                self.answer = lambda _, response=response: response()
                async with self.client() as client:
                    request = client.build_request("GET", "https://www.amazon.it/x")
                    with (
                        patch("buywise.base.freno.asyncio.to_thread", never),
                        self.assertRaises((TimeoutError, freno.Bloccato)),
                    ):
                        await asyncio.wait_for(freno.invia(client, request), 0.1)
                    state = leggi_stato(self.folder)
                    if cause == "interrotta":
                        self.assertTrue(state["in_corso"])
                    else:
                        self.assertEqual(state["causa"], cause)
                    self.answer = lambda _: httpx.Response(200, text="")
                    if cause:
                        with self.assertRaises(freno.Bloccato):
                            await freno.invia(client, request)
                    else:
                        await freno.invia(client, request)
                self.assertEqual(len(self.opened), 1 if cause else 2)

    async def test_price_check_gives_the_cause(self):
        """Il codice c'è per sito e per annuncio, anche con altri risultati validi."""
        self.use_client()
        link = [f"https://www.amazon.it/dp/{ASINS[0]}"]

        def slow(_):
            raise httpx.ConnectTimeout("lenta")

        bridge = self.enterContext(tempfile.TemporaryDirectory())
        docker = {"BUYWISE_DOCKER": "1", "BUYWISE_CART_DIR": bridge}
        for env, answer, cause in (
            ({}, slow, "timeout"),
            ({}, self.refuse, "verifica"),
            (docker, self.refuse, "solo_mac"),
        ):
            with self.subTest(cause), patch.dict(os.environ, env):
                self.answer = answer
                real, valid = prezzi.fetch, Mock(return_value=([], {"schede": 1}))

                async def fetch(client, site, *args, **kwargs):
                    if site != "amazon":
                        return valid()
                    return await real(client, site, *args, **kwargs)

                with patch.object(prezzi, "fetch", fetch):
                    result = await prezzi.valuta_prezzo("mouse", annunci=link)
                self.assertEqual(result["cause_siti_mancanti"], {"amazon": cause})
                self.assertEqual(result["annunci"][0]["causa"], cause)

    async def test_damaged_file_counts_as_an_open_request(self):
        file = self.folder / "amazon-turno"
        for text in ("{rotto", "7", '["x"]', '{"aperture": 3}'):
            file.write_text(text)
            with self.assertRaises(freno.Bloccato) as error:
                async with freno.turno():
                    pass
            self.assertEqual(error.exception.causa, "interrotta")
        file.write_text("")
        async with freno.turno():
            pass

    async def test_without_a_record_nothing_is_opened(self):
        (self.folder / "file").touch()
        no_folder = patch.dict(
            os.environ, BUYWISE_DATA_DIR=str(self.folder / "file/no")
        )
        full_disk = patch.object(freno.Turno, "_scrivi", side_effect=OSError)
        for problem in (no_folder, full_disk):
            async with self.client() as client:
                request = client.build_request("GET", "https://www.amazon.it/x")
                with problem, self.assertRaisesRegex(freno.Attesa, "scrivere"):
                    await freno.invia(client, request)
        self.assertEqual(self.opened, [])

    async def test_a_refusal_that_cannot_be_saved_still_stops(self):
        """Il disco si riempie mentre arriva il rifiuto: resta la richiesta aperta."""
        real, writes = freno.Turno._scrivi, []

        def only_first(turn):
            writes.append(1)
            if len(writes) > 1:
                raise OSError
            real(turn)

        self.answer = self.refuse
        async with self.client() as client:
            request = client.build_request("GET", "https://www.amazon.it/x")
            with (
                patch.object(freno.Turno, "_scrivi", only_first),
                self.assertRaises(freno.Bloccato),
            ):
                await freno.invia(client, request)
            with self.assertRaises(freno.Bloccato) as error:
                await freno.invia(client, request)
        self.assertEqual(error.exception.causa, "interrotta")
        self.assertEqual(len(self.opened), 1)


class ProcessTests(unittest.TestCase):
    """Claude, Codex e il servizio del carrello sono processi separati."""

    def setUp(self):
        self.folder = freno_nuovo(self)

    def run_python(self, code):
        return subprocess.Popen(
            [
                sys.executable,
                "-c",
                "import time\nfrom buywise.base import freno\n" + code,
            ],
            cwd=ROOT,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            text=True,
        )

    def test_turn_and_crash(self):
        code = "with freno.turno_carrello(0):\n print('preso', flush=True)\n input()"
        with self.run_python(code) as other:
            self.assertEqual(other.stdout.readline(), "preso\n")
            with self.assertRaises(freno.Attesa), freno.turno_carrello(0):
                pass
            other.kill()
        # Nessuna pagina era aperta, quindi si riparte subito.
        with freno.turno_carrello(1):
            pass

    def test_block_and_crash_during_a_page(self):
        code = "with freno.turno_carrello(0) as t:\n t.prossima()\n "
        with self.run_python(code + "t.ferma()"):
            pass
        with self.assertRaises(freno.Bloccato) as error, freno.turno_carrello(1):
            pass
        self.assertEqual(error.exception.causa, "verifica")
        (self.folder / "amazon-turno").unlink()
        with self.run_python(code + "print('aperta', flush=True)\n input()") as other:
            self.assertEqual(other.stdout.readline(), "aperta\n")
            other.kill()
        with self.assertRaises(freno.Bloccato) as error, freno.turno_carrello(1):
            pass
        self.assertEqual(error.exception.causa, "interrotta")


class PackageTests(unittest.TestCase):
    def test_docker_receives_every_module(self):
        """Un modulo dimenticato farebbe partire il server sul Mac e non in Docker."""
        ignored = (ROOT / ".dockerignore").read_text().splitlines()
        hidden = {n[:-3].replace("/", ".") for n in ignored if n.endswith(".py")}
        for file in (ROOT / "buywise").rglob("*.py"):
            name = ".".join(file.relative_to(ROOT).with_suffix("").parts)
            if name in hidden:
                self.assertTrue(file.is_file())
                continue
            text = file.read_text()
            used = re.findall(
                r"^\s*from (buywise[\w.]*) import (\w+)", text, re.MULTILINE
            )
            for package, item in used:
                self.assertNotIn(package, hidden, name)
                self.assertNotIn(f"{package}.{item}", hidden, name)
        for name in hidden:
            self.assertTrue((ROOT / (name.replace(".", "/") + ".py")).is_file(), name)


try:
    from buywise.carrello import cart_worker
except ImportError:  # Senza Playwright, come in Docker.
    cart_worker = None


@unittest.skipUnless(cart_worker, "Richiede playwright")
class WorkerTests(unittest.TestCase):
    def setUp(self):
        self.folder = freno_nuovo(self)
        self.enterContext(patch.object(cart_worker, "PROFILE", self.folder))
        self.enterContext(patch.object(cart_worker, "TURN_TIMEOUT", 0))
        self.chrome = self.enterContext(patch.object(cart_worker, "sync_playwright"))
        self.enterContext(patch.object(cart_worker, "launch"))

    def test_no_chrome_during_a_block_or_another_page(self):
        with freno.turno_carrello(0):
            reply = cart_worker.handle(Job(action="read"))
        self.assertEqual(reply, {"errore": freno.OCCUPATO})
        moment = time.time() - 60
        scrivi_stato(self.folder, fermo=moment)
        reply = cart_worker.handle(Job(action="read"))
        self.assertIn(freno.VERIFICA, reply["errore"])
        self.assertEqual(leggi_stato(self.folder)["fermo"], moment)
        self.chrome.assert_not_called()

    def test_a_refused_page_stops_public_searches_too(self):
        for status, found, blocked in (
            (200, "Verifica CAPTCHA richiesta", True),
            (503, "Pagina non riconosciuta", True),
            (200, "Accesso non confermato", False),
        ):
            with self.subTest(status=status, found=found):
                (self.folder / "amazon-turno").unlink(missing_ok=True)
                page = Mock()
                page.goto.return_value.status = status
                page.locator.return_value.first.wait_for.side_effect = (
                    cart_worker.Error("assente")
                )
                with (
                    patch.object(cart_worker, "state", return_value=found),
                    freno.turno_carrello(0) as turn,
                    self.assertRaises(cart_worker.Stop) as stop,
                ):
                    gate = cart_worker.Gate(Job(action="read"), turn)
                    cart_worker.visit(page, gate, cart_worker.CART)
                self.assertEqual(str(stop.exception) == freno.VERIFICA, blocked)
                self.assertEqual(bool(leggi_stato(self.folder)["fermo"]), blocked)
                if blocked:
                    evento = diagnostica.leggi(self.folder)[0]
                    self.assertEqual(evento["http"], status)
                    if "CAPTCHA" in found:
                        self.assertIn("controllo_robot", evento["segnali"])

    def test_a_page_that_never_loads_keeps_its_refusal(self):
        """Chrome scade a metà pagina e non restituisce la risposta: lo stato si è già visto."""
        for status, location, cause in (
            (429, None, "verifica"),
            (302, "/errors/validateCaptcha", "verifica"),
            (302, "/ap/signin", None),
            (200, None, "interrotta"),
        ):
            with self.subTest(status=status, location=location):
                (self.folder / "amazon-turno").unlink(missing_ok=True)
                page, response = Mock(), Mock(status=status)
                response.headers = {"location": location}
                response.request.frame.parent_frame = None

                def goto(*_, page=page, response=response, **__):
                    page.on.call_args.args[1](response)
                    raise cart_worker.Error("tempo scaduto")

                page.goto = goto
                with (
                    patch.object(
                        cart_worker, "state", return_value="Pagina non riconosciuta"
                    ),
                    freno.turno_carrello(0) as turn,
                    self.assertRaises(cart_worker.Stop),
                ):
                    gate = cart_worker.Gate(Job(action="read"), turn)
                    cart_worker.visit(page, gate, cart_worker.CART)
                state = leggi_stato(self.folder)
                self.assertEqual(state["causa"], cause if cause == "verifica" else None)
                self.assertIs(bool(state["in_corso"]), cause == "interrotta")

    def visit(self, page, found="Pagina non riconosciuta"):
        """Apre una pagina finta del carrello. found può cambiare a ogni lettura."""
        with (
            patch.object(cart_worker, "state", Mock(side_effect=found)),
            freno.turno_carrello(0) as turn,
        ):
            gate = cart_worker.Gate(Job(action="read"), turn)
            cart_worker.visit(page, gate, cart_worker.CART)

    def test_a_captcha_is_read_only_once(self):
        """Prima la seconda lettura, diversa, faceva dimenticare la verifica."""
        page = Mock(url=cart_worker.CART)
        page.goto.return_value.status = 200
        with self.assertRaisesRegex(cart_worker.Stop, "verifica"):
            self.visit(page, ["Verifica CAPTCHA richiesta", "Pagina non riconosciuta"])
        self.assertEqual(leggi_stato(self.folder)["causa"], "verifica")
        (self.folder / "amazon-turno").unlink()
        with (
            patch.object(cart_worker, "state", return_value="Verifica CAPTCHA") as read,
            freno.turno_carrello(0) as turn,
            self.assertRaises(cart_worker.Stop),
        ):
            gate = cart_worker.Gate(Job(action="read"), turn)
            cart_worker.visit(page, gate, cart_worker.CART)
        read.assert_called_once()

    def test_known_pages_do_not_stop_anyone(self):
        for status, found, error in (
            (200, "Sessione riconosciuta", None),
            (404, "Pagina non riconosciuta", None),
            (200, "Accesso non confermato", cart_worker.Error("assente")),
            (
                None,
                "Pagina Amazon non verificata",
                cart_worker.Error("net::ERR_NAME_NOT_RESOLVED"),
            ),
        ):
            with self.subTest(status=status, found=found):
                page = Mock(url=cart_worker.CART)
                page.goto.return_value.status = status
                if status is None:
                    page.goto.side_effect = error
                page.locator.return_value.first.wait_for.side_effect = error
                with contextlib.suppress(cart_worker.Stop):
                    self.visit(page, [found])
                with freno.turno_carrello(0):
                    pass

    def test_no_interruption_can_lose_a_refusal(self):
        """Interrompe il codice a ogni riga eseguita dopo l'arrivo di un rifiuto."""

        class Interrotto(BaseException):
            pass

        files = {freno.__file__, cart_worker.__file__}
        arrived = []

        def refused(status):
            response = Mock(status=status)
            response.headers = {}
            response.request.frame.parent_frame = None
            return response

        def navigation(status, found):
            page = Mock(url=cart_worker.CART)

            def goto(*_, **__):
                arrived.append(1)
                page.on.call_args.args[1](refused(status))
                return refused(status)

            page.goto = goto
            self.visit(page, [found])

        def sending():
            route, button = Mock(), Mock()
            route.request.method = "POST"
            route.request.url = "https://www.amazon.it" + cart_worker.ADD
            route.request.headers = {
                "content-type": "application/x-www-form-urlencoded"
            }
            amount = cart_worker.BASE + "[customerVisiblePrice][amount]"
            route.request.post_data = urlencode({amount: "6.64"})

            def fetch(**_):
                arrived.append(1)
                return refused(429)

            route.fetch = fetch
            job = Job(
                action="add",
                asin=ASINS[0],
                quantita=1,
                prezzo_massimo=999,
                venditore="Esempio",
            )
            with (
                freno.turno_carrello(0) as turn,
                patch.object(cart_worker, "allowed_post", return_value=True),
                patch.object(cart_worker, "read_cart", return_value=[]),
                patch.object(cart_worker, "offer", return_value=({}, button)),
            ):
                gate = cart_worker.Gate(job, turn)
                gate.price, gate.same_offer = "6.64", lambda _: True
                button.click = lambda **_: gate.route(route)
                cart_worker.execute(MagicMock(), gate)

        def public():
            def handler(_):
                arrived.append(1)
                return httpx.Response(503)

            async def main():
                async with CLIENT(transport=httpx.MockTransport(handler)) as client:
                    request = client.build_request("GET", "https://www.amazon.it/x")
                    await freno.invia(client, request)

            asyncio.run(main())

        for name, action in (
            ("stato 429", lambda: navigation(429, "Pagina non riconosciuta")),
            ("verifica nella pagina", lambda: navigation(200, "Verifica CAPTCHA")),
            ("invio", sending),
            ("ricerca pubblica", public),
        ):
            for kind in (Interrotto, KeyboardInterrupt, cart_worker.Error):
                stop_at = 0
                while True:
                    stop_at += 1
                    (self.folder / "amazon-turno").unlink(missing_ok=True)
                    arrived.clear()
                    lines = 0

                    def trace(frame, event, _, stop_at=stop_at, kind=kind):
                        nonlocal lines
                        if frame.f_code.co_filename not in files:
                            return None
                        if event == "line" and arrived:
                            lines += 1
                            if lines == stop_at:
                                raise kind("interrotto")
                        return trace

                    before = sys.gettrace()
                    sys.settrace(trace)
                    try:
                        action()
                    except (Interrotto, KeyboardInterrupt, cart_worker.Error):
                        pass
                    except (cart_worker.Stop, freno.Bloccato):
                        pass
                    finally:
                        sys.settrace(before)
                    # Senza turno, perché l'eccezione può tenere ancora aperto il file.
                    with (
                        self.subTest(name, kind=kind, riga=stop_at),
                        open(self.folder / "amazon-turno", "r+") as file,
                        self.assertRaises(freno.Bloccato),
                    ):
                        freno.Turno(file).controlla(limitata=False)
                    if lines < stop_at:
                        break
                self.assertGreater(stop_at, 10, name)

    def test_after_a_sent_change_the_result_stays_unknown(self):
        for error in (
            cart_worker.Stop(freno.VERIFICA),
            freno.Attesa(freno.DISCO),
            freno.Bloccato(),
            cart_worker.Error("chiuso"),
        ):

            def refused(page, gate, error=error):
                gate.sent = True
                raise error

            (self.folder / "amazon-turno").unlink(missing_ok=True)
            with patch.object(cart_worker, "execute", refused):
                job = Job(action="remove", asin=ASINS[0], quantita=1)
                reply = cart_worker.handle(job)
            self.assertEqual(reply["errore"], cart_worker.UNKNOWN["errore"])


class ListTests(unittest.IsolatedAsyncioTestCase):
    async def test_a_block_stops_the_whole_list(self):
        items = [
            cart.ArticoloLista(asin=a, prezzo_massimo=999, venditore="Esempio")
            for a in ASINS[:3]
        ]
        for error in (str(freno.Bloccato()), freno.OCCUPATO, freno.DISCO):
            with patch(
                "buywise.carrello.cart.submit", return_value={"errore": error}
            ) as submit:
                result = await cart.aggiungi_lista_al_carrello_amazon(items)
            submit.assert_awaited_once()
            self.assertEqual(result["avviso"], error)
            self.assertEqual(len(result["rimanenti"]), 3)

    async def test_a_refused_change_reports_why(self):
        items = [
            cart.ArticoloLista(asin=a, prezzo_massimo=999, venditore="Esempio")
            for a in ASINS[:3]
        ]
        reply = {**UNKNOWN, "motivo": freno.VERIFICA}
        with patch("buywise.carrello.cart.submit", return_value=reply) as submit:
            result = await cart.aggiungi_lista_al_carrello_amazon(items)
        submit.assert_awaited_once()
        self.assertEqual(result["motivo"], freno.VERIFICA)
        self.assertEqual((result["incerto"], len(result["rimanenti"])), (ASINS[0], 2))


class ParserTests(unittest.TestCase):
    def test_product_parser_uses_the_same_check(self):
        with self.assertRaises(freno.Bloccato):
            parse_product(CAPTCHA, ASINS[0], "IT")


class FalsoAllarmeTests(unittest.IsolatedAsyncioTestCase):
    def test_only_the_address_of_a_redirect_counts(self):
        site = "https://www.amazon.it"
        for location, cause in [
            ("/s?k=captcha", None),
            (f"{site}/s?k=/ap/signin", None),
            ("/errors/validateCaptcha?amzn=x", "verifica"),
            (f"{site}/errors/validateCaptcha", "verifica"),
            (f"{site}/ap/signin?openid=x", "accesso"),
            ("/gp/sign-in.html", "accesso"),
            ("https://[rotto/errors/validateCaptcha", "verifica"),
        ]:
            with self.subTest(location):
                self.assertEqual(freno.rifiuto(302, location, ""), cause)

    def test_product_named_like_the_sign_in_page(self):
        title = "<title>Amazon.it: Amazon Accedi</title>"
        product = title + '<span id="productTitle">Libro</span>'
        self.assertIsNone(freno.rifiuto(200, None, product))
        self.assertEqual(freno.rifiuto(200, None, title), "accesso")
        form = product + '<input id="ap_password">'
        self.assertEqual(freno.rifiuto(200, None, form), "accesso")

    """Una pagina che non esiste o una taglia che manca non sono un rifiuto."""

    MENU = '<a id="nav-link-accountList"></a>'

    async def apri(self, risposta):
        folder = freno_nuovo(self)
        transport = httpx.MockTransport(lambda _: risposta)
        async with httpx.AsyncClient(transport=transport) as client:
            request = client.build_request("GET", "https://www.amazon.it/dp/B000000044")
            try:
                await freno.invia(client, request)
            except freno.Bloccato:
                pass
        return leggi_stato(folder)

    async def test_normal_pages_do_not_stop(self):
        for nome, stato, html in (
            ("inesistente", 404, "<title>Ci dispiace</title>"),
            (
                "inesistente con 200",
                200,
                f"<title>Ci dispiace, non trovata</title>{self.MENU}",
            ),
            (
                "prodotto",
                200,
                "<title>Captcha: Amazon.it</title><p id='productTitle'>x",
            ),
        ):
            with self.subTest(nome):
                salvato = await self.apri(httpx.Response(stato, text=html))
                self.assertEqual((salvato["fermo"], salvato["in_corso"]), (0, 0))

    async def test_refusal_reason_is_saved(self):
        modulo = '<form action="/errors/validateCaptcha"></form>'
        for risposta, motivo in (
            (httpx.Response(503), "HTTP 503, dalla prima risposta"),
            (
                httpx.Response(200, text=modulo + self.MENU),
                "HTTP 200, dal contenuto, ",
            ),
        ):
            with self.subTest(motivo):
                salvato = await self.apri(risposta)
                self.assertGreater(salvato["fermo"], 0)
                self.assertTrue(salvato["motivo"].startswith(motivo), salvato)


if __name__ == "__main__":
    unittest.main()
