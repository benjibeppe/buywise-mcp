"""Test offline. HTML di esempio sintetico, nessuna richiesta ai marketplace."""

import json
import unittest
from datetime import date
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import httpx
from bs4 import BeautifulSoup
from pydantic import ValidationError

from buywise import server
from buywise.base.offers import Offer, cents, select
from buywise.base.regions import REGIONS, load_config, parse_money
from buywise.ricerca import markets
from buywise.siti.amazon import amazon
from tests.test_ambiente import freno_nuovo

VINTED = """<a href="/items/123-mouse?referrer=catalog" aria-labelledby="titolo">
<span id="titolo">Mouse, brand: Logitech, condizioni: Buone, 58.00 €, 61.60 €</span></a>"""
URL = "https://www.vinted.it/items/123-mouse"


def offer(price=1000, **kwargs):
    return Offer(titolo="Mouse", url=URL, prezzo=price, **kwargs)


def product(**kwargs):
    row = {
        "url": URL,
        "priceCurrency": "EUR",
        "price": 58,
        "itemCondition": "NewCondition",
        "availability": "https://schema.org/InStock",
    }
    row.update(kwargs)
    data = json.dumps({"@type": "Product", "name": "Mouse", "offers": row})
    return f'<script type="application/ld+json">{data}</script>'


class ConfigTests(unittest.TestCase):
    source = Path(__file__).parents[1] / "buywise/domains.toml"

    def test_domain_config(self):
        config = load_config(self.source)
        self.assertEqual(config["regions"]["IT"]["amazon"], "www.amazon.it")

    def test_old_personal_copy_still_loads(self):
        old = self.source.read_text(encoding="utf-8").replace(
            "[regions.IT]\n", '[regions.IT]\nvecchio_id = 8\nvecchio = "www.example.org"\n'
        )
        old += '\n[search.vecchio]\npath = "/"\nparam = "q"\n'
        with TemporaryDirectory() as folder:
            path = Path(folder) / "domains.toml"
            path.write_text(old, encoding="utf-8")
            self.assertEqual(load_config(path), load_config(self.source))

    def test_reject_invalid_marketplace_domains(self):
        original = self.source.read_text(encoding="utf-8")
        self.assertIn("www.amazon.it", original)
        with TemporaryDirectory() as folder:
            path = Path(folder) / "domains.toml"
            for value in [
                "localhost",
                "127.0.0.1",
                "8.8.8.8",
                "::1",
                "www.amazon.it/search",
                "https://www.amazon.it/",
            ]:
                with self.subTest(value=value):
                    path.write_text(
                        original.replace("www.amazon.it", value), encoding="utf-8"
                    )
                    with self.assertRaises(ValueError):
                        load_config(path)


class RegionTests(unittest.TestCase):
    def test_prices_by_region(self):
        examples = {
            "IT": "1.234,56 €",
            "DE": "1.234,56 €",
            "ES": "1.234,56 €",
            "FR": "1 234,56 €",
            "GB": "£1,234.56",
            "US": "$1,234.56",
            "CA": "$1,234.56",
            "AU": "$1,234.56",
        }
        for country, text in examples.items():
            with self.subTest(country=country):
                amount = parse_money(text, country)
                self.assertIs(type(amount), int)
                self.assertEqual(amount, 123456)

    def test_currency_mismatch(self):
        for country, text in [
            ("DE", "$10.00"),
            ("IT", "£10.00"),
            ("FR", "$10.00"),
            ("ES", "£10.00"),
            ("GB", "$10.00"),
            ("US", "10,00 €"),
            ("CA", "£10.00"),
            ("AU", "10,00 €"),
        ]:
            with self.subTest(country=country), self.assertRaises(ValueError):
                parse_money(text, country)

    def test_amazon_us(self):
        self.assertEqual(REGIONS["US"].amazon, "www.amazon.com")
        html = """
        <div data-component-type="s-search-result">
          <h2>Mouse</h2><a href="/dp/B123456789?ref=search"></a>
          <div class="a-price"><span class="a-offscreen">$39.99</span></div>
        </div>"""
        (item,) = amazon(BeautifulSoup(html, "html.parser"), country="US")
        self.assertEqual(str(item.url), "https://www.amazon.com/dp/B123456789")
        self.assertEqual((item.prezzo, item.valuta), (3999, "USD"))

    def test_no_comparison_across_currencies(self):
        for currency in ["EUR", "GBP", "AUD", "CAD"]:
            with self.subTest(currency=currency):
                offers = [
                    offer(valuta=code, commissioni=0, spedizione=0)
                    for code in ("USD", currency)
                ]
                with self.assertRaises(ValueError):
                    server.confronta(offers)


class ComparisonTests(unittest.TestCase):
    def test_prices(self):
        for text, value in [
            ("1.234,56 €", 123456),
            ("1.234 €", 123400),
            ("€ 0,01", 1),
            ("58.00 €", 5800),
            ("50 €", 5000),
        ]:
            with self.subTest(text=text):
                self.assertEqual(cents(text), value)
        for text in ["10 - 50 €", "da 5 €", "123,4", "$10", "-5", ""]:
            with self.subTest(text=text), self.assertRaises(ValueError):
                cents(text)

    def test_strict_cents(self):
        for price in [True, -1, "100", 0.5]:
            with self.subTest(price=price), self.assertRaises(ValidationError):
                offer(price)

    def test_unknown_costs_are_never_free(self):
        offers = [
            offer(1, spedizione=0),
            offer(2, commissioni=0),
            offer(100, commissioni=0, spedizione=0),
        ]
        result = server.confronta(offers)
        self.assertEqual([x["totale"] for x in result["offerte"]], [100, None, None])
        self.assertEqual(len(server.confronta(offers, budget=100)["offerte"]), 1)
        self.assertNotIn("differenza_nuovo_meno_usato", result)

    def test_savings_only_on_complete_offers(self):
        offers = [
            offer(
                5000, variante="S", condizione="nuovo", commissioni=0, spedizione=500
            ),
            offer(
                3000, variante="S", condizione="usato", commissioni=200, spedizione=599
            ),
            offer(10, variante="S", condizione="usato", spedizione=0),
        ]
        self.assertEqual(server.confronta(offers)["differenza_nuovo_meno_usato"], 1701)
        offers[0].variante = "L"
        self.assertNotIn("differenza_nuovo_meno_usato", server.confronta(offers))

    def test_condition_deadline_variant_and_availability(self):
        deadline = date(2030, 1, 1)
        offers = [
            offer(),
            offer(disponibile=False),
            offer(condizione="usato", variante="S", consegna_entro=deadline),
            offer(condizione="nuovo", variante="L", consegna_entro=date(2030, 1, 2)),
        ]
        self.assertEqual(len(select(offers)["offerte"]), 3)
        for kwargs in [
            {"condition": "usato"},
            {"deadline": deadline},
            {"variant": "S"},
        ]:
            with self.subTest(kwargs=kwargs):
                rows = select(offers, **kwargs)["offerte"]
                self.assertEqual([r["variante"] for r in rows], ["S"])


class ParserTests(unittest.TestCase):
    def parse(self, site, html):
        return list(markets.PARSERS[site](BeautifulSoup(html, "html.parser")))

    def test_vinted(self):
        (item,) = self.parse("vinted", VINTED)
        self.assertEqual(
            (str(item.url), item.prezzo, item.commissioni, item.condizione),
            (URL, 5800, 360, "usato"),
        )
        self.assertIsNone(item.totale)
        sized = VINTED.replace("Buone", "Buone, taglia: IT 42 | W32")
        (jeans,) = self.parse("vinted", sized)
        self.assertEqual(jeans.prezzo, item.prezzo)
        self.assertEqual(jeans.commissioni, item.commissioni)
        self.assertEqual(jeans.condizione, "usato")
        self.assertEqual(jeans.dettagli, "Buone, taglia: IT 42 | W32")
        (new,) = self.parse("vinted", VINTED.replace("Buone", "Nuovo con cartellino"))
        self.assertEqual(new.condizione, "nuovo")

    def test_subito(self):
        (item,) = self.parse(
            "subito",
            """
        <article><a aria-label="Mouse" href="https://www.subito.it/pc/mouse-123.htm"></a>
        <p class="index-module_price__x">50 €</p> + 3,70 € Protezione Acquisti</article>""",
        )
        self.assertEqual((item.prezzo, item.commissioni), (5000, 370))
        self.assertIsNone(item.condizione)

    def test_amazon_excludes_struck_price(self):
        (item,) = self.parse(
            "amazon",
            """
        <div data-component-type="s-search-result"><h2>Mouse</h2><a href="/dp/B123456789?x"></a>
        <div class="a-price a-text-price"><span class="a-offscreen">60,00 €</span></div>
        <div class="a-price"><span class="a-offscreen">39,99 €</span></div></div>""",
        )
        self.assertEqual(item.prezzo, 3999)
        self.assertEqual(str(item.url), "https://www.amazon.it/dp/B123456789")

    def test_delivery_floor_is_not_a_quote(self):
        html = product() + "61,60 € incl. la commissione Vinted Spedizione da 0,00 €"
        result = markets.parse_detail(html, URL)
        item = result["offerta"]
        self.assertTrue(item["disponibile"])
        self.assertEqual((item["condizione"], item["commissioni"]), ("nuovo", 360))
        self.assertIsNone(item["spedizione"])
        self.assertIsNone(item["consegna_entro"])
        self.assertIn("Spedizione da 0,00 €", result["indicazioni_non_garantite"])

    def test_broken_metadata_is_skipped(self):
        broken = '<script type="application/ld+json">{rotto</script>'
        result = markets.parse_detail(broken + product(), URL)
        self.assertEqual(result["offerta"]["prezzo"], 5800)

    def test_incomplete_product_data(self):
        """Un blocco senza offerta o con campi vuoti non nasconde quello buono."""

        def block(**data):
            row = {"@type": "Product", "name": "x", **data}
            return f'<script type="application/ld+json">{json.dumps(row)}</script>'

        good = {"url": URL, "price": "10.00", "priceCurrency": "EUR"}
        for broken in (
            {},
            {"offers": None},
            {"offers": []},
            {"offers": [good, good]},
            {"offers": {**good, "price": None}},
        ):
            with self.subTest(broken=broken):
                html = block(**broken)
                with self.assertRaisesRegex(ValueError, "non verificabile"):
                    markets.parse_detail(html, URL)
                item = markets.parse_detail(html + product(), URL)["offerta"]
                self.assertEqual(item["prezzo"], 5800)
        other = {**good, "priceCurrency": "USD"}
        empty = {**good, "itemCondition": None, "availability": None}
        result = markets.parse_detail(
            block(offers=[other, empty], description=None, image=[None]), URL
        )
        self.assertEqual(result["offerta"]["prezzo"], 1000)
        self.assertIsNone(result["offerta"]["condizione"])
        self.assertEqual(result["foto"], [])

    def test_broken_photos_do_not_lose_the_listing(self):
        photo = "https://example.org/a"
        for image, expected in [
            (1, []),
            ({"url": photo}, [photo]),
            ([{"contentUrl": photo}, None, "non un link"], [photo]),
        ]:
            data = {
                "@type": "Product",
                "name": "Mouse",
                "image": image,
                "offers": {"url": URL, "priceCurrency": "EUR", "price": 12},
            }
            html = f'<script type="application/ld+json">{json.dumps(data)}</script>'
            with self.subTest(image=image):
                result = markets.parse_detail(html, URL)
                self.assertEqual(result["offerta"]["prezzo"], 1200)
                self.assertEqual(result["foto"], expected)

    def test_wrong_product_or_currency(self):
        for html in [product(url=URL + "-altro"), product(priceCurrency="USD")]:
            with self.assertRaises(ValueError):
                markets.parse_detail(html, URL)


class VerificaTests(unittest.IsolatedAsyncioTestCase):
    async def fetch(self, text):
        transport = httpx.MockTransport(lambda _: httpx.Response(200, text=text))
        async with httpx.AsyncClient(transport=transport) as client:
            return await markets.fetch(client, "vinted", "robot", fresco=True)

    async def test_robot_check_is_not_an_empty_result(self):
        for title, cause in (
            ("Just a moment...", "verifica"),
            ("Captcha", "verifica"),
            ("Robot aspirapolvere | Vinted", None),
            ("Vinted", None),
        ):
            with self.subTest(title):
                items, status = await self.fetch(f"<title>{title}</title>")
                self.assertEqual((items, status.get("causa")), ([], cause))


class ServerTests(unittest.IsolatedAsyncioTestCase):
    def client(self, calls, data=None):
        def handler(request):
            calls.append(request)
            return httpx.Response(200, json=data)

        return httpx.AsyncClient(transport=httpx.MockTransport(handler))

    def setUp(self):
        freno_nuovo(self)
        markets._ricordate.clear()

    async def test_isolated_failures_and_duplicates(self):
        def handler(request):
            if request.url.host == "www.vinted.it":
                return httpx.Response(200, text=VINTED * 2)
            return httpx.Response(503)

        client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
        with patch("buywise.server.httpx.AsyncClient", return_value=client):
            result = await server.cerca("mouse", siti=["amazon", "vinted"], limite=5)
        sites = result["siti"]
        self.assertEqual(sites["amazon"]["http"], 503)
        self.assertFalse(sites["amazon"]["offerte"])
        (item,) = sites["vinted"]["offerte"]
        self.assertEqual(item["prezzo"], "61,60 €")
        self.assertNotIn("verifica", item)

    async def test_reject_arbitrary_urls_before_network(self):
        with patch("buywise.ricerca.markets.httpx.AsyncClient") as client:
            for url in [
                "http://localhost/",
                URL + "?x=1",
                "https://www.vinted.it.example.com/items/1",
            ]:
                with self.assertRaises(ValueError):
                    await server.verifica(url)
            client.assert_not_called()

    async def test_query_constraints(self):
        for query in (" ", "x" * 151):
            with self.assertRaises(ValueError):
                await server.cerca(query)

    async def test_undeclared_condition_is_listed_apart(self):
        def handler(request):
            card = """<div data-component-type="s-search-result"><h2>Mouse Alfa</h2>
            <a href="/dp/B000000001"></a><span class="a-price">
            <span class="a-offscreen">10,00 €</span></span></div>"""
            return httpx.Response(200, text=card)

        for wanted in ("nuovo", None):
            markets._ricordate.clear()
            client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
            with patch("buywise.server.httpx.AsyncClient", return_value=client):
                result = await server.cerca("mouse", wanted, siti=["amazon"])
            amazon = result["siti"]["amazon"]
            with self.subTest(wanted=wanted):
                self.assertEqual(len(amazon["offerte"]), 0 if wanted else 1)
                self.assertEqual(
                    len(amazon.get("da_verificare", [])), int(bool(wanted))
                )

    def test_cart_rules_come_first_and_nothing_is_cut(self):
        """Alcune app tagliano le istruzioni: a 4.096 caratteri, o già dopo circa 470."""
        text = server.mcp.instructions.strip()
        self.assertLess(len(text), 3950)
        for rule in ("ordini, checkout o pagamenti", "aspetta", "non ripetere"):
            self.assertIn(rule, text[:460])

    def test_server_never_listens_to_the_network(self):
        for host, docker, good in [
            ("", "", True),
            ("127.0.0.1", "", True),
            ("0.0.0.0", "", False),
            ("192.168.1.5", "", False),
            ("0.0.0.0", "1", True),
            ("0.0.0.0", "0", False),
            ("0.0.0.0", "false", False),
        ]:
            env = {"BUYWISE_HOST": host, "BUYWISE_DOCKER": docker}
            with self.subTest(env), patch.dict("os.environ", env):
                if good:
                    self.assertEqual(server.indirizzo(), host or "127.0.0.1")
                else:
                    with self.assertRaises(SystemExit):
                        server.indirizzo()

    async def test_mcp_read_only_tools(self):
        tools = {t.name: t for t in await server.mcp.list_tools()}
        for name in ("cerca", "confronta", "verifica"):
            self.assertTrue(tools[name].annotations.readOnlyHint)


if __name__ == "__main__":
    unittest.main()
