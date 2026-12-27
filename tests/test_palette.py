import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from buywise.base.offers import Offer
from buywise.vestiti import capi, taglie
from buywise.vestiti.palette import STAGIONI, TRATTI, consiglia_palette


class PaletteTests(unittest.TestCase):
    def test_typical_traits(self):
        for season, traits in TRATTI.items():
            with self.subTest(season=season):
                result = consiglia_palette(*traits, foto_affidabile=True)
                self.assertEqual(
                    (result["palette"], result["sicurezza"]), (season, "buona")
                )
                self.assertNotIn("alternativa", result)

    def test_doubt_gives_an_alternative(self):
        result = consiglia_palette("incerto", "scuro", "bassa", True)
        self.assertEqual(result["palette"], "autunno")
        self.assertEqual(result["alternativa"]["palette"], "inverno")
        self.assertIn("foto", result)
        result = consiglia_palette(*TRATTI["estate"], foto_affidabile=False)
        self.assertEqual(result["sicurezza"], "bassa")

    def test_colors_are_searchable(self):
        for season, colors in STAGIONI.items():
            self.assertFalse(set(colors["consigliati"]) & set(colors["evita"]))
            for color in colors["consigliati"] + colors["evita"]:
                with self.subTest(season=season, color=color):
                    self.assertTrue(capi._color_ids(color))


class PreferenceTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        folder = self.enterContext(tempfile.TemporaryDirectory())
        self.enterContext(patch.dict(os.environ, BUYWISE_DATA_DIR=folder))
        self.file = Path(folder) / "preferenze.json"

    def test_offer_once_then_reuse(self):
        *_, used, offer = taglie.usa_preferenze("tute", None, "cotone")
        self.assertEqual(used, {})
        self.assertIn("i pantaloni della tuta", offer["domanda"])
        # La chiamata suggerita all'assistente funziona così com'è.
        eval(offer["se_si"], {"salva_preferenze": taglie.salva_preferenze})
        self.assertEqual(
            taglie.usa_preferenze("tute", None, None),
            (None, "cotone", {"materiale": "cotone"}, None),
        )
        self.assertIsNone(taglie.usa_preferenze("tute", None, "Cotone")[3])
        self.assertEqual(
            taglie.usa_preferenze("tute", None, "qualsiasi"), (None, None, {}, None)
        )
        # Vale solo per quel capo.
        self.assertIsNone(taglie.usa_preferenze("maglie", None, None)[1])

    def test_refusal_is_remembered(self):
        offer = taglie.usa_preferenze("maglie", "bianco", None)[3]
        eval(offer["se_no"], {"salva_preferenze": taglie.salva_preferenze})
        self.assertIsNone(taglie.usa_preferenze("maglie", "bianca", None)[3])
        self.assertIsNotNone(taglie.usa_preferenze("maglie", "nero", None)[3])
        data = taglie.salva_preferenze(capo="maglie", colori=["bianco"])
        self.assertEqual(data["capi"]["maglie"], {"colori": ["bianco"]})
        # Un colore salvato non equivale a una taglia salvata.
        self.assertEqual(data["stato"], "da_chiedere")

    def test_size_refusal_survives_a_color(self):
        taglie.salva_preferenze(non_chiedere=True)
        data = taglie.salva_preferenze(capo="maglie", colori=["nero"])
        self.assertEqual(data["stato"], "non_chiedere")

    def test_forget_and_many_favourites(self):
        taglie.salva_preferenze(capo="maglie", materiali=["lana", "cotone"])
        self.assertIsNone(taglie.usa_preferenze("maglie", None, None)[1])
        data = taglie.salva_preferenze(capo="maglie", dimentica=["lana"])
        self.assertEqual(data["capi"]["maglie"], {"materiali": ["cotone"]})
        with self.assertRaises(ValueError):
            taglie.salva_preferenze(materiali=["lana"])

    def test_palette_saved_corrected_and_deleted(self):
        data = taglie.salva_preferenze(palette="autunno")
        self.assertEqual(data["palette"]["stagione"], "autunno")
        data = taglie.salva_preferenze(palette_evita=["rosa"])
        self.assertEqual(data["palette"]["evita"], ["rosa"])
        self.assertEqual(
            data["palette"]["consigliati"], STAGIONI["autunno"]["consigliati"]
        )
        taglie.salva_preferenze(capo="jeans", taglia="W32")
        data = taglie.cancella_preferenze(solo_palette=True)
        self.assertNotIn("palette", data)
        self.assertIn("jeans", data["capi"])

    def test_unreadable_file_does_not_stop_a_search(self):
        self.file.write_text("{rotto")
        self.assertEqual(
            taglie.usa_preferenze("tute", None, "cotone"), (None, "cotone", {}, None)
        )

    async def search(self, site, **args):
        offer = Offer(
            titolo="Pantaloni tuta",
            url=f"https://www.{site}.it/items/1",
            prezzo=1000,
        )
        with patch("buywise.vestiti.capi.fetch", return_value=([offer], {})) as fetch:
            result = await capi.trova_capi(
                ["pantaloni tuta"], "uomo", "L", capo="tute", siti=[site], **args
            )
        json.dumps(result[0])
        return result[0], fetch.call_args.kwargs

    async def test_search_proposals(self):
        data, _ = await self.search("vinted", materiale="cotone")
        texts = [p["domanda"] for p in data["proposte"]]
        self.assertIn("cotone", texts[0])
        self.assertIn("venditore", texts[1])
        taglie.salva_preferenze(capo="tute", materiali=["cotone"])
        data, plan = await self.search("vinted")
        self.assertEqual(data["preferenze_usate"], {"materiale": "cotone"})
        self.assertIn(("material_ids[]", 44), plan["extra"])
        self.assertEqual(len(data["proposte"]), 1)
        data, _ = await self.search("amazon")
        self.assertNotIn("proposte", data)


if __name__ == "__main__":
    unittest.main()
