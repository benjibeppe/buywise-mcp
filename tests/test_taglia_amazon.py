"""Prezzo Amazon della taglia chiesta. Schede sintetiche con la struttura letta il 27/12/2026.

Il servizio del Mac è simulato: qui si prova che cosa BuyWise gli chiede e che cosa mostra.
Il servizio vero, sempre con pagine finte, è in test_variante_worker.py."""

import json
import os
import time
import unittest
from datetime import date
from unittest.mock import patch

import httpx

from buywise.base import freno
from buywise.carrello import consenso
from buywise.carrello.cart_bridge import UNAVAILABLE, UNKNOWN
from buywise.siti.amazon_product import parse_product, varianti
from buywise.vestiti import capi, outfit, taglia_amazon
from tests.test_ambiente import freno_nuovo, leggi_stato
from tests.test_capi import SHIPPED, subito_page, vinted_card

COLORE = "Marrone"
MAPPA = {
    "B000000040": ["40 EU", COLORE],
    "B000000044": ["44 EU", COLORE],
    "B000000447": ["44 2/3 EU", COLORE],
    "B0000BLU45": ["45 EU", "Blu"],
}
PREZZI = {
    "B000000040": "120.0",
    "B000000044": "132.29624139043798",
    "B000000447": "99.0",
    "B0000BLU45": "80.0",
}


def scheda(asin, mappa=MAPPA, prezzi=PREZZI):
    base = "items[0.base]"
    price = prezzi.get(asin)
    shown = f"{float(price):.2f} €".replace(".", ",") if price else ""
    form = f"""<div id="availability">Disponibilità immediata</div>
    <div id="merchantInfoFeature_feature_div"><a id="sellerProfileTriggerId">Negozio {asin[-2:]}</a></div>
    <form id="addToCart"><input name="ASIN" value="{asin}">
    <input name="{base}[asin]" value="{asin}">
    <input name="{base}[customerVisiblePrice][amount]" value="{price}">
    <input name="{base}[customerVisiblePrice][displayString]" value="{shown}">
    <input name="{base}[customerVisiblePrice][currencyCode]" value="EUR">
    <input type="submit" name="submit.add-to-cart"></form>"""
    return f"""<input id="ASIN" value="{asin}"><span id="productTitle">adidas Gazelle Indoor</span>
    <script type="text/javascript">var dataToReturn = {{
    "currentAsin" : "{asin}",
    "dimensions" : ["size_name","color_name"],
    "dimensionValuesDisplayData" : {json.dumps(mappa)},
    "dimensionsDisplayType" : [ "dropdown","dropdown", ],
    }};</script>{form if price else ""}"""


RICERCA = """<div data-component-type="s-search-result"><h2>adidas Gazelle Indoor</h2>
<a href="/dp/B000000040/ref=x"></a><span class="a-price"><span class="a-offscreen">90,00 €</span></span>
<div data-cy="delivery-recipe">Consegna GRATUITA lun 28 dic</div></div>"""


class VariantiTests(unittest.TestCase):
    def test_reads_javascript_block(self):
        group = varianti(scheda("B000000040"))
        self.assertEqual(group["dimensioni"], ["size_name", "color_name"])
        self.assertEqual(group["valori"], MAPPA)
        self.assertEqual(varianti("<p>")["valori"], {})

    def test_exact_size_and_same_colour(self):
        group = varianti(scheda("B000000040"))

        def pick(*sizes):
            rows = taglia_amazon.scegli(group, "B000000040", sizes, "uomo", True)
            return [asin for asin, *_ in rows]

        self.assertEqual(pick("EUR 44"), ["B000000044"])
        self.assertEqual(pick("44 2/3"), ["B000000447"])
        self.assertEqual(pick("45"), [])
        self.assertEqual(pick("44", "40"), ["B000000044", "B000000040"])

    def test_jeans_length(self):
        names = ["32W / 30L", "32W / 32L", "34W / 32L", "46W / 32L"]
        group = {
            "dimensioni": ["size_name"],
            "valori": {f"B00000000{n}": [name] for n, name in enumerate(names)},
        }

        def pick(size):
            rows = taglia_amazon.scegli(group, "B000000002", [size], "uomo")
            return [(name, fit) for _, name, fit in rows]

        self.assertEqual(pick("W32 L32"), [("32W / 32L", True)])
        # Senza lunghezza resta quella della scheda aperta.
        self.assertEqual(pick("W32")[0], ("32W / 32L", True))
        # Una conversione è solo da verificare e non arriva mai alla W46.
        self.assertTrue(all(fit is None for _, fit in pick("IT 48")))
        self.assertNotIn("46W / 32L", [name for name, _ in pick("IT 48")])

    def test_long_amount_must_match_displayed_price(self):
        html = scheda("B000000044")
        self.assertEqual(parse_product(html, "B000000044", "IT")["prezzo"], 13230)
        html = html.replace("132,30 €", "120,00 €")
        self.assertIsNone(parse_product(html, "B000000044", "IT")["prezzo"])

    def test_incomplete_rows_are_dropped_one_by_one(self):
        for broken in (["Blu"], None, ["40 EU", None], "xx", [], {"a": 1}):
            with self.subTest(broken=broken):
                page = scheda("B000000040", mappa=MAPPA | {"B0000BLU45": broken})
                values = varianti(page)["valori"]
                self.assertNotIn("B0000BLU45", values)
                self.assertEqual(len(values), len(MAPPA) - 1)

    def test_invalid_asin_does_not_spoil_map(self):
        page = scheda(NERA_42, mappa=SCARPE | {"broken": SCARPE[NERA_44]})
        self.assertEqual(varianti(page)["valori"], SCARPE)

    def test_best_match_wins_whatever_the_order(self):
        group = {"dimensioni": ["size_name"], "valori": {"B000000001": ["32W"]}}
        for sizes in (["W32"], ["W32", "W32 L34"], ["W32 L34", "W32"]):
            rows = taglia_amazon.scegli(group, "B000000001", sizes, "uomo")
            self.assertEqual(rows, [("B000000001", "32W", True)])


def ricerca(*righe):
    """Una pagina di risultati: ASIN, titolo e prezzo di una taglia qualsiasi."""
    return "".join(
        f"""<div data-component-type="s-search-result"><h2>{titolo}</h2>
        <a href="/dp/{asin}/ref=x"></a>
        <span class="a-price"><span class="a-offscreen">{prezzo}</span></span>
        <div data-cy="delivery-recipe">Consegna GRATUITA lun 28 dic</div></div>"""
        for asin, titolo, prezzo in righe
    )


GAZELLE = "adidas Gazelle Uomo"
NERA_42, NERA_44, BIANCA_44, BIANCA_42 = (
    f"B000000{n}" for n in ("N42", "N44", "W44", "W42")
)
NERA_44B = "B00000N44B"
SCARPE = {
    NERA_42: ["42 EU", "Core Black/White"],
    NERA_44: ["44 EU", "Core Black/White"],
    "B00000N447": ["44 2/3 EU", "Core Black/White"],
    BIANCA_44: ["44 EU", "White/Black"],
    BIANCA_42: ["42 EU", "White/Black"],
}


def letta(asin, mappa=SCARPE, prezzo=7490, **altro):
    """Ciò che il servizio restituisce per una scheda."""
    offerta = prezzo and {
        "titolo": GAZELLE,
        "prezzo": prezzo,
        "valuta": "EUR",
        "venditore": "Amazon",
        "condizione": "nuovo",
        "spedizione": {
            "spedizione": 0,
            "arrivo_max": "2026-12-31",
            "arrivo_fonte": "dichiarato",
        },
        "foto": f"https://m.media-amazon.com/images/I/{asin}.jpg",
    }
    return {
        "asin": asin,
        "dimensioni": ["size_name", "color_name"],
        "valori": mappa,
        "offerta": offerta or None,
    } | altro


class RicercaTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.folder = freno_nuovo(self)
        taglia_amazon._mappe.clear()
        capi.fetch.__globals__["_ricordate"].clear()
        self.enterContext(patch.dict("buywise.vestiti.capi.COUNTRIES", amazon="IT"))
        self.enterContext(patch.object(taglia_amazon, "submit", self.submit))
        self.support = self.enterContext(
            patch.object(taglia_amazon, "supporta", return_value=True)
        )
        consenso.imposta(True)
        self.jobs, self.public, self.pages = [], [], {}
        self.results = ricerca((NERA_42, GAZELLE, "59,00 €"))

    async def submit(self, job, tempo):
        self.jobs.append(job.asin)
        self.assertEqual(job.action, "variant_preview")
        self.assertLessEqual(tempo, taglia_amazon.TEMPO)
        self.assertLessEqual(job.scade, time.time() + tempo + 0.1)
        page = self.pages.get(job.asin, letta(job.asin))
        return page() if callable(page) else page

    def answer(self, request):
        host, path = request.url.host, request.url.path
        if host == "www.amazon.it":
            self.public.append(path)
            return httpx.Response(200, text=self.results)
        if host == "www.vinted.it":
            card = vinted_card(1, "Adidas gazelle nere", "44", "30.00", "32.00")
            return httpx.Response(200, text=card)
        if host == "www.subito.it":
            page = subito_page(("Adidas gazelle nere 44", "", SHIPPED))
            return httpx.Response(200, text=page)
        return httpx.Response(404)

    async def tool(self, call):
        capi.fetch.__globals__["_ricordate"].clear()
        real = httpx.AsyncClient
        with patch(
            "httpx.AsyncClient",
            lambda **_: real(transport=httpx.MockTransport(self.answer)),
        ):
            data, *_ = await call
        # Le schede pubbliche non si aprono mai, qualunque cosa succeda.
        self.assertFalse([p for p in self.public if "/dp/" in p])
        return data

    async def find(self, size="EUR 44", colour="nero", budget=8000, sites=("amazon",)):
        return await self.tool(
            capi.trova_capi(
                ["adidas gazelle"],
                "uomo",
                size,
                colore=colour,
                tipo="scarpe",
                budget=budget,
                priorita=budget and "risparmio",
                siti=list(sites),
            )
        )

    def outfit(self, *pieces, sites=("amazon",)):
        pieces = pieces or [
            outfit.Pezzo(
                nome="scarpe",
                ricerche=["adidas gazelle"],
                taglia="EUR 44",
                tipo="scarpe",
                colore="nero",
            )
        ]
        return self.tool(
            outfit.completa_outfit(
                list(pieces), "uomo", 8000, priorita="risparmio", siti=list(sites)
            )
        )

    def only_doubtful(
        self, data, code=NERA_42, price="Prezzo del 44 da verificare", motivo=None
    ):
        """Resta un link: nessun prezzo, arrivo o disponibilità di un'altra taglia."""
        self.assertEqual(data["offerte"], [])
        self.assertEqual(
            data["amazon_da_verificare"],
            [
                {
                    "titolo": GAZELLE,
                    "url": f"https://www.amazon.it/dp/{code}",
                    "prezzo": price,
                    **({"motivo": motivo} if motivo else {}),
                }
            ],
        )
        self.assertNotRegex(json.dumps(data, ensure_ascii=False), "59|28 dic|74,90")

    async def test_the_right_variant_and_nothing_else(self):
        """La ricerca mostra 59 € per la 42. La 44 nera ne costa 74,90."""
        data = await self.find()
        (offer,) = data["offerte"]
        self.assertEqual(offer["url"], f"https://www.amazon.it/dp/{NERA_44}")
        self.assertIn("74,90", json.dumps(offer, ensure_ascii=False))
        self.assertNotIn("59", json.dumps(data, ensure_ascii=False))
        self.assertNotIn("amazon_da_verificare", data)
        self.assertEqual(self.jobs, [NERA_42, NERA_44])
        # La memoria delle ricerche pubbliche non riceve il prezzo dell'account.
        public = capi.fetch.__globals__["_ricordate"]
        self.assertNotIn("7490", repr(public))

    async def test_offer_carries_the_variant_details(self):
        async with httpx.AsyncClient(
            transport=httpx.MockTransport(self.answer)
        ) as client:
            filters = ("nero", None, "uomo", "scarpe", 8000, None)
            _, found = await capi.search(
                client, ["adidas gazelle"], ["amazon"], "EUR 44", filters
            )
        ((item, fit),) = found["amazon"]
        self.assertEqual((item.prezzo, item.taglia, fit), (7490, "44 EU", True))
        self.assertEqual((item.venditore, item.condizione), ("Amazon", "nuovo"))
        self.assertEqual(item.arrivo_max, date(2026, 12, 31))
        self.assertIn(NERA_44, str(item.foto))

    async def test_first_page_already_right_is_opened_once(self):
        self.results = ricerca((NERA_44, GAZELLE, "59,00 €"))
        self.assertEqual(len((await self.find())["offerte"]), 1)
        self.assertEqual(self.jobs, [NERA_44])

    async def test_requested_colour_replaces_the_opened_one(self):
        self.results = ricerca((BIANCA_42, GAZELLE, "59,00 €"))
        (offer,) = (await self.find())["offerte"]
        self.assertIn(NERA_44, offer["url"])
        self.assertEqual(self.jobs, [BIANCA_42, NERA_44])

    async def test_ambiguous_or_missing_colour_is_not_confirmed(self):
        twice = SCARPE | {NERA_44B: ["44 EU", "Night Black"]}
        no_black = {k: v for k, v in SCARPE.items() if k != NERA_44}
        for colours, first in ((twice, BIANCA_42), (no_black, NERA_42)):
            with self.subTest(first=first):
                taglia_amazon._mappe.clear()
                self.jobs.clear()
                self.results = ricerca((first, GAZELLE, "59,00 €"))
                self.pages = {first: letta(first, colours)}
                self.only_doubtful(await self.find(), first)
                self.assertEqual(self.jobs, [first])

    async def test_colour_without_a_choice_must_be_in_the_title(self):
        sizes = {NERA_42: ["42 EU"], NERA_44: ["44 EU"]}
        for title, found in ((GAZELLE, 0), (GAZELLE + " Nere", 1)):
            with self.subTest(title=title):
                taglia_amazon._mappe.clear()
                pages = {a: letta(a, sizes, dimensioni=["size_name"]) for a in sizes}
                pages[NERA_44]["offerta"]["titolo"] = title
                self.pages = pages
                self.assertEqual(len((await self.find())["offerte"]), found)

    async def test_single_size_listing_needs_it_in_the_title(self):
        for title, found in ((GAZELLE + " nere", 0), (GAZELLE + " nere 44 EU", 1)):
            with self.subTest(title=title):
                page = letta(NERA_42, {}, dimensioni=[])
                page["offerta"]["titolo"] = title
                self.pages = {NERA_42: page}
                self.assertEqual(len((await self.find())["offerte"]), found)
                self.assertEqual(self.jobs[-1], NERA_42)

    async def test_what_is_not_verified_has_no_price(self):
        last = letta(NERA_44)
        no_seller = letta(NERA_44)
        no_seller["offerta"]["venditore"] = None
        swapped = SCARPE | {NERA_44: ["42 EU", "Core Black/White"]}
        for name, page in {
            "nessuna offerta": last | {"offerta": None},
            "senza venditore": no_seller,
            "Amazon è passata alla 42": letta(NERA_44, swapped),
            "variante non più in mappa": letta(NERA_44, {}),
        }.items():
            with self.subTest(name):
                taglia_amazon._mappe.clear()
                self.pages = {NERA_44: page}
                self.only_doubtful(await self.find(), NERA_44)
        for size, words in (("EUR 43", "del 43"), ("44 / 45", "delle taglie 44 / 45")):
            taglia_amazon._mappe.clear()
            self.pages = {NERA_42: letta(NERA_42, {})}
            price = f"Prezzo {words} da verificare"
            self.only_doubtful(await self.find(size), price=price)

    async def test_incomplete_map_does_not_prove_the_size_is_missing(self):
        self.pages = {NERA_42: letta(NERA_42, {NERA_42: SCARPE[NERA_42]})}
        data = await self.find()
        self.only_doubtful(data)
        self.assertNotIn("nota_taglia", data["siti"]["amazon"])

    async def test_uncertain_conversion_stays_to_verify(self):
        sizes = {NERA_42: ["32W / 32L", "Nero"], NERA_44: ["34W / 32L", "Nero"]}
        self.pages = {NERA_42: letta(NERA_42, sizes)}
        data = await self.tool(
            capi.trova_capi(["jeans"], "uomo", "IT 48", siti=["amazon"])
        )
        self.only_doubtful(data, price="Prezzo della taglia IT 48 da verificare")
        self.assertEqual(self.jobs, [NERA_42])

    async def test_over_budget_or_sold_out_is_never_proposed(self):
        self.pages = {NERA_44: letta(NERA_44, prezzo=8500)}
        data = await self.find()
        self.assertEqual(data["offerte"], [])
        self.assertNotIn("amazon_da_verificare", data)
        (extra,) = data["amazon_fuori_budget"]
        self.assertEqual(extra["prezzo"], "85,00 €")
        self.assertEqual(extra["taglia"], "44 EU")
        self.assertTrue(extra["url"].endswith(NERA_44))
        gruppo = await self.outfit()
        self.assertEqual(gruppo["pezzi"][0]["amazon_fuori_budget"], [extra])
        self.assertEqual(gruppo["pezzi"][0]["offerte"], [])
        self.assertNotIn("proposte", gruppo)
        self.pages = {NERA_44: letta(NERA_44, prezzo=None, esaurita=True)}
        data = await self.find()
        self.assertEqual(data["offerte"], [])
        self.assertNotIn("amazon_da_verificare", data)
        self.assertIn("non è disponibile", data["siti"]["amazon"]["nota_taglia"])

    async def test_fuori_budget_per_spedizione_minima(self):
        pagina = letta(NERA_44, prezzo=7900)
        pagina["offerta"]["spedizione"] = {"spedizione_da": 300}
        self.pages[NERA_44] = pagina
        data = await self.find()
        self.assertEqual(data["offerte"], [])
        (riga,) = data["amazon_fuori_budget"]
        self.assertEqual((riga["prezzo"], riga["minimo"]), ("79,00 €", "82,00 €"))

    async def test_price_of_another_size_does_not_exclude(self):
        self.results = ricerca((NERA_42, GAZELLE, "120,00 €"))
        self.assertEqual(len((await self.find())["offerte"]), 1)

    async def test_two_candidates_at_most_and_the_family_only_once(self):
        """Altri colori dello stesso modello non si riaprono e non si ripetono."""
        others = [f"B0000ALTR{n}" for n in range(7)]
        rows = [(a, f"adidas gazelle n{a[-1]} uomo", "59,00 €") for a in others]
        self.results = ricerca(
            (NERA_42, GAZELLE, "9,00 €"), (BIANCA_42, GAZELLE, "9,00 €"), *rows
        )
        self.pages = {NERA_44: letta(NERA_44, prezzo=9900)}
        self.pages |= {a: letta(a, {}, None) for a in others}
        data = await self.find()
        self.assertLessEqual(len(self.jobs), 4)
        links = [row["url"][-10:] for row in data["amazon_da_verificare"]]
        self.assertEqual(len(links), taglia_amazon.MOSTRATI)
        self.assertLessEqual(set(links), set(others))

    async def test_off_or_old_or_missing_service_still_answers(self):
        docker = patch.dict(os.environ, BUYWISE_DOCKER="1")
        for name, prepare, note in (
            ("spenta", lambda: consenso.imposta(False), taglia_amazon.SPENTA),
            ("versione vecchia", lambda: consenso.imposta(True), taglia_amazon.VECCHIO),
            (
                "container",
                lambda: self.enterContext(docker),
                taglia_amazon.NEL_CONTAINER,
            ),
        ):
            with self.subTest(name):
                prepare()
                self.support.return_value = name != "versione vecchia"
                data = await self.find(sites=("vinted", "subito", "amazon"))
                self.assertEqual(data["siti"]["amazon"]["nota_taglia"], note)
                self.assertEqual(
                    {o["sito"] for o in data["offerte"]}, {"vinted", "subito"}
                )
                self.assertEqual(len(data["amazon_da_verificare"]), 1)
                self.assertEqual(self.jobs, [])

    async def test_a_refusal_ends_the_amazon_path(self):
        """Prima o seconda pagina: nessun'altra apertura, gli altri siti restano."""
        second = ricerca(
            (NERA_42, GAZELLE, "59,00 €"), ("B0000ALTR1", GAZELLE, "50,00 €")
        )
        stop = {"errore": freno.VERIFICA, "causa": "verifica"}
        for refused, opened in ((NERA_42, 1), (NERA_44, 2)):
            for tool in (self.find, self.outfit):
                with self.subTest(refused=refused, tool=tool.__name__):
                    taglia_amazon._mappe.clear()
                    self.jobs.clear()
                    self.results, self.pages = second, {refused: stop}
                    data = await tool(sites=("vinted", "subito", "amazon"))
                    self.assertEqual(len(self.jobs), opened)
                    self.assertEqual(self.jobs[-1], refused)
                    part = data["pezzi"][0] if "pezzi" in data else data
                    shops = {o["sito"] for o in part["offerte"]}
                    self.assertEqual(shops, {"vinted", "subito"})
                    self.assertEqual(len(part["amazon_da_verificare"]), 2)
                    self.assertIn(freno.VERIFICA, json.dumps(data, ensure_ascii=False))

    async def test_after_a_refusal_other_pieces_do_not_try(self):
        self.pages = {NERA_42: {"errore": freno.VERIFICA, "causa": "verifica"}}
        piece = {"ricerche": ["adidas gazelle"], "taglia": "44", "tipo": "scarpe"}
        data = await self.outfit(
            outfit.Pezzo(nome="uno", **piece), outfit.Pezzo(nome="due", **piece)
        )
        self.assertEqual(self.jobs, [NERA_42])
        for group in data["pezzi"]:
            self.assertEqual(group["siti_senza_risposta"]["amazon"], freno.VERIFICA)

    async def test_outfit_counts_only_verified_prices(self):
        data = await self.outfit()
        ((offer,),) = [p["offerte"] for p in data["pezzi"]]
        self.assertIn(NERA_44, offer["url"])
        self.assertEqual(len(data["proposte"]), 1)
        consenso.imposta(False)
        data = await self.outfit()
        self.assertEqual(data["pezzi"][0]["offerte"], [])
        self.assertEqual(len(data["pezzi"][0]["amazon_da_verificare"]), 1)
        self.assertEqual(data["non_trovati"], ["scarpe"])
        self.assertNotIn("proposte", data)
        self.assertIn("amazon_da_verificare", data["come_mostrare"])

    async def test_tre_e_quattro_letture_in_venti_secondi(self):
        now = [0.0]
        self.enterContext(patch.object(taglia_amazon, "monotonic", lambda: now[0]))
        self.assertEqual(taglia_amazon.TEMPO, 20)
        altro = "B00000A042"
        ultima = "B00000A044"
        gruppo = {altro: SCARPE[NERA_42], ultima: SCARPE[NERA_44]}
        for tempi in ((4.4, 3.2, 3.8), (4.4,) * 4):
            taglia_amazon._mappe.clear()
            self.jobs.clear()
            now[0] = 0
            codice = ultima if len(tempi) == 3 else altro
            self.results = ricerca(
                (NERA_42, GAZELLE, "59,00 €"), (codice, GAZELLE, "59,00 €")
            )

            async def submit(job, tempo, tempi=tempi):
                ritardo = tempi[len(self.jobs)]
                self.assertGreaterEqual(tempo, ritardo)
                now[0] += ritardo
                self.jobs.append(job.asin)
                if job.asin in gruppo:
                    return letta(job.asin, gruppo)
                return letta(job.asin, prezzo=None)

            with patch.object(taglia_amazon, "submit", submit):
                data = await self.find()
            self.assertEqual(len(self.jobs), len(tempi))
            self.assertTrue(data["offerte"][0]["url"].endswith(ultima))

    async def test_outfit_rispetta_la_scadenza_condivisa(self):
        now = [0.0]
        self.enterContext(patch.object(outfit, "monotonic", lambda: now[0]))
        self.enterContext(patch.object(taglia_amazon, "monotonic", lambda: now[0]))

        def answer(request):
            now[0] += 34
            return httpx.Response(200, text=self.results)

        self.answer = answer

        async def submit(job, tempo):
            self.assertEqual(tempo, 6)
            now[0] += 4.4
            return await self.submit(job, tempo)

        with patch.object(taglia_amazon, "submit", submit):
            data = await self.outfit()
        self.assertEqual(self.jobs, [NERA_42])
        self.assertTrue(data["pezzi"][0]["amazon_da_verificare"])
        self.assertLessEqual(now[0], 40)

    async def test_time_out_keeps_what_was_already_read(self):
        """Tempo simulato: dopo la prima offerta, fuori budget, il servizio rallenta."""
        now = [1000.0]
        self.enterContext(patch.object(taglia_amazon, "monotonic", lambda: now[0]))

        def slow():
            now[0] += taglia_amazon.TEMPO - 1
            return letta(NERA_44)

        self.results = ricerca(
            (NERA_42, GAZELLE, "59,00 €"), ("B0000ALTR1", GAZELLE, "50,00 €")
        )
        self.pages = {NERA_44: slow}
        items = [await self.find(budget=None)]
        self.assertEqual(len(items[0]["offerte"]), 1)
        # Senza più tempo non si chiede altro al servizio, ma i link restano.
        taglia_amazon._mappe.clear()
        self.jobs.clear()
        self.pages = {
            NERA_42: lambda: (
                now.__setitem__(0, now[0] + taglia_amazon.TEMPO - 1),
                letta(NERA_42),
            )[1]
        }
        data = await self.find(budget=None)
        self.assertEqual(self.jobs, [NERA_42])
        self.assertEqual(data["siti"]["amazon"]["causa"], "timeout")
        self.assertEqual(data["siti"]["amazon"]["fase"], "prima_invio")
        self.assertEqual(data["amazon_da_verificare"][0]["url"][-10:], NERA_44)

    async def test_unclear_answers_are_not_repeated(self):
        for answer, cause in ((UNKNOWN, "servizio"), (UNAVAILABLE, "servizio")):
            with self.subTest(cause):
                self.jobs.clear()
                self.pages = {NERA_42: answer}
                data = await self.find()
                self.only_doubtful(data)
                self.assertEqual(data["siti"]["amazon"]["causa"], cause)
                if answer == UNKNOWN:
                    self.assertEqual(
                        data["siti"]["amazon"]["fase"], "esito_sconosciuto"
                    )
                self.assertEqual(self.jobs, [NERA_42])

    async def test_bad_asin_in_bridge_reply_does_not_lose_other_sites(self):
        self.pages[NERA_42] = letta(
            NERA_42, {NERA_42: SCARPE[NERA_42], "bad": SCARPE[NERA_44]}
        )
        data = await self.find(sites=("amazon", "vinted", "subito"))
        self.assertEqual({o["sito"] for o in data["offerte"]}, {"vinted", "subito"})
        self.assertEqual(self.jobs, [NERA_42])
        self.assertNotIn("bad", data["amazon_da_verificare"][0]["url"])

    async def test_frazione_non_conferma_il_prezzo_intero(self):
        self.pages[NERA_44] = letta(NERA_44)
        self.pages[NERA_44]["offerta"]["titolo"] += " 44⅔"
        self.only_doubtful(await self.find(), NERA_44, motivo="titolo_in_contrasto")

    async def test_avviso_per_il_titolo_di_altra_taglia(self):
        consenso.imposta(False)
        for titolo, avviso in (
            ("44 2/3 EU", True),
            ("44⅔", True),
            ("44 EU", False),
            ("JI2060", False),
            ("US 10 1/2", False),
            ("44 2/3 UK 10", True),
        ):
            self.results = ricerca((NERA_42, GAZELLE + " " + titolo, "59,00 €"))
            (link,) = (await self.find())["amazon_da_verificare"]
            self.assertEqual("avviso" in link, avviso)
            self.assertNotIn("59", link["prezzo"])

    async def test_elenco_taglie_non_esclude_il_44(self):
        titolo = GAZELLE + " 40 2/3 41 1/3 42 44 44 2/3"
        self.results = ricerca((NERA_42, titolo, "59,00 €"))
        self.pages[NERA_44] = letta(NERA_44)
        self.pages[NERA_44]["offerta"]["titolo"] = titolo
        dati = await self.find()
        self.assertEqual(dati["offerte"], [])
        (link,) = dati["amazon_da_verificare"]
        self.assertIn("più taglie", link["avviso"])

    async def test_rilettura_con_misura_us(self):
        self.pages[NERA_44] = letta(NERA_44)
        self.pages[NERA_44]["offerta"]["titolo"] += " EU 44 US 10 1/2"
        link = await self.scegli()
        self.pages[NERA_44]["offerta"]["titolo"] = GAZELLE + " US 10 1/2"
        self.assertTrue((await outfit.totale_outfit([link], 8000))["entro_budget"])

    async def test_motivo_della_scheda_finale(self):
        self.pages[NERA_44] = letta(NERA_44, prezzo=None, motivo="selezione_incompleta")
        (link,) = (await self.find())["amazon_da_verificare"]
        self.assertEqual(link["motivo"], "selezione_incompleta")
        self.assertTrue(link["url"].endswith(NERA_44))

    async def test_conflicting_title_does_not_get_a_price(self):
        self.pages[NERA_44] = letta(NERA_44)
        self.pages[NERA_44]["offerta"]["titolo"] += " 42 EU"
        self.only_doubtful(await self.find(), NERA_44, motivo="titolo_in_contrasto")

    async def test_timeout_stops_all_pieces(self):
        self.pages[NERA_42] = {
            "errore": "Attesa scaduta",
            "causa": "timeout",
            "fase": "attesa_risposta",
        }
        await self.outfit(
            *[
                outfit.Pezzo(nome=q, ricerche=[q], taglia="44", tipo="scarpe")
                for q in ("gazelle", "adidas")
            ]
        )
        self.assertEqual(self.jobs, [NERA_42])

    async def test_404_non_ferma_il_secondo_pezzo(self):
        def answer(request):
            if request.url.path != "/s":
                return httpx.Response(404)
            codice = NERA_44 if self.public else NERA_42
            self.public.append(request.url.path)
            return httpx.Response(200, text=ricerca((codice, GAZELLE, "59,00 €")))

        self.answer = answer
        self.pages[NERA_42] = {"errore": "Scheda rimossa", "causa": "scheda_assente"}
        await self.outfit(
            *[
                outfit.Pezzo(nome=q, ricerche=[q], taglia="44", tipo="scarpe")
                for q in ("gazelle", "adidas")
            ]
        )
        self.assertEqual(self.public, ["/s", "/s"])
        self.assertEqual(self.jobs, [NERA_42, NERA_44])

    async def test_refusal_skips_public_search_for_next_piece(self):
        self.pages[NERA_42] = {"errore": freno.VERIFICA, "causa": "verifica"}
        await self.outfit(
            *[
                outfit.Pezzo(nome=q, ricerche=[q], taglia="44", tipo="scarpe")
                for q in ("gazelle", "adidas")
            ]
        )
        self.assertEqual(self.public, ["/s"])

    async def test_consent_revoked_while_reading_discards_result(self):
        def revoke():
            consenso.imposta(False)
            return letta(NERA_44)

        self.pages[NERA_44] = revoke
        self.only_doubtful(await self.find(), NERA_44)

    async def test_one_page_budget_for_entire_outfit(self):
        def answer(request):
            rows = []
            for j in (1, 2):
                first = f"B0000{len(self.public)}{j}N42"
                last = first[:-1] + "4"
                group = {first: SCARPE[NERA_42], last: SCARPE[NERA_44]}
                self.pages[first] = letta(first, group)
                self.pages[last] = letta(last, group, prezzo=None)
                rows.append((first, GAZELLE, "50,00 €"))
            self.public.append(request.url.path)
            return httpx.Response(200, text=ricerca(*rows))

        self.answer = answer
        data = await self.outfit(
            *[
                outfit.Pezzo(nome=q, ricerche=[q], taglia="44", tipo="scarpe")
                for q in ("gazelle", "adidas")
            ]
        )
        self.assertEqual(len(self.jobs), 4)
        self.assertTrue(data["pezzi"][1]["amazon_da_verificare"])

    async def test_outfit_refreshes_account_offer_and_respects_revocation(self):
        outfit._visti.clear()
        self.addCleanup(outfit._visti.clear)
        data = await self.outfit()
        link = data["pezzi"][0]["offerte"][0]["url"]
        self.assertNotIn("7490", repr(outfit._visti))
        self.jobs.clear()
        self.pages[NERA_44] = letta(NERA_44, prezzo=7000)
        total = await outfit.totale_outfit([link], 8000)
        self.assertEqual(total["totale"], "70,00 €")
        self.assertEqual(self.jobs, [NERA_44])
        self.pages[NERA_44] = letta(NERA_44, SCARPE | {NERA_44: SCARPE[BIANCA_44]})
        with self.assertRaisesRegex(ValueError, "Variante"):
            await outfit.totale_outfit([link], 8000)
        self.jobs.clear()
        consenso.imposta(False)
        with self.assertRaises(ValueError):
            await outfit.totale_outfit([link], 8000)
        self.assertEqual(self.jobs, [])
        consenso.imposta(True)
        with (
            patch.object(outfit, "monotonic", return_value=time.monotonic() + 301),
            self.assertRaisesRegex(ValueError, "scaduto"),
        ):
            await outfit.totale_outfit([link], 8000)
        self.assertEqual(self.jobs, [])

    async def scegli(self, **pezzo):
        scarpe = outfit.Pezzo(
            nome="scarpe",
            ricerche=["adidas gazelle"],
            taglia="EUR 44",
            tipo="scarpe",
            colore="nero",
            **pezzo,
        )
        data = await self.outfit(scarpe)
        return data["pezzi"][0]["offerte"][0]["url"]

    async def test_2_condizione_cambiata_alla_rilettura(self):
        link = await self.scegli(condizione="nuovo")
        self.pages[NERA_44] = letta(NERA_44, prezzo=4000)
        self.pages[NERA_44]["offerta"]["condizione"] = "usato"
        with self.assertRaises(ValueError):
            await outfit.totale_outfit([link], 8000)

    async def test_condizione_scomparsa(self):
        link = await self.scegli(condizione="nuovo")
        self.pages[NERA_44] = letta(NERA_44)
        self.pages[NERA_44]["offerta"]["condizione"] = None
        with self.assertRaisesRegex(ValueError, "Condizione"):
            await outfit.totale_outfit([link], 8000)

    async def test_4_cinque_capi_amazon(self):
        link = []
        for n in range(5):
            asin = f"B00000CIN{n}"
            self.pages[asin] = letta(asin, {asin: ["44 EU", "Core Black/White"]})
            self.results = ricerca((asin, GAZELLE, "59,00 €"))
            link.append(await self.scegli())
        self.jobs.clear()
        with self.assertRaisesRegex(ValueError, "4"):
            await outfit.totale_outfit(link, 99999)
        self.assertEqual(self.jobs, [])  # Il limite si dice prima di leggere.
        await outfit.totale_outfit(link[:4], 99999)
        self.assertEqual(len(self.jobs), 4)

    async def test_5_dice_quale_capo_blocca_il_conto(self):
        link = await self.scegli()
        felpa = outfit.Pezzo(nome="felpa", ricerche=["felpa"], taglia="M")
        for spento in (False, True):
            consenso.imposta(not spento)
            self.pages[NERA_44] = {"errore": freno.VERIFICA, "causa": "verifica"}
            with (
                self.subTest(spento=spento),
                self.assertRaisesRegex(ValueError, NERA_44),
            ):
                await self.tool(
                    outfit.completa_outfit(
                        [felpa],
                        "uomo",
                        20000,
                        priorita="risparmio",
                        gia_scelti=[link],
                        siti=["vinted"],
                    )
                )

    async def test_6a_colore_solo_nel_titolo(self):
        taglie = {NERA_42: ["42 EU"], NERA_44: ["44 EU"]}
        self.pages = {a: letta(a, taglie, dimensioni=["size_name"]) for a in taglie}
        self.pages[NERA_44]["offerta"]["titolo"] = "adidas Gazelle Uomo Nere"
        link = await self.scegli()
        self.pages[NERA_44]["offerta"]["titolo"] = "adidas Gazelle Uomo Bianche"
        with self.assertRaises(ValueError):
            await outfit.totale_outfit([link], 8000)

    async def test_6b_taglia_solo_nel_titolo(self):
        scheda = letta(NERA_42, {NERA_42: ["Nero"]}, dimensioni=["color_name"])
        scheda["offerta"]["titolo"] = "adidas Gazelle Uomo nere 44 EU"
        self.pages = {NERA_42: scheda}
        link = await self.scegli()
        scheda["offerta"]["titolo"] = "adidas Gazelle Uomo nere"
        with self.assertRaises(ValueError):
            await outfit.totale_outfit([link], 8000)

    async def test_only_the_map_is_remembered(self):
        now = [1000.0]
        self.enterContext(patch.object(taglia_amazon, "monotonic", lambda: now[0]))
        await self.find()
        self.assertNotRegex(repr(taglia_amazon._mappe), "7490|Amazon|venditore")
        self.jobs.clear()
        # Il prezzo si rilegge sempre, la mappa vale 5 minuti.
        self.pages = {NERA_44: letta(NERA_44, prezzo=7000)}
        (offer,) = (await self.find())["offerte"]
        self.assertIn("70,00", json.dumps(offer, ensure_ascii=False))
        self.assertEqual(self.jobs, [NERA_44])
        self.jobs.clear()
        now[0] += taglia_amazon.RICORDA + 1
        await self.find()
        self.assertEqual(self.jobs, [NERA_42, NERA_44])

    async def test_without_size_nothing_is_opened(self):
        data = await self.find(size="qualsiasi")
        self.assertIn("59,00", json.dumps(data["offerte"], ensure_ascii=False))
        self.assertEqual(self.jobs, [])
        self.assertEqual(leggi_stato(self.folder)["fermo"], 0)


class ColoreTests(unittest.TestCase):
    def test_only_the_main_colour_counts(self):
        for wanted, name, same in (
            ("nero", "Core Black/White", True),
            ("nero", "White/Black", False),
            ("nero", "Cblack Ftwwht", False),
            ("blu", "Blu scuro", True),
            ("blu scuro", "Blu", False),
            ("blu navy", "Navy", True),
        ):
            with self.subTest(wanted=wanted, name=name):
                self.assertIs(capi.colore_principale(wanted, name), same)


if __name__ == "__main__":
    unittest.main()
