"""Test offline del verdetto sul prezzo e della scelta tra nuovo e usato."""

import unittest
from unittest.mock import patch

from bs4 import BeautifulSoup

from buywise.base.offers import Offer
from buywise.ricerca import prezzi
from buywise.siti.amazon import amazon


def offer(titolo, prezzo, n=0, condizione="usato", sito="vinted", **fields):
    link = f"https://www.vinted.it/items/{prezzo}{n}"
    if sito == "amazon":
        link = f"https://www.amazon.it/dp/B{prezzo:09d}"
        condizione, fields = None, {"commissioni": 0, "spedizione": 0, **fields}
    return Offer(
        titolo=titolo, url=link, prezzo=prezzo, condizione=condizione, **fields
    )


class MatchTests(unittest.TestCase):
    def test_same_model_only(self):
        for query, title, expected in [
            ("Logitech MX Master 3S", "Mouse Logitech mx master 3s NUOVO", True),
            ("Logitech MX Master 3S", "Logitech MX Master 3", False),
            (
                "Logitech MX Master 3S",
                "Cover Rigida per Logitech MX Master 3/3S",
                False,
            ),
            ("Logitech MX Master 3S", "Boîte vide Logitech MX Master 3S", False),
            ("Logitech MX Master 3S", "Logitech MX Master 3S con scatola", True),
            ("iPhone 13 128GB", "iPhone 13 rouge 128 GB", True),
            ("iPhone 13 128GB", "Apple iPhone 13 Pro Max 128GB", False),
            ("iPhone 13 Pro 128GB", "Apple iPhone 13 Pro 128GB", True),
            ("jeans Levi's 501", "Jean Lévi’s 501 noir", True),
            ("Levi's 501", "Lotto 7 jeans Levi's 501", False),
            ("Nike Air Force 1", "NIKE Air Force 1 GS per bambini", False),
            ("Nike Air Force 1 bambino", "Nike Air Force 1 bambino", True),
            ("cover iPhone 13", "Cover iPhone 13 trasparente", True),
        ]:
            with self.subTest(title=title):
                self.assertIs(prezzi.simile(query, offer(title, 1000)), expected)

    def test_brand_field_counts_and_defects_are_seen(self):
        item = offer("501 dritti blu", 2000, marca="Levi's")
        self.assertTrue(prezzi.simile("Levi's 501", item))
        self.assertTrue(prezzi.difettoso(offer("iPhone 13 schermo rotto", 1)))
        self.assertTrue(prezzi.difettoso(offer("iPhone", 1, dettagli="Danneggiato")))
        self.assertFalse(prezzi.difettoso(offer("iPhone 13", 1, dettagli="Ottimo")))


class VerdictTests(unittest.TestCase):
    def market(self, *prices):
        return prezzi.mercato([offer("x", p, n) for n, p in enumerate(prices)])

    def test_verdicts(self):
        data = self.market(4000, 4500, 5000, 5100, 5200, 5500, 6000, 6500, 7000)
        self.assertEqual(data["solidita"], "buona")
        for price, word in [
            (2000, "insolitamente basso, da verificare"),
            (4400, "buon prezzo"),
            (5200, "nella media"),
            (6900, "caro"),
        ]:
            with self.subTest(price=price):
                self.assertEqual(prezzi.verdetto(price, data)[1], word)

    def test_small_differences_are_average(self):
        data = self.market(*range(5000, 5100, 10))
        self.assertEqual(prezzi.verdetto(4990, data)[1], "nella media")

    def test_few_listings_say_so(self):
        text = prezzi._valutazione(1000, self.market(1000, 1100, 1200))
        self.assertEqual(text, "non valutabile, solo 3 annunci simili")
        text = prezzi._valutazione(1000, self.market(1000, 1100, 1200, 1300, 1400))
        self.assertIn("confronto indicativo", text)

    def test_duplicates_and_outliers_do_not_count(self):
        items = [offer("Nike AF1", 5000), offer("nike af1", 5000)]
        items += [offer("a", 5100), offer("b", 5200), offer("raro", 90000)]
        self.assertEqual(prezzi.mercato(items)["annunci"], 3)
        self.assertEqual(prezzi.mercato([])["annunci"], 0)


class AdviceTests(unittest.TestCase):
    def test_choice_follows_the_saving(self):
        new = prezzi.Costo(10000)
        for used, choice in [(9000, "nuovo"), (7000, "dipende"), (5000, "usato")]:
            with self.subTest(used=used):
                result = prezzi.nuovo_o_usato(prezzi.Costo(used), new)
                self.assertEqual(result["scelta"], choice)
        result = prezzi.nuovo_o_usato(prezzi._senza_spedizione(12000), new)
        self.assertEqual(result["scelta"], "nuovo")
        self.assertIn("non fa risparmiare", result["motivo"])
        self.assertIn("usato, spedizione non dichiarata", result["motivo"])

    def test_uncertain_costs_do_not_decide(self):
        """Il 36% di risparmio scende sotto la soglia se la spedizione costa 5 €."""
        new = prezzi.Costo(10000)
        self.assertEqual(
            prezzi.nuovo_o_usato(prezzi.Costo(6400), new)["scelta"], "usato"
        )
        result = prezzi.nuovo_o_usato(prezzi._senza_spedizione(6400), new)
        self.assertEqual(result["scelta"], "dipende")
        self.assertIn("la scelta può cambiare", result["motivo"])

    def test_unknown_cost_says_up_to_where_the_advice_holds(self):
        used = prezzi._costo(offer("Usato", 6000, commissioni=0))
        result = prezzi.nuovo_o_usato(used, prezzi.Costo(10000))
        self.assertEqual(result["scelta"], "usato")
        self.assertIn("non superano 5,00", result["motivo"])
        # Oltre quella cifra la scelta non regge davvero più.
        at, over = (
            prezzi.nuovo_o_usato(prezzi.Costo(6000 + extra), prezzi.Costo(10000))
            for extra in (500, 501)
        )
        self.assertEqual((at["scelta"], over["scelta"]), ("usato", "dipende"))
        certain = prezzi.nuovo_o_usato(prezzi.Costo(6000), prezzi.Costo(10000))
        self.assertNotIn("superano", certain["motivo"])

    def test_free_estimate_can_be_wrong(self):
        item = offer("Mouse", 6400, commissioni=0, spedizione_stimata=0)
        result = prezzi.nuovo_o_usato(prezzi._costo(item), prezzi.Costo(10000))
        self.assertEqual(result["scelta"], "dipende")

    def test_every_missing_cost_is_named(self):
        for fields, doubt in [
            ({"commissioni": 0, "spedizione": 0}, ""),
            ({"commissioni": 0, "spedizione_da": 299}, "spedizione minima"),
            ({"commissioni": 0, "spedizione_stimata": 399}, "spedizione stimata"),
            ({"spedizione": 0}, "commissioni non dichiarate"),
            ({"solo_ritiro": True}, ""),
            (
                {"dettagli": "possibile anche ritiro a mano", "commissioni": 0},
                "spedizione non dichiarata",
            ),
        ]:
            with self.subTest(fields=fields):
                self.assertEqual(
                    prezzi._costo(offer("x", 1000, **fields)).dubbio, doubt
                )

    def test_suspicious_price_is_never_recommended(self):
        result = prezzi.nuovo_o_usato(
            prezzi.Costo(1000), prezzi.Costo(10000), sospetto=True
        )
        self.assertEqual(result["scelta"], "da verificare")


class ToolTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.sites = {
            "vinted": [offer("Mouse Alfa 3S", 5000 + n * 100, n) for n in range(10)],
            "subito": [],
            "amazon": [
                offer("Alfa 3S, mouse", 10000, sito="amazon"),
                offer("Custodia per Alfa 3S", 900, sito="amazon"),
            ],
        }

        async def fetch(client, site, query, prime=None):
            items = self.sites[site]
            return items, {} if items else {"limite": "HTTPStatusError"}

        for target in (
            patch("buywise.ricerca.prezzi.fetch", fetch),
            patch("buywise.ricerca.prezzi.prime_salvato", return_value=None),
        ):
            target.start()
            self.addCleanup(target.stop)

    async def test_listing_against_similar_and_new(self):
        url = str(self.sites["vinted"][0].url)
        result = await prezzi.valuta_prezzo("Alfa 3S", [url + "?referrer=x"])
        row = result["annunci"][0]
        self.assertEqual(row["prezzo_articolo"], "50,00 €")
        self.assertIn("(9 annunci simili)", row["valutazione"])
        advice = result["nuovo_o_usato"]
        self.assertEqual((advice["scelta"], advice["nuovo"]), ("usato", "100,00 €"))
        self.assertIn("/dp/B000010000", advice["negozio_url"])
        self.assertIn("subito", result["siti_mancanti"])

    async def test_refurbished_is_the_fallback(self):
        self.sites["amazon"] = [offer("Alfa 3S (Ricondizionato)", 6000, sito="amazon")]
        advice = (await prezzi.valuta_prezzo("Alfa 3S"))["nuovo_o_usato"]
        self.assertEqual(advice["scelta"], "ricondizionato")
        self.assertNotIn("nuovo", advice)

    async def test_missing_new_is_said(self):
        self.sites["amazon"] = []
        result = await prezzi.valuta_prezzo("Alfa 3S", prezzo=5000, condizione="usato")
        self.assertEqual(result["nuovo_o_usato"]["scelta"], "non confrontabile")
        self.assertIn("nuovo su Amazon", result["nuovo_o_usato"]["motivo"])

    async def test_price_without_condition_is_asked_first(self):
        with self.assertRaisesRegex(ValueError, "nuovo, usato"):
            await prezzi.valuta_prezzo("Alfa 3S", prezzo=5000)
        unknown = offer("Mouse Alfa 3S", 5000, 99, condizione=None)
        self.sites["vinted"].append(unknown)
        result = await prezzi.valuta_prezzo("Alfa 3S", [str(unknown.url)])
        self.assertIn("nuovo o usato", result["annunci"][0]["valutazione"])

    async def test_other_model_does_not_decide(self):
        other = offer("Mouse Beta", 1500, 99)
        self.sites["vinted"].append(other)
        result = await prezzi.valuta_prezzo("Alfa 3S", [str(other.url)])
        self.assertIn("avviso", result["annunci"][0])
        self.assertEqual(
            result["nuovo_o_usato"]["confronto"], "prezzo tipico dell'usato"
        )

    async def test_same_code_on_another_amazon_is_not_reused(self):
        """Un prezzo in dollari non deve diventare lo stesso numero in euro."""
        link = "https://www.amazon.{}/dp/B000009900"
        data = {
            "titolo": "Alfa 3S",
            "url": link.format("it"),
            "prezzo": 12000,
            "valuta": "EUR",
            "condizione": None,
            "spedizione": {"indizi": "_ _"},
        }
        for shop, currency in (("com", "USD"), ("de", "EUR")):
            foreign = Offer(
                titolo="Alfa 3S", url=link.format(shop), prezzo=9900, valuta=currency
            )
            self.sites["amazon"] = [foreign]
            with (
                self.subTest(shop),
                patch("buywise.carrello.cart.product", return_value=data),
            ):
                result = await prezzi.valuta_prezzo("Alfa 3S", [link.format("it")])
                self.assertEqual(result["annunci"][0]["prezzo_articolo"], "120,00 €")
                result = await prezzi.valuta_prezzo("Alfa 3S", [link.format("com")])
                self.assertEqual(
                    result["annunci"][0]["limite"], "Usa il link di Amazon.it"
                )

    def test_used_on_amazon_is_not_refurbished(self):
        for title, group in [
            ("Alfa 3S", "nuovo"),
            ("Alfa 3S usato", "usato"),
            ("Alfa 3S ricondizionato", "ricondizionato"),
        ]:
            item = offer(title, 1000, sito="amazon")
            self.assertEqual(prezzi._gruppo(item), f"{group} su Amazon")

    async def test_unreadable_listing_does_not_stop_the_others(self):
        good = str(self.sites["vinted"][3].url)
        with patch("buywise.ricerca.prezzi.detail", side_effect=ValueError("no")):
            result = await prezzi.valuta_prezzo(
                "Alfa 3S", ["https://www.vinted.it/items/1", good]
            )
        self.assertIn("limite", result["annunci"][0])
        self.assertIn("valutazione", result["annunci"][1])

    async def test_declared_defect_has_no_verdict(self):
        broken = offer("Mouse Alfa 3S rotto", 1500)
        self.sites["vinted"].append(broken)
        result = await prezzi.valuta_prezzo("Alfa 3S", [str(broken.url)])
        self.assertIn("difetto", result["annunci"][0]["valutazione"])


class AmazonTitleTests(unittest.TestCase):
    def test_brand_and_name_are_joined(self):
        for name in ("Air Force 1", "NIKE Air Force 1"):
            with self.subTest(name=name):
                self.assertEqual(self.title(name), "NIKE Air Force 1")

    def title(self, name):
        html = f"""<div data-component-type="s-search-result">
        <h2><span>NIKE</span></h2><a href="/x/dp/B08XBRTBTP"><h2><span>{name}</span></h2></a>
        <span class="a-price"><span class="a-offscreen">92,95 €</span></span></div>"""
        return next(amazon(BeautifulSoup(html, "html.parser"))).titolo


if __name__ == "__main__":
    unittest.main()
