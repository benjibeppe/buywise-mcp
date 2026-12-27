"""Operazioni limitate al carrello Amazon.it nel profilo Chrome locale."""

import os
import re
import time
from urllib.parse import parse_qs, urlsplit

from playwright.sync_api import Error, sync_playwright

from cart_bridge import UNKNOWN, serve
from connectors.amazon_product import parse_product
from prova_sessione import HOME, PROFILE, launch, state
from regions import parse_money

CART = HOME + "gp/cart/view.html"
ADD = "/cart/add-to-cart/ref=dp_start-bbf_1_glance"
ROWS = "#sc-active-cart .sc-list-item[data-asin]"
SIGNOUT = '#nav-item-signout, a[href*="/gp/flex/sign-out"]'
BUTTON = (
    '#buybox form#addToCart input#add-to-cart-button[name="submit.add-to-cart"]:visible'
)
BASE = "items[0.base]"


class Stop(Exception):
    """Solo messaggi fissi che si possono restituire al client."""


def cents(text):
    raw = "".join(text.split())
    if re.fullmatch(r"€[0-9]+[.][0-9]{2}", raw):
        raw = raw.replace(".", ",")
    return parse_money(raw, "IT")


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
        return bool(
            delete_name
            and submits == [delete_name]
            and target.path in ("/cart", "/cart/ajax-update.html", "/gp/cart/view.html")
        )
    if job.action != "add" or target.path != ADD or submits != ["submit.add-to-cart"]:
        return False
    if any(k.startswith("items[") and not k.startswith(BASE + "[") for k in fields):
        return False
    return (
        fields.get("ASIN") == fields.get(BASE + "[asin]") == [job.asin]
        and fields.get("quantity")
        == fields.get(BASE + "[quantity]")
        == [str(job.quantita)]
        and fields.get(BASE + "[customerVisiblePrice][currencyCode]") == ["EUR"]
    )


class Gate:
    def __init__(self, job):
        self.job = job
        self.url = None
        self.delete_name = None
        self.price = None
        self.armed = False
        self.deadline = time.monotonic() + 30
        self.sent = False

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
            in (ADD, "/cart", "/cart/ajax-update.html", "/gp/cart/view.html")
            and req.headers.get("content-type", "").startswith(
                "application/x-www-form-urlencoded"
            )
        ):
            fields = parse_qs(req.post_data or "", keep_blank_values=True)
            if allowed_post(self.job, req.url, fields, self.delete_name) and (
                self.job.action == "remove"
                or fields.get(BASE + "[customerVisiblePrice][amount]") == [self.price]
            ):
                self.armed = False
                self.sent = True
                # Non seguire mai il percorso successivo al POST.
                response = route.fetch(max_redirects=0, max_retries=0, timeout=10000)
                response.dispose()
                return route.fulfill(status=204)
        return route.abort()


def visit(page, gate, url):
    gate.url = url
    try:
        response = page.goto(url, wait_until="domcontentloaded", timeout=14000)
        page.locator(SIGNOUT).first.wait_for(state="attached", timeout=5000)
    except Error:
        raise Stop(
            "Accesso non confermato. Controlla la sessione Amazon o il CAPTCHA sul Mac."
        ) from None
    if (
        not response
        or response.status != 200
        or page.url != url
        or state(page) != "Sessione riconosciuta"
    ):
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


def offer(page, gate):
    job = gate.job
    visit(page, gate, HOME + "dp/" + job.asin)
    button = page.locator(BUTTON)
    if button.count() != 1 or not button.is_enabled():
        raise Stop("Offerta singola non verificabile.")
    data = parse_product(page.content(), job.asin, "IT")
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
        or not re.fullmatch(r"[0-9]+[.][0-9]{2}", amount)
    ):
        raise Stop("Variante o prezzo non confermati.")
    price = cents("€" + amount)
    prices = {
        cents(t)
        for t in page.locator(
            "#buybox .a-price:visible .a-offscreen"
        ).all_text_contents()
        if t.strip()
    }
    if (
        prices != {price}
        or price <= 0
        or not data["venditore"]
        or data["disponibile"] is not True
    ):
        raise Stop("Prezzo, disponibilità o venditore non confermati.")
    gate.price = amount
    data["prezzo"] = price
    if job.action == "add":
        if (
            price > job.prezzo_massimo
            or data["venditore"] != job.venditore
            or (job.condizione and job.condizione != data["condizione"])
        ):
            raise Stop(
                "Prezzo, venditore o condizione non corrispondono alla richiesta."
            )
        if job.quantita != 1:
            form.locator('select[name="quantity"]').select_option(str(job.quantita))
    return data, button


def execute(page, gate):
    job = gate.job
    if job.action == "preview":
        return offer(page, gate)[0]
    before = read_cart(page, gate)
    if job.action == "read":
        return {"articoli": before}
    matches = [i for i in before if i["asin"] == job.asin]
    if job.action == "add":
        if matches:
            raise Stop("ASIN già presente. Quantità invariata.")
        _, button = offer(page, gate)
        expected = before + [{"asin": job.asin, "quantita": job.quantita}]
    else:
        if len(matches) != 1 or matches[0]["quantita"] != job.quantita:
            raise Stop("Riga assente, ambigua o quantità cambiata.")
        row = page.locator(f'{ROWS}[data-asin="{job.asin}"]')
        button = row.locator('input[name^="submit.delete."]:visible')
        if button.count() != 1:
            raise Stop("Comando di rimozione non riconosciuto.")
        gate.delete_name = button.get_attribute("name")
        expected = [i for i in before if i["asin"] != job.asin]
    if time.monotonic() >= gate.deadline:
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
    if not gate.sent:
        raise Stop("Comando bloccato. Modulo Amazon non riconosciuto.")
    after = read_cart(page, gate)

    def counts(items):
        return sorted((i["asin"], i["quantita"]) for i in items)

    if counts(after) != counts(expected):
        return {**UNKNOWN, "articoli": after}
    return {
        "stato": "Aggiunto" if job.action == "add" else "Rimosso",
        "articoli": after,
    }


def handle(job):
    if not PROFILE.is_dir():
        return {"errore": "Accedi prima nel profilo BuyWise."}
    gate = Gate(job)
    try:
        with sync_playwright() as pw, launch(pw.chromium, headless=True) as browser:
            browser.route("**/*", gate.route)
            page = browser.new_page()
            page.set_default_timeout(3000)
            return execute(page, gate)
    except Stop as exc:
        return UNKNOWN if gate.sent else {"errore": str(exc)}
    except (Error, ValueError):
        return (
            UNKNOWN
            if gate.sent
            else {"errore": "Chrome occupato o pagina Amazon non verificabile."}
        )


if __name__ == "__main__":
    os.umask(0o077)
    serve(handle)
