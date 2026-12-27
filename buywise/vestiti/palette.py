"""Palette personale, secondo le quattro stagioni dell'armocromia.

L'assistente guarda il selfie nella chat e descrive ciò che vede. BuyWise non riceve la
foto: associa la descrizione a una stagione e conserva soltanto i colori. È un consiglio
di stile, non una misura: luce, filtri e trucco cambiano il risultato.
"""

from typing import Literal

Stagione = Literal["primavera", "estate", "autunno", "inverno"]

# Nomi che trova_capi riconosce. Consigliati: guide italiane lette il 27/12/2026
# (my-personaltrainer.it e dilei.it). Da evitare: dalle guide per primavera ed estate,
# per contrasto di sottotono per autunno e inverno.
STAGIONI = {
    "primavera": {
        "consigliati": [
            "corallo", "turchese", "verde", "giallo", "arancione", "albicocca",
            "beige", "azzurro",
        ],
        "evita": ["nero", "grigio"],
    },
    "estate": {
        "consigliati": ["azzurro", "lilla", "rosa", "grigio", "menta", "blu chiaro"],
        "evita": ["arancione", "senape", "nero"],
    },
    "autunno": {
        "consigliati": [
            "marrone", "senape", "arancione", "bordeaux", "verde militare",
            "verde scuro", "beige", "cachi",
        ],
        "evita": ["grigio", "lilla", "nero"],
    },
    "inverno": {
        "consigliati": ["nero", "bianco", "blu scuro", "grigio", "viola", "blu"],
        "evita": ["arancione", "senape", "beige"],
    },
}  # fmt: skip
# Sottotono, valore e intensità tipici di ogni stagione.
TRATTI = {
    "primavera": ("caldo", "chiaro", "alta"),
    "estate": ("freddo", "chiaro", "bassa"),
    "autunno": ("caldo", "scuro", "bassa"),
    "inverno": ("freddo", "scuro", "alta"),
}
FOTO = (
    "Per un risultato più attendibile: luce naturale, viso scoperto, niente filtri né "
    "trucco, capelli e occhi ben visibili."
)


def consiglia_palette(
    sottotono: Literal["caldo", "freddo", "incerto"],
    valore: Literal["chiaro", "scuro", "incerto"],
    intensita: Literal["alta", "bassa", "incerta"],
    foto_affidabile: bool,
) -> dict[str, object]:
    """Colori che valorizzano l'utente, a partire da un selfie che ha mandato per questo.
    Guarda tu la foto nella chat, BuyWise non la riceve. Descrivi solo occhi, capelli e pelle:
    sottotono: caldo se la pelle tende al dorato o al pesca, freddo se tende al rosa o all'oliva.
    valore: chiaro o scuro, nell'insieme di pelle, occhi e capelli.
    intensita: alta se i colori sono brillanti e contrastano, bassa se sono tenui e sfumati.
    foto_affidabile: false con filtri, trucco evidente, luce artificiale colorata o viso in ombra.
    Se un tratto non si vede bene scrivi incerto. Non dedurre altro sulla persona.
    Presentala come un consiglio da correggere, non come una certezza. Poi chiedi se vuole
    salvarla e usa salva_preferenze con palette. Se conosce già la sua stagione salva quella."""
    visti = (sottotono, valore, intensita)
    # Il sottotono pesa di più, poi il valore: sono i tratti che definiscono la stagione.
    punti = {
        nome: sum(peso * (a == b) for peso, a, b in zip((3, 2, 1), visti, tratti))
        for nome, tratti in TRATTI.items()
    }
    prima, seconda = sorted(punti, key=punti.get, reverse=True)[:2]
    sicura = foto_affidabile and visti == TRATTI[prima]
    risposta = {
        "palette": prima,
        **STAGIONI[prima],
        "sicurezza": "buona" if sicura else "bassa",
    }
    if not sicura:
        risposta["alternativa"] = {"palette": seconda, **STAGIONI[seconda]}
    if not foto_affidabile or {"incerto", "incerta"} & set(visti):
        risposta["foto"] = FOTO
    return risposta
