"""Test offline delle ricerche salvate. Annunci sintetici, nessuna richiesta ai siti."""

import asyncio
import contextlib
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import httpx

from buywise import server
from buywise.avvisi import avvisi, setup_avvisi
from tests.test_capi import vinted_card

ARGS = {"genere": "uomo", "taglia": "L", "siti": ["vinted"]}


class AlertTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.pages = {"www.vinted.it": vinted_card(1, "Giacca jeans", "L", "30.00")}
        self.seen = []
        self.now = 1_800_000_000.0
        for item in (
            patch.dict(os.environ, {"BUYWISE_DATA_DIR": folder.name}),
            patch("buywise.avvisi.avvisi.GAP", 0),
            patch("buywise.avvisi.avvisi.time.time", lambda: self.now),
            patch("buywise.avvisi.avvisi.httpx.AsyncClient", self.client),
        ):
            item.start()
            self.addCleanup(item.stop)

    def client(self, **_):
        def handler(request):
            self.seen.append(request.url)
            page = self.pages[request.url.host]
            if isinstance(page, Exception):
                raise page
            if isinstance(page, int):
                return httpx.Response(page)
            return httpx.Response(200, text=page)

        # Il patch riguarda il modulo httpx intero, quindi serve la classe originale.
        return CLIENT(transport=httpx.MockTransport(handler))

    async def save(self, name="Giacca", **changes):
        return await avvisi.salva_ricerca(name, ["giacca jeans"], **(ARGS | changes))

    async def later(self, hours=7, sent=True):
        self.now += hours * 3600
        news = await avvisi.periodic()
        if sent:
            avvisi.conferma(news)
        return news

    async def test_only_new_listings_alert(self):
        saved = await self.save()
        self.assertEqual((saved["adatti_adesso"], len(saved["offerte"])), (1, 1))
        self.assertFalse(saved["controllo_automatico"])
        self.assertEqual(await self.later(), [])
        self.pages["www.vinted.it"] += vinted_card(2, "Giacca jeans", "L", "20.00")
        (news,) = await self.later()
        self.assertEqual((news["annunci"], news["minimo"]), (1, 2000))
        self.assertEqual(await self.later(), [])
        listed = await avvisi.ricerche_salvate()
        self.assertTrue(listed["controllo_automatico"])
        (row,) = listed["ricerche"]
        self.assertEqual([o["url"][-6:] for o in row["nuove"]], ["2-capo"])
        self.assertEqual((await avvisi.ricerche_salvate())["ricerche"][0]["nuove"], [])

    async def test_unsuitable_listings_are_silent(self):
        await self.save(colore="blu")
        self.pages["www.vinted.it"] = (
            vinted_card(3, "Giacca jeans", "M")
            + vinted_card(4, "Pantaloni jeans", "L")
            + vinted_card(5, "Giacca jeans nera", "L")
            + vinted_card(7, "Giacca senza jeans", "L")
            + vinted_card(6, "Giacca jeans", "Unica")
        )
        self.assertEqual(await self.later(), [])
        (row,) = (await avvisi.ricerche_salvate())["ricerche"]
        self.assertEqual(row["siti"]["vinted"]["taglia_ignota_o_dubbia"], 1)

    async def test_converted_size_alerts_with_a_note(self):
        await self.save(taglia="IT 48")
        self.pages["www.vinted.it"] = vinted_card(8, "Giacca jeans", "IT 42 | W32")
        self.assertEqual(len(await self.later()), 1)
        (row,) = (await avvisi.ricerche_salvate())["ricerche"]
        (offer,) = row["nuove"]
        self.assertIn("W32, da verificare: ", offer["taglia"])

    async def test_right_waist_without_length_alerts_with_a_note(self):
        await self.save(taglia="W32 L34")
        self.pages["www.vinted.it"] = vinted_card(8, "Giacca jeans", "IT 42 | W32")
        self.assertEqual(len(await self.later()), 1)
        (row,) = (await avvisi.ricerche_salvate())["ricerche"]
        self.assertIn("lunghezza", row["nuove"][0]["taglia"])

    async def test_price_drop(self):
        card = lambda price, total: vinted_card(1, "Giacca jeans", "L", price, total)
        self.pages["www.vinted.it"] = card("30.00", "32.20")
        await self.save()
        self.pages["www.vinted.it"] = card("29.50", "31.70")
        self.assertEqual(await self.later(), [])
        self.pages["www.vinted.it"] = card("20.00", "21.70")
        self.assertEqual(len(await self.later()), 1)
        (row,) = (await avvisi.ricerche_salvate())["ricerche"]
        self.assertEqual(row["nuove"][0]["prezzo_prima"], "32,20 €")
        # Un rialzo seguito dallo stesso prezzo non avvisa di nuovo.
        for price in ("30.00", "20.00"):
            self.pages["www.vinted.it"] = card(
                price, "32.20" if price[0] == "3" else "21.70"
            )
            self.assertEqual(await self.later(), [])

    async def test_checks_are_infrequent_and_newest_first(self):
        await self.save()
        self.assertEqual(self.seen[0].params["order"], "newest_first")
        await self.later(1)
        await avvisi.ricerche_salvate()
        self.assertEqual(len(self.seen), 1)

    async def test_refusal_pauses_the_site_longer_each_time(self):
        self.pages["www.vinted.it"] = 403
        saved = await self.save()
        self.assertTrue(saved["siti"]["vinted"]["rifiutato"])
        self.assertIn("in_pausa_fino_a", saved["siti"]["vinted"])
        await self.save("Altra")
        await self.later(23)
        self.assertEqual(len(self.seen), 1)
        await self.later(7)
        self.assertEqual(len(self.seen), 2)
        await self.later(47)
        self.assertEqual(len(self.seen), 2)
        self.pages["www.vinted.it"] = vinted_card(1, "Giacca jeans", "L")
        self.assertEqual(len(await self.later(7)), 2)
        await self.later()
        self.assertEqual(len(self.seen), 6)

    async def test_one_process_claims_a_search(self):
        await self.save()
        self.now += 7 * 3600
        self.assertEqual(avvisi._claim("Giacca", ["vinted"], self.now), ["vinted"])
        self.assertEqual(avvisi._claim("Giacca", ["vinted"], self.now), [])
        # Se quel processo si chiude, un altro riprova dopo poco e non dopo 6 ore.
        self.now += avvisi.CLAIM
        self.assertEqual(avvisi._claim("Giacca", ["vinted"], self.now), ["vinted"])

    async def test_no_network_is_retried_soon(self):
        self.pages["www.vinted.it"] = httpx.ConnectError("rete assente")
        await self.save()
        (row,) = (await avvisi.ricerche_salvate())["ricerche"]
        self.assertEqual(row["ultimo_controllo"], "non ancora riuscito")
        self.assertEqual(len(self.seen), 1)
        self.pages["www.vinted.it"] = vinted_card(1, "Giacca jeans", "L")
        self.assertEqual(len(await self.later(1)), 1)
        # Ora che ha risposto valgono di nuovo le 6 ore.
        await self.later(5)
        self.assertEqual(len(self.seen), 2)

    async def test_server_error_is_not_a_refusal(self):
        self.pages["www.vinted.it"] = 500
        saved = await self.save()
        self.assertNotIn("rifiutato", saved["siti"]["vinted"])
        self.assertNotIn("in_pausa_fino_a", saved["siti"]["vinted"])
        await self.later(1)
        self.assertEqual(len(self.seen), 2)

    async def test_empty_result_is_an_answer(self):
        self.pages["www.vinted.it"] = "<title>Vinted</title>"
        await self.save()
        await self.later(1)
        self.assertEqual(len(self.seen), 1)

    async def test_refusal_survives_an_interruption(self):
        await self.save(siti=["vinted", "subito"])
        refused = asyncio.Event()

        async def handler(request):
            if request.url.host == "www.vinted.it":
                refused.set()
                return httpx.Response(403)
            await asyncio.Event().wait()

        self.now += 7 * 3600
        with patch(
            "buywise.avvisi.avvisi.httpx.AsyncClient",
            lambda **_: CLIENT(transport=httpx.MockTransport(handler)),
        ):
            task = asyncio.create_task(avvisi.check_due())
            await refused.wait()
            for _ in range(20):
                await asyncio.sleep(0)
            task.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await task
        self.now += avvisi.CLAIM + 1
        due = avvisi._claim("Giacca", ["vinted", "subito"], self.now)
        self.assertEqual(due, ["subito"])

    async def test_two_refusals_of_one_check_count_once(self):
        self.pages["www.vinted.it"] = 403
        await avvisi.salva_ricerca("Giacca", ["giacca jeans", "giubbotto"], **ARGS)
        with contextlib.closing(avvisi.connect()) as db:
            rows = db.execute("SELECT rifiuti FROM pause").fetchall()
        self.assertEqual([row[0] for row in rows], [1])

    async def test_failure_hidden_by_an_empty_page_is_retried(self):
        for order in ((200, 500), (500, 200)):
            answers = iter(order)

            def handler(request):
                self.seen.append(request.url)
                return httpx.Response(next(answers, 500), text="<title>Vinted</title>")

            self.seen.clear()
            with (
                self.subTest(order=order),
                patch(
                    "buywise.avvisi.avvisi.httpx.AsyncClient",
                    lambda **_: CLIENT(transport=httpx.MockTransport(handler)),
                ),
            ):
                await avvisi.salva_ricerca(
                    f"Giacca {order[0]}", ["giacca jeans", "giubbotto"], **ARGS
                )
                self.assertEqual(len(self.seen), 2)
                now = self.now + avvisi.RETRY
                due = avvisi._claim(f"Giacca {order[0]}", ["vinted"], now)
                self.assertEqual(due, ["vinted"])

    async def test_first_listings_not_shown_are_offered_later(self):
        self.pages["www.vinted.it"] = "".join(
            vinted_card(n, "Giacca jeans", "L", f"{n}.00", f"{n + 1}.00")
            for n in range(20, 33)
        )
        saved = await self.save()
        self.assertEqual((saved["adatti_adesso"], len(saved["offerte"])), (13, 8))
        # Nessuna notifica: c'erano già quando la ricerca è stata salvata.
        self.assertEqual(await self.later(0), [])
        (row,) = (await avvisi.ricerche_salvate())["ricerche"]
        self.assertEqual(len(row["nuove"]), 5)
        shown = {o["url"] for o in saved["offerte"]}
        self.assertFalse(shown & {o["url"] for o in row["nuove"]})

    async def test_interrupted_save_does_not_announce_old_listings(self):
        with patch("buywise.avvisi.avvisi._show", side_effect=RuntimeError):
            with self.assertRaises(RuntimeError):
                await self.save()
        self.assertEqual(await self.later(0), [])
        (row,) = (await avvisi.ricerche_salvate())["ricerche"]
        self.assertEqual(len(row["nuove"]), 1)

    async def test_only_the_broken_site_is_retried(self):
        self.pages["www.subito.it"] = 500
        await self.save(siti=["vinted", "subito"])
        self.seen.clear()
        await self.later(1)
        self.assertEqual([url.host for url in self.seen], ["www.subito.it"])

    async def test_unsent_alert_comes_back(self):
        await self.save()
        self.pages["www.vinted.it"] += vinted_card(2, "Giacca jeans", "L", "20.00")
        self.assertEqual(len(await self.later(sent=False)), 1)
        self.assertEqual(len(await self.later(1)), 1)
        self.assertEqual(await self.later(1), [])

    async def test_listings_not_shown_are_still_announced(self):
        await self.save()
        self.pages["www.vinted.it"] += "".join(
            vinted_card(n, "Giacca jeans", "L", f"{n}.00", f"{n + 1}.00")
            for n in range(20, 31)
        )
        self.now += 7 * 3600
        (row,) = (await avvisi.ricerche_salvate())["ricerche"]
        self.assertEqual((row["totale_nuove"], len(row["nuove"])), (11, 10))
        (news,) = await self.later(0)
        self.assertEqual(news["annunci"], 1)

    async def test_price_that_drops_during_the_alert_is_not_lost(self):
        await self.save()
        self.pages["www.vinted.it"] += vinted_card(2, "Giacca jeans", "L", "20.00")
        news = await self.later(sent=False)
        news[0]["avvisati"][0][1] += 500
        avvisi.conferma(news)
        self.assertEqual(len(await self.later(0)), 1)

    async def test_chat_stops_starting_checks(self):
        await self.save()
        await self.save("Altra")
        self.now += 7 * 3600
        self.seen.clear()
        await avvisi.check_due(0)
        self.assertEqual(self.seen, [])
        await avvisi.check_due()
        self.assertEqual(len(self.seen), 2)

    async def test_database_is_private_outside_docker(self):
        await self.save()
        file = Path(os.environ["BUYWISE_DATA_DIR"], "ricerche.sqlite")
        self.assertEqual(file.stat().st_mode & 0o777, 0o600)
        file.unlink()
        with patch.dict(os.environ, BUYWISE_DOCKER="0"):
            avvisi.connect().close()
        self.assertEqual(file.stat().st_mode & 0o777, 0o600)
        file.unlink()
        with patch.dict(os.environ, BUYWISE_DOCKER="1"):
            avvisi.connect().close()
        self.assertEqual(file.stat().st_mode & 0o777, 0o666)

    async def test_replace_delete_and_limit(self):
        await self.save()
        with self.assertRaisesRegex(ValueError, "Esiste già"):
            await self.save("giacca", taglia="M")
        (row,) = (await avvisi.ricerche_salvate())["ricerche"]
        self.assertEqual(row["criteri"]["taglia"], "L")
        await self.save("giacca", taglia="M", sostituisci=True)
        listed = await avvisi.ricerche_salvate()
        (row,) = listed["ricerche"]
        self.assertEqual(row["criteri"]["taglia"], "M")
        avvisi.elimina_ricerca("GIACCA")
        with self.assertRaises(ValueError):
            avvisi.elimina_ricerca("Giacca")
        with patch("buywise.avvisi.avvisi.MAX_SEARCHES", 1):
            await self.save("Prima")
            with self.assertRaises(ValueError):
                await self.save("Seconda")

    async def test_tools_are_registered(self):
        tools = {t.name: t for t in await server.mcp.list_tools()}
        self.assertCountEqual(
            tools["salva_ricerca"].inputSchema["required"],
            ["nome", "ricerche", "genere", "taglia"],
        )
        for name in ("elimina_ricerca", "salva_ricerca"):
            self.assertTrue(tools[name].annotations.destructiveHint)
        self.assertFalse(tools["ricerche_salvate"].annotations.readOnlyHint)
        self.assertIn("ricerche_salvate", tools)


class NotificationTests(unittest.TestCase):
    ROW = {
        "nome": '"; do shell script "x',
        "annunci": 2,
        "minimo": 2350,
        "valuta": "EUR",
        "avvisati": [["https://www.vinted.it/items/1", 2350]],
    }

    def run_check(self, code, output, docker=False):
        done = subprocess.CompletedProcess([], code, output, "")
        with (
            patch("buywise.avvisi.setup_avvisi.find_docker", return_value="/docker"),
            patch(
                "buywise.avvisi.setup_avvisi.subprocess.run", return_value=done
            ) as run,
        ):
            with contextlib.suppress(SystemExit):
                setup_avvisi.check(docker)
        return [call.args[0] for call in run.call_args_list]

    def test_untrusted_text_is_an_argument(self):
        local, script, confirm = self.run_check(0, json.dumps([self.ROW]))
        self.assertEqual(confirm, [*local, "--conferma"])
        self.assertEqual(local[0], sys.executable)
        self.assertEqual(local[-2:], ["-m", "buywise.avvisi.avvisi"])
        code = [script[i + 1] for i, part in enumerate(script) if part == "-e"]
        self.assertNotIn("do shell script", " ".join(code))
        self.assertIn(self.ROW["nome"], script[-2])
        self.assertIn("da 23,50 EUR", script[-1])

    def test_singular_and_plural(self):
        _, one = setup_avvisi.message({**self.ROW, "annunci": 1})
        _, many = setup_avvisi.message(self.ROW)
        self.assertTrue(one.startswith("1 annuncio nuovo o ribassato, da 23,50 EUR."))
        self.assertTrue(many.startswith("2 annunci nuovi o ribassati, da 23,50 EUR."))

    def test_silent_when_the_check_fails_or_nothing_is_new(self):
        self.assertEqual(len(self.run_check(1, "")), 1)
        self.assertEqual(len(self.run_check(0, "[]")), 1)

    def test_failed_notification_is_not_confirmed(self):
        rows = [{**self.ROW, "nome": name} for name in ("uno", "due", "tre")]
        calls, confirmed = [], []

        def run(command, **options):
            calls.append(command)
            if "--conferma" in command:
                confirmed.extend(json.loads(options["input"]))
            if command[0] == "/usr/bin/osascript" and "due" in command[-2]:
                raise subprocess.CalledProcessError(1, "osascript")
            return subprocess.CompletedProcess([], 0, json.dumps(rows), "")

        with patch("buywise.avvisi.setup_avvisi.subprocess.run", run):
            with self.assertRaises(SystemExit):
                setup_avvisi.check()
        self.assertEqual([row["nome"] for row in confirmed], ["uno", "tre"])

    def test_docker_is_optional(self):
        (docker,) = self.run_check(0, "[]", docker=True)
        self.assertEqual((docker[0], docker[-1]), ("/docker", "buywise.avvisi.avvisi"))


CLIENT = httpx.AsyncClient

if __name__ == "__main__":
    unittest.main()
