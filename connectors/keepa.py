"""Statistiche per un solo ASIN, su richiesta. https://keepa.com/api-docs/product.html"""

import asyncio
import os
import re
from datetime import UTC, datetime, timedelta

import httpx

from regions import CONFIG, COUNTRIES, REGIONS


def _asin(value: str) -> str:
    if not re.fullmatch(r"[a-zA-Z0-9]{10}", value.strip()):
        raise ValueError("Indica un solo ASIN di 10 caratteri alfanumerici")
    return value.strip().upper()


def chart_url(asin: str) -> str | None:
    code = _asin(asin)
    region = REGIONS.get(COUNTRIES.get("amazon"))
    if not region or not region.keepa_id:
        return None
    return f"https://{CONFIG['keepa_web_host']}/#!product/{region.keepa_id}-{code}"


def _date(minutes):
    if type(minutes) is int and 0 < minutes < 10**9:
        return (
            datetime(2011, 1, 1, tzinfo=UTC) + timedelta(minutes=minutes)
        ).isoformat()
    return None


def _stat(stats, name, index):
    values = stats.get(name)
    if not isinstance(values, list) or index >= len(values):
        return None
    value = values[index]
    if name in {"current", "avg"}:
        return value if type(value) is int and value > 0 else None
    if (
        isinstance(value, list)
        and len(value) == 2
        and type(value[1]) is int
        and value[1] > 0
    ):
        return {"prezzo": value[1], "data": _date(value[0])}
    return None


def _series(stats):
    series = {}
    for i, label in enumerate(("amazon", "nuovo", "usato")):
        row = {
            "ultimo": _stat(stats, "current", i),
            "media_ponderata": _stat(stats, "avg", i),
            "minimo": _stat(stats, "minInInterval", i),
            "massimo": _stat(stats, "maxInInterval", i),
            "minimo_storico": _stat(stats, "min", i),
        }
        if any(row.values()):
            series[label] = row
    return series


async def _request(params):
    # Keepa richiede la chiave nella query. Il trasporto diretto evita il log
    # dell'URL di AsyncClient, i proxy di ambiente e i reindirizzamenti.
    host = CONFIG["keepa_api_host"]
    if host != "api.keepa.com":
        raise ValueError("Host Keepa non valido")
    request = httpx.Request(
        "GET",
        f"https://{host}/product",
        params=params,
        headers={"Accept-Encoding": "gzip"},
    )
    async with asyncio.timeout(12), httpx.AsyncHTTPTransport() as transport:
        response = await transport.handle_async_request(request)
        try:
            if response.status_code != 200:
                return response.status_code, None
            await response.aread()
            return 200, response.json()
        finally:
            await response.aclose()


async def history(asin: str, giorni: int = 90) -> dict[str, object]:
    """Legge i dati già tracciati da Keepa, senza forzare l'aggiornamento."""
    asin = _asin(asin)
    if type(giorni) is not int or not 1 <= giorni <= 365:
        raise ValueError("Indica un periodo da 1 a 365 giorni")
    url = chart_url(asin)
    if not url:
        return {
            "asin": asin,
            "limite": "Keepa non configurato per questo mercato Amazon",
        }
    country = COUNTRIES["amazon"]
    region = REGIONS[country]
    result = {
        "asin": asin,
        "paese": country,
        "grafico": url,
        "giorni": giorni,
        "valuta": region.currency,
        "unita": "centesimi",
    }
    key = os.getenv("KEEPA_API_KEY", "").strip()
    if not key:
        return {
            **result,
            "limite": "KEEPA_API_KEY assente. Consulta il grafico manualmente.",
        }
    try:
        status, data = await _request(
            {
                "key": key,
                "asin": asin,
                "domain": region.keepa_id,
                "stats": giorni,
                "history": 0,
                "update": -1,
            }
        )
    except (httpx.HTTPError, TimeoutError, ValueError, OSError):
        return {**result, "limite": "Errore di rete o risposta Keepa non valida"}
    if status != 200:
        return {
            **result,
            "http": status,
            "limite": {
                401: "Chiave Keepa non valida",
                402: "Accesso Keepa non abilitato",
                429: "Token Keepa esauriti",
            }.get(status, "Richiesta Keepa non riuscita"),
        }
    if not isinstance(data, dict):
        return {**result, "limite": "Risposta Keepa non valida"}
    for field in ("tokensConsumed", "tokensLeft"):
        if type(data.get(field)) is int:
            result[field] = data[field]
    products = data.get("products")
    if (
        not isinstance(products, list)
        or not products
        or not isinstance(products[0], dict)
    ):
        return {**result, "limite": "Nessuno storico Keepa disponibile"}
    product = products[0]
    if product.get("asin") != asin or product.get("domainId") != region.keepa_id:
        return {**result, "limite": "ASIN o mercato diverso da quello richiesto"}
    stats = product.get("stats")
    series = _series(stats) if isinstance(stats, dict) else {}
    if not series:
        return {**result, "limite": "Nessun prezzo disponibile"}
    return {
        **result,
        "serie": series,
        "aggiornamento_keepa": _date(product.get("lastUpdate")),
        "verifica": datetime.now(UTC).isoformat(),
        "nota": "Ultimi prezzi registrati. Disponibilità e costo consegnato da verificare.",
    }


# Solo statistiche degli ultimi 90 giorni. Nessuna chiave o ricerca in cache.
_cache = {}


async def _recent(asin):
    loop = asyncio.get_running_loop()
    key = (COUNTRIES["amazon"], asin)
    entry = _cache.get(key)
    if entry and entry[0] > loop.time():
        return entry[1]
    result = await history(asin, 90)
    if "serie" in result:
        if len(_cache) >= 256:
            del _cache[next(iter(_cache))]
        _cache[key] = (loop.time() + 3600, result)
    return result


def _summary(row, result):
    if result.get("valuta") != row["valuta"]:
        return "Valuta non confrontabile"
    series = result.get("serie", {})
    # Il venditore di una scheda di ricerca non è necessariamente Amazon.
    choices = ("usato",) if row.get("condizione") == "usato" else ("nuovo", "amazon")
    for name in choices:
        data = series.get(name, {})
        mean = data.get("media_ponderata")
        if not mean:
            continue
        low = (data.get("minimo") or {}).get("prezzo")
        price = row["prezzo"]
        delta = round(100 * (price - mean) / mean, 1)
        if low and price <= low:
            verdict = (
                "sotto il minimo rilevato" if price < low else "al minimo rilevato"
            )
        elif price < mean:
            verdict = "sotto media"
        elif price > mean:
            verdict = "sopra media"
        else:
            verdict = "in media"
        return {
            "riferimento": name,
            "media": mean,
            "minimo": low,
            "scarto_percento": delta,
            "esito": verdict,
        }
    return "Media non disponibile"


async def enrich(amazon):
    """Limita l'analisi alle prime due offerte, anche quando si richiedono più risultati."""
    rows = amazon.get("offerte", [])[:2]
    if not rows:
        return
    codes = [row["url"].rsplit("/", 1)[-1] for row in rows]
    if not chart_url(codes[0]):
        amazon["keepa"] = "Mercato non supportato"
        return
    if not os.getenv("KEEPA_API_KEY", "").strip():
        amazon["keepa"] = "Chiave assente. Solo grafici."
        for row, code in zip(rows, codes):
            row["grafico"] = chart_url(code)
        return

    async def lookup(code):
        try:
            return await asyncio.wait_for(_recent(code), timeout=4)
        except TimeoutError:
            return {"limite": "Timeout Keepa"}

    results = await asyncio.gather(
        *(lookup(code) for code in codes), return_exceptions=True
    )
    for row, result in zip(rows, results):
        if isinstance(result, BaseException):
            row["keepa_90g"] = "Storico non disponibile"
        else:
            row["keepa_90g"] = result.get("limite") or _summary(row, result)
