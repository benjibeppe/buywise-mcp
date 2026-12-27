"""Preventivi anonimi Amazon.it. Nessun accesso alla sessione dell'utente."""

import asyncio
import re
from typing import Annotated
from urllib.parse import urlencode

import httpx
from pydantic import BaseModel, ConfigDict, Field

from connectors.amazon_product import parse_product
from offers import Condition
from regions import COUNTRIES, REGIONS


class Articolo(BaseModel):
    model_config = ConfigDict(extra="forbid")
    asin: str = Field(pattern=r"^[A-Z0-9]{10}$")
    quantita: int = Field(default=1, ge=1, le=10, strict=True)
    prezzo_massimo: int = Field(gt=0, strict=True)
    condizione: Condition | None = None
    venditore: str | None = Field(default=None, min_length=1, max_length=120)


CART_URL = "https://www.amazon.it/gp/aws/cart/add.html"


def cart_link(articoli: list[Articolo]) -> str:
    # Costruzione locale. Il server non apre il link e non accetta URL o parametri liberi.
    params = {}
    for index, item in enumerate(articoli, 1):
        params[f"ASIN.{index}"] = item.asin
        params[f"Quantity.{index}"] = item.quantita
    return CART_URL + "?" + urlencode(params)


async def product(client, asin):
    if COUNTRIES.get("amazon") != "IT" or not re.fullmatch(r"[A-Z0-9]{10}", asin):
        raise ValueError("Serve un ASIN di Amazon.it")
    url = f"https://{REGIONS['IT'].amazon}/dp/{asin}"
    response = await client.get(url, follow_redirects=False)
    response.raise_for_status()
    item = await asyncio.to_thread(parse_product, response.text, asin, "IT")
    return {**item, "url": url}


async def scheda_amazon(
    asin: Annotated[str, Field(pattern=r"^[A-Z0-9]{10}$")],
) -> dict[str, object]:
    """Legge la scheda pubblica Amazon.it. Prezzo in centesimi. Consegna non personalizzata."""
    async with httpx.AsyncClient(timeout=12) as client:
        return await product(client, asin)


async def prepara_carrello_amazon(
    articoli: Annotated[list[Articolo], Field(min_length=1, max_length=5)],
) -> dict[str, object]:
    """Genera un link Amazon.it per aggiungere articoli al carrello, senza aprirlo.
    Prezzo massimo unitario in centesimi al momento della verifica. Mostra il link
    all'utente. Prezzo e venditore possono variare su Amazon. Nessun ordine."""
    if not 1 <= len(articoli) <= 5:
        raise ValueError("Sono consentiti da uno a cinque articoli")
    if len({a.asin for a in articoli}) != len(articoli):
        raise ValueError("Un solo elemento per ASIN. Indica la quantità complessiva.")
    if REGIONS["IT"].amazon != "www.amazon.it":
        raise ValueError("Il carrello richiede il dominio ufficiale Amazon.it")
    async with httpx.AsyncClient(timeout=12) as client:
        items = await asyncio.gather(
            *(product(client, a.asin) for a in articoli), return_exceptions=True
        )
    problems, rows = [], []
    for a, item in zip(articoli, items):
        if isinstance(item, BaseException) or item.get("asin") != a.asin:
            problem = "scheda non verificabile"
        elif (
            not item.get("titolo")
            or not item.get("venditore")
            or item.get("disponibile") is not True
        ):
            problem = "titolo, venditore o disponibilità non verificati"
        elif (
            item.get("valuta") != "EUR"
            or not item.get("prezzo")
            or not 0 < item["prezzo"] <= a.prezzo_massimo
        ):
            problem = "prezzo assente o oltre il limite"
        elif a.condizione and a.condizione != item.get("condizione"):
            problem = "condizione diversa o ignota"
        elif a.venditore and a.venditore != item["venditore"]:
            problem = "venditore cambiato"
        else:
            rows.append(
                {
                    "asin": a.asin,
                    "title": item["titolo"],
                    "variante": item.get("variante"),
                    "condizione": item.get("condizione"),
                    "price": item["prezzo"],
                    "seller": item["venditore"],
                    "qty": a.quantita,
                }
            )
            continue
        problems.append({"asin": a.asin, "motivo": problem})
    if problems:
        return {"errori": problems, "stato": "Preventivo non creato"}
    return {
        "link_carrello": cart_link(articoli),
        "articoli": rows,
        "subtotale_centesimi": sum(r["qty"] * r["price"] for r in rows),
        "stato": "Link pronto. Nessuna modifica o ordine da BuyWise. Controlla su Amazon prezzo, venditore, quantità e spedizione.",
    }
