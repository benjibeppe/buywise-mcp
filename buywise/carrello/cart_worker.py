"""Operazioni limitate al carrello Amazon.it nel profilo Chrome locale."""

import json
import os
import re
import time
from urllib.parse import parse_qs, urlsplit

from bs4 import BeautifulSoup
from playwright.sync_api import Error, sync_playwright

from buywise.base import freno
from buywise.base.regions import parse_money
from buywise.carrello import consenso
from buywise.carrello.cart_bridge import UNKNOWN, serve
from buywise.carrello.prova_sessione import HOME, PROFILE, launch, state
from buywise.siti.amazon_product import (
    form_cents,
    immagine,
    parse_product,
    stato_variante,
    varianti,
)

CART = HOME + "gp/cart/view.html"
ADD = "/cart/add-to-cart/ref=dp_start-bbf_1_glance"
ROWS = "#sc-active-cart .sc-list-item[data-asin]"
CART_ACTIONS = "/cart/ref=ox_sc_cart_actions_1"
DELETE_ACTIVE = "submit.delete-active."
CART_ACTION_FIELDS = {
    "actionPayload",
    "activeItems",
    "addressId",
    "addressZip",
    "displayedSavedItemNum",
    "hasMoreItems",
    "pageAction",
    "savedItems",
    "submit.cart-actions",
}
SIGNOUT = '#nav-item-signout, a[href*="/gp/flex/sign-out"]'
BUTTON = (
    '#buybox form#addToCart input#add-to-cart-button[name="submit.add-to-cart"]:visible'
)
BASE = "items[0.base]"
EXTRA_ITEM = re.compile(
    r"(?:attach-?)?(?:asin|quantity|offer(?:listing|ing)-?id)[.\[_-]?\d", re.IGNORECASE
)
# Riconosce anche i nomi inattesi, che fermano l'invio. Contano solo quelli previsti.
OFFER_ID = re.compile(r"offer(?:listing|ing)-?id", re.IGNORECASE)
OFFER_FIELDS = {"offerListingID", BASE + "[offerListingId]"}
# Errori di Chrome che escludono una risposta di Amazon.
OFFLINE = re.compile(
    r"net::ERR_(INTERNET_DISCONNECTED|NAME_NOT_RESOLVED|ADDRESS_UNREACHABLE"
    r"|CONNECTION_(REFUSED|TIMED_OUT))"
)
# Oltre questi secondi in coda non si apre nulla e l'operazione non parte.
TURN_TIMEOUT = 5
LATE = "Tempo esaurito prima di aprire la pagina."
MISSING = "Scheda Amazon non trovata."
DISABLED = "Lettura delle taglie spenta."


class Stop(Exception):
    """Solo messaggi fissi che si possono restituire al client."""


def cents(text):
    raw = "".join(text.split())
    if re.fullmatch(r"€[0-9]+[.][0-9]{2}", raw):
        raw = raw.replace(".", ",")
    return parse_money(raw, "IT")


def deletes_only(fields, delete_name):
    """Una sola azione, l'eliminazione della riga attiva scelta. Nessun campo estraneo."""
    if (
        not (delete_name or "").startswith(DELETE_ACTIVE)
        or set(fields) != CART_ACTION_FIELDS
        or fields["submit.cart-actions"] != ["1"]
        or fields["pageAction"] != ["cart-actions"]
        or len(fields["actionPayload"]) != 1
    ):
        return False
    try:
        actions = json.loads(fields["actionPayload"][0])
    except ValueError:
        return False
    return actions in [
        [
            {
                "type": "DELETE_START",
                "payload": {
                    "itemId": delete_name.removeprefix(DELETE_ACTIVE),
                    "list": "activeItems",
                    "relatedItemIds": [],
                    "isPrimeAsin": prime,
                },
            }
        ]
        for prime in (False, True)
    ]


def allowed_post(job, url, fields, delete_name):
    target = urlsplit(url)
    if (
        target.scheme != "https"
        or target.netloc != "www.amazon.it"
        or target.query
        or target.fragment
    ):
        return False
    submits = [k for k in fields if k.lower().startswith("submit.")]
    if any(
        re.search("checkout|buy.?now|place.?order|one.?click|payment", k, re.IGNORECASE)
        for k in fields
        if not (k == "isBuyNow" and fields[k] in (["0"], ["false"]))
    ):
        return False
    if job.action == "remove":
        if target.path == CART_ACTIONS:
            return deletes_only(fields, delete_name)
        return bool(
            delete_name
            and submits == [delete_name]
            and target.path in ("/cart", "/cart/ajax-update.html", "/gp/cart/view.html")
        )
    if job.action != "add" or target.path != ADD or submits != ["submit.add-to-cart"]:
        return False
    if any(k.startswith("items[") and not k.startswith(BASE + "[") for k in fields):
        return False
    # Un campo numerato con un valore può indicare un secondo articolo.
    if any(EXTRA_ITEM.match(k) and any(v) for k, v in fields.items()):
        return False
    return (
        fields.get("ASIN") == fields.get(BASE + "[asin]") == [job.asin]
        and fields.get("quantity")
        == fields.get(BASE + "[quantity]")
        == [str(job.quantita)]
        and fields.get(BASE + "[customerVisiblePrice][currencyCode]") == ["EUR"]
    )


def offer_ids(fields):
    """I campi che identificano l'offerta, con i valori originali. I vuoti non contano."""
    found = {k: [v for v in vs if v] for k, vs in fields.items() if OFFER_ID.search(k)}
    return {k: vs for k, vs in found.items() if vs}


def clear_offer(ids):
    """Solo nomi previsti e un'unica offerta: lo stesso valore in tutti i campi."""
    values = {v for vs in ids.values() for v in vs}
    return (
        ids.keys() <= OFFER_FIELDS and len(values) == 1 and all(map(str.strip, values))
    )


class Gate:
    def __init__(self, job, turno=None):
        self.job = job
        self.turno = turno
        self.refusal = None
        self.page_refusal = None
        self.answered = False
        self.url = None
        self.delete_name = None
        self.price = None
        self.offer = {}
        self.armed = False
        self.deadline = time.monotonic() + 30
        self.sent = False

    def next_page(self):
        if self.turno:
            self.turno.prossima()

    def page_done(self):
        if self.turno:
            self.turno.finita()

    def release(self):
        if self.turno:
            self.turno.libera()

    def judge(self, cause, http=None, retry=None):
        """Una verifica si salva subito e ferma anche le ricerche pubbliche. L'accesso
        scaduto riguarda solo il profilo del carrello."""
        if cause == "verifica":
            if self.turno:
                self.turno.ferma(http=http, retry=retry)
        elif cause in (None, "accesso"):
            self.release()

    def seen(self, response):
        """Stato e destinazione appena arrivano, anche se poi la pagina non si carica."""
        request = response.request
        if request.is_navigation_request() and not request.frame.parent_frame:
            self.answered = True
            cause = freno.rifiuto(response.status, response.headers.get("location"), "")
            if cause == "verifica":
                self.judge(cause, response.status, response.headers.get("retry-after"))
            if self.page_refusal != "verifica":
                self.page_refusal = cause or self.page_refusal

    def same_offer(self, fields):
        """Gli identificativi inviati sono tutti e soli quelli letti con il venditore."""
        return clear_offer(self.offer) and offer_ids(fields) == self.offer

    def route(self, route):
        req = route.request
        url = urlsplit(req.url)
        if req.method == "GET":
            if (
                req.url == self.url
                and req.resource_type == "document"
                and not req.redirected_from
            ):
                return route.continue_()
            if (
                url.scheme == "https"
                and url.hostname
                in (
                    "m.media-amazon.com",
                    "images-eu.ssl-images-amazon.com",
                    "images-na.ssl-images-amazon.com",
                )
                and req.resource_type in ("script", "stylesheet", "image", "font")
            ):
                return route.continue_()
        if (
            self.armed
            and time.monotonic() < self.deadline
            and req.method == "POST"
            and url.netloc == "www.amazon.it"
            and url.path
            in (
                ADD,
                CART_ACTIONS,
                "/cart",
                "/cart/ajax-update.html",
                "/gp/cart/view.html",
            )
            and req.headers.get("content-type", "").startswith(
                "application/x-www-form-urlencoded"
            )
        ):
            fields = parse_qs(req.post_data or "", keep_blank_values=True)
            if allowed_post(self.job, req.url, fields, self.delete_name) and (
                self.job.action == "remove"
                or (
                    fields.get(BASE + "[customerVisiblePrice][amount]") == [self.price]
                    and self.same_offer(fields)
                )
            ):
                self.armed = False
                self.sent = True
                # Vale finché la risposta non è stata letta tutta.
                self.refusal, response = "interrotta", None
                # Il 204 qui sotto serve solo a chiudere il clic: l'esito si legge ora.
                try:
                    # Non seguire mai il percorso successivo al POST.
                    response = route.fetch(
                        max_redirects=0, max_retries=0, timeout=10000
                    )
                    self.refusal = freno.rifiuto(
                        response.status,
                        response.headers.get("location"),
                        response.text() if response.status == 200 else "",
                    )
                    self.judge(
                        self.refusal,
                        response.status,
                        response.headers.get("retry-after"),
                    )
                except (Error, UnicodeDecodeError):
                    pass  # Poteva essere un rifiuto: esito incerto e nessuna rilettura.
                finally:
                    if response:
                        response.dispose()
                return route.fulfill(status=204)
        return route.abort()


def visit(page, gate, url):
    gate.url = url
    gate.page_refusal, gate.answered = None, False
    response, loaded, offline = None, False, False
    gate.next_page()
    page.on("response", gate.seen)
    try:
        # Il consenso può cambiare durante la coda, l'avvio di Chrome o la pausa.
        if gate.job.action == "variant_preview":
            if not consenso.attivo():
                gate.release()  # Nessuna navigazione avviata.
                raise Stop(DISABLED)
            if time.time() >= gate.job.scade:
                gate.release()
                raise Stop(LATE)
        response = page.goto(url, wait_until="domcontentloaded", timeout=14000)
        if not (
            gate.job.action == "variant_preview" and response and response.status == 404
        ):
            page.locator(SIGNOUT).first.wait_for(state="attached", timeout=5000)
        loaded = True
    except Error as exc:
        offline = bool(OFFLINE.search(str(exc)))
    finally:
        page.remove_listener("response", gate.seen)
        gate.page_done()
    # La pagina può cambiare: si legge una volta sola e si decide su quella lettura.
    try:
        found = state(page)
    except Error:
        found = ""
    status = response.status if response else None
    if gate.job.action == "variant_preview" and status == 404 and not gate.page_refusal:
        gate.page_refusal = freno.chiede_verifica(
            BeautifulSoup(page.content(), "html.parser")
        )
    if gate.page_refusal == "verifica" or status in freno.RIFIUTI or "CAPTCHA" in found:
        gate.judge("verifica", status)
        if gate.turno and "CAPTCHA" in found:
            gate.turno.evento["segnali"] = ["controllo_robot"]
        raise Stop(freno.VERIFICA)
    # Negli altri casi la pagina resta senza esito, e quindi ferma tutti.
    if (
        found in ("Sessione riconosciuta", "Accesso non confermato")
        or gate.page_refusal == "accesso"
        or (response and status != 200)
        or (offline and not gate.answered)
    ):
        gate.release()
    if (
        gate.job.action == "variant_preview"
        and status == 404
        and page.url == url
        and not gate.page_refusal
        and found in ("Sessione riconosciuta", "Pagina non riconosciuta")
    ):
        raise Stop(MISSING)
    if not loaded:
        raise Stop(
            "Accesso non confermato. Controlla la sessione Amazon o il CAPTCHA sul Mac."
        )
    if status != 200 or page.url != url or found != "Sessione riconosciuta":
        raise Stop("Pagina Amazon non verificata.")


def read_cart(page, gate):
    visit(page, gate, CART)
    rows = page.locator(ROWS)
    badge = page.locator("#nav-cart-count").all_text_contents()
    if (
        len(badge) != 1
        or not badge[0].strip().isdecimal()
        or page.locator("#sc-active-cart").count() != 1
    ):
        raise Stop("Carrello non riconosciuto.")
    items = []
    for row in rows.all():
        asin = row.get_attribute("data-asin") or ""
        qty = row.get_attribute("data-quantity") or ""
        if (
            not re.fullmatch("[A-Z0-9]{10}", asin)
            or not qty.isdecimal()
            or int(qty) < 1
        ):
            raise Stop("Riga del carrello non riconosciuta.")
        titles = row.locator(".sc-product-title .a-truncate-full").all_text_contents()
        item = {"asin": asin, "quantita": int(qty)}
        if titles:
            item["titolo"] = " ".join(titles[0].split())[:160]
        items.append(item)
    if sum(i["quantita"] for i in items) != int(badge[0]) or (
        not items
        and not page.locator(
            ".sc-your-amazon-cart-is-empty, .sc-empty-cart-header, #sc-empty-cart"
        ).count()
    ):
        raise Stop("Contenuto del carrello non confermato.")
    return items


def open_product(page, gate):
    # Senza questi parametri Amazon può lasciare la taglia da scegliere.
    visit(page, gate, f"{HOME}dp/{gate.job.asin}?th=1&psc=1")


def offer(page, gate):
    open_product(page, gate)
    return read_offer(page, gate)


def read_offer(page, gate):
    job = gate.job
    button = page.locator(BUTTON)
    if button.count() != 1 or not button.is_enabled():
        raise Stop("Offerta singola non verificabile.")
    try:
        data = parse_product(page.content(), job.asin, "IT")
    except freno.Bloccato:
        raise
    except ValueError:
        raise Stop(
            "La pagina non conferma la variante. Scegli taglia e colore."
        ) from None
    form = button.locator("xpath=ancestor::form[1]")
    if (
        button.get_attribute("formaction") != ADD
        or (form.get_attribute("method") or "").lower() != "post"
    ):
        raise Stop("Modulo Amazon non riconosciuto.")

    def value(key):
        return form.locator(f'input[name="{key}"]').input_value()

    amount = value(BASE + "[customerVisiblePrice][amount]")
    if (
        value("ASIN") != job.asin
        or value(BASE + "[asin]") != job.asin
        or value(BASE + "[customerVisiblePrice][currencyCode]") != "EUR"
        or not re.fullmatch(r"[0-9]+[.][0-9]{1,2}", amount)
    ):
        raise Stop("Variante o prezzo non confermati.")
    price = form_cents(amount)
    # Con più offerte valgono solo i prezzi del riquadro che contiene il pulsante.
    row = button.locator('xpath=ancestor::*[contains(@id, "AccordionRow")][1]')
    box = row if row.count() else page.locator("#buybox")
    prices = {
        cents(t)
        for t in box.locator(
            ".a-price:not(.apex-priceperunit-value):visible .a-offscreen"
        ).all_text_contents()
        if t.strip()
    }
    if (
        prices != {price}
        or data["prezzo"] != price
        or price <= 0
        or not data["venditore"]
        or data["disponibile"] is not True
    ):
        raise Stop("Prezzo, disponibilità o venditore non confermati.")
    gate.price = amount
    pairs = form.evaluate("form => [...new FormData(form)].map(p => p.map(String))")
    fields = {}
    for key, content in pairs:
        fields.setdefault(key, []).append(content)
    gate.offer = offer_ids(fields)
    # Solo se c'è, mai il valore: serve a sapere se l'aggiunta sarà possibile.
    data["offerta_identificata"] = clear_offer(gate.offer)
    # Le quantità che la pagina permette di scegliere, per saperlo prima dell'aggiunta.
    options = form.locator('select[name="quantity"] option').evaluate_all(
        "options => options.map(o => o.value)"
    )
    if numbers := [int(o) for o in options if o.isdecimal()]:
        data["quantita_massima"] = max(numbers)
    if job.action == "add":
        if (
            price > job.prezzo_massimo
            or data["venditore"] != job.venditore
            or (job.condizione and job.condizione != data["condizione"])
        ):
            raise Stop(
                "Prezzo, venditore o condizione non corrispondono alla richiesta."
            )
        if not data["offerta_identificata"]:
            raise Stop(
                "Offerta non verificabile: la pagina non la identifica. Aggiungila a mano."
            )
        if job.quantita != 1:
            form.locator('select[name="quantity"]').select_option(str(job.quantita))
        # Amazon precompila isBuyNow=1 anche per il carrello. Dichiariamo che non è
        # un acquisto immediato. Il Gate continua a bloccare qualsiasi invio con 1.
        form.evaluate(
            """form => form.querySelectorAll('input[name="isBuyNow"]')
            .forEach(field => { field.value = "0"; })"""
        )
    return data, button


def variant(page, gate):
    """Taglie e offerta di una scheda, in sola lettura. Apre una pagina e mai il carrello.
    Senza offerta i dati della pagina non bastano a confermarla."""
    job = gate.job
    # Prima di aprire c'è ancora la pausa tra due pagine.
    if not consenso.attivo():
        raise Stop(DISABLED)
    if time.time() + freno.PAUSA >= job.scade:
        raise Stop(LATE)
    open_product(page, gate)
    html = page.content()
    result = {"asin": job.asin, "dimensioni": [], "valori": {}, "offerta": None}
    try:
        shown = parse_product(html, job.asin, "IT", job.prime)
    except freno.Bloccato:
        raise
    except ValueError:
        return result | {"motivo": "scheda_non_valida"}
    group = varianti(html)
    selezione = stato_variante(html, group, job.asin)
    if selezione == "contraddittoria":
        return result | {"motivo": "selezione_contraddittoria"}
    result |= group
    if selezione == "incompleta":
        return result | {"motivo": "selezione_incompleta"}
    if shown["disponibile"] is False:
        return result | {"esaurita": True}
    try:
        data, _ = read_offer(page, gate)
    except freno.Bloccato:
        raise
    except Stop as exc:
        # Solo codici fissi. Mai restituire testo della pagina o errori di Chrome.
        motivo = {
            "Offerta singola non verificabile.": "pulsante_non_verificabile",
            "Prezzo, disponibilità o venditore non confermati.": "dati_offerta_incompleti",
            "Modulo Amazon non riconosciuto.": "modulo_non_riconosciuto",
            "Variante o prezzo non confermati.": "variante_o_prezzo",
        }.get(str(exc), "offerta_non_verificata")
        return result | {"motivo": motivo}
    except (Error, ValueError):
        return result | {"motivo": "lettura_fallita"}
    # La pagina può cambiare tra le due letture.
    if any(
        data[k] != shown[k]
        for k in ("prezzo", "venditore", "variante", "titolo", "condizione")
    ):
        return result | {"motivo": "offerta_cambiata"}
    kept = ("titolo", "prezzo", "valuta", "venditore", "condizione")
    shipping = {k: v for k, v in shown["spedizione"].items() if k != "indizi"}
    return result | {
        "offerta": {k: shown[k] for k in kept}
        | {"spedizione": shipping, "foto": immagine(html)}
    }


def execute(page, gate):
    job = gate.job
    if job.action == "variant_preview":
        return variant(page, gate)
    if job.action == "preview":
        return offer(page, gate)[0]
    before = read_cart(page, gate)
    if job.action == "read":
        return {"articoli": before}
    matches = [i for i in before if i["asin"] == job.asin]
    if job.action == "add":
        if matches:
            return {
                "errore": "ASIN già presente. Quantità invariata.",
                "articoli": before,
            }
        _, button = offer(page, gate)
        expected = before + [{"asin": job.asin, "quantita": job.quantita}]
    else:
        if len(matches) != 1 or matches[0]["quantita"] != job.quantita:
            raise Stop("Riga assente, ambigua o quantità cambiata.")
        row = page.locator(f'{ROWS}[data-asin="{job.asin}"]')
        button = row.locator(
            'input[name^="submit.delete."]:visible, '
            f'input[name^="{DELETE_ACTIVE}"]:visible'
        )
        if button.count() != 1:
            raise Stop("Comando di rimozione non riconosciuto.")
        name = button.get_attribute("name")
        if name.startswith(DELETE_ACTIVE) and name != DELETE_ACTIVE + (
            row.get_attribute("data-itemid") or ""
        ):
            raise Stop("Comando di rimozione non riconosciuto.")
        gate.delete_name = name
        expected = [i for i in before if i["asin"] != job.asin]
    gate.next_page()
    if time.monotonic() >= gate.deadline:
        gate.release()
        raise Stop("Tempo scaduto. Nessuna modifica inviata.")
    gate.armed = True
    try:
        with page.expect_response(
            lambda r: r.request.method == "POST" and gate.sent and r.status == 204,
            timeout=12500,
        ):
            button.click(timeout=4500)
    except Error:
        pass
    finally:
        gate.armed = False
        gate.page_done()
    if not gate.sent:
        gate.release()
        raise Stop("Comando bloccato. Modulo Amazon non riconosciuto.")
    if gate.refusal:
        # Nessun'altra richiesta, neppure per rileggere. La modifica non si ripete.
        return {**UNKNOWN, "motivo": freno.MESSAGGI[gate.refusal]}
    after = read_cart(page, gate)

    def counts(items):
        return sorted((i["asin"], i["quantita"]) for i in items)

    if counts(after) != counts(expected):
        return {**UNKNOWN, "articoli": after}
    return {
        "stato": "Aggiunto" if job.action == "add" else "Rimosso",
        "articoli": after,
    }


def failure(exc, gate):
    if isinstance(exc, (Stop, freno.Attesa, freno.Bloccato)):
        return {**UNKNOWN, "motivo": str(exc)} if gate.sent else {"errore": str(exc)}
    return (
        UNKNOWN
        if gate.sent
        else {"errore": "Chrome occupato o pagina Amazon non verificabile."}
    )


def variant_failure(exc):
    """Distingue una scheda rimossa dagli errori che fermano la ricerca."""
    if isinstance(exc, (freno.Attesa, freno.Bloccato)):
        return {"errore": str(exc), "causa": exc.causa}
    if isinstance(exc, Stop):
        if str(exc) == LATE:
            return {"errore": LATE, "causa": "timeout", "fase": "prima_navigazione"}
        causes = {
            freno.VERIFICA: "verifica",
            DISABLED: "consenso",
            MISSING: "scheda_assente",
        }
        return {"errore": str(exc), "causa": causes.get(str(exc), "accesso")}
    return {"errore": "Chrome occupato o pagina Amazon non verificabile."} | {
        "causa": "servizio"
    }


def handle(job):
    search = job.action == "variant_preview"
    if search and not consenso.attivo():
        return variant_failure(Stop(DISABLED))
    if not PROFILE.is_dir():
        return {"errore": "Accedi prima nel profilo BuyWise.", "causa": "accesso"}
    if search and time.time() >= job.scade:
        return variant_failure(Stop(LATE))
    wait = min(TURN_TIMEOUT, job.scade - time.time()) if search else TURN_TIMEOUT
    gate = Gate(job)
    try:
        with (
            freno.turno_carrello(wait, limitata=search) as gate.turno,
            sync_playwright() as pw,
            launch(pw.chromium, headless=True) as browser,
        ):
            browser.route("**/*", gate.route)
            page = browser.new_page()
            page.set_default_timeout(3000)
            return execute(page, gate)
    except (Stop, freno.Attesa, freno.Bloccato, Error, ValueError) as exc:
        return variant_failure(exc) if search else failure(exc, gate)


if __name__ == "__main__":
    os.umask(0o077)
    serve(handle)
