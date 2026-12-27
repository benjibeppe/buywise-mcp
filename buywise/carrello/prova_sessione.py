"""Diagnostica locale di Amazon.it su macOS. Login solo manuale in Chrome."""

import os
from pathlib import Path
from urllib.parse import urlsplit

from playwright.sync_api import Error, TimeoutError, sync_playwright

BASE = Path.home() / "Library/Application Support/BuyWise"
PROFILE = BASE / "Chrome-Amazon-IT"
STATUS = BASE / "prova-stato.txt"
HOME = "https://www.amazon.it/"


def report(message):
    print(message, flush=True)
    with STATUS.open("a", encoding="utf-8") as file:
        print(message, file=file)


def state(page):
    url = urlsplit(page.url)
    if url.scheme != "https" or url.hostname != "www.amazon.it":
        return "Pagina Amazon non verificata"
    if (
        "captcha" in url.path.lower()
        or page.locator(
            '#captchacharacters, form[action*="validateCaptcha"], iframe[src*="captcha"]'
        ).count()
    ):
        return "Verifica CAPTCHA richiesta"
    if url.path.startswith("/ap/"):
        return "Accesso o verifica richiesti"
    if page.locator('#nav-item-signout, a[href*="/gp/flex/sign-out"]').count():
        return "Sessione riconosciuta"
    if page.locator("#nav-link-accountList, #nav-link-accountList-nav-line-1").count():
        return "Accesso non confermato"
    return "Pagina non riconosciuta"


def home(page):
    response = page.goto(HOME, wait_until="domcontentloaded", timeout=35000)
    try:
        page.locator(
            "#nav-link-accountList, #captchacharacters, #ap_email, #nav-item-signout"
        ).first.wait_for(state="attached", timeout=6000)
    except TimeoutError:
        pass
    result = state(page)
    if response and response.status >= 400 and "CAPTCHA" not in result:
        return f"Amazon HTTP {response.status}"
    return result


def launch(browser, *, headless=False):
    return browser.launch_persistent_context(
        str(PROFILE),
        channel="chrome",
        headless=headless,
        service_workers="block" if headless else "allow",
        chromium_sandbox=True,
        locale="it-IT",
        ignore_default_args=["--use-mock-keychain", "--password-store=basic"],
        accept_downloads=False,
        no_viewport=True,
        timeout=30000,
    )


def main():
    """Restituisce True solo se la sessione resta valida."""
    os.umask(0o077)
    BASE.mkdir(mode=0o700, parents=True, exist_ok=True)
    PROFILE.mkdir(mode=0o700, exist_ok=True)
    STATUS.write_text("", encoding="utf-8")
    report("Avvio del profilo Chrome separato di BuyWise.")
    with sync_playwright() as pw:
        with launch(pw.chromium) as browser:
            page = browser.pages[0] if browser.pages else browser.new_page()
            report("Primo avvio: " + home(page))
            print(
                "Accedi solo nella finestra Amazon.it appena aperta. Non inserire mai password o codici nel Terminale."
            )
            print(
                "Quando hai finito lascia Chrome aperto. Il test chiuderà e riaprirà solo il profilo BuyWise."
            )
            input("Torna qui e premi solo Invio per iniziare la verifica. ")
            if not browser.pages:
                report("Finestra chiusa prima della verifica.")
                return
            result = home(browser.pages[0])
            report("Prima del riavvio: " + result)
            if result != "Sessione riconosciuta":
                report("Test interrotto. Nessuna sessione confermata.")
                return
        for n in range(1, 4):
            with launch(pw.chromium) as browser:
                result = home(browser.pages[0] if browser.pages else browser.new_page())
                report(f"Riavvio {n}/3: {result}")
                if result != "Sessione riconosciuta":
                    report("Test interrotto al primo accesso non confermato.")
                    return
        report(
            "Completato. Sessione riconosciuta dopo tre riavvii immediati di Chrome."
        )
    return True


if __name__ == "__main__":
    try:
        main()
    except (KeyboardInterrupt, EOFError):
        report("Prova interrotta.")
    except Error as exc:
        report("Prova non conclusa. Errore Playwright: " + type(exc).__name__)
