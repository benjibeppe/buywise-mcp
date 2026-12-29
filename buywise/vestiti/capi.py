"""Ricerca di abbigliamento a partire dalla descrizione di una foto.

L'assistente guarda la foto dell'utente e la descrive. BuyWise cerca, applica i
filtri e restituisce un provino numerato con le foto degli annunci. Il giudizio
sulla somiglianza resta all'assistente, che vede entrambe le immagini.
"""

import asyncio
import io
import re
from itertools import zip_longest
from typing import Annotated, Literal
from urllib.parse import urlsplit

import httpx
from mcp.server.fastmcp import Image
from PIL import Image as Picture
from PIL import ImageDraw, ImageFont, ImageOps
from pydantic import Field

from buywise.base.offers import Condition, Money
from buywise.base.regions import COUNTRIES, COUNTRY, REGIONS, SITES
from buywise.base.schede import (
    OFFERTE,
    breve,
    dettaglio,
    euro,
    riepilogo_siti,
    taglia_da_verificare,
    taglia_fuori_budget,
)
from buywise.ricerca.markets import VUOTA, detail, fetch
from buywise.vestiti.taglia_amazon import Sessione, alla_taglia
from buywise.vestiti.taglie import (
    Capo,
    avviso_misura_scarpe,
    confronta_taglie,
    prime_salvato,
    priorita,
    usa_preferenze,
)

Shop = Literal["vinted", "subito", "amazon"]
Genre = Literal["uomo", "donna", "indifferente"]
Wish = Annotated[str, Field(min_length=2, max_length=40)]
Kind = Literal["vestiti", "scarpe", "borse", "accessori"]
# "massimo" è un tetto, "circa" una cifra a cui avvicinarsi, "almeno" un minimo.
Tipo = Literal["massimo", "circa", "almeno"]
Priorita = Literal["qualita", "equilibrio", "risparmio"]
Stile = Annotated[str, Field(min_length=2, max_length=200)]

# Numeri dei filtri Vinted osservati sul sito il 27/12/2026. Le radici coprono
# maschile, femminile e plurale.
VINTED_COLORS = {
    "blu scuro": [27, 9],
    "blu marin": [27],
    "blu navy": [27],
    "azzurr": [26],
    "celest": [26],
    "blu chiar": [26],
    "verde scur": [28],
    "verde militar": [16, 28],
    "ner": [1],
    "marron": [2],
    "grigi": [3],
    "beig": [4],
    "ros": [5, 24],
    "ross": [7],
    "viol": [6],
    "giall": [8],
    "blu": [9],
    "verd": [10],
    "arancion": [11],
    "bianc": [12],
    "argent": [13],
    "or": [14],
    "dorat": [14],
    "multicolor": [15],
    "cachi": [16],
    "kaki": [16],
    "turches": [17],
    "pann": [20],
    "crem": [20],
    "albicocc": [21],
    "corall": [22],
    "borgogn": [23],
    "bordeaux": [23],
    "lill": [25],
    "senap": [29],
    "ment": [30],
}
VINTED_MATERIALS = {
    "pelle": 43,
    "cotone": 44,
    "poliestere": 45,
    "lana": 46,
    "viscosa": 48,
    "seta": 49,
    "nylon": 52,
    "elastane": 53,
    "pile": 120,
    "merino": 121,
    "alpaca": 122,
    "cashmere": 123,
    "cachemire": 123,
    "lino": 146,
    "acrilico": 149,
    "mohair": 152,
    "camoscio": 298,
    "velluto a coste": 299,
    "denim": 303,
    "jeans": 303,
    "bambù": 440,
    "canvas": 441,
}
VINTED_CATALOGS = {
    "vestiti": {"donna": 4, "uomo": 2050},
    "scarpe": {"donna": 16, "uomo": 1231},
    "borse": {"donna": 19},
    "accessori": {"donna": 1187, "uomo": 82},
}
# Modi diversi di dire la stessa cosa nei titoli, anche in altre lingue.
STYLES = {
    "largo": r"baggy|wide|larg(?:o|a|hi|he)\b|ampi[oae]?\b|oversize|loose|relaxed",
    "aderente": r"skinny|slim|aderent|attillat|stretto|tight",
    "dritto": r"straight|dritt|regular",
    "svasato": r"flare|bootcut|svasat|zampa|campana",
    "vita alta": r"vita alta|high.?(?:waist|rise)|taille haute|tiro alto",
    "vita bassa": r"vita bassa|low.?(?:waist|rise)|taille basse|tiro bajo",
    "corto": r"crop|cort[oaie]\b",
    "strappato": r"strapp|ripped|distressed|destroyed",
}
OPPOSITES = {
    "largo": "aderente",
    "aderente": "largo",
    "vita alta": "vita bassa",
    "vita bassa": "vita alta",
}
SUBITO_PATH = "/annunci-italia/vendita/abbigliamento-accessori/"
# Le foto si scaricano solo dai server di immagini dei siti supportati.
PHOTO_HOSTS = re.compile(
    r"images\d*\.vinted\.net|images\.sbito\.it|m\.media-amazon\.com"
)
MAX_PHOTO = 6_000_000
# Codici con cui un sito rifiuta le richieste automatiche.
RIFIUTI = (401, 403, 429, 503)


def _color_ids(color):
    """Filtri per il colore, vuoto se la parola non è riconosciuta."""
    text = re.sub(r"\s+", " ", color.casefold().strip())
    for name in sorted(VINTED_COLORS, key=len, reverse=True):
        if re.fullmatch(rf"{re.escape(name)}(?:[aeiou]|he|hi|ie)?", text):
            return VINTED_COLORS[name]
    return []


def alternative(taglia):
    """Taglie che l'utente accetta, separate da virgola, "o", "oppure" o " / ".
    "W32/L32" e "IT 48 W32" restano una taglia sola."""
    parts = re.split(r"\s*,(?!\d)\s*|\s+/\s+|\s+(?:o|oppure)\s+", taglia.strip())
    # Tra lettere la barra senza spazi separa due taglie, es. "M/L".
    letters = r"\d?X{0,3}[SML](?:/\d?X{0,3}[SML])+"
    parts = [
        size
        for part in parts
        for size in (
            part.split("/") if re.fullmatch(letters, part, re.IGNORECASE) else [part]
        )
    ]
    return list(dict.fromkeys(p for p in parts if p))


def fascia(budget, tipo="massimo", priorita=None):
    """Spesa minima e massima in centesimi secondo ciò che intende l'utente.
    Le percentuali sono scelte di BuyWise. Un prezzo più alto non prova la qualità:
    la fascia evita solo di proporre il più economico a chi vuole spendere di più."""
    if budget is None:
        return None, None
    if tipo == "circa":
        return budget * 75 // 100, budget * 115 // 100
    if tipo == "almeno":
        return budget, None
    if priorita is None:
        raise ValueError(
            "Prima chiedi all'utente se con questo budget preferisce qualità, "
            "equilibrio o risparmio, poi passa priorita. Se ha detto una cifra "
            "indicativa, come «sui 30 €», usa budget_tipo=circa"
        )
    share = {"qualita": 60, "equilibrio": 30}.get(priorita)
    return share and budget * share // 100, budget


def nota_fascia(low, high, found):
    """Che cosa si è cercato, da dire all'utente. found: c'è qualcosa nella fascia."""
    if not found:
        return f"Nessun annuncio adatto da {euro(low)} in su"
    return f"Cercato {f'tra {euro(low)} e {euro(high)}' if high else f'da {euro(low)}'}"


def usura(item, priorita):
    """Penalità per i capi danneggiati e, se l'utente vuole qualità, per i più usati."""
    state = item.dettagli.casefold()
    worn = r"discret|soddisfacent|sufficient|(?<!molto )\bbuon[oe]\b"
    return 2 * ("danneggiat" in state) + (
        priorita == "qualita" and bool(re.search(worn, state))
    )


def _size_check(wanted, item, genre=None, kind="vestiti"):
    """Esito e motivo del confronto con la taglia dell'annuncio. Se l'utente accetta
    più taglie vale la più vicina."""
    checks = [
        confronta_taglie(size, item.taglia, item.titolo, genre, scarpe=kind == "scarpe")
        for size in alternative(wanted)
    ]
    return min(checks, key=lambda check: priorita(*check))


def size_match(wanted, item, genre=None, kind="vestiti"):
    """True se è la stessa taglia, False se è lontana, None se va verificata."""
    return _size_check(wanted, item, genre, kind)[0]


def _title_colors(title):
    """Filtri dei colori nominati nel titolo. Prima i nomi più lunghi: «verde militare»
    non è solo «verde», ma resta un verde anche per chi non ha precisato."""
    text = re.sub(r"\s+", " ", title.casefold())
    found = set()
    for name in sorted(VINTED_COLORS, key=len, reverse=True):
        pattern = rf"\b{re.escape(name)}(?:[aeiou]|he|hi|ie)?\b"
        text, count = re.subn(pattern, " | ", text)
        if count:
            found |= {*VINTED_COLORS[name], *_color_ids(name.split()[0])}
    return found


# Parole con cui Amazon.it scrive spesso i colori, soprattutto delle scarpe.
COLORI_INGLESI = {
    "black": "nero",
    "white": "bianco",
    "grey": "grigio",
    "gray": "grigio",
    "navy": "blu navy",
    "blue": "blu",
    "red": "rosso",
    "green": "verde",
    "brown": "marrone",
    "pink": "rosa",
    "yellow": "giallo",
    "orange": "arancione",
    "purple": "viola",
}


def colore_principale(voluto, nome):
    """Vero se il primo colore di un nome come «Core Black/White» è quello voluto. Se il
    nome non si capisce il colore non è confermato."""
    words = [COLORI_INGLESI.get(w, w) for w in re.findall(r"\w+", nome.casefold())]
    # Il primo filtro è il più preciso: un «blu» qualsiasi non conferma un «blu scuro».
    wanted = set(_color_ids(voluto)[:1])
    if not wanted:
        return voluto.casefold().strip() == nome.casefold().strip()
    for n in range(len(words)):
        for size in (2, 1):  # «blu scuro» prima di «blu».
            if ids := _color_ids(" ".join(words[n : n + size])):
                base = _color_ids(voluto.split()[0]) == _color_ids(voluto)
                named = _title_colors(" ".join(words[n : n + size])) if base else ids
                return bool(wanted & set(named))
    return False


def _other_genre(genre, item):
    """Vero se l'annuncio è dichiarato solo per l'altro genere."""
    text = f"{item.titolo} {item.dettagli}".casefold()
    other = "donna" if genre == "uomo" else "uomo"
    return bool(re.search(rf"\b{other}\b", text)) and not re.search(
        rf"\b(?:{genre}|unisex)\b", text
    )


def _styles(text):
    return {n for n, p in STYLES.items() if re.search(p, text, re.IGNORECASE)}


def dettagli_stile(stile):
    """Parole sul fit riconosciute nella descrizione libera, es. "oversize"."""
    text = re.sub(
        r"\b(?:non|senza|poco|niente|né)\s+(?:(?:troppo|molto)\s+)?\w+",
        " ",
        stile or "",
        flags=re.IGNORECASE,
    )
    return [m[0] for p in STYLES.values() if (m := re.search(p, text, re.IGNORECASE))]


def _mentions(wish, title):
    """Vero se il titolo nomina il dettaglio, anche con un sinonimo."""
    title = re.sub(
        r"\b(?:senza|no|without|sans)\s+\w+", " ", title, flags=re.IGNORECASE
    )
    if _styles(wish) & _styles(title):
        return True
    words = {w[:5] for w in re.findall(r"\w+", title.casefold())}
    wanted = {w[:5] for w in re.findall(r"\w{3,}", wish.casefold())}
    return bool(wanted) and wanted <= words


def _wish_score(wishes, title):
    """Un punto per ogni dettaglio nominato, due in meno per ogni contrario."""
    found = _styles(title)
    against = {OPPOSITES.get(s) for wish in wishes for s in _styles(wish)}
    liked = sum(_mentions(wish, title) for wish in wishes)
    return liked - 2 * len(against & found)


def _missing_words(queries, title):
    """Parole assenti dal titolo nella ricerca che gli somiglia di più.
    La prima parola è di solito il tipo di capo, quindi pesa il triplo."""
    words = {w[:5] for w in re.findall(r"\w+", title.casefold())}
    scores = []
    for query in queries:
        wanted = [w[:5] for w in re.findall(r"\w{3,}", query.casefold())]
        absent = len(set(wanted) - words)
        scores.append(absent + 2 * bool(wanted and wanted[0] not in words))
    return min(scores)


def _plan(site, query, color, material, genre, kind, budget, floor=None):
    """Parole e filtri per un sito. Dove manca il filtro usa le parole."""
    words = [query]
    extra, path = [], None
    euros = None if budget is None else -(-budget // 100)
    # Il sito filtra sul prezzo senza commissioni, quindi si parte un po' più in basso.
    low = floor and floor * 85 // 10000
    if site == "vinted":
        catalogs = VINTED_CATALOGS[kind]
        chosen = [catalogs[genre]] if genre in catalogs else catalogs.values()
        extra += [("catalog[]", c) for c in chosen]
        ids = _color_ids(color) if color else []
        extra += [("color_ids[]", i) for i in ids]
        if color and not ids:
            words.append(color)
        fabric = VINTED_MATERIALS.get((material or "").casefold().strip())
        if fabric:
            extra.append(("material_ids[]", fabric))
        elif material:
            words.append(material)
        if euros is not None:
            extra.append(("price_to", euros))
        if low:
            extra.append(("price_from", low))
        if low or euros is not None:
            extra.append(("currency", "EUR"))
    else:
        # La sfumatura restringe troppo una ricerca testuale: "blu scuro" diventa "blu".
        base = color.split()[0] if color and _color_ids(color) else color
        words += [w for w in (material, base) if w]
        if site == "subito":
            path = SUBITO_PATH
            if euros is not None:
                extra.append(("pe", euros))
            if low:
                extra.append(("ps", low))
        else:
            words += [genre] if genre else []
    unique = dict.fromkeys(" ".join(words).split())
    return {
        "query": " ".join(unique),
        "extra": extra,
        "path": path,
    }


async def _photo(client, url):
    """Scarica una foto. None se il server non è previsto o l'immagine non va."""
    target = urlsplit(str(url or ""))
    if target.scheme != "https" or not PHOTO_HOSTS.fullmatch(target.netloc):
        return None
    try:
        async with client.stream("GET", str(url), follow_redirects=False) as response:
            response.raise_for_status()
            data = bytearray()
            async for chunk in response.aiter_bytes():
                data += chunk
                if len(data) > MAX_PHOTO:
                    return None
        return bytes(data)
    except httpx.HTTPError:
        return None


def contact_sheet(photos, labels, cell=(230, 290), columns=6):
    """Unisce le foto in un'unica immagine numerata, leggera da trasmettere."""
    width, height = cell
    bar = 26
    columns = min(columns, len(photos))
    rows = -(-len(photos) // columns)
    sheet = Picture.new("RGB", (columns * width, rows * (height + bar)), "white")
    draw = ImageDraw.Draw(sheet)
    font = ImageFont.load_default(size=17)
    for index, (data, label) in enumerate(zip(photos, labels)):
        x, y = index % columns * width, index // columns * (height + bar)
        draw.text((x + 6, y + 3), label, fill="black", font=font)
        try:
            with Picture.open(io.BytesIO(data or b"")) as source:
                if source.width * source.height > 40_000_000:
                    raise ValueError("Immagine troppo grande")
                source.draft("RGB", (width * 2, height * 2))
                picture = ImageOps.contain(
                    ImageOps.exif_transpose(source).convert("RGB"),
                    (width - 6, height - 4),
                )
            sheet.paste(picture, (x + (width - picture.width) // 2, y + bar))
        except (OSError, ValueError, Picture.DecompressionBombError):
            draw.text((x + 6, y + bar + 8), "foto non disponibile", "gray", font)
    output = io.BytesIO()
    sheet.save(output, "JPEG", quality=78)
    return Image(data=output.getvalue(), format="jpeg")


def _interleave(pools):
    """Alterna le ricerche senza doppioni, così anche la seconda e la terza contano."""
    items = {}
    for row in zip_longest(*pools):
        for item in filter(None, row):
            items.setdefault(str(item.url), item)
    return list(items.values())


def _distance(title, queries, color, likes):
    """Quanto il titolo si allontana dalla richiesta. Più basso è meglio."""
    wanted = set(_color_ids(color)) if color else set()
    named = _title_colors(title)
    off_color = bool(wanted and named and not named & wanted)
    return _missing_words(queries, title) + 2 * off_color - _wish_score(likes, title)


def _by_likeness(row):
    """Prima chi dichiara la taglia giusta, poi la pertinenza del titolo."""
    _, check, distance = row
    return priorita(*check), distance


def _by_price(row):
    item, check, distance = row
    return priorita(*check), distance > 1, item.minimo, distance


def _row(number, site, item, fit, condition, material, note=""):
    """Dati di un annuncio, con l'elenco di ciò che non dice."""
    row = item.model_dump(
        mode="json", exclude={"foto", "verifica", "disponibile", "variante"}
    )
    checks = []
    if fit is None:
        checks.append("taglia")
    if item.spedizione is None and not item.solo_ritiro:
        checks.append("spedizione")
    if condition and item.condizione is None:
        checks.append("condizione")
    if material:
        checks.append("materiale")
    row = {k: v for k, v in row.items() if v not in (None, "")}
    if note:
        row["taglia_nota"] = note
    if item.totale_circa is not None:
        row["totale_circa"] = item.totale_circa
    return {"n": number, "sito": site, **row, "minimo": item.minimo} | (
        {"da_verificare": checks} if checks else {}
    )


def _rifiutato(status):
    """Un errore 500 o la rete assente non sono un rifiuto: si riprova presto."""
    return status.get("causa") == "verifica" or status.get("http") in RIFIUTI


async def search(
    client,
    queries,
    sites,
    size,
    filters,
    dislikes=(),
    recent=False,
    prime=None,
    floor=None,
    su_rifiuto=None,
    sessione=None,
    esiti=None,
):
    """Cerca nei siti e tiene gli annunci che rispettano i vincoli, senza scaricare foto.
    filters segue l'ordine di _plan. recent chiede a Vinted prima gli annunci nuovi
    e ignora i risultati ricordati. floor è la spesa minima in centesimi.
    su_rifiuto riceve il sito appena rifiuta, senza aspettare gli altri.
    Restituisce l'esito e, per ogni sito, le coppie annuncio e taglia."""
    color = filters[0]
    genre, kind, budget, condition = filters[2:6]
    report, plans = {}, []
    for site in sites:
        if (
            site == "amazon"
            and sessione
            and sessione.fermo
            and sessione.fermo["causa"] in ("verifica", "accesso", "interrotta")
        ):
            report[site] = dict(sessione.fermo)
        elif site not in SITES:
            report[site] = {"limite": "Dominio non configurato"}
        elif (budget is not None or floor) and REGIONS[
            COUNTRIES[site]
        ].currency != REGIONS[COUNTRY].currency:
            report[site] = {"limite": "Valuta diversa dal budget"}
        elif site == "amazon" and condition == "usato":
            report[site] = {"limite": "Escluso, mostra quasi solo prodotti nuovi"}
        else:
            for query in queries:
                plan = _plan(site, query, *filters[:5], floor=floor)
                if recent and site == "vinted":
                    plan["extra"].append(("order", "newest_first"))
                plans.append((site, plan))

    async def one(site, plan):
        result = await fetch(client, site, prime=prime, fresco=recent, **plan)
        if esiti is not None:
            esiti.append((site, result[1]))
        if su_rifiuto and _rifiutato(result[1]):
            su_rifiuto(site)
        return result

    results = await asyncio.gather(*(one(site, plan) for site, plan in plans))
    found = {}
    for site in dict.fromkeys(site for site, _ in plans):
        rows = [r for (s, _), r in zip(plans, results) if s == site]
        items = _interleave([offers for offers, _ in rows])
        limits = [status["limite"] for _, status in rows if "limite" in status]
        report[site] = {"letti": len(items)}
        if limits and not items:
            # Una pagina vuota non nasconde il guasto di un'altra ricerca.
            report[site]["limite"] = next((x for x in limits if x != VUOTA), VUOTA)
        # Un blocco o un tempo scaduto va detto anche se un'altra ricerca è riuscita.
        for _, status in rows:
            if "causa" in status:
                report[site] |= {k: status[k] for k in ("limite", "causa")}
                break
        broken = sum(status.get("righe_illeggibili", 0) for _, status in rows)
        if broken:
            report[site]["righe_illeggibili"] = broken
        if any(_rifiutato(status) for _, status in rows):
            report[site]["rifiutato"] = True
        pairs = [
            (item, size_match(size, item, genre, kind) if size else True)
            for item in items
        ]
        # Nella ricerca Amazon prezzo e disponibilità sono di una taglia qualsiasi.
        checked = bool(site == "amazon" and size and COUNTRIES[site] == "IT")

        def suits(item, fit, price=True):
            return not (
                fit is False
                or (genre and _other_genre(genre, item))
                or (price and item.disponibile is False)
                or (condition and item.condizione not in (condition, None))
                or (price and budget is not None and item.minimo > budget)
                or (price and floor and item.minimo < floor)
                or any(_mentions(wish, item.titolo) for wish in dislikes)
            )

        if checked:
            likely = [item for item, _ in pairs if suits(item, None, price=False)]
            likely.sort(key=lambda item: _distance(item.titolo, queries, color, ()))
            taglie = alternative(size)
            pairs, doubtful, status = await alla_taglia(
                likely,
                taglie,
                genre,
                kind == "scarpe",
                prime,
                color and (lambda name: colore_principale(color, name)),
                lambda item: suits(item, True),
                sessione,
            )
            if doubtful:
                status["da_verificare"] = [
                    taglia_da_verificare(
                        item.titolo,
                        link,
                        size,
                        avviso_misura_scarpe(taglie, item.titolo)
                        if kind == "scarpe"
                        else None,
                        motivo,
                    )
                    for item, link, motivo in doubtful
                ]
            fuori = [
                taglia_fuori_budget(item)
                for item, fit in pairs
                if budget is not None
                and item.minimo > budget
                and suits(item, fit, price=False)
            ]
            if fuori:
                status["fuori_budget"] = fuori
            if esiti is not None and status.get("causa") in (
                "verifica",
                "accesso",
                "interrotta",
                "timeout",
            ):
                esiti.append((site, status))
            report[site] |= status
        kept = [(item, fit) for item, fit in pairs if suits(item, fit)]
        report[site]["adatti"] = len(kept)
        found[site] = kept
    return report, found


async def trova_capi(
    ricerche: Annotated[list[str], Field(min_length=1, max_length=3)],
    genere: Genre,
    taglia: Annotated[
        str,
        Field(
            min_length=1,
            max_length=60,
            description='Con il sistema: "IT 48", "W32 L32", "EUR 42", "M". Se l\'utente '
            'accetta più taglie passale tutte separate da " / ", es. "M / L". Se dà la '
            'stessa taglia in due sistemi uniscile, es. "IT 48 W32". "qualsiasi" solo se '
            "non gli importa o il capo non ha taglie",
        ),
    ],
    stile: Annotated[
        Stile | None,
        Field(
            description="La descrizione libera di capo e fit, con le parole dell'utente"
        ),
    ] = None,
    piace: Annotated[
        list[Wish] | None,
        Field(
            max_length=4,
            description="Dettagli che contano, dal più importante, in parole da annuncio, "
            'es. "baggy", "vita alta", "coulisse". Ricavali anche da stile',
        ),
    ] = None,
    evita: Annotated[
        list[Wish] | None,
        Field(max_length=4, description='Ciò che non vuole, es. "strappi"'),
    ] = None,
    colore: str | None = None,
    materiale: str | None = None,
    tipo: Kind = "vestiti",
    condizione: Condition | None = None,
    budget: Annotated[Money | None, Field(description="In centesimi")] = None,
    budget_tipo: Annotated[
        Tipo,
        Field(
            description='"circa" se dice «sui 30 €» o «intorno a», "almeno" se dà un minimo, '
            '"massimo" se dà un tetto o solo un budget'
        ),
    ] = "massimo",
    priorita: Annotated[
        Priorita | None,
        Field(description="Scelta dall'utente. Obbligatoria con un budget massimo"),
    ] = None,
    ordine: Literal["somiglianza", "prezzo"] = "somiglianza",
    siti: list[Shop] | None = None,
    limite: Annotated[int, Field(ge=1, le=12)] | None = None,
    prime: bool | None = None,
    capo: Capo | None = None,
):
    """Trova capi simili a una foto su Vinted, Subito e Amazon.
    Prima di cercare guarda mie_preferenze, poi chiedi in un solo messaggio ciò che l'utente non ha
    ancora detto, al massimo quattro domande, con le opzioni se l'app le permette:
    1. uomo o donna, se serve; 2. taglia, a scelta multipla, perché può volerne più di una;
    3. qualità, equilibrio o risparmio, solo se ha dato un budget massimo; 4. per ultima, a testo
    libero: «Descrivi il capo e il fit che vuoi», con esempi come oversize, streetwear, aderente.
    Non dedurre genere e taglia dalla foto.
    Guarda la foto e passa in ricerche da 1 a 3 descrizioni brevi in italiano, dalla più precisa alla
    più generica (es. "Levi's 501", "jeans dritti vita alta"). Colore, materiale e taglia vanno nei
    loro campi. Se vuole un altro colore passa quello.
    siti: solo quelli nominati dall'utente. capo: indicalo sempre se è tra quelli previsti. Applica
    colore o materiale preferito salvato, riportato in preferenze_usate: diglielo. Se per questa volta
    non lo vuole passa "qualsiasi".
    Restituisce i dati e un provino con le foto numerate. Confrontalo con la foto dell'utente, con
    stile e con piace: i titoli spesso non nominano il fit. Scarta ciò che non corrisponde.
    Con priorita=qualita scegli tra i migliori per condizione, materiale e marca, non per prezzo.
    Se la taglia è da verificare usa valuta_taglia sui migliori. Se c'è proposte fai quelle domande
    in fondo, una volta sola per chat, tranne su un colore o materiale ricavato da te dalla foto.
    Se c'è nota_budget riportala. Rispondi come indica come_mostrare."""
    genre = None if genere == "indifferente" else genere
    size = None if taglia.casefold().strip() == "qualsiasi" else taglia
    low, high = fascia(budget, budget_tipo, priorita)
    likes, dislikes = [*(piace or []), *dettagli_stile(stile)], evita or []
    queries = [q.strip() for q in ricerche]
    if any(not 1 <= len(q) <= 100 for q in queries):
        raise ValueError("Ogni ricerca deve avere 1-100 caratteri")
    for text in (colore, materiale):
        if text and len(text) > 40:
            raise ValueError("Colore e materiale devono essere brevi")
    colore, materiale, used, proposal = usa_preferenze(capo, colore, materiale)
    # Il dettaglio più importante guida anche una ricerca, se non c'è già.
    searches = list(queries)
    if likes and not _mentions(likes[0], " ".join(queries)):
        searches.insert(0, f"{queries[0]} {likes[0]}")
    names = list(dict.fromkeys(siti or ("vinted", "subito", "amazon")))
    shown = limite or {1: 12, 2: 8}.get(len(names), 6)
    note = None
    esiti = []
    sessione = Sessione()
    async with httpx.AsyncClient(timeout=12) as client:
        for floor in dict.fromkeys((low, None)):
            report, found = await search(
                client,
                searches,
                names,
                size,
                (colore, materiale, genre, tipo, high, condizione),
                dislikes,
                prime=prime_salvato() if prime is None else prime,
                floor=floor,
                sessione=sessione,
                esiti=esiti,
            )
            if any(found.values()) or budget_tipo == "almeno":
                break
        if low:
            note = nota_fascia(low, high, floor and any(found.values()))
        chosen = []
        for site, items in found.items():
            rows = []
            for item, fit in items:
                check = _size_check(size, item, genre, tipo) if size else (fit, "")
                distance = _distance(item.titolo, queries, colore, likes)
                rows.append((item, check, distance + usura(item, priorita)))
            cheap = ordine == "prezzo" or priorita == "risparmio"
            rows.sort(key=_by_price if cheap else _by_likeness)
            chosen += [(site, item, check) for item, check, _ in rows[:shown]]
        photos = await asyncio.gather(
            *(_photo(client, item.foto) for _, item, _ in chosen)
        )
    offers = [
        _row(number, site, item, fit, condizione, materiale, "" if fit else reason)
        for number, (site, item, (fit, reason)) in enumerate(chosen, 1)
    ]
    doubtful = report.get("amazon", {}).pop("da_verificare", None)
    data = {"siti": report, "offerte": [breve(o) for o in offers]}
    data.update(riepilogo_siti(esiti))
    if doubtful:
        data["amazon_da_verificare"] = doubtful
    if fuori := report.get("amazon", {}).pop("fuori_budget", None):
        data["amazon_fuori_budget"] = fuori
    if note:
        data["nota_budget"] = note
    if stile:
        data["stile_richiesto"] = stile
    if used:
        data["preferenze_usate"] = used
    if offers or doubtful or fuori:
        data["come_mostrare"] = OFFERTE
    if not offers:
        return [data]
    questions = [proposal] if proposal else []
    # Su Amazon non c'è un venditore a cui chiedere le misure.
    if any(fit is None and site != "amazon" for site, _, (fit, _) in chosen):
        questions.append(
            {
                "domanda": "La taglia è in dubbio: vuoi che ti prepari un messaggio per "
                "chiedere le misure al venditore?",
                "se_si": "valuta_taglia sull'annuncio scelto, poi copia domanda_venditore",
            }
        )
    if questions:
        data["proposte"] = questions
    labels = [
        f"{o['n']} {o['sito']} {o['minimo'] / 100:.2f} {o['valuta']}" for o in offers
    ]
    sheet = await asyncio.to_thread(contact_sheet, photos, labels)
    return [data, sheet]


async def foto_annuncio(url: str):
    """Mostra da vicino le foto di un annuncio Vinted o Subito, con i dati dichiarati.
    Usala sui 2 o 3 candidati migliori prima di consigliarli."""
    data = await detail(url)
    links = data["foto"][:6]
    data = dettaglio(data)
    if not links:
        return [data]
    async with httpx.AsyncClient(timeout=12) as client:
        photos = await asyncio.gather(*(_photo(client, link) for link in links))
    labels = [str(n) for n in range(1, len(links) + 1)]
    sheet = await asyncio.to_thread(contact_sheet, photos, labels, (420, 540), 3)
    return [data, sheet]
