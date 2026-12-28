import json
import os
import stat
import tempfile
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch

from buywise.base.offers import Offer
from buywise.vestiti import capi, taglie
from buywise.vestiti.taglie import (
    confronta_misure,
    confronta_taglie,
    leggi,
    leggi_misure,
)

# Taglie e misure inventate.
JEANS = {"vita": 42, "cavallo": 28, "coscia": 30, "interna": 78, "fondo": 20}


class SizeTests(unittest.TestCase):
    def check(self, wanted, label, title, genre, expected, shoes=False):
        with self.subTest(wanted=wanted, label=label, title=title, genre=genre):
            result = confronta_taglie(wanted, label, title, genre, shoes)
            self.assertIs(result[0], expected, result[1])
            return result[1]

    def test_men(self):
        # Una EUR 34 di Bershka è una W27-28, lontana da una IT 48.
        self.check("IT 48", "EUR 34", "", "uomo", False)
        self.check("IT 48", "IT 34 | W25", "Jean Bershka EUR 34", "uomo", False)
        self.check("IT 48", "IT 46 | W36", "", "uomo", False)
        self.check("IT 48", "IT 48", "", "uomo", True)
        self.check("W32 L32", "32W / 32L", "", "uomo", True)
        self.check("W32 L32", "32W / 30L", "", "uomo", False)
        note = self.check("IT 48", "IT 42 | W32", "", "uomo", None)
        self.assertEqual(note, taglie.COMPATIBILE)
        note = self.check("IT 48", "IT 44 | W34", "", "uomo", None)
        self.assertEqual(note, "forse più grande")

    def test_vinted_pair_is_not_the_italian_size(self):
        note = self.check("IT 48", "IT 48 | W38", "Jeans", "uomo", None)
        self.assertIn("molto più grande", note)
        self.check("W38", "IT 48 | W38", "Jeans", "uomo", True)
        self.check("W38", "IT 48 | W38", "Jeans 48 IT", "uomo", None)

    def test_ambiguous_number_is_never_certain(self):
        self.check("IT 48", "48", "", "uomo", None)
        self.check("IT 48", "EUR 48", "", "uomo", None)

    def test_women(self):
        self.check("IT 42", "IT 42", "", "donna", True)
        self.check("IT 42", "EU 38", "", "donna", None)
        self.check("IT 42", "EU 34", "", "donna", False)
        self.check("IT 42", "IT 48", "", "donna", False)

    def test_model_code_is_not_a_size(self):
        self.check("W31", "W31", "Wrangler W15QK327Q", "uomo", True)

    def test_shoes(self):
        self.check("EUR 42", "42", "", "uomo", True, shoes=True)
        self.check("42", "42,5", "", "uomo", False, shoes=True)

    def test_half_sizes_and_thirds(self):
        for text in ("EUR 42.5", "EU 42,5", "42.5 EU", "42½ EU", "EUR 42 1/2"):
            self.assertEqual(leggi(text), {"EU": {"42.5"}}, text)
            self.check("EUR 42.5", text, "", "uomo", True, shoes=True)
            self.check("EUR 42", text, "", "uomo", False, shoes=True)
            self.check(text, "42 EU", "", "uomo", False, shoes=True)
        for text in ("EUR 44 2/3", "44 2/3 EU", "44⅔"):
            self.check("EUR 44", text, "", "uomo", False, shoes=True)
            self.check("EUR 44 2/3", text, "", "uomo", True, shoes=True)

    def test_frazione_senza_unita_nel_titolo_delle_scarpe(self):
        for titolo in (
            "Gazelle 44⅔",
            "Gazelle 44 2/3",
            "Gazelle 44½",
            "Gazelle 44 1/3",
            "44 EU, 44⅔",
        ):
            self.check("EUR 44", "44 EU", titolo, "uomo", None, shoes=True)
        for titolo in ("Gazelle JI2060", "Air 42", "Modello AB44⅔", "Modello 144⅔"):
            self.check("EUR 44", "44 EU", titolo, "uomo", True, shoes=True)
        self.check("EUR 44 2/3", "", "Gazelle 44⅔", "uomo", None, shoes=True)
        self.check("EUR 44 2/3", "44⅔ EU", "Gazelle 44⅔", "uomo", True, shoes=True)

    def test_frazioni_con_unita_straniere(self):
        for titolo in (
            "Nike EU 44 US 10 1/2",
            "Nike US 10 1/2",
            "Nike EU 44, 28 1/2 cm",
            "UK: 10½",
            "USA 10½",
            "JP 28½",
            "cm: 28 1/2",
        ):
            self.check("EUR 44", "44", titolo, "uomo", True, shoes=True)
        self.check(
            "EUR 45 1/3", "45⅓ EU", "EU 45 1/3 UK 10 1/2", "uomo", True, shoes=True
        )
        self.check("EUR 44", "44 EU", "44 2/3 UK 10", "uomo", None, shoes=True)

    def test_prices_are_not_sizes(self):
        for text in (
            "EUR 42,50",
            "42.50 EU",
            "42,50 €",
            "42.50",
            "€ 42",
            "42 €",
            "50 euro",
        ):
            self.assertEqual(leggi(text), {}, text)
            for wanted in ("42", "50"):
                self.check(wanted, text, "", "uomo", None, shoes=True)
        for space in ("  ", "\u00a0", " \u00a0", "\u202f", "\n  "):
            for text in (f"42,50{space}€", f"€{space}42", f"EUR{space}42,50"):
                self.assertEqual(leggi(text), {}, repr(text))
        self.check("50", "", "Sneakers taglia 42,50 €", "uomo", None, shoes=True)
        self.check("44", "", "Sneakers taglia 44, 42,50 €", "uomo", True, shoes=True)
        self.check("44", "44 EU 50 €", "", "uomo", True, shoes=True)
        self.check("M", "M 25 €", "", "uomo", True)
        # Un elenco di taglie resta un elenco.
        self.assertEqual(leggi("40,42,44"), {"numero": {"40", "42", "44"}})

    def test_missing_length_is_not_a_confirmation(self):
        note = self.check("W32 L34", "W32", "", "uomo", None)
        self.assertEqual(note, taglie.SENZA_LUNGHEZZA)
        self.check("W32 L34", "W32", "Jeans 32x34", "uomo", True)
        self.check("W32", "W32", "", "uomo", True)

    def test_label_and_title_must_agree(self):
        for wanted, label, title, shoes in (
            ("44", "42", "Scarpe taglia 44", True),
            ("44", "44", "Scarpe taglia 42", True),
            ("IT 48", "IT 48", "Giacca IT 50", False),
            ("M", "M", "Maglione taglia L", False),
            ("W32 L34", "W32 L32", "Jeans L34", False),
        ):
            note = self.check(wanted, label, title, "uomo", None, shoes)
            self.assertEqual(note, taglie.DISCORDI)
        self.check("44", "44", "Scarpe taglia 44", "uomo", True, shoes=True)

    def test_unknown(self):
        self.check("M", None, "Maglione", "uomo", None)
        self.check("M", "Taglia unica", "", "uomo", None)


class MeasureTests(unittest.TestCase):
    def test_descriptions(self):
        for text, expected in [
            (
                "Misure: lunghezza 97 cm vita 38 cm cavallo 27 cm coscia 25 cm Taglia: EU 40",
                {"lunghezza": 97, "vita": 38, "cavallo": 27, "coscia": 25},
            ),
            ("Mezza vita: 35,5 cm\nCirconferenza vita: 71 cm", {"vita": 35.5}),
            ("circonferenza vita: 78 cm", {"vita": 39}),
            ("Cavallo (vita anteriore): 29 cm circa", {"cavallo": 29}),
            ("Vita: 40 cm\nCavallo posteriore: 35-36 cm", {"vita": 40}),
            ("Vita in piano: circa 41–42 cm", {"vita": 41.5}),
            ("Lunghezza totale (dalla vita all’orlo): 107 cm", {"lunghezza": 107}),
            ("da ascella Ad ascella Circa 52 cm", {"petto": 52}),
            ("Larghezza vita: cm 41", {"vita": 41}),
            ("Jeans vita alta taglia 42", {}),
            ("vita bassa: taglia 42", {}),
        ]:
            with self.subTest(text=text):
                self.assertEqual(leggi_misure(text), expected)

    def test_verdict(self):
        for other, expected in [
            (JEANS, "probabile"),
            ({"vita": 42.5, "cavallo": 29}, "probabile"),
            ({"vita": 42}, "da verificare"),
            ({"cavallo": 28, "coscia": 30}, "da verificare"),
            (JEANS | {"vita": 44}, "da verificare"),
            (JEANS | {"vita": 36}, "improbabile"),
            (JEANS | {"interna": 90}, "da verificare"),
            ({}, None),
        ]:
            with self.subTest(other=other):
                self.assertEqual(confronta_misure("jeans", JEANS, other)[0], expected)


class StoreTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        folder = self.enterContext(tempfile.TemporaryDirectory())
        self.enterContext(patch.dict(os.environ, BUYWISE_DATA_DIR=folder))
        self.file = Path(folder) / "preferenze.json"

    def test_first_use_refusal_and_delete(self):
        self.assertEqual(taglie.mie_preferenze(), {"stato": "da_chiedere"})
        self.assertEqual(
            taglie.salva_preferenze(non_chiedere=True)["stato"], "non_chiedere"
        )
        # Dire se si ha Prime non cambia il rifiuto.
        self.assertEqual(taglie.salva_preferenze(prime=True)["stato"], "non_chiedere")
        self.assertIs(taglie.prime_salvato(), True)
        self.assertEqual(taglie.cancella_preferenze(), {"stato": "da_chiedere"})
        self.assertFalse(self.file.exists())

    def test_save_by_brand(self):
        taglie.salva_preferenze(capo="jeans", taglia="IT 48", genere="uomo")
        taglie.salva_preferenze(capo="jeans", taglia="EUR 42", marca="Zara")
        data = taglie.salva_preferenze(capo="jeans", taglia="EUR 44", marca="zara")
        self.assertEqual(
            data["capi"]["jeans"]["taglie"],
            [{"taglia": "IT 48"}, {"taglia": "EUR 44", "marca": "zara"}],
        )
        taglie.salva_preferenze(capo="jeans", misure={"vita": 42})
        data = taglie.salva_preferenze(capo="jeans", misure={"coscia": 30})
        self.assertEqual(data["capi"]["jeans"]["misure"], {"vita": 42, "coscia": 30})
        self.assertNotIn("jeans", taglie.cancella_preferenze("jeans").get("capi", {}))

    def test_outside_docker_only_the_user_can_read(self):
        with (
            patch.dict(os.environ, BUYWISE_DATA_DIR=""),
            patch("buywise.vestiti.taglie.Path.home", return_value=self.file.parent),
        ):
            taglie.salva_preferenze(prime=False)
            mode = (self.file.parent / ".buywise/preferenze.json").stat().st_mode
        self.assertEqual(stat.S_IMODE(mode), 0o600)

    def test_custom_folder_is_private_too(self):
        taglie.salva_preferenze(prime=False)
        self.assertEqual(stat.S_IMODE(self.file.stat().st_mode), 0o600)
        with patch.dict(os.environ, BUYWISE_DOCKER="0"):
            taglie.salva_preferenze(prime=False)
        self.assertEqual(stat.S_IMODE(self.file.stat().st_mode), 0o600)
        with patch.dict(os.environ, BUYWISE_DOCKER="1"):
            taglie.salva_preferenze(prime=True)
        self.assertEqual(stat.S_IMODE(self.file.stat().st_mode), 0o644)

    def test_two_apps_saving_together_lose_nothing(self):
        read = taglie._carica

        def slow():
            data = read()
            time.sleep(0.02)
            return data

        garments = ["jeans", "maglie", "giacche", "scarpe", "camicie"]
        with patch("buywise.vestiti.taglie._carica", slow):
            with ThreadPoolExecutor(len(garments)) as pool:
                list(
                    pool.map(
                        lambda g: taglie.salva_preferenze(capo=g, colori=["blu"]),
                        garments,
                    )
                )
        self.assertCountEqual(read()["capi"], garments)

    def test_busy_file_is_said(self):
        with (
            patch("buywise.vestiti.taglie.ATTESA", 0),
            patch("buywise.vestiti.taglie.freno._prendi", return_value=False),
        ):
            with self.assertRaisesRegex(ValueError, "Riprova"):
                taglie.cancella_preferenze()

    def test_rejects_bad_input(self):
        for args in (
            {},
            {"taglia": "IT 48"},
            {"capo": "jeans", "taglia": "boh"},
            {"capo": "jeans", "misure": {"vita": 84}},
        ):
            with self.subTest(args=args), self.assertRaises(ValueError):
                taglie.salva_preferenze(**args)
        self.file.write_text("{rotto")
        with self.assertRaises(ValueError):
            taglie.mie_preferenze()
        with self.assertRaises(ValueError):
            taglie.salva_preferenze(prime=True)
        self.assertEqual(self.file.read_text(), "{rotto")

    async def test_suola_in_centimetri_non_cambia_numero(self):
        annuncio = {
            "dichiarato": {"taglia": "44 EU"},
            "offerta": {"titolo": "Nike", "dettagli": "Suola interna 28 1/2 cm"},
        }
        with patch.object(taglie, "detail", return_value=annuncio):
            risultato = await taglie.valuta_taglia(
                "scarpe", url="https://example.com/x", mia_taglia="EUR 44"
            )
        self.assertEqual(risultato["dalla_taglia"], "stesso numero")

    async def test_verdict_from_listing(self):
        self.assertEqual(
            (await taglie.valuta_taglia("jeans", taglia_annuncio="W32"))["esito"],
            "taglia_utente_mancante",
        )
        taglie.salva_preferenze(capo="jeans", taglia="IT 48", genere="uomo")
        far = await taglie.valuta_taglia("jeans", taglia_annuncio="EUR 34")
        self.assertEqual(far["esito"], "improbabile")
        same = await taglie.valuta_taglia("jeans", taglia_annuncio="IT 48")
        self.assertEqual(same["esito"], "da verificare")
        self.assertIn("la vita, il cavallo davanti", same["domanda_venditore"])
        taglie.salva_preferenze(capo="jeans", misure=JEANS)
        listing = {
            "dichiarato": {"taglia": "IT 42 | W32"},
            "offerta": {
                "titolo": "Jeans",
                "dettagli": "Vita: 42 cm\nCavallo: 28 cm\nCoscia: 30 cm",
            },
        }
        with patch("buywise.vestiti.taglie.detail", return_value=listing):
            good = await taglie.valuta_taglia(
                "pantaloni", url="https://www.vinted.it/x"
            )
        self.assertEqual(good["esito"], "probabile")
        self.assertIn("jeans", good["nota"])
        self.assertNotIn("domanda_venditore", good)

    async def test_near_size_is_not_ruled_out(self):
        taglie.salva_preferenze(capo="maglie", taglia="M", genere="uomo")
        for size, expected in (("L", "da verificare"), ("XXL", "improbabile")):
            result = await taglie.valuta_taglia("maglie", taglia_annuncio=size)
            self.assertEqual(result["esito"], expected)


class SearchTests(unittest.IsolatedAsyncioTestCase):
    async def test_order_and_notes(self):
        offers = [
            Offer(
                titolo=f"Jeans {n}", url=f"https://www.vinted.it/items/{n}",
                prezzo=1000, taglia=size, condizione="usato",
            )
            for n, size in enumerate(["IT 44 | W34", None, "IT 42 | W32", "IT 34 | W24", "IT 48"])
        ]  # fmt: skip
        folder = self.enterContext(tempfile.TemporaryDirectory())
        self.enterContext(patch.dict(os.environ, BUYWISE_DATA_DIR=folder))
        with patch("buywise.vestiti.capi.fetch", return_value=(offers, {})) as fetch:
            taglie.salva_preferenze(prime=True)
            result = await capi.trova_capi(["jeans"], "uomo", "IT 48", siti=["vinted"])
        self.assertIs(fetch.call_args.kwargs["prime"], True)
        rows = result[0]["offerte"]
        self.assertEqual([r["titolo"][-1] for r in rows], ["4", "2", "1", "0"])
        self.assertEqual(rows[0]["taglia"], "IT 48")
        self.assertIn(f"da verificare: {taglie.COMPATIBILE}", rows[1]["taglia"])
        json.dumps(rows)


if __name__ == "__main__":
    unittest.main()
