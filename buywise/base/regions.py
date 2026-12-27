import os
import re
import tomllib
from dataclasses import dataclass
from pathlib import Path

from dotenv import load_dotenv


@dataclass(frozen=True)
class Region:
    currency: str
    amazon: str = ""
    vinted: str = ""
    subito: str = ""
    trovaprezzi: str = ""
    keepa_id: int | None = None


def load_config(path: Path):
    with path.open("rb") as file:
        config = tomllib.load(file)
    if (
        config["keepa_api_host"] != "api.keepa.com"
        or config["keepa_web_host"] != "keepa.com"
    ):
        raise ValueError("Host Keepa non autorizzato")
    for site, search in config["search"].items():
        if not re.fullmatch(r"/[a-zA-Z0-9_./-]*", search["path"]):
            raise ValueError("Percorso di ricerca non valido")
        for region in config["regions"].values():
            if site in region and not re.fullmatch(
                r"(?:[a-z0-9-]+\.)+[a-z]{2,}", region[site]
            ):
                raise ValueError(f"Dominio non valido per {site}")
    return config


# Impostazioni personali, valide per server, avvisi e carrello. Docker usa il proprio .env.
HOME = Path(os.getenv("BUYWISE_DATA_DIR") or Path.home() / ".buywise")
load_dotenv(HOME / ".env")
CUSTOM = HOME / "domains.toml"
CONFIG = load_config(
    CUSTOM if CUSTOM.is_file() else Path(__file__).parents[1] / "domains.toml"
)
REGIONS = {key: Region(**row) for key, row in CONFIG["regions"].items()}
COUNTRY = (os.getenv("BUYWISE_COUNTRY") or CONFIG["country"]).upper()
if COUNTRY not in REGIONS:
    raise ValueError("Paese non configurato in domains.toml")
COUNTRIES = {}
SITES = {}
for site, search in CONFIG["search"].items():
    if site == "trovaprezzi" and os.getenv("BUYWISE_TROVAPREZZI") != "1":
        continue
    code = (os.getenv(site.upper() + "_COUNTRY") or COUNTRY).upper()
    if code not in REGIONS:
        raise ValueError(f"Paese non configurato per {site}")
    host = getattr(REGIONS[code], site)
    if host:
        COUNTRIES[site] = code
        SITES[site] = ("https://" + host + search["path"], search["param"])


def parse_money(text: str, country: str) -> int:
    currency = REGIONS[country].currency
    markers = {
        "EUR": r"€|EUR",
        "USD": r"US\$|USD|\$",
        "GBP": r"GBP|£",
        "CAD": r"CAD|CA?\$|\$",
        "AUD": r"AUD|AU?\$|\$",
    }[currency]
    raw = "".join(text.split())
    number = r"[0-9][0-9.,]*"
    match = re.fullmatch(rf"(?:{markers})({number})|({number})(?:{markers})", raw)
    if not match:
        raise ValueError("Valuta o prezzo non riconosciuto")
    value = match[1] or match[2]
    sep, decimal = (".", ",") if currency == "EUR" else (",", ".")
    if not re.fullmatch(
        rf"(?:\d+|\d{{1,3}}(?:{re.escape(sep)}\d{{3}})+)(?:{re.escape(decimal)}\d{{2}})?",
        value,
    ):
        raise ValueError("Formato prezzo non valido")
    whole, _, fraction = value.replace(sep, "").partition(decimal)
    return int(whole) * 100 + int(fraction or 0)
