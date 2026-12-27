"""Preventivi anonimi Amazon.it. Nessun accesso alla sessione dell'utente."""

import asyncio
import re
import secrets
from time import monotonic
from typing import Annotated

import httpx
from pydantic import BaseModel, ConfigDict, Field
from starlette.requests import Request
from starlette.responses import JSONResponse

from connectors.amazon_product import parse_product
from regions import COUNTRIES, REGIONS


class Articolo(BaseModel):
    model_config = ConfigDict(extra="forbid")
    asin: str = Field(pattern=r"^[A-Z0-9]{10}$")
    quantita: int = Field(default=1, ge=1, le=10, strict=True)
    prezzo_massimo: int = Field(gt=0, strict=True)
    venditore: str | None = Field(default=None, min_length=1, max_length=120)


_cache = {}
LIFETIME = 600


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
    """Crea solo un preventivo Amazon.it per l'estensione locale. Massimo unitario in centesimi.
    Mostra codice, articoli e venditori. Il carrello cambia solo dopo conferma in Chrome."""
    if not 1 <= len(articoli) <= 5:
        raise ValueError("Sono consentiti da uno a cinque articoli")
    if len({a.asin for a in articoli}) != len(articoli):
        raise ValueError("Un solo elemento per ASIN. Indica la quantità complessiva.")
    if REGIONS["IT"].amazon != "www.amazon.it":
        raise ValueError("L'estensione richiede il dominio ufficiale Amazon.it")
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
        elif a.venditore and a.venditore != item["venditore"]:
            problem = "venditore cambiato"
        else:
            rows.append(
                {
                    "asin": a.asin,
                    "title": item["titolo"],
                    "price": item["prezzo"],
                    "seller": item["venditore"],
                    "qty": a.quantita,
                }
            )
            continue
        problems.append({"asin": a.asin, "motivo": problem})
    if problems:
        return {"errori": problems, "stato": "Preventivo non creato"}
    now = monotonic()
    for key in list(_cache):
        if _cache[key][0] <= now:
            del _cache[key]
    if len(_cache) >= 64:
        del _cache[next(iter(_cache))]
    code = secrets.token_urlsafe(16)
    _cache[code] = (now + LIFETIME, rows)
    return {
        "codice": code,
        "validita_secondi": LIFETIME,
        "articoli": rows,
        "subtotale_centesimi": sum(r["qty"] * r["price"] for r in rows),
        "stato": "Da confermare in Chrome. Spese e consegna da verificare.",
    }


async def local_plan(request: Request):
    # Il codice è nell'header, mai nell'URL o nei log. Nessun CORS.
    if request.headers.get("host") != "127.0.0.1:18431" or not re.fullmatch(
        r"chrome-extension://[a-p]{32}", request.headers.get("origin", "")
    ):
        return JSONResponse({}, 403)
    code = request.headers.get("x-buywise-code", "")
    expiry, rows = _cache.pop(code, (0, []))
    remaining = int(expiry - monotonic())
    if remaining <= 0:
        return JSONResponse({}, 404)
    return JSONResponse(
        {"items": rows, "remaining": remaining}, headers={"Cache-Control": "no-store"}
    )
