import asyncio
import json
import os
import re
from datetime import UTC, datetime
from urllib.parse import urlsplit

import httpx
from bs4 import BeautifulSoup

from connectors.amazon import amazon
from connectors.ebay import browse, ebay
from connectors.subito import subito
from connectors.trovaprezzi import ricerca_manuale
from connectors.vinted import vinted
from offers import Offer, cents
from regions import COUNTRIES, SITES

PARSERS = {"vinted": vinted, "subito": subito, "amazon": amazon, "ebay": ebay}


async def fetch(client, site, query):
    url, param = SITES[site]
    request = client.build_request("GET", url, params={param: query})
    status = {"ricerca": str(request.url)}
    try:
        if site == "trovaprezzi":
            target = urlsplit(url)
            return [], ricerca_manuale(query, target.netloc, target.path, param)
        if site == "ebay" and os.getenv("EBAY_ACCESS_TOKEN", "").strip():
            status["fonte"] = "Browse API"
            items = await asyncio.wait_for(
                browse(client, query, COUNTRIES[site]), timeout=15
            )
            return items, dict(status, schede=len(items))
        response = await asyncio.wait_for(client.send(request), timeout=15)
        if (
            response.next_request
            and response.next_request.url.netloc == request.url.netloc
            and response.next_request.url.scheme == "https"
        ):
            response = await asyncio.wait_for(
                client.send(response.next_request), timeout=12
            )
        status["http"] = response.status_code
        response.raise_for_status()
        if site not in PARSERS:
            return [], dict(status, limite="Parser non validato")
        items = await asyncio.to_thread(
            lambda: list(
                PARSERS[site](
                    BeautifulSoup(response.text, "html.parser"), COUNTRIES[site]
                )
            )
        )
        for item in items:
            item.verifica = datetime.now(UTC).isoformat()
        if not items:
            status["limite"] = "Nessuna scheda leggibile"
        return items, dict(status, schede=len(items))
    except Exception as exc:  # noqa: BLE001 - Isola ogni connettore senza esporre dati della richiesta.
        return [], dict(status, limite=type(exc).__name__)


async def detail(url: str):
    paths = {"vinted": r"/items/\d+[\w-]*", "subito": r"/[\w-]+/[\w-]+-\d+\.htm"}
    if not any(
        site in SITES
        and re.fullmatch(
            re.escape("https://" + urlsplit(SITES[site][0]).netloc) + path, url
        )
        for site, path in paths.items()
    ):
        raise ValueError("Usa il link diretto Vinted o Subito senza parametri")
    async with httpx.AsyncClient(timeout=12, follow_redirects=False) as client:
        response = await client.get(url)
        response.raise_for_status()
    return await asyncio.to_thread(parse_detail, response.text, url)


def parse_detail(html, url):
    soup = BeautifulSoup(html, "html.parser")
    text = soup.get_text(" ", strip=True).replace("\xa0", " ")
    for tag in soup.select('script[type="application/ld+json"]'):
        data = json.loads(tag.string or "{}")
        if not isinstance(data, dict) or data.get("@type") != "Product":
            continue
        row = data["offers"]
        if row.get("url") != url or row.get("priceCurrency") != "EUR":
            continue
        state = row.get("itemCondition", "").split("/")[-1]
        stock = row.get("availability", "").split("/")[-1]
        item = Offer(
            titolo=data["name"],
            url=url,
            prezzo=cents(str(row["price"]))
            if isinstance(row["price"], str)
            else cents(f"{row['price']:.2f}"),
            condizione={"NewCondition": "nuovo", "UsedCondition": "usato"}.get(state),
            disponibile={"InStock": True, "OutOfStock": False}.get(stock),
            dettagli=data.get("description", "")[:400],
            verifica=datetime.now(UTC).isoformat(),
        )
        fee = re.search(r"(\d+,\d\d) € incl\. la commissione Vinted", text)
        if (
            fee
            and "vinted" in SITES
            and urlsplit(url).netloc == urlsplit(SITES["vinted"][0]).netloc
            and cents(fee[1]) >= item.prezzo
        ):
            item.commissioni = cents(fee[1]) - item.prezzo
        hints = re.findall(
            r"(?:Spedizione da|Punto di ritiro da|Consegna a domicilio da|Consegna prevista entro) [^€]{1,25}?(?:€|giorni lavorativi)(?: da [\d,]+ €)?",
            text,
        )
        return {
            "offerta": item.model_dump(mode="json"),
            "indicazioni_non_garantite": hints,
            "unita": "centesimi EUR",
        }
    raise ValueError("Prodotto non verificabile")
