"""Schede sintetiche Amazon, senza rete o sessioni personali."""

import unittest

from connectors.amazon_product import parse_product

ASIN = "B012345678"
PAGE = f'<input id="ASIN" value="{ASIN}"><span id="productTitle">Mouse</span>'


class AmazonProductTests(unittest.TestCase):
    def test_selected_inline_dimensions_and_seller_link(self):
        html = (
            PAGE
            + """
        <div id="twister-plus-inline-twister">
            <span id="inline-twister-expanded-dimension-text-size_name">400 ml (1-Pack)</span>
            <span>400 ml (2-Pack)</span>
            <span id="inline-twister-expanded-dimension-text-color_name">Bianco</span>
        </div>
        <div id="merchantInfoFeature_feature_div">
            <div class="offer-display-feature-text">
                Venditore <a id="sellerProfileTriggerId">Esempio</a> Esempio
            </div>
        </div>"""
        )
        row = parse_product(html, ASIN, "IT")
        self.assertEqual(row["variante"], "400 ml (1-Pack) / Bianco")
        self.assertEqual(row["venditore"], "Esempio")

    def test_selected_offer(self):
        html = (
            PAGE
            + """
        <div id="variation_color_name"><span class="selection">Nero</span>Bianco 15 €</div>
        <span id="sellerProfileTriggerId">Negozio</span>
        <div id="availability">Disponibilità immediata</div>
        <span id="buybox-condition">Usato - Come nuovo</span>
        <div id="corePriceDisplay_desktop_feature_div">
          <span class="a-price a-text-price"><span class="a-offscreen">75,00 €</span></span>
          <span class="a-price"><span class="a-offscreen">49,99 €</span></span>
        </div>
        <div id="deliveryBlockMessage">Consegna martedì 12 gennaio a Cliente - Via Roma 7, 00100</div>
        """
        )
        self.assertEqual(
            parse_product(html, ASIN, "IT"),
            {
                "asin": ASIN,
                "titolo": "Mouse",
                "valuta": "EUR",
                "prezzo": 4999,
                "venditore": "Negozio",
                "variante": "Nero",
                "condizione": "usato",
                "disponibile": True,
                "consegna": "martedì 12 gennaio",
            },
        )

    def test_missing_fields_and_unavailable(self):
        row = parse_product(
            PAGE
            + """
        <div id="availability">Attualmente non disponibile.</div>
        <div id="deliveryBlockMessage">Consegna a Cliente, 00100</div>
        <div id="recommendations"><span class="a-price"><span class="a-offscreen">1 €</span></span></div>
        """,
            ASIN,
            "IT",
        )
        self.assertIs(row["disponibile"], False)
        for key in ["prezzo", "venditore", "variante", "condizione", "consegna"]:
            self.assertIsNone(row[key])

    def test_reject_ambiguous_or_unverified_selection(self):
        for html in [
            PAGE.replace(ASIN, "B111111111"),
            PAGE + '<form id="addToCart"><input name="ASIN" value="B111111111"></form>',
            '<span id="productTitle">Mouse</span>',
            PAGE + '<form name="signIn"></form>',
            PAGE + '<input id="captchacharacters">',
            PAGE + "<title>Ci dispiace</title>",
        ]:
            with self.subTest(html=html), self.assertRaises(ValueError):
                parse_product(html, ASIN, "IT")

    def test_currency_and_delivery_range(self):
        html = (
            PAGE
            + """
        <div id="price_inside_buybox">$19.99</div>
        <div id="deliveryBlockMessage">Consegna 8 - 12 gennaio, 00100</div>"""
        )
        self.assertIsNone(parse_product(html, ASIN, "IT")["prezzo"])
        self.assertEqual(parse_product(html, ASIN, "IT")["consegna"], "8 - 12 gennaio")
        self.assertEqual(parse_product(html, ASIN, "US")["prezzo"], 1999)
