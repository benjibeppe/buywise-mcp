import re

from offers import AMOUNT, Offer, cents
from regions import REGIONS


def vinted(soup, country="IT"):
    if REGIONS[country].currency != "EUR":
        return
    for a in soup.select('a[href^="/items/"]'):
        label = a.find("span", id=a.get("aria-labelledby", ""))
        if not label:
            continue
        match = re.fullmatch(
            rf"(.+), condizioni: ([^,]+), ({AMOUNT}) €(?:, ({AMOUNT}) €)?",
            label.get_text(" ", strip=True).replace("\xa0", " "),
        )
        if not match:
            continue
        title, state, price, included = match.groups()
        condition = None
        if state in ("Nuovo con cartellino", "Nuovo senza cartellino", "Nuovo"):
            condition = "nuovo"
        elif state in ("Ottime", "Buone", "Discrete", "Soddisfacenti", "Molto buone"):
            condition = "usato"
        fee = cents(included) - cents(price) if included else None
        yield Offer(
            titolo=title,
            dettagli=state,
            condizione=condition,
            prezzo=cents(price),
            commissioni=fee if fee and fee > 0 else None,
            url=f"https://{REGIONS[country].vinted}" + a["href"].split("?")[0],
        )
