"""Verdetto sul prezzo di un annuncio e scelta tra nuovo e usato.

Confronta il prezzo con quello degli annunci simili pubblicati adesso. Sono prezzi
richiesti, non prezzi di vendita: il confronto orienta, non stima il valore.
"""

import asyncio
import re
import unicodedata
from statistics import median, quantiles
from typing import Annotated, NamedTuple
from urllib.parse import urlsplit

import httpx
from pydantic import Field

from buywise.base import freno
from buywise.base.offers import Condition, Money, Offer
from buywise.base.regions import SITES
from buywise.base.schede import PREZZO, euro
from buywise.carrello import cart
from buywise.ricerca.markets import detail, fetch
from buywise.ricerca.spedizione import AMAZON_STANDARD
from buywise.vestiti.taglie import prime_salvato

# Soglie prudenti scelte per BuyWise, non uno standard.
MINIMI = 4  # Sotto questo numero di annunci simili nessun verdetto.
ABBASTANZA = 8  # Da qui in su, se i prezzi sono vicini, il confronto è solido.
SCARTO = 0.10  # Distanza dal prezzo tipico sotto cui la differenza non conta.
TROPPO_BASSO = 0.5  # Quota del prezzo tipico sotto cui l'annuncio va verificato.
# Quanto può costare in più, in centesimi, un prezzo senza spedizione o commissioni certe.
# È la stessa cautela degli outfit, non una tariffa.
MARGINE = 500
POCO, MOLTO = 20, 35  # Risparmio percentuale: sotto conviene il nuovo, sopra l'usato.

# Parole che, prima del nome del prodotto, indicano altro: "Cover per iPhone 13".
ACCESSORI = {
    "accessorio",
    "accessori",
    "adesivi",
    "adattatore",
    "box",
    "boite",
    "boitier",
    "caixa",
    "caja",
    "case",
    "charger",
    "caricatore",
    "carton",
    "coque",
    "cover",
    "custodia",
    "etui",
    "funda",
    "guscio",
    "housse",
    "hulle",
    "karton",
    "pellicola",
    "piedini",
    "ricambio",
    "ricambi",
    "scatola",
    "schutzhulle",
    "skates",
    "stickers",
    "vetro",
    "compatibile",
    "compatible",
    "per",
    "for",
    "fur",
    "para",
    "pour",
}
# Un'altra versione dello stesso modello: "iPhone 13" non è "iPhone 13 Pro".
VERSIONI = {"pro", "max", "plus", "mini", "ultra", "lite", "fe"}
# Le misure da bambino costano meno e falserebbero il confronto.
BAMBINI = {"bambino", "bambini", "bambina", "bambine", "gs", "junior", "kids", "enfant"}
DIFETTI = re.compile(
    r"\b(?:rott[oaie]|difettos[oaie]|guast[oaie]|danneggiat[oaie]|non funzionant[ei]"
    r"|non funziona|da riparare|(?:per|pezzi di) ricambi[o]?|defekt|for parts)\b"
)
LOTTI = re.compile(r"\b(?:lott[oi]|stock)\b")
RICONDIZIONATO = re.compile(r"\b(?:ricondizionat[oa]|renewed|rigenerat[oa])\b")
USATO = re.compile(r"\busat[oa]\b")
PRODOTTO_AMAZON = re.compile(r"/dp/([A-Z0-9]{10})(?:[/?]|$)")


def _testo(value):
    """Minuscole senza accenti né apostrofi, con "128 GB" unito in "128gb"."""
    text = unicodedata.normalize("NFKD", value.casefold())
    text = "".join(c for c in text if not unicodedata.combining(c))
    text = re.sub(r"['’`´]", "", text)
    return re.sub(r"\b(\d+)\s+(gb|tb|ml|cm|mm|kg|w)\b", r"\1\2", text)


def _uguale(chiesta, parola):
    """I numeri e le parole corte devono coincidere, le altre possono cambiare finale."""
    if len(chiesta) < 5 or any(c.isdigit() for c in chiesta):
        return chiesta == parola
    return parola.startswith(chiesta[:4])


def simile(ricerca, item):
    """Vero se l'annuncio nomina tutto il modello cercato e non un accessorio."""
    wanted = re.findall(r"\w+", _testo(ricerca))
    words = re.findall(r"\w+", _testo(item.titolo))
    brand = re.findall(r"\w+", _testo(item.marca or ""))
    if not wanted or not all(any(_uguale(w, x) for x in words + brand) for w in wanted):
        return False
    start = next(
        (i for i, x in enumerate(words) if any(_uguale(w, x) for w in wanted)), 0
    )
    if set(words[:start]) & ACCESSORI - set(wanted):
        return False
    if set(words) & BAMBINI - set(wanted):
        return False
    if any(c.isdigit() for c in ricerca) and set(words) & VERSIONI - set(wanted):
        return False
    return not LOTTI.search(" ".join(words))


def difettoso(item):
    return bool(DIFETTI.search(_testo(f"{item.titolo} {item.dettagli}")))


def _senza_estremi(items):
    """Toglie doppioni e prezzi lontanissimi, di solito accessori o edizioni rare."""
    unique = {(_testo(i.titolo), i.prezzo): i for i in items if i.prezzo > 0}
    items = list(unique.values())
    if not items:
        return []
    middle = median(i.prezzo for i in items)
    return [i for i in items if middle / 3 <= i.prezzo <= middle * 3]


def mercato(items):
    """Prezzo tipico, fascia centrale e solidità del confronto."""
    prices = sorted(i.prezzo for i in _senza_estremi(items))
    data = {"annunci": len(prices)}
    if len(prices) < MINIMI:
        return data | {"solidita": "insufficiente"}
    low, middle, high = (round(p) for p in quantiles(prices, n=4, method="inclusive"))
    solid = len(prices) >= ABBASTANZA and high <= 2 * low
    return data | {
        "da": low,
        "tipico": middle,
        "a": high,
        "solidita": "buona" if solid else "indicativa",
    }


def verdetto(prezzo, data):
    """Pallino e giudizio, oppure None se gli annunci simili sono troppo pochi."""
    if "tipico" not in data:
        return None
    middle = data["tipico"]
    if prezzo < middle * TROPPO_BASSO:
        return "🟡", "insolitamente basso, da verificare"
    if prezzo <= data["da"] and prezzo <= middle * (1 - SCARTO):
        return "🟢", "buon prezzo"
    if prezzo >= data["a"] and prezzo >= middle * (1 + SCARTO):
        return "🔴", "caro"
    return "🟡", "nella media"


def _valutazione(prezzo, data):
    """La riga già pronta per la scheda."""
    result = verdetto(prezzo, data)
    count = data["annunci"]
    if not result:
        found = {0: "nessun annuncio simile", 1: "1 solo annuncio simile"}
        return f"non valutabile, {found.get(count, f'solo {count} annunci simili')}"
    dot, text = result
    band = f"{euro(data['da'])} – {euro(data['a'])}"
    weak = "" if data["solidita"] == "buona" else ", confronto indicativo"
    return f"{dot} {text}, di solito {band} ({count} annunci simili{weak})"


class NonValutabile(ValueError):
    """Un annuncio che non si può confrontare, con il motivo da dire all'utente."""


class Costo(NamedTuple):
    """Spesa più probabile, che cosa non è certo e fra quali cifre può stare."""

    spesa: int
    dubbio: str = ""
    basso: int | None = None
    alto: int | None = None
    aperto: bool = False  # Un costo non dichiarato può superare anche alto.

    @property
    def possibili(self):
        cifre = (self.spesa, self.basso, self.alto)
        return {c for c in cifre if c is not None}


def _senza_spedizione(prezzo):
    return Costo(prezzo, "spedizione non dichiarata", prezzo, prezzo + MARGINE, True)


def _costo(item):
    """Tariffe minime, stime e commissioni ignote restano dubbi fino al consiglio."""
    if item.solo_ritiro:
        return Costo(item.prezzo)
    spesa = item.minimo if item.totale_circa is None else item.totale_circa
    basso, alto, dubbi = spesa, spesa, []
    if item.spedizione is None:
        if item.spedizione_stimata is not None:
            dubbi.append("spedizione stimata")
            basso -= item.spedizione_stimata
            alto += max(0, AMAZON_STANDARD - item.spedizione_stimata)
        else:
            known = item.spedizione_da is not None
            dubbi.append(f"spedizione {'minima' if known else 'non dichiarata'}")
            alto += MARGINE
    if item.commissioni is None:
        dubbi.append("commissioni non dichiarate")
        alto = spesa + MARGINE
    aperto = item.commissioni is None or (
        item.spedizione is None and item.spedizione_stimata is None
    )
    return Costo(spesa, " e ".join(dubbi), basso, alto, aperto)


def _regge(choice, usato, nuovo, negozio):
    """Fin dove possono arrivare i costi mancanti prima che il consiglio cambi."""
    if choice == "usato" and usato.aperto:
        limit = min(nuovo.possibili) * (100 - MOLTO) // 100 - usato.spesa
        return f". Vale se i costi mancanti dell'usato non superano {euro(limit)}"
    if choice == negozio and nuovo.aperto:
        limit = (min(usato.possibili) * 100 - 1) // (100 - POCO) - nuovo.spesa
        return f". Vale se i costi mancanti del {negozio} non superano {euro(limit)}"
    return ""


def _scelta(speso, nuovo, negozio):
    percent = 100 * (nuovo - speso) / nuovo if nuovo else 0
    if percent < POCO:
        return negozio
    return "usato" if percent >= MOLTO else "dipende"


def nuovo_o_usato(usato, nuovo, sospetto=False, negozio="nuovo"):
    """usato e nuovo sono Costo. Senza un nuovo in vendita il confronto è con il
    ricondizionato di negozio. Se un costo incerto cambia la scelta, non si sceglie."""
    saving = nuovo.spesa - usato.spesa
    percent = round(100 * saving / nuovo.spesa) if nuovo.spesa else 0
    if saving > 0:
        rough = "circa " if usato.dubbio or nuovo.dubbio else ""
        reason = f"risparmi {rough}{euro(saving)} ({percent}%)"
    else:
        reason = "l'usato non fa risparmiare"
    doubts = [
        f"{name}, {cost.dubbio}"
        for name, cost in (("usato", usato), (negozio, nuovo))
        if cost.dubbio
    ]
    if doubts:
        reason += f". Costi non certi: {'; '.join(doubts)}"
    choices = {
        _scelta(spent, new, negozio)
        for spent in usato.possibili
        for new in nuovo.possibili
    }
    choice = _scelta(usato.spesa, nuovo.spesa, negozio)
    if sospetto and choice != negozio:
        choice = "da verificare"
        reason += ". Il prezzo è insolitamente basso"
    elif len(choices) > 1:
        choice = "dipende"
        reason += ". Con questi costi la scelta può cambiare: verifica il totale"
    else:
        reason += _regge(choice, usato, nuovo, negozio)
    return {
        "scelta": choice,
        "usato": euro(usato.spesa),
        negozio: euro(nuovo.spesa),
        "motivo": reason,
    }


async def _annuncio(client, url, known, prime):
    """L'annuncio da valutare, dai risultati già letti oppure dalla sua pagina."""
    asin = PRODOTTO_AMAZON.search(url)
    if asin and not url.startswith("https://www.amazon.it/"):
        raise NonValutabile("Usa il link di Amazon.it")
    host = urlsplit(url).netloc
    for item in known:
        link = str(item.url)
        # Lo stesso codice esiste su più Amazon, con prezzi e valute diverse.
        same = (
            asin and link.endswith(f"/dp/{asin[1]}") and urlsplit(link).netloc == host
        )
        if (link == url or same) and item.valuta == "EUR":
            return item
    if not asin:
        return Offer(**(await detail(url))["offerta"])
    data = await cart.product(client, asin[1], prime)
    if data["prezzo"] is None:
        raise NonValutabile("Prezzo Amazon non leggibile")
    if data["valuta"] != "EUR":
        raise NonValutabile("Il prezzo non è in euro")
    shipping = {k: v for k, v in data["spedizione"].items() if k != "indizi"}
    return Offer(
        titolo=data["titolo"],
        url=data["url"],
        prezzo=data["prezzo"],
        condizione=data["condizione"],
        commissioni=0,
        **shipping,
    )


def _gruppo(item):
    """Amazon a parte: un negozio dà garanzia e reso, un privato no. None se fuori da
    Amazon la condizione non è dichiarata."""
    if "/dp/" not in str(item.url):
        return {None: None, "nuovo": "nuovo da privati"}.get(item.condizione, "usato")
    title = _testo(item.titolo)
    if item.condizione == "usato" or USATO.search(title):
        return "usato su Amazon"
    if item.condizione == "ricondizionato" or RICONDIZIONATO.search(title):
        return "ricondizionato su Amazon"
    return "nuovo su Amazon"


async def valuta_prezzo(
    ricerca: Annotated[str, Field(min_length=2, max_length=100)],
    annunci: Annotated[list[str], Field(max_length=3)] | None = None,
    prezzo: Money | None = None,
    condizione: Condition | None = None,
) -> dict[str, object]:
    """Dice se un prezzo è buono, nella media o caro rispetto agli annunci simili di adesso su
    Vinted, Subito e Amazon, e se conviene il nuovo o l'usato. Usalo sulle opzioni che stai per
    consigliare, sempre quando l'utente accetta sia nuovo sia usato o chiede se è un affare.
    ricerca: marca e modello esatti, con la capacità o la versione se cambia il prezzo, es.
    "iPhone 13 128GB", "Levi's 501". Niente colore, taglia o aggettivi. Se il modello non è
    noto usa marca e tipo di capo, es. "Zara giacca pelle".
    annunci: fino a 3 link Vinted, Subito o Amazon.it dello stesso modello, prima quello che
    consigli. In alternativa prezzo in centesimi e condizione di un'offerta vista altrove: se non
    sai se è nuova o usata chiedilo prima. Senza entrambi dà solo i prezzi tipici."""
    if not re.search(r"\w", ricerca):
        raise ValueError("Indica marca e modello")
    if prezzo is not None and not annunci and condizione is None:
        raise ValueError(
            "Prima chiedi all'utente se è nuovo, usato o ricondizionato, poi passa condizione"
        )
    prime = prime_salvato()
    limits, causes, found = {}, {}, []
    async with httpx.AsyncClient(timeout=12) as client:
        sites = [s for s in ("vinted", "subito", "amazon") if s in SITES]
        results = await asyncio.gather(
            *(fetch(client, s, ricerca, prime=prime) for s in sites)
        )
        for site, (items, status) in zip(sites, results):
            found += items
            if status.get("limite"):
                reason = "Non ha risposto"
                if status.get("causa") not in (None, "timeout"):
                    reason = status["limite"]
                limits[site] = f"{reason}. Il confronto non lo comprende"
                if "causa" in status:
                    causes[site] = status["causa"]
        urls = list(dict.fromkeys(u.split("?")[0] for u in annunci or []))
        read = await asyncio.gather(
            *(_annuncio(client, u, found, prime) for u in urls), return_exceptions=True
        )

    groups = {
        "usato": [],
        "nuovo da privati": [],
        "nuovo su Amazon": [],
        "usato su Amazon": [],
        "ricondizionato su Amazon": [],
    }
    for item in found:
        group = _gruppo(item)
        if (
            group
            and item.valuta == "EUR"
            and simile(ricerca, item)
            and not difettoso(item)
        ):
            groups[group].append(item)

    def market(name, without=None):
        others = [i for i in groups[name] if str(i.url) != without]
        return mercato(others)

    rows, first = [], None
    for url, item in zip(urls, read):
        if isinstance(item, BaseException):
            known = isinstance(item, (freno.Bloccato, freno.Attesa))
            clear = known or isinstance(item, NonValutabile)
            reason = str(item) if clear else "Annuncio non leggibile"
            row = {"url": url, "limite": reason}
            if known:
                row["causa"] = item.causa
            elif isinstance(item, (TimeoutError, httpx.TimeoutException)):
                row["causa"] = "timeout"
            rows.append(row)
            continue
        group = _gruppo(item)
        row = {"url": url, "prezzo_articolo": euro(item.prezzo)}
        if group is None:
            row["valutazione"] = (
                "non valutabile, l'annuncio non dice se è nuovo o usato: chiedilo"
            )
            rows.append(row)
            continue
        data = market(group, str(item.url))
        if difettoso(item):
            row["valutazione"] = "non valutabile, il venditore dichiara un difetto"
        else:
            row["valutazione"] = _valutazione(item.prezzo, data)
            if not simile(ricerca, item):
                row["avviso"] = "Il titolo non conferma il modello cercato"
                # Un altro modello non può decidere tra nuovo e usato.
            elif first is None:
                judged = verdetto(item.prezzo, data)
                low = bool(judged) and judged[1].startswith("insolitamente")
                first = (group, _costo(item), low)
        rows.append(row)
    if prezzo is not None and not urls:
        group = {
            "nuovo": "nuovo su Amazon",
            "ricondizionato": "ricondizionato su Amazon",
        }.get(condizione, "usato")
        data = market(group)
        rows.append(
            {
                "prezzo_articolo": euro(prezzo),
                "valutazione": _valutazione(prezzo, data),
            }
        )
        judged = verdetto(prezzo, data)
        low = bool(judged) and judged[1].startswith("insolitamente")
        first = (group, _senza_spedizione(prezzo), low)

    typical = {}
    for name in groups:
        data = market(name)
        if "tipico" in data:
            typical[name] = (
                f"{euro(data['da'])} – {euro(data['a'])}, {data['annunci']} annunci"
            )
    output = {"annunci": rows, "prezzi_tipici": typical, "siti_mancanti": limits}
    if causes:
        output["cause_siti_mancanti"] = causes

    # L'alternativa di negozio è l'offerta Amazon credibile meno cara, con il link.
    kind, shop = "nuovo", None
    for kind in ("nuovo", "ricondizionato"):
        offers = _senza_estremi(groups[f"{kind} su Amazon"])
        shop = min(offers, key=lambda i: _costo(i).spesa, default=None)
        if shop:
            break
    shop_cost = _costo(shop) if shop else None
    used = market("usato")
    used_cost = _senza_spedizione(used["tipico"]) if "tipico" in used else None
    label, low = "prezzo tipico dell'usato", False
    if first and first[0] in ("nuovo su Amazon", "ricondizionato su Amazon"):
        kind, shop, shop_cost = first[0].split()[0], None, first[1]
    elif first:
        used_cost, low, label = first[1], first[2], "primo annuncio"
        if first[0] == "nuovo da privati":
            label += ", nuovo ma venduto da un privato"
        elif first[0] == "usato su Amazon":
            label += ", usato venduto su Amazon"
    if shop_cost and used_cost:
        advice = nuovo_o_usato(used_cost, shop_cost, low, kind) | {"confronto": label}
        if shop:
            advice["negozio_url"] = str(shop.url)
            advice["negozio_titolo"] = shop.titolo[:120]
            if shop.condizione is None:
                advice["negozio_condizione"] = (
                    "non dichiarata, controllala nella scheda"
                )
    else:
        missing = "nuovo su Amazon" if not shop_cost else "corrispondente usato"
        advice = {
            "scelta": "non confrontabile",
            "motivo": f"manca un prezzo del {missing}",
        }
    output["nuovo_o_usato"] = advice
    output = {k: v for k, v in output.items() if v}
    return output | {"come_mostrare": PREZZO}
