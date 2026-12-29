"""Che cosa vede l'utente: campi essenziali di ogni offerta e forma delle risposte.

Per cambiare i dati mostrati o l'impaginazione basta modificare questo file.
"""

import re
from datetime import date
from html import unescape

MESI = [
    "gen",
    "feb",
    "mar",
    "apr",
    "mag",
    "giu",
    "lug",
    "ago",
    "set",
    "ott",
    "nov",
    "dic",
]

# Una scheda per opzione, con le stesse righe: resta leggibile e allineata anche con dieci.
OFFERTE = """Mostra le 3 opzioni migliori, di più se l'utente le chiede, dalla più adatta. Una scheda
per opzione, tutte con le stesse righe, nello stesso ordine e con gli stessi spazi:

## 1. Nome breve
### prezzo · sito

- **Taglia:** 🟡 L, da verificare
- **Colore:** ...
- **Materiale:** ...
- **Condizione:** ...
- **Spedizione:** ...
- **Arrivo:** ...
- **Venditore:** 🟢 4,9 su 5, 36 recensioni

> Una frase: perché sì e il difetto o dubbio più importante.

**[Apri l'annuncio](url)**

---

Dopo l'ultima scheda:

## Il mio consiglio
**La N**, motivo in una frase, che risponda a stile_richiesto se c'è. Riporta nota_budget se c'è.

Il prezzo è quello della ricerca, salvo che la scheda ne mostri uno nuovo. Dato mancante: «non
dichiarato», senza togliere la riga. Se non è un capo togli Taglia, Colore e Materiale da tutte.
Venditore: copia «venditore» di verifica o foto_annuncio, o «recensioni» di scheda_amazon
scrivendo che riguardano il prodotto. Se non l'hai letto scrivi «non controllato». Sotto la
frase riporta ogni voce di «rischi» come «**Attenzione:** ...». Un annuncio con «scarta» non
va mostrato.
Taglia: 🟢 se valuta_taglia dice probabile, 🟡 da verificare, 🔴 improbabile. Nessun'altra emoji.
Su Amazon prezzo, arrivo e venditore sono già quelli della taglia indicata. Non proporre mai il
prezzo di un'altra taglia. Riporta nota_taglia se c'è.
Mostra amazon_fuori_budget a parte, con prezzo, taglia e link. Escludilo da consigli e totali.
Se c'è amazon_da_verificare aggiungi dopo le schede «### Su Amazon, da verificare», con un elenco
di [titolo](url) e il testo di «prezzo» con l’eventuale avviso sulla taglia. Non dire quanto costano, quando arrivano o se sono
disponibili, non confrontarli e non proporre di aggiungerli al carrello prima di averli letti.
Se nelle foto si legge un'etichetta con una taglia diversa da quella dichiarata scrivi 🔴 e quale.
Solo se l'utente chiede di confrontare usa una sola tabella, con queste righe e al massimo 3
opzioni in colonna."""

OUTFIT = """Mostra UN outfit, il migliore dopo aver guardato le foto, con una scheda per pezzo.
Tutte con le stesse righe, nello stesso ordine e con gli stessi spazi:

## 1. Pezzo: nome breve
### prezzo · sito

- **Taglia:** 🟡 L, da verificare
- **Colore:** ...
- **Materiale:** ...
- **Condizione:** ...
- **Spedizione:** ...
- **Arrivo:** ...
- **Venditore:** 🟢 4,9 su 5, 36 recensioni

> Una frase: perché sta bene con il capo dell'utente e con stile_richiesto, e il dubbio principale.

**[Apri l'annuncio](url)**

---

Dopo l'ultima scheda:

## Totale: totale su budget
Una riga con quanto resta, o rispetto_alla_cifra se l'utente ha detto «circa» o «almeno», e
nota_budget se c'è. Se costi_non_dichiarati_per non è vuoto di' per quali pezzi manca la
spedizione e che va pagata con ciò che resta. Se c'è, aggiungi completo_entro.

## Il mio consiglio
Una frase su come indossarlo, poi chiedi quale pezzo cambiare, se uno non convince.

Copia i conti da proposte o da totale_outfit. Dato mancante: «non dichiarato», senza togliere la
riga. Venditore: copialo da foto_annuncio, o scrivi «non controllato», e riporta ogni voce di
«rischi» come «**Attenzione:** ...». Numera i pezzi 1, 2, 3 nella risposta, non con i numeri delle foto. Taglia: 🟢 se
valuta_taglia dice probabile, 🟡 da verificare, 🔴 improbabile o etichetta
diversa nelle foto. Nessun'altra emoji. Su Amazon prezzo, arrivo e venditore sono già quelli
della taglia indicata: non proporre mai il prezzo di un'altra taglia. Riporta nota_taglia se
c'è. Mostra amazon_fuori_budget separatamente sotto il pezzo, fuori da totali e proposte.
amazon_da_verificare: riporta l’eventuale avviso sulla taglia ed elenca [titolo](url) con il testo di «prezzo» sotto il pezzo, fuori da
totali e proposte, senza prezzi o disponibilità. Se non ci sono
proposte di' quanto serve almeno, quale pezzo manca o nota_proposte, e proponi una sola modifica. Altri outfit
solo se l'utente li chiede."""

PREZZO = """Aggiungi a ogni scheda valutata, subito dopo la condizione, la riga
- **Valutazione prezzo:** testo di valutazione, copiato com'è, pallino compreso.
In «Il mio consiglio» aggiungi una riga: **Nuovo o usato:** la scelta e il motivo in una frase, con
il risparmio in euro. Se citi il nuovo metti il link negozio_url, dopo aver controllato che
negozio_titolo sia lo stesso modello. Se non lo è non usare quel confronto.
Adatta la scelta al prodotto. Preferisci il nuovo se contano igiene, sicurezza o una batteria
consumata, per esempio caschi, seggiolini, auricolari. L'usato va bene per ciò che si controlla dalle
foto e si consuma poco. «dipende» si decide così. Di' in poche parole che cosa perdi con
l'usato: un privato non dà garanzia legale né diritto di recesso, un negozio dà 2 anni e 14 giorni.
Se scelta è «da verificare» non consigliare l'acquisto prima dei controlli sul venditore.
Se il confronto è indicativo o non valutabile dillo. I prezzi sono quelli chiesti dai venditori,
senza spedizione, non quelli di vendita."""

LISTA = """Mostra la lista in UNA sola tabella Markdown, una riga per articolo:

| Articolo | A cosa serve | Prezzo | Arrivo |
| :--- | :--- | ---: | :--- |
| [Nome breve](url) | poche parole | | |

Ultima riga: **Totale** con la spedizione. Se c'è spedizione_minima_per scrivi «da», se c'è
spedizione_ignota_per di' per quali articoli manca. Se c'è arrivo_ignoto_per non dire quando
arriva tutto. Sotto scrivi chi vende, se non è Amazon, poi chiedi
se aggiungere tutto al carrello. Niente emoji, codici o frasi di contorno."""

GUIDA = """Di' che cosa è nel carrello e che l'acquisto lo conclude l'utente. Se gli articoli
servono a un lavoro aggiungi «### Come si usa»: da 3 a 5 passi numerati, una frase ciascuno,
solo ciò che evita errori o danni, con il motivo. Metti l'avvertenza prima del passo rischioso.
Scrivi solo ciò di cui sei sicuro. Per denti, pelle, farmaci e salute di' quando sentire prima
un professionista."""


def euro(cents, currency="EUR"):
    text = f"{cents / 100:,.2f}".translate(str.maketrans(",.", ".,"))
    return f"{text} {'€' if currency == 'EUR' else currency}"


def taglia_fuori_budget(item):
    """Il limite può essere superato anche per il solo costo minimo di spedizione."""
    riga = {
        "titolo": item.titolo,
        "url": str(item.url),
        "taglia": item.taglia,
        "prezzo": euro(item.prezzo, item.valuta),
    }
    if item.minimo > item.prezzo:
        riga["minimo"] = euro(item.minimo, item.valuta)
    return riga


def taglia_da_verificare(titolo, url, taglia, misura=None, motivo=None):
    """Un articolo Amazon di cui non si conosce il prezzo nella taglia chiesta. Solo il
    link: prezzo, arrivo e disponibilità della ricerca sono di un'altra taglia."""
    sizes = re.sub(r"^EUR?\s+", "", taglia.strip(), flags=re.IGNORECASE)
    several = re.search(r"\s/\s|,\s|\so(?:ppure)?\s", sizes)
    if several:
        name = f"delle taglie {sizes}"
    elif re.fullmatch(r"[\d.,/ ]+", sizes):
        name = f"del {sizes}"
    else:
        name = f"della taglia {sizes}"
    riga = {"titolo": titolo, "url": url, "prezzo": f"Prezzo {name} da verificare"}
    if misura == "multiple":
        riga["avviso"] = "Il titolo dell’annuncio indica più taglie."
    elif misura == "diversa":
        riga["avviso"] = "Il titolo dell’annuncio indica un’altra taglia."
    if motivo:
        riga["motivo"] = motivo
    return riga


def _giorno(value):
    day = date.fromisoformat(value) if isinstance(value, str) else value
    return f"{day.day} {MESI[day.month - 1]}"


def data_breve(value):
    return _giorno(value)


def _costi(row):
    """Prezzo e spedizione. Inclusa vuol dire che è già sommata al prezzo."""

    def money(cents):
        return euro(cents, row.get("valuta") or "EUR")

    details = row.get("dettagli") or ""
    fee = row.get("commissioni")
    base = row["prezzo"] + (fee or 0)
    if row.get("solo_ritiro"):
        place = details.find("solo ritiro a mano")
        return money(base), details[place:] if place >= 0 else "solo ritiro a mano"
    known, guess, start = (
        row.get(key) for key in ("spedizione", "spedizione_stimata", "spedizione_da")
    )
    prefix, cost, note = "", 0, "non dichiarata"
    if known == 0:
        prime = " con Prime" if "Prime" in (row.get("spedizione_nota") or "") else ""
        note = f"gratis{prime}"
    elif known is not None:
        cost, note = known, f"{money(known)}, inclusa"
    elif guess == 0:
        prime = (
            " con Prime" if "con Prime" in (row.get("spedizione_nota") or "") else ""
        )
        note = f"gratis{prime} (stima)"
    elif guess is not None:
        prefix, cost = "circa ", guess
        note = f"{money(guess)} (stima), inclusa"
    elif start == 0:
        prefix, note = "da ", "da 0,00 €"
    elif start is not None:
        prefix, cost, note = "da ", start, f"da {money(start)}, inclusa"
    missing = " + commissioni non dichiarate" if fee is None else ""
    return f"{prefix}{money(base + cost)}{missing}", note


def _arrivo(row):
    first, last = row.get("arrivo_min"), row.get("arrivo_max")
    if row.get("solo_ritiro"):
        return None
    if not last:
        return "non dichiarato"
    if first in (None, last):
        text = _giorno(last)
    else:
        text = f"{_giorno(first)} – {_giorno(last)}"
    if row.get("arrivo_fonte") == "stimato":
        text += " (stima)"
    if row.get("arrivo_rapido"):
        text += f", rapida dal {_giorno(row['arrivo_rapido'])}"
    return text


def _stato(row):
    """La condizione, con le parole del venditore quando aggiungono qualcosa."""
    state = row.get("condizione") or ""
    parts = [
        p.strip()
        for p in (row.get("dettagli") or "").split(",")
        if p.strip() and not p.strip().startswith("taglia:")
    ]
    if parts and parts[0].casefold().startswith(state):
        state = parts.pop(0)
    if row.get("solo_ritiro"):
        parts = [p for p in parts if "ritiro a mano" not in p]
    return ", ".join([state, *parts] if state else parts).capitalize()


def breve(row):
    """Riduce un'offerta ai dati utili per scegliere. Accetta i dati di Offer già in JSON."""
    checks = [c for c in row.get("da_verificare", []) if c != "spedizione"]
    size = row.get("taglia")
    if "taglia" in checks:
        checks.remove("taglia")
        note = row.get("taglia_nota") or ""
        size = (
            f"{size}, da verificare" + (f": {note}" if note else "")
            if size
            else "non dichiarata"
        )
    brand = row.get("marca")
    # Con una tariffa stimata la nota spiega la condizione, altrimenti è già nel costo.
    note = row.get("spedizione_nota") if row.get("spedizione") is None else None
    if row.get("spedizione_stimata") == 0 and (note or "").startswith(
        "Gratis con Prime"
    ):
        note = None  # Lo dice già la riga della spedizione.
    before = row.get("prezzo_prima")
    cost, shipping = _costi(row)
    data = {
        "n": row.get("n"),
        "sito": row.get("sito"),
        "titolo": row["titolo"],
        "url": row["url"],
        "prezzo": cost,
        "prezzo_prima": before and euro(before, row.get("valuta") or "EUR"),
        "spedizione": shipping,
        "marca": brand
        if brand
        and brand != "Altro"
        and brand.casefold() not in row["titolo"].casefold()
        else None,
        "taglia": size,
        "condizione": _stato(row),
        "venditore": row.get("venditore"),
        "arrivo": _arrivo(row),
        "nota": note,
        "da_verificare": checks,
        "disponibile": False if row.get("disponibile") is False else None,
    }
    return {k: v for k, v in data.items() if v not in (None, "", [])}


def dettaglio(data):
    """Scheda di un annuncio riletto adesso, con la descrizione del venditore."""
    offer = data["offerta"]
    text = offer.get("dettagli") or ""
    row = breve({**offer, "dettagli": ""})
    if offer.get("commissioni") is None:
        # La scheda Subito non riporta la commissione, che invece c'è nella ricerca.
        row["prezzo"] = f"{euro(offer['prezzo'])}, solo l'articolo"
        row["spedizione"] = row["spedizione"].removesuffix(", inclusa")
    options = [
        f"{o['modo']} da {euro(o['costo_da'])}, "
        f"{o['giorni_lavorativi'][0]}-{o['giorni_lavorativi'][1]} giorni lavorativi"
        for o in data.get("consegna") or []
    ]
    extra = {"descrizione": unescape(text), "consegna": options}
    extra |= data.get("rischi") or {}
    return {
        **row,
        **data["dichiarato"],
        **{k: v for k, v in extra.items() if v},
    }


def scheda_blocco(evento):
    try:
        return _scheda_blocco(evento)
    except (KeyError, ValueError, TypeError, OverflowError, OSError):
        return {"interpretazione": "Dettagli del blocco non disponibili."}


def _scheda_blocco(evento):
    """Solo indizi osservati. La causa interna di Amazon non è visibile."""
    from datetime import datetime
    from math import ceil

    def orario(t):
        return datetime.fromtimestamp(t).astimezone().isoformat(timespec="seconds")

    codice = evento.get("http")
    segnali = evento["segnali"]
    if "modulo_captcha" in segnali or "destinazione_captcha" in segnali:
        motivo = "Rilevati riferimenti a un CAPTCHA."
    elif "controllo_robot" in segnali:
        motivo = "La pagina menziona un controllo anti-robot."
    elif codice == 429 or "troppe_richieste" in segnali:
        motivo = "Il sito segnala troppe richieste. La soglia è ignota."
    elif evento["causa"] == "accesso":
        motivo = "Amazon ha richiesto l’accesso."
    elif evento["causa"] == "interrotta":
        motivo = "Richiesta interrotta. Non è confermato un rifiuto."
    elif codice == 503:
        motivo = "HTTP 503. Motivo sconosciuto. Non conferma né un blocco anti-robot né un disservizio generale."
    elif codice == 403 or "accesso_negato" in segnali:
        motivo = "Accesso negato. Il motivo resta sconosciuto."
    else:
        motivo = "Possibile verifica. Motivo non determinato."
    attesa = evento.get("retry_after_s")
    fine = evento["fine_fermo"]
    scheda = {
        "quando": orario(evento["ora"]),
        "operazione": evento["operazione"],
        "http": codice,
        "durata_ms": evento["durata_ms"],
        "aperture_buywise_60s_inclusa_questa": evento["aperture_60s"],
        "corpo": evento["corpo"],
        "segnali": segnali,
        "interpretazione": motivo,
        "fine_fermo_locale": orario(ceil(fine)),
        "non_riprovare_prima_di": orario(
            ceil(max(fine, evento["ora"] + (attesa or 0)))
        ),
    }
    if evento.get("canale") in ("Chrome pubblico", "Chrome account", "HTTPX"):
        scheda["canale"] = evento["canale"]
    if attesa is not None:
        scheda["retry_after_s"] = attesa
    if evento.get("registro_non_salvato"):
        scheda["avviso"] = "Registro locale non aggiornato"
    return scheda


def riepilogo_siti(esiti):
    """Riassume anche le ricerche parziali e i tentativi saltati per il fermo."""
    problemi = [
        s
        for sito, s in esiti
        if sito == "amazon" and (s.get("causa") or s.get("avviso"))
    ]
    if not problemi:
        return {}
    problema = next((s for s in problemi if s.get("log_amazon")), problemi[0])
    siti = {}
    for sito, stato in esiti:
        if stato.get("avviso") and not stato.get("causa"):
            esito = stato["avviso"]
            if "minuti_fa" in stato:
                esito += " (risultati in memoria)"
        elif "minuti_fa" in stato:
            esito = "risultati in memoria"
        elif stato.get("fermo_attivo"):
            esito = "fermo locale, nessuna nuova richiesta"
        elif stato.get("log_amazon"):
            esito = stato["log_amazon"]["interpretazione"]
        elif stato.get("causa"):
            esito = stato["limite"]
        elif 200 <= stato.get("http", 0) < 300:
            esito = "ha risposto"
        else:
            esito = stato.get("limite", "esito sconosciuto")
        voci = siti.setdefault(sito, [])
        if esito not in voci:
            voci.append(esito)
    dati = {
        "siti": siti,
        "come_mostrare": (
            "Riassumi quali siti hanno risposto, quali risultati sono in memoria e i problemi. "
            "Se presente, mostra il log Amazon con orario, HTTP, indizi, incertezze e prima "
            "riprova. Durante il fermo indica che il log riguarda la richiesta precedente. "
            "Un 503 da solo non prova un CAPTCHA."
        ),
    }
    if "log_amazon" in problema:
        dati["log_amazon"] = problema["log_amazon"]
    elif problema.get("causa") in ("interrotta", "verifica", "accesso"):
        dati["nota"] = (
            "Dettagli non ricevuti. Consulta blocchi_amazon nello stesso ambiente e controlla l’orario."
        )
    link = problema.get("ricerca", "")
    if link.startswith("https://www.amazon.it/s?") and problema.get("causa") in (
        "lettura",
        "rete",
        "chrome",
        "reindirizzamento",
        "timeout",
    ):
        dati["ricerca_manuale"] = link
        dati["come_mostrare"] += " Offri il link manuale senza aprirlo."
    return {"riepilogo_ricerca": dati}
