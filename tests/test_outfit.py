"""Test offline dell'outfit completo. Annunci e foto sintetici."""

import unittest
from itertools import count
from unittest.mock import patch

import httpx

from buywise import server
from buywise.base.offers import Offer
from buywise.ricerca import markets
from buywise.vestiti import outfit
from tests.test_ambiente import freno_nuovo
from tests.test_capi import SHIPPED, jpeg, subito_page, vinted_card

NUMERI = count(1)


def offer(price, **kwargs):
    kwargs.setdefault("url", f"https://example.org/{next(NUMERI)}")
    return Offer(titolo="Capo", prezzo=price, **kwargs)


def amazon(price):
    fee = 0 if price >= 3500 else 399
    return offer(price, commissioni=0, spedizione_stimata=fee)


class TotalTests(unittest.TestCase):
    def test_amazon_shipping_is_paid_once_and_free_above_threshold(self):
        for prices, prime, expected in [
            ([1000], None, 1399),
            ([1000, 1500], None, 2899),
            ([2000, 1500], None, 3500),
            ([1000, 1500], True, 2500),
        ]:
            with self.subTest(prices=prices, prime=prime):
                self.assertEqual(outfit.conto(map_amazon(prices), prime), expected)

    def test_unknown_costs_are_declared(self):
        items = [offer(1000), offer(1000, commissioni=0, spedizione=500)]
        row = outfit._riepilogo(list(enumerate(items, 1)), 3000, None)
        self.assertEqual(row["totale"], "da 25,00 €")
        self.assertEqual(row["resta"], "5,00 €")
        self.assertIn("da confermare", row["entro_budget"])
        self.assertEqual(row["costi_non_dichiarati_per"], [1])

    def test_over_budget(self):
        items = [(1, offer(1000, commissioni=0, spedizione=0))]
        row = outfit._riepilogo(items, 900, None)
        self.assertEqual((row["entro_budget"], row["supera_di"]), (False, "1,00 €"))
        self.assertEqual(row["totale"], "10,00 €")


def map_amazon(prices):
    return [amazon(price) for price in prices]


class ProposalTests(unittest.TestCase):
    def test_budget_and_variety(self):
        cheap, dear = (
            offer(price, commissioni=0, spedizione=0) for price in (1000, 6000)
        )
        other_cheap, other_dear = (
            offer(price, commissioni=0, spedizione=0) for price in (1000, 6000)
        )
        pools = [[(1, dear), (2, cheap)], [(3, other_dear), (4, other_cheap)]]
        combos = outfit._proposte(pools, [], None, 7000, None)
        numbers = [[n for n, _ in combo] for combo in combos]
        self.assertNotIn([1, 3], numbers)
        self.assertCountEqual(numbers, [[1, 4], [2, 3], [2, 4]])
        # La seconda proposta non ripete i capi della prima.
        self.assertFalse(set(numbers[0]) & set(numbers[1]))

    def test_same_listing_with_another_link(self):
        same, again = (
            Offer(
                titolo="Capo",
                url=f"https://www.subito.it/x.htm{end}",
                prezzo=1000,
                spedizione=0,
                commissioni=0,
            )
            for end in ("", "?ref=2")
        )
        pools = [[(1, same)], [(2, again)]]
        combos = outfit._proposte(pools, [], None, 5000, None)
        self.assertFalse([c for c in combos if len(c) == 2])

    def test_proposals_reach_the_wanted_spend(self):
        cheap, mid, dear = (
            offer(price, commissioni=0, spedizione=0) for price in (300, 9000, 12000)
        )
        pools = [[(1, cheap), (2, mid)], [(3, cheap), (4, dear)]]
        combos = outfit._proposte(pools, [], 18000, 30000, None)
        self.assertEqual([n for n, _ in combos[0]], [2, 4])
        # Con un minimo e nessun tetto si resta vicini alla cifra.
        combos = outfit._proposte([[(1, dear), (2, mid)]], [], 8900, None, None)
        self.assertEqual(combos[0][0][0], 2)

    def test_shares_add_up_to_the_range(self):
        pieces = [
            outfit.Pezzo(nome="x", ricerche=["xx"], taglia="M", tipo=kind)
            for kind in ("vestiti", "vestiti", "scarpe")
        ]
        shares = outfit._quote(pieces, 18000, 30000)
        self.assertGreater(shares[2][0], shares[0][0])
        self.assertAlmostEqual(sum(low for low, _ in shares), 18000, delta=3)
        self.assertLessEqual(sum(high for _, high in shares), 30000)

    def test_room_for_undeclared_shipping_comes_first(self):
        tight = offer(4900)
        sure = offer(4900, commissioni=0, spedizione=0)
        combos = outfit._proposte([[(1, tight), (2, sure)]], [], None, 5000, None)
        self.assertEqual([c[0][0] for c in combos], [2, 1])

    def test_hand_pickup_is_last(self):
        pickup = offer(1000, solo_ritiro=True)
        combos = outfit._proposte(
            [[(1, pickup), (2, offer(1000))]], [], None, 5000, None
        )
        self.assertEqual([c[0][0] for c in combos], [2, 1])

    def test_every_shown_item_fits_with_the_others(self):
        def rows(*prices):
            return [("vinted", offer(p), (True, ""), 0) for p in prices]

        pools, _ = outfit._scegli([rows(7500, 5000, 1000), rows(6000, 2000)], 8000, 1)
        self.assertEqual([p[0][1].prezzo for p in pools], [1000, 2000])
        pools, _ = outfit._scegli([rows(7500, 5000, 1000), rows(6000, 2000)], 8000, 5)
        self.assertEqual(
            [[r[1].prezzo for r in p] for p in pools], [[5000, 1000], [6000, 2000]]
        )


class ToolTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        freno_nuovo(self)
        markets._ricordate.clear()
        outfit._visti.clear()
        self.seen = []

    def client(self):
        def handler(request):
            self.seen.append(request.url)
            query = request.url.params.get("search_text") or request.url.params.get("q")
            shoes = "scarpe" in (query or "")
            if request.url.host == "www.vinted.it":
                if shoes:
                    page = vinted_card(11, "Scarpe basse", "42", "30.00", "32.00")
                    page += vinted_card(12, "Scarpe basse", "45", "10.00", "11.00")
                else:
                    page = vinted_card(1, "Chino slim", "IT 42 | W32", "60.00", "63.00")
                    page += vinted_card(
                        2, "Chino slim", "IT 42 | W32", "20.00", "21.70"
                    )
                return httpx.Response(200, text=page)
            if request.url.host == "www.subito.it":
                title = "Scarpe basse 42" if shoes else "Chino slim W32"
                return httpx.Response(200, text=subito_page((title, "", SHIPPED)))
            if request.url.host in ("images1.vinted.net", "images.sbito.it"):
                return httpx.Response(200, content=jpeg())
            return httpx.Response(403)

        return httpx.AsyncClient(transport=httpx.MockTransport(handler))

    async def complete(self, budget=8000, names=("chino", "scarpe"), **kwargs):
        pieces = {
            "chino": outfit.Pezzo(
                nome="pantaloni", ricerche=["chino slim"], taglia="W32"
            ),
            "scarpe": outfit.Pezzo(
                nome="scarpe", ricerche=["scarpe basse"], taglia="EUR 42", tipo="scarpe"
            ),
        }
        with patch(
            "buywise.vestiti.outfit.httpx.AsyncClient", return_value=self.client()
        ):
            return await outfit.completa_outfit(
                [pieces[n] for n in names],
                "uomo",
                budget,
                **{"priorita": "risparmio"} | kwargs,
            )

    async def test_same_listing_is_not_used_twice(self):
        same = offer(1000, commissioni=0, spedizione=0)
        other = offer(1500, commissioni=0, spedizione=0)
        pools = [[(1, same), (2, other)], [(3, same.model_copy())]]
        combos = outfit._proposte(pools, [], None, 5000, None)
        self.assertEqual([[n for n, _ in c] for c in combos], [[2, 3]])
        # Un pezzo già scelto non torna fra le proposte.
        self.assertEqual(outfit._proposte([[(1, same)]], [same], None, 5000, None), [])

    async def test_only_duplicates_are_not_blamed_on_the_budget(self):
        with patch("buywise.vestiti.outfit._ripetuti", return_value=True):
            data, _ = await self.complete(siti=["vinted"])
        self.assertNotIn("servono_almeno", data)
        self.assertIn("più pezzi", data["nota_proposte"])

    async def test_chosen_piece_is_not_offered_again(self):
        first, _ = await self.complete(names=("chino",), siti=["vinted"])
        link = first["pezzi"][0]["offerte"][0]["url"]
        data, *_ = await self.complete(
            names=("chino",), siti=["vinted"], gia_scelti=[link], budget=20000
        )
        shown = [o["url"] for o in data["pezzi"][0]["offerte"]]
        self.assertNotIn(link, shown)

    async def test_no_time_left_says_which_pieces(self):
        with patch("buywise.vestiti.outfit.TEMPO", 0):
            (data,) = await self.complete(siti=["vinted"])
        self.assertEqual(data["non_cercati"], ["pantaloni", "scarpe"])
        self.assertNotIn("non_trovati", data)

    async def test_one_budget_for_all(self):
        data, sheet = await self.complete(siti=["vinted"])
        trousers, shoes = (g["offerte"] for g in data["pezzi"])
        # I pantaloni da 63 € non lasciano abbastanza per le scarpe.
        self.assertEqual([o["prezzo"][:5] for o in trousers], ["21,70"])
        self.assertEqual([o["n"] for o in shoes], [2])
        (best,) = data["proposte"]
        self.assertEqual((best["capi"], best["totale"]), ([1, 2], "da 53,70 €"))
        self.assertEqual(best["costi_non_dichiarati_per"], [1, 2])
        self.assertIn("come_mostrare", data)
        self.assertTrue(sheet.data)

    async def test_budget_too_low(self):
        data, _ = await self.complete(budget=4000, siti=["vinted"])
        self.assertEqual(data["proposte"], [])
        self.assertEqual(data["servono_almeno"], "53,70 €")

    async def test_replace_one_piece_and_total(self):
        data, _ = await self.complete()
        kept = data["pezzi"][0]["offerte"][0]["url"]
        again, _ = await self.complete(names=["scarpe"], gia_scelti=[kept])
        self.assertEqual(again["gia_scelti"][0]["url"], kept)
        best = again["proposte"][0]
        url = next(
            o["url"] for o in again["pezzi"][0]["offerte"] if o["n"] == best["capi"][0]
        )
        total = await outfit.totale_outfit([kept, url], 8000)
        self.assertEqual(total["totale"], best["totale"])

    async def test_around_a_total(self):
        data, _ = await self.complete(
            9500, siti=["vinted"], budget_tipo="circa", priorita=None
        )
        best = data["proposte"][0]
        self.assertEqual(best["totale"], "da 95,00 €")
        self.assertEqual(best["rispetto_alla_cifra"], "uguale")
        self.assertIn("nota_budget", data)

    async def test_priority_must_be_asked(self):
        with self.assertRaisesRegex(ValueError, "chiedi all'utente"):
            await self.complete(priorita=None)

    async def test_unknown_link_is_refused(self):
        with self.assertRaisesRegex(ValueError, "Ripeti la ricerca"):
            await outfit.totale_outfit(["https://www.vinted.it/items/9"], 8000)

    async def test_missing_piece_is_named(self):
        data, _ = await self.complete(siti=["vinted", "amazon"], condizione="usato")
        self.assertNotIn("non_trovati", data)
        outfit_piece = outfit.Pezzo(
            nome="scarpe", ricerche=["scarpe basse"], taglia="EUR 38", tipo="scarpe"
        )
        with patch(
            "buywise.vestiti.outfit.httpx.AsyncClient", return_value=self.client()
        ):
            (data,) = await outfit.completa_outfit(
                [outfit_piece], "uomo", 8000, siti=["vinted"], priorita="risparmio"
            )
        self.assertEqual(data["non_trovati"], ["scarpe"])

    async def test_tools_are_registered_and_read_only(self):
        tools = {t.name: t for t in await server.mcp.list_tools()}
        for name in ("completa_outfit", "totale_outfit"):
            self.assertTrue(tools[name].annotations.readOnlyHint)
        self.assertCountEqual(
            tools["completa_outfit"].inputSchema["required"],
            ["pezzi", "genere", "budget"],
        )


if __name__ == "__main__":
    unittest.main()
