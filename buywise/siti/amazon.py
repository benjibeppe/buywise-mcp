import re

from buywise.base.offers import Offer, per_riga
from buywise.base.regions import REGIONS, parse_money
from buywise.ricerca import spedizione


def amazon(soup, country="IT", prime=None, scarti=None):
    # Adattato da WorthPick. Il prezzo barrato non è il prezzo corrente.
    def leggi(card):
        # Nei capi il primo h2 contiene solo la marca, il secondo il nome.
        names = [h.get_text(" ", strip=True) for h in card.select("h2")]
        names = list(dict.fromkeys(filter(None, names)))
        if len(names) == 2 and names[1].casefold().startswith(names[0].casefold()):
            names = names[1:]
        title = " ".join(names)
        price = card.select_one(".a-price:not(.a-text-price) .a-offscreen")
        link = card.select_one('a[href*="/dp/"]')
        if not (title and price and link):
            return None
        match = re.search(r"/dp/([A-Z0-9]{10})(?:[/?]|$)", link["href"])
        if not match:
            return None
        amount = parse_money(price.text, country)
        delivery = card.select_one('[data-cy="delivery-recipe"]')
        shipping = (
            spedizione.amazon(
                spedizione.dichiarato(delivery),
                amount,
                prime,
                badge=bool(card.select_one("i.a-icon-prime")),
            )
            if delivery and country == "IT"
            else {}
        )
        photo = card.select_one('img.s-image[src^="https://"]')
        return Offer(
            titolo=title,
            prezzo=amount,
            # Amazon non aggiunge commissioni per chi compra.
            commissioni=0,
            foto=photo["src"] if photo else None,
            valuta=REGIONS[country].currency,
            url=f"https://{REGIONS[country].amazon}/dp/" + match[1],
            **shipping,
        )

    cards = soup.select('[data-component-type="s-search-result"]')
    yield from per_riga(leggi, cards, scarti)
