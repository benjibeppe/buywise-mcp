import re

from offers import Offer
from regions import REGIONS, parse_money


def amazon(soup, country="IT"):
    # Adattato da WorthPick. Il prezzo barrato non è il prezzo corrente.
    for card in soup.select('[data-component-type="s-search-result"]'):
        title = card.select_one("h2")
        price = card.select_one(".a-price:not(.a-text-price) .a-offscreen")
        link = card.select_one('a[href*="/dp/"]')
        if not (title and price and link):
            continue
        match = re.search(r"/dp/([A-Z0-9]{10})(?:[/?]|$)", link["href"])
        if match:
            try:
                amount = parse_money(price.text, country)
            except ValueError:
                continue
            yield Offer(
                titolo=title.get_text(" ", strip=True),
                prezzo=amount,
                valuta=REGIONS[country].currency,
                url=f"https://{REGIONS[country].amazon}/dp/" + match[1],
            )
