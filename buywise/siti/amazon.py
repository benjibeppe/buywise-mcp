import re

from buywise.base.offers import Offer, per_riga
from buywise.base.regions import REGIONS, parse_money
from buywise.ricerca import spedizione

SENZA_RISULTATI = re.compile(r"nessun risultato per|no results for", re.IGNORECASE)
SCHEDE = '[data-component-type="s-search-result"]'
CON_PREZZO = re.compile(r"[€£$]\s*\d|\d\s*[€£$]")


def controlla(soup, letti):
    """Perché mancano offerte, None se non c'è nulla da segnalare. Usa solo ciò che la
    pagina mostra: righe senza prezzo visibile non sono un guasto."""
    schede = soup.select(SCHEDE)
    if not schede:
        if letti or SENZA_RISULTATI.search(soup.get_text(" ", strip=True)):
            return None
        return "pagina"
    prezzi = [c for c in schede if CON_PREZZO.search(c.get_text(" ", strip=True))]
    if not letti:
        completa = any(
            c.select_one("h2") and c.select_one('a[href*="/dp/"]') for c in schede
        )
        return "righe" if prezzi or not completa else None
    return "parziale" if letti < len(prezzi) / 2 else None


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
        raw = "".join(price.text.split())
        if raw.casefold() in ("nondisponibile", "unavailable", "currentlyunavailable"):
            return None
        # Solo prezzi pubblici in formato inglese con gruppi completi e due decimali.
        if country == "IT" and re.fullmatch(
            r"€[0-9]{1,3}(?:,[0-9]{3})+[.][0-9]{2}", raw
        ):
            raw = raw.replace(",", "")
        amount = parse_money(raw, country)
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

    cards = soup.select(SCHEDE)
    yield from per_riga(leggi, cards, scarti)
