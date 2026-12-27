"""Comando buywise: avvia il server e lo collega alle app."""

import os
import sys

HELP = """BuyWise

  buywise collega              collega BuyWise a Claude e Codex
  buywise carrello             attiva il carrello Amazon.it (macOS)
  buywise carrello --accesso   rifà l'accesso ad Amazon
  buywise avvisi               attiva gli avvisi delle ricerche salvate (macOS)
  buywise avvisi --prova       mostra una notifica di prova
  buywise avvisi --disattiva   spegne gli avvisi
  buywise server               avvia il server per le app, che lo fanno da sole
  buywise server --http        avvia il server su http://127.0.0.1:18431/mcp

Le impostazioni facoltative sono in ~/.buywise/.env"""


def serve(args):
    from buywise.carrello import setup_cart

    # Il server Docker riceve la cartella da compose.override.yaml.
    if setup_cart.AGENT.is_file():
        os.environ.setdefault("BUYWISE_CART_DIR", str(setup_cart.BRIDGE))
    from buywise.server import mcp

    if args == ["--http"]:
        mcp.settings.port = 18431
        mcp.run(transport="streamable-http")
    else:
        mcp.run(transport="stdio")


def main():
    command, *args = sys.argv[1:] or ["aiuto"]
    if command == "server" and args in ([], ["--http"]):
        serve(args)
    elif command == "collega" and args in ([], ["--docker"]):
        from buywise import collega

        collega.main(docker=bool(args))
    elif command == "carrello" and args in ([], ["--accesso"], ["--docker"]):
        from buywise.carrello import setup_cart

        setup_cart.main(login="--accesso" in args, docker="--docker" in args)
    elif command == "avvisi":
        from buywise.avvisi import setup_avvisi

        setup_avvisi.main(args)
    else:
        raise SystemExit(HELP)


if __name__ == "__main__":
    main()
