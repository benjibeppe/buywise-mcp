"""Test offline dei dati mostrati e delle ricerche ricordate."""

import unittest
from unittest.mock import patch

import httpx

from buywise.base import schede
from buywise.base.offers import Offer
from buywise.carrello import cart
from buywise.ricerca import markets
from tests.test_ambiente import freno_nuovo


def row(**kwargs):
    item = Offer(titolo="Jeans", url="https://example.org/", prezzo=1000, **kwargs)
    return item.model_dump(mode="json")


class BriefTests(unittest.TestCase):
    def test_price_and_shipping(self):
        for fields, price, shipping in [
            ({"spedizione": 0}, "10,00 €", "gratis"),
            (
                {"spedizione": 0, "spedizione_nota": "Gratis con Prime"},
                "10,00 €",
                "gratis con Prime",
            ),
            (
                {
                    "spedizione_stimata": 0,
                    "spedizione_nota": "Gratis con Prime, 3,99 € senza",
                },
                "10,00 €",
                "gratis con Prime (stima)",
            ),
            # Lo scrive il venditore, ma il sito spedisce: il costo resta ignoto.
            (
                {"dettagli": "possibile anche ritiro a mano"},
                "10,00 €",
                "non dichiarata",
            ),
            ({"spedizione": 499}, "14,99 €", "4,99 €, inclusa"),
            ({"spedizione_stimata": 399}, "circa 13,99 €", "3,99 € (stima), inclusa"),
            ({"spedizione_stimata": 0}, "10,00 €", "gratis (stima)"),
            ({"spedizione_da": 299}, "da 12,99 €", "da 2,99 €, inclusa"),
            ({"spedizione_da": 0}, "da 10,00 €", "da 0,00 €"),
            ({}, "10,00 €", "non dichiarata"),
            (
                {
                    "dettagli": "Buono, solo ritiro a mano a Novara",
                    "solo_ritiro": True,
                },
                "10,00 €",
                "solo ritiro a mano a Novara",
            ),
        ]:
            with self.subTest(fields=fields):
                result = schede.breve(row(commissioni=0, **fields))
                self.assertEqual(
                    (result["prezzo"], result["spedizione"]), (price, shipping)
                )
        self.assertIn("commissioni non dichiarate", schede.breve(row())["prezzo"])
        self.assertEqual(schede.euro(123456), "1.234,56 €")

    def test_arrival_and_condition(self):
        result = schede.breve(
            row(
                arrivo_min="2026-12-30",
                arrivo_max="2027-01-07",
                arrivo_fonte="stimato",
                condizione="usato",
                dettagli="Ottime, taglia: L",
                taglia="L",
            )
        )
        self.assertEqual(result["arrivo"], "30 dic – 7 gen (stima)")
        self.assertEqual(result["condizione"], "Usato, ottime")
        self.assertNotIn("dettagli", result)
        self.assertEqual(schede.breve(row())["arrivo"], "non dichiarato")

    def test_listing_without_fee_shows_the_item_price_only(self):
        offer = row(spedizione_da=299, dettagli="L&apos;orlo è fatto")
        result = schede.dettaglio({"offerta": offer, "dichiarato": {}})
        self.assertEqual(result["prezzo"], "10,00 €, solo l'articolo")
        self.assertEqual(result["spedizione"], "da 2,99 €")
        self.assertEqual(result["descrizione"], "L'orlo è fatto")

    def test_generic_brand_is_hidden(self):
        self.assertNotIn("marca", schede.breve(row(marca="Altro")))

    def test_sold_item_is_flagged(self):
        self.assertIs(schede.breve(row(disponibile=False))["disponibile"], False)


class MemoryTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        freno_nuovo(self)
        markets._ricordate.clear()
        self.calls = []
        self.status = 200

    async def fetch(self, query="mouse", now=0, **kwargs):
        page = """<a href="/items/1-mouse" aria-labelledby="t">
        <span id="t">Mouse, condizioni: Buone, 58.00 €, 61.60 €</span></a>"""

        def handler(request):
            self.calls.append(request)
            return httpx.Response(self.status, text=page)

        transport = httpx.MockTransport(handler)
        with patch("buywise.ricerca.markets.monotonic", return_value=1000 + now):
            async with httpx.AsyncClient(transport=transport) as client:
                return await markets.fetch(client, "vinted", query, **kwargs)

    async def test_same_search_is_remembered_then_expires(self):
        (first,), _ = await self.fetch()
        first.prezzo = 1
        (again,), status = await self.fetch("  Mouse ", now=130)
        self.assertEqual((len(self.calls), status["minuti_fa"]), (1, 2))
        self.assertEqual(again.prezzo, 5800)
        await self.fetch(now=markets.RICORDA + 1)
        self.assertEqual(len(self.calls), 2)

    async def test_filters_and_fresh_searches_are_not_mixed(self):
        await self.fetch()
        await self.fetch(extra=[("price_to", 20)])
        await self.fetch(fresco=True)
        self.assertEqual(len(self.calls), 3)

    async def test_errors_are_not_remembered(self):
        self.status = 503
        await self.fetch()
        self.status = 200
        items, _ = await self.fetch()
        self.assertEqual((len(self.calls), len(items)), (2, 1))

    async def test_amazon_product_is_always_read_again(self):
        def handler(request):
            self.calls.append(request)
            return httpx.Response(200)

        transport = httpx.MockTransport(handler)
        with patch(
            "buywise.carrello.cart.parse_product", return_value={"asin": "B012345678"}
        ):
            async with httpx.AsyncClient(transport=transport) as client:
                for _ in range(2):
                    await cart.product(client, "B012345678")
        self.assertEqual(len(self.calls), 2)


if __name__ == "__main__":
    unittest.main()
