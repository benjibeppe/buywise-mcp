"""Risposte artificiali. Nessun accesso ad Amazon."""

import gzip
import json
import unittest
from unittest.mock import patch

import httpx

from buywise import server
from buywise.base import diagnostica, freno
from buywise.ricerca import markets
from buywise.vestiti import capi, outfit
from tests.test_ambiente import freno_nuovo, leggi_stato


class DiagnosticaTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.folder = freno_nuovo(self)
        self.richieste = []
        self.enterContext(patch.object(markets, "_ricordate", {}))
        self.risposta = httpx.Response(503)
        client = httpx.AsyncClient

        def rispondi(request):
            self.richieste.append(request.url.host)
            if request.url.host == "www.amazon.it":
                return self.risposta
            return httpx.Response(200, text="")

        self.enterContext(
            patch(
                "httpx.AsyncClient",
                lambda **_: client(transport=httpx.MockTransport(rispondi)),
            )
        )

    async def test_costume_e_fermo_locale(self):
        self.risposta = httpx.Response(
            503,
            text="SEGRETO",
            headers={
                "Set-Cookie": "id=SEGRETO",
                "Retry-After": "1800",
                "X-Test": "SEGRETO",
            },
        )
        dati = await server.cerca("SEGRETO", siti=["vinted", "subito", "amazon"])
        rapporto = dati["riepilogo_ricerca"]
        for sito in ("vinted", "subito"):
            self.assertEqual(rapporto["siti"][sito], ["ha risposto"])
        log = rapporto["log_amazon"]
        self.assertEqual(log["http"], 503)
        self.assertIn("sconosciuto", log["interpretazione"])
        self.assertEqual(log["aperture_buywise_60s_inclusa_questa"], 1)
        self.assertEqual(log["operazione"], "ricerca")
        self.assertEqual(log["retry_after_s"], 1800)
        self.assertEqual(log["non_riprovare_prima_di"], log["fine_fermo_locale"])
        self.assertEqual(leggi_stato(self.folder)["durata"], 1800)
        self.assertNotIn("SEGRETO", json.dumps(rapporto))
        self.assertNotIn("SEGRETO", (self.folder / diagnostica.NOME).read_text())
        altro = await server.cerca("altro", siti=["amazon"])
        self.assertIn("fermo locale", altro["riepilogo_ricerca"]["siti"]["amazon"][0])
        self.assertEqual(altro["riepilogo_ricerca"]["log_amazon"], log)
        self.assertEqual(self.richieste.count("www.amazon.it"), 1)
        self.assertEqual(server.blocchi_amazon()["blocchi"], [log])

    async def test_indizi_gzip_e_ricerche_vestiti(self):
        class Corpo(httpx.AsyncByteStream):
            async def __aiter__(self):
                yield gzip.compress(b'<form action="/errors/validateCaptcha">')

        self.risposta = httpx.Response(
            503, stream=Corpo(), headers={"Content-Encoding": "gzip"}
        )
        dati = await capi.trova_capi(["vampiro"], "uomo", "L", siti=["amazon"])
        pezzo = outfit.Pezzo(nome="costume", ricerche=["vampiro"], taglia="L")
        completo = await outfit.completa_outfit(
            [pezzo], "uomo", 5000, priorita="equilibrio", siti=["amazon"]
        )
        for ricerca in (dati, completo):
            log = ricerca[0]["riepilogo_ricerca"]["log_amazon"]
            self.assertEqual(log["segnali"], ["modulo_captcha"])
        self.assertEqual(len(self.richieste), 1)

    async def test_registro_guasto_non_impedisce_il_fermo(self):
        (self.folder / diagnostica.NOME).write_text("rotto")
        self.risposta = httpx.Response(429)
        dati = await server.cerca("prova", siti=["amazon"])
        log = dati["riepilogo_ricerca"]["log_amazon"]
        self.assertIn("avviso", log)
        self.assertIn("troppe richieste", log["interpretazione"])
        self.assertTrue(leggi_stato(self.folder)["fermo"])
        self.assertIn("errore", server.blocchi_amazon())

    async def test_carrello_e_limite_storico(self):
        with patch.object(diagnostica, "STORICO", 2):
            for stato in (403, 429, 503):
                with freno.turno_carrello(0) as turno:
                    turno.prossima()
                    turno.ferma(http=stato)
                (self.folder / "amazon-turno").unlink()
            self.assertEqual(
                [x["http"] for x in server.blocchi_amazon()["blocchi"]], [503, 429]
            )

    async def test_cache_anche_nel_primo_minuto(self):
        from buywise.base.schede import riepilogo_siti

        with patch.object(
            markets, "_fetch", return_value=([unittest.mock.Mock()], {"http": 200})
        ):
            await markets.fetch(None, "vinted", "vampiro")
            _, stato = await markets.fetch(None, "vinted", "vampiro")
        dati = riepilogo_siti(
            [("vinted", stato), ("amazon", {"causa": "timeout", "limite": "timeout"})]
        )
        self.assertEqual(
            dati["riepilogo_ricerca"]["siti"]["vinted"], ["risultati in memoria"]
        )

    async def test_corpo_troncato_e_data_http(self):
        self.risposta = httpx.Response(
            403,
            text="Access denied" + " " * diagnostica.LIMITE + "validateCaptcha",
            headers={"Retry-After": "malformato"},
        )
        dati = await server.cerca("prova", siti=["amazon"], esteso=True)
        log = dati["riepilogo_ricerca"]["log_amazon"]
        self.assertEqual(log["corpo"], "parziale")
        self.assertEqual(log["segnali"], ["accesso_negato"])
        self.assertNotIn("retry_after_s", log)
        self.assertEqual(diagnostica.attesa("Thu, 01 Jan 1970 00:01:00 GMT", 10), 50)

    async def test_lettura_fallita_e_storico_mcp(self):
        class Rotto(httpx.AsyncByteStream):
            async def __aiter__(self):
                yield b""
                raise httpx.ReadError("SEGRETO")

        self.risposta = httpx.Response(503, stream=Rotto())
        dati = await server.cerca("prova", siti=["amazon"])
        log = dati["riepilogo_ricerca"]["log_amazon"]
        self.assertEqual(log["corpo"], "lettura non riuscita")
        self.assertEqual(log["http"], 503)
        self.assertTrue(leggi_stato(self.folder)["fermo"])
        strumenti = {t.name: t for t in await server.mcp.list_tools()}
        attributi = strumenti["blocchi_amazon"].annotations
        self.assertTrue(attributi.readOnlyHint)
        self.assertFalse(attributi.openWorldHint)
        self.assertEqual(server.blocchi_amazon()["blocchi"], [log])

    async def test_prima_interruzione_e_fermo(self):
        for errore in (httpx.ReadTimeout, httpx.RemoteProtocolError):
            with self.subTest(errore):

                class Rotto(httpx.AsyncByteStream):
                    async def __aiter__(self, errore=errore):
                        yield b"inizio"
                        raise errore("dato privato")

                self.risposta = httpx.Response(200, stream=Rotto())
                dati = await server.cerca("prova", siti=["amazon"])
                log = dati["riepilogo_ricerca"]["log_amazon"]
                self.assertIn("interrotta", log["interpretazione"])
                self.assertEqual(dati["siti"]["amazon"]["causa"], "interrotta")
                self.assertNotIn("dato privato", json.dumps(dati))
                (self.folder / "amazon-turno").unlink()

    async def test_registro_incompleto_non_perde_gli_altri_siti(self):
        await server.cerca("esempio", siti=["amazon"])
        dati = diagnostica.leggi(self.folder)[0]
        (self.folder / diagnostica.NOME).write_text(
            json.dumps([{"fine_fermo": dati["fine_fermo"]}])
        )
        r = await server.cerca("esempio", siti=["vinted", "amazon"])
        self.assertIn("vinted", r["siti"])
        self.assertTrue(r["siti"]["amazon"]["fermo_attivo"])
        self.assertNotIn("log_amazon", r["riepilogo_ricerca"])

    async def test_indizi_prima_della_scadenza(self):
        import asyncio

        class Lento(httpx.AsyncByteStream):
            async def __aiter__(self):
                yield b'<form action="validateCaptcha">'
                await asyncio.sleep(5)

        self.risposta = httpx.Response(503, stream=Lento())
        log = (await server.cerca("esempio", siti=["amazon"]))["riepilogo_ricerca"][
            "log_amazon"
        ]
        self.assertEqual(
            (log["corpo"], log["segnali"]), ("parziale", ["modulo_captcha"])
        )

    async def test_retry_condiviso_e_permessi(self):
        import time

        for docker, retry, durata, modo in (
            (False, 5, 900, 0o600),
            (True, 3600, 3600, 0o644),
            (True, 999999, 86400, 0o644),
        ):
            with (
                self.subTest(retry),
                patch.object(freno, "in_docker", return_value=docker),
            ):
                self.risposta = httpx.Response(503, headers={"Retry-After": str(retry)})
                await server.cerca("test", siti=["amazon"])
                self.assertEqual(
                    (self.folder / diagnostica.NOME).stat().st_mode & 0o777, modo
                )
                t = leggi_stato(self.folder)["fermo"]
                with (
                    patch.object(time, "time", return_value=t + durata - 1),
                    self.assertRaises(freno.Bloccato),
                    freno.turno_carrello(0),
                ):
                    self.fail("fermo non rispettato")
                (self.folder / "amazon-turno").unlink()

    async def test_ricerca_amazon_it_con_prezzo_inglese(self):
        from tests.test_taglia_amazon import RICERCA

        self.risposta = httpx.Response(200, text=RICERCA.replace("90,00 €", "€4.99"))
        dati = await server.cerca("prova", siti=["amazon"], esteso=True)
        self.assertEqual(dati["siti"]["amazon"]["offerte"][0]["prezzo"], 499)
        self.assertNotIn("riepilogo_ricerca", dati)
        self.assertFalse((self.folder / diagnostica.NOME).exists())
        self.risposta = httpx.Response(200, text=RICERCA.replace("90,00 €", "$4.99"))
        dati = await server.cerca("altra", siti=["amazon"])
        self.assertEqual(dati["siti"]["amazon"]["causa"], "lettura")
        self.assertIn("riepilogo_ricerca", dati)

    async def test_pagine_riconosciute_vuote_e_parziali(self):
        from tests.test_taglia_amazon import RICERCA

        rotta = RICERCA.replace("a-offscreen", "altra-classe")
        for i, (html, quante, report) in enumerate(
            (
                ("", 0, True),
                ("<p>Nessun risultato per abc</p>", 0, False),
                (RICERCA.replace("90,00 €", "Non disponibile"), 0, False),
                (rotta, 0, True),
                (RICERCA + rotta * 3, 1, True),
                (RICERCA, 1, False),
            )
        ):
            with self.subTest(i=i):
                self.risposta = httpx.Response(200, text=html)
                d = await server.cerca(f"prova {i}", siti=["amazon"])
                self.assertEqual(len(d["siti"]["amazon"]["offerte"]), quante)
                self.assertEqual("riepilogo_ricerca" in d, report)
                if report and not quante:
                    self.assertTrue(
                        d["riepilogo_ricerca"]["ricerca_manuale"].startswith(
                            "https://www.amazon.it/s?"
                        )
                    )
        self.assertFalse((self.folder / diagnostica.NOME).exists())

    async def test_reindirizzamento_non_seguito(self):
        self.risposta = httpx.Response(
            302, headers={"Location": "https://altro.invalid/"}
        )
        d = await server.cerca("prova", siti=["amazon"])
        self.assertEqual(d["siti"]["amazon"]["causa"], "reindirizzamento")
        self.assertEqual(self.richieste, ["www.amazon.it"])
        self.assertNotIn("altro.invalid", json.dumps(d))

    async def test_migliaia_inglesi_nella_ricerca(self):
        from tests.test_taglia_amazon import RICERCA

        for prezzo, atteso in (
            ("€1,299.00", [129900]),
            ("€1,29.00", []),
            ("1.299,00 €", [129900]),
        ):
            self.risposta = httpx.Response(200, text=RICERCA.replace("90,00 €", prezzo))
            d = await server.cerca(prezzo, siti=["amazon"], esteso=True)
            self.assertEqual(
                [x["prezzo"] for x in d["siti"]["amazon"]["offerte"]], atteso
            )
