import asyncio
import json
import re
from datetime import UTC, datetime
from html import unescape
from time import monotonic
from urllib.parse import urlsplit

import httpx
from bs4 import BeautifulSoup

from buywise.base import freno
from buywise.base.offers import ILLEGGIBILE, Offer, cents
from buywise.base.regions import COUNTRIES, SITES
from buywise.base.schede import scheda_blocco
from buywise.ricerca.rischi import cerca_foto, leggi, solo_foto
from buywise.ricerca.spedizione import SUBITO_PREPARAZIONE, opzioni_subito, stima
from buywise.siti.amazon import amazon, controlla
from buywise.siti.subito import subito
from buywise.siti.vinted import vinted

PARSERS = {"vinted": vinted, "subito": subito, "amazon": amazon}

# Risultati di ricerca ricordati, solo in questo processo. Schede, annunci singoli e
# carrello si rileggono sempre, perché prezzo e disponibilità possono cambiare.
RICORDA = 300
VUOTA = "Nessuna scheda leggibile"
# Pagina anti-robot di Vinted o Subito al posto dei risultati. Amazon ha il suo freno.
# Solo titoli interi: una ricerca di «robot» senza risultati non è una verifica.
VERIFICA = re.compile(
    r"\W*(?:captcha|just a moment|access denied|attention required|robot check"
    r"|are you a robot|pardon our interruption)\b[\W]*(?:\| cloudflare)?",
    re.IGNORECASE,
)
MAX_RICORDATE = 60
_ricordate = {}


async def fetch(
    client,
    site,
    query,
    extra=(),
    path=None,
    prime=None,
    fresco=False,
):
    """Cerca in un sito, o riusa la stessa ricerca fatta da meno di RICORDA secondi.
    fresco ignora i risultati ricordati. Errori e pagine vuote non si ricordano."""
    key = (
        site,
        " ".join(query.casefold().split()),
        tuple(extra),
        path,
        prime if site == "amazon" else None,
    )
    now = monotonic()
    for old in [k for k, (moment, *_) in _ricordate.items() if now - moment > RICORDA]:
        del _ricordate[old]
    if not fresco and key in _ricordate:
        moment, items, status = _ricordate[key]
        minutes = int((now - moment) // 60)
        age = {"minuti_fa": minutes}
        return [i.model_copy() for i in items], status | age
    items, status = await _fetch(client, site, query, extra, path, prime)
    if items:
        if len(_ricordate) >= MAX_RICORDATE:
            del _ricordate[next(iter(_ricordate))]
        _ricordate[key] = now, [i.model_copy() for i in items], dict(status)
    return items, status


async def _fetch(client, site, query, extra, path, prime):
    """extra e path restringono la ricerca con i filtri pubblici del sito."""
    url, param = SITES[site]
    if path:
        url = f"https://{urlsplit(url).netloc}{path}"
    request = client.build_request("GET", url, params=[(param, query), *extra])
    status = {"ricerca": str(request.url)}

    async def send(request):
        # Le pagine Amazon passano una alla volta, l'attesa del turno è nel tempo massimo.
        if site == "amazon":
            return await freno.invia(client, request)
        return await client.send(request)

    try:
        response = await asyncio.wait_for(send(request), timeout=15)
        if (
            response.next_request
            and response.next_request.url.netloc == request.url.netloc
            and response.next_request.url.scheme == "https"
        ):
            response = await asyncio.wait_for(send(response.next_request), timeout=12)
        status["http"] = response.status_code
        if site == "amazon" and response.is_redirect:
            return [], dict(
                status,
                limite="Amazon ha reindirizzato la ricerca. Pagina di destinazione non aperta",
                causa="reindirizzamento",
            )
        response.raise_for_status()
        if site not in PARSERS:
            return [], dict(status, limite="Parser non validato")
        options = {"prime": prime} if site == "amazon" else {}
        broken = []

        def parse():
            soup = BeautifulSoup(response.text, "html.parser")
            rows = PARSERS[site](soup, COUNTRIES[site], scarti=broken, **options)
            title = soup.title.get_text(" ", strip=True) if soup.title else ""
            rows = list(rows)
            esito = (
                controlla(soup, len(rows))
                if site == "amazon" and COUNTRIES[site] == "IT"
                else None
            )
            return rows, title, esito

        items, title, esito = await asyncio.to_thread(parse)
        if not items and site != "amazon" and VERIFICA.fullmatch(title):
            limit = "Il sito ha chiesto una verifica anti-robot"
            return [], dict(status, limite=limit, causa="verifica")
        if broken:
            status["righe_illeggibili"] = len(broken)
            if len(broken) > len(items):
                status["avviso"] = "Quasi tutto illeggibile, forse il sito è cambiato"
        if esito == "parziale":
            status["avviso"] = (
                "Molte offerte Amazon non lette, forse il sito è cambiato"
            )
        if site == "amazon" and not items and (broken or esito):
            return [], dict(
                status,
                limite="Amazon ha risposto con una pagina non riconosciuta"
                if esito == "pagina"
                else "Amazon ha risposto ma BuyWise non ha letto le offerte",
                causa="lettura",
            )
        if not cerca_foto(query):
            real = [i for i in items if not (i.civetta or solo_foto(i.titolo))]
            if len(real) < len(items):
                status["scartati_solo_foto"] = len(items) - len(real)
            items = real
        for item in items:
            item.verifica = datetime.now(UTC).isoformat()
            stima(site, item)
        if not items:
            status["limite"] = VUOTA
        return items, dict(status, schede=len(items))
    except (freno.Bloccato, freno.Attesa) as exc:
        if isinstance(exc, freno.Bloccato) and exc.fermo_attivo:
            status["fermo_attivo"] = True
        if isinstance(exc, freno.Bloccato) and exc.evento:
            status["log_amazon"] = scheda_blocco(exc.evento)
        if getattr(exc, "http", None):
            status["http"] = exc.http
        return [], dict(status, limite=str(exc), causa=exc.causa)
    except (TimeoutError, httpx.HTTPError) as exc:
        codice = (
            "timeout"
            if isinstance(exc, (TimeoutError, httpx.TimeoutException))
            else "rete"
        )
        if site == "amazon":
            evento = getattr(exc, "evento_amazon", None) or getattr(
                exc.__cause__, "evento_amazon", None
            )
            if evento:
                status["log_amazon"] = scheda_blocco(evento)
                codice = evento["causa"]
            return [], dict(status, limite=type(exc).__name__, causa=codice)
        return [], dict(status, limite=type(exc).__name__) | (
            {"causa": codice} if codice == "timeout" else {}
        )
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


def _prodotto(data, url):
    """Il prodotto con la sola offerta in euro di questo link, None se manca o è ambigua."""
    if not isinstance(data, dict) or data.get("@type") != "Product":
        return None
    rows = data.get("offers")
    rows = [
        row
        for row in (rows if isinstance(rows, list) else [rows])
        if isinstance(row, dict)
        and row.get("url") == url
        and row.get("priceCurrency") == "EUR"
    ]
    if len(rows) != 1:
        return None
    (row,) = rows
    state = str(row.get("itemCondition") or "").split("/")[-1]
    stock = str(row.get("availability") or "").split("/")[-1]
    try:
        return Offer(
            titolo=data["name"],
            url=url,
            prezzo=cents(row["price"])
            if isinstance(row["price"], str)
            else cents(f"{row['price']:.2f}"),
            condizione={"NewCondition": "nuovo", "UsedCondition": "usato"}.get(state),
            disponibile={"InStock": True, "OutOfStock": False}.get(stock),
            # Le misure in cm stanno spesso in fondo alla descrizione.
            dettagli=str(data.get("description") or "")[:2000],
            verifica=datetime.now(UTC).isoformat(),
        )
    except ILLEGGIBILE:
        return None


def parse_detail(html, url):
    soup = BeautifulSoup(html, "html.parser")
    text = soup.get_text(" ", strip=True).replace("\xa0", " ")
    for tag in soup.select('script[type="application/ld+json"]'):
        try:
            data = json.loads(tag.string or "{}")
        except ValueError:
            continue
        item = _prodotto(data, url)
        if not item:
            continue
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
        options = opzioni_subito(text)
        if options:
            item.spedizione_da = min(o["costo_da"] for o in options)
            days = [o["giorni_lavorativi"] for o in options]
            fastest = min(d[0] for d in days)
            slowest = max(d[1] for d in days)
            stima("subito", item, (fastest, SUBITO_PREPARAZIONE + slowest))
        elif price := soup.select_one('[data-testid="item-shipping-banner-price"]'):
            found = re.search(r"\d+,\d\d", price.get_text())
            if found:
                # Senza accesso Vinted scrive "da 0,00 €" su ogni annuncio: non è un prezzo.
                item.spedizione_da = cents(found[0]) or None
                item.spedizione_nota = "Il costo vero compare al pagamento su Vinted"
            stima("vinted", item)
        photos = data.get("image") or []
        if not isinstance(photos, list):
            # Vinted dichiara solo la prima foto, le altre sono nella galleria.
            gallery = soup.select('img[data-testid^="item-photo-"][src]')
            photos = [photos, *(tag["src"] for tag in gallery)]
        photos = [
            p.get("url") or p.get("contentUrl") if isinstance(p, dict) else p
            for p in photos
        ]
        photos = [
            p
            for p in photos
            if isinstance(p, str) and p.startswith(("https://", "http://"))
        ]
        declared = {"colore": data.get("color")}
        for key, prop in (("materiale", "material"), ("taglia", "size")):
            tag = soup.select_one(f'[itemprop="{prop}"]')
            declared[key] = tag.get_text(" ", strip=True) if tag else None
        return {
            "dichiarato": {k: v for k, v in declared.items() if v},
            "foto": list(dict.fromkeys(photos)),
            "offerta": item.model_dump(mode="json"),
            "consegna": options,
            "rischi": leggi(html, soup, url, item.titolo, unescape(item.dettagli)),
            "indicazioni_non_garantite": hints,
            "unita": "centesimi EUR",
        }
    raise ValueError("Prodotto non verificabile")
