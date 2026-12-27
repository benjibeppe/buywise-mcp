"""Prezzo Amazon della taglia chiesta.

Nei risultati di ricerca Amazon mostra il prezzo di una taglia qualsiasi, spesso la meno cara.
Ogni coppia taglia e colore ha però una scheda propria. Qui si apre quella giusta e si
sostituiscono link, prezzo, disponibilità, venditore e arrivo. Se non si leggono tutti, il capo
non viene proposto.
"""

import asyncio
import re
from time import monotonic

import httpx

from buywise.base.freno import Attesa, Bloccato
from buywise.base.offers import Offer
from buywise.carrello.cart import pagina
from buywise.siti.amazon_product import parse_product, varianti
from buywise.vestiti.taglie import confronta_taglie, leggi, priorita

# Turno, pause e fermo dopo una verifica sono in freno.py, comuni a tutto BuyWise.
CANDIDATI = 8
BASTANO = 4  # Annunci trovati dopo i quali non si apre altro.
TEMPO = 10  # Secondi per ricerca. Alcuni client MCP chiudono le chiamate dopo 60.
RICORDA = 300
MAX_RICORDATE = 100
_ricordate = {}


async def _apri(client, asin, prime):
    html = await pagina(client, asin)

    def parse():
        return parse_product(html, asin, "IT", prime), varianti(html)

    return await asyncio.to_thread(parse)


async def _leggi(client, asin, prime):
    """Dati e varianti di una scheda, o quelli letti da meno di RICORDA secondi."""
    now = monotonic()
    for old in [k for k, (moment, _) in _ricordate.items() if now - moment > RICORDA]:
        del _ricordate[old]
    if (asin, prime) in _ricordate:
        return _ricordate[asin, prime][1]
    row = await _apri(client, asin, prime)
    if len(_ricordate) >= MAX_RICORDATE:
        del _ricordate[next(iter(_ricordate))]
    _ricordate[asin, prime] = now, row
    return row


def _posto(dimensioni):
    if "size_name" in dimensioni:
        return dimensioni.index("size_name")
    altre = [i for i, d in enumerate(dimensioni) if "size" in d and "special" not in d]
    return altre[0] if len(altre) == 1 else None


def scegli(gruppo, asin, taglie, genere=None, scarpe=False):
    """Varianti nello stesso colore con una delle taglie chieste, dalla più adatta.
    Ogni voce è ASIN, etichetta ed esito. Un esito None viene da una conversione."""
    posto = _posto(gruppo["dimensioni"])
    aperta = gruppo["valori"].get(asin)
    if posto is None or not aperta:
        return []

    def altro(valori):
        return [v for i, v in enumerate(valori) if i != posto]

    lunghezza = leggi(aperta[posto]).get("L")
    righe = []
    for codice, valori in gruppo["valori"].items():
        if len(valori) != len(aperta) or altro(valori) != altro(aperta):
            continue
        for ordine, taglia in enumerate(taglie):
            esito = confronta_taglie(taglia, valori[posto], "", genere, scarpe)
            # Da 2 in su la taglia non è quella chiesta, neppure dopo la conversione.
            if priorita(*esito) < 2:
                uguale = leggi(valori[posto]).get("L") == lunghezza
                chiave = priorita(*esito), ordine, not uguale, codice != asin
                righe.append((chiave, codice, valori[posto], esito[0]))
    righe.sort(key=lambda riga: riga[0])
    migliori = {}
    for _, codice, nome, fit in righe:
        migliori.setdefault(codice, (codice, nome, fit))
    return list(migliori.values())


def _offerta(item, dati, taglia):
    """L'annuncio della ricerca con i soli dati della scheda giusta, None se incompleti."""
    if not dati["prezzo"] or dati["disponibile"] is not True or not dati["venditore"]:
        return None
    # Spedizione e arrivo della ricerca valgono per un'altra taglia: si ripartisce da zero.
    spedizione = {k: v for k, v in dati["spedizione"].items() if k != "indizi"}
    return Offer(
        titolo=dati["titolo"],
        url=f"https://www.amazon.it/dp/{dati['asin']}",
        prezzo=dati["prezzo"],
        condizione=dati["condizione"],
        venditore=dati["venditore"],
        commissioni=0,
        disponibile=True,
        taglia=taglia,
        foto=item.foto,
        verifica=item.verifica,
        **spedizione,
    )


async def _controlla(client, item, taglie, genere, scarpe, prime):
    link = re.search(r"/dp/([A-Z0-9]{10})$", str(item.url))
    if not link:
        return None
    asin = link[1]
    dati, gruppo = await _leggi(client, asin, prime)
    if _posto(gruppo["dimensioni"]) is None:
        # Un annuncio senza scelta della taglia vale solo se il titolo la dichiara.
        for taglia in taglie:
            if confronta_taglie(taglia, "", dati["titolo"], genere, scarpe)[0]:
                offerta = _offerta(item, dati, taglia)
                return (offerta, True) if offerta else None
        return None
    # Se la prima variante non è in vendita si prova una sola alternativa.
    for codice, taglia, fit in scegli(gruppo, asin, taglie, genere, scarpe)[:2]:
        scelta = dati
        if codice != asin:
            scelta, _ = await _leggi(client, codice, prime)
        offerta = _offerta(item, scelta, taglia)
        if offerta:
            return offerta, fit
    return None


async def alla_taglia(client, items, taglie, genere=None, scarpe=False, prime=None):
    """Coppie annuncio e taglia, con prezzo e consegna della taglia chiesta, e l'esito
    dei controlli. items va ordinato dal più pertinente."""
    found, read, status = {}, 0, {}
    try:
        async with asyncio.timeout(TEMPO):
            for item in items[:CANDIDATI]:
                try:
                    row = await _controlla(client, item, taglie, genere, scarpe, prime)
                except (httpx.HTTPError, ValueError, LookupError, TypeError) as exc:
                    if isinstance(exc, (Attesa, Bloccato)):
                        raise
                    continue  # Una scheda illeggibile non ferma le altre.
                read += 1
                if row:
                    found.setdefault(str(row[0].url), row)
                if len(found) >= BASTANO:
                    break
    except Bloccato as exc:
        status |= {"limite": str(exc), "causa": exc.causa}
        if exc.http:
            status["http"] = exc.http
    except Attesa as exc:
        status |= {"limite": str(exc), "causa": exc.causa, "controllo_parziale": True}
    except TimeoutError:
        status |= {"causa": "timeout", "controllo_parziale": True}
    status["schede_taglia"] = read
    if items and not found and "limite" not in status:
        status["nota_taglia"] = (
            f"Nessun prezzo confermato nella taglia chiesta su Amazon, "
            f"{read} articoli controllati"
        )
    return list(found.values()), status
