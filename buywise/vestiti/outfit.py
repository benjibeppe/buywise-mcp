"""Outfit completo a partire da un capo che l'utente ha già.

L'assistente guarda il capo e decide che cosa ci sta bene. BuyWise cerca gli altri pezzi
e fa i conti, perché il budget vale per tutto l'outfit, spedizioni comprese.
"""

import asyncio
import math
from itertools import product, zip_longest
from time import monotonic
from typing import Annotated
from urllib.parse import urlsplit

import httpx
from pydantic import BaseModel, ConfigDict, Field

from buywise.base.offers import Condition, Money
from buywise.base.schede import OUTFIT, breve, data_breve, euro, riepilogo_siti
from buywise.ricerca.spedizione import AMAZON_SOGLIA, AMAZON_STANDARD
from buywise.vestiti import capi, taglia_amazon
from buywise.vestiti.taglia_amazon import Sessione, Variante
from buywise.vestiti.taglie import prime_salvato, priorita

Breve = Annotated[str, Field(min_length=1, max_length=40)]
Link = Annotated[str, Field(max_length=500)]

# Annunci mostrati per pezzo: meno pezzi, più scelta.
MOSTRATI = {1: 10, 2: 7, 3: 6, 4: 5}
PROPOSTE = 3
# Margine per ogni spedizione non dichiarata. È una scelta prudente di BuyWise, non una
# tariffa: serve solo a mettere in fondo le proposte che lasciano troppo poco.
MARGINE = 500
# Secondi dopo i quali non si cerca un altro pezzo. Alcuni client chiudono dopo 60.
TEMPO = 40
# Quanto pesa ogni tipo di pezzo quando il budget va diviso. Scelta di BuyWise.
PESI = {"scarpe": 3, "borse": 2, "vestiti": 2, "accessori": 1}
# Per le offerte personali si ricorda soltanto la variante per cinque minuti.
RICORDA = 1800
MAX_VISTI = 400
_visti = {}


class Pezzo(BaseModel):
    model_config = ConfigDict(extra="forbid")
    nome: Breve
    ricerche: Annotated[
        list[Annotated[str, Field(min_length=2, max_length=100)]],
        Field(min_length=1, max_length=2),
    ]
    taglia: Annotated[
        str,
        Field(
            min_length=1,
            max_length=60,
            description='Es. "IT 48", "EUR 42", "M". Se l\'utente ne accetta più di una '
            'passale tutte separate da " / ", es. "M / L". "qualsiasi" se non conta',
        ),
    ]
    tipo: capi.Kind = "vestiti"
    colore: Breve | None = None
    materiale: Breve | None = None
    piace: Annotated[list[capi.Wish], Field(max_length=4)] = []
    evita: Annotated[list[capi.Wish], Field(max_length=4)] = []
    condizione: Condition | None = None
    massimo: Money | None = None


def _ricorda(site, item, sessione):
    now = monotonic()
    url = str(item.url)
    _visti.pop(url, None)
    for old in [
        u for u, (moment, _, value) in _visti.items() if now - moment > _durata(value)
    ]:
        del _visti[old]
    if len(_visti) >= MAX_VISTI:
        del _visti[next(iter(_visti))]
    _visti[url] = now, site, sessione.varianti.get(url, item)


def _durata(item):
    return taglia_amazon.RICORDA if isinstance(item, Variante) else RICORDA


async def _ritrova(urls, prime, sessione):
    """Annunci già mostrati, come coppie sito e offerta."""
    rows = []
    for url in dict.fromkeys(urls):
        moment, site, item = _visti.get(url, (None, None, None))
        if moment is None or monotonic() - moment > _durata(item):
            raise ValueError(
                "Uno dei link è scaduto o non è tra gli annunci mostrati. "
                "Ripeti la ricerca con completa_outfit"
            )
        rows.append((site, item))
    if sum(isinstance(item, Variante) for _, item in rows) > taglia_amazon.MAX_PAGINE:
        raise ValueError(
            f"Scegli al massimo {taglia_amazon.MAX_PAGINE} capi Amazon da rileggere con l'account."
        )
    scadenza = min(sessione.scadenza, monotonic() + taglia_amazon.TEMPO)
    for i, (site, item) in enumerate(rows):
        if isinstance(item, Variante):
            try:
                rows[i] = site, await item.rileggi(prime, sessione, scadenza)
            except ValueError as exc:
                raise ValueError(
                    f"{exc} Togli https://www.amazon.it/dp/{item.asin} dai capi scelti per continuare senza questo articolo."
                ) from exc
    return rows


def _a_mano(item):
    return bool(item.solo_ritiro)


def _annuncio(item):
    """Lo stesso annuncio può avere link diversi solo nei parametri."""
    parts = urlsplit(str(item.url))
    return parts.netloc, parts.path.rstrip("/")


def _ripetuti(items):
    """Vero se lo stesso annuncio vale per due pezzi: se ne può comprare uno solo."""
    return len({_annuncio(item) for item in items}) < len(items)


def _incerto(item):
    """Vero se l'annuncio non dice quanto costa riceverlo."""
    if _a_mano(item):
        return False
    shipping = (item.spedizione, item.spedizione_stimata, item.spedizione_da)
    return item.commissioni is None or all(cost is None for cost in shipping)


def conto(items, prime=None):
    """Somma in centesimi con i costi noti. Gli articoli spediti da Amazon viaggiano
    insieme: senza Prime la tariffa si paga una volta, e sparisce sopra la soglia."""
    total = sum(item.minimo for item in items)
    shared = [
        i for i in items if i.spedizione is None and i.spedizione_stimata is not None
    ]
    if shared and not prime and sum(i.prezzo for i in shared) < AMAZON_SOGLIA:
        total += AMAZON_STANDARD
    return total


def _riepilogo(numbered, budget, prime, tipo="massimo"):
    """Il conto già scritto, con i numeri degli annunci di cui manca un costo."""
    items = [item for _, item in numbered]
    total = conto(items, prime)
    currency = items[0].valuta
    unknown = [n for n, item in numbered if _incerto(item)]
    rough = unknown or any(i.spedizione is None and not _a_mano(i) for i in items)
    row = {"totale": f"{'da ' if rough else ''}{euro(total, currency)}"}
    gap = euro(abs(budget - total), currency)
    if tipo == "massimo":
        row["entro_budget"] = total <= budget and (
            "con i costi noti, da confermare" if rough else True
        )
        row["resta" if total <= budget else "supera_di"] = gap
    else:
        side = "in meno" if total < budget else "in più"
        row["rispetto_alla_cifra"] = f"{gap} {side}" if total != budget else "uguale"
    if unknown:
        row["costi_non_dichiarati_per"] = unknown
    arrivals = [i.arrivo_max for i in items]
    if all(arrivals):
        row["completo_entro"] = data_breve(max(arrivals)) + (
            " (stima)" if any(i.arrivo_fonte == "stimato" for i in items) else ""
        )
    return row


def _quote(pezzi, low, high):
    """Spesa minima e massima di ogni pezzo. Se ogni pezzo resta nella sua, il totale
    resta nella fascia dell'outfit."""
    whole = sum(PESI[p.tipo] for p in pezzi)
    shares = []
    for pezzo in pezzi:
        part = PESI[pezzo.tipo] / whole
        floor = low and int(low * part)
        top = int(high * part) if high else None
        if pezzo.massimo is not None:
            top = min(top or pezzo.massimo, pezzo.massimo)
            floor = floor and min(floor, top * 60 // 100)
        shares.append((floor, top))
    return shares


def _classifica(pezzo, found, genre, share, priorita_utente):
    """Annunci di un pezzo dal più adatto, alternando i siti perché siano tutti presenti.
    Prima quelli nella quota del pezzo, così il totale si avvicina a quanto vuole spendere."""
    floor, top = share
    size = None if pezzo.taglia.casefold().strip() == "qualsiasi" else pezzo.taglia
    sites = []
    for site, items in found.items():
        rows = []
        for item, fit in items:
            check = (
                capi._size_check(size, item, genre, pezzo.tipo) if size else (fit, "")
            )
            distance = capi._distance(
                item.titolo, pezzo.ricerche, pezzo.colore, pezzo.piace
            )
            rows.append((item, check, distance + capi.usura(item, priorita_utente)))
        cheap = priorita_utente == "risparmio"
        rows.sort(key=capi._by_price if cheap else capi._by_likeness)
        sites.append([(site, *row) for row in rows])
    ranked = [row for group in zip_longest(*sites) for row in group if row]
    if floor:
        ranked.sort(
            key=lambda r: r[1].minimo < floor or bool(top and r[1].minimo > top)
        )
    return ranked


def _economico(rows):
    """Il meno caro tra gli annunci pertinenti e spediti, o tra tutti se non ce ne sono."""
    good = [r for r in rows if r[3] <= 1 and not _a_mano(r[1]) and priorita(*r[2]) < 4]
    return min(good or rows, key=lambda r: r[1].minimo, default=None)


def _scegli(ranked, room, shown):
    """Per ogni pezzo gli annunci che lasciano abbastanza soldi per gli altri.
    room è la spesa massima rimasta, infinita se non c'è. Il più economico resta sempre, così un outfit esiste."""
    cheap = [_economico(rows) for rows in ranked]
    least = sum(row[1].minimo for row in cheap if row)
    if least > room:
        return [
            sorted(rows, key=lambda r: (r[3] > 1, r[1].minimo))[:shown]
            for rows in ranked
        ], least
    pools = []
    for rows, low in zip(ranked, cheap):
        if not low:
            pools.append([])
            continue
        limit = room - least + low[1].minimo
        pool = [r for r in rows if r[1].minimo <= limit]
        head = pool[:shown]
        if low not in head:
            head[-1] = low
        pools.append(head)
    return pools, least


def _proposte(pools, fixed, low, high, prime):
    """Fino a 3 outfit sotto la spesa massima, i più adatti e il più possibile diversi.
    Quelli sotto la spesa minima vengono dopo, dal più vicino. pools contiene, per ogni
    pezzo, coppie numero e annuncio in ordine di adattezza."""
    valid = []
    for combo in product(*(enumerate(pool) for pool in pools)):
        items = [item for _, (_, item) in combo]
        if _ripetuti([*fixed, *items]):
            continue
        total = conto([*fixed, *items], prime)
        if high is not None and total > high:
            continue
        # Un ritiro a mano può essere lontano: solo se non c'è altro.
        score = sum(rank + 20 * _a_mano(item) for rank, (_, item) in combo)
        reserve = MARGINE * sum(_incerto(item) for item in items)
        tight = high is not None and total + reserve > high
        below = max(0, (low or 0) - total)
        # A parità di adattezza, con un minimo si resta vicini alla cifra detta.
        extra = (total - low) / low if low and high is None and not below else 0
        valid.append((below, tight, score + 5 * extra, [pair for _, pair in combo]))
    chosen, used = [], set()
    while valid and len(chosen) < PROPOSTE:
        best = min(
            valid,
            key=lambda r: (r[0], r[1], sum(n in used for n, _ in r[3]), r[2]),
        )
        valid.remove(best)
        chosen.append(best[3])
        used |= {n for n, _ in best[3]}
    return chosen


async def completa_outfit(
    pezzi: Annotated[list[Pezzo], Field(min_length=1, max_length=4)],
    genere: capi.Genre,
    budget: Annotated[
        int, Field(ge=100, strict=True, description="Totale dell'outfit, in centesimi")
    ],
    budget_tipo: Annotated[
        capi.Tipo,
        Field(
            description='"circa" se dice «sui 100 €» o «intorno a», "almeno" se dà un minimo, '
            '"massimo" se dà un tetto o solo un budget'
        ),
    ] = "massimo",
    priorita: Annotated[
        capi.Priorita | None,
        Field(description="Scelta dall'utente. Obbligatoria con un budget massimo"),
    ] = None,
    stile: Annotated[
        capi.Stile | None,
        Field(
            description="La descrizione libera di stile e fit, con le parole dell'utente"
        ),
    ] = None,
    gia_scelti: Annotated[list[Link], Field(max_length=4)] | None = None,
    condizione: Condition | None = None,
    siti: list[capi.Shop] | None = None,
    prime: bool | None = None,
):
    """Completa un outfit partendo da un capo che l'utente ha già, in foto o descritto a parole.
    Cerca gli altri pezzi su Vinted, Subito e Amazon con un unico budget totale, spedizioni e
    commissioni note comprese. Per un capo solo, simile a una foto, usa trova_capi.
    Prima di cercare guarda mie_preferenze, poi chiedi in un solo messaggio ciò che l'utente non ha
    ancora detto, al massimo quattro domande, con le opzioni se l'app le permette:
    1. quali pezzi e se da uomo o da donna; 2. la taglia di ogni pezzo, a scelta multipla, perché
    può volerne più di una; 3. qualità, equilibrio o risparmio, solo se ha dato un budget massimo;
    4. per ultima, a testo libero: «Descrivi lo stile e il fit che vuoi», con esempi come oversize,
    streetwear, aderente. Non dedurre genere e taglia dalla foto. Non cercare il capo che ha già.
    Guarda il capo e scegli per ogni pezzo colore e modello che ci stanno bene e rispettano stile.
    pezzi: ricerche da 1 a 2 descrizioni brevi in italiano che iniziano con il tipo di capo (es.
    "chino slim"). Colore, materiale, piace (dettagli in parole da annuncio, ricavati anche da
    stile) ed evita vanno nei loro campi. condizione e massimo di un pezzo solo se li dice l'utente.
    gia_scelti: i link dei pezzi da tenere mentre ne cambi un altro. Il budget resta quello totale.
    Restituisce gli annunci per pezzo, un'immagine con le foto numerate e fino a 3 proposte. Sono
    calcolate su titoli e prezzi: guarda le foto accanto al capo dell'utente e, se un'altra
    combinazione sta meglio, usala dopo aver rifatto il conto con totale_outfit, restando vicino
    alla spesa voluta. Non sommare a mente. Controlla le taglie con valuta_taglia.
    Se c'è nota_budget riportala. Rispondi come indica come_mostrare."""
    if len(pezzi) + len(gia_scelti or []) > 5:
        raise ValueError("Un outfit può avere al massimo 5 pezzi da comprare")
    prime = prime_salvato() if prime is None else prime
    genre = None if genere == "indifferente" else genere
    started = monotonic()
    sessione = Sessione(started + TEMPO)
    kept = await _ritrova(gia_scelti or [], prime, sessione)
    fixed = [item for _, item in kept]
    low, high = capi.fascia(budget, budget_tipo, priorita)
    spent = sum(item.minimo for item in fixed)
    room = math.inf if high is None else high - spent
    shares = _quote(pezzi, low and max(0, low - spent), high and max(0, high - spent))
    if room <= 0:
        raise ValueError("I pezzi già scelti usano tutto il budget")
    names = list(dict.fromkeys(siti or ("vinted", "subito", "amazon")))
    reports, ranked, late, esiti = [], [], [], []
    taken = {_annuncio(item) for item in fixed}
    async with httpx.AsyncClient(timeout=12) as client:
        # Un pezzo alla volta, per non mandare troppe richieste insieme allo stesso sito.
        for pezzo, share in zip(pezzi, shares):
            if monotonic() - started >= TEMPO:
                late.append(pezzo.nome)
                reports.append({})
                ranked.append([])
                continue
            size = pezzo.taglia
            state = pezzo.condizione or condizione
            if pezzo.tipo == "vestiti":
                pezzo.piace = [*pezzo.piace, *capi.dettagli_stile(stile)]
            searches = list(pezzo.ricerche)
            if pezzo.piace and not capi._mentions(pezzo.piace[0], " ".join(searches)):
                searches.insert(0, f"{searches[0]} {pezzo.piace[0]}")
            caps = [c for c in (room, pezzo.massimo) if c not in (None, math.inf)]
            # Il minimo serve perché i siti mostrino anche annunci di quel prezzo.
            for floor in dict.fromkeys((share[0] and share[0] * 60 // 100, None)):
                report, found = await capi.search(
                    client,
                    searches,
                    names,
                    None if size.casefold().strip() == "qualsiasi" else size,
                    (
                        pezzo.colore,
                        pezzo.materiale,
                        genre,
                        pezzo.tipo,
                        min(caps, default=None),
                        state,
                    ),
                    pezzo.evita,
                    prime=prime,
                    floor=floor,
                    sessione=sessione,
                    esiti=esiti,
                )
                if any(found.values()) or monotonic() - started >= TEMPO:
                    break
            found = {
                site: [row for row in rows if _annuncio(row[0]) not in taken]
                for site, rows in found.items()
            }
            reports.append(report)
            ranked.append(_classifica(pezzo, found, genre, share, priorita))
        pools, least = _scegli(ranked, room, MOSTRATI[len(pezzi)])
        shown = [row for pool in pools for row in pool]
        photos = await asyncio.gather(
            *(capi._photo(client, item.foto) for _, item, *_ in shown)
        )
    for site, item, *_ in shown:
        _ricorda(site, item, sessione)
    number, groups, numbered, labels = 0, [], [], []
    for pezzo, report, pool in zip(pezzi, reports, pools):
        offers, pairs = [], []
        for site, item, (fit, note), _ in pool:
            number += 1
            row = capi._row(
                number,
                site,
                item,
                fit,
                pezzo.condizione or condizione,
                pezzo.materiale,
                "" if fit else note,
            )
            offers.append(breve(row))
            pairs.append((number, item))
            labels.append(
                f"{number} {pezzo.nome[:12]} {euro(item.minimo, item.valuta)}"
            )
        limits = {s: r["limite"] for s, r in report.items() if "limite" in r}
        size_note = report.get("amazon", {}).get("nota_taglia")
        doubtful = report.get("amazon", {}).get("da_verificare")
        fuori = report.get("amazon", {}).get("fuori_budget")
        groups.append(
            {"pezzo": pezzo.nome, "offerte": offers}
            | ({"siti_senza_risposta": limits} if limits else {})
            | ({"nota_taglia": size_note} if size_note else {})
            | ({"amazon_da_verificare": doubtful} if doubtful else {})
            | ({"amazon_fuori_budget": fuori} if fuori else {})
        )
        numbered.append(pairs)
    data = {"budget": euro(budget), "pezzi": groups, **riepilogo_siti(esiti)}
    if kept:
        data["gia_scelti"] = [
            breve({**capi._row(None, site, item, True, None, None), "n": None})
            for site, item in kept
        ]
    missing = [p.nome for p, pool in zip(pezzi, pools) if not pool]
    if late:
        data["non_cercati"] = late
        data["avviso"] = (
            "Tempo esaurito. Ripeti la ricerca solo per i pezzi non cercati"
        )
    if absent := [name for name in missing if name not in late]:
        data["non_trovati"] = absent
    data["come_mostrare"] = OUTFIT
    if not shown:
        return [data]
    combos = [] if missing else _proposte(numbered, fixed, low, high, prime)
    data["proposte"] = [
        {"capi": [n for n, _ in combo]}
        | _riepilogo(
            [*combo, *(("già scelto", i) for i in fixed)], budget, prime, budget_tipo
        )
        for combo in combos
    ]
    if not combos and not missing:
        totals = [
            conto(items, prime)
            for combo in product(*numbered)
            if not _ripetuti(items := [*fixed, *(item for _, item in combo)])
        ]
        if totals:
            needed = max(least + sum(i.minimo for i in fixed), min(totals))
            data["servono_almeno"] = euro(needed)
        else:
            data["nota_proposte"] = (
                "Gli stessi annunci valgono per più pezzi: serve una ricerca diversa"
            )
    if low and combos:
        near = conto([*fixed, *(item for _, item in combos[0])], prime) >= low
        data["nota_budget"] = capi.nota_fascia(low, high, near)
    if stile:
        data["stile_richiesto"] = stile
    sheet = await asyncio.to_thread(
        capi.contact_sheet, photos, labels, (230, 290), max(map(len, pools))
    )
    return [data, sheet]


async def totale_outfit(
    link: Annotated[list[Link], Field(min_length=1, max_length=5)],
    budget: Annotated[int, Field(ge=100, strict=True)],
    budget_tipo: capi.Tipo = "massimo",
    prime: bool | None = None,
) -> dict[str, object]:
    """Rifà il conto di un outfit con gli annunci scelti tra quelli di completa_outfit.
    Usala quando la combinazione non è tra le proposte. link: i campi url degli annunci, uno per
    pezzo. Massimo 5 link, di cui al massimo 4 da rileggere con l’account Amazon.
    budget è quello totale, in centesimi, con lo stesso budget_tipo. costi_non_dichiarati_per usa l'ordine dei link."""
    prime = prime_salvato() if prime is None else prime
    sessione = Sessione(monotonic() + taglia_amazon.TEMPO)
    items = [item for _, item in await _ritrova(link, prime, sessione)]
    if len({item.valuta for item in items}) > 1:
        raise ValueError("Valute diverse")
    return _riepilogo(list(enumerate(items, 1)), budget, prime, budget_tipo)
