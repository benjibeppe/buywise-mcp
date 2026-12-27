"""Collegamento a Claude e Codex. Avvia il server vero, nessuna richiesta ai marketplace."""

import json
import os
import subprocess
import sys
import tomllib
import types
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock, patch

from buywise import collega, server
from buywise.carrello import setup_cart

ROOT = Path(__file__).parents[1]


class StdioTests(unittest.IsolatedAsyncioTestCase):
    async def test_same_tools_as_http(self):
        expected = [t.name for t in await server.mcp.list_tools()]
        self.assertEqual(
            collega.list_tools([sys.executable, "-m", "buywise.server", "--stdio"]),
            expected,
        )

    def test_dead_server(self):
        with self.assertRaises(OSError):
            collega.list_tools([sys.executable, "-c", "input()"])


class ClaudeConfigTests(unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / "claude_desktop_config.json"
        self.backup = Path(str(self.path) + ".buywise-backup")

    def servers(self):
        return json.loads(self.path.read_text(encoding="utf-8"))["mcpServers"]

    def test_new_file(self):
        self.assertTrue(collega.link_claude(self.path, "/buywise", ["server"]))
        self.assertEqual(
            self.servers(),
            {"buywise": {"command": "/buywise", "args": ["server"]}},
        )
        self.assertFalse(self.backup.exists())

    def test_keeps_existing_settings(self):
        original = {"mcpServers": {"altro": {"command": "x"}}, "tema": "è"}
        self.path.write_text(json.dumps(original), encoding="utf-8")
        self.assertTrue(collega.link_claude(self.path, "/buywise", ["server"]))
        self.assertEqual(set(self.servers()), {"altro", "buywise"})
        self.assertEqual(json.loads(self.path.read_text("utf-8"))["tema"], "è")
        self.assertEqual(json.loads(self.backup.read_text("utf-8")), original)
        self.assertFalse(collega.link_claude(self.path, "/buywise", ["server"]))

    def test_keeps_own_choices_and_the_first_copy(self):
        entry = {"command": "/vecchio", "args": [], "env": {"A": "1"}, "disabled": True}
        original = json.dumps({"mcpServers": {"buywise": entry}})
        self.path.write_text(original)
        collega.link_claude(self.path, "/buywise", ["server"])
        saved = self.servers()["buywise"]
        self.assertEqual(saved, entry | {"command": "/buywise", "args": ["server"]})
        second = self.path.read_text()
        collega.link_claude(self.path, "/altro", ["server"])
        self.assertEqual(self.backup.read_text(), original)
        previous = Path(str(self.backup) + "-precedente")
        self.assertEqual(previous.read_text(), second)
        self.assertEqual(previous.stat().st_mode & 0o777, 0o600)
        previous.chmod(0o644)
        collega.link_claude(self.path, "/ancora", ["server"])
        self.assertEqual(previous.stat().st_mode & 0o777, 0o600)

    def test_invalid_file_is_untouched(self):
        for text in ("{rotto", "[]", '{"mcpServers": []}'):
            with self.subTest(text=text):
                self.path.write_text(text)
                with self.assertRaises(ValueError):
                    collega.link_claude(self.path, "/buywise", ["server"])
                self.assertEqual(self.path.read_text(), text)


class CodexConfigTests(unittest.TestCase):
    OLD = """# Le mie scelte
model = "gpt"

[mcp_servers.buywise]
url = "http://127.0.0.1:18431/mcp"

[mcp_servers.buywise.http_headers]
X = "1"

[mcp_servers.buywise.tools.cerca]
approval_mode = "approve"

# Altro server
[mcp_servers.altro]
command = "x"
args = [
  "a",
]
"""

    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / "config.toml"

    def link(self):
        return collega.link_codex(self.path, "/con spazio/buywise", ["server"])

    def test_new_file(self):
        self.assertTrue(self.link())
        entry = tomllib.loads(self.path.read_text())["mcp_servers"]["buywise"]
        self.assertEqual(entry["command"], "/con spazio/buywise")
        self.assertFalse(self.link())

    def test_replaces_only_the_old_link(self):
        self.path.write_text(self.OLD)
        self.assertTrue(self.link())
        text = self.path.read_text()
        config = tomllib.loads(text)
        self.assertEqual(config["mcp_servers"]["altro"]["args"], ["a"])
        entry = config["mcp_servers"]["buywise"]
        self.assertEqual(entry["tools"], {"cerca": {"approval_mode": "approve"}})
        self.assertNotIn("url", entry)
        self.assertNotIn("http_headers", entry)
        for comment in ("# Le mie scelte", "# Altro server"):
            self.assertIn(comment, text)
        backup = self.path.with_name("config.toml.buywise-backup")
        self.assertEqual(backup.read_text(), self.OLD)
        self.assertFalse(self.link())

    def test_keeps_own_choices(self):
        self.path.write_text("""[mcp_servers.buywise]
command = "/vecchio"
args = []
enabled = false
tool_timeout_sec = 300
[mcp_servers.buywise.env]
"A.B" = "uno \\"due\\""
""")
        self.assertTrue(self.link())
        entry = tomllib.loads(self.path.read_text())["mcp_servers"]["buywise"]
        self.assertEqual(entry["command"], "/con spazio/buywise")
        self.assertEqual((entry["enabled"], entry["tool_timeout_sec"]), (False, 300))
        self.assertEqual(entry["env"], {"A.B": 'uno "due"'})
        self.assertFalse(self.link())

    def test_address_credentials_do_not_move_to_the_command(self):
        self.path.write_text("""[mcp_servers.buywise]
url = "http://127.0.0.1:18431/mcp"
bearer_token_env_var = "X"
enabled = false
startup_timeout_sec = 42
""")
        self.link()
        entry = tomllib.loads(self.path.read_text())["mcp_servers"]["buywise"]
        self.assertNotIn("bearer_token_env_var", entry)
        self.assertEqual(entry["startup_timeout_sec"], 42)
        self.assertIs(entry["enabled"], False)

    def test_unusual_or_invalid_file_is_untouched(self):
        for text in ("[rotto", 'mcp_servers = { buywise = { url = "x" } }'):
            with self.subTest(text=text):
                self.path.write_text(text)
                with self.assertRaises(ValueError):
                    self.link()
                self.assertEqual(self.path.read_text(), text)


class SettingsTests(unittest.TestCase):
    def test_personal_settings_reach_every_program(self):
        with TemporaryDirectory() as folder:
            Path(folder, ".env").write_text("BUYWISE_COUNTRY=DE\nAMAZON_COUNTRY=FR\n")
            env = {k: v for k, v in os.environ.items() if not k.endswith("_COUNTRY")}
            env |= {"BUYWISE_DATA_DIR": folder, "AMAZON_COUNTRY": "ES"}
            code = "from buywise.base import regions; print(regions.COUNTRY, regions.COUNTRIES['amazon'])"
            done = subprocess.run(
                [sys.executable, "-c", code],
                cwd=ROOT,
                env=env,
                capture_output=True,
                text=True,
                check=True,
            )
        # Le variabili già presenti prevalgono sul file.
        self.assertEqual(done.stdout.split(), ["DE", "ES"])


class InstallTests(unittest.TestCase):
    def test_both_ways_use_the_locked_versions(self):
        """installa.sh con uv e curl finti: nessuno scaricamento."""
        for local in (True, False):
            with self.subTest(local=local), TemporaryDirectory() as name:
                folder = Path(name)
                script = folder / "progetto" / "installa.sh"
                script.parent.mkdir()
                script.write_bytes((ROOT / "installa.sh").read_bytes())
                if local:
                    (script.parent / "pyproject.toml").touch()
                tools = folder / "bin"
                tools.mkdir()
                fakes = {
                    "uv": 'echo "uv $*" >> "$LOG"\n'
                    'case "$*" in "tool dir --bin") echo "$FAKE";; esac',
                    "curl": 'echo "curl $*" >> "$LOG"',
                    "buywise": "true",
                }
                for command, body in fakes.items():
                    (tools / command).write_text(f"#!/bin/sh\n{body}\n")
                    (tools / command).chmod(0o755)
                log = folder / "log"
                env = {
                    "PATH": f"{tools}:/usr/bin:/bin",
                    "HOME": name,
                    "FAKE": str(tools),
                    "LOG": str(log),
                }
                subprocess.run(["sh", script], env=env, check=True, timeout=20)
                text = log.read_text()
                self.assertRegex(text, r"uv export .*--frozen")
                self.assertRegex(text, r"uv tool install .*--constraints ")
                self.assertEqual("uv.lock" in text, not local)


class CartSetupTests(unittest.TestCase):
    def test_only_real_changes_block_the_docker_file(self):
        text = setup_cart.override_text()
        header, rest = text.split(b"\n", 1)
        for data, custom in [
            (text, False),
            (b"# Generato da setup_cart.py\n" + rest, False),
            (b"# Mio file\n" + rest, True),
            (text.replace(b"/bridge", b"/altro"), True),
            (text + b"# aggiunta\n", True),
        ]:
            with self.subTest(data=data[:40]):
                self.assertIs(setup_cart.personalizzato(data), custom)

    def test_missing_chrome_is_explained(self):
        login = types.SimpleNamespace(Error=RuntimeError, main=None)
        for error, words in [
            ("Chromium distribution 'chrome' is not found at /x", "non trovato"),
            ("Target closed /Users/nome", "Chiudi"),
        ]:
            login.main = Mock(side_effect=RuntimeError(error))
            with (
                self.subTest(error),
                patch.object(sys, "platform", "darwin"),
                patch("buywise.carrello.prova_sessione", login, create=True),
                patch.dict(sys.modules, {"buywise.carrello.prova_sessione": login}),
                self.assertRaises(SystemExit) as raised,
            ):
                setup_cart.main(login=True)
            self.assertIn(words, str(raised.exception))
            self.assertNotIn("/", str(raised.exception).replace(".com/chrome", ""))


if __name__ == "__main__":
    unittest.main()
