import re

from buywise.base.offers import AMOUNT, Offer, cents, per_riga
from buywise.base.regions import REGIONS


def vinted(soup, country="IT", scarti=None):
    if REGIONS[country].currency != "EUR":
        return

    def leggi(a):
        label = a.find("span", id=a.get("aria-labelledby", ""))
        if not label:
            return None
        match = re.fullmatch(
            rf"(.+?)(?:, brand: ([^,]+))?, condizioni: ([^,]+)(?:, taglia: (.+?))?, ({AMOUNT}) €(?:, ({AMOUNT}) €)?",
            label.get_text(" ", strip=True).replace("\xa0", " "),
        )
        if not match:
            return None
        title, brand, state, size, price, included = match.groups()
        condition = None
        if state in ("Nuovo con cartellino", "Nuovo senza cartellino", "Nuovo"):
            condition = "nuovo"
        elif state in ("Ottime", "Buone", "Discrete", "Soddisfacenti", "Molto buone"):
            condition = "usato"
        fee = cents(included) - cents(price) if included else None
        photo = a.parent.select_one("img[src]") if a.parent else None
        return Offer(
            titolo=title,
            dettagli=f"{state}, taglia: {size}" if size else state,
            marca=brand,
            taglia=size,
            foto=photo["src"] if photo else None,
            condizione=condition,
            prezzo=cents(price),
            commissioni=fee if fee and fee > 0 else None,
            url=f"https://{REGIONS[country].vinted}" + a["href"].split("?")[0],
        )

    yield from per_riga(leggi, soup.select('a[href^="/items/"]'), scarti)
