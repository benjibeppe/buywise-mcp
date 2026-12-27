"""Lettura prudente dell'offerta principale di una scheda Amazon."""

import re
from urllib.parse import urlsplit

from bs4 import BeautifulSoup

from regions import REGIONS, parse_money

_DAY = r"(?:[12]?[0-9]|3[01])"
_MONTH = r"(?:gennaio|febbraio|marzo|aprile|maggio|giugno|luglio|agosto|settembre|ottobre|novembre|dicembre)"
_WEEKDAY = r"(?:lunedì|martedì|mercoledì|giovedì|venerdì|sabato|domenica)"
_DATE = rf"(?:{_WEEKDAY},? )?{_DAY} {_MONTH}(?: 20[0-9]{{2}})?"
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
    if re.match(r"(?:disponibilità immediata|disponibile|in stock)\b", text):
        return True
    return None


def _condition(soup):
    text = _text(
        soup.select_one(
            "#buybox-condition, #condition-value, #newAccordionRow .condition"
        )
    ).casefold()
    for key, pattern in {
        "usato": r"usato|used",
        "ricondizionato": r"ricondizionato|renewed|refurbished",
        "nuovo": r"nuovo|new",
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


def parse_product(html: str, asin: str, country: str) -> dict:
    soup = BeautifulSoup(html, "html.parser")
    if soup.select_one(
        '#captchacharacters, #ap_email, #ap_password, form[name="signIn"], form[action*="validateCaptcha"]'
    ) or re.search(
        r"robot check|captcha|ci dispiace|amazon sign-in|amazon accedi",
        _text(soup.title),
        re.IGNORECASE,
    ):
        raise ValueError(
            "Amazon richiede accesso o verifica, oppure ha bloccato la richiesta"
        )
    _check_asin(soup, asin)
    title = _text(soup.select_one("#productTitle"))
    if not title:
        raise ValueError("Titolo Amazon mancante")
    variants = [
        _text(node)
        for node in soup.select(
            '[id^="variation_"] .selection, #twister .selection, #twister-plus-inline-twister .selection, [id^="inline-twister-expanded-dimension-text-"]'
        )
        if _text(node)
    ]
    seller = soup.select_one("#sellerProfileTriggerId") or soup.select_one(
        "#merchantInfoFeature_feature_div .offer-display-feature-text"
    )
    return {
        "asin": asin,
        "titolo": title,
        "prezzo": _price(soup, country),
        "valuta": REGIONS[country].currency,
        "venditore": _text(seller) or None,
        "variante": " / ".join(dict.fromkeys(variants)) or None,
        "disponibile": _availability(soup),
        "condizione": _condition(soup),
        "consegna": _delivery(soup),
    }
