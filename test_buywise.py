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

import markets
import server
from connectors.amazon import amazon
from offers import Offer, cents, select
from regions import REGIONS, load_config, parse_money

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
    source = Path(__file__).with_name("domains.toml")

    def test_domain_config(self):
        config = load_config(self.source)
        self.assertEqual(config["regions"]["IT"]["amazon"], "www.amazon.it")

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

    def test_ebay_rejects_price_ranges(self):
        html = """<li class="s-card"><a href="https://www.ebay.it/itm/123?tracking=1"></a>
        <div class="s-card__title">Mouse</div><div class="s-card__price">EUR 30,00</div></li>"""
        (item,) = self.parse("ebay", html)
        self.assertEqual(
            (str(item.url), item.prezzo), ("https://www.ebay.it/itm/123", 3000)
        )
        self.assertFalse(self.parse("ebay", html.replace("30,00", "30,00 - 50,00")))

    def test_delivery_floor_is_not_a_quote(self):
        html = product() + "61,60 € incl. la commissione Vinted Spedizione da 0,00 €"
        result = markets.parse_detail(html, URL)
        item = result["offerta"]
        self.assertTrue(item["disponibile"])
        self.assertEqual((item["condizione"], item["commissioni"]), ("nuovo", 360))
        self.assertIsNone(item["spedizione"])
        self.assertIsNone(item["consegna_entro"])
        self.assertIn("Spedizione da 0,00 €", result["indicazioni_non_garantite"])

    def test_wrong_product_or_currency(self):
        for html in [product(url=URL + "-altro"), product(priceCurrency="USD")]:
            with self.assertRaises(ValueError):
                markets.parse_detail(html, URL)


class ServerTests(unittest.IsolatedAsyncioTestCase):
    async def test_isolated_failures_and_duplicates(self):
        def handler(request):
            if request.url.host == "www.vinted.it":
                return httpx.Response(200, text=VINTED * 2)
            return httpx.Response(503)

        client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
        with patch("server.httpx.AsyncClient", return_value=client):
            result = await server.cerca("mouse", siti=["amazon", "vinted"], limite=5)
        sites = result["siti"]
        self.assertEqual(sites["amazon"]["http"], 503)
        self.assertFalse(sites["amazon"]["offerte"])
        (item,) = sites["vinted"]["offerte"]
        self.assertTrue(item["verifica"])

    async def test_reject_arbitrary_urls_before_network(self):
        with patch("markets.httpx.AsyncClient") as client:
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

    async def test_mcp_read_only_tools(self):
        tools = {t.name: t for t in await server.mcp.list_tools()}
        for name in ("cerca", "confronta", "verifica"):
            self.assertTrue(tools[name].annotations.readOnlyHint)


if __name__ == "__main__":
    unittest.main()
