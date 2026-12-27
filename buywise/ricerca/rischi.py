"""Segnali di rischio di un annuncio: chi vende, che cosa dicono le recensioni, annunci civetta.

Legge solo la pagina dell'annuncio, già scaricata. I profili dei venditori su Vinted e Subito
sono vietati ai programmi, quindi BuyWise ne dà il link e non li apre. Non salva nulla.
Una recensione è l'opinione di chi la scrive: va riportata come tale, mai come un fatto.
"""

import json
import re
from datetime import date
from math import isfinite
from urllib.parse import urlsplit

# Soglie scelte da noi, prudenti. Non vengono dai siti.
POCHE = 5
VOTO_BUONO, VOTO_BASSO = 4.5, 4.0
GIORNI_NUOVO = 90
DESCRIZIONE_VUOTA = 20
MAX_CITAZIONI, LUNGHEZZA_CITAZIONE = 3, 160

_SOLO = r"(?:solo|soltanto|solamente|esclusivamente|unicamente)"
_ARTICOLI = r"(?:(?:la|le|una|un|il|lo|di|della|delle)\s+){0,2}"
_FOTO = r"(?:foto(?:grafi[ae])?|stamp[ae]|immagin[ei]|poster)"
_SCATOLA = r"(?:scatol[ae]|confezion[ei]|box)"
_INIZIO = r"(?:^|[.,;:!?()\n*«\"-])\s*"
_VENDO = (
    r"\b(?:vend\w+|vendita|cedo|trattasi|tratta|compr\w+|acquist\w+|riceve\w+|ricevi|"
    r"annuncio|riguarda|prezzo|per|c'è|c’è|è|e')\s+(?:è\s+|per\s+|di\s+)?"
)
# "Solo foto reali" o "la foto è solo indicativa" parlano delle immagini, non dell'oggetto.
_IMMAGINI = (
    r"(?![^.\n]{0,25}\b(?:real|ver[ei]\b|indicativ|illustrativ|dimostrativ|esempio|"
    r"original|richiesta|privato|messaggi|whatsapp))"
)
_CIVETTA = [
    re.compile(pattern, re.IGNORECASE)
    for pattern in (
        rf"(?:{_INIZIO}|{_VENDO}){_SOLO}\s+{_ARTICOLI}{_FOTO}\b(?:\s+stampat[ae])?{_IMMAGINI}",
        rf"(?:{_INIZIO}|{_VENDO}){_ARTICOLI}foto(?:grafi[ae])?\s+stampat[ae]\b",
        rf"\bnon\b[^.\n]{{0,40}}\b(?:ma|bensì)\s+(?:{_SOLO}\s+{_ARTICOLI}|una?\s+){_FOTO}\b{_IMMAGINI}",
        rf"\b(?:vend\w+|cedo)\s+{_SOLO}\s+{_ARTICOLI}{_SCATOLA}\b",
        rf"^{_SOLO}\s+{_ARTICOLI}{_SCATOLA}\b",
        rf"{_INIZIO}{_SCATOLA}\s+vuot[ae]\b",
        rf"\b{_SCATOLA}\s+(?:vuot[ae]\s+)?senza\s+(?:il\s+|lo\s+|la\s+)?(?:telefono|iphone|smartphone|console|prodotto|contenuto)\b",
    )
]
# In un titolo "Rolex solo foto" non ha bisogno di altro contesto.
_TITOLO = re.compile(
    rf"\b{_SOLO}\s+{_ARTICOLI}(?:{_FOTO}|{_SCATOLA})\b(?:\s+stampat[ae])?{_IMMAGINI}"
    rf"|\b{_SCATOLA}\s+vuot[ae]\b",
    re.IGNORECASE,
)
_CERCATO = re.compile(rf"\b(?:{_FOTO}|{_SCATOLA}|quadr[oi])\b", re.IGNORECASE)

_ACCUSA = re.compile(
    r"\b(?:truff\w+|raggir\w+|imbrogli\w*|contraffatt\w+|tarocc\w+|fals[oaie]|fake|"
    r"scam\w*|fraud\w*|counterfeit|pacco vuoto|"
    r"(?:mai|non) (?:è |sono |mi è )?(?:mai )?arrivat\w+|mai spedit\w+|never (?:arrived|received))\b",
    re.IGNORECASE,
)
_PAGAMENTO = re.compile(
    r"\b(?:post[ea] ?pay|western union|bitcoin|gift card|bonifico|"
    r"paypal (?:tra |per )?(?:amici|familiari|family)|amici e familiari)\b",
    re.IGNORECASE,
)
_REPLICA = re.compile(
    r"\b(?:replic(?:a|he)|imitazion[ei]|tarocc\w+|non original[ei]|contraffatt\w+)\b",
    re.IGNORECASE,
)
# "Non è una truffa" e "niente Postepay" dicono il contrario.
_NEGATO = re.compile(
    r"\b(?:no|non|niente|nessun\w*|né|senza|temevo|paura|pensavo)\b[^.!?\n]{0,20}$",
    re.IGNORECASE,
)


def solo_foto(titolo, descrizione=""):
    """La frase con cui l'annuncio dice di vendere solo una foto, una stampa o la scatola."""
    for text, patterns in (
        (titolo or "", [_TITOLO, *_CIVETTA]),
        (descrizione or "", _CIVETTA),
    ):
        for pattern in patterns:
            match = pattern.search(text)
            if match:
                return _pulita(match[0]).strip('.,;:!?()*«"- ')
    return None


def cerca_foto(ricerca):
    """Vero se l'utente cerca proprio una foto, un poster o una scatola."""
    return bool(_CERCATO.search(ricerca))


def _pulita(text):
    return " ".join(text.split())


def _affermato(pattern, text):
    """Prima corrispondenza che non sia negata."""
    for match in pattern.finditer(text or ""):
        if not _NEGATO.search(text[: match.start()]):
            return match
    return None


def _citazione(text, match=None, size=LUNGHEZZA_CITAZIONE):
    text = _pulita(text)
    if len(text) <= size:
        return f"«{text}»"
    center = text.find(_pulita(match[0])) if match else 0
    start = max(0, center - size // 2)
    end = start + size
    return f"«{'…' if start else ''}{text[start:end].strip()}{'…' if end < len(text) else ''}»"


def critiche(recensioni):
    """Citazioni dalle coppie (voto, testo): prima chi parla di truffa o falsi, poi i voti bassi.
    Un'accusa in una recensione da 4 o 5 stelle è quasi sempre un complimento."""
    accuse, basse = [], []
    for voto, text in recensioni:
        if not text or (voto is not None and voto > 3):
            continue
        match = _affermato(_ACCUSA, text)
        if match:
            accuse.append(
                f"Una recensione parla di «{_pulita(match[0])}»: {_citazione(text, match)}"
            )
        elif voto is not None and voto <= 2:
            stars = "1 stella" if voto <= 1 else "2 stelle"
            basse.append(f"Recensione da {stars}: {_citazione(text)}")
    return (accuse + basse)[:MAX_CITAZIONI]


def giudizio(voto, quante, allarme=False):
    """Voto e numero di recensioni con il pallino. Verde solo se i dati ci sono e sono buoni."""
    if quante is None:
        return "🟡 recensioni non visibili"
    if quante == 0:
        return "🟡 nessuna recensione"
    count = (
        "1 recensione" if quante == 1 else f"{quante:,} recensioni".replace(",", ".")
    )
    if voto is None:
        return f"🟡 {count}, voto non visibile"
    if voto < VOTO_BASSO and quante >= POCHE:
        dot = "🔴"
    elif voto < VOTO_BUONO or quante < POCHE or allarme:
        dot = "🟡"
    else:
        dot = "🟢"
    few = "solo " if quante < POCHE else ""
    return f"{dot} {voto:.1f} su 5, {few}{count}".replace(".", ",", 1)


def _stato(html):
    """Testo dei dati che la pagina passa al proprio codice, senza eseguirlo."""
    chunks = re.findall(
        r'self\.__next_f\.push\(\[1,("[^"\\]*(?:\\.[^"\\]*)*")\]\)', html, re.DOTALL
    )
    parts = []
    for chunk in chunks:
        try:
            parts.append(json.loads(chunk))
        except ValueError:
            continue
    return "".join(parts)


def _oggetto(state, key):
    """Primo oggetto JSON con quel nome."""
    decoder = json.JSONDecoder()
    for match in re.finditer(rf'"{key}":(?=\{{)', state):
        try:
            return decoder.raw_decode(state, match.end())[0]
        except ValueError:
            continue
    return {}


def _testo(state, value):
    """I testi lunghi stanno altrove nella pagina, richiamati con una sigla come "$ae"."""
    if not isinstance(value, str):
        return None
    reference = re.fullmatch(r"\$([0-9a-f]+)", value)
    if not reference:
        return value
    found = re.search(rf"(?:^|\n){reference[1]}:T([0-9a-f]+),", state)
    if not found:
        return None
    size = int(found[1], 16)
    raw = state[found.end() : found.end() + size].encode()[:size]
    return raw.decode(errors="ignore")


def _vinted(state, soup):
    found = set(
        re.findall(r'"feedback_count":(\d+),"feedback_reputation":([\d.]+)', state)
    )
    data = {}
    if len(found) == 1:
        count, score = found.pop()
        data = {"quante": int(count), "voto": round(float(score) * 5, 1)}
    links = {
        tag["href"]
        for tag in soup.select('a[href^="/member/"]')
        if re.fullmatch(r"/member/\d+", tag["href"])
    }
    if len(links) == 1:
        data["profilo"] = links.pop()
    return data


def _subito(state, soup):
    shop = _oggetto(state, "shopGoogleReviews")
    if shop.get("reviewCount") is not None:
        return {
            "quante": shop["reviewCount"],
            "voto": shop.get("rating"),
            "fonte": "Google",
            "recensioni": [
                (_numero(row.get("rating")), _testo(state, row.get("comment")))
                for row in shop.get("reviews") or []
            ],
        }
    data = {}
    trust = _oggetto(state, "trustInfo")
    feedback = (trust.get("reputation") or {}).get("feedback") or {}
    if feedback.get("receivedCount") is not None:
        data["quante"] = feedback["receivedCount"]
        # Il voto interno può essere 0 con una sola recensione da 5 stelle: vale quello mostrato.
        shown = set(
            re.findall(r"Valutazione: (\d(?:[.,]\d)?) su 5", soup.get_text(" "))
        )
        if len(shown) == 1:
            data["voto"] = float(shown.pop().replace(",", "."))
    first = _oggetto(state, "privateUserInfo").get("firstAdInsertionDate")
    if first:
        data["dal"] = first
    links = {tag["href"] for tag in soup.select('a[href^="/utente/"]')}
    if len(links) == 1:
        data["profilo"] = links.pop()
    data["azienda"] = _oggetto(state, "advertiser").get("company") is True
    return data


def _numero(value):
    """Un numero anche se scritto come testo, altrimenti None."""
    try:
        number = float(str(value).replace(",", "."))
    except ValueError:
        return None
    return number if isfinite(number) and number >= 0 else None


def leggi(html, soup, url, titolo, descrizione, oggi=None):
    """Venditore e segnali dell'annuncio. Se un dato manca lo dice, senza rassicurare."""
    host = urlsplit(url).netloc
    try:
        read = _subito if "subito" in host else _vinted
        seller = read(_stato(html), soup)
    except (AttributeError, KeyError, TypeError, ValueError):
        seller = {}
    quante, voto = _numero(seller.get("quante")), _numero(seller.get("voto"))
    quante = None if quante is None else int(quante)
    quotes = critiche(seller.get("recensioni") or [])
    summary = giudizio(voto, quante, bool(quotes))
    if seller.get("fonte"):
        summary += f" su {seller['fonte']}"
    risks = list(quotes)
    try:
        days = ((oggi or date.today()) - date.fromisoformat(seller["dal"][:10])).days
    except (KeyError, TypeError, ValueError):
        days = None  # Manca solo questo segnale, il resto della lettura vale.
    # Una data futura è un errore del sito, non un venditore nuovo.
    if days is not None and 0 <= days < GIORNI_NUOVO:
        risks.append(f"Il venditore pubblica annunci solo da {days} giorni")
    payment = _affermato(_PAGAMENTO, descrizione)
    company = seller.get("azienda") or seller.get("fonte")
    if payment and not (company and payment[0].casefold() == "bonifico"):
        risks.append(
            f"Nella descrizione compare «{payment[0]}»: se paghi fuori dal sito perdi la protezione acquisti"
        )
    text = f"{titolo}. {descrizione}"
    replica = _affermato(_REPLICA, text)
    if replica:
        # Con le parole vicine: può riguardare solo un accessorio, come una cover.
        risks.append(f"Forse non originale: {_citazione(text, replica, 80)}")
    if len(_pulita(descrizione)) < DESCRIZIONE_VUOTA:
        risks.append("Descrizione quasi vuota")
    data = {"venditore": summary, "rischi": risks}
    decoy = solo_foto(titolo, descrizione)
    if decoy:
        data["scarta"] = f"Non vende l'oggetto: nell'annuncio c'è scritto «{decoy}»"
    if seller.get("profilo"):
        data["profilo_venditore"] = f"https://{host}{seller['profilo']}"
    if quante and not seller.get("recensioni"):
        data["testo_recensioni"] = "non letto, si apre dal profilo"
    return data


def recensioni_amazon(soup):
    """Recensioni del prodotto nella scheda Amazon. Non riguardano il venditore."""

    def text(node):
        return " ".join(node.stripped_strings) if node else ""

    def stars(label):
        match = re.search(r"(\d(?:[.,]\d)?) (?:su|out of) 5", label)
        return float(match[1].replace(",", ".")) if match else None

    average = soup.select_one("#acrPopover[title]")
    count = re.search(r"\d[\d.,]*", text(soup.select_one("#acrCustomerReviewText")))
    rows = []
    for node in soup.select('[data-hook="review"], [data-hook="cmps-review"]'):
        body = node.select_one('[data-hook="review-body"]')
        rating = node.select_one('[data-hook*="review-star-rating"]')
        rows.append((stars(text(rating)), text(body)))
    quotes = critiche(rows)
    return {
        "prodotto": giudizio(
            stars(average["title"]) if average else None,
            int(re.sub(r"\D", "", count[0])) if count else None,
            bool(quotes),
        ),
        "critiche": quotes,
        "lette": len(rows),
        "nota": "Riguardano il prodotto, non il venditore",
    }
