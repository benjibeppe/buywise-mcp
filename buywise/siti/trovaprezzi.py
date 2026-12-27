"""Lettura locale di offerte fornite dall'utente, senza richieste a Trovaprezzi."""

import csv
import re
from io import StringIO
from urllib.parse import urlencode

from pydantic import HttpUrl

from buywise.base.offers import AMOUNT, Offer, cents

_REQUIRED = {"titolo", "url", "prezzo"}
_COLUMNS = _REQUIRED | {
    "spedizione",
    "commissioni",
    "negozio",
    "condizione",
    "variante",
    "consegna_entro",
}
_PRICE = re.compile(rf"({AMOUNT})\s*€")
_SHIPPING = re.compile(rf"\+?\s*sped(?:\.|izione)\s*({AMOUNT})\s*€", re.IGNORECASE)
_FREE = re.compile(r"sped(?:\.|izione)\s+(?:gratis|gratuita)", re.IGNORECASE)
_TOTAL = re.compile(rf"tot(?:\.|ale)\s*({AMOUNT})\s*€", re.IGNORECASE)


def ricerca_manuale(
    query: str, host: str, path: str = "/categoria.aspx", param: str = "libera"
) -> dict[str, object]:
    """Costruisce solo un link da aprire manualmente."""
    params = urlencode({"id": "-1", param: query})
    return {
        "ricerca": f"https://{host}{path}?{params}",
        "manuale": True,
        "limite": "Ricerca manuale. Copia una scheda con il link del negozio in importa_trovaprezzi.",
    }


def _amount(raw: str) -> int:
    if not re.fullmatch(rf"{AMOUNT}\s*€?", raw):
        raise ValueError("Indica un prezzo in euro senza intervalli o tariffe minime")
    return cents(raw)


def _offer(row: dict[str, str]) -> Offer:
    url = HttpUrl(row["url"])
    if url.scheme != "https" or url.username or url.password:
        raise ValueError("Usa il link HTTPS pubblico dell'offerta senza credenziali")
    if not row["titolo"]:
        raise ValueError("Manca il titolo dell'offerta")
    return Offer(
        titolo=row["titolo"],
        url=url,
        prezzo=_amount(row["prezzo"]),
        spedizione=_amount(row["spedizione"]) if row.get("spedizione") else None,
        commissioni=_amount(row["commissioni"]) if row.get("commissioni") else None,
        condizione=row.get("condizione") or None,
        variante=row.get("variante") or None,
        consegna_entro=row.get("consegna_entro") or None,
        dettagli="Trovaprezzi, dati forniti dall'utente"
        + (f", negozio: {row['negozio']}" if row.get("negozio") else ""),
    )


def _card(text: str, url: str, title: str | None) -> Offer:
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    prices = [(i, s) for i, s in enumerate(lines) if _PRICE.fullmatch(s)]
    if len(prices) != 1:
        raise ValueError("Copia una sola scheda con il prezzo in euro su una riga")
    index, price = prices[0]
    row = {
        "url": url,
        "prezzo": price,
        "titolo": (title or (lines[0] if index else "")).strip(),
    }
    total = None
    for line in lines[index + 1 :]:
        shipping = _SHIPPING.fullmatch(line)
        if shipping or _FREE.fullmatch(line):
            if "spedizione" in row:
                raise ValueError("Più tariffe di spedizione nella stessa scheda")
            row["spedizione"] = shipping[1] if shipping else "0"
        if match := _TOTAL.fullmatch(line):
            if total is not None:
                raise ValueError("Più totali nella stessa scheda")
            total = cents(match[1])
    offer = _offer(row)
    if total is not None:
        if total < offer.minimo:
            raise ValueError("Totale inferiore ai costi indicati. Verifica gli sconti")
        if offer.spedizione is not None and total == offer.minimo:
            offer.commissioni = 0
        offer.dettagli += f", totale mostrato {total} centesimi"
    return offer


def _csv(text: str) -> list[Offer]:
    reader = csv.DictReader(StringIO(text), delimiter=";", strict=True)
    names = reader.fieldnames or []
    if not _REQUIRED <= set(names) <= _COLUMNS or len(names) != len(set(names)):
        raise ValueError(
            "Usa titolo;url;prezzo come colonne minime oppure passa url con il testo della scheda"
        )
    offers = []
    for row in reader:
        if len(offers) >= 100:
            raise ValueError("Massimo 100 offerte per importazione")
        if None in row or None in row.values():
            raise ValueError(
                f"Colonne mancanti o in eccesso alla riga {reader.line_num}"
            )
        offers.append(_offer({key: value.strip() for key, value in row.items()}))
    if not offers:
        raise ValueError("CSV privo di offerte")
    return offers


def importa_trovaprezzi(
    testo: str, url: str | None = None, titolo: str | None = None
) -> dict[str, object]:
    """Importa dati forniti dall'utente senza aprire link. Passa testo di una singola
    scheda e URL del negozio, oppure CSV con intestazione titolo;url;prezzo e
    colonne opzionali spedizione;commissioni;negozio;condizione;variante;consegna_entro.
    Usa euro in ingresso, celle vuote per dati ignoti. Passa le offerte a confronta."""
    if len(testo) > 100_000:
        raise ValueError("Massimo 100000 caratteri")
    if titolo and not url:
        raise ValueError("Per una scheda serve il link del negozio")
    try:
        items = [_card(testo, url, titolo)] if url else _csv(testo.lstrip("\ufeff"))
    except csv.Error as exc:
        raise ValueError("Formato CSV non valido") from exc
    return {
        "unita": "centesimi EUR",
        "offerte": [item.model_dump(mode="json") for item in items],
        "limite": "Dati importati senza verifica online. Conferma prezzi e spedizione presso il negozio.",
    }
