import re
from datetime import date
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, HttpUrl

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
    verifica: str | None = None

    @property
    def minimo(self):
        return self.prezzo + (self.commissioni or 0) + (self.spedizione or 0)

    @property
    def totale(self):
        if None not in (self.commissioni, self.spedizione):
            return self.minimo


def select(offers, condition=None, deadline=None, budget=None, variant=None):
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
            reasons.append("condizione diversa o ignota")
        if deadline and (not item.consegna_entro or item.consegna_entro > deadline):
            reasons.append("consegna tardiva o ignota")
        if budget is not None and (item.totale is None or item.totale > budget):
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
                )
            )
    valid.sort(key=lambda x: (x["totale"] is None, x["minimo"]))
    return {
        "unita": "centesimi " + next(iter(currencies), "EUR"),
        "offerte": valid,
        "escluse": excluded,
    }
