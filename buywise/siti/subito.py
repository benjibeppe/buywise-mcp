import json
import re

from buywise.base.offers import AMOUNT, Offer, cents, per_riga
from buywise.base.regions import REGIONS
from buywise.ricerca.rischi import solo_foto


def _features(row):
    """Primo valore di ogni caratteristica dichiarata nell'annuncio."""
    return {
        key: feature["values"][0]["value"]
        for key, feature in (row.get("features") or {}).items()
        if feature.get("values")
    }


def _size(declared, text):
    if declared and declared != "Altro":
        return declared
    match = re.search(
        r"\b(?:taglia|tg\.?|size)\s*:?\s*((?:IT|EU|EUR|W)?\s?\d{2}(?:\s?[xX/]\s?\d{2}|\s?L\s?\d{2})?|\d?X{0,3}[SML])\b",
        text,
        re.IGNORECASE,
    )
    return match[1].strip() if match else None


def _offer(row, host):
    data = _features(row)
    url = row["urls"]["default"]
    if not url.startswith(f"https://{host}/"):
        raise ValueError("Collegamento esterno")
    state = data.get("/item_condition", "")
    shipped = data.get("/item_shippable") == "Sì"
    place = ((row.get("geo") or {}).get("town") or {}).get("value")
    details = [state.split(" - ")[0]]
    if data.get("/clothing_gender") in ("Uomo", "Donna"):
        details.append(data["/clothing_gender"].lower())
    if not shipped:
        details.append("solo ritiro a mano" + (f" a {place}" if place else ""))
    fee = data.get("/item_shipping_buyer_protection_cost") if shipped else None
    shipping = data.get("/item_shipping_cost_tuttosubito") if shipped else None
    images = row.get("images") or []
    photo = (
        images[0].get("cdnBaseUrl") if images and isinstance(images[0], dict) else None
    )
    return Offer(
        titolo=row["subject"],
        url=url,
        prezzo=cents(data["/price"]),
        # "Come nuovo" e "ricondizionato" stanno nella stessa voce di Subito.
        condizione=("nuovo" if state.startswith("Nuovo") else "usato")
        if state
        else None,
        commissioni=cents(fee) if fee else None,
        # Tariffa di partenza, non un preventivo per l'indirizzo.
        spedizione_da=cents(shipping) if shipping else None,
        marca=data.get("/fashion/brand"),
        taglia=_size(
            data.get("/fashion/size"), f"{row['subject']} {row.get('body') or ''}"
        ),
        dettagli=", ".join(d for d in details if d),
        civetta=solo_foto(row["subject"], row.get("body")),
        foto=f"{photo}?rule=vertical-mini-card-2x-auto" if photo else None,
        solo_ritiro=not shipped or None,
    )


def subito(soup, country="IT", scarti=None):
    if REGIONS[country].currency != "EUR":
        return
    host = REGIONS[country].subito
    script = soup.select_one("script#__NEXT_DATA__")
    if script:
        try:
            state = json.loads(script.string)["props"]["pageProps"]["initialState"]
            rows = state["items"]["originalList"]
        except (KeyError, TypeError, ValueError):
            rows = []
        rows = rows if isinstance(rows, list) else []
        offers = list(per_riga(lambda row: _offer(row, host), rows, scarti))
        if offers:
            yield from offers
            return

    def leggi(card):
        a = card.select_one(f'a[href^="https://{host}/"][aria-label]')
        price = card.select_one('p[class*="_price__"]')
        if (
            not a
            or not price
            or not re.fullmatch(AMOUNT + r"\s*€", price.get_text(strip=True))
        ):
            return None
        fee = re.search(
            rf"\+\s*({AMOUNT})\s*€\s*Protezione Acquisti",
            card.get_text(" ", strip=True),
        )
        return Offer(
            titolo=a["aria-label"],
            url=a["href"],
            prezzo=cents(price.get_text()),
            commissioni=cents(fee[1]) if fee else None,
        )

    yield from per_riga(leggi, soup.select("article"), scarti)
