"""Ricerche salvate: BuyWise ricontrolla da solo e segnala annunci nuovi o ribassati.

Gli strumenti MCP salvano e leggono. I controlli periodici li avvia il computer con
`python -m buywise.avvisi.avvisi`, vedi setup_avvisi.py. Tutto resta in un file SQLite locale.
"""

import asyncio
import json
import os
import re
import sqlite3
import sys
import time
from contextlib import closing
from datetime import UTC, datetime
from pathlib import Path
from typing import Annotated, Literal

import httpx
from pydantic import Field

from buywise.base import freno
from buywise.base.offers import Condition, Money
from buywise.base.schede import OFFERTE, breve
from buywise.ricerca.markets import VUOTA
from buywise.vestiti import capi
from buywise.vestiti.taglie import COMPATIBILE, SENZA_LUNGHEZZA

EVERY = 6 * 3600
# Secondi prima di riprovare un sito che non ha risposto, per esempio senza rete.
RETRY = 1800
# Durata della prenotazione di un controllo: se il processo si chiude, un altro riprova.
CLAIM = 900
DAY = 86400
KEEP = 60 * DAY
MAX_SEARCHES = 10
# Secondi tra una ricerca e l'altra, per non sommare le richieste.
GAP = 3
# In chat dopo questi secondi non parte un altro controllo: i restanti al giro dopo.
CHAT_TIME = 25
# Dopo un rifiuto il sito resta fermo per tutte le ricerche, sempre più a lungo.
PAUSES = (1, 2, 4, 7)
# Un prezzo conta come ribassato da questo punto in poi.
DROP = 0.95
# Amazon è escluso: nei risultati non dichiara la taglia.
Shop = Literal["vinted", "subito"]
Name = Annotated[str, Field(min_length=2, max_length=60)]

SCHEMA = """
CREATE TABLE IF NOT EXISTS ricerche (
    nome TEXT PRIMARY KEY COLLATE NOCASE, criteri TEXT NOT NULL,
    controllata REAL NOT NULL DEFAULT 0, esito TEXT NOT NULL DEFAULT '{}');
CREATE TABLE IF NOT EXISTS annunci (
    nome TEXT NOT NULL COLLATE NOCASE, url TEXT NOT NULL, minimo INTEGER NOT NULL,
    dati TEXT NOT NULL, trovato REAL NOT NULL, ultimo REAL NOT NULL,
    mostrato INTEGER NOT NULL DEFAULT 0, avvisato INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (nome, url));
CREATE TABLE IF NOT EXISTS pause (
    sito TEXT PRIMARY KEY, rifiuti INTEGER NOT NULL, fino REAL NOT NULL);
CREATE TABLE IF NOT EXISTS tentativi (
    nome TEXT NOT NULL COLLATE NOCASE, sito TEXT NOT NULL, prossimo REAL NOT NULL,
    PRIMARY KEY (nome, sito));
CREATE TABLE IF NOT EXISTS automatico (uno INTEGER PRIMARY KEY, ultimo REAL NOT NULL);
"""


def connect():
    folder = Path(os.getenv("BUYWISE_DATA_DIR") or Path.home() / ".buywise")
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    path = folder / "ricerche.sqlite"
    if not path.exists():
        path.touch(mode=0o600)
        if freno.in_docker():
            # Con il carrello il container cambia utente: il volume è solo di BuyWise.
            path.chmod(0o666)
    db = sqlite3.connect(path, timeout=15)
    db.row_factory = sqlite3.Row
    db.executescript(SCHEMA)
    return db


def _when(moment):
    return datetime.fromtimestamp(moment, UTC).isoformat(timespec="minutes")


def _paused(db, now):
    rows = db.execute("SELECT sito, fino FROM pause WHERE fino > ?", (now,))
    return {row["sito"]: row["fino"] for row in rows}


def _refused(site, now):
    """Ferma un sito che ha rifiutato, sempre più a lungo."""
    with closing(connect()) as db, db:
        row = db.execute("SELECT rifiuti FROM pause WHERE sito = ?", (site,)).fetchone()
        count = (row or [0])[0] + 1
        until = now + PAUSES[min(count, len(PAUSES)) - 1] * DAY
        db.execute("REPLACE INTO pause VALUES (?, ?, ?)", (site, count, until))


def _relevant(item, queries, color):
    """Un avviso deve nominare tutte le parole di una ricerca e non un altro colore."""
    title = re.sub(r"\bsenza\s+\w+", " ", item.titolo, flags=re.IGNORECASE)
    title = f"{title} {item.marca or ''}"
    wanted = set(capi._color_ids(color)) if color else set()
    named = capi._title_colors(item.titolo)
    return not capi._missing_words(queries, title) and not (
        wanted and named and not named & wanted
    )


def _next(status, now):
    """Quando riprovare un sito. Un risultato vuoto è una risposta, un guasto no."""
    failed = "limite" in status and not status.get("letti")
    if failed and status["limite"] != VUOTA and not status.get("rifiutato"):
        return False, now + RETRY
    return not status.get("rifiutato"), now + EVERY


def _status(db, row, now):
    """Ultimo esito di ogni sito, con le pause valide adesso."""
    report = json.loads(row["esito"])
    for site, until in _paused(db, now).items():
        if site in json.loads(row["criteri"])["siti"]:
            report.setdefault(site, {})["in_pausa_fino_a"] = _when(until)
    return report


async def _check(name, criteria, sites, initial=False):
    """Interroga questi siti una volta e registra annunci nuovi e ribassi.
    initial: la ricerca nasce adesso, quindi ciò che c'è già non va notificato."""
    now = time.time()
    size = criteria["taglia"]
    genre = criteria["genere"]
    filters = (
        criteria["colore"],
        criteria["materiale"],
        None if genre == "indifferente" else genre,
        criteria["tipo"],
        criteria["budget"],
        criteria["condizione"],
    )
    refused = set()

    def refuse(site):
        # Si salva subito: se il controllo si interrompe la pausa resta.
        if site not in refused:
            refused.add(site)
            _refused(site, now)

    async with httpx.AsyncClient(timeout=12) as client:
        report, found = await capi.search(
            client,
            criteria["ricerche"],
            sites,
            None if size.casefold() == "qualsiasi" else size,
            filters,
            criteria["evita"],
            recent=True,
            su_rifiuto=refuse,
        )
    with closing(connect()) as db, db:
        for site, status in report.items():
            if status.get("letti") and site not in refused:
                db.execute("DELETE FROM pause WHERE sito = ?", (site,))
        row = db.execute("SELECT * FROM ricerche WHERE nome = ?", (name,)).fetchone()
        if not row or json.loads(row["criteri"]) != criteria:
            return  # Eliminata o sostituita durante il controllo.
        for site, items in found.items():
            unsized = 0
            for item, fit in items:
                if not _relevant(item, criteria["ricerche"], criteria["colore"]):
                    continue
                note = ""
                if not fit:
                    note = capi._size_check(size, item, filters[2], filters[3])[1]
                    if note not in (COMPATIBILE, SENZA_LUNGHEZZA):
                        unsized += 1
                        continue
                _store(db, name, site, item, fit, note, criteria, now)
            if unsized:
                report[site]["taglia_ignota_o_dubbia"] = unsized
        if initial:
            db.execute("UPDATE annunci SET avvisato = 1 WHERE nome = ?", (name,))
        answered = False
        for site, status in report.items():
            good, moment = _next(status, now)
            answered |= good
            db.execute("REPLACE INTO tentativi VALUES (?, ?, ?)", (name, site, moment))
        # controllata è l'ultima volta che un sito ha risposto, non l'ultimo tentativo.
        db.execute(
            "UPDATE ricerche SET controllata = ?, esito = ? WHERE nome = ?",
            (
                now if answered else row["controllata"],
                json.dumps(json.loads(row["esito"]) | report),
                name,
            ),
        )
        db.execute("DELETE FROM annunci WHERE ultimo < ?", (now - KEEP,))


def _store(db, name, site, item, fit, note, criteria, now):
    condition, material = criteria["condizione"], criteria["materiale"]
    data = capi._row(0, site, item, fit, condition, material, note)
    # Le date di arrivo valgono solo nel momento della ricerca.
    data = {k: v for k, v in data.items() if k != "n" and not k.startswith("arrivo")}
    key = (name, data["url"])
    old = db.execute(
        "SELECT minimo, dati FROM annunci WHERE nome = ? AND url = ?", key
    ).fetchone()
    if old and item.minimo > old["minimo"] * DROP:
        # Il prezzo di riferimento resta il più basso già segnalato.
        db.execute(
            "UPDATE annunci SET ultimo = ? WHERE nome = ? AND url = ?", (now, *key)
        )
        return
    if old:
        data["prezzo_prima"] = old["minimo"]
    db.execute(
        "REPLACE INTO annunci (nome, url, minimo, dati, trovato, ultimo)"
        " VALUES (?, ?, ?, ?, ?, ?)",
        (*key, item.minimo, json.dumps(data), now, now),
    )


def _claim(name, sites, now):
    """I siti da controllare adesso, prenotati per un solo processo anche se Claude e
    Codex controllano insieme. Quelli in pausa aspettano."""
    with closing(connect()) as db, db:
        db.execute("BEGIN IMMEDIATE")
        paused = _paused(db, now)
        rows = db.execute(
            "SELECT sito, prossimo FROM tentativi WHERE nome = ?", (name,)
        )
        planned = {row["sito"]: row["prossimo"] for row in rows}
        due = [s for s in sites if s not in paused and planned.get(s, 0) <= now]
        db.executemany(
            "REPLACE INTO tentativi VALUES (?, ?, ?)",
            [(name, site, now + CLAIM) for site in due],
        )
        return due


async def check_due(limit=None):
    """Controlla le ricerche scadute, una alla volta. Dopo limit secondi non ne comincia
    altre: restano scadute per il giro successivo."""
    with closing(connect()) as db:
        rows = db.execute("SELECT nome, criteri FROM ricerche").fetchall()
    started, first = time.monotonic(), True
    for row in rows:
        if limit is not None and time.monotonic() - started >= limit:
            break
        criteria = json.loads(row["criteri"])
        due = _claim(row["nome"], criteria["siti"], time.time())
        if not due:
            continue
        if not first:
            await asyncio.sleep(GAP)
        first = False
        await _check(row["nome"], criteria, due)


def _unseen(db, name, column, limit=-1):
    """Annunci non ancora segnati in column, dal meno caro."""
    return db.execute(
        f"SELECT url, minimo, dati FROM annunci WHERE nome = ? AND {column} = 0"
        " ORDER BY minimo LIMIT ?",
        (name, limit),
    ).fetchall()


def _show(db, name, limit):
    """Annunci da mostrare in chat. Solo questi contano come mostrati e avvisati."""
    rows = _unseen(db, name, "mostrato", limit)
    db.executemany(
        "UPDATE annunci SET mostrato = 1, avvisato = 1 WHERE nome = ? AND url = ?",
        [(name, row["url"]) for row in rows],
    )
    return [breve(json.loads(row["dati"])) for row in rows]


async def salva_ricerca(
    nome: Name,
    ricerche: Annotated[list[str], Field(min_length=1, max_length=3)],
    genere: capi.Genre,
    taglia: Annotated[str, Field(min_length=1, max_length=40)],
    budget: Money | None = None,
    colore: Annotated[str, Field(max_length=40)] | None = None,
    materiale: Annotated[str, Field(max_length=40)] | None = None,
    tipo: capi.Kind = "vestiti",
    condizione: Condition | None = None,
    evita: Annotated[list[capi.Wish], Field(max_length=4)] | None = None,
    siti: Annotated[list[Shop], Field(min_length=1)] | None = None,
    sostituisci: bool = False,
) -> dict[str, object]:
    """Tiene d'occhio un capo e avvisa quando esce un annuncio adatto o cala il prezzo.
    Usala solo se l'utente chiede di essere avvisato. Prima servono uomo o donna, taglia e
    prezzo massimo: chiedi ciò che manca in un solo messaggio. genere=indifferente e
    taglia=qualsiasi solo se lo dice l'utente. Budget in centesimi.
    ricerche: da 1 a 3 modi diversi in cui un venditore chiamerebbe il capo, brevi e in
    italiano (es. "giacca di jeans", "giubbotto jeans"). Per avvisare, il titolo deve
    contenere tutte le parole di almeno uno. Colore, materiale e taglia vanno nei loro campi.
    Cerca su Vinted e Subito, non su Amazon.
    Un nome già usato viene rifiutato. sostituisci=true cancella quella ricerca e i suoi
    annunci: solo se l'utente vuole cambiarla. Restituisce gli annunci adatti di adesso:
    mostrali, di' che ricerche_salvate dà gli altri se adatti_adesso è più alto e spiega che gli avvisi riguarderanno solo quelli nuovi o ribassati.
    Se controllo_automatico è false spiega come attivarlo, vedi README."""
    queries = [q.strip() for q in ricerche]
    if any(not re.search(r"\w{3}", q) or len(q) > 100 for q in queries):
        raise ValueError("Ogni ricerca deve avere 3-100 caratteri")
    nome = nome.strip()
    if len(nome) < 2:
        raise ValueError("Serve un nome per la ricerca")
    sites = siti or ["vinted", "subito"]
    criteria = {
        "ricerche": queries,
        "genere": genere,
        "taglia": taglia.strip(),
        "budget": budget,
        "colore": colore,
        "materiale": materiale,
        "tipo": tipo,
        "condizione": condizione,
        "evita": evita or [],
        "siti": list(dict.fromkeys(sites)),
    }
    with closing(connect()) as db, db:
        db.execute("BEGIN IMMEDIATE")
        others = db.execute(
            "SELECT COUNT(*) FROM ricerche WHERE nome <> ?", (nome,)
        ).fetchone()[0]
        if others >= MAX_SEARCHES:
            raise ValueError(f"Massimo {MAX_SEARCHES} ricerche: eliminane una")
        old = db.execute("SELECT nome FROM ricerche WHERE nome = ?", (nome,)).fetchone()
        if old and not sostituisci:
            raise ValueError(
                f"Esiste già la ricerca «{old['nome']}». Usa un altro nome, oppure "
                "sostituisci=true se l'utente vuole cambiarla"
            )
        for table in ("annunci", "tentativi"):
            db.execute(f"DELETE FROM {table} WHERE nome = ?", (nome,))
        db.execute(
            "REPLACE INTO ricerche (nome, criteri) VALUES (?, ?)",
            (nome, json.dumps(criteria)),
        )
    if due := _claim(nome, criteria["siti"], time.time()):
        await _check(nome, criteria, due, initial=True)
    with closing(connect()) as db, db:
        row = db.execute("SELECT * FROM ricerche WHERE nome = ?", (nome,)).fetchone()
        if not row:
            raise ValueError("La ricerca è stata eliminata durante il controllo")
        report = _status(db, row, time.time())
        total = db.execute(
            "SELECT COUNT(*) FROM annunci WHERE nome = ?", (nome,)
        ).fetchone()[0]
        offers = _show(db, nome, 8)
        automatic = _automatic(db)
    return {
        "salvata": nome,
        "ogni_ore": EVERY // 3600,
        "controllo_automatico": automatic,
        "siti": report,
        "adatti_adesso": total,
        "offerte": offers,
        "come_mostrare": OFFERTE,
    }


def _automatic(db):
    """Vero se il computer ha avviato il controllo periodico nelle ultime 24 ore."""
    row = db.execute("SELECT ultimo FROM automatico").fetchone()
    return bool(row and row["ultimo"] > time.time() - DAY)


async def ricerche_salvate() -> dict[str, object]:
    """Elenca le ricerche salvate e le novità trovate. Usala quando l'utente chiede cosa c'è
    di nuovo, riceve un avviso o vuole modificare una ricerca. nuove sono gli annunci mai
    mostrati, già_mostrate quelli degli ultimi 14 giorni. prezzo_prima indica un ribasso.
    Con taglia da verificare combacia solo secondo la conversione: dillo e valutala.
    Prima di consigliarne uno controllalo con foto_annuncio: può essere già venduto.
    totale_nuove può essere più alto: le altre arrivano alla chiamata successiva.
    Se un sito è in pausa ha rifiutato la richiesta: dillo e non insistere. Se ha un limite non
    ha risposto e BuyWise riprova da solo."""
    await check_due(CHAT_TIME)
    output = []
    with closing(connect()) as db, db:
        now = time.time()
        for row in db.execute("SELECT * FROM ricerche ORDER BY nome").fetchall():
            name = row["nome"]
            recent = db.execute(
                "SELECT dati FROM annunci WHERE nome = ? AND mostrato = 1"
                " AND trovato > ? ORDER BY trovato DESC, minimo LIMIT 5",
                (name, now - 14 * DAY),
            ).fetchall()
            waiting = db.execute(
                "SELECT COUNT(*) FROM annunci WHERE nome = ? AND mostrato = 0", (name,)
            ).fetchone()[0]
            criteria = json.loads(row["criteri"])
            output.append(
                {
                    "nome": name,
                    "criteri": {k: v for k, v in criteria.items() if v},
                    "ultimo_controllo": _when(row["controllata"])
                    if row["controllata"]
                    else "non ancora riuscito",
                    "siti": _status(db, row, now),
                    "totale_nuove": waiting,
                    "nuove": _show(db, name, 10),
                    "già_mostrate": [breve(json.loads(r["dati"])) for r in recent],
                }
            )
        automatic = _automatic(db)
    return {
        "controllo_automatico": automatic,
        "ricerche": output,
        "come_mostrare": OFFERTE,
    }


def elimina_ricerca(nome: Name) -> dict[str, object]:
    """Smette di tenere d'occhio una ricerca salvata e cancella i suoi annunci.
    Solo su richiesta dell'utente, con il nome indicato da ricerche_salvate."""
    with closing(connect()) as db, db:
        gone = db.execute("DELETE FROM ricerche WHERE nome = ?", (nome.strip(),))
        for table in ("annunci", "tentativi"):
            db.execute(f"DELETE FROM {table} WHERE nome = ?", (nome.strip(),))
        if not gone.rowcount:
            raise ValueError("Nessuna ricerca con questo nome")
    return {"eliminata": nome.strip()}


async def periodic():
    """Controllo avviato dal computer. Restituisce un riassunto per ogni ricerca con novità.
    Non le segna: lo fa conferma, dopo che la notifica è partita davvero."""
    with closing(connect()) as db, db:
        db.execute("REPLACE INTO automatico VALUES (1, ?)", (time.time(),))
    await check_due()
    news = []
    with closing(connect()) as db:
        for row in db.execute("SELECT nome FROM ricerche ORDER BY nome").fetchall():
            offers = _unseen(db, row["nome"], "avvisato")
            if offers:
                news.append(
                    {
                        "nome": row["nome"],
                        "annunci": len(offers),
                        "minimo": offers[0]["minimo"],
                        "valuta": json.loads(offers[0]["dati"])["valuta"],
                        "avvisati": [[o["url"], o["minimo"]] for o in offers],
                    }
                )
    return news


def conferma(news):
    """Segna gli annunci notificati. Un prezzo sceso nel frattempo resta da avvisare."""
    with closing(connect()) as db, db:
        db.executemany(
            "UPDATE annunci SET avvisato = 1 WHERE nome = ? AND url = ? AND minimo = ?",
            [(row["nome"], *offer) for row in news for offer in row["avvisati"]],
        )


if __name__ == "__main__":
    if sys.argv[1:] == ["--conferma"]:
        conferma(json.load(sys.stdin))
    else:
        print(json.dumps(asyncio.run(periodic())))
