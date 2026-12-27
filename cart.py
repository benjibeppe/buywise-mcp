"""Schede e preventivi pubblici, operazioni sul carrello tramite il profilo locale."""

import asyncio
import re
from typing import Annotated

import httpx
from pydantic import BaseModel, ConfigDict, Field

from cart_bridge import Job, submit
from connectors.amazon_product import parse_product
from offers import Condition
from regions import COUNTRIES, REGIONS

Asin = Annotated[str, Field(pattern=r"^[A-Z0-9]{10}$")]
Quantita = Annotated[int, Field(ge=1, le=10, strict=True)]
Prezzo = Annotated[int, Field(gt=0, strict=True)]
Venditore = Annotated[str, Field(min_length=1, max_length=120, pattern=r"\S")]


class Articolo(BaseModel):
    model_config = ConfigDict(extra="forbid")
    asin: Asin
    quantita: Quantita = 1
    prezzo_massimo: Prezzo
    condizione: Condition | None = None
    venditore: Venditore | None = None


def amazon_it() -> bool:
    return COUNTRIES.get("amazon") == "IT" and REGIONS["IT"].amazon == "www.amazon.it"


async def product(client, asin):
    if not amazon_it() or not re.fullmatch(r"[A-Z0-9]{10}", asin):
        raise ValueError("Serve un ASIN di Amazon.it")
    url = f"https://{REGIONS['IT'].amazon}/dp/{asin}"
    response = await client.get(url, follow_redirects=False)
    response.raise_for_status()
    item = await asyncio.to_thread(parse_product, response.text, asin, "IT")
    return {**item, "url": url}


async def scheda_amazon(asin: Asin) -> dict[str, object]:
    """Legge la scheda pubblica Amazon.it. Prezzo in centesimi. Consegna non personalizzata."""
    async with httpx.AsyncClient(timeout=12) as client:
        return await product(client, asin)


async def prepara_carrello_amazon(
    articoli: Annotated[list[Articolo], Field(min_length=1, max_length=5)],
) -> dict[str, object]:
    """Prepara un preventivo dalle schede pubbliche Amazon.it senza modificare il carrello.
    Prezzo massimo unitario in centesimi, spedizione esclusa."""
    if not 1 <= len(articoli) <= 5:
        raise ValueError("Sono consentiti da uno a cinque articoli")
    if len({a.asin for a in articoli}) != len(articoli):
        raise ValueError("Un solo elemento per ASIN. Indica la quantità complessiva.")
    if not amazon_it():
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
        "articoli": rows,
        "subtotale_centesimi": sum(r["qty"] * r["price"] for r in rows),
        "stato": "Preventivo senza spedizione. Carrello invariato.",
    }


async def offerta_account_amazon(asin: Asin) -> dict[str, object]:
    """Verifica l'offerta Amazon.it visibile al profilo locale senza modificare il carrello.
    Usala prima dell'aggiunta. Prezzo e venditore possono differire dalla scheda pubblica."""
    return await submit(Job(action="preview", asin=asin))


async def leggi_carrello_amazon() -> dict[str, object]:
    """Legge gli articoli nel carrello personale Amazon.it dal profilo locale."""
    return await submit(Job(action="read"))


async def aggiungi_al_carrello_amazon(
    asin: Asin,
    quantita: Quantita,
    prezzo_massimo: Prezzo,
    venditore: Venditore,
    condizione: Condition | None = None,
) -> dict[str, object]:
    """Aggiunge una variante al carrello personale Amazon.it solo su richiesta esplicita.
    Indica venditore esatto e prezzo massimo unitario in centesimi, spedizione esclusa.
    Conserva ogni vincolo sulla condizione. Nessun ordine."""
    return await submit(
        Job(
            action="add",
            asin=asin,
            quantita=quantita,
            prezzo_massimo=prezzo_massimo,
            venditore=venditore,
            condizione=condizione,
        )
    )


async def rimuovi_dal_carrello_amazon(
    asin: Asin, quantita: Quantita
) -> dict[str, object]:
    """Rimuove una riga intera dal carrello personale Amazon.it solo su richiesta esplicita.
    Indica la quantità attesa nella riga, non il numero di pezzi da sottrarre."""
    return await submit(Job(action="remove", asin=asin, quantita=quantita))
