"""Taglie ricordate, conversioni e confronto delle misure in cm.

Le etichette non sono precise: lo stesso numero cambia per sistema, marca ed epoca.
La conversione serve solo a scartare le taglie lontane. Un capo è "probabile" solo
se le sue misure in cm sono vicine a quelle di un capo che all'utente sta bene.
"""

import json
import os
import re
import tempfile
import time
from functools import wraps
from pathlib import Path
from typing import Annotated, Literal

from pydantic import Field

from buywise.base import freno
from buywise.ricerca.markets import detail
from buywise.vestiti.palette import STAGIONI, Stagione

ATTESA = 5  # Secondi al massimo in coda per salvare le preferenze.
Capo = Literal[
    "jeans",
    "pantaloni",
    "tute",
    "maglie",
    "camicie",
    "giacche",
    "abiti",
    "gonne",
    "scarpe",
]
Misura = Literal[
    "vita", "fianchi", "cavallo", "coscia", "interna", "fondo",
    "spalle", "petto", "manica", "lunghezza",
]  # fmt: skip
Misure = dict[Misura, Annotated[float, Field(ge=5, le=200)]]
Testo = Annotated[str, Field(min_length=1, max_length=40)]
Voci = Annotated[list[Testo], Field(min_length=1, max_length=20)]

# Giro vita in pollici (W) a cui corrisponde ogni taglia, usato come scala comune.
# Fonti lette il 27/12/2026: tabelle Hugo Boss, Urban Outfitters, The North Face e
# Zara, più le etichette di circa 2000 annunci Vinted. Le tabelle non coincidono:
# un IT 48 da uomo va da W32 a W35 secondo la marca.
UOMO_IT = {
    42: (26, 28), 44: (28, 30), 46: (30, 32), 48: (32, 33), 50: (34, 35),
    52: (36, 37), 54: (38, 39), 56: (40, 41), 58: (42, 43), 60: (44, 45),
}  # fmt: skip
# Zara, Bershka e Pull&Bear: EUR 44 è una W34, non una IT 44.
UOMO_EUR = {
    34: (27, 28), 36: (28, 29), 38: (29, 30), 40: (30, 31), 42: (32, 33),
    44: (34, 35), 46: (36, 36), 48: (38, 38), 50: (40, 40),
}  # fmt: skip
DONNA_IT = {
    36: (24, 24), 38: (25, 26), 40: (26, 27), 42: (28, 29), 44: (29, 31),
    46: (31, 32), 48: (33, 34), 50: (35, 36), 52: (37, 38),
}  # fmt: skip
LETTERE = {
    "uomo": {
        "XS": (27, 28), "S": (29, 31), "M": (31, 33), "L": (34, 36),
        "XL": (36, 38), "XXL": (39, 42),
    },
    "donna": {
        "XXS": (23, 24), "XS": (24, 26), "S": (26, 28), "M": (28, 30),
        "L": (31, 33), "XL": (33, 35), "XXL": (35, 37),
    },
}  # fmt: skip
# Distanza in pollici oltre la quale una taglia convertita è troppo lontana.
LONTANA = {"uomo": 3, "donna": 2}

# Un numero con la sua mezza taglia: "42.5" non va mai letto come 42.
_N = r"(\d{2}(?:[.,][357])?)(?![.,]?\d)"
_PRIMA = r"(?<![\d.,])"
PREFISSI = {
    "IT": (rf"\bITA?\s?{_N}", rf"{_PRIMA}{_N}\s?(?:ITA?|italian[ao])\b"),
    "EU": (rf"\bEUR?\s?{_N}", rf"{_PRIMA}{_N}\s?EUR?\b"),
    "FR": (rf"\bFR\s?{_N}",),
    # Amazon scrive "32W / 30L", con la lettera dopo il numero.
    "W": (
        r"\bW\s?(2[3-9]|[345]\d)(?!\d)",
        r"\b(2[3-9]|[345]\d)\s?W\b",
        r"\bUSA?\s?([2-4]\d)\b",
    ),
    "L": (r"(?:\b|\d)L\s?(\d{2})\b", r"\b([23]\d)\s?L\b"),
}
# Le scarpe adidas usano i terzi: un 44 2/3 non è un 44.
FRAZIONI = {"1/3": ".3", "⅓": ".3", "1/2": ".5", "½": ".5", "2/3": ".7", "⅔": ".7"}
_FRAZIONE = re.compile(r"\b(\d{2})\s*(1/3|1/2|2/3|[⅓½⅔])(?!\d)")
VICINA = "taglia diversa ma vicina"
COMPATIBILE = "compatibile secondo la conversione"
SENZA_LUNGHEZZA = "vita giusta, lunghezza della gamba non dichiarata"
DISCORDI = "etichetta e titolo indicano taglie diverse"
DICITURA = r"\b(?:taglia|tg\.?|size|talla|taille|numero)\s*:?\s*(\S+)"


# Un importo non è una taglia: "42,50 €", "EUR 42,50", "42.50 EU", "€ 42".
IMPORTI = re.compile(
    r"(?:€|\bEUR?\b)\s?\d+[.,]\d{2}(?!\d)|€\s?\d+(?:[.,]\d)?"
    r"|(?<![\d.,])\d+(?:[.,]\d{1,2})?\s?(?:€|euro\b)"
    r"|(?<![\d.,])\d+[.,]\d{2}\s?EUR?\b|(?<![\d.,])\d+\.\d{2}(?!\d)",
    re.IGNORECASE,
)


def leggi(testo, titolo=False):
    """Taglie dichiarate, per sistema. In un titolo i numeri nudi e le lettere
    contano solo dopo una dicitura come "taglia"."""
    testo = IMPORTI.sub(" ", " ".join(testo.split()))
    testo = _FRAZIONE.sub(
        lambda m: m[1] + FRAZIONI[m[2]],
        testo,
    )
    testo = re.sub(r"\b(\d{2})\s*[xX/]\s*(\d{2})\b", r"W\1 L\2", testo)
    trovate = {}
    for sistema, forme in PREFISSI.items():
        for forma in forme:
            for numero in re.findall(forma, testo, re.IGNORECASE):
                trovate.setdefault(sistema, set()).add(numero.replace(",", "."))
            testo = re.sub(forma, " ", testo, flags=re.IGNORECASE)
    if titolo:
        testo = " ".join(re.findall(DICITURA, testo, re.IGNORECASE))
    for numero in re.findall(r"(?<!\d)\d{2}(?:[.,][357])?(?!\d)", testo):
        # Da 24 a 33 è la vita dei jeans. Da 34 in su può essere W, IT o EUR.
        sistema = "W" if 24 <= float(numero.replace(",", ".")) <= 33 else "numero"
        trovate.setdefault(sistema, set()).add(numero.replace(",", "."))
    lettere = {
        re.sub(r"^(\d)X", lambda m: "X" * int(m[1]), s.upper())
        for s in re.findall(r"\b(?:\dX|X{0,4})[SL]\b|\bM\b", testo, re.IGNORECASE)
    }
    if lettere:
        trovate["lettera"] = lettere
    return trovate


def _intervalli(sistema, valore, genere):
    """Vite possibili per una taglia. Più di una se il numero è ambiguo."""
    if sistema == "lettera":
        possibili = [LETTERE[genere].get(valore)]
    elif sistema == "L":
        return []
    else:
        numero = int(float(valore))
        vita = (numero, numero) if 23 <= numero <= 50 else None
        if sistema == "W":
            possibili = [vita]
        elif genere == "uomo":
            possibili = {
                "IT": [UOMO_IT.get(numero)],
                "EU": [UOMO_EUR.get(numero), UOMO_IT.get(numero)],
                "numero": [vita, UOMO_IT.get(numero), UOMO_EUR.get(numero)],
            }.get(sistema, [])
        else:
            # Le francesi valgono come le europee o una misura in meno.
            europee = DONNA_IT.get(numero + 4)
            possibili = {
                "IT": [DONNA_IT.get(numero)],
                "EU": [europee],
                "FR": [europee, DONNA_IT.get(numero + 2)],
                "numero": [vita, DONNA_IT.get(numero), europee],
            }.get(sistema, [])
    return [p for p in possibili if p]


def _scarto(voluta, altra):
    """Pollici tra due intervalli. Positivo se l'altra taglia è più grande."""
    if altra[0] > voluta[1]:
        return altra[0] - voluta[1]
    if altra[1] < voluta[0]:
        return altra[1] - voluta[0]
    return 0


def _scarti(volute, dichiarate, genere):
    return [
        _scarto(a, b)
        for sistema, valori in volute.items()
        for valore in valori
        for a in _intervalli(sistema, valore, genere)
        for altro, numeri in dichiarate.items()
        for numero in numeri
        for b in _intervalli(altro, numero, genere)
    ]


def _lontane(volute, dichiarate, generi):
    """Vero se nessuna lettura possibile della taglia si avvicina a quella voluta."""
    esiti = []
    for genere in generi:
        scarti = _scarti(volute, dichiarate, genere)
        esiti.append(bool(scarti) and min(map(abs, scarti)) >= LONTANA[genere])
    return all(esiti)


def _numeri_scarpe(taglie):
    return {
        n
        for s, valori in taglie.items()
        if s in ("numero", "EU", "W", "IT")
        for n in valori
    }


def _frazioni_titolo(titolo):
    # Una frazione isolata è un indizio di conflitto, mai una conferma da sola.
    return {
        m[1] + FRAZIONI[m[2]]
        for m in _FRAZIONE.finditer(titolo)
        if not titolo[m.end() : m.end() + 1].isalnum()
        # In "44 2/3 UK 10" UK introduce la misura successiva.
        and not re.search(
            r"\b(?:UK|USA?|JP|CM)\s*:?\s*$", titolo[: m.start()], re.IGNORECASE
        )
        and not re.match(r"\s*cm\b", titolo[m.end() :], re.IGNORECASE)
    }


def avviso_misura_scarpe(taglie, titolo):
    richieste = set().union(*(_numeri_scarpe(leggi(t)) for t in taglie))
    indicate = _numeri_scarpe(leggi(titolo, titolo=True)) | _frazioni_titolo(titolo)
    if not richieste or not indicate:
        return None
    if len(indicate) > 1:
        return "multiple"
    return "diversa" if richieste.isdisjoint(indicate) else None


def confronta_taglie(voluta, etichetta, titolo="", genere=None, scarpe=False):
    """Esito e motivo. True se la stessa taglia è dichiarata senza dubbi, False se è
    lontana, None se va verificata."""
    volute = leggi(voluta)
    fonti = [leggi(etichetta or ""), leggi(titolo, titolo=True)]
    # Su Vinted "IT 42 | W32" è una W32 da uomo. Una vera IT 42 è molto più piccola.
    coppia = re.search(r"\bIT\s?(\d{2})\s*\|\s*W", etichetta or "")
    if coppia:
        fonti[0].pop("IT")
    fonti = [f for f in fonti if f.keys() - {"L"} or f.get("L")]
    dichiarate = {}
    for fonte in fonti:
        for sistema, valori in fonte.items():
            dichiarate[sistema] = dichiarate.get(sistema, set()) | valori
    if scarpe:
        nostri, loro = _numeri_scarpe(volute), _numeri_scarpe(dichiarate)
        if not nostri or not loro:
            return None, "numero non dichiarato"
        if nostri & loro and _frazioni_titolo(titolo) - nostri:
            return None, DISCORDI
        uguali = [bool(nostri & n) for fonte in fonti if (n := _numeri_scarpe(fonte))]
        if any(uguali):
            return (True, "stesso numero") if all(uguali) else (None, DISCORDI)
        scarto = min(abs(float(a) - float(b)) for a in nostri for b in loro)
        return False, VICINA if scarto <= 0.5 else "numero diverso"
    if "L" in volute and "L" in dichiarate and not volute["L"] & dichiarate["L"]:
        return False, "lunghezza diversa"
    # Ogni fonte che usa lo stesso sistema dell'utente deve confermare la taglia.
    discordi = any(
        comuni and not any(volute[s] & fonte[s] for s in comuni)
        for fonte in fonti
        for comuni in (
            (volute.keys() & fonte.keys()) - {"L"},
            volute.keys() & fonte.keys() & {"L"},
        )
    )
    fonti = [f for f in fonti if f.keys() - {"L"}]
    if not fonti:
        return None, "taglia non dichiarata"
    generi = [genere] if genere else list(LONTANA)
    lontane = [_lontane(volute, fonte, generi) for fonte in fonti]
    comuni = (volute.keys() & dichiarate.keys()) - {"L"}
    uguale = any(volute[s] & dichiarate[s] for s in comuni)
    if comuni and not uguale:
        return False, "taglia diversa" if all(lontane) else VICINA
    # Un numero senza sistema combacia con lo stesso numero italiano.
    uguale = uguale or bool(
        volute.get("numero", set()) & dichiarate.get("IT", set())
        or volute.get("IT", set()) & dichiarate.get("numero", set())
        and genere != "uomo"
    )
    if uguale:
        if discordi or any(lontane):
            return None, DISCORDI
        if "L" in volute and "L" not in dichiarate:
            return None, SENZA_LUNGHEZZA
        return True, "stessa taglia"
    if coppia and coppia[1] in volute.get("IT", set()) and lontane[0]:
        return (
            None,
            f"Vinted scrive {etichetta}, di solito molto più grande di una IT {coppia[1]}",
        )
    if all(lontane):
        return False, "taglia lontana dopo la conversione"
    scarti = [s for g in generi for fonte in fonti for s in _scarti(volute, fonte, g)]
    if not scarti:
        return None, "taglia non convertibile"
    if any(lontane):
        return None, DISCORDI
    vicino = min(scarti, key=abs)
    if vicino == 0:
        return None, COMPATIBILE
    return None, "forse più " + ("grande" if vicino > 0 else "piccola")


def priorita(esito, motivo):
    """Ordina dal segno più affidabile al meno affidabile."""
    if esito is False:
        return 4 if motivo == VICINA else 5
    if esito or motivo in (COMPATIBILE, SENZA_LUNGHEZZA):
        return 0 if esito else 1
    return 2 if motivo.startswith("taglia non") else 3


# Nome della misura, come la scrivono i venditori. L'ordine conta: "interno gamba"
# e "cavallo posteriore" vanno riconosciuti prima di "cavallo".
ETICHETTE = [
    (None, r"cavallo (?:posteriore|dietro)|back rise|lunghezza (?:lato )?estern[ao]"),
    ("interna", r"(?:lunghezza )?intern[ao] (?:della )?gamba|gamba interna|cavallo interno"
     r"|lunghezza intern[ao]|inseam"),
    ("cavallo", r"cavallo|front rise|\brise\b"),
    ("fondo", r"fondo|(?:larghezza )?caviglia|\borlo\b|leg opening|\bhem\b"),
    ("coscia", r"coscia|thigh"),
    ("fianchi", r"fianchi|bacino|\bhips?\b"),
    ("vita", r"girovita|giro vita|\bvita\b|\bwaist\b"),
    ("petto", r"(?:da )?ascell[ae] (?:ad?|e) ascell[ae]|ascelle|petto|torace|pit to pit|\bchest\b"),
    ("spalle", r"spall[ae]|shoulders?"),
    ("manica", r"manic(?:a|he)|sleeves?"),
    ("lunghezza", r"lunghezza|\blength\b"),
]  # fmt: skip
NOMI = "|".join(forma for _, forma in ETICHETTE)
RIGA = re.compile(
    rf"(?P<nome>{NOMI})"
    # Fino al numero solo parole di contorno, mai un'altra misura o una taglia.
    rf"(?P<mezzo>(?:\([^)\n]{{0,45}}\)|(?!{NOMI}|\b(?:taglia|tg|size|it|eur?|w)\b)[^\d\n(;,]){{0,40}}?)"
    r"(?P<uno>\d{1,3}(?:[.,]\d{1,2})?)(?:\s?[-–/]\s?(?P<due>\d{1,3}(?:[.,]\d{1,2})?))?"
    r"(?!\d)\s*(?P<cm>cm|centimetri)?",
    re.IGNORECASE,
)
# Oltre questo valore in cm la misura è un giro intero, non il capo steso.
GIRO = {"vita": 62, "fianchi": 75, "coscia": 45, "petto": 80}


def leggi_misure(testo):
    """Misure in cm del capo steso in piano, lette dalla descrizione."""
    misure = {}
    for riga in RIGA.finditer(testo):
        nome = next(
            n
            for n, forma in ETICHETTE
            if re.fullmatch(forma, riga["nome"], re.IGNORECASE)
        )
        contorno = riga["mezzo"]
        if nome is None or not (riga["cm"] or ":" in contorno or "cm" in contorno):
            continue
        valori = [float(v.replace(",", ".")) for v in (riga["uno"], riga["due"]) if v]
        valore = sum(valori) / len(valori)
        if nome == "cavallo" and valore > 50:
            nome = "interna"
        prima = testo[max(0, riga.start() - 16) : riga.start()].casefold()
        intero = "giro" in riga["nome"].casefold() or "circonferenza" in prima
        if intero and nome in GIRO or valore > GIRO.get(nome, 999):
            valore /= 2
        if 5 <= valore <= 200:
            misure.setdefault(nome, round(valore, 1))
    return misure


# Scarto in cm sul capo steso entro cui la misura combacia, e oltre cui è lontana.
# Sono soglie prudenti scelte per BuyWise, non uno standard.
TOLLERANZE = {
    "vita": (1.5, 3), "fianchi": (2, 4), "cavallo": (2, 4), "coscia": (1.5, 4),
    "interna": (3, 8), "fondo": (3, 8), "spalle": (1.5, 4), "petto": (2, 5),
    "manica": (2, 5), "lunghezza": (4, 10),
}  # fmt: skip
SOTTO, SOPRA = ("jeans", "pantaloni", "tute"), ("maglie", "camicie", "giacche")
SERVONO = {
    **dict.fromkeys(SOTTO, ("vita", "cavallo", "coscia", "interna", "fondo")),
    **dict.fromkeys(SOPRA, ("spalle", "petto", "manica", "lunghezza")),
    "abiti": ("petto", "vita", "fianchi", "lunghezza"),
    "gonne": ("vita", "fianchi", "lunghezza"),
    "scarpe": (),
}
DESCRIZIONI = {
    "vita": "la vita", "fianchi": "i fianchi", "cavallo": "il cavallo davanti",
    "coscia": "la coscia", "interna": "l'interno gamba", "fondo": "il fondo gamba",
    "spalle": "le spalle", "petto": "il petto da ascella ad ascella",
    "manica": "la manica", "lunghezza": "la lunghezza totale",
}  # fmt: skip


def confronta_misure(capo, mie, sue):
    """Giudizio dalle misure in cm. None se non bastano per dire qualcosa."""
    differenze, vicine, lontane = {}, [], []
    for nome in SERVONO[capo]:
        if nome in mie and nome in sue:
            scarto = round(sue[nome] - mie[nome], 1)
            differenze[nome] = scarto
            stretta, larga = TOLLERANZE[nome]
            if abs(scarto) <= stretta:
                vicine.append(nome)
            elif abs(scarto) > larga:
                lontane.append(nome)
    if lontane:
        # Lunghezza e fondo cambiano lo stile o si accorciano, non impediscono di entrarci.
        decisive = set(lontane) - {"interna", "fondo", "lunghezza", "manica"}
        return "improbabile" if decisive else "da verificare", differenze
    principale = SERVONO[capo][:1] if capo not in SOPRA else ("petto",)
    if (
        principale
        and principale[0] in vicine
        and len(vicine) >= 2
        and len(vicine) == len(differenze)
    ):
        return "probabile", differenze
    return ("da verificare" if differenze else None), differenze


def domanda_venditore(capo, mancanti):
    if capo == "scarpe":
        return "Ciao! Quanto misura la soletta interna in cm? Grazie!"
    elenco = [DESCRIZIONI[n] for n in mancanti]
    testo = " e ".join(
        [", ".join(elenco[:-1]), elenco[-1]] if len(elenco) > 1 else elenco
    )
    return f"Ciao! Mi diresti in cm, con il capo steso in piano, {testo}? Grazie!"


def _file():
    cartella = os.getenv("BUYWISE_DATA_DIR", "").strip()
    return (
        Path(cartella) if cartella else Path.home() / ".buywise"
    ) / "preferenze.json"


def _una_alla_volta(funzione):
    """Claude e Codex possono salvare insieme: senza turno l'ultimo cancellerebbe i dati
    dell'altro. Il blocco è su un file a parte, perché le preferenze vengono sostituite."""

    @wraps(funzione)
    def protetta(*args, **kwargs):
        percorso = _file().with_name("preferenze.lock")
        try:
            percorso.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            if not percorso.exists():
                percorso.touch(mode=0o600)
                if freno.in_docker():
                    percorso.chmod(0o666)
            file = percorso.open("r+")
        except OSError as errore:
            raise ValueError(
                "Non riesco a salvare le preferenze su questo computer"
            ) from errore
        with file:
            scadenza = time.monotonic() + ATTESA
            while not freno._prendi(file):
                if time.monotonic() >= scadenza:
                    raise ValueError("Preferenze in uso da un'altra app. Riprova")
                time.sleep(0.05)
            return funzione(*args, **kwargs)

    return protetta


def _carica():
    try:
        dati = json.loads(_file().read_text())
    except FileNotFoundError:
        return {}
    except (OSError, ValueError) as errore:
        raise ValueError("Le preferenze salvate non sono leggibili") from errore
    if not isinstance(dati, dict):
        raise ValueError("Le preferenze salvate non sono leggibili")
    return dati


def _scrivi(dati):
    percorso = _file()
    try:
        percorso.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        # Il file temporaneo nasce leggibile solo dall'utente e sostituisce il vecchio in un colpo solo.
        with tempfile.NamedTemporaryFile(
            "w", dir=percorso.parent, delete=False
        ) as file:
            json.dump(dati, file, ensure_ascii=False, indent=2)
        if freno.in_docker():
            # Nel volume Docker l'utente cambia se si attiva il carrello.
            os.chmod(file.name, 0o644)
        os.replace(file.name, percorso)
    except OSError as errore:
        raise ValueError(
            "Non riesco a salvare le preferenze su questo computer"
        ) from errore


def mie_preferenze() -> dict[str, object]:
    """Ciò che l'utente ha chiesto di ricordare: taglie, misure, vestibilità, colori e materiali
    preferiti per capo, palette personale e Amazon Prime.
    colori e materiali di un capo sono i suoi preferiti: trova_capi usa da solo quello salvato, se
    è uno. palette: proponi i consigliati quando non ha scelto un colore, senza imporli.
    Chiamala prima di chiedere una taglia. Se stato è "da_chiedere" proponi una volta sola di
    ricordarle: «Posso ricordare le tue taglie, così non te le richiedo. Che taglia porti di
    jeans, maglie, giacche e scarpe, e di che marca? Ti piacciono aderenti o larghi?». Per
    essere più precisi servono le misure in cm di un capo che gli sta bene, steso in piano.
    Se rifiuta usa salva_preferenze con non_chiedere=true. Non usarle se compra per altri."""
    dati = _carica()
    if any(c.get("taglie") or c.get("misure") for c in dati.get("capi", {}).values()):
        return {"stato": "salvate", **dati}
    return {
        "stato": "non_chiedere" if dati.get("non_chiedere") else "da_chiedere",
        **dati,
    }


@_una_alla_volta
def salva_preferenze(
    capo: Capo | None = None,
    taglia: Testo | None = None,
    marca: Testo | None = None,
    misure: Misure | None = None,
    vestibilita: Literal["aderente", "regolare", "larga"] | None = None,
    genere: Literal["uomo", "donna"] | None = None,
    prime: bool | None = None,
    colori: Voci | None = None,
    materiali: Voci | None = None,
    non_proporre: Voci | None = None,
    dimentica: Voci | None = None,
    palette: Stagione | None = None,
    palette_consigliati: Voci | None = None,
    palette_evita: Voci | None = None,
    non_chiedere: bool = False,
) -> dict[str, object]:
    """Ricorda sul computer dell'utente ciò che ha detto di sé, un capo per volta.
    Usala solo se l'utente ha accettato di farsele ricordare. Non dedurre nulla da foto o annunci.
    taglia: scrivila con il sistema, es. "IT 48", "W32 L32", "EUR 42", "M". Se l'utente dice un
    numero ambiguo, come 34 o 48, chiedi se è italiana, EUR o la vita in pollici.
    marca: quella a cui si riferisce la taglia. Una nuova taglia sostituisce quella della stessa marca.
    misure: in cm, di un capo che gli sta bene steso in piano. Per jeans e pantaloni vita, cavallo
    (davanti), coscia, interna (interno gamba) e fondo. Per maglie, camicie e giacche spalle,
    petto (da ascella ad ascella), manica e lunghezza. La vita è metà del giro.
    prime: se ha un abbonamento Amazon Prime.
    colori, materiali: preferiti per quel capo, si aggiungono a quelli salvati. non_proporre: colori
    o materiali che non vuole salvare, così non glielo chiedi più. dimentica: toglie dai preferiti.
    palette: la stagione, dopo consiglia_palette o se la conosce già. palette_consigliati e
    palette_evita: l'elenco completo, solo se l'utente corregge i colori."""
    voci = {"colori": colori, "materiali": materiali, "non_proporre": non_proporre}
    if (
        taglia or marca or misure or vestibilita or dimentica or any(voci.values())
    ) and not capo:
        raise ValueError("Indica a quale capo si riferisce")
    if marca and not taglia:
        raise ValueError("Indica la taglia per questa marca")
    if taglia and not leggi(taglia):
        raise ValueError(
            "Taglia non riconosciuta, scrivila per esempio come IT 48, W32 o M"
        )
    for nome, valore in (misure or {}).items():
        if valore > GIRO.get(nome, 999):
            raise ValueError(
                f"{nome}: serve la misura del capo steso, cioè metà del giro"
            )
    tavolozza = {"consigliati": palette_consigliati, "evita": palette_evita}
    if not (
        taglia or misure or vestibilita or genere or non_chiedere or dimentica
        or palette or any(tavolozza.values()) or any(voci.values()) or prime is not None
    ):  # fmt: skip
        raise ValueError("Nessun dato da ricordare")
    dati = _carica()
    if non_chiedere or taglia or misure:
        dati["non_chiedere"] = non_chiedere
    if genere:
        dati["genere"] = genere
    if prime is not None:
        dati["prime"] = prime
    if palette:
        dati["palette"] = {"stagione": palette, **STAGIONI[palette]}
    for nome, valori in tavolozza.items():
        if valori:
            dati.setdefault("palette", {})[nome] = valori
    if capo:
        scheda = dati.setdefault("capi", {}).setdefault(capo, {})
        if taglia:
            altre = [
                t for t in scheda.get("taglie", [])
                if t.get("marca", "").casefold() != (marca or "").casefold()
            ]  # fmt: skip
            scheda["taglie"] = [
                *altre,
                {"taglia": taglia, **({"marca": marca} if marca else {})},
            ]
        if misure:
            scheda["misure"] = scheda.get("misure", {}) | misure
        if vestibilita:
            scheda["vestibilita"] = vestibilita
        tolti = {_radice(v) for v in dimentica or []}
        for nome, valori in voci.items():
            nuovi = {_radice(v): v for v in [*scheda.get(nome, []), *(valori or [])]}
            # Ciò che si salva adesso annulla un vecchio rifiuto.
            if nome == "non_proporre":
                tolti = {_radice(v) for v in (colori or []) + (materiali or [])}
            scheda[nome] = [v for radice, v in nuovi.items() if radice not in tolti]
            if not scheda[nome]:
                del scheda[nome]
    _scrivi(dati)
    return mie_preferenze()


@_una_alla_volta
def cancella_preferenze(
    capo: Capo | None = None, solo_palette: bool = False
) -> dict[str, object]:
    """Cancella le preferenze di un capo, solo la palette, oppure tutto se non indichi nulla."""
    if solo_palette:
        dati = _carica()
        if dati.pop("palette", None):
            _scrivi(dati)
    elif capo is None:
        _file().unlink(missing_ok=True)
    else:
        dati = _carica()
        if dati.get("capi", {}).pop(capo, None) is not None:
            _scrivi(dati)
    return mie_preferenze()


def _radice(voce):
    """ "bianco", "Bianca" e "bianchi" sono la stessa preferenza."""
    return re.sub(r"(?:h?[aeiou])\b", "", voce.casefold().strip())


NOMI_CAPI = {
    "jeans": "i jeans", "pantaloni": "i pantaloni", "tute": "i pantaloni della tuta",
    "maglie": "le maglie", "camicie": "le camicie", "giacche": "le giacche",
    "abiti": "i vestiti", "gonne": "le gonne", "scarpe": "le scarpe",
}  # fmt: skip


def usa_preferenze(capo, colore, materiale):
    """Colore e materiale da cercare, quelli presi dai preferiti e una proposta di salvarne uno.
    "qualsiasi" ignora i preferiti per questa ricerca."""
    try:
        scheda = _carica().get("capi", {}).get(capo, {}) if capo else {}
    except ValueError:
        capo, scheda = None, {}
    scelti, usate, proposta = {}, {}, None
    for nome, elenco, valore in (
        ("materiale", "materiali", materiale),
        ("colore", "colori", colore),
    ):
        salvati = scheda.get(elenco, [])
        if valore and valore.casefold().strip() == "qualsiasi":
            valore = None
        elif not valore and len(salvati) == 1:
            valore = usate[nome] = salvati[0]
        elif valore and capo and not proposta:
            noti = {_radice(v) for v in [*salvati, *scheda.get("non_proporre", [])]}
            if _radice(valore) not in noti:
                proposta = {
                    "domanda": f"Vuoi che ricordi {valore} come {nome} preferito per "
                    f"{NOMI_CAPI[capo]}? Così non devi ripeterlo ogni volta.",
                    "se_si": f"salva_preferenze(capo={capo!r}, {elenco}=[{valore!r}])",
                    "se_no": f"salva_preferenze(capo={capo!r}, non_proporre=[{valore!r}])",
                }
        scelti[nome] = valore
    return scelti["colore"], scelti["materiale"], usate, proposta


def prime_salvato():
    """Se l'utente ha Prime, None se non lo ha detto."""
    try:
        return _carica().get("prime")
    except ValueError:
        return None


def _scheda(dati, capo):
    """Dati del capo. Jeans e pantaloni si sostituiscono a vicenda."""
    capi = dati.get("capi", {})
    simili = {"jeans": "pantaloni", "pantaloni": "jeans"}
    usato = capo if capo in capi else simili.get(capo)
    return usato, capi.get(usato, {})


async def valuta_taglia(
    capo: Capo,
    url: str | None = None,
    taglia_annuncio: Testo | None = None,
    misure_annuncio: Misure | None = None,
    marca: Testo | None = None,
    mia_taglia: Testo | None = None,
    genere: Literal["uomo", "donna"] | None = None,
) -> dict[str, object]:
    """Dice se un capo può andare bene all'utente: probabile, da verificare o improbabile.
    Usa le taglie ricordate, oppure mia_taglia e genere se l'utente li dice ora. Passa url per
    un annuncio Vinted o Subito, oppure la taglia e le misure lette altrove, anche nelle foto.
    genere è quello del capo e serve se non è tra i dati ricordati.
    Usala sui candidati migliori prima di consigliarli. Non dire mai che un capo va bene solo
    per la taglia: le conversioni cambiano per marca ed epoca. Se l'esito è "da verificare"
    parlane con l'utente, spiega cosa manca e proponi di mandare domanda_venditore."""
    if not (url or taglia_annuncio or misure_annuncio):
        raise ValueError("Serve il link, la taglia o le misure dell'annuncio")
    dati = _carica()
    genere = genere or dati.get("genere")
    usato, scheda = _scheda(dati, capo)
    taglie = scheda.get("taglie", [])
    if marca:
        stessa = [
            t for t in taglie if t.get("marca", "").casefold() == marca.casefold()
        ]
        taglie = stessa or taglie
    volute = [mia_taglia] if mia_taglia else [t["taglia"] for t in taglie]
    mie = scheda.get("misure", {})
    if not volute and not mie:
        return {
            "esito": "taglia_utente_mancante",
            "nota": "Chiedi che taglia porta di solito",
        }
    titolo, etichetta, sue = "", taglia_annuncio, {}
    if url:
        annuncio = await detail(url)
        titolo = annuncio["offerta"]["titolo"]
        etichetta = taglia_annuncio or annuncio["dichiarato"].get("taglia")
        descrizione = annuncio["offerta"]["dettagli"]
        sue = leggi_misure(descrizione)
        # Le taglie nella descrizione valgono come quelle nel titolo.
        titolo = f"{titolo}\n{descrizione}"
    sue |= misure_annuncio or {}
    esiti = [
        confronta_taglie(v, etichetta, titolo, genere, capo == "scarpe") for v in volute
    ]
    esito, motivo = min(esiti, key=lambda e: priorita(*e), default=(None, ""))
    giudizio, differenze = confronta_misure(capo, mie, sue)
    if giudizio is None:
        lontana = esito is False and motivo != VICINA
        giudizio = "improbabile" if lontana else "da verificare"
    elif giudizio == "probabile" and esito is False:
        motivo += ", ma le misure in cm sono vicine alle tue"
    mancanti = [n for n in SERVONO[capo] if n not in sue]
    risposta = {
        "esito": giudizio,
        "taglia_utente": volute,
        "taglia_annuncio": etichetta,
        "dalla_taglia": motivo,
        "misure_annuncio_cm": sue,
        "differenze_cm": differenze,
    }
    if usato and usato != capo and not mia_taglia:
        risposta["nota"] = f"Confronto fatto con i dati salvati per {usato}"
    if giudizio == "da verificare":
        if not mie and capo != "scarpe":
            risposta["misure_utente"] = (
                "Mancano le misure in cm di un capo che gli sta bene"
            )
        if capo == "scarpe" or mancanti:
            risposta["domanda_venditore"] = domanda_venditore(capo, mancanti)
    return {k: v for k, v in risposta.items() if v not in (None, "", {}, [])}
