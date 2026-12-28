"""Prezzo Amazon della taglia chiesta, letto con il profilo Chrome dell'utente.

Nei risultati di ricerca Amazon mostra il prezzo di una taglia qualsiasi, spesso la meno cara.
Ogni coppia taglia e colore ha però una scheda propria. Il servizio del Mac apre quella giusta
in sola lettura, se l'utente lo ha permesso. Ciò che non si riesce a verificare resta un link
senza prezzo. Le schede pubbliche non si aprono mai, neppure dopo un rifiuto.
"""

import re
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from time import monotonic

from pydantic import ValidationError

from buywise.base.freno import in_docker
from buywise.base.offers import Offer
from buywise.carrello import consenso
from buywise.carrello.cart_bridge import UNAVAILABLE, UNKNOWN, Job, submit, supporta
from buywise.vestiti.taglie import confronta_taglie, leggi, priorita

# Turno, pause e fermo dopo una verifica sono in freno.py, comuni a tutto BuyWise.
CANDIDATI = 2  # Articoli da verificare, uno alla volta.
PAGINE = 2  # Per articolo: la scheda trovata e, se serve, quella della taglia.
MAX_PAGINE = CANDIDATI * PAGINE  # Anche con più pezzi e fasce di prezzo.
MOSTRATI = 4  # Articoli non verificati da mostrare come semplici link.
TEMPO = 20  # Secondi per ricerca. Alcuni client MCP chiudono le chiamate dopo 60.
MINIMO = 3  # Con meno secondi una pagina non farebbe in tempo a rispondere.
RICORDA = 300
MAX_RICORDATE = 100
# Solo quali taglie e colori ha una scheda. Mai prezzi: dipendono dall'account.
_mappe = {}

SPENTA = (
    "Prezzi Amazon della taglia non verificati: la lettura con l'account è spenta. "
    f"Si accende sul Mac, dal Terminale, con {consenso.ACCENDI}"
)
VECCHIO = (
    "Prezzi Amazon della taglia non verificati: il servizio del Mac è spento o va "
    "aggiornato con buywise carrello"
)
NEL_CONTAINER = "Prezzi Amazon della taglia non verificati: si leggono solo dal Mac"


class Fermo(Exception):
    """Il percorso Amazon si interrompe. Nessun altro tentativo."""

    def __init__(self, messaggio, causa, fase=None):
        super().__init__(messaggio)
        self.causa = causa
        self.fase = fase


class Sessione:
    """Una sola chiamata dell'utente: ciò che è già stato letto non si riapre, e dopo un
    rifiuto non si riprova per gli altri pezzi o per un'altra fascia di prezzo."""

    def __init__(self, scadenza=float("inf")):
        self.schede = {}
        self.pagine = 0
        self.varianti = {}
        self.fermo = None
        self.scadenza = scadenza  # Di tutta la chiamata, per esempio di un outfit.


def _impedimento():
    """Perché non si possono leggere le taglie, deciso prima di aprire qualunque pagina."""
    if in_docker():
        return NEL_CONTAINER
    if not consenso.attivo():
        return SPENTA
    return None if supporta("variant_preview") else VECCHIO


def _mappa(asin):
    now = monotonic()
    for old in [k for k, (moment, _) in _mappe.items() if now - moment > RICORDA]:
        del _mappe[old]
    return _mappe.get(asin, (0, None))[1]


async def _scheda(asin, prime, scadenza, sessione):
    if not consenso.attivo():
        raise Fermo(SPENTA, "consenso")
    if asin in sessione.schede:
        return sessione.schede[asin]
    if sessione.pagine >= MAX_PAGINE:
        raise Fermo("Limite di schede Amazon per questa richiesta", "limite_schede")
    resta = scadenza - monotonic()
    if resta < MINIMO:
        raise Fermo(
            "Tempo insufficiente per aprire un’altra scheda Amazon",
            "timeout",
            "prima_invio",
        )
    job = Job(
        action="variant_preview", asin=asin, prime=prime, scade=time.time() + resta
    )
    sessione.pagine += 1
    dati = await submit(job, resta)
    if dati == UNKNOWN:
        raise Fermo(
            "Esito della lettura Amazon sconosciuto", "servizio", "esito_sconosciuto"
        )
    if "errore" in dati:
        causa = "servizio" if dati == UNAVAILABLE else dati.get("causa", "servizio")
        raise Fermo(str(dati["errore"]), causa, dati.get("fase"))
    if dati.get("asin") != asin:
        raise Fermo("Risposta del servizio non riconosciuta", "servizio")
    if not consenso.attivo():
        raise Fermo(SPENTA, "consenso")
    # Anche una risposta di un servizio precedente può contenere codici non validi.
    dati = dati | {
        "valori": {
            k: v for k, v in dati["valori"].items() if re.fullmatch(r"[A-Z0-9]{10}", k)
        }
    }
    sessione.schede[asin] = dati
    if asin in dati["valori"]:
        while len(_mappe) >= MAX_RICORDATE:
            del _mappe[next(iter(_mappe))]
        _mappe[asin] = monotonic(), {k: dati[k] for k in ("dimensioni", "valori")}
    return dati


def _posto(dimensioni):
    if "size_name" in dimensioni:
        return dimensioni.index("size_name")
    altre = [i for i, d in enumerate(dimensioni) if "size" in d and "special" not in d]
    return altre[0] if len(altre) == 1 else None


def _posto_colore(dimensioni):
    posti = [i for i, d in enumerate(dimensioni) if "color" in d]
    return posti[0] if len(posti) == 1 else None


def _nel_colore(gruppo, aperta, posto, adatta, colore):
    """I valori della scheda aperta nel colore chiesto. None se quel colore non c'è con la
    taglia giusta, oppure se più sfumature lo sono."""
    tinta = _posto_colore(gruppo["dimensioni"])
    if colore is None or tinta is None or colore(aperta[tinta]):
        return aperta
    nomi = {
        valori[tinta]
        for valori in gruppo["valori"].values()
        if len(valori) == len(aperta)
        and all(v == aperta[i] for i, v in enumerate(valori) if i not in (posto, tinta))
        and colore(valori[tinta])
        and adatta(valori[posto])
    }
    if len(nomi) != 1:
        return None
    return [next(iter(nomi)) if i == tinta else v for i, v in enumerate(aperta)]


def scegli(gruppo, asin, taglie, genere=None, scarpe=False, colore=None):
    """Varianti nel colore chiesto, o in quello aperto, con una delle taglie, dalla più
    adatta. Ogni voce è ASIN, etichetta ed esito. Un esito None viene da una conversione.
    colore dice se il nome di un colore è quello voluto."""
    posto = _posto(gruppo["dimensioni"])
    aperta = gruppo["valori"].get(asin)
    if posto is None or not aperta:
        return []

    def adatta(valore):
        return any(
            confronta_taglie(taglia, valore, "", genere, scarpe)[0] for taglia in taglie
        )

    aperta = _nel_colore(gruppo, aperta, posto, adatta, colore)
    if aperta is None:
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


def _offerta(dati, taglia):
    """L'annuncio con i soli dati della scheda giusta, None se incompleti."""
    offerta = dati["offerta"]
    if not offerta or not offerta["prezzo"] or not offerta["venditore"]:
        return None
    try:
        return Offer(
            titolo=offerta["titolo"],
            url=f"https://www.amazon.it/dp/{dati['asin']}",
            valuta=offerta["valuta"],
            prezzo=offerta["prezzo"],
            condizione=offerta["condizione"],
            venditore=offerta["venditore"],
            commissioni=0,
            disponibile=True,
            taglia=taglia,
            foto=offerta["foto"],
            verifica=datetime.now(UTC).isoformat(),
            **offerta["spedizione"],
        )
    except ValidationError:
        return None


@dataclass(frozen=True)
class Variante:
    """Identità del capo per rifare il conto, senza conservare il prezzo."""

    asin: str
    taglia: str
    dimensioni: tuple
    valori: tuple
    genere: str | None
    scarpe: bool
    condizione: str | None
    colore: Callable[[str], bool] | None

    async def rileggi(self, prime, sessione, scadenza):
        if motivo := _impedimento():
            raise ValueError(motivo)
        try:
            dati = await _scheda(self.asin, prime, scadenza, sessione)
        except Fermo as exc:
            raise ValueError(str(exc)) from exc
        if (
            tuple(dati["dimensioni"]) == self.dimensioni
            and tuple(dati["valori"].get(self.asin, ())) == self.valori
            and not dati.get("esaurita")
            and (item := _offerta(dati, self.taglia))
            and (
                not self.colore
                or _posto_colore(self.dimensioni) is not None
                or self.colore(item.titolo)
            )
            and confronta_taglie(
                self.taglia,
                self.taglia if _posto(self.dimensioni) is not None else "",
                item.titolo,
                self.genere,
                self.scarpe,
            )[0]
            is True
        ):
            if item.condizione != self.condizione:
                raise ValueError(
                    "Condizione Amazon cambiata o non confermata. Ripeti la ricerca."
                )
            return item
        raise ValueError("Variante Amazon non confermata. Ripeti la ricerca.")


class _Ricerca:
    """La verifica di un articolo alla volta, con al massimo PAGINE pagine ciascuno."""

    def __init__(self, taglie, genere, scarpe, prime, colore, scadenza, sessione):
        self.criteri = taglie, genere, scarpe
        self.prime, self.colore = prime, colore
        self.scadenza, self.sessione = scadenza, sessione
        self.link = None
        self.contrasti = (
            set()
        )  # Il confronto dipende dalla taglia chiesta per questo pezzo.
        self.risolte = set()  # Varianti confermate o dichiarate non disponibili.

    def gia_risolto(self, asin):
        """Vero se è un'altra taglia o un altro colore di un articolo già verificato."""
        for dati in self.sessione.schede.values():
            if asin in dati["valori"]:
                codici = {codice for codice, _ in self.scelte(dati, asin)}
                return bool(codici) and codici <= self.risolte
        return False

    def scelte(self, gruppo, asin):
        """Solo le taglie certe: una conversione resta da verificare."""
        righe = scegli(gruppo, asin, *self.criteri, self.colore)
        return [(codice, nome) for codice, nome, fit in righe if fit is True]

    def unica(self, dati):
        """Un articolo senza scelta della taglia vale solo se il titolo la dichiara."""
        titolo = (dati["offerta"] or {}).get("titolo", "")
        taglie, genere, scarpe = self.criteri
        if self.colore and not self.colore(titolo):
            return None
        for taglia in taglie:
            if confronta_taglie(taglia, "", titolo, genere, scarpe)[0]:
                return _offerta(dati, taglia)
        return None

    def nel_colore(self, gruppo, offerta):
        """Se la scheda non fa scegliere il colore, quello chiesto deve dirlo il titolo."""
        if not self.colore or _posto_colore(gruppo["dimensioni"]) is not None:
            return True
        return self.colore(offerta.titolo)

    async def verifica(self, asin):
        """L'offerta confermata, oppure None. In link resta la scheda da aprire a mano,
        o None se Amazon dichiara la taglia non disponibile."""
        self.link, aperte = asin, 0
        gruppo = _mappa(asin)
        if gruppo is None or _posto(gruppo["dimensioni"]) is None:
            dati = await _scheda(asin, self.prime, self.scadenza, self.sessione)
            gruppo, aperte = dati, 1
            if _posto(gruppo["dimensioni"]) is None:
                return self.unica(dati)
        scelte = self.scelte(gruppo, asin)
        dubbie = [codice for codice, _ in scelte]
        for codice, taglia in scelte:
            self.link = dubbie[0]
            if codice not in self.sessione.schede:
                if aperte >= PAGINE:
                    break
                aperte += 1
            dati = await _scheda(codice, self.prime, self.scadenza, self.sessione)
            # La pagina finale deve confermare da sola la variante scelta.
            if (
                dati["dimensioni"] != gruppo["dimensioni"]
                or dati["valori"].get(codice) != gruppo["valori"][codice]
            ):
                continue
            if dati.get("esaurita"):
                self.risolte.add(codice)
                dubbie.remove(codice)
                self.link = dubbie[0] if dubbie else None
                continue
            offerta = _offerta(dati, taglia)
            taglie, genere, scarpe = self.criteri
            if not offerta:
                continue
            if not any(
                confronta_taglie(t, taglia, offerta.titolo, genere, scarpe)[0] is True
                for t in taglie
            ):
                self.contrasti.add(codice)
                continue
            if self.nel_colore(gruppo, offerta):
                self.risolte.add(codice)
                return offerta
        return None


def _asin(item):
    link = re.search(r"/dp/([A-Z0-9]{10})$", str(item.url))
    return link and link[1]


async def alla_taglia(
    items,
    taglie,
    genere=None,
    scarpe=False,
    prime=None,
    colore=None,
    adatta=lambda item: True,
    sessione=None,
):
    """Offerte confermate nella taglia chiesta, articoli da verificare ed esito.
    items va ordinato dal più pertinente. Si ferma alla prima offerta che va bene
    secondo adatta: i limiti di pagine sono massimi, non obiettivi."""
    sessione = sessione or Sessione()
    righe = {codice: item for item in reversed(items) if (codice := _asin(item))}
    righe = dict(reversed(righe.items()))
    trovate, dubbie, status = {}, {}, {"schede_taglia": 0}
    scadenza = min(monotonic() + TEMPO, sessione.scadenza)
    ricerca = _Ricerca(taglie, genere, scarpe, prime, colore, scadenza, sessione)
    esaurite = 0
    ostacolo = _impedimento()
    if ostacolo:
        status["nota_taglia"] = ostacolo
    fermo = bool(ostacolo or sessione.fermo)
    if sessione.fermo and not ostacolo:
        status |= sessione.fermo
    basta = False
    for asin, item in righe.items():
        if fermo or basta or status["schede_taglia"] >= CANDIDATI:
            dubbie.setdefault(asin, item)
            continue
        try:
            offerta = await ricerca.verifica(asin)
        except Fermo as exc:
            if exc.causa == "scheda_assente":
                status["schede_taglia"] += 1
                continue
            fermo = True
            motivo = {"limite": str(exc), "causa": exc.causa}
            if exc.fase:
                motivo["fase"] = exc.fase
            status |= motivo | {"controllo_parziale": True}
            sessione.fermo = motivo
            dubbie.setdefault(ricerca.link, item)
            continue
        status["schede_taglia"] += 1
        if offerta:
            codice = _asin(offerta)
            dati = sessione.schede[codice]
            sessione.varianti[str(offerta.url)] = Variante(
                codice,
                offerta.taglia,
                tuple(dati["dimensioni"]),
                tuple(dati["valori"].get(codice, ())),
                genere,
                scarpe,
                offerta.condizione,
                colore,
            )
            trovate[str(offerta.url)] = offerta
            basta = adatta(offerta)
        elif ricerca.link:
            dubbie.setdefault(ricerca.link, item)
        else:
            esaurite += 1
    if esaurite and not ostacolo:
        status["nota_taglia"] = (
            f"Su Amazon la taglia chiesta non è disponibile per {esaurite} "
            + ("articolo controllato" if esaurite == 1 else "articoli controllati")
        )
    link = [
        (
            item,
            f"https://www.amazon.it/dp/{codice}",
            "titolo_in_contrasto"
            if codice in ricerca.contrasti
            else sessione.schede.get(codice, {}).get("motivo"),
        )
        for codice, item in dubbie.items()
        if codice not in ricerca.risolte and not ricerca.gia_risolto(codice)
    ]
    return [(o, True) for o in trovate.values()], link[:MOSTRATI], status
