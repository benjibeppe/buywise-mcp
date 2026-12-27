"""Costo di spedizione e finestra di arrivo, dichiarati dal sito oppure stimati.

Ogni stima è marcata: non entra nel totale e non soddisfa una scadenza.
"""

import re
from datetime import date, timedelta

from buywise.base.offers import oggi

# Amazon.it senza Prime, tariffe lette il 27/12/2026 su guide aggiornate a novembre 2026.
AMAZON_SOGLIA = 3500
AMAZON_STANDARD = 399

# Giorni lavorativi dal pagamento. Il primo valore suppone che chi vende spedisca subito,
# il secondo usa tutto il tempo concesso più la consegna più lenta.
# Vinted: 5 per spedire, da 2 a 5 di viaggio in Italia e da 4 a 8 dall'estero.
# Subito: 6 per spedire, da 2 a 6 di viaggio secondo le schede.
STIME = {"vinted": (2, 13), "subito": (2, 12)}
SUBITO_PREPARAZIONE = 6

FESTIVI = {
    (1, 1),
    (1, 6),
    (4, 25),
    (5, 1),
    (6, 2),
    (8, 15),
    (10, 4),
    (11, 1),
    (12, 8),
    (12, 25),
    (12, 26),
}
MESI = {
    name: number
    for number, names in enumerate(
        (
            "gen jan",
            "feb",
            "mar",
            "apr",
            "mag may",
            "giu jun",
            "lug jul",
            "ago aug",
            "set sep",
            "ott oct",
            "nov",
            "dic dec",
        ),
        1,
    )
    for name in names.split()
}
_MONTH = (
    r"(?:gen(?:naio)?|jan(?:uary)?|feb(?:braio|ruary)?|mar(?:zo|ch)?|apr(?:ile|il)?"
    r"|mag(?:gio)?|may|giu(?:gno)?|june?|lug(?:lio)?|july?|ago(?:sto)?|aug(?:ust)?"
    r"|set(?:t(?:embre)?)?|sept?(?:ember)?|ott(?:obre)?|oct(?:ober)?|nov(?:embre|ember)?"
    r"|dic(?:embre)?|dec(?:ember)?)\b\.?"
)
_WEEKDAY = (
    r"(?:(?:lun|mar|mer|gio|ven|sab|dom|mon|tue|wed|thu|fri|sat|sun)[a-zì]*\.?,?\s+)?"
)
_DAY = r"(?:[12]\d|3[01]|0?[1-9])"
_DATE = rf"{_DAY}\s+{_MONTH}(?:\s+20\d\d)?"
_WHEN = re.compile(
    rf"\b(?:(?P<vicino>oggi|domani|today|tomorrow)\b"
    rf"|(?P<da>{_DAY})(?:\s+(?P<mese>{_MONTH})(?:\s+(?P<anno>20\d\d))?)?\s*(?:-|–|e|al|and|to)\s*{_WEEKDAY}(?P<a>{_DATE})"
    rf"|(?P<solo>{_DATE}))",
    re.IGNORECASE,
)
_SHIPPING = r"(?:consegna|spedizione|delivery|shipping)"
_AMOUNT = r"(?:€\s?\d+[.,]\d{2}|\d+[.,]\d{2}\s?€)"
_COST = re.compile(
    rf"{_SHIPPING}\s*(?:standard\s*)?(?:(?P<da>(?:a partire )?da|from)|a|:|for)?"
    rf"\s*(?P<dopo>{_AMOUNT})"
    rf"|(?:\b(?P<da_prima>da|from)\s+)?(?P<prima>{_AMOUNT})\s*(?:di|per la|for)?\s*{_SHIPPING}",
    re.IGNORECASE,
)
_FREE = re.compile(
    rf"{_SHIPPING}\s+(?:\w+\s+)?(?:gratuita|gratis|senza costi)"
    rf"|free\s+(?:[\w-]+\s+){{0,2}}{_SHIPPING}"
    rf"|(?:no\s+(?:\w+\s+)?costs?|senza\s+costi(?:\s+\w+)?)\s+{_SHIPPING}",
    re.IGNORECASE,
)
_PRIME_ONLY = re.compile(
    r"(?:clienti|membri|iscritti|abbonati)(?: ad| a)?(?: amazon)? prime|con prime"
    r"|prime members|with prime",
    re.IGNORECASE,
)
_CONDITIONAL = re.compile(
    r"primo ordine|first order|(?:ordini|orders?|articoli|items)[^.]{0,40}\d+\s?€"
    r"|(?:ordini|orders?|items)[^.]{0,40}€\s?\d+|\d+\s?€ di (?:articoli|prodotti)",
    re.IGNORECASE,
)
# Subito dopo un importo: è il prezzo che paga chi ha Prime.
_PRIME_PAYS = re.compile(
    r"\s*(?:con|with|(?:per|for)(?: i| gli)?(?: clienti| membri| iscritti| abbonati)?)"
    r"(?: ad| a)?(?: amazon)? prime",
    re.IGNORECASE,
)
_FASTER = re.compile(r"\b(?:oppure|or fastest|or get it)\b", re.IGNORECASE)


def lavorativi(giorni: int, inizio: date | None = None) -> date:
    """Data dopo un numero di giorni lavorativi, senza fine settimana e festivi fissi."""
    day = inizio or oggi()
    while giorni:
        day += timedelta(days=1)
        if day.weekday() < 5 and (day.month, day.day) not in FESTIVI:
            giorni -= 1
    return day


def _date(text, today):
    day, month, *year = text.split()
    number = MESI[month[:3].casefold()]
    value = date(int(year[0]) if year else today.year, number, int(day))
    if not year and value < today - timedelta(days=60):
        value = value.replace(year=today.year + 1)
    return value


def finestra(text: str, today: date | None = None):
    """Prima finestra di arrivo dichiarata nel testo, come coppia di date.
    Una finestra già finita non dice quando arriva: resta ignota, senza inventare l'anno."""
    today = today or oggi()
    match = _WHEN.search(text)
    if not match:
        return None
    if match["vicino"]:
        near = match["vicino"].casefold() in ("domani", "tomorrow")
        day = today + timedelta(days=int(near))
        return day, day
    try:
        end = start = _date(match["a"] or match["solo"], today)
        if not match["solo"]:
            month = match["mese"] or match["a"].split()[1]
            start = _date(f"{match['da']} {month} {match['anno'] or ''}", today)
            if not match["anno"] and start > end and start.month > end.month:
                start = start.replace(year=end.year - 1)  # 30 dicembre - 4 gennaio
    except ValueError:
        return None
    # Quasi un anno avanti vuol dire che la data, senza anno, è di pochi giorni fa.
    if not start <= end or end < today or end > today + timedelta(days=300):
        return None
    return start, end


def _cents(text):
    whole, fraction = re.findall(r"\d+", text)
    return int(whole) * 100 + int(fraction)


_NOTE = re.compile(
    r"free|gratis|gratuit[ao]|prime|delivery|consegna|spedizione|shipping|standard"
    r"|fastest|rapida|same-day|one-day|two-day|get|it|by|with|for|on|your|orders?"
    r"|over|first|members|within|dispatched|sold|amazon|no|cost|included|details|"
    + _AMOUNT,
    re.IGNORECASE,
)


def indizi(scope, text: str) -> str:
    """Sole parole note di un messaggio non capito, senza nome né indirizzo."""
    words = [w if _NOTE.fullmatch(w.strip(".,:;")) else "_" for w in text.split()]
    marks = []
    for tag in scope.select("[data-csa-c-delivery-price]"):
        value = tag["data-csa-c-delivery-price"].strip()
        marks.append(value if _NOTE.fullmatch(value) else "_")
    return " ".join(words[:40]) + " | " + " ".join(marks)


def dichiarato(node) -> str:
    """Testo del messaggio con il costo che Amazon scrive negli attributi del blocco.
    Il testo da solo a volte lo mostra come icona o con parole diverse."""
    text = " ".join(node.stripped_strings)
    price = ""
    for tag in [node, *node.select("[data-csa-c-delivery-price]")]:
        price = tag.get("data-csa-c-delivery-price", "").strip()
        if price:
            break
    if _COST.search(text) or _FREE.search(text):
        return text
    if re.fullmatch(r"free|gratis|gratuit[ao]", price, re.IGNORECASE):
        return f"Consegna gratuita {text}"
    if re.fullmatch(_AMOUNT, price):
        return f"Consegna {price} {text}"
    return text


def amazon(text: str, prezzo: int | None, prime: bool | None, badge: bool = False):
    """Campi di Offer letti dal messaggio di consegna Amazon.
    Il testo può contenere nome e indirizzo: escono solo importi, date e frasi fisse."""
    text = " ".join(text.split())
    primary, *rest = _FASTER.split(text, maxsplit=1)
    data = {}
    window = finestra(primary)
    if window:
        data.update(
            arrivo_min=window[0], arrivo_max=window[1], arrivo_fonte="dichiarato"
        )
    faster = finestra(rest[0]) if rest else None
    if faster and (not window or faster[0] < window[0]):
        data["arrivo_rapido"] = faster[0]
    cost = _COST.search(primary)
    free = _FREE.search(primary)
    prime_only = _PRIME_ONLY.search(primary)
    amount = _cents(cost["dopo"] or cost["prima"]) if cost else None
    # "da 4,99 €" è una tariffa di partenza, non il costo.
    starting = bool(cost and (cost["da"] or cost["da_prima"]))
    conditional = _CONDITIONAL.search(primary)
    least = re.search(
        r"\d+(?=\s?€)|(?<=€)\s?\d+", conditional[0] if conditional else ""
    )
    if cost and not free and _PRIME_PAYS.match(primary, cost.end()):
        if prime:
            data["spedizione_da" if starting else "spedizione"] = amount
    elif (
        prime
        and free
        and prime_only
        and least
        and not re.search(r"\b(?:o|or)\b", primary, re.IGNORECASE)
    ):
        # Servono Prime e un ordine minimo, non uno dei due.
        euros = int(least[0])
        data["spedizione_nota"] = f"Gratis con Prime da {euros} € di ordine"
        if prezzo is not None and prezzo >= euros * 100:
            data["spedizione_stimata"] = 0
    elif prime and free and prime_only:
        data.update(spedizione=0, spedizione_nota="Gratis con Prime")
    elif free and not cost and not prime_only and not conditional:
        data["spedizione"] = 0
        if prime and badge:
            data["spedizione_nota"] = "Gratis con Prime"
    elif prime and (badge or prime_only or free):
        # Dedotto dal simbolo o dalla condizione, non scritto per questo account.
        note = "Gratis con Prime"
        if amount:
            whole, cents = divmod(amount, 100)
            note += f", {'da ' if starting else ''}{whole},{cents:02d} € senza"
        data.update(spedizione_stimata=0, spedizione_nota=note)
    elif cost:
        data["spedizione_da" if starting else "spedizione"] = amount
        if (badge or prime_only) and prime is None:
            data["spedizione_nota"] = "Gratis con Prime"
    elif free:
        if prezzo is not None and prezzo >= AMAZON_SOGLIA:
            data.update(
                spedizione_stimata=0,
                spedizione_nota="Gratis sopra 35 € se spedisce Amazon",
            )
        else:
            data.update(
                spedizione_stimata=AMAZON_STANDARD,
                spedizione_nota="Circa 3,99 € a ordine senza Prime, gratis con Prime "
                "o da 35 € di articoli spediti da Amazon",
            )
    return data


def stima(site: str, item, giorni: tuple[int, int] | None = None):
    """Completa un annuncio dell'usato con la finestra stimata, dichiarandola come tale."""
    if site not in STIME or item.arrivo_max or item.solo_ritiro:
        return item
    first, last = giorni or STIME[site]
    item.arrivo_min = lavorativi(first)
    item.arrivo_max = lavorativi(last)
    item.arrivo_fonte = "stimato"
    return item


def opzioni_subito(text: str) -> list[dict]:
    """Modalità di consegna dichiarate in una scheda Subito, costi in centesimi."""
    found = []
    for match in re.finditer(
        r"(Punto di ritiro|Consegna a domicilio) ((?:da [\d,]+ € ?)+)"
        r".{0,90}?Consegna prevista entro (\d+) ?- ?(\d+) giorni lavorativi",
        text,
    ):
        prices = [_cents(p) for p in re.findall(r"[\d]+,\d\d", match[2])]
        if not prices:
            continue
        found.append(
            {
                "modo": match[1].lower(),
                # Con una promozione la scheda mostra prima il prezzo barrato.
                "costo_da": prices[-1],
                **({"senza_promozione": prices[0]} if len(prices) > 1 else {}),
                "giorni_lavorativi": [int(match[3]), int(match[4])],
            }
        )
    return found


def carrello(rows: list[dict], prime: bool | None) -> dict:
    """Spedizione indicativa di una lista Amazon. Gli articoli spediti da Amazon
    viaggiano nello stesso ordine e pagano una volta sola."""
    certain, unknown, minimum, shared = 0, [], [], []
    for row in rows:
        shipping = row["spedizione"]
        if "spedizione_stimata" in shipping:
            shared.append(row)
        elif "spedizione" in shipping:
            certain += shipping["spedizione"]
        elif "spedizione_da" in shipping:
            certain += shipping["spedizione_da"]
            minimum.append(row["asin"])
        else:
            unknown.append(row["asin"])
    subtotal = sum(row["prezzo"] * row["quantita"] for row in shared)
    if shared and not prime and subtotal < AMAZON_SOGLIA:
        certain += AMAZON_STANDARD
    arrivals = [
        row["spedizione"]["arrivo_max"]
        for row in rows
        if row["spedizione"].get("arrivo_max")
    ]
    result = {"spedizione_circa": certain}
    if minimum:
        result["spedizione_minima_per"] = minimum
    if unknown:
        result["spedizione_ignota_per"] = unknown
    undated = [row["asin"] for row in rows if not row["spedizione"].get("arrivo_max")]
    if undated:
        result["arrivo_ignoto_per"] = undated
    if arrivals:
        # Con una data mancante il massimo noto non dice quando è completa la lista.
        name = "ultimo_arrivo_noto" if undated else "ultimo_arrivo"
        result[name] = max(arrivals)
    return result
