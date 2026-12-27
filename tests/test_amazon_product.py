"""Schede sintetiche Amazon, senza rete o sessioni personali."""

import unittest

from buywise.ricerca.spedizione import finestra
from buywise.siti.amazon_product import form_cents, parse_product

ASIN = "B012345678"
PAGE = f'<input id="ASIN" value="{ASIN}"><span id="productTitle">Mouse</span>'


def offer(row, amount, button="submit.add-to-cart", active=True, body="", asin=ASIN):
    """Un riquadro con la struttura osservata su Amazon.it, con dati sintetici."""
    radio = "active" if active else "inactive"
    base = "items[0.base]"
    return f"""<div id="{row}">
      <i class="a-icon a-accordion-radio a-icon-radio-{radio}"></i>
      <div id="corePrice_feature_div"><span class="a-price">
        <span class="a-offscreen">{amount}</span></span></div>
      <form id="addToCart"><input name="ASIN" value="{asin}">
      <input name="{base}[asin]" value="{asin}">
      <input name="{base}[customerVisiblePrice][amount]" value="{amount}">
      <input name="{base}[customerVisiblePrice][currencyCode]" value="EUR">
      <input type="submit" name="{button}">{body}</form></div>"""


def merchant(message, name=""):
    return f"""<div id="merchantInfoFeature_feature_div">
      <div class="offer-display-feature-text">
        <span class="offer-display-feature-text-message">{message}</span>
        <div class="a-popover-preload"><span>Shipper / Seller</span>
        <div class="odf-popover-overflow-wrap">{name}</div></div>
      </div></div>"""


class AmazonProductTests(unittest.TestCase):
    def test_form_amount(self):
        for text, value in {"9.7": 970, "9.70": 970, "9.07": 907, "0.5": 50}.items():
            self.assertEqual(form_cents(text), value)
        for text in ("", None, "9", "9.", "9.701", "9,70", "-9.7", "1.299.0"):
            with self.subTest(text=text), self.assertRaises(ValueError):
                form_cents(text)

    def test_selected_accordion_offer(self):
        new = offer(
            "newAccordionRow_0",
            "99.99",
            body='<div id="newAccordionCaption_feature_div">'
            '<div class="accordion-caption">Buy New</div></div>'
            '<div id="availability">In stock</div>'
            + merchant("Shipped and sold by Amazon", "Amazon"),
        )
        used = offer(
            "usedAccordionRow",
            "72.82",
            "submit.add-to-cart-ubb",
            False,
            '<a id="sellerProfileTriggerId">Learn more about the seller</a>',
        )
        for html in (new + used, used + new):
            row = parse_product(PAGE + html, ASIN, "IT")
            self.assertEqual(row["prezzo"], 9999)
            self.assertEqual(row["venditore"], "Amazon")
            self.assertEqual(row["condizione"], "nuovo")
            self.assertIs(row["disponibile"], True)

    def test_single_purchase_and_subscription(self):
        caption = (
            '<div id="newAccordionCaption_feature_div">'
            '<div class="accordion-caption">One-time purchase</div></div>'
        )
        html = PAGE + offer("newAccordionRow_0", "9.7", body=caption)
        html += offer("snsAccordionRowMiddle", "8.73", active=False)
        row = parse_product(html, ASIN, "IT")
        self.assertEqual(row["prezzo"], 970)
        self.assertIsNone(row["condizione"])

    def test_ambiguous_offer_stays_unknown(self):
        seller = merchant("Shipped and sold by Amazon", "Amazon")
        for states in ((True, True), (False, False)):
            html = PAGE + offer("newAccordionRow_0", "9.7", active=states[0])
            html += offer("snsAccordionRowMiddle", "8.73", active=states[1])
            row = parse_product(html + seller, ASIN, "IT")
            for key in ("prezzo", "venditore", "disponibile", "condizione"):
                self.assertIsNone(row[key])
        html = PAGE + offer("newAccordionRow_0", "9.7").replace("EUR", "USD")
        self.assertIsNone(parse_product(html, ASIN, "IT")["prezzo"])

    def test_seller_name_only(self):
        for html, name in (
            (merchant("Shipped and sold by Amazon", "Amazon"), "Amazon"),
            (merchant("Shipped and sold by Amazon"), "Amazon"),
            (merchant("Amazon", "Amazon"), "Amazon"),
            (merchant("Shipped and sold by Amazon UK", "Amazon UK"), "Amazon UK"),
            (merchant("x", "Amazon") + merchant("x", "Altro"), None),
        ):
            with self.subTest(html=html):
                self.assertEqual(
                    parse_product(PAGE + html, ASIN, "IT")["venditore"], name
                )

    def test_limited_stock(self):
        for text, value in {
            "Only 7 left in stock.": True,
            "Disponibilità: solo 7": True,
            "Only 0 left in stock": None,
            "Disponibilità: sconosciuta": None,
            "Currently unavailable.": False,
        }.items():
            html = PAGE + f'<div id="availability">{text}</div>'
            self.assertIs(parse_product(html, ASIN, "IT")["disponibile"], value)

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
        year = finestra("12 gennaio")[0].year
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
                "spedizione": {
                    "arrivo_min": f"{year}-01-12",
                    "arrivo_max": f"{year}-01-12",
                    "arrivo_fonte": "dichiarato",
                },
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
            "<title>Ci dispiace</title>",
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
