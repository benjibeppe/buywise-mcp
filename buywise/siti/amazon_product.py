"""Lettura prudente dell'offerta principale di una scheda Amazon."""

import json
import re
from decimal import Decimal
from urllib.parse import urlsplit

from bs4 import BeautifulSoup

from buywise.base.freno import Bloccato, chiede_verifica
from buywise.base.regions import REGIONS, parse_money
from buywise.ricerca import spedizione

_VALUES = "dimensionValuesDisplayData"
_DAY = r"(?:[12]?[0-9]|3[01])"
_MONTH = r"(?:gennaio|febbraio|marzo|aprile|maggio|giugno|luglio|agosto|settembre|ottobre|novembre|dicembre)"
_WEEKDAY = r"(?:lunedì|martedì|mercoledì|giovedì|venerdì|sabato|domenica)"
_DATE = rf"(?:{_WEEKDAY},? )?{_DAY} {_MONTH}(?: 20[0-9]{{2}})?"
_SOLD_BY = re.compile(
    r"^(?:shipped and sold by|sold by|spedito e venduto da|venduto e spedito da|venduto da) ",
    re.IGNORECASE,
)
_DELIVERY = re.compile(
    rf"\b(?:oggi|domani|(?:{_DATE}|{_DAY}) (?:-|–|e|al) {_DATE}|{_DATE})\b",
    re.IGNORECASE,
)


def _text(node):
    return " ".join(node.stripped_strings) if node else ""


def _check_asin(soup, asin):
    selected = {
        tag.get("value", "").strip()
        for tag in soup.select(
            'input#ASIN, #addToCart input[name="ASIN"], #buybox input[name="ASIN"]'
        )
    }
    # Il canonical può riferirsi al prodotto padre. Non sovrascrive la selezione.
    if not selected:
        for link in soup.select('link[rel="canonical"][href]'):
            match = re.search(r"/dp/([A-Z0-9]{10})(?:/|$)", urlsplit(link["href"]).path)
            if match:
                selected.add(match[1])
    if not re.fullmatch(r"[A-Z0-9]{10}", asin) or selected != {asin}:
        raise ValueError("ASIN selezionato diverso o non verificabile")


def form_cents(amount):
    """Converte l'importo del modulo Amazon, che può omettere lo zero finale (9.7)."""
    match = re.fullmatch(r"([0-9]+)[.]([0-9]{1,2})", amount or "")
    if not match:
        raise ValueError("Importo del modulo non riconosciuto")
    return int(match[1]) * 100 + int(match[2].ljust(2, "0"))


def _displayed_cents(amount, shown, country):
    """Certi venditori hanno un importo con molti decimali (132.29624): vale solo se,
    arrotondato, è il prezzo mostrato. Il carrello continua a rifiutarlo."""
    if re.fullmatch(r"[0-9]+[.][0-9]{3,}", amount) and len(shown) == 1:
        cents = parse_money(shown.pop(), country)
        if abs(Decimal(amount) * 100 - cents) <= Decimal("0.5"):
            return cents
    return form_cents(amount)


def _selected(soup):
    """Restituisce riquadro e modulo dell'offerta selezionata.
    Senza moduli di aggiunta vale l'intera pagina. Se la scelta è ambigua nessun riquadro."""
    forms = [
        form
        for form in soup.select("form#addToCart")
        if form.select_one('input[name^="submit.add-to-cart"]')
    ]
    if not forms:
        return soup, None
    found = []
    for form in forms:
        if not form.select_one('input[name="submit.add-to-cart"]'):
            continue
        row = form.find_parent(id=re.compile("AccordionRow"))
        if row:
            radio = row.select_one(".a-accordion-radio")
            if not radio or "a-icon-radio-active" not in radio.get("class", []):
                continue
        found.append((row, form))
    if len(found) != 1:
        return None, None
    row, form = found[0]
    return row or soup, form


def _offer_price(scope, form, asin, country):
    if form:

        def values(key):
            name = f"items[0.base][{key}]"
            return {
                tag.get("value", "")
                for tag in form.select("input[name]")
                if tag["name"] == name
            }

        amounts = values("customerVisiblePrice][amount")
        if amounts:
            if (
                len(amounts) != 1
                or values("asin") != {asin}
                or values("customerVisiblePrice][currencyCode")
                != {REGIONS[country].currency}
            ):
                return None
            try:
                return _displayed_cents(
                    amounts.pop(),
                    values("customerVisiblePrice][displayString"),
                    country,
                )
            except ValueError:
                return None
    return _price(scope, country)


def _seller(scope):
    """Solo il nome. Le diciture diverse o discordanti restano ignote."""
    block = "#merchantInfoFeature_feature_div "
    for selector in (
        block + "#sellerProfileTriggerId",
        block + ".odf-popover-overflow-wrap",
        block + ".offer-display-feature-text-message",
        "#sellerProfileTriggerId",
        block + ".offer-display-feature-text",
    ):
        names = {_text(node) for node in scope.select(selector)} - {""}
        if names:
            if len(names) != 1:
                return None
            return _SOLD_BY.sub("", names.pop()) or None
    return None


def _price(soup, country):
    for selector in (
        "#price_inside_buybox, #priceblock_ourprice, #priceblock_dealprice",
        (
            "#corePriceDisplay_desktop_feature_div .a-price .a-offscreen, "
            "#corePrice_feature_div .a-price .a-offscreen"
        ),
    ):
        prices = set()
        for node in soup.select(selector):
            if node.find_parent(["s", "del", "strike"]) or node.find_parent(
                class_="a-text-price"
            ):
                continue
            if node.find_parent(attrs={"data-a-strike": "true"}):
                continue
            try:
                prices.add(parse_money(_text(node), country))
            except ValueError:
                continue
        if prices:
            return prices.pop() if len(prices) == 1 else None
    return None


def _availability(soup):
    text = _text(soup.select_one("#availability")).casefold()
    if re.search(
        r"non disponibile|esaurito|unavailable|out of stock|not in stock", text
    ):
        return False
    if re.match(
        r"(?:disponibilità immediata|disponibile|in stock)\b"
        r"|disponibilità: solo [1-9][0-9]*\b|only [1-9][0-9]* left in stock\b",
        text,
    ):
        return True
    return None


def _condition(soup):
    node = soup.select_one(
        "#buybox-condition, #condition-value, #newAccordionRow .condition"
    )
    if not node:
        captions = soup.select(
            '[id$="AccordionCaption_feature_div"] .accordion-caption'
        )
        node = captions[0] if len(captions) == 1 else None
    text = _text(node).casefold()
    for key, pattern in {
        "usato": r"usato|used",
        "ricondizionato": r"ricondizionato|renewed|refurbished",
        "nuovo": r"(?:acquista )?nuovo|(?:buy )?new",
    }.items():
        if re.match(rf"(?:{pattern})\b", text):
            return key
    return None


def _delivery(soup):
    # La sezione contiene anche nome, CAP e indirizzo. Restituiamo solo date riconosciute.
    for node in soup.select(
        "#mir-layout-DELIVERY_BLOCK-slot-PRIMARY_DELIVERY_MESSAGE_LARGE, "
        "#deliveryBlockMessage, #delivery-message"
    ):
        match = _DELIVERY.search(" ".join(_text(node).split()))
        if match:
            return match[0]
    return None


def _shipping(scope, price, country, prime):
    """Costo e arrivo del solo riquadro selezionato, senza nome né indirizzo."""
    if country != "IT":
        return {}
    texts = []
    for name in ("PRIMARY", "SECONDARY"):
        node = scope.select_one(
            f"#mir-layout-DELIVERY_BLOCK-slot-{name}_DELIVERY_MESSAGE_LARGE"
        )
        if node:
            texts.append(spedizione.dichiarato(node))
    if not texts:
        node = scope.select_one("#deliveryBlockMessage, #delivery-message")
        texts = [_text(node)] if node else []
    text = " oppure ".join(texts)
    badge = bool(scope.select_one("#priceBadging_feature_div i.a-icon-prime"))
    data = spedizione.amazon(text, price, prime, badge)
    known = scope.select_one('[id^="mir-layout-DELIVERY_BLOCK"]')
    costs = {"spedizione", "spedizione_stimata", "spedizione_da"}
    if known and not costs & data.keys():
        data["indizi"] = spedizione.indizi(known, text)
    return {k: v.isoformat() if hasattr(v, "isoformat") else v for k, v in data.items()}


def varianti(html: str) -> dict:
    """Taglie e colori della stessa scheda: nomi delle dimensioni e valori per ASIN.
    Amazon li scrive in uno script JavaScript, in cui i singoli valori sono JSON."""
    found = {"dimensioni": ("dimensions", list), "valori": (_VALUES, dict)}
    for name, (key, kind) in found.items():
        found[name] = kind()
        for match in re.finditer(rf'"{key}"\s*:\s*', html):
            try:
                value, _ = json.JSONDecoder().raw_decode(html, match.end())
            except ValueError:
                continue
            if isinstance(value, kind) and value:
                found[name] = value
                break
    # Amazon non garantisce la struttura: una voce incompleta non va letta a metà.
    sizes = found["dimensioni"]
    if not all(isinstance(d, str) for d in sizes):
        sizes = found["dimensioni"] = []
    found["valori"] = {
        asin: values
        for asin, values in found["valori"].items()
        if re.fullmatch(r"[A-Z0-9]{10}", asin)
        and isinstance(values, list)
        and all(isinstance(v, str) and v.strip() for v in values)
        and (not sizes or len(values) == len(sizes))
    }
    return found


def variante_diversa(gruppo: dict, asin: str, mostrata: str | None) -> bool:
    """Se ci sono varianti, ogni dimensione deve essere confermata dalla selezione."""
    attesa = gruppo["valori"].get(asin)
    if not attesa:
        return bool(gruppo["valori"] or gruppo.get("dimensioni") or mostrata)
    if not mostrata:
        return True

    return mostrata.casefold() != " / ".join(attesa).casefold()


def _selezioni(soup):
    """Mantiene il nome della dimensione anche se vita e lunghezza hanno lo stesso valore."""
    scelte = []
    for node in soup.select(
        '[id^="variation_"] .selection, #twister .selection, #twister-plus-inline-twister .selection, [id^="inline-twister-expanded-dimension-text-"]'
    ):
        nome = node.get("id", "").removeprefix(
            "inline-twister-expanded-dimension-text-"
        )
        if parent := node.find_parent(id=re.compile("^variation_")):
            nome = parent["id"].removeprefix("variation_")
        if valore := _text(node):
            scelte.append((nome, valore))
    for menu in soup.select('select[id^="native_dropdown_selected_"]'):
        opzioni = menu.select("option[selected]")
        valore = _text(opzioni[0]) if len(opzioni) == 1 else ""
        if re.match(r"^(seleziona|scegli|select|choose)\b", valore, re.IGNORECASE):
            valore = ""
        scelte.append((menu["id"].removeprefix("native_dropdown_selected_"), valore))
    return list(dict.fromkeys(scelte))


def stato_variante(html, gruppo, asin):
    """Una selezione incompleta permette di cercare altri ASIN, mai di dare un prezzo."""
    scelte = _selezioni(BeautifulSoup(html, "html.parser"))
    valori = gruppo["valori"].get(asin)
    nomi = gruppo["dimensioni"]
    if not valori:
        if gruppo["valori"] or nomi or scelte:
            return "contraddittoria"
        return "confermata"
    attesi = dict(zip(nomi, valori))
    if len(attesi) != len(valori):
        return "incompleta"
    mancanti = set(nomi)
    anonime = []
    incompleta = False
    for nome, valore in scelte:
        if not valore:
            incompleta = True
        elif nome not in attesi:
            anonime.append(valore)
        elif valore.casefold() != attesi[nome].casefold():
            return "contraddittoria"
        else:
            mancanti.discard(nome)
    # Le vecchie etichette senza nome possono apparire in ordine diverso.
    # Due numeri da soli non distinguono la vita dalla lunghezza.
    if anonime and sum(v.isdecimal() for v in valori) > 1:
        incompleta = True
    for valore in anonime:
        compatibili = [n for n in nomi if attesi[n].casefold() == valore.casefold()]
        if not compatibili:
            return "contraddittoria"
        if len(compatibili) == 1:
            mancanti.discard(compatibili[0])
    return "incompleta" if incompleta or mancanti else "confermata"


def immagine(html: str) -> str | None:
    """La foto principale della variante aperta, solo dal server di immagini di Amazon."""
    node = BeautifulSoup(html, "html.parser").select_one("#landingImage[src]")
    link = node["src"] if node else ""
    return link if link.startswith("https://m.media-amazon.com/images/") else None


def parse_product(
    html: str, asin: str, country: str, prime: bool | None = None
) -> dict:
    soup = BeautifulSoup(html, "html.parser")
    if causa := chiede_verifica(soup):
        raise Bloccato(causa)
    _check_asin(soup, asin)
    title = _text(soup.select_one("#productTitle"))
    if not title:
        raise ValueError("Titolo Amazon mancante")
    variants = [valore for _, valore in _selezioni(soup) if valore]
    scope, form = _selected(soup)
    price = _offer_price(scope, form, asin, country) if scope else None
    return {
        "asin": asin,
        "titolo": title,
        "prezzo": price,
        "valuta": REGIONS[country].currency,
        "venditore": _seller(scope) if scope else None,
        "variante": " / ".join(variants) or None,
        "disponibile": _availability(scope) if scope else None,
        "condizione": _condition(scope) if scope else None,
        "consegna": _delivery(soup),
        "spedizione": _shipping(scope, price, country, prime) if scope else {},
    }
