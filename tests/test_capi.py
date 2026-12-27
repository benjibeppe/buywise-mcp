"""Test offline della ricerca di capi. Annunci e foto sintetici."""

import io
import json
import unittest
from unittest.mock import patch

import httpx
from bs4 import BeautifulSoup
from PIL import Image as Picture

from buywise import server
from buywise.base.offers import Offer
from buywise.ricerca import markets
from buywise.siti.subito import subito
from buywise.vestiti import capi
from tests.test_ambiente import freno_nuovo


def jpeg(size=(60, 80)):
    output = io.BytesIO()
    Picture.new("RGB", size, "white").save(output, "JPEG")
    return output.getvalue()


def vinted_card(number, title, size, price="10.00", total="11.20"):
    return f"""<div><img src="https://images1.vinted.net/{number}.webp">
    <a href="/items/{number}-capo?referrer=catalog" aria-labelledby="t{number}">
    <span id="t{number}">{title}, brand: Levi's, condizioni: Ottime, taglia: {size}, {price} €, {total} €</span></a></div>"""


def subito_page(*rows):
    items = [
        {
            "subject": title,
            "body": body,
            "urls": {
                "default": f"https://www.subito.it/abbigliamento-accessori/capo-{n}.htm"
            },
            "images": [{"cdnBaseUrl": f"https://images.sbito.it/{n}"}],
            "geo": {"town": {"value": "Novara"}},
            "features": {
                key: {"values": [{"value": value}]} for key, value in features.items()
            },
        }
        for n, (title, body, features) in enumerate(rows, 1)
    ]
    state = {"items": {"originalList": items}}
    data = {"props": {"pageProps": {"initialState": state}}}
    return f'<script id="__NEXT_DATA__" type="application/json">{json.dumps(data)}</script>'


SHIPPED = {
    "/price": "15 €",
    "/item_condition": "Come nuovo - perfetto o ricondizionato",
    "/item_shippable": "Sì",
    "/item_shipping_buyer_protection_cost": "1,95 €",
    "/item_shipping_cost_tuttosubito": "2,39 €",
}


class SizeTests(unittest.TestCase):
    def check(self, wanted, size, title="Capo"):
        item = Offer(titolo=title, url="https://example.org/", prezzo=1, taglia=size)
        return capi.size_match(wanted, item)

    def test_sizes(self):
        for wanted, size, title, expected in [
            # La lunghezza chiesta manca: non è una conferma.
            ("W32 L32", "IT 42 | W32", "Jeans", None),
            ("32x32", "IT 42 | W32", "Jeans W32 L32", True),
            ("W32 L32", "IT 42 | W32", "Jeans W32 L36", False),
            ("W32", "31", "Jeans", False),
            ("W32 L32", "IT 42 | W32", "Jeans L32", True),
            ("32", "IT 42 | W32", "Jeans", True),
            ("W32", "M", "Jeans", None),
            ("W32", "M", "Jeans W32L30", True),
            ("M", "M", "Maglione", True),
            ("M", "L", "Maglione", False),
            ("M", None, "Maglione tg. M", True),
            ("M", None, "Maglione", None),
            ("46", "IT 46", "Giacca", True),
            ("IT 46", "IT 48", "Giacca", False),
            ("XXL", "2XL", "Felpa", True),
            ("46", None, "Giacca anni 90", None),
        ]:
            with self.subTest(wanted=wanted, size=size, title=title):
                self.assertIs(self.check(wanted, size, title), expected)


class ChoiceTests(unittest.TestCase):
    def test_alternative_sizes(self):
        for text, expected in [
            ("M / L", ["M", "L"]),
            ("M/L", ["M", "L"]),
            ("M, L o XL", ["M", "L", "XL"]),
            ("IT 48 W32", ["IT 48 W32"]),
            ("W32/L32", ["W32/L32"]),
            ("36,5", ["36,5"]),
            ("EUR 42 / EUR 43", ["EUR 42", "EUR 43"]),
        ]:
            with self.subTest(text=text):
                self.assertEqual(capi.alternative(text), expected)
        for size, expected in [("M", True), ("L", True), ("S", False), (None, None)]:
            item = Offer(titolo="Maglia", url="https://e.org/", prezzo=1, taglia=size)
            self.assertIs(capi.size_match("M / L", item, "uomo"), expected)

    def test_budget_range(self):
        for args, expected in [
            ((3500, "circa"), (2625, 4025)),
            ((20000, "almeno"), (20000, None)),
            ((30000, "massimo", "qualita"), (18000, 30000)),
            ((30000, "massimo", "risparmio"), (None, 30000)),
            ((None,), (None, None)),
        ]:
            with self.subTest(args=args):
                self.assertEqual(capi.fascia(*args), expected)
        with self.assertRaisesRegex(ValueError, "chiedi all'utente"):
            capi.fascia(30000)

    def test_free_description(self):
        self.assertEqual(
            capi.dettagli_stile("La voglio oversize e streetwear"), ["oversize"]
        )
        self.assertEqual(capi.dettagli_stile("non troppo larga, non skinny"), [])

    def test_worn_items_only_matter_for_quality(self):
        for state, expected in [("Buone", 1), ("Molto buone", 0), ("Ottime", 0)]:
            item = Offer(titolo="M", url="https://e.org/", prezzo=1, dettagli=state)
            self.assertEqual(capi.usura(item, "qualita"), expected)
            self.assertEqual(capi.usura(item, "risparmio"), 0)
        item = Offer(titolo="M", url="https://e.org/", prezzo=1, dettagli="Danneggiato")
        self.assertEqual(capi.usura(item, None), 2)


class PlanTests(unittest.TestCase):
    def test_colors_accept_gender_and_plural(self):
        for text, expected in [
            ("bianco", [12]),
            ("Bianca", [12]),
            ("bianchi", [12]),
            ("nera", [1]),
            ("rosa", [5, 24]),
            ("rosso", [7]),
            ("blu", [9]),
            ("blu scuro", [27, 9]),
            ("oro", [14]),
            ("fantasia a fiori", []),
        ]:
            with self.subTest(text=text):
                self.assertEqual(capi._color_ids(text), expected)

    def test_vinted_uses_filters_and_others_use_words(self):
        args = ("jeans dritti", "bianco", "cotone", "uomo", "vestiti", 4050)
        plan = capi._plan("vinted", *args)
        self.assertEqual(plan["query"], "jeans dritti")
        for pair in [
            ("catalog[]", 2050),
            ("color_ids[]", 12),
            ("material_ids[]", 44),
            ("price_to", 41),
        ]:
            self.assertIn(pair, plan["extra"])
        plan = capi._plan("subito", *args)
        self.assertEqual(plan["query"], "jeans dritti cotone bianco")
        self.assertEqual(plan["extra"], [("pe", 41)])
        shade = capi._plan("subito", "maglione", "blu scuro", *args[2:])
        self.assertEqual(shade["query"], "maglione cotone blu")

    def test_unknown_filters_become_words(self):
        plan = capi._plan(
            "vinted", "camicia", "a righe", "popeline", None, "vestiti", None
        )
        self.assertEqual(plan["query"], "camicia a righe popeline")
        self.assertEqual(plan["extra"], [("catalog[]", 4), ("catalog[]", 2050)])


class SubitoTests(unittest.TestCase):
    def parse(self, *rows):
        return list(subito(BeautifulSoup(subito_page(*rows), "html.parser")))

    def test_condition_costs_and_size(self):
        shipped, pickup = self.parse(
            ("Jeans", "Vendo tg. W32 L30 come nuovi", SHIPPED),
            (
                "Giacca",
                "",
                {
                    "/price": "20 €",
                    "/item_condition": "Nuovo - mai usato in confezione originale",
                    "/item_shippable": "No",
                    "/fashion/size": "IT 46",
                },
            ),
        )
        self.assertEqual(shipped.condizione, "usato")
        self.assertEqual((shipped.commissioni, shipped.spedizione_da), (195, 239))
        self.assertIsNone(shipped.totale)
        self.assertEqual(shipped.minimo, 1934)
        self.assertEqual(shipped.taglia, "W32 L30")
        self.assertEqual((pickup.condizione, pickup.taglia), ("nuovo", "IT 46"))
        self.assertIn("solo ritiro a mano a Novara", pickup.dettagli)

    def test_malformed_rows_are_skipped(self):
        rows = self.parse(("Senza prezzo", "", {}), ("Jeans", "", SHIPPED))
        self.assertEqual([r.titolo for r in rows], ["Jeans"])


class DetailTests(unittest.TestCase):
    def test_gallery_without_avatar(self):
        url = "https://www.vinted.it/items/1-capo"
        first, second, avatar = (
            f"https://images1.vinted.net/t/{name}/f800/1.webp"
            for name in ("prima", "seconda", "avatar")
        )
        product = {
            "@type": "Product",
            "name": "Capo",
            "image": first,
            "color": "Bianco",
            "offers": {"url": url, "priceCurrency": "EUR", "price": 7},
        }
        html = f"""<script type="application/ld+json">{json.dumps(product)}</script>
        <img data-testid="item-photo-1--img" src="{first}">
        <img data-testid="item-photo-2--img" src="{second}">
        <img src="{avatar}"><div itemprop="material">Denim</div>"""
        result = markets.parse_detail(html, url)
        self.assertEqual(result["foto"], [first, second])
        self.assertEqual(
            result["dichiarato"], {"colore": "Bianco", "materiale": "Denim"}
        )


class WishTests(unittest.TestCase):
    def test_score(self):
        for wishes, title, score in (
            (["baggy"], "Jeans gamba larga", 1),
            (["baggy"], "Pantaloni wide leg", 1),
            (["baggy"], "Jeans skinny", -2),
            (["baggy"], "Felpa taglia large", 0),
            (["vita alta", "coulisse"], "High waist con coulisse", 2),
            (["tasche laterali"], "Pantaloni con tasche", 0),
            (["strappi"], "Jeans senza strappi", 0),
            (["strappi"], "Jeans strappati", 1),
        ):
            with self.subTest(title=title):
                self.assertEqual(capi._wish_score(wishes, title), score)


class RelevanceTests(unittest.TestCase):
    def test_garment_type_counts_more(self):
        queries = ["pantaloni tuta gamba dritta", "pantaloni felpa"]
        self.assertGreater(
            capi._missing_words(queries, "Felpa poncho messicano"),
            capi._missing_words(queries, "Pantalone Nike grigio"),
        )


class SearchTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        freno_nuovo(self)
        markets._ricordate.clear()

    def client(self, seen):
        def handler(request):
            seen.append(request.url)
            if request.url.host == "www.vinted.it":
                page = vinted_card(1, "Jeans 501 bianchi", "IT 42 | W32")
                page += vinted_card(2, "Jeans 501 bianchi", "IT 46 | W36")
                page += vinted_card(3, "Jeans 501 neri", "IT 42 | W32", "5.00", "5.95")
                page += vinted_card(4, "Jeans 501", "M")
                return httpx.Response(200, text=page)
            if request.url.host == "www.subito.it":
                row = ("Jeans 501 donna W32", "", SHIPPED)
                return httpx.Response(200, text=subito_page(row))
            if request.url.host in ("images1.vinted.net", "images.sbito.it"):
                return httpx.Response(200, content=jpeg())
            return httpx.Response(403)

        return httpx.AsyncClient(transport=httpx.MockTransport(handler))

    async def search(self, genere="indifferente", taglia="qualsiasi", **kwargs):
        seen = []
        with patch(
            "buywise.vestiti.capi.httpx.AsyncClient", return_value=self.client(seen)
        ):
            result = await capi.trova_capi(["jeans 501"], genere, taglia, **kwargs)
        return result, seen

    async def test_filters_order_and_sheet(self):
        (data, sheet), _ = await self.search(
            colore="bianco", taglia="W32", genere="uomo"
        )
        urls = [o["url"].split("/")[-1] for o in data["offerte"]]
        self.assertEqual(urls, ["1-capo", "3-capo", "4-capo"])
        self.assertEqual([o["n"] for o in data["offerte"]], [1, 2, 3])
        self.assertIn("da verificare", data["offerte"][2]["taglia"])
        self.assertIn("come_mostrare", data)
        self.assertNotIn("foto", data["offerte"][0])
        with Picture.open(io.BytesIO(sheet.data)) as picture:
            self.assertEqual(picture.format, "JPEG")

    async def test_budget_keeps_unknown_shipping(self):
        (data, _), _ = await self.search(
            budget=1000, priorita="risparmio", siti=["vinted"]
        )
        (row,) = data["offerte"]
        self.assertEqual(row["prezzo"], "5,95 €")
        self.assertEqual(row["spedizione"], "non dichiarata")

    async def test_around_a_price_drops_what_is_too_cheap(self):
        (data, _), seen = await self.search(
            budget=1200, budget_tipo="circa", siti=["vinted"], stile="boxy oversize"
        )
        self.assertEqual({o["prezzo"] for o in data["offerte"]}, {"11,20 €"})
        self.assertIn("tra 9,00 € e 13,80 €", data["nota_budget"])
        self.assertEqual(data["stile_richiesto"], "boxy oversize")
        first = next(u for u in seen if u.host == "www.vinted.it")
        self.assertEqual(
            (first.params["price_from"], first.params["price_to"]), ("7", "14")
        )

    async def test_nothing_near_the_price_is_declared(self):
        (data, _), _ = await self.search(
            budget=9000, budget_tipo="circa", siti=["vinted"]
        )
        self.assertTrue(data["offerte"])
        self.assertIn("Nessun annuncio adatto da 67,50 €", data["nota_budget"])
        (data,), _ = await self.search(
            budget=9000, budget_tipo="almeno", siti=["vinted"]
        )
        self.assertEqual(data["offerte"], [])
        self.assertIn("Nessun annuncio adatto da 90,00 €", data["nota_budget"])

    async def test_used_only_skips_amazon(self):
        (data, _), seen = await self.search(condizione="usato")
        self.assertIn("limite", data["siti"]["amazon"])
        self.assertNotIn("www.amazon.it", {u.host for u in seen})

    async def test_only_chosen_site_with_favourite_detail(self):
        _, seen = await self.search(siti=["vinted"], piace=["baggy"])
        self.assertEqual(
            {u.host for u in seen}, {"www.vinted.it", "images1.vinted.net"}
        )
        queries = [u.params["search_text"] for u in seen if u.host == "www.vinted.it"]
        self.assertCountEqual(queries, ["jeans 501 baggy", "jeans 501"])

    async def test_unwanted_detail_is_dropped(self):
        (data, _), _ = await self.search(siti=["vinted"], evita=["neri"])
        self.assertEqual(len(data["offerte"]), 3)

    async def test_genre_and_size_are_required(self):
        tools = {t.name: t for t in await server.mcp.list_tools()}
        required = tools["trova_capi"].inputSchema["required"]
        self.assertCountEqual(required, ["ricerche", "genere", "taglia"])

    async def test_no_results_has_no_sheet(self):
        result, _ = await self.search(siti=["amazon"], condizione="usato")
        self.assertEqual(len(result), 1)

    async def test_photos_only_from_known_hosts(self):
        client = self.client(seen := [])
        for url in (
            None,
            "http://images1.vinted.net/1",
            "https://127.0.0.1/1",
            "https://images1.vinted.net.example.com/1",
            "https://images1.vinted.net:8443/1",
        ):
            self.assertIsNone(await capi._photo(client, url))
        self.assertFalse(seen)

    def test_broken_photo_does_not_stop_the_sheet(self):
        sheet = capi.contact_sheet([None, b"no", jpeg()], ["1", "2", "3"])
        self.assertTrue(sheet.data)

    async def test_general_search_with_budget(self):
        with patch("buywise.server.httpx.AsyncClient", return_value=self.client([])):
            result = await server.cerca(
                "jeans 501", condizione="usato", budget=2000, siti=["subito"]
            )
        (row,) = result["siti"]["subito"]["offerte"]
        self.assertEqual(row["prezzo"], "da 19,34 €")
        self.assertEqual(row["spedizione"], "da 2,39 €, inclusa")
        self.assertNotIn("foto", row)

    async def test_tools_are_read_only(self):
        tools = {t.name: t for t in await server.mcp.list_tools()}
        for name in ("trova_capi", "foto_annuncio"):
            self.assertTrue(tools[name].annotations.readOnlyHint)


class RigheRotteTests(unittest.TestCase):
    """Un annuncio malformato non fa perdere gli altri."""

    def read(self, site, html):
        broken = []
        soup = BeautifulSoup(html, "html.parser")
        return list(markets.PARSERS[site](soup, "IT", scarti=broken)), broken

    def test_vinted_bad_photo_loses_only_the_photo(self):
        html = vinted_card(1, "Uno", "M") + vinted_card(2, "Due", "M").replace(
            "https://images1.vinted.net/2.webp", "data:image/gif;base64,R0"
        )
        items, broken = self.read("vinted", html + vinted_card(3, "Tre", "M"))
        self.assertEqual([i.titolo for i in items], ["Uno", "Due", "Tre"])
        self.assertEqual([bool(i.foto) for i in items], [True, False, True])
        self.assertEqual(broken, [])

    def test_vinted_bad_price_loses_only_that_listing(self):
        bad = vinted_card(2, "Due", "M", total="5.00.00")
        html = vinted_card(1, "Uno", "M") + bad + vinted_card(3, "Tre", "M")
        items, _ = self.read("vinted", html)
        self.assertEqual([i.titolo for i in items], ["Uno", "Tre"])

    def test_subito_empty_row_is_skipped(self):
        page = subito_page(*[(t, "", SHIPPED) for t in ("Uno", "Due", "Tre")])
        soup = BeautifulSoup(page, "html.parser")
        data = json.loads(soup.script.string)
        rows = data["props"]["pageProps"]["initialState"]["items"]["originalList"]
        rows[1] = None
        rows[2]["images"] = [None]
        html = f'<script id="__NEXT_DATA__">{json.dumps(data)}</script>'
        items, broken = self.read("subito", html)
        self.assertEqual([i.titolo for i in items], ["Uno", "Tre"])
        self.assertIsNone(items[1].foto)
        self.assertEqual(len(broken), 1)

    def test_amazon_unreadable_price_is_counted(self):
        def card(asin, price):
            return f"""<div data-component-type="s-search-result"><h2>Mouse</h2>
            <a href="/dp/{asin}"></a><span class="a-price">
            <span class="a-offscreen">{price}</span></span></div>"""

        html = card("B000000001", "7,53 €") + card("B000000002", "7 o 8 €")
        items, broken = self.read("amazon", html + card("B000000003", "9,00 €"))
        self.assertEqual([i.prezzo for i in items], [753, 900])
        self.assertEqual(len(broken), 1)


class ColoriCompostiTests(unittest.TestCase):
    def test_every_colour_matches_itself(self):
        for name in capi.VINTED_COLORS:
            for color in (name, name + "o"):
                wanted = set(capi._color_ids(color))
                if wanted:
                    with self.subTest(color):
                        found = capi._title_colors(f"Giacca {color} taglia M")
                        self.assertTrue(wanted & found)

    def test_compound_colours(self):
        for wanted, title, same in [
            ("verde militare", "Giacca verde militare", True),
            ("blu navy", "Giacca blu navy", True),
            ("blu chiaro", "Jeans blu chiaro", True),
            ("blu", "Giacca blu navy", True),
            ("blu navy", "Giacca verde scuro", False),
            ("nero", "Giacca verde militare", False),
            ("blu navy", "Jeans blu chiaro", False),
        ]:
            with self.subTest(wanted=wanted, title=title):
                match = set(capi._color_ids(wanted)) & capi._title_colors(title)
                self.assertIs(bool(match), same)


if __name__ == "__main__":
    unittest.main()
