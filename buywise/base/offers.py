import re
from datetime import date, datetime
from typing import Annotated, Literal
from zoneinfo import ZoneInfo

from pydantic import BaseModel, ConfigDict, Field, HttpUrl, WrapValidator

Money = Annotated[int, Field(ge=0, strict=True)]
Condition = Literal["nuovo", "usato", "ricondizionato"]
AMOUNT = r"(?:\d{1,3}(?:\.\d{3})+|\d+)(?:[.,]\d{2})?"


def cents(value: str) -> int:
    value = value.replace("€", "").strip()
    if not re.fullmatch(AMOUNT, value):
        raise ValueError("Prezzo ambiguo")
    if "," in value or re.fullmatch(r"\d{1,3}(?:\.\d{3})+", value):
        value = value.replace(".", "").replace(",", ".")
    whole, _, fraction = value.partition(".")
    return int(whole) * 100 + int(fraction or 0)


CONDIZIONE_IGNOTA = "condizione non dichiarata"


def oggi() -> date:
    return datetime.now(ZoneInfo("Europe/Rome")).date()


# Errori di una riga con un formato inatteso. ValidationError è un ValueError.
ILLEGGIBILE = (AttributeError, IndexError, KeyError, TypeError, ValueError)


def per_riga(leggi, righe, scarti=None):
    """Legge le righe una per una: quella rotta si salta e finisce in scarti, le altre
    restano. leggi restituisce None per ciò che non è un annuncio."""
    for riga in righe:
        try:
            item = leggi(riga)
        except ILLEGGIBILE as errore:
            if scarti is not None:
                scarti.append(type(errore).__name__)
            continue
        if item:
            yield item


def _foto(value, handler):
    """Una foto non valida toglie solo la foto, non l'annuncio."""
    try:
        return handler(value)
    except ValueError:
        return None


class Offer(BaseModel):
    model_config = ConfigDict(extra="forbid")
    titolo: str
    url: HttpUrl
    valuta: Literal["EUR", "USD", "CAD", "AUD", "GBP"] = "EUR"
    prezzo: Money
    condizione: Condition | None = None
    dettagli: str = ""
    commissioni: Money | None = None
    spedizione: Money | None = None
    consegna_entro: date | None = None
    disponibile: bool | None = None
    variante: str | None = None
    marca: str | None = None
    taglia: str | None = None
    venditore: str | None = None
    spedizione_da: Money | None = None
    spedizione_stimata: Money | None = None
    spedizione_nota: str | None = None
    arrivo_min: date | None = None
    arrivo_max: date | None = None
    arrivo_fonte: Literal["dichiarato", "stimato"] | None = None
    arrivo_rapido: date | None = None
    foto: Annotated[HttpUrl | None, WrapValidator(_foto)] = None
    # Vero solo se il sito dice che l'oggetto non si spedisce, non se lo scrive il venditore.
    solo_ritiro: bool | None = None
    verifica: str | None = None
    # Frase che rivela un annuncio di sola foto o scatola. Uso interno, vedi rischi.py.
    civetta: str | None = Field(default=None, exclude=True)

    @property
    def minimo(self):
        shipping = self.spedizione_da if self.spedizione is None else self.spedizione
        return self.prezzo + (self.commissioni or 0) + (shipping or 0)

    @property
    def totale(self):
        if None not in (self.commissioni, self.spedizione):
            return self.minimo

    @property
    def totale_circa(self):
        """Totale indicativo, solo se il sito dà almeno un'indicazione sulla spedizione."""
        for shipping in (self.spedizione, self.spedizione_stimata, self.spedizione_da):
            if shipping is not None:
                return self.prezzo + (self.commissioni or 0) + shipping

    @property
    def entro(self):
        """Ultimo arrivo affidabile. Una stima non basta per rispettare una scadenza."""
        if self.consegna_entro is None and self.arrivo_fonte == "dichiarato":
            return self.arrivo_max
        return self.consegna_entro


def select(
    offers, condition=None, deadline=None, budget=None, variant=None, partial=False
):
    """Con partial il budget scarta solo le offerte il cui minimo noto lo supera."""
    offers = list(offers)
    currencies = {o.valuta for o in offers}
    if len(currencies) > 1:
        raise ValueError("Valute diverse")
    valid, excluded = [], []
    for item in offers:
        reasons = []
        if item.disponibile is False:
            reasons.append("indisponibile")
        if condition and item.condizione != condition:
            known = item.condizione is not None
            reasons.append("condizione diversa" if known else CONDIZIONE_IGNOTA)
        if deadline and (not item.entro or item.entro > deadline):
            reasons.append("consegna tardiva o ignota")
        elif deadline and item.entro < oggi():
            reasons.append("data di consegna già passata")
        if budget is not None:
            total = item.minimo if partial else item.totale
            if total is None or total > budget:
                reasons.append("totale oltre budget o ignoto")
        if variant and item.variante != variant:
            reasons.append("variante diversa o ignota")
        if reasons:
            excluded.append({"url": str(item.url), "motivi": reasons})
        else:
            valid.append(
                dict(
                    **item.model_dump(mode="json"),
                    minimo=item.minimo,
                    totale=item.totale,
                    totale_circa=item.totale_circa,
                )
            )
    valid.sort(key=lambda x: (x["totale"] is None, x["minimo"]))
    return {
        "unita": "centesimi " + next(iter(currencies), "EUR"),
        "offerte": valid,
        "escluse": excluded,
    }
