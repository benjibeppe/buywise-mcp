"""Lettura pubblica con Chrome locale, senza profilo del carrello o login."""

import asyncio
import re
from contextlib import suppress

import httpx

# Chrome non ha raggiunto il sito: nessuna risposta possibile.
MAI_CONNESSO = re.compile(
    r"net::ERR_(INTERNET_DISCONNECTED|NAME_NOT_RESOLVED|ADDRESS_UNREACHABLE"
    r"|CONNECTION_(REFUSED|TIMED_OUT))"
)


class NonDisponibile(Exception):
    """Il browser non è partito. Nessuna richiesta inviata."""


def ammessa(request):
    url = request.url
    return (
        request.method == "GET"
        and url.scheme == "https"
        and url.netloc == b"www.amazon.it"
        and not url.userinfo
        and not url.fragment
        and bool(re.fullmatch(r"/s/?|/dp/[A-Z0-9]{10}", url.path))
    )


async def documento(browser, url, ricevuta):
    """Una sola navigazione. Chrome non deve seguire redirect o scaricare altre risorse."""
    from playwright.async_api import Error

    context = await browser.new_context(
        java_script_enabled=False, service_workers="block"
    )
    page = await context.new_page()
    session = await context.new_cdp_session(page)
    partita = False

    async def controlla(event):
        nonlocal partita
        req = event["request"]
        params = {"requestId": event["requestId"]}
        with suppress(Error):
            if (
                not partita
                and event["resourceType"] == "Document"
                and req["method"] == "GET"
                and req["url"] == url
            ):
                partita = True
                await session.send("Fetch.continueRequest", params)
            else:
                await session.send(
                    "Fetch.failRequest", params | {"errorReason": "BlockedByClient"}
                )

    session.on("Fetch.requestPaused", controlla)
    await session.send("Fetch.enable", {"patterns": [{"urlPattern": "*"}]})
    risposta = None

    def osserva(response):
        nonlocal risposta
        if response.url == url and response.request.is_navigation_request():
            risposta = response
            ricevuta(response.status, response.headers)

    page.on("response", osserva)
    try:
        await page.goto(url, wait_until="commit", timeout=9500)
    except Error:
        if risposta is None:
            raise
    if risposta is None:
        raise httpx.RemoteProtocolError("Chrome senza risposta")
    stato = risposta.status
    headers = {
        k: v
        for k, v in risposta.headers.items()
        if k in ("location", "retry-after", "content-type")
    }
    if 300 <= stato < 400:
        return stato, headers, b""
    rifiutata = stato in (403, 429, 503)
    try:
        async with asyncio.timeout(0.25 if rifiutata else 7):
            return stato, headers, await risposta.body()
    except (Error, TimeoutError):
        if rifiutata:
            return stato, headers, None  # Il rifiuto è certo, il testo no.
        raise httpx.ReadTimeout("Corpo non ricevuto da Chrome") from None


async def invia(request, ricevuta):
    try:
        from playwright.async_api import Error, async_playwright
    except ImportError:
        raise NonDisponibile from None

    if not ammessa(request):
        raise ValueError("Pagina non prevista per la lettura pubblica")
    avviato = False
    try:
        async with (
            async_playwright() as pw,
            await pw.chromium.launch(
                channel="chrome", chromium_sandbox=True
            ) as browser,
        ):
            avviato = True
            stato, headers, corpo = await documento(browser, str(request.url), ricevuta)
    except (Error, OSError) as exc:
        if not avviato:
            raise NonDisponibile from None
        if MAI_CONNESSO.match(str(exc).removeprefix("Page.goto: ")):
            raise httpx.ConnectError("Chrome non connesso") from None
        raise httpx.ReadError("Lettura Chrome interrotta") from None
    risposta = httpx.Response(
        stato, headers=headers, content=corpo or b"", request=request
    )
    risposta.extensions["corpo_letto"] = corpo is not None
    return risposta
