"""Spedizione e arrivo, con testi sintetici e testi osservati su Subito e Vinted."""

import json
import unittest
from datetime import date
from unittest.mock import AsyncMock, patch

from bs4 import BeautifulSoup

from buywise.base.offers import Offer, select
from buywise.carrello import cart
from buywise.ricerca import spedizione
from buywise.ricerca.markets import parse_detail
from buywise.siti.amazon import amazon as cerca_amazon
from buywise.siti.amazon_product import parse_product

OGGI = date(2026, 12, 27)
ASIN = "B012345678"


class WindowTests(unittest.TestCase):
    def test_dates(self):
        for text, expected in {
            "Consegna GRATUITA mar 30 dic": ("2026-12-30", "2026-12-30"),
            "Consegna martedì, 30 dicembre a Cliente 00100": ("2026-12-30",) * 2,
            "30 dic - 3 gen": ("2026-12-30", "2027-01-03"),
            "gio 31 dic – sab 2 gen": ("2026-12-31", "2027-01-02"),
            "8 - 12 gennaio": ("2027-01-08", "2027-01-12"),
            "FREE delivery Tuesday, 30 December": ("2026-12-30",) * 2,
            "Delivery 4 - 9 January": ("2027-01-04", "2027-01-09"),
            "domani, 28 dicembre": ("2026-12-28",) * 2,
            "Tomorrow": ("2026-12-28",) * 2,
        }.items():
            with self.subTest(text=text):
                found = spedizione.finestra(text, OGGI)
                self.assertEqual(tuple(d.isoformat() for d in found), expected)
        for text in ("", "31 febbraio", "Cliente, 00100", "su 35 € di articoli"):
            self.assertIsNone(spedizione.finestra(text, OGGI))

    def test_past_dates_stay_unknown(self):
        january = date(2027, 1, 12)
        for text in ("2 gennaio", "2 - 5 gennaio", "30 dicembre", "30 dic - 4 gen"):
            with self.subTest(text=text):
                self.assertIsNone(spedizione.finestra(text, january))
        # Una finestra a cavallo dell'anno, letta quando è già cominciata.
        self.assertEqual(
            spedizione.finestra("30 dic - 4 gen", date(2027, 1, 2)),
            (date(2026, 12, 30), date(2027, 1, 4)),
        )

    def test_working_days_skip_weekend_and_holidays(self):
        # Domenica 27 dicembre. Il primo gennaio e l'Epifania non contano.
        self.assertEqual(spedizione.lavorativi(2, OGGI), date(2026, 12, 29))
        self.assertEqual(spedizione.lavorativi(5, OGGI), date(2027, 1, 4))
        self.assertEqual(spedizione.lavorativi(7, OGGI), date(2027, 1, 7))


class YearTests(unittest.TestCase):
    def test_window_across_the_year(self):
        expected = date(2026, 12, 30), date(2027, 1, 4)
        for text in (
            "30 dicembre 2026 - 4 gennaio 2027",
            "30 dicembre 2026 - 4 gennaio",
            "30 dicembre - 4 gennaio 2027",
            "30 dicembre - 4 gennaio",
        ):
            for today in (date(2026, 12, 27), date(2027, 1, 2)):
                with self.subTest(text, today=today):
                    self.assertEqual(spedizione.finestra(text, today), expected)


class AmazonTests(unittest.TestCase):
    def check(self, text, price=1000, prime=None, badge=False):
        return spedizione.amazon(text, price, prime, badge)

    def test_declared_cost(self):
        for text in (
            "Consegna a 4,90 € mar 30 dic",
            "Spedizione: 4,90 €",
            "€4.90 delivery 4 - 9 January",
            "4,90 € di spedizione",
        ):
            with self.subTest(text=text):
                self.assertEqual(self.check(text)["spedizione"], 490)
                # Il venditore terzo si paga anche con Prime.
                self.assertEqual(self.check(text, prime=True)["spedizione"], 490)

    def test_free(self):
        for text in (
            "Consegna GRATUITA mar 30 dic",
            "FREE delivery Tuesday",
            "FREE One-Day Delivery",
            "No extra cost Delivery Tuesday, 29 December. Order within 3 hrs",
        ):
            self.assertEqual(self.check(text)["spedizione"], 0)

    def test_starting_price_is_not_the_cost(self):
        for text in (
            "Consegna da 4,99 €",
            "Spedizione a partire da 4,99 €",
            "Delivery from €4.99",
        ):
            with self.subTest(text=text):
                row = self.check(text)
                self.assertEqual(row, {"spedizione_da": 499})

    def test_free_for_prime_only(self):
        text = "Consegna gratuita solo per abbonati Prime"
        self.assertEqual(self.check(text, price=1200, prime=True)["spedizione"], 0)
        row = self.check(text, price=1200, prime=False)
        self.assertNotIn("spedizione", row)
        self.assertEqual(row["spedizione_stimata"], 399)

    def test_prime_with_a_minimum_order(self):
        text = "Consegna gratuita con Prime per ordini da 35 €"
        row = self.check(text, price=1200, prime=True)
        self.assertNotIn("spedizione", row)
        self.assertNotIn("spedizione_stimata", row)
        self.assertIn("35", row["spedizione_nota"])
        row = self.check(text, price=3500, prime=True)
        self.assertEqual(row["spedizione_stimata"], 0)

    def test_cost_that_prime_pays_too(self):
        text = "Consegna da 4,99 € con Prime"
        row = self.check(text, price=1200, prime=True)
        self.assertEqual(row, {"spedizione_da": 499})
        for prime in (None, False):
            row = self.check(text, price=1200, prime=prime)
            self.assertNotIn("Gratis", row.get("spedizione_nota", ""))
            self.assertNotIn("spedizione", row)
        row = self.check("Consegna a 4,99 € o gratis con Prime", prime=True)
        self.assertNotIn("spedizione_da", row)

    def test_conditional_free_depends_on_prime_and_threshold(self):
        for text in (
            "Consegna GRATUITA mar 30 dic sul tuo primo ordine idoneo",
            "Consegna GRATUITA mar 30 dic su 35 € di articoli spediti da Amazon",
            "Consegna GRATUITA per i clienti Prime",
            "FREE delivery Tuesday on orders dispatched by Amazon over €35",
        ):
            with self.subTest(text=text):
                row = self.check(text, prime=True)
                declared = "Prime" in text  # Altrimenti la gratuità è dedotta.
                key = "spedizione" if declared else "spedizione_stimata"
                self.assertEqual(row[key], 0)
                self.assertEqual("spedizione" in row, declared)
                for prime in (None, False):
                    row = self.check(text, prime=prime)
                    self.assertNotIn("spedizione", row)
                    self.assertEqual(row["spedizione_stimata"], 399)
                row = self.check(text, price=3500, prime=False)
                self.assertEqual(row["spedizione_stimata"], 0)

    def test_prime_badge(self):
        text = "Consegna a 3,99 €"
        row = self.check(text, prime=True, badge=True)
        self.assertEqual(
            row,
            {
                "spedizione_stimata": 0,
                "spedizione_nota": "Gratis con Prime, 3,99 € senza",
            },
        )
        self.assertEqual(self.check(text, prime=False, badge=True)["spedizione"], 399)

    def test_unknown_stays_unknown(self):
        self.assertEqual(self.check("Consegna a Cliente, 00100", prime=True), {})

    def test_faster_option_is_separate(self):
        row = self.check(
            "Consegna GRATUITA 4 - 9 gennaio. Oppure consegna più rapida 30 dicembre"
        )
        self.assertEqual((row["arrivo_min"].day, row["arrivo_max"].day), (4, 9))
        self.assertEqual(row["arrivo_rapido"].day, 30)

    def test_cost_in_attribute(self):
        for price, expected in {
            "FREE": 0,
            "GRATUITA": 0,
            "€4.90": 490,
            "4,90 €": 490,
            "fastest": None,
        }.items():
            html = f"""<div><span data-csa-c-delivery-price="{price}">
            Prime <b>Tuesday, 29 December</b></span></div>"""
            node = BeautifulSoup(html, "html.parser").div
            row = self.check(spedizione.dichiarato(node))
            with self.subTest(price=price):
                self.assertEqual(row.get("spedizione"), expected)
                self.assertEqual(row["arrivo_min"].day, 29)

    def test_hints_hide_address(self):
        text = "Prime Tuesday, 29 December. Deliver to Mario, Via Roma 7, 00100"
        scope = BeautifulSoup("<div></div>", "html.parser")
        self.assertEqual(spedizione.indizi(scope, text), "Prime" + " _" * 10 + " | ")

    def test_search_card(self):
        html = f"""<div data-component-type="s-search-result"><h2>Pasta</h2>
        <a href="/dp/{ASIN}"></a><span class="a-price">
        <span class="a-offscreen">7,53 €</span></span>
        <div data-cy="delivery-recipe">Consegna a 4,90 € 4 - 9 gennaio</div></div>"""
        (item,) = cerca_amazon(BeautifulSoup(html, "html.parser"))
        self.assertEqual((item.totale, item.arrivo_fonte), (1243, "dichiarato"))
        plain = html.replace("Consegna a 4,90 € 4 - 9 gennaio", "")
        (item,) = cerca_amazon(BeautifulSoup(plain, "html.parser"))
        self.assertIsNone(item.totale)
        self.assertIsNone(item.totale_circa)

    def test_product_page_hides_address(self):
        html = f"""<input id="ASIN" value="{ASIN}"><span id="productTitle">Mouse</span>
        <div id="mir-layout-DELIVERY_BLOCK-slot-PRIMARY_DELIVERY_MESSAGE_LARGE">
        €4.90 delivery 4 - 9 January. Deliver to Cliente - Roma 00100</div>
        <div id="mir-layout-DELIVERY_BLOCK-slot-SECONDARY_DELIVERY_MESSAGE_LARGE">
        Or fastest delivery 2 January</div>"""
        row = parse_product(html, ASIN, "IT")["spedizione"]
        self.assertEqual(row["spedizione"], 490)
        self.assertTrue(row["arrivo_rapido"].endswith("-01-02"))
        self.assertNotIn("Cliente", json.dumps(row))
        self.assertNotIn("00100", json.dumps(row))

    def test_cart_pays_amazon_shipping_once(self):
        def row(asin, price, **shipping):
            return {
                "asin": asin,
                "prezzo": price,
                "quantita": 1,
                "spedizione": shipping,
            }

        rows = [
            row("A", 1000, spedizione_stimata=399, arrivo_max="2027-01-04"),
            row("B", 1000, spedizione_stimata=399, arrivo_max="2026-12-30"),
            row("C", 700, spedizione=490),
            row("D", 700),
        ]
        total = spedizione.carrello(rows, None)
        self.assertEqual(total["spedizione_circa"], 399 + 490)
        self.assertEqual(total["spedizione_ignota_per"], ["D"])
        # D non ha una data: la lista completa non ha un ultimo arrivo.
        self.assertNotIn("ultimo_arrivo", total)
        self.assertEqual(total["ultimo_arrivo_noto"], "2027-01-04")
        self.assertEqual(total["arrivo_ignoto_per"], ["C", "D"])
        dated = spedizione.carrello(rows[:2], None)
        self.assertEqual(dated["ultimo_arrivo"], "2027-01-04")
        self.assertNotIn("arrivo_ignoto_per", dated)
        self.assertNotIn(
            "ultimo_arrivo_noto", spedizione.carrello([row("E", 700)], None)
        )
        minimum = spedizione.carrello([row("F", 700, spedizione_da=299)], None)
        self.assertEqual(minimum["spedizione_minima_per"], ["F"])
        rows[0]["quantita"] = 3
        self.assertEqual(spedizione.carrello(rows, None)["spedizione_circa"], 490)


class SavedPrimeTests(unittest.IsolatedAsyncioTestCase):
    async def test_saved_prime_is_the_default(self):
        with (
            patch("buywise.carrello.cart.prime_salvato", return_value=True),
            patch(
                "buywise.carrello.cart.product", new=AsyncMock(return_value={})
            ) as product,
        ):
            await cart.scheda_amazon(ASIN)
            self.assertIs(product.await_args.args[2], True)
            await cart.scheda_amazon(ASIN, prime=False)
            self.assertIs(product.await_args.args[2], False)


class UsedTests(unittest.TestCase):
    def offer(self, **data):
        return Offer(titolo="Giacca", url="https://example.org/", prezzo=1000, **data)

    def test_estimate_does_not_satisfy_deadline(self):
        item = spedizione.stima("vinted", self.offer())
        self.assertEqual(item.arrivo_fonte, "stimato")
        self.assertLess(item.arrivo_min, item.arrivo_max)
        self.assertFalse(select([item], deadline=date(2099, 1, 1))["offerte"])
        item.arrivo_fonte = "dichiarato"
        self.assertTrue(select([item], deadline=date(2099, 1, 1))["offerte"])

    def test_hand_pickup_has_no_arrival(self):
        item = spedizione.stima("subito", self.offer(solo_ritiro=True))
        self.assertIsNone(item.arrivo_max)

    def test_seller_words_do_not_cancel_shipping(self):
        text = "possibile anche ritiro a mano"
        item = spedizione.stima("subito", self.offer(dettagli=text))
        self.assertIsNotNone(item.arrivo_max)

    def test_past_delivery_does_not_meet_a_deadline(self):
        for fields in (
            {"consegna_entro": date(2020, 1, 1)},
            {"arrivo_max": date(2020, 1, 1), "arrivo_fonte": "dichiarato"},
        ):
            result = select([self.offer(**fields)], deadline=date(2099, 1, 1))
            self.assertIn("già passata", result["escluse"][0]["motivi"][0])

    def test_subito_options(self):
        text = (
            "Punto di ritiro da 0,99 € da 0,00 € Ritiro del pacco presso un negozio "
            "o un locker Consegna prevista entro 2 - 6 giorni lavorativi Oppure "
            "Consegna a domicilio da 5,99 € Il pacco verrà recapitato all'indirizzo "
            "da te scelto Consegna prevista entro 3 - 6 giorni lavorativi"
        )
        pickup, home = spedizione.opzioni_subito(text)
        self.assertEqual((pickup["costo_da"], pickup["senza_promozione"]), (0, 99))
        self.assertEqual(home["costo_da"], 599)
        self.assertEqual(home["giorni_lavorativi"], [3, 6])
        self.assertNotIn("senza_promozione", home)

    def test_vinted_detail(self):
        url = "https://www.vinted.it/items/1-giacca"
        data = {
            "@type": "Product",
            "name": "Giacca",
            "offers": {"url": url, "price": "10.00", "priceCurrency": "EUR"},
        }
        html = (
            f'<script type="application/ld+json">{json.dumps(data)}</script>'
            '<span data-testid="item-shipping-banner-price">da 2,49 €</span>'
        )
        row = parse_detail(html, url)["offerta"]
        self.assertEqual(row["spedizione_da"], 249)
        self.assertEqual(row["arrivo_fonte"], "stimato")
        self.assertIn("pagamento", row["spedizione_nota"])
        zero = parse_detail(html.replace("2,49", "0,00"), url)["offerta"]
        self.assertIsNone(zero["spedizione_da"])


if __name__ == "__main__":
    unittest.main()
