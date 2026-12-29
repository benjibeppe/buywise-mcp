"""Un solo freno per tutte le pagine Amazon aperte da BuyWise.

Claude, Codex, ricerche, schede, preventivi e carrello girano in processi diversi. Turno e
fermo stanno quindi in un file: si apre una pagina alla volta, con una pausa dalla fine della
precedente, e dopo una verifica anti-robot nessuno riprova, neppure dopo un riavvio.

Prima di aprire una pagina il file registra "in_corso", che vale come un fermo. Lo toglie
solo "libera", chiamata quando l'esito è noto e non è un rifiuto. Un'eccezione, un disco pieno
o un processo interrotto lasciano quindi il fermo, senza doverli prevedere uno per uno.
"""

import asyncio
import json
import os
import re
import time
from contextlib import asynccontextmanager, contextmanager, suppress
from pathlib import Path
from urllib.parse import urlsplit

import httpx
from bs4 import BeautifulSoup

from buywise.base import diagnostica
from buywise.siti import amazon_chrome

try:
    import fcntl
except ImportError:  # Windows, non ancora provato.
    fcntl = None
    import msvcrt

# Scelte prudenti di BuyWise, dopo il blocco del 27/12/2026. Non alzarle senza misurare.
PAUSA = 0.7  # Dalla fine di una pagina all'inizio della successiva.
PER_MINUTO = 16
FERMO = 900  # Secondi senza aprire Amazon dopo una verifica.
ATTESA = 12  # Secondi al massimo in coda per il proprio turno.
CONTROLLO = 0.1
RIFIUTI = (403, 429, 503)
# Il menu di Amazon, assente nelle verifiche.
NORMALE = re.compile(r"""<[^>]*\bid=["']nav-link-accountList["']""")
VERIFICA = "Amazon ha chiesto una verifica o rifiutato la richiesta. BuyWise si ferma"
ACCESSO = "Amazon ha chiesto l'accesso al posto della pagina. BuyWise si ferma"
INTERROTTA = (
    "L'ultima richiesta ad Amazon si è interrotta senza un esito. BuyWise si ferma "
    "per prudenza"
)
OCCUPATO = "Amazon è già in uso da un'altra richiesta di BuyWise. Riprova tra poco"
TROPPE = "Troppe pagine Amazon nell'ultimo minuto. Riprova tra un minuto"
DISCO = "BuyWise non può scrivere nella sua cartella, quindi non apre Amazon"
SOLO_MAC = (
    "Da Docker le ricerche Amazon sono spente, perché le apre il Mac. Usa Claude o Codex "
    "sul Mac"
)
MESSAGGI = {"verifica": VERIFICA, "accesso": ACCESSO, "interrotta": INTERROTTA}
CAUSE = {OCCUPATO: "occupato", TROPPE: "limite_minuto", DISCO: "disco"}
CAUSE[SOLO_MAC] = "solo_mac"


class Bloccato(ValueError):
    """Amazon ha mostrato una verifica o l'accesso, oppure il fermo è ancora attivo."""

    def __init__(self, causa="verifica", http=None, secondi=None):
        minuti = -(-(FERMO if secondi is None else secondi) // 60)
        super().__init__(f"{MESSAGGI[causa]}. Riprova tra {max(1, int(minuti))} minuti")
        self.causa = causa
        self.http = http
        self.fermo_attivo = secondi is not None and http is None
        self.evento = None


class Attesa(ValueError):
    """Turno non ottenuto. Nessuna pagina è stata aperta."""

    def __init__(self, messaggio, causa=None):
        super().__init__(messaggio)
        self.causa = causa or CAUSE[messaggio]


def in_docker():
    """Vero solo con un valore affermativo: "0" e "false" sono un no."""
    value = os.getenv("BUYWISE_DOCKER", "").strip().casefold()
    return value in ("1", "true", "yes", "si", "sì")


def _dati():
    return Path(os.getenv("BUYWISE_DATA_DIR", "").strip() or Path.home() / ".buywise")


def _apri():
    if in_docker() and os.getenv("BUYWISE_CART_DIR", "").strip():
        # Container collegato al Mac. I due sistemi non vedono lo stesso blocco sul file,
        # quindi le pagine Amazon le apre solo il Mac.
        raise Attesa(SOLO_MAC)
    try:
        _dati().mkdir(mode=0o700, parents=True, exist_ok=True)
        percorso = _dati() / "amazon-turno"
        nuovo = not percorso.exists()
        file = os.fdopen(os.open(percorso, os.O_CREAT | os.O_RDWR, 0o600), "r+")
        if nuovo and in_docker():
            # Con il carrello il container cambia utente: il volume è solo di BuyWise.
            with suppress(OSError):
                os.fchmod(file.fileno(), 0o666)
        return file
    except OSError as errore:
        raise Attesa(DISCO) from errore


def _prendi(file):
    try:
        # Il blocco cade da solo se il processo si chiude. Vale anche tra due richieste
        # dello stesso processo, perché ognuna apre il file per conto suo.
        if fcntl:
            fcntl.flock(file, fcntl.LOCK_EX | fcntl.LOCK_NB)
        else:
            file.seek(1 << 20)  # Oltre il testo, che resta leggibile.
            msvcrt.locking(file.fileno(), msvcrt.LK_NBLCK, 1)
    except (BlockingIOError, PermissionError):
        return False
    return True


class Turno:
    """Il file già bloccato, con lo stato comune a tutti i processi."""

    limitata = False

    def __init__(self, file):
        self.durata = FERMO
        self.evento = None
        self.operazione = "carrello"
        self.canale = "Chrome account"
        self.file = file
        file.seek(0)
        testo = file.read()
        try:
            dati = json.loads(testo) if testo else {}
            self.aperture = [float(t) for t in dati.get("aperture", [])]
            self.fine = float(dati.get("fine") or 0)
            self.fermo = float(dati.get("fermo") or 0)
            self.durata = max(FERMO, min(86400, float(dati.get("durata", FERMO))))
            self.causa = dati.get("causa")
            self.in_corso = float(dati.get("in_corso") or 0)
            self.motivo = dati.get("motivo")
        except (AttributeError, TypeError, ValueError):
            # Scrittura rimasta a metà: vale come una richiesta senza esito.
            self.aperture, self.fine, self.fermo, self.causa = [], 0, 0, None
            self.in_corso = os.fstat(file.fileno()).st_mtime
            self.motivo = None

    def _scrivi(self):
        dati = {
            "aperture": self.aperture,
            "fine": self.fine,
            "fermo": self.fermo,
            "durata": self.durata,
            "causa": self.causa,
            "in_corso": self.in_corso,
            "motivo": self.motivo,
        }
        # Il taglio viene dopo: un'interruzione lascia un testo rotto, mai un file vuoto.
        self.file.seek(0)
        self.file.write(json.dumps(dati))
        self.file.flush()
        self.file.truncate()

    def controlla(self, limitata):
        now = time.time()
        for inizio, causa, durata in (
            (
                self.fermo,
                self.causa if self.causa in MESSAGGI else "verifica",
                self.durata,
            ),
            (self.in_corso, "interrotta", FERMO),
        ):
            passati = abs(now - inizio)
            if passati < durata:
                errore = Bloccato(causa, secondi=durata - passati)
                with suppress(OSError, ValueError, TypeError, RecursionError):
                    eventi = diagnostica.leggi(_dati())
                    if eventi and eventi[0].get("fine_fermo") == inizio + durata:
                        errore.evento = eventi[0]
                raise errore
        self.aperture = [t for t in self.aperture if 0 <= now - t < 60]
        if limitata and len(self.aperture) >= PER_MINUTO:
            raise Attesa(TROPPE)

    def riposo(self):
        return min(PAUSA, max(0, PAUSA - (time.time() - self.fine)))

    def inizia(self):
        """Da chiamare subito prima di aprire. Senza registrazione non si parte."""
        now = time.time()
        self.evento = None
        self.durata = FERMO
        self.aperture.append(now)
        self.in_corso = now
        self.motivo = None
        try:
            self._scrivi()
        except OSError as errore:
            raise Attesa(DISCO) from errore

    def prossima(self):
        """Pausa e registrazione per una pagina del carrello. Dopo un rifiuto o una pagina
        senza esito non se ne apre un'altra."""
        self.controlla(self.limitata)
        time.sleep(self.riposo())
        self.inizia()

    def finita(self):
        """La pagina è arrivata, l'operazione del carrello continua."""
        self.fine = time.time()

    def libera(self):
        """L'esito dell'ultima pagina è noto e non è un rifiuto. Un fermo resta."""
        self.in_corso = 0

    def annota(self, causa, ora, http=None):
        if self.evento is None:
            inizio = self.aperture[-1] if self.aperture else ora
            self.evento = {
                "operazione": self.operazione,
                "canale": self.canale,
                "causa": causa,
                "ora": ora,
                "durata_ms": max(0, round((ora - inizio) * 1000)),
                "aperture_60s": sum(0 <= inizio - t < 60 for t in self.aperture),
                "corpo": "non esaminato",
                "segnali": [],
            }
        if type(http) is int and "http" not in self.evento:
            self.evento["http"] = http
        self.evento["fine_fermo"] = (self.in_corso or self.fermo) + self.durata

    def ferma(self, causa="verifica", motivo=None, http=None, retry=None):
        """Da ora nessun processo apre Amazon per almeno FERMO secondi. motivo dice da che cosa
        si è capito, per distinguere dopo un rifiuto vero da un falso allarme."""
        self.fermo, self.causa = time.time(), causa
        attesa = (
            diagnostica.attesa(retry, self.fermo) if isinstance(retry, str) else None
        )
        self.durata = max(self.durata, min(86400, attesa or 0))
        self.motivo = motivo
        self.libera()
        self.chiudi()
        self.annota(causa, self.fermo, http)
        if attesa is not None:
            self.evento["retry_after_s"] = attesa

    def chiudi(self):
        """Non libera mai da sola una pagina rimasta senza esito."""
        self.fine = time.time()
        # Se la scrittura fallisce su disco resta "in_corso", che ferma tutti comunque.
        with suppress(OSError):
            self._scrivi()


@contextmanager
def _esito(turno):
    errore_rete = None
    try:
        yield turno
    except Bloccato as errore:
        turno.ferma(errore.causa, turno.motivo or errore.http and f"HTTP {errore.http}")
        errore.evento = turno.evento
        raise
    except (httpx.HTTPError, TimeoutError, asyncio.CancelledError) as exc:
        errore_rete = exc
        raise
    finally:
        turno.chiudi()
        if turno.in_corso and not turno.evento:
            turno.annota(
                "interrotta", time.time(), getattr(turno, "stato_ricevuto", None)
            )
        if turno.evento:
            try:
                diagnostica.registra(_dati(), turno.evento, in_docker())
            except (OSError, ValueError, TypeError, RecursionError):
                turno.evento["registro_non_salvato"] = True
            if errore_rete is not None:
                errore_rete.evento_amazon = turno.evento


@asynccontextmanager
async def turno():
    """Il turno per una pagina pubblica."""
    scadenza = time.monotonic() + ATTESA
    with _apri() as file:
        while not _prendi(file):
            if time.monotonic() >= scadenza:
                raise Attesa(OCCUPATO)
            await asyncio.sleep(CONTROLLO)
        mio = Turno(file)
        mio.controlla(limitata=True)
        await asyncio.sleep(mio.riposo())
        mio.inizia()
        with _esito(mio):
            yield mio


@contextmanager
def turno_carrello(attesa, limitata=False):
    """Il turno per un'intera operazione del carrello, che non va interrotta a metà.
    Ogni pagina chiama prossima e finita. Contano nel limite al minuto ma non vengono
    rifiutate per quello, tranne con limitata: la lettura delle taglie è una ricerca."""
    scadenza = time.monotonic() + attesa
    with _apri() as file:
        while not _prendi(file):
            if time.monotonic() >= scadenza:
                raise Attesa(OCCUPATO)
            time.sleep(CONTROLLO)
        mio = Turno(file)
        mio.limitata = limitata
        mio.operazione = "taglie" if limitata else "carrello"
        mio.controlla(limitata)
        with _esito(mio):
            yield mio


def _pagina_di_accesso(soup, normale):
    titolo = soup.title.get_text(" ", strip=True) if soup.title else ""
    return bool(
        soup.select_one('#ap_email, #ap_password, form[name="signIn"]')
        or not normale
        and re.search(r"amazon sign-in|amazon accedi", titolo, re.IGNORECASE)
    )


def chiede_verifica(soup):
    """La causa se la pagina è una verifica anti-robot o l'accesso, altrimenti None."""
    titolo = soup.title.get_text(" ", strip=True) if soup.title else ""
    if soup.select_one('#captchacharacters, form[action*="validateCaptcha"]'):
        return "verifica"
    # Il titolo da solo non basta: può essere un prodotto, o una pagina che non esiste.
    normale = soup.select_one("#nav-link-accountList, #productTitle")
    if not normale and re.search(
        r"robot check|captcha|ci dispiace", titolo, re.IGNORECASE
    ):
        return "verifica"
    return "accesso" if _pagina_di_accesso(soup, normale) else None


def rifiuto(status, location, html):
    """La causa se la risposta è un rifiuto. Un reindirizzamento normale non lo è."""
    location = (location or "").casefold()
    try:
        # Conta la pagina di arrivo, non ciò che l'utente ha cercato.
        location = urlsplit(location).path
    except ValueError:
        pass  # Indirizzo illeggibile: meglio guardarlo tutto.
    if status in RIFIUTI or "captcha" in location:
        return "verifica"
    if re.search(r"/ap/|/gp/sign-?in", location):
        return "accesso"
    if status != 200:
        return None
    # Leggere tutta la pagina costa: si fa solo se contiene una di queste parole.
    if not re.search(
        r"captcha|ap_email|ap_password|signin|robot check|ci dispiace|amazon sign-in"
        r"|amazon accedi",
        html,
        re.IGNORECASE,
    ):
        return None
    return chiede_verifica(BeautifulSoup(html, "html.parser"))


async def invia(client, request):
    """Apre una pagina Amazon nel proprio turno, senza seguire i reindirizzamenti.
    Se è una verifica o un rifiuto ferma tutti prima di cedere il turno."""
    async with turno() as mio:
        percorso = request.url.path
        mio.operazione = (
            "ricerca"
            if percorso.rstrip("/") == "/s"
            else "scheda"
            if "/dp/" in percorso
            else "altra pagina"
        )
        senza_risposta = False

        chrome = (
            not in_docker()
            and (_dati() / "amazon-chrome").is_file()
            and amazon_chrome.ammessa(request)
        )
        mio.canale = "Chrome pubblico" if chrome else "HTTPX"

        def ricevuta(stato, headers):
            mio.stato_ricevuto = stato
            if causa := rifiuto(stato, headers.get("location"), ""):
                mio.ferma(
                    causa,
                    f"HTTP {stato}, dalla prima risposta",
                    stato,
                    headers.get("retry-after"),
                )

        async def segui(evento, dati):
            """Le fasi della connessione: solo così si sa se una risposta è arrivata."""
            nonlocal senza_risposta
            if evento.endswith("receive_response_headers.complete"):
                _, stato, _, intestazioni, *_ = dati["return_value"]
                ricevuta(stato, httpx.Headers(intestazioni))
            elif evento.endswith(
                ("connect_tcp.failed", "start_tls.failed", "response_headers.failed")
            ):
                senza_risposta = True

        request.extensions = {**request.extensions, "trace": segui}
        try:
            if chrome:
                response = await amazon_chrome.invia(request, ricevuta)
            else:
                response = await client.send(
                    request, follow_redirects=False, stream=True
                )
        except amazon_chrome.NonDisponibile as exc:
            mio.libera()
            raise Attesa(
                "Chrome pubblico non disponibile. Controlla l’installazione locale.",
                "chrome",
            ) from exc
        except (httpx.ConnectError, httpx.ConnectTimeout, httpx.PoolTimeout):
            mio.libera()  # Mai connessi.
            raise
        except (asyncio.CancelledError, httpx.TimeoutException, httpx.NetworkError):
            if senza_risposta:
                mio.libera()
            raise
        # Ogni altro errore può seguire una risposta già arrivata: resta il fermo.
        try:
            stato, location = response.status_code, response.headers.get("location")
            if causa := rifiuto(stato, location, ""):
                # Salvato prima di ogni altra attesa, anche della chiusura.
                mio.ferma(
                    causa,
                    f"HTTP {stato}, dalla prima risposta",
                    stato,
                    response.headers.get("retry-after"),
                )
                evento = mio.evento
                if location and "captcha" in location.split("?")[0].lower():
                    evento["segnali"] = ["destinazione_captcha"]
                if stato in RIFIUTI:
                    await diagnostica.esamina(response, evento)
                raise Bloccato(causa, http=stato, secondi=mio.durata) from None
            parti, intera = [], False
            try:
                async for parte in response.aiter_bytes():
                    parti.append(parte)
                response._content = b"".join(parti)  # Come fa aread.
                intera = True
                causa = await asyncio.to_thread(rifiuto, stato, location, response.text)
            except BaseException:
                # Lettura interrotta: si decide su ciò che è già arrivato.
                letto = b"".join(parti).decode(response.encoding or "utf-8", "replace")
                if causa := rifiuto(stato, location, letto):
                    mio.ferma(causa, f"HTTP {stato}, dal contenuto interrotto", stato)
                    mio.evento.update(
                        corpo="parziale", segnali=diagnostica.segnali(letto)
                    )
                elif intera or NORMALE.search(letto):
                    mio.libera()
                raise
            if causa:
                misura = len(response.content)
                mio.ferma(causa, f"HTTP {stato}, dal contenuto, {misura} byte", stato)
                mio.evento.update(
                    corpo="parziale" if misura > diagnostica.LIMITE else "completo",
                    segnali=diagnostica.segnali(response.text),
                )
                raise Bloccato(causa, http=stato, secondi=mio.durata) from None
            mio.libera()
        finally:
            await response.aclose()
        return response
