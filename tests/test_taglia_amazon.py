"""Prezzo Amazon della taglia chiesta. Schede sintetiche con la struttura letta il 27/12/2026."""

import json
import time
import unittest
from unittest.mock import patch

import httpx

from buywise.base import freno
from buywise.siti.amazon_product import parse_product, varianti
from buywise.vestiti import capi, outfit, taglia_amazon
from tests.test_ambiente import freno_nuovo, leggi_stato, scrivi_stato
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


class RicercaTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        taglia_amazon._ricordate.clear()
        self.folder = freno_nuovo(self)
        self.opened = []
        capi.fetch.__globals__["_ricordate"].clear()

    async def search(
        self, size="EUR 44", budget=None, prezzi=PREZZI, status=200, page=None
    ):
        def handler(request):
            if request.url.path.startswith("/dp/"):
                asin = request.url.path.split("/")[2]
                self.opened.append(asin)
                return httpx.Response(status, text=page or scheda(asin, prezzi=prezzi))
            return httpx.Response(200, text=RICERCA)

        transport = httpx.MockTransport(handler)
        async with httpx.AsyncClient(transport=transport) as client:
            filters = (None, None, "uomo", "scarpe", budget, None)
            with patch.dict("buywise.vestiti.capi.COUNTRIES", amazon="IT"):
                report, found = await capi.search(
                    client, ["adidas gazelle"], ["amazon"], size, filters
                )
        return report["amazon"], found["amazon"]

    async def test_missing_size_is_not_a_refusal(self):
        report, found = await self.search("EUR 48")
        self.assertEqual(found, [])
        self.assertIn("nota_taglia", report)
        self.assertNotIn("causa", report)
        self.assertNotIn("limite", report)
        report, _ = await self.search(status=404)
        self.assertNotIn("causa", report)
        self.assertEqual(leggi_stato(self.folder)["fermo"], 0)

    async def test_price_belongs_to_requested_size(self):
        _, ((item, fit),) = await self.search()
        self.assertEqual(str(item.url), "https://www.amazon.it/dp/B000000044")
        self.assertEqual((item.prezzo, item.taglia, fit), (13230, "44 EU", True))
        self.assertEqual(item.venditore, "Negozio 44")
        # L'arrivo della ricerca era quello di un'altra taglia.
        self.assertIsNone(item.arrivo_max)

    async def test_unreadable_size_is_not_offered(self):
        for prices, size in (
            (PREZZI | {"B000000044": None}, "44"),
            (PREZZI, "43"),
            (PREZZI, "45"),
        ):
            taglia_amazon._ricordate.clear()
            report, found = await self.search(size, prezzi=prices)
            self.assertEqual(found, [])
            self.assertIn("nota_taglia", report)

    def test_best_match_wins_whatever_the_order(self):
        group = {"dimensioni": ["size_name"], "valori": {"B000000001": ["32W"]}}
        for sizes in (["W32"], ["W32", "W32 L34"], ["W32 L34", "W32"]):
            rows = taglia_amazon.scegli(group, "B000000001", sizes, "uomo")
            self.assertEqual(rows, [("B000000001", "32W", True)])

    async def test_incomplete_variants_do_not_lose_other_shops(self):
        """Prima una scheda con un valore in meno faceva fallire tutta la ricerca."""
        for broken in (["Blu"], None, ["40 EU", None], "xx", [], {"a": 1}):
            with self.subTest(broken=broken):
                self.setUp()
                page = scheda("B000000040", mappa=MAPPA | {"B000000040": broken})
                _, found = await self.search(page=page)
                self.assertEqual(found, [])
        page = scheda("B000000040", mappa=MAPPA | {"B0000BLU45": ["45 EU"]})
        self.assertNotIn("B0000BLU45", varianti(page)["valori"])
        self.assertEqual(len(varianti(page)["valori"]), len(MAPPA) - 1)
        # Una sola alternativa difettosa non toglie le altre.
        self.setUp()
        real = scheda
        partial = MAPPA | {"B0000BLU45": ["45 EU"]}
        with patch(f"{__name__}.scheda", lambda asin, **_: real(asin, mappa=partial)):
            _, ((item, fit),) = await self.search()
        self.assertEqual((item.taglia, fit), ("44 EU", True))

    async def test_whole_tools_survive_an_incomplete_page(self):
        """Prima scheda Amazon incompleta, seconda valida, Vinted e Subito validi."""
        real = httpx.AsyncClient
        second = RICERCA.replace("B000000040", "B000000044")
        broken = MAPPA | {"B000000040": ["Marrone"]}

        def handler(request):
            host, path = request.url.host, request.url.path
            if host == "www.amazon.it" and path.startswith("/dp/"):
                asin = path.split("/")[2]
                page = scheda(asin, mappa=broken)
            elif host == "www.amazon.it":
                page = RICERCA + second
            elif host == "www.vinted.it":
                page = vinted_card(1, "Adidas gazelle", "44", "30.00", "32.00")
            elif host == "www.subito.it":
                page = subito_page(("Adidas gazelle 44", "", SHIPPED))
            else:
                return httpx.Response(404)
            return httpx.Response(200, text=page)

        def client(**_):
            return real(transport=httpx.MockTransport(handler))

        piece = outfit.Pezzo(
            nome="scarpe", ricerche=["adidas gazelle"], taglia="EUR 44", tipo="scarpe"
        )
        with (
            patch("httpx.AsyncClient", client),
            patch.dict("buywise.vestiti.capi.COUNTRIES", amazon="IT"),
        ):
            data, _ = await capi.trova_capi(
                ["adidas gazelle"], "uomo", "EUR 44", tipo="scarpe"
            )
            shops = {o["sito"] for o in data["offerte"]}
            self.assertEqual(shops, {"vinted", "subito", "amazon"})
            data, _ = await outfit.completa_outfit(
                [piece], "uomo", 30000, priorita="risparmio"
            )
            shops = {o["sito"] for o in data["pezzi"][0]["offerte"]}
            self.assertEqual(shops, {"vinted", "subito", "amazon"})

    async def test_going_back_to_the_first_page_keeps_its_data(self):
        """La 44 2/3 non è in vendita: vale la 44 aperta all'inizio, con i suoi dati."""
        page = RICERCA.replace("B000000040", "B000000044")
        prices = PREZZI | {"B000000447": None}
        with patch(f"{__name__}.RICERCA", page):
            _, ((item, fit),) = await self.search("44 2/3 / 44", prezzi=prices)
        self.assertEqual(str(item.url), "https://www.amazon.it/dp/B000000044")
        self.assertEqual((item.prezzo, item.taglia, fit), (13230, "44 EU", True))
        self.assertEqual(self.opened, ["B000000044", "B000000447"])

    async def test_budget_uses_the_real_price(self):
        self.assertEqual((await self.search(budget=10000))[1], [])
        self.assertEqual(len((await self.search(budget=13500))[1]), 1)

    async def test_a_block_is_declared_and_not_insisted_upon(self):
        captcha = '<form action="/errors_page/validateCaptcha"></form>'
        for answer in ({"page": captcha}, {"status": 503}):
            self.setUp()
            for _ in range(2):
                report, found = await self.search(**answer)
                self.assertEqual(found, [])
                self.assertTrue(report["limite"].startswith(freno.VERIFICA))
                self.assertEqual(report["causa"], "verifica")
                self.assertNotIn("nota_taglia", report)
            self.assertEqual(len(self.opened), 1)

    async def test_pages_per_minute_are_limited(self):
        # La ricerca è la quindicesima pagina, la prima scheda la sedicesima.
        used = [time.time()] * (freno.PER_MINUTO - 1)
        scrivi_stato(self.folder, aperture=used)
        report, _ = await self.search()
        self.assertTrue(report["controllo_parziale"])
        self.assertEqual(
            (report["limite"], report["causa"]), (freno.TROPPE, "limite_minuto")
        )
        self.assertEqual(self.opened, [])

    async def test_single_size_listing_needs_it_in_the_title(self):
        page = scheda("B000000040", mappa={}).replace('"size_name",', "")
        self.assertEqual((await self.search(page=page))[1], [])
        taglia_amazon._ricordate.clear()
        page = page.replace("Gazelle Indoor", "Gazelle Indoor 44 EU")
        _, ((item, fit),) = await self.search(page=page)
        self.assertEqual((item.prezzo, fit), (12000, True))

    async def test_without_size_nothing_is_opened(self):
        report, ((item, _),) = await self.search(size=None)
        self.assertEqual(item.prezzo, 9000)
        self.assertNotIn("schede_taglia", report)


if __name__ == "__main__":
    unittest.main()
