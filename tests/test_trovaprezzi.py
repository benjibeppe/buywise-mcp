"""Schede sintetiche. Nessun accesso al sito."""

import unittest
from urllib.parse import parse_qs, urlsplit

from buywise.base.offers import Offer, select
from buywise.siti.trovaprezzi import importa_trovaprezzi, ricerca_manuale

URL = "https://example.org/mouse"


class TrovaprezziTests(unittest.TestCase):
    def test_manual_link(self):
        query = "maiuscole & lettere+"
        result = ricerca_manuale(query, "www.example.org")
        self.assertEqual(
            parse_qs(urlsplit(result["ricerca"]).query),
            {"id": ["-1"], "libera": [query]},
        )
        self.assertTrue(result["manuale"])

    def test_pasted_card(self):
        result = importa_trovaprezzi(
            "Mouse USB\n50,00 €\n+ Sped. 4,99 €\nTot. 54,99 €\nSped. gratuita sopra 99,00 €",
            URL,
        )
        item = Offer(**result["offerte"][0])
        self.assertEqual(item.totale, 5499)
        self.assertIsNone(item.verifica)
        self.assertIsNone(item.condizione)

    def test_conditional_shipping(self):
        text = "Mouse\n49,90 €\nSped. gratuita sopra 100,00 €\nTot. 49,90 €"
        item = Offer(**importa_trovaprezzi(text, URL)["offerte"][0])
        self.assertIsNone(item.spedizione)
        self.assertIsNone(item.totale)

    def test_unknown_fees(self):
        result = importa_trovaprezzi("1.234,56 €\nSped. gratuita", URL, "Computer")
        item = Offer(**result["offerte"][0])
        self.assertEqual(item.prezzo, 123456)
        self.assertEqual(item.spedizione, 0)
        self.assertIsNone(item.totale)

    def test_inconsistent_text(self):
        for text in [
            "Mouse\n1,00 €\n2,00 €",
            "Mouse\n20,00 €\nTot. 10,00 €",
            "Mouse\nda 50,00 €",
        ]:
            with self.subTest(text=text), self.assertRaises(ValueError):
                importa_trovaprezzi(text, URL)

    def test_csv(self):
        data = f"titolo;url;prezzo;spedizione;commissioni;negozio;condizione;variante;consegna_entro\nMouse;{URL};50,00;4,99;0;A;nuovo;Nero;2031-02-01\nMouse;{URL}2;30;0;;B;usato;Nero;"
        offers = [Offer(**row) for row in importa_trovaprezzi(data)["offerte"]]
        self.assertEqual(len(offers), 2)
        self.assertEqual(select(offers, budget=5500)["offerte"][0]["totale"], 5499)
        self.assertIsNone(offers[1].totale)

    def test_invalid_csv(self):
        for data in [
            "",
            "titolo;url;prezzo",
            f"titolo;url;prezzo\nMouse;{URL};da 20",
            "titolo;url;prezzo\nMouse;file:///tmp/test;20",
            f"titolo;url;prezzo\nMouse;{URL};20;10",
        ]:
            with self.subTest(data=data), self.assertRaises(ValueError):
                importa_trovaprezzi(data)


class IntegrationTests(unittest.IsolatedAsyncioTestCase):
    async def test_only_manual(self):
        from unittest.mock import patch

        import httpx

        from buywise.ricerca import markets

        def reject(request):
            self.fail("Una ricerca manuale non deve inviare richieste")

        sites = {"trovaprezzi": ("https://www.trovaprezzi.it/categoria.aspx", "libera")}
        with patch.dict(markets.SITES, sites):
            async with httpx.AsyncClient(
                transport=httpx.MockTransport(reject)
            ) as client:
                items, info = await markets.fetch(client, "trovaprezzi", "mouse")
        self.assertEqual(items, [])
        self.assertTrue(info["manuale"])
        self.assertIn("libera=mouse", info["ricerca"])
