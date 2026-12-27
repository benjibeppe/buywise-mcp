"""Schede e preventivi pubblici, operazioni sul carrello tramite il profilo locale."""

import asyncio
import re
from time import monotonic
from typing import Annotated

import httpx
from bs4 import BeautifulSoup
from pydantic import BaseModel, ConfigDict, Field

from buywise.base import freno
from buywise.base.offers import Condition
from buywise.base.regions import COUNTRIES, REGIONS
from buywise.base.schede import GUIDA, LISTA
from buywise.carrello.cart_bridge import (
    RESULT_TIMEOUT,
    UNAVAILABLE,
    UNKNOWN,
    Job,
    submit,
)
from buywise.ricerca import spedizione
from buywise.ricerca.rischi import recensioni_amazon
from buywise.siti.amazon_product import parse_product, varianti
from buywise.vestiti.taglie import prime_salvato

Asin = Annotated[str, Field(pattern=r"^[A-Z0-9]{10}$")]
Quantita = Annotated[int, Field(ge=1, le=10, strict=True)]
Prezzo = Annotated[int, Field(gt=0, strict=True)]
Venditore = Annotated[str, Field(min_length=1, max_length=120, pattern=r"\S")]


class Articolo(BaseModel):
    model_config = ConfigDict(extra="forbid")
    asin: Asin
    quantita: Quantita = 1
    prezzo_massimo: Prezzo
    condizione: Condition | None = None
    venditore: Venditore | None = None


class ArticoloLista(Articolo):
    venditore: Venditore


# Alcuni client MCP chiudono le chiamate dopo 60 secondi. Dopo 25 non si avvia altro.
TEMPO_LISTA = 25
# Entro questi secondi la lista risponde comunque, anche con un esito incerto.
TEMPO_MASSIMO = 55
# Errori che valgono per tutta la lista. Nessuna richiesta è partita.
BLOCCHI = (
    UNAVAILABLE["errore"],
    "Accedi prima",
    "Accesso non confermato",
    freno.VERIFICA,
    freno.ACCESSO,
    freno.INTERROTTA,
    freno.OCCUPATO,
    freno.DISCO,
)


def amazon_it() -> bool:
    return COUNTRIES.get("amazon") == "IT" and REGIONS["IT"].amazon == "www.amazon.it"


def _reviews(html):
    return recensioni_amazon(BeautifulSoup(html, "html.parser"))


async def pagina(client, asin):
    """La scheda pubblica di una variante, senza seguire reindirizzamenti."""
    if not amazon_it() or not re.fullmatch(r"[A-Z0-9]{10}", asin):
        raise ValueError("Serve un ASIN di Amazon.it")
    url = f"https://{REGIONS['IT'].amazon}/dp/{asin}"
    response = await freno.invia(client, client.build_request("GET", url))
    response.raise_for_status()
    return response.text


async def product(client, asin, prime=None, recensioni=False):
    html = await pagina(client, asin)
    item = await asyncio.to_thread(parse_product, html, asin, "IT", prime)
    item = {**item, "url": f"https://{REGIONS['IT'].amazon}/dp/{asin}"}
    if recensioni:
        item["recensioni"] = await asyncio.to_thread(_reviews, html)
        chosen = (await asyncio.to_thread(varianti, html))["valori"].get(asin)
        if chosen:
            # Il menu a tendina di Amazon nasconde la taglia, qui c'è sempre.
            item["variante"] = " / ".join(chosen)
    return item


async def scheda_amazon(asin: Asin, prime: bool | None = None) -> dict[str, object]:
    """Legge la scheda pubblica Amazon.it. Prezzo in centesimi. spedizione contiene costo e
    arrivo per un indirizzo generico. Tutto vale solo per la taglia e il colore scritti in
    variante, mai per un'altra taglia. recensioni: voto e critiche sul prodotto, con le
    accuse di falso o truffa da riportare come opinioni. prime: ometti per usare la preferenza salvata."""
    prime = prime_salvato() if prime is None else prime
    async with httpx.AsyncClient(timeout=12) as client:
        return await product(client, asin, prime, recensioni=True)


async def prepara_carrello_amazon(
    articoli: Annotated[list[Articolo], Field(min_length=1, max_length=5)],
    prime: bool | None = None,
) -> dict[str, object]:
    """Prepara un preventivo dalle schede pubbliche Amazon.it senza modificare il carrello.
    Prezzo massimo unitario in centesimi, spedizione esclusa. prime: ometti per usare
    la preferenza salvata. consegna somma la spedizione indicativa e dice quando arriva
    l'ultimo articolo."""
    prime = prime_salvato() if prime is None else prime
    if len({a.asin for a in articoli}) != len(articoli):
        raise ValueError("Un solo elemento per ASIN. Indica la quantità complessiva.")
    if not amazon_it():
        raise ValueError("Il carrello richiede il dominio ufficiale Amazon.it")
    async with httpx.AsyncClient(timeout=12) as client:
        # Una scheda alla volta. Dopo una verifica le altre si fermano da sole.
        items, started = [], monotonic()
        for a in articoli:
            try:
                if monotonic() - started >= TEMPO_LISTA:
                    raise freno.Attesa("tempo esaurito, scheda non aperta", "timeout")
                items.append(await product(client, a.asin, prime))
            except Exception as exc:  # noqa: BLE001 - Un articolo illeggibile ha il suo motivo.
                items.append(exc)
    problems, rows = [], []
    for a, item in zip(articoli, items):
        if isinstance(item, (freno.Bloccato, freno.Attesa)):
            problem = str(item)
        elif isinstance(item, Exception) or item.get("asin") != a.asin:
            problem = "scheda non verificabile"
        elif (
            not item.get("titolo")
            or not item.get("venditore")
            or item.get("disponibile") is not True
        ):
            problem = "titolo, venditore o disponibilità non verificati"
        elif (
            item.get("valuta") != "EUR"
            or not item.get("prezzo")
            or not 0 < item["prezzo"] <= a.prezzo_massimo
        ):
            problem = "prezzo assente o oltre il limite"
        elif a.condizione and a.condizione != item.get("condizione"):
            problem = "condizione diversa o ignota"
        elif a.venditore and a.venditore != item["venditore"]:
            problem = "venditore cambiato"
        else:
            rows.append(
                {
                    "asin": a.asin,
                    "titolo": item["titolo"],
                    "url": f"https://{REGIONS['IT'].amazon}/dp/{a.asin}",
                    "variante": item.get("variante"),
                    "condizione": item.get("condizione"),
                    "prezzo": item["prezzo"],
                    "venditore": item["venditore"],
                    "quantita": a.quantita,
                    "spedizione": item.get("spedizione") or {},
                }
            )
            continue
        problems.append({"asin": a.asin, "motivo": problem})
    if problems:
        return {"errori": problems, "stato": "Preventivo non creato"}
    return {
        "articoli": rows,
        "subtotale_centesimi": sum(r["quantita"] * r["prezzo"] for r in rows),
        "consegna": spedizione.carrello(rows, prime),
        "stato": "Subtotale senza spedizione. Carrello invariato.",
        "come_mostrare": LISTA,
    }


async def offerta_account_amazon(asin: Asin) -> dict[str, object]:
    """Verifica l'offerta Amazon.it visibile al profilo locale senza modificare il carrello.
    Usala prima dell'aggiunta. Prezzo e venditore possono differire dalla scheda pubblica."""
    reply = await submit(Job(action="preview", asin=asin))
    shipping = reply.get("spedizione")
    if (
        isinstance(shipping, dict)
        and shipping.get("spedizione_stimata")
        and "gratis con Prime" in shipping.get("spedizione_nota", "")
        and prime_salvato()
    ):
        # Il servizio del Mac non conosce la preferenza: la tariffa vale per chi non ha Prime.
        shipping |= {"spedizione_stimata": 0, "spedizione_nota": "Gratis con Prime"}
    return reply


async def leggi_carrello_amazon() -> dict[str, object]:
    """Legge gli articoli nel carrello personale Amazon.it dal profilo locale."""
    return await submit(Job(action="read"))


async def aggiungi_al_carrello_amazon(
    asin: Asin,
    quantita: Quantita,
    prezzo_massimo: Prezzo,
    venditore: Venditore,
    condizione: Condition | None = None,
) -> dict[str, object]:
    """Aggiunge una variante al carrello personale Amazon.it solo su richiesta esplicita.
    Indica venditore esatto e prezzo massimo unitario in centesimi, spedizione esclusa.
    Conserva ogni vincolo sulla condizione. Se prezzo o venditore sono cambiati chiedi conferma.
    Se l'esito è incerto rileggi il carrello e non ripetere. Nessun ordine."""
    return await submit(
        Job(
            action="add",
            asin=asin,
            quantita=quantita,
            prezzo_massimo=prezzo_massimo,
            venditore=venditore,
            condizione=condizione,
        )
    )


def _quantita_dubbia(articolo, carrello):
    """Perché un articolo già presente non basta, None se la quantità è confermata.
    Più righe con lo stesso ASIN sono offerte diverse: non si sommano."""
    righe = [r["quantita"] for r in carrello or [] if r["asin"] == articolo.asin]
    if len(righe) == 1 and righe[0] >= articolo.quantita:
        return None
    if not righe:
        return {"motivo": "quantità non letta"}
    if len(righe) > 1:
        return {"nel_carrello": righe, "motivo": "più righe per lo stesso ASIN"}
    return {"nel_carrello": righe[0], "motivo": "meno pezzi di quelli chiesti"}


async def aggiungi_lista_al_carrello_amazon(
    articoli: Annotated[list[ArticoloLista], Field(min_length=1, max_length=10)],
) -> dict[str, object]:
    """Aggiunge più articoli al carrello personale Amazon.it, uno alla volta. Usalo solo su
    richiesta esplicita, dopo che l'utente ha visto e approvato ogni articolo con prezzo e
    venditore. Prezzo massimo unitario in centesimi, spedizione esclusa. rimanenti elenca gli
    articoli non tentati. Se c'è incerto rileggi prima il carrello. Se manca qualcosa dillo prima
    di tutto. quantita_da_controllare: già presenti ma non bastano o non si sa, con il
    motivo. Non modificarli da solo. Se prezzo o venditore sono cambiati chiedi conferma.
    Nessun ordine."""
    if len({a.asin for a in articoli}) != len(articoli):
        raise ValueError("Un solo elemento per ASIN. Indica la quantità complessiva.")
    jobs = [Job(action="add", **a.model_dump()) for a in articoli]
    result = {"aggiunti": [], "gia_presenti": [], "non_aggiunti": []}
    started = monotonic()
    done = 0
    for job in jobs:
        elapsed = monotonic() - started
        if elapsed >= TEMPO_LISTA:
            result["avviso"] = "Tempo esaurito. Passa i rimanenti a una nuova chiamata."
            break
        reply = await submit(job, min(RESULT_TIMEOUT, TEMPO_MASSIMO - elapsed))
        if "articoli" in reply:
            result["carrello"] = reply["articoli"]
        error = reply.get("errore")
        if reply.get("stato") == "Aggiunto":
            result["aggiunti"].append({"asin": job.asin, "quantita": job.quantita})
        elif not error or error == UNKNOWN["errore"]:
            result["incerto"] = job.asin
            result["avviso"] = UNKNOWN["errore"]
            if "motivo" in reply:
                result["motivo"] = reply["motivo"]
            done += 1
            break
        elif error.startswith(BLOCCHI):
            result["avviso"] = error
            break
        elif error.startswith("ASIN già presente"):
            result["gia_presenti"].append(job.asin)
        else:
            result["non_aggiunti"].append({"asin": job.asin, "motivo": error})
        done += 1
    result["rimanenti"] = [a.model_dump(exclude_none=True) for a in articoli[done:]]
    dubbi = [
        {"asin": a.asin, "chiesti": a.quantita, **dubbio}
        for a in articoli
        if a.asin in result["gia_presenti"]
        and (dubbio := _quantita_dubbia(a, result.get("carrello")))
    ]
    if dubbi:
        result["quantita_da_controllare"] = dubbi
    # La guida presuppone di avere tutto: prima si dice che cosa manca.
    if not (
        dubbi or "incerto" in result or result["non_aggiunti"] or result["rimanenti"]
    ):
        result["come_mostrare"] = GUIDA
    return result


async def rimuovi_dal_carrello_amazon(
    asin: Asin, quantita: Quantita
) -> dict[str, object]:
    """Rimuove una riga intera dal carrello personale Amazon.it solo su richiesta esplicita.
    Indica la quantità attesa nella riga, non il numero di pezzi da sottrarre."""
    return await submit(Job(action="remove", asin=asin, quantita=quantita))
