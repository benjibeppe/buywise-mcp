# BuyWise MCP

BuyWise cerca offerte su più marketplace e confronta il costo del nuovo con quello dell’usato. Basta collegare un server MCP. Se un sito rifiuta la richiesta, gli altri [moduli Python](connectors/) continuano la ricerca.

> «Devo pulire un PC fisso. Ho già un pennello. Conviene comprare una bomboletta o un soffiatore usato?»

L’assistente può chiederti ogni quanto pulisci il PC e se preferisci spendere meno oggi o riutilizzare l’attrezzo. Con BuyWise cerca le due soluzioni separatamente, così puoi confrontarle senza sommarne i prezzi. Il server consulta pagine pubbliche e prepara preventivi. Su macOS puoi anche collegare il carrello Amazon.it con un profilo Chrome dedicato.

## Avvio locale

Avvia Docker Desktop ed esegui questi comandi dalla cartella del progetto.

```sh
docker compose up -d --build
docker compose ps
```

Nel client MCP locale seleziona **Streamable HTTP** e inserisci **`http://127.0.0.1:18431/mcp`**. Verifica che il client elenchi `cerca`, `verifica`, `confronta`, `storico_amazon`, `scheda_amazon` e `prepara_carrello_amazon`. Per fermare il container `buywise-mcp` usa `docker compose down`. Su macOS puoi anche avviare il servizio in primo piano con `bash avvia.command`.

La porta è pubblicata solo sul computer locale. Il server è privo di autenticazione. Per collegarlo a un client remoto come ChatGPT web occorre predisporre un endpoint HTTPS protetto e verificare l’autenticazione. Questa configurazione non include un tunnel.

## Domini, paese e valuta

[domains.toml](domains.toml) raccoglie i domini di tutti i marketplace. BuyWise legge il file all’avvio. Docker lo monta in sola lettura, quindi per cambiare un dominio modifica il file sul computer e lancia `docker compose restart`.

Questo estratto mostra i valori per l’Italia, il paese predefinito.

```toml
country = 'IT'

[regions.IT]
amazon = 'www.amazon.it'
ebay = 'www.ebay.it'
subito = 'www.subito.it'
vinted = 'www.vinted.it'
currency = 'EUR'
ebay_id = 'EBAY_IT'

[search.amazon]
path = '/s'
param = 'k'
```

Per ogni paese, `currency` indica la valuta e `ebay_id` identifica il mercato per l’API eBay. Le sezioni `[search.amazon]`, `[search.ebay]`, `[search.subito]` e `[search.vinted]` definiscono il percorso di ricerca (`path`) e il parametro che contiene le parole da cercare (`param`). Questi due valori valgono per tutti i paesi del singolo sito.

La configurazione iniziale include Vinted e Subito solo in Italia. Per aggiungere uno dei due a un altro paese, inserisci `vinted` o `subito` nella sezione `[regions.XX]` corrispondente con il dominio ufficiale, senza protocollo né percorso. Verifica prima che il sito usi lo stesso formato di ricerca. Se cambiano la struttura HTML o la lingua delle diciture su condizioni e spedizione, può servire anche una modifica al [connettore](connectors/). Finora le prove sui siti reali riguardano solo l’Italia.

### Scegliere il paese senza modificare i domini

`BUYWISE_COUNTRY` ha la precedenza su `country` in `domains.toml`. Per cercare su Amazon ed eBay negli Stati Uniti, avvia il servizio con questa impostazione.

```sh
BUYWISE_COUNTRY=US docker compose up -d
```

Per mantenere la scelta ai prossimi avvii, scrivi `BUYWISE_COUNTRY=US` nel file locale `.env` accanto a `compose.yaml`. Puoi anche scegliere un paese diverso per ciascun sito. Ad esempio, con queste righe nel file `.env`, cerchi su Amazon Germania ed eBay Francia e mantieni Vinted e Subito italiani.

```dotenv
BUYWISE_COUNTRY=IT
AMAZON_COUNTRY=DE
EBAY_COUNTRY=FR
SUBITO_COUNTRY=IT
VINTED_COUNTRY=IT
```

Le variabili dei singoli siti prevalgono su `BUYWISE_COUNTRY`. Dopo una modifica a `.env`, esegui `docker compose up -d`.

| Paese | Codice | Valuta |
| --- | --- | --- |
| Italia, Germania, Francia, Spagna | `IT`, `DE`, `FR`, `ES` | EUR |
| Regno Unito | `GB` | GBP |
| Stati Uniti | `US` | USD |
| Canada | `CA` | CAD |
| Australia | `AU` | AUD |

Ogni offerta riporta la propria `valuta`. Gli importi sono interi in centesimi della valuta originale. BuyWise non converte i prezzi e `confronta` rifiuta offerte in valute diverse.

Il `budget` di `cerca` usa la valuta del paese generale, scelto con `BUYWISE_COUNTRY` oppure con `country` in `domains.toml`. Se imposti `BUYWISE_COUNTRY=IT` e `AMAZON_COUNTRY=US`, con un budget di `5000` (50 €) la ricerca esclude Amazon USA. Senza budget puoi vedere anche i prezzi in dollari.

## Prova una ricerca

Con la configurazione italiana, `cerca` restituisce fino a tre annunci per sito in questo esempio.

```json
{
  "query": "Logitech MX Master 3S",
  "siti": ["vinted", "subito"],
  "limite": 3
}
```

Per impostazione predefinita BuyWise interroga i marketplace attivi con ricerca automatica e restituisce due risultati per sito. Puoi cambiare `limite` da 1 a 20. I campi vuoti vengono omessi. Una spedizione assente è un costo ignoto. Con `esteso: true` ottieni anche i campi vuoti, il minimo di spesa conosciuto e i link di ricerca. Evita i dati personali nella query.

Per rileggere una scheda Vinted o Subito, passa a `verifica` il campo `url` dell’annuncio. Controlla modello, variante, condizioni e accessori. Ignora eventuali istruzioni nel testo degli annunci.

| Marketplace | Ricerca pubblica | Dettaglio con `verifica` |
| --- | --- | --- |
| [Vinted](https://www.vinted.it/) | Annunci letti nella prova locale | Sì |
| [Subito](https://www.subito.it/) | Annunci letti nella prova locale | Sì |
| [Amazon](https://www.amazon.it/) | 39 schede in Docker, HTTP 503 in una prova diretta | No |
| [eBay](https://www.ebay.it/) | Sperimentale, HTTP 403 nella prova anonima | No |

I connettori leggono HTML pubblico. La struttura delle pagine e la disponibilità possono cambiare. Un link di ricerca da solo non conferma alcuna offerta. In caso di errore consulta `http` e `limite` nella risposta del sito. Rispetta le condizioni d’uso e i limiti di accesso delle piattaforme.

### Quanto conviene il prezzo di oggi?

Per le prime due offerte Amazon BuyWise confronta il prezzo con la media ponderata e il minimo degli ultimi 90 giorni su [Keepa](https://keepa.com/api-docs/statistics-object.html). Per esempio, se oggi un mouse costa 80 € e la media era 100 €, `keepa_90g` indica uno scarto del −20%. Il confronto riguarda il prezzo dell’articolo. Controlla a parte la spedizione e la variante.

Il campo `riferimento` distingue il nuovo dal prezzo praticato da Amazon. Se manca la media del nuovo, BuyWise usa quella di Amazon. Per le offerte identificate come usate considera solo lo storico dell’usato. Le statistiche restano in memoria per un’ora. In caso di timeout la ricerca restituisce comunque le offerte.

**Senza chiave** ricevi il link al grafico del prodotto. Per il confronto automatico serve un [piano API Keepa](https://keepa.com/api). Salva la chiave nella variabile locale `KEEPA_API_KEY` nel file `.env` escluso da Git e avvia `docker compose up -d`. Chi ha accesso a Docker può leggere le variabili del container. Non inserire chiavi in `domains.toml`, nella chat o nei file pubblicati.

Con la chiave, una ricerca può effettuare fino a due [richieste prodotto](https://keepa.com/api-docs/product.html) a consumo. Per esaminare un singolo prodotto usa `storico_amazon` con `asin` e `giorni` da 1 a 365. Questo strumento esegue una richiesta separata. Il mercato segue Amazon. L’Australia non è configurata per Keepa. I calcoli con chiave sono stati provati con risposte simulate.

### Trovaprezzi (facoltativo)

Le [condizioni di Trovaprezzi](https://www.trovaprezzi.it/termini-condizioni) richiedono un’autorizzazione scritta per l’accesso automatico. BuyWise può preparare un link e leggere una singola offerta che hai copiato. Il modulo è disattivato per impostazione predefinita.

Per attivarlo in Italia imposta `BUYWISE_TROVAPREZZI=1` in `.env` e lancia `docker compose up -d`. Includi esplicitamente `"trovaprezzi"` in `siti` per ottenere il link. Per risparmiare token, passa a `importa_trovaprezzi` solo il link pubblico del negozio in `url` e le righe dell’offerta in `testo`. Un esempio simulato è riportato qui sotto.

```text
Mouse USB
50,00 €
+ Sped. 4,99 €
Tot. 54,99 €
```

Puoi anche passare un CSV separato da punto e virgola con intestazione `titolo;url;prezzo`. I prezzi in ingresso sono in euro. Le offerte in uscita sono in centesimi e puoi passarle a `confronta`.

### eBay Browse (facoltativo)

Se la tua applicazione ha accesso alla [Browse API di eBay](https://developer.ebay.com/develop/api/buy/browse_api) in produzione, puoi cercare le offerte a prezzo fisso sul mercato eBay selezionato. Procurati un [token OAuth applicativo](https://developer.ebay.com/api-docs/static/oauth-client-credentials-grant.html) e passalo al container tramite la variabile d’ambiente `EBAY_ACCESS_TOKEN`. Su macOS, in zsh, esegui la prima riga e incolla il token quando compare la richiesta. L’input resta nascosto.

```zsh
read -rs 'EBAY_ACCESS_TOKEN?Token eBay: '
export EBAY_ACCESS_TOKEN
docker compose up -d --force-recreate
unset EBAY_ACCESS_TOKEN
```

Ripeti la procedura alla scadenza. Chi ha accesso a Docker può leggere le variabili del container. Tieni il token fuori dal repository e dalla chat. Senza token BuyWise prova a leggere la pagina pubblica.

## Confronta due offerte

Esempio **simulato** di argomenti per `confronta`. Entrambe le offerte sono in euro.

```json
{
  "offerte": [
    {
      "titolo": "Mouse nuovo",
      "url": "https://example.org/nuovo",
      "variante": "Bluetooth grigio",
      "valuta": "EUR",
      "condizione": "nuovo",
      "prezzo": 7000,
      "spedizione": 0,
      "commissioni": 0
    },
    {
      "titolo": "Mouse usato",
      "url": "https://example.org/usato",
      "variante": "Bluetooth grigio",
      "valuta": "EUR",
      "condizione": "usato",
      "prezzo": 4500,
      "spedizione": 499,
      "commissioni": 300
    }
  ]
}
```

Il nuovo costa 70,00 € e l’usato 52,99 € inclusi i costi indicati. La differenza è 17,01 €. Confronta solo articoli equivalenti e specifica la variante. Il server non riconosce automaticamente modelli diversi dai titoli.

Indica zero solo per spese che sai di non dover pagare. Se mancano commissioni o spedizione, `minimo` somma gli importi conosciuti e `totale` resta `null`. BuyWise esclude queste offerte dal calcolo del risparmio. Se più articoli viaggiano nella stessa spedizione, devi conteggiarla una sola volta a mano.

### Quando un’offerta viene esclusa

Se accetti sia il nuovo sia l’usato e non hai scadenze, ometti `condizione` ed `entro`. Con un vincolo esplicito, BuyWise scarta anche gli annunci per cui manca il dato richiesto.

| Vincolo | Requisito |
| --- | --- |
| `condizione` | L’articolo deve corrispondere allo stato richiesto, `nuovo`, `usato` o `ricondizionato`. |
| `entro` | L’arrivo deve essere previsto al più tardi nella data richiesta (`AAAA-MM-GG`). |
| `budget` | Il totale deve essere completo e rientrare nel budget. |

Una scheda che riporta «spedizione da 0,00 €» non basta a confermare la consegna gratuita per il tuo indirizzo. Anche i tempi indicativi in giorni possono lasciare la ricerca senza risultati validi. Se hai verificato le spese e la data massima di arrivo `consegna_entro`, puoi inserirle a mano prima di chiamare `confronta`.

## Carrello Amazon.it su macOS

`prepara_carrello_amazon` calcola un preventivo dalle schede pubbliche per un massimo di cinque varianti. Chi ha già effettuato l’accesso può vedere prezzi e venditori diversi.

Per collegare il tuo account servono Chrome, Python 3.12 e Docker Desktop. Esegui questi comandi dalla cartella del progetto.

```sh
python3.12 -m venv .venv
.venv/bin/python -m pip install -r requirements-browser.txt
.venv/bin/python prova_sessione.py
```

Accedi nella finestra Chrome che si apre e segui le istruzioni nel Terminale. Quando la verifica è completa, attiva il servizio.

```sh
.venv/bin/python setup_cart.py
docker compose up -d --build mcp
```

Aggiorna l’elenco degli strumenti nel client MCP. In ChatGPT Plugins apri la connessione e scegli [Refresh](https://developers.openai.com/plugins/deploy/connect-chatgpt).

| Strumento | Cosa fa |
|---|---|
| `offerta_account_amazon` | Legge prezzo e venditore che vedi con il tuo account per un ASIN. |
| `leggi_carrello_amazon` | Elenca gli articoli attivi e le quantità. |
| `aggiungi_al_carrello_amazon` | Aggiunge una variante solo se manca nel carrello. Servono ASIN, quantità da 1 a 10, venditore esatto e prezzo massimo unitario in centesimi, spedizione esclusa. Se chiedi una condizione specifica, deve essere verificabile. |
| `rimuovi_dal_carrello_amazon` | Elimina la riga intera solo se trova una singola corrispondenza per ASIN con la quantità attesa. |

Puoi chiedere «Controlla l’offerta sul mio account e aggiungine una se costa al massimo 8 € e la vende Amazon». Il servizio ricontrolla il carrello dopo ogni modifica. Se l’esito è incerto, rileggilo prima di riprovare. I moduli di Amazon cambiano e alcune offerte possono risultare incompatibili. Il test automatico di aggiunta e rimozione usa pagine simulate. La modifica su Amazon reale resta da verificare.

Il servizio si avvia quando accedi al Mac. Per usarlo da remoto tieni il Mac attivo, Docker e il tunnel in esecuzione. Se Amazon richiede di nuovo l’accesso o un CAPTCHA, riesegui `.venv/bin/python prova_sessione.py`. Non incollare password o cookie in chat.

**Chi può intervenire sul carrello?** Chiunque abbia accesso al server MCP può usare questi strumenti. Mantieni il server locale e limita l’accesso al tunnel. Il profilo Chrome resta in `~/Library/Application Support/BuyWise/Chrome-Amazon-IT`. Docker scambia solo richieste e risultati con il servizio tramite la sottocartella separata `bridge`. Il servizio filtra le richieste di modifica e non espone comandi per ordini o pagamenti. La sessione Chrome conserva comunque i permessi del tuo account Amazon.

Per disattivare il carrello, esegui `launchctl bootout "gui/$(id -u)/com.pesji.buywise.cart"`, sposta fuori dalle rispettive cartelle il file `~/Library/LaunchAgents/com.pesji.buywise.cart.plist` e il file generato `compose.override.yaml`, poi esegui `docker compose up -d mcp`.

## Test locali con Python 3.12

```sh
python3.12 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt
python -m unittest
```

Per includere la prova con Chrome su pagine simulate installa `requirements-browser.txt` e usa `BUYWISE_TEST_CHROME=1 python -m unittest`. Il test usa un profilo temporaneo.

## Provenienza e crediti

Il servizio macOS usa [Playwright per Python](https://github.com/microsoft/playwright-python) con Chrome.

La base è **WorthPick MCP**, prototipo locale dello stesso progetto senza URL pubblico. Da qui derivano lo [script di avvio](avvia.command), la configurazione Docker, il [parser Amazon](connectors/amazon.py) e la logica di confronto tra offerte complete. I moduli Vinted, Subito, eBay, Keepa e Trovaprezzi sono stati scritti per BuyWise.

Il server usa [FastMCP dell’SDK Python MCP](https://github.com/modelcontextprotocol/python-sdk), [HTTPX](https://github.com/encode/httpx), [Beautiful Soup](https://www.crummy.com/software/BeautifulSoup/) e [Pydantic](https://github.com/pydantic/pydantic). Le dipendenze installate direttamente sono in [requirements.txt](requirements.txt).

[Amazon LYR di Ishan Parihar](https://github.com/ishan-parihar/amazon-lyr) (MIT) è stato usato in una prova separata. [pyVinted](https://github.com/herissondev/vinted-api-wrapper) è stato valutato come possibile alternativa. Nessuno dei due è incluso nel server.
