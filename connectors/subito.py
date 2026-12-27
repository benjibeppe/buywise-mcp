import re

from offers import AMOUNT, Offer, cents
from regions import REGIONS


def subito(soup, country="IT"):
    if REGIONS[country].currency != "EUR":
        return
    for card in soup.select("article"):
        a = card.select_one(
            f'a[href^="https://{REGIONS[country].subito}/"][aria-label]'
        )
        price = card.select_one('p[class*="_price__"]')
        if (
            not a
            or not price
            or not re.fullmatch(AMOUNT + r"\s*€", price.get_text(strip=True))
        ):
            continue
        fee = re.search(
            rf"\+\s*({AMOUNT})\s*€\s*Protezione Acquisti",
            card.get_text(" ", strip=True),
        )
        yield Offer(
            titolo=a["aria-label"],
            url=a["href"],
            prezzo=cents(price.get_text()),
            commissioni=cents(fee[1]) if fee else None,
        )
