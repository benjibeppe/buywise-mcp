"""Test offline dei segnali di rischio. Testi e pagine sono inventati."""

import json
import unittest
from datetime import date
from unittest.mock import patch

import httpx
from bs4 import BeautifulSoup

from buywise.base import schede
from buywise.ricerca import markets, rischi
from buywise.siti.subito import subito
from tests.test_ambiente import freno_nuovo

VINTED = "https://www.vinted.it/items/1-felpa"
SUBITO = "https://www.subito.it/moto/casco-roma-1.htm"


def page(state, body=""):
    return f"<script>self.__next_f.push([1,{json.dumps(state)}])</script>{body}"


def read(url, state, body="", text="Usata poche volte, vendo per cambio taglia", **kw):
    html = page(state, body)
    soup = BeautifulSoup(html, "html.parser")
    return rischi.leggi(html, soup, url, "Felpa", text, **kw)


def vinted(count, score):
    return (
        f'{{"business":false,"feedback_count":{count},"feedback_reputation":{score}}}'
    )


class DecoyTests(unittest.TestCase):
    def test_found(self):
        for title, text in [
            ("Ferrari F40", "Bellissima. Solo foto stampata"),
            ("Ferrari 458", "Vendo solo la foto dell'auto"),
            (
                "Ferrari 458",
                "Attenzione: l'annuncio riguarda esclusivamente una stampa.",
            ),
            ("Ferrari", "Non è l'auto vera ma una foto in formato A4"),
            ("Rolex - solo foto", ""),
            ("Ferrari", "Foto stampata su carta lucida"),
            ("iPhone 17 scatola vuota", ""),
            ("iPhone 17", "Vendo solo la scatola"),
            ("iPhone 17", "Confezione senza telefono"),
        ]:
            with self.subTest(title=title, text=text):
                self.assertTrue(rischi.solo_foto(title, text))

    def test_not_found(self):
        for title, text in [
            ("Modellino", "Nuovo, aperto solo per le foto e riposto nella scatola"),
            ("Giacca", "Solo foto reali"),
            ("Giacca", "Le foto sono solo indicative"),
            ("Giacca", "Solo la foto è indicativa, il colore è più scuro"),
            ("T-shirt con foto stampata", "Maglietta con foto stampata davanti"),
            ("iPhone 15", "Completo di scatola, solo il cavo è assente"),
            ("iPhone 15", "Non spedisco ma mando foto in privato"),
            ("Stampante HP", "Stampa solo in bianco e nero"),
        ]:
            with self.subTest(title=title, text=text):
                self.assertIsNone(rischi.solo_foto(title, text))

    def test_wanted_photo_is_kept(self):
        self.assertTrue(rischi.cerca_foto("poster Ferrari"))
        self.assertFalse(rischi.cerca_foto("fotocamera Nikon"))
        self.assertFalse(rischi.cerca_foto("stampante HP"))

    def test_subito_reads_the_description(self):
        row = {
            "subject": "Ferrari F40",
            "body": "Solo foto stampata",
            "urls": {"default": "https://www.subito.it/auto/ferrari-1.htm"},
            "features": {"/price": {"values": [{"value": "500 €"}]}},
        }
        state = {"items": {"originalList": [row]}}
        data = {"props": {"pageProps": {"initialState": state}}}
        html = f'<script id="__NEXT_DATA__">{json.dumps(data)}</script>'
        (item,) = subito(BeautifulSoup(html, "html.parser"))
        self.assertEqual(item.civetta, "Solo foto stampata")
        self.assertNotIn("civetta", item.model_dump())


class SearchTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        markets._ricordate.clear()

    async def search(self, query):
        cards = "".join(
            f'<a href="/items/{n}" aria-labelledby="t{n}"><span id="t{n}">{title}, '
            "condizioni: Buone, 5,00 €, 5,95 €</span></a>"
            for n, title in enumerate(["Rolex Submariner", "Rolex solo foto"], 1)
        )
        transport = httpx.MockTransport(lambda _: httpx.Response(200, text=cards))
        async with httpx.AsyncClient(transport=transport) as client:
            return await markets.fetch(client, "vinted", query)

    async def test_decoys_are_dropped(self):
        items, status = await self.search("rolex")
        self.assertEqual([i.titolo for i in items], ["Rolex Submariner"])
        self.assertEqual(status["scartati_solo_foto"], 1)

    async def test_photo_search_keeps_them(self):
        items, status = await self.search("foto rolex")
        self.assertEqual(len(items), 2)
        self.assertNotIn("scartati_solo_foto", status)


class SellerTests(unittest.TestCase):
    def test_dots(self):
        for score, count, expected in [
            (4.9, 1234, "🟢 4,9 su 5, 1.234 recensioni"),
            (4.4, 52, "🟡 4,4 su 5, 52 recensioni"),
            (3.6, 249, "🔴 3,6 su 5, 249 recensioni"),
            (5, 1, "🟡 5,0 su 5, solo 1 recensione"),
            (2, 3, "🟡 2,0 su 5, solo 3 recensioni"),
            (None, 0, "🟡 nessuna recensione"),
            (None, None, "🟡 recensioni non visibili"),
        ]:
            with self.subTest(score=score, count=count):
                self.assertEqual(rischi.giudizio(score, count), expected)

    def test_vinted(self):
        data = read(VINTED, vinted(249, 0.72), '<a href="/member/7">x</a>')
        self.assertEqual(data["venditore"], "🔴 3,6 su 5, 249 recensioni")
        self.assertEqual(data["profilo_venditore"], "https://www.vinted.it/member/7")
        self.assertIn("non letto", data["testo_recensioni"])

    def test_unknown_or_ambiguous_is_never_green(self):
        for state in ("", vinted(9, 1) + vinted(8, 0.2)):
            data = read(VINTED, state)
            self.assertEqual(data["venditore"], "🟡 recensioni non visibili")

    def test_subito_private(self):
        # Il voto interno a 0 è capitato davvero, con 5,0 mostrato in pagina.
        feedback = {"overallScore": 0, "receivedCount": 36}
        state = json.dumps(
            {
                "trustInfo": {"reputation": {"feedback": feedback}},
                "privateUserInfo": {"firstAdInsertionDate": "2026-12-20"},
            },
            separators=(",", ":"),
        )
        data = read(SUBITO, state, "Valutazione: 5,0 su 5", oggi=date(2026, 12, 27))
        self.assertEqual(data["venditore"], "🟢 5,0 su 5, 36 recensioni")
        self.assertEqual(
            data["rischi"], ["Il venditore pubblica annunci solo da 7 giorni"]
        )

    def test_broken_date_loses_only_that_signal(self):
        for day in ("2026-99-99", "", 20261220, ["x"], "2027-06-01"):
            state = json.dumps(
                {
                    "trustInfo": {"reputation": {"feedback": {"receivedCount": 36}}},
                    "privateUserInfo": {"firstAdInsertionDate": day},
                },
                separators=(",", ":"),
            )
            with self.subTest(day=day):
                data = read(
                    SUBITO, state, "Valutazione: 5,0 su 5", oggi=date(2026, 12, 27)
                )
                self.assertIn("36 recensioni", data["venditore"])
                self.assertNotIn("pubblica annunci", " ".join(data["rischi"]))

    def test_odd_numbers_do_not_lose_the_listing(self):
        for count, score, expected in [
            ("4", 4, "🟡 4,0 su 5, solo 4 recensioni su Google"),
            ("80", "4,8", "🟢 4,8 su 5, 80 recensioni su Google"),
            ("molte", 4, "🟡 recensioni non visibili su Google"),
            (80, "alto", "🟡 80 recensioni, voto non visibile su Google"),
            (float("nan"), 4, "🟡 recensioni non visibili su Google"),
        ]:
            state = json.dumps(
                {"shopGoogleReviews": {"reviewCount": count, "rating": score}},
                separators=(",", ":"),
            )
            with self.subTest(count=count, score=score):
                self.assertEqual(read(SUBITO, state)["venditore"], expected)

    def test_subito_without_a_visible_score(self):
        state = '{"trustInfo":{"reputation":{"feedback":{"overallScore":0,"receivedCount":9}}}}'
        self.assertEqual(
            read(SUBITO, state)["venditore"], "🟡 9 recensioni, voto non visibile"
        )

    def test_subito_shop_quotes_long_reviews(self):
        text = "Però è una truffa: pagato e mai spedito. " + "Pessimo. " * 40
        shop = {
            "reviewCount": 80,
            "rating": 4.8,
            "reviews": [
                {"rating": 5, "comment": "Temevo una truffa, invece ottimi"},
                {"rating": 1, "comment": "$ae"},
            ],
        }
        state = json.dumps({"shopGoogleReviews": shop}, separators=(",", ":"))
        state += f"\nae:T{len(text.encode()):x},{text}af:[]"
        data = read(SUBITO, state)
        self.assertEqual(data["venditore"], "🟡 4,8 su 5, 80 recensioni su Google")
        (quote,) = data["rischi"]
        self.assertTrue(quote.startswith("Una recensione parla di «truffa»: «Però"))
        self.assertLess(len(quote), 220)

    def test_reviews(self):
        rows = [
            (1, "Pacco mai arrivato"),
            (2, "Non è una truffa ma la qualità è scarsa"),
            (5, "Mai arrivato così in fretta"),
            (3, "Niente di che"),
        ]
        first, second = rischi.critiche(rows)
        self.assertIn("mai arrivato", first)
        self.assertTrue(second.startswith("Recensione da 2 stelle"))

    def test_description(self):
        for text, expected in [
            ("Pagamento con Postepay e poi spedisco subito", "Postepay"),
            (
                "Replica perfetta, qualità altissima, mai messa",
                "non originale: «Felpa. Replica",
            ),
            ("Bella", "quasi vuota"),
        ]:
            with self.subTest(text=text):
                (risk,) = read(VINTED, vinted(20, 1), text=text)["rischi"]
                self.assertIn(expected, risk)
        for text in (
            "Niente postepay, solo tramite Vinted",
            "Non è una replica, ho lo scontrino",
        ):
            self.assertEqual(read(VINTED, vinted(20, 1), text=text)["rischi"], [])

    def test_card_shows_the_signals(self):
        product = {
            "@type": "Product",
            "name": "Ferrari",
            "description": "Vendo solo la foto dell&#39;auto, formato A4",
            "offers": {"url": VINTED, "priceCurrency": "EUR", "price": 500},
        }
        html = page(vinted(2, 0.9))
        html += f'<script type="application/ld+json">{json.dumps(product)}</script>'
        row = schede.dettaglio(markets.parse_detail(html, VINTED))
        self.assertEqual(row["venditore"], "🟡 4,5 su 5, solo 2 recensioni")
        self.assertIn("solo la foto", row["scarta"])


class AmazonTests(unittest.IsolatedAsyncioTestCase):
    HTML = """<span id="acrPopover" title="4,3 su 5 stelle"></span>
    <span id="acrCustomerReviewText">1.234 recensioni</span>
    <div data-hook="review"><i data-hook="review-star-rating">1,0 su 5 stelle</i>
    <span data-hook="review-body">Prodotto contraffatto, niente ologramma</span></div>"""

    def test_reviews(self):
        data = rischi.recensioni_amazon(BeautifulSoup(self.HTML, "html.parser"))
        self.assertEqual(data["prodotto"], "🟡 4,3 su 5, 1.234 recensioni")
        self.assertIn("contraffatto", data["critiche"][0])
        empty = rischi.recensioni_amazon(BeautifulSoup("", "html.parser"))
        self.assertEqual(empty["prodotto"], "🟡 recensioni non visibili")

    async def test_only_the_product_page_reads_them(self):
        from buywise.carrello import cart

        freno_nuovo(self)
        client = httpx.AsyncClient(
            transport=httpx.MockTransport(lambda _: httpx.Response(200, text=self.HTML))
        )
        with patch(
            "buywise.carrello.cart.parse_product", return_value={"asin": "B012345678"}
        ):
            plain = await cart.product(client, "B012345678")
            full = await cart.product(client, "B012345678", recensioni=True)
        self.assertNotIn("recensioni", plain)
        self.assertEqual(full["recensioni"]["lette"], 1)


if __name__ == "__main__":
    unittest.main()
