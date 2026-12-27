import os
from datetime import UTC, datetime
from decimal import Decimal, InvalidOperation

import httpx

from offers import Offer
from regions import EBAY_API_HOST, REGIONS, parse_money


def _price(price: dict, currency: str) -> int:
    if price["currency"] != currency:
        raise ValueError("Valuta diversa da quella del mercato selezionato")
    amount = Decimal(str(price["value"])) * 100
    if not amount.is_finite() or amount < 0 or amount != amount.to_integral_value():
        raise ValueError("Prezzo eBay non valido")
    return int(amount)


async def browse(
    client: httpx.AsyncClient, query: str, country: str = "IT"
) -> list[Offer]:
    """Ricerca a prezzo fisso nel mercato eBay indicato tramite token OAuth applicativo."""
    region = REGIONS[country]
    token = os.getenv("EBAY_ACCESS_TOKEN", "").strip()
    if not token:
        raise ValueError("Manca EBAY_ACCESS_TOKEN")
    response = await client.get(
        f"https://{EBAY_API_HOST}/buy/browse/v1/item_summary/search",
        params={"q": query, "limit": 50, "filter": "buyingOptions:{FIXED_PRICE}"},
        headers={
            "Authorization": f"Bearer {token}",
            "X-EBAY-C-MARKETPLACE-ID": region.ebay_id,
            **({"Accept-Language": "en-CA"} if country == "CA" else {}),
        },
        follow_redirects=False,
    )
    response.raise_for_status()
    verified = datetime.now(UTC).isoformat()
    offers = []
    for row in response.json().get("itemSummaries", []):
        try:
            # La spedizione senza destinazione esplicita non è un preventivo.
            offer = Offer(
                titolo=row["title"],
                url=row["itemWebUrl"],
                prezzo=_price(row["price"], region.currency),
                valuta=region.currency,
                condizione={"1000": "nuovo", "3000": "usato"}.get(
                    str(row.get("conditionId"))
                ),
                dettagli=row.get("condition") or "",
                verifica=verified,
            )
        except (KeyError, ValueError, TypeError, InvalidOperation, OverflowError):
            continue
        offers.append(offer)
    return offers


def ebay(soup, country: str = "IT"):
    region = REGIONS[country]
    for card in soup.select("li.s-card, li.s-item"):
        title = card.select_one(".s-card__title, .s-item__title")
        price = card.select_one(".s-card__price, .s-item__price")
        link = card.select_one(f'a[href^="https://{region.ebay}/itm/"]')
        if not (title and price and link):
            continue
        try:
            amount = parse_money(price.get_text(" ", strip=True), country)
        except ValueError:
            continue
        yield Offer(
            titolo=title.get_text(" ", strip=True),
            prezzo=amount,
            valuta=region.currency,
            url=link["href"].split("?")[0],
        )
