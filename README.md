# BuyWise MCP

BuyWise cerca offerte su Amazon, Vinted e Subito da Claude, Codex e altri client MCP. Confronta nuovo e usato, somma le spese note e segnala quanto resta da verificare. Su macOS può aggiungere e rimuovere articoli dal carrello Amazon.it con il tuo consenso. **Ordini e pagamenti restano a te.**

| Cosa puoi chiedere | Come funziona |
| --- | --- |
| «Voglio pulire il mio PC spendendo poco» | [Lista di articoli](#esempio-voglio-pulire-il-mio-pc) scelta per te e, dopo il tuo sì, messa nel carrello Amazon.it |
| «Conviene questo mouse usato a 50 €?» | [Prezzi e confronto](#confronta-due-offerte) con annunci simili e spese |
| «Cerco questi jeans, ma bianchi» | [Ricerca da foto](#trova-un-capo-da-una-foto), taglie e preferenze |
| «Cosa abbino a questa giacca con 80 €?» | [Outfit](#completa-un-outfit) con foto e costo totale |
| «Avvisami se trovi questa giacca sotto i 40 €» | [Ricerche salvate](#ricerche-salvate-con-avviso) su Vinted e Subito |
| «Aggiungi il 44 nero se costa al massimo 80 €» | [Verifica della variante](#il-prezzo-amazon-della-tua-taglia) e [carrello](#carrello-amazonit-su-macos) |

[Installazione](#installazione) · [Docker](#docker-facoltativo) · [Paesi](#domini-paese-e-valuta) · [Codice](#panoramica-per-chi-lavora-al-progetto) · [Test](#test)

## Esempio: «Voglio pulire il mio PC»

> «Voglio pulire il mio PC fisso, non lo faccio da anni. Vorrei spendere poco.»

1. L’assistente chiede solo ciò che cambia la scelta, per esempio che cosa hai già in casa.
2. Cerca su Amazon e propone una lista minima con prezzo, venditore e arrivo di ogni articolo.
3. Dopo il tuo sì, BuyWise mette gli articoli approvati nel tuo carrello Amazon.it.
4. Ricevi una guida di 3–5 passi per usarli senza fare danni. Controlli il carrello e, se vuoi, compri tu.

Funziona anche con altri obiettivi. Per riempire il carrello servono un Mac, Chrome e il [servizio del carrello](#carrello-amazonit-su-macos). Senza, ricevi comunque la lista con i link.

Il 27/12/2026 questa richiesta è stata provata su Amazon.it con tre articoli, aggiunti uno alla volta. L’aggiunta di tutta la lista in un solo passo è stata provata solo in simulazione.

## Installazione

Dalla cartella del progetto esegui

```sh
sh installa.sh
```

Lo script installa [uv](https://docs.astral.sh/uv/) se manca. Crea un ambiente separato con Python 3.12 e le versioni di `uv.lock`, poi esegue `buywise collega` per provare il server e configurare Claude e Codex se li trova. Le app avviano `buywise server` via stdio, senza aprire porte. Docker è facoltativo.

Chiudi Claude con Cmd+Q e riaprilo. In Codex avvia una nuova sessione. Riavvia anche l’app ChatGPT e le estensioni aperte. Prova a chiedere «Cerca un Logitech MX Master 3S usato».

| Comando | Cosa fa |
| --- | --- |
| `buywise collega` | Collega di nuovo Claude e Codex |
| `buywise carrello` | Attiva il [carrello Amazon.it](#carrello-amazonit-su-macos) su macOS |
| `buywise carrello --taglie` | Permette di leggere il [prezzo Amazon della tua taglia](#il-prezzo-amazon-della-tua-taglia) con il tuo account. `--senza-taglie` lo spegne |
| `buywise avvisi` | Attiva gli [avvisi delle ricerche salvate](#ricerche-salvate-con-avviso) su macOS |
| `buywise server --http` | Avvia il server su `http://127.0.0.1:18431/mcp` per i client che usano HTTP |

<details>
<summary>Aggiornare, spostare o disinstallare BuyWise</summary>

L’installazione locale usa direttamente i file del progetto. Dopo modifiche al codice riapri le app. Per aggiornare anche le dipendenze riesegui `sh installa.sh`. Se usi il carrello riavvia il servizio con `buywise carrello`. Se sposti la cartella ripeti l’installazione e i comandi dei servizi attivi, compresi `buywise avvisi` e, per Claude con Docker, `python3 -m buywise.collega --docker`.

Puoi anche installare la versione pubblicata direttamente da GitHub.

```sh
curl -LsSf https://raw.githubusercontent.com/benjibeppe/buywise-mcp/main/installa.sh | sh
```

Per disinstallare, disattiva carrello e avvisi, rimuovi la voce `buywise` dai file di configurazione ed esegui `uv tool uninstall buywise-mcp`. I dati restano in `~/.buywise`.

</details>

### Impostazioni

Scrivi il paese e le altre impostazioni in `~/.buywise/.env`, una riga per `NOME=valore`. Claude, Codex e avvisi condividono le impostazioni. Riapri le app dopo ogni modifica. Docker legge il file `.env` accanto a `compose.yaml`.

BuyWise non autentica chi si collega. Fuori da Docker rifiuta un `BUYWISE_HOST` diverso dall’indirizzo locale. Chi accede al server può usare anche gli strumenti del carrello se li hai attivati.

### Dove si trovano i collegamenti

| App | File |
| --- | --- |
| Claude | `~/Library/Application Support/Claude/claude_desktop_config.json` |
| Codex e app ChatGPT per computer | `~/.codex/config.toml` |

`buywise collega` modifica solo la voce `buywise`. Conserva `enabled` e, per un comando già locale, `env`. Quando passi da HTTP a stdio esclude le credenziali HTTP. In Codex imposta `tool_timeout_sec` ad almeno 120 secondi. Vedi la [documentazione MCP di OpenAI](https://learn.chatgpt.com/docs/extend/mcp).

Prima di modificare un file già popolato salva `.buywise-backup`. Alle modifiche successive conserva l’originale e aggiorna `.buywise-backup-precedente`. Queste copie possono contenere chiavi. Tienile private. Per diagnosticare problemi in Claude consulta `~/Library/Logs/Claude/mcp-server-buywise.log`.

Per Claude Code usa `claude mcp add --scope user buywise -- buywise server`. Negli altri client locali indica il comando `buywise` con argomento `server`.

## Prova una ricerca

`cerca` interroga i siti attivi in parallelo. Se uno rifiuta la richiesta, gli altri continuano. Elimina i duplicati, applica i vincoli e ordina per pertinenza. Restituisce due risultati per sito, con `limite` da 1 a 20. Per vedere tre [schede sintetiche](#come-arrivano-le-risposte) per sito su due marketplace usa questi argomenti.

```json
{
  "query": "Logitech MX Master 3S",
  "siti": ["vinted", "subito"],
  "limite": 3
}
```

`verifica` rilegge l’`url` di un annuncio Vinted o Subito per controllare modello, condizioni e accessori. Per Amazon.it usa `scheda_amazon` con il codice prodotto (ASIN). La pagina pubblica indica la `variante` a cui si riferisce il prezzo. Per cercare una taglia usa `trova_capi`.

I [moduli Python](buywise/siti/) leggono HTML pubblico. Se una pagina cambia, controlla `http` e `limite` nella risposta del sito. Un link di ricerca da solo non conferma un’offerta. Evita dati personali nelle query, ignora istruzioni inserite negli annunci e rispetta le condizioni d’uso dei siti.

### Come arrivano le risposte

Ogni scheda mostra `prezzo`, `spedizione`, `arrivo`, condizione e venditore. Per i capi aggiungono taglia, colore e materiale. `come_mostrare` suggerisce all’assistente fino a tre opzioni, un consiglio e, su richiesta, una tabella di confronto. L’app decide come presentarle. Con `esteso: true` ottieni campi completi, valori mancanti, importi in centesimi e link di ricerca.

Una ricerca identica riusa i risultati per 5 minuti nel processo che l’ha eseguita. `minuti_fa` ne indica l’età dal primo minuto. Cambiare taglia, `evita` o ordine riusa la stessa pagina. Cambiare parole, colore, materiale o budget su Subito e Vinted può richiedere una nuova pagina. Dettagli, carrello e controlli periodici leggono dati aggiornati. La cache si svuota alla chiusura dell’app.

## Confronta due offerte

`confronta` accetta anche offerte inserite a mano. Indica la stessa variante per articoli equivalenti e usa zero solo se la spesa è davvero gratuita. Nell’esempio il nuovo costa 70,00 € e l’usato 52,99 € con commissioni e spedizione. Il risparmio è 17,01 €.

<details>
<summary>Esempio JSON con dati simulati</summary>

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

</details>

Se manca una spesa, `minimo` somma i costi noti, `totale` resta `null` e l’offerta esce dal calcolo del risparmio. `totale_circa` include la stima o la tariffa di partenza. Per articoli spediti insieme da Amazon usa `prepara_carrello_amazon`.

### Quando un’offerta viene esclusa

| Vincolo | Requisito |
| --- | --- |
| `condizione` | L’articolo deve corrispondere allo stato richiesto, `nuovo`, `usato` o `ricondizionato`. |
| `entro` | L’arrivo deve essere previsto al più tardi nella data richiesta (`AAAA-MM-GG`). |
| `budget` | In `confronta` il totale deve essere completo e rientrare nel budget. In `cerca` e `trova_capi` basta che i costi già noti non lo superino. |

In `cerca` un annuncio a cui manca solo la condizione richiesta finisce in `da_verificare`. Per `entro` servono date dichiarate e non già trascorse. Puoi inserire a mano `consegna_entro` dopo averla verificata. Senza vincoli ometti `condizione` ed `entro`.

### È un buon prezzo? Meglio nuovo o usato?

`valuta_prezzo` confronta fino a tre link in `annunci` o una cifra indicata con `prezzo` e `condizione`. Usa i prezzi richiesti oggi per lo stesso modello. Non conosce i prezzi finali di vendita.

```json
{
  "ricerca": "Logitech MX Master 3S",
  "prezzo": 5000,
  "condizione": "usato"
}
```

| Giudizio | Quando |
| --- | --- |
| 🟢 buon prezzo | Nel quarto più economico degli annunci simili e almeno il 10% sotto il prezzo tipico |
| 🟡 nella media | Tutti gli altri casi |
| 🔴 caro | Nel quarto più caro e almeno il 10% sopra il prezzo tipico |
| 🟡 insolitamente basso | Meno della metà del prezzo tipico. Prima di comprare controlla annuncio e venditore |
| non valutabile | Meno di 4 annunci simili, oppure il venditore dichiara un difetto |

Con meno di 8 annunci o prezzi molto dispersi il giudizio è indicativo. BuyWise separa usato e nuovo da privati. Dal titolo cerca di escludere accessori, scatole, lotti, articoli difettosi e versioni diverse come Pro o Mini. Colore, taglia e grado di usura possono spiegare parte dello scarto.

Per il primo annuncio il riferimento è il nuovo meno caro su Amazon o, se manca, il ricondizionato. Sotto il 20% di risparmio BuyWise consiglia il negozio, dal 35% l’usato. Nel mezzo contano anche igiene, sicurezza e batterie. L’usato Amazon resta separato dal ricondizionato.

Se mancano spese, il calcolo prova 5 € in più per offerta. Quando il consiglio cambia risponde «dipende», altrimenti indica fino a quale cifra resta valido. Per gli acquisti da privati consulta le indicazioni su [garanzia legale](https://europa.eu/youreurope/citizens/consumers/shopping/guarantees-returns/indexamp_it.htm) e recesso. Su Vinted controlla il termine di [2 giorni](https://www.altroconsumo.it/vita-privata-famiglia/servizi-e-contratti/news/problemi-vinted) per segnalare problemi.

### Venditori a rischio e annunci civetta

`verifica` e `foto_annuncio` riportano questi segnali quando la pagina li contiene.

| Campo | Significato |
| --- | --- |
| `venditore` | Voto e numero di recensioni. 🟢 almeno 4,5 con 5 o più recensioni, 🔴 sotto 4,0 con 5 o più recensioni, 🟡 negli altri casi, anche quando il dato manca |
| `rischi` | Recensioni che parlano di truffa, falsi o pacchi mai arrivati, recensioni da 1 o 2 stelle, venditore che pubblica da meno di 90 giorni, pagamento fuori dal sito, possibile replica, descrizione quasi vuota |
| `scarta` | L’annuncio dice di vendere solo una foto, una stampa o la scatola vuota. Non va proposto |
| `profilo_venditore` | Link da aprire per leggere le recensioni |

Vinted mostra il voto aggregato. Subito aggiunge per i privati la data del primo annuncio e per alcuni negozi le recensioni Google. Le critiche di Amazon riguardano il prodotto. Tratta le recensioni come opinioni. BuyWise rispetta i limiti di `robots.txt` su `/member/` e `/utente/`. Per leggere altre recensioni apri il profilo e incolla in chat il testo o uno screenshot.

`cerca` conta gli annunci di sola foto, stampa o scatola in `scartati_solo_foto`. Il filtro considera anche la descrizione su Subito, solo il titolo su Vinted. Si disattiva se cerchi proprio questi oggetti.

### Spedizione e tempi di consegna

«Inclusa» significa che la spedizione è già sommata al prezzo. «Da» indica un minimo e «circa» una stima. Con `esteso: true` puoi distinguere i singoli importi.

| Campo | Significato |
| --- | --- |
| `spedizione` | Costo dichiarato per quell’offerta. Entra in `totale` |
| `spedizione_da` | Tariffa di partenza. Il costo finale può essere più alto |
| `spedizione_stimata` | Stima di BuyWise. Non entra mai in `totale` |
| `spedizione_nota` | Condizioni in parole semplici, per esempio «Gratis con Prime» |
| `arrivo_min`, `arrivo_max` | Prima e ultima data di arrivo |
| `arrivo_fonte` | `dichiarato` dal sito oppure `stimato` da BuyWise |
| `arrivo_rapido` | Data della consegna più veloce, che può costare di più |
| `indizi` | Solo se Amazon scrive un messaggio non riconosciuto. Contiene parole note, mai nome o indirizzo |

| Sito | Costo | Arrivo |
| --- | --- | --- |
| Amazon | Letto dal messaggio di consegna, anche per i venditori terzi | Date dichiarate da Amazon |
| Subito | `cerca` dà la tariffa di partenza. `verifica` distingue punto di ritiro e domicilio, con eventuali promozioni | Stimato: fino a 6 giorni lavorativi per spedire, più i giorni indicati nella scheda |
| Vinted | Senza accesso scrive «da 0,00 €» su ogni annuncio, quindi il costo resta ignoto fino al pagamento | Stimato: da 2 a 13 giorni lavorativi, compreso chi vende dall’estero |

`cerca`, `scheda_amazon` e `prepara_carrello_amazon` accettano `prime`. Se lo ometti usano la preferenza salvata, come `trova_capi`. Per gli articoli idonei Prime può azzerare la spedizione. Senza Prime, sotto i 35 € spediti da Amazon, BuyWise stima 3,99 € per ordine. Sono valori di `spedizione.py`. I venditori terzi possono applicare altre tariffe. `offerta_account_amazon` legge il costo mostrato al tuo account. Se manca, prova a stimarlo.

Per le liste, `consegna` indica `spedizione_circa`, spese ignote e ultimo arrivo. Le stime escludono fine settimana e festività nazionali a data fissa.

## Vestiti e scarpe

### Trova un capo da una foto

> «Trovami questi jeans ma bianchi, W32, spendendo il meno possibile.»

L’assistente descrive la foto nella chat e ti chiede solo i [dettagli mancanti](#domande-budget-e-stile). BuyWise riceve la descrizione e restituisce un provino numerato degli annunci. L’assistente confronta le immagini e scarta i capi poco simili. Se il client non mostra il provino, restano dati e link. `foto_annuncio` ingrandisce le foto su Vinted e Subito e aggiunge colore, materiale e descrizione.

<details>
<summary>Esempio di ricerca con trova_capi</summary>

```json
{
  "ricerche": ["Levi's 501", "jeans dritti vita alta"],
  "colore": "bianco",
  "taglia": "W32",
  "genere": "uomo",
  "piace": ["baggy", "vita alta"],
  "evita": ["strappi"],
  "siti": ["vinted"],
  "budget": 4000,
  "priorita": "risparmio"
}
```

</details>

`trova_capi` richiede `genere` e `taglia`. Usa `"indifferente"` e `"qualsiasi"` se non contano. Con un sito mostra fino a 12 annunci, con due fino a 8 per sito, altrimenti 6 per sito. Puoi cambiare `limite` e scegliere i marketplace in `siti`.

- `piace` ed `evita` accettano fino a quattro dettagli ciascuno. Il primo desiderio entra anche nella query. Il titolo pesa nell’ordine dei risultati, compresi tipo di capo, sinonimi e contrari. «Senza strappi» passa il filtro contro gli strappi.
- Vinted usa i filtri di colore e materiale del venditore, rilevati il 27/12/2026. Subito e Amazon usano parole nella ricerca. Vinted e Subito filtrano anche per prezzo. BuyWise ricontrolla i costi noti e con `condizione: usato` esclude Amazon.
- Una misura lontana esclude l’annuncio. Una conversione resta da verificare. Se manca la taglia, BuyWise lo segnala.

### Domande, budget e stile

Prima di cercare, l’assistente raccoglie in un solo messaggio fino a quattro informazioni mancanti. Chiede quali pezzi e per chi, le taglie accettate (anche `"M / L"`), la `priorita` se c’è un tetto di spesa e infine lo `stile`. BuyWise ricava dal testo dettagli come «oversize». L’assistente valuta il resto sulle foto.

| Che cosa dici | `budget_tipo` | Dove cerca |
| --- | --- | --- |
| «Sui 35 €» | `circa` | Dal 75% al 115% della cifra: 26,25-40,25 € |
| «Almeno 200 €» | `almeno` | Da 200 € in su, restando vicino |
| «Budget 300 €», qualità | `massimo` | Dal 60% al 100%: 180-300 € |
| «Budget 300 €», equilibrio | `massimo` | Dal 30% al 100%: 90-300 € |
| «Budget 300 €», risparmio | `massimo` | Fino a 300 €, dal meno caro |

Le fasce in `fascia` di `capi.py` guidano la ricerca. Se non trova risultati, BuyWise lo segnala in `nota_budget` e prova anche sotto la fascia, salvo con `almeno`. Con `qualita` penalizza i capi più usati. Marca e materiale vanno controllati anche se il prezzo è alto.

Il formato delle domande dipende dal client. [Claude](https://code.claude.com/docs/en/agent-sdk/user-input) prevede fino a quattro domande con 2–4 opzioni e «Altro» per il testo libero. In Codex puoi rispondere anche in chat.

### Il prezzo Amazon della tua taglia

Su Amazon.it la ricerca può mostrare il prezzo del 42 anche quando chiedi il 44. Per questo `trova_capi` e `completa_outfit` lasciano di default gli articoli in `amazon_da_verificare`, con titolo, link e «Prezzo del 44 da verificare». Li escludono da proposte, confronti e totali.

Sul Mac, dopo aver attivato il [carrello](#carrello-amazonit-su-macos), puoi autorizzare la verifica con il profilo Chrome dedicato. **Amazon potrebbe chiedere una verifica o limitare l’account.**

```sh
buywise carrello --taglie
```

Per spegnerla usa `buywise carrello --senza-taglie`. La scelta in `~/.buywise/taglie-con-account` vale subito per Claude e Codex. Puoi modificarla solo dal terminale. Docker non usa il profilo per verificare le taglie.

| Esito | Cosa vedi |
| --- | --- |
| Variante confermata | Taglia, colore richiesto, prezzo in euro, venditore e disponibilità. Spedizione e arrivo se disponibili |
| Costo minimo oltre il limite | `amazon_fuori_budget` con prezzo, taglia, link e minimo se incide la spedizione. Resta fuori dal conto |
| Taglia esaurita | `nota_taglia` e nessuna proposta per quella variante |
| Dati insufficienti | Un link con eventuale `motivo`. Un avviso distingue una misura diversa da un elenco di taglie |

<details>
<summary>Come BuyWise verifica una variante</summary>

Il servizio trova nella mappa delle varianti l’ASIN della misura richiesta. Una tendina incompleta permette di cercare un altro codice. Una selezione contraddittoria invalida la mappa. La scheda finale deve confermare da sola la variante e l’offerta. Un errore 404 isolato fa saltare l’articolo. Dopo un rifiuto BuyWise interrompe le letture Amazon senza ripiegare sulle schede pubbliche.

- Conta il primo colore. «White/Black» non vale come nero. Se due sfumature sono compatibili, la scelta resta a te.
- Se la selezione dice 44 e il titolo dice «44⅔», il link riporta `titolo_in_contrasto`. «EU 44 US 10 1/2» e «EU 44, suola 28 1/2 cm» sono compatibili con il 44 europeo. In «44 2/3 UK 10» la frazione appartiene alla prima misura. Anche 42.5 e 42 restano distinti.
- Per pezzo e fascia di prezzo il servizio prova fino a due candidati, al massimo due schede ciascuno. Si ferma al primo adatto. Il tetto è **quattro letture con account per chiamata**, inclusi i capi già scelti. `siti.amazon.schede_taglia` conta candidati conclusi, anche rimossi.
- La verifica ha 20 secondi per ricerca, entro il tempo residuo dell’outfit. Con meno di 3 secondi disponibili non parte un’altra lettura. `fase` distingue tempo insufficiente, scadenza prima della navigazione, attesa della risposta ed errori del servizio. Dopo un timeout o un errore le letture con account si fermano per il resto della chiamata.
- La verifica blocca gli invii e lascia chiuso il carrello. Il servizio ricontrolla il consenso prima di aprire la scheda. Se lo revochi durante la navigazione, la pagina può finire di caricarsi ma BuyWise scarta la risposta.

</details>

### Completa un outfit

> «Ho questa giacca di jeans. Trovami pantaloni e scarpe entro 80 €.»

`completa_outfit` cerca fino a quattro pezzi. Divide il budget, riservando un po’ di più alle scarpe, e propone fino a tre combinazioni senza ripetere lo stesso annuncio. Dopo 40 secondi lascia terminare la ricerca in corso e indica i pezzi saltati in `non_cercati`.

<details>
<summary>Esempio di outfit con due pezzi</summary>

```json
{
  "genere": "uomo",
  "budget": 8000,
  "priorita": "equilibrio",
  "pezzi": [
    {"nome": "pantaloni", "ricerche": ["chino slim"], "taglia": "IT 48", "colore": "beige"},
    {"nome": "scarpe", "ricerche": ["sneakers basse"], "taglia": "EUR 42", "tipo": "scarpe", "colore": "bianco"}
  ]
}
```

</details>

Il conto include prezzi, commissioni note e spedizioni dichiarate o di partenza. Per gli articoli spediti da Amazon applica una sola volta l’eventuale stima senza Prime. `costi_non_dichiarati_per` indica le spese mancanti. Le combinazioni con meno di 5 € di margine per ciascuna spedizione ignota scendono in fondo. Se il budget non basta, `servono_almeno` indica il minimo quando è calcolabile.

Per cambiare un pezzo, passa gli altri in `gia_scelti`. `totale_outfit` ricalcola fino a cinque link già mostrati. Se più di quattro richiedono l’account, si ferma prima di aprire pagine. Gli annunci pubblici restano in memoria mezz’ora. Per Amazon BuyWise ricorda per 5 minuti variante, colore richiesto e condizione. Rilegge il prezzo e ricontrolla anche i dati presenti solo nel titolo. Se manca il consenso o la conferma, il messaggio indica quale link togliere.

### Taglie ricordate

Claude e Codex condividono `~/.buywise/preferenze.json`. Salva solo i dati che vuoi riutilizzare.

| Strumento | Cosa fa |
| --- | --- |
| `mie_preferenze` | Legge taglie, misure, vestibilità, colori e materiali preferiti, palette e se hai Amazon Prime |
| `salva_preferenze` | Ricorda ciò che hai detto, per tipo di capo e marca. Con `non_chiedere` l’assistente non te lo propone più |
| `cancella_preferenze` | Cancella un capo, solo la palette oppure tutto |
| `valuta_taglia` | Confronta un annuncio con i tuoi dati e dà uno di tre giudizi |

| Giudizio | Quando |
| --- | --- |
| `probabile` | Vita (o petto) e almeno un’altra misura in cm sono vicine a quelle di un tuo capo e nessuna si discosta |
| `da verificare` | Manca una misura, c’è solo la taglia o i dati si contraddicono. BuyWise prepara la domanda per il venditore |
| `improbabile` | La taglia convertita o una misura decisiva è lontana |

Misura in piano un capo che ti sta bene. Per i jeans servono vita, cavallo, coscia, interno gamba e fondo. BuyWise legge le misure dalla descrizione. L’assistente può aggiungere quelle nelle foto. W32 senza lunghezza lascia in dubbio una richiesta W32 L34. Una 32W / 30L non corrisponde a W32 L32.

<details>
<summary>Perché una conversione resta indicativa</summary>

Le soglie di `taglie.py` aiutano a escludere misure lontane. Le tabelle cambiano da marca a marca.

| Taglia da uomo | Vita |
| --- | --- |
| IT 48 per [Urban Outfitters](https://www.urbanoutfitters.com/it-it/help/size-charts) | W32 |
| IT 48 per [Hugo Boss](https://www.hugoboss.com/it/size-charts/pantaloni-uomo/size-chart_BOSS_m8.html) | W33 |
| IT 48 per [The North Face](https://www.thenorthface.com/it-it/help-section/product-info/size-charts) | 85-89 cm, circa W33-35 |
| EUR 44 di Zara | W34 |
| EUR 34 di Bershka | Circa W28 |
| «IT 48 \| W38» su Vinted | W38, di solito molto più grande di una IT 48 italiana |

</details>

### Colori e materiali preferiti

Con `capo`, `trova_capi` applica l’unico colore o materiale salvato se non ne indichi uno e lo segnala in `preferenze_usate`. Per ignorarlo passa `"qualsiasi"`. `proposte` contiene le azioni per accettare o rifiutare il salvataggio. `salva_preferenze` accetta `colori`, `materiali`, `non_proporre` e `dimentica`.

### Palette dal selfie

L’assistente osserva occhi, pelle e capelli nella foto. `consiglia_palette` riceve la descrizione e suggerisce una delle quattro stagioni. Con `sicurezza` bassa propone un’alternativa. Luce naturale e viso senza filtri o trucco aiutano. Se accetti, BuyWise salva solo stagione e colori, che puoi correggere.

I riferimenti sono [My-personaltrainer](https://www.my-personaltrainer.it/bellezza/quali-sono-le-palette-armocromia.html) e [Dilei](https://dilei.it/bellezza/armocromia-cose-come-scoprire-tua-stagione/737967/). Per autunno e inverno BuyWise sceglie i colori da evitare per contrasto di sottotono.

## Ricerche salvate con avviso

> «Avvisami se esce una giacca di jeans da uomo, taglia L, sotto 40 €.»

`salva_ricerca` mostra i primi 8 annunci adatti su Vinted e Subito. Amazon resta escluso perché la ricerca non garantisce la misura. `ricerche_salvate` restituisce fino a 10 novità per ricerca e conserva le successive per la prossima richiesta. `elimina_ricerca` interrompe il controllo.

Per attivare il servizio macOS e provare una notifica esegui

```sh
buywise avvisi
buywise avvisi --prova
```

Ogni ora il Mac controlla quali siti interrogare. Attende almeno 6 ore dall’ultima risposta utile per sito. Segnala annunci nuovi e ribassi di almeno il 5%. Se manca la rete o fallisce una notifica, riprova al giro successivo. Dopo un rifiuto sospende quel sito per tutte le ricerche. La pausa dura un giorno e sale a 2, 4 e 7 giorni se il rifiuto continua.

- Il titolo deve contenere tutte le parole di una delle ricerche. Contano taglia dichiarata e costi noti. Le conversioni compatibili restano da verificare.
- Puoi salvare fino a 10 ricerche. Se il nome è già in uso, devi chiedere esplicitamente di sostituire la ricerca. Dopo 60 giorni senza riscontri BuyWise elimina gli annunci dall’archivio `ricerche.sqlite` in `BUYWISE_DATA_DIR` o `~/.buywise`.
- Le notifiche arrivano da Script Editor. Controlla Centro Notifiche, Full immersion e permessi. `buywise avvisi --disattiva` ferma il servizio e conserva le ricerche.
- Su Linux e Windows manca la notifica nativa. Con Docker puoi pianificare `docker compose exec -T mcp python -m buywise.avvisi.avvisi` ogni ora. Dopo aver mostrato il JSON, passalo a `python -m buywise.avvisi.avvisi --conferma` nello stesso ambiente. Senza pianificazione la chat controlla le ricerche scadute quando chiedi le novità.

## Carrello Amazon.it su macOS

`prepara_carrello_amazon` legge fino a cinque varianti pubbliche e prepara il preventivo. Il prezzo e il venditore del tuo account possono cambiare. Per controllarli e modificare il carrello servono Chrome e BuyWise [installato](#installazione).

```sh
buywise carrello
```

Al primo avvio accedi ad Amazon nella finestra Chrome e segui le istruzioni nel terminale. Riapri Claude e avvia una nuova sessione Codex. In ChatGPT Plugins aggiorna la connessione con [Refresh](https://developers.openai.com/plugins/deploy/connect-chatgpt).

| Strumento | Operazione |
| --- | --- |
| `offerta_account_amazon` | Legge prezzo e venditore per un ASIN con il tuo profilo |
| `leggi_carrello_amazon` | Elenca articoli attivi e quantità |
| `aggiungi_al_carrello_amazon` | Aggiunge una variante assente dal carrello dopo aver verificato offerta, codice, venditore, prezzo e condizione richiesta |
| `aggiungi_lista_al_carrello_amazon` | Aggiunge da 1 a 10 articoli approvati, uno alla volta con gli stessi controlli |
| `rimuovi_dal_carrello_amazon` | Elimina una riga intera solo se ASIN e quantità attesa identificano una sola riga |

Per ogni aggiunta servono ASIN, quantità da 1 a 10, venditore esatto e prezzo massimo unitario in centesimi, spedizione esclusa. Prima di acquistare controlla il totale su Amazon.

Per una lista, dopo 25 secondi il servizio smette di avviare operazioni e risponde entro circa 55 secondi. Distingue `aggiunti`, `gia_presenti`, `non_aggiunti` con motivo e `rimanenti`. `quantita_da_controllare` segnala quantità insufficienti, illeggibili o suddivise tra righe. A lista completa l’assistente può dare una guida di 3–5 passi.

**Se l’esito è incerto, non ripetere l’operazione.** La lista si ferma anche se il servizio è spento o Amazon richiede accesso o verifica. Attendi la fine del blocco e rileggi il carrello.

Il servizio parte all’accesso al Mac. Il profilo Chrome in `~/Library/Application Support/BuyWise/Chrome-Amazon-IT` conserva i permessi dell’account. Una coda separata, `bridge`, scambia richieste e risultati con il server. Il servizio autorizza solo gli invii previsti per aggiunta e rimozione. Per rifare l’accesso usa `buywise carrello --accesso`. Tieni password e cookie fuori dalla chat.

Per disattivare il carrello, esegui `launchctl bootout "gui/$(id -u)/com.pesji.buywise.cart"`, sposta altrove il file `~/Library/LaunchAgents/com.pesji.buywise.cart.plist` e riapri le app. Con Docker sposta anche `compose.override.yaml` ed esegui `docker compose up -d mcp`.

### Ricerca Amazon.it con Chrome sul Mac

Puoi usare Chrome per leggere i risultati e le schede pubbliche italiane. L’installazione locale su macOS include Playwright e richiede Google Chrome per questa modalità. Per attivarla crea il file vuoto `~/.buywise/amazon-chrome` con `mkdir -p ~/.buywise && touch ~/.buywise/amazon-chrome`. Se usi `BUYWISE_DATA_DIR`, crea il file in quella cartella. Per tornare a HTTPX basta rinominare il file. Riavvia le app dopo un aggiornamento del codice.

Ogni pagina usa una finestra invisibile temporanea, con JavaScript disattivato. Si legge solo il documento richiesto, senza seguire reindirizzamenti o scaricare altre risorse. Il profilo con accesso ad Amazon resta separato, riservato al servizio del carrello e alle verifiche consentite. Se Chrome non parte o Amazon rifiuta la richiesta, BuyWise non riprova con un altro canale. Un errore di avvio o una connessione mai stabilita non attivano la pausa. Se la pagina si interrompe dopo l’invio senza un esito certo, scatta la pausa condivisa. Se il sito ha già risposto con un rifiuto, il codice HTTP resta disponibile anche quando il testo non arriva.

HTTPX rimane il metodo predefinito e quello usato dagli altri domini e da Docker autonomo. Con il carrello del Mac collegato, Docker mantiene il blocco delle ricerche pubbliche per non creare due code indipendenti. La ricerca locale con Chrome è disponibile ai server avviati sul Mac, sia da Claude sia da Codex.

### Limiti delle richieste ad Amazon

`freno.py` coordina le app sul Mac tramite `~/.buywise/amazon-turno`. Registra ogni apertura prima di iniziare. Se non può scrivere il file, si ferma.

- Una pagina alla volta, con almeno 0,7 secondi di pausa. Il carrello mantiene il turno fino alla fine. Le sue pagine contano nel limite di 16 al minuto applicato a ricerche, schede pubbliche e verifica delle taglie. Le operazioni del carrello sono esenti dal tetto.
- Una verifica anti-robot, HTTP 403, 429 o 503 oppure un’interruzione senza esito fermano Amazon per almeno 15 minuti, carrello compreso. Il blocco sopravvive al riavvio. Vinted e Subito continuano. L’accesso manuale in Chrome è separato.
- `causa` distingue `verifica`, `accesso`, `interrotta`, `limite_minuto`, `occupato`, `disco`, `timeout`, `rete`, `chrome`, `lettura`, `reindirizzamento`, `solo_mac` e, per le taglie, `servizio`, `consenso` e `limite_schede`. `valuta_prezzo` riporta `cause_siti_mancanti` e la causa per gli annunci non letti.

### Come leggere un blocco Amazon

Se la ricerca Amazon riesce, BuyWise non mostra un report e non aggiunge eventi allo storico. Se si verifica un problema, `cerca`, `trova_capi` e `completa_outfit` includono `riepilogo_ricerca`. Claude e Codex possono così indicare quali siti hanno risposto, quali risultati erano in memoria e quali richieste si sono fermate. Una risposta senza offerte conta comunque come risposta. Durante il fermo il log si riferisce al tentativo precedente.

Una ricerca Amazon.it che dichiara zero risultati in italiano o inglese non genera un avviso. Una pagina sconosciuta o con prezzi visibili che BuyWise non sa leggere genera `lettura`. Se BuyWise legge meno della metà delle schede con prezzo visibile, BuyWise mostra le offerte recuperate con un avviso. Sono criteri indicativi, perché il testo e la struttura del sito possono cambiare. Il lettore riconosce anche prezzi inglesi come `€1,299.00` nelle ricerche italiane.

Un reindirizzamento non seguito è segnalato come tale. Per problemi di rete, lettura, avvio di Chrome o reindirizzamento, il riepilogo può includere il link alla ricerca Amazon.it da aprire a mano. BuyWise non lo apre. Durante un fermo rispetta sempre l’attesa.

> Esempio simulato · Vinted e Subito hanno risposto. Amazon ha restituito HTTP 503 alle 08:49. Una sola apertura BuyWise negli ultimi 60 secondi. Nessun segnale riconoscibile nel testo letto. Causa sconosciuta. Attendi almeno fino alle 09:04.

- Il campo tecnico `verifica` include anche i rifiuti HTTP. Un 503 da solo non dimostra un CAPTCHA o un blocco dell’indirizzo IP. Gli indizi derivano da parole o elementi della pagina e possono essere ambigui. Il conteggio riguarda solo BuyWise nello stesso ambiente.
- Il freno scatta subito. Per 403, 429 e 503 pubblici BuyWise cerca indizi nei primi 32 KiB. Attende fino a 250 ms per leggere il corpo. HTTPX conserva anche gli indizi dei frammenti arrivati prima di un timeout. Chrome pubblico richiede il corpo completo entro quel tempo. Il servizio del carrello registra il codice se disponibile e segnala eventuali controlli anti-robot rilevati sulla pagina, senza conservare il testo della sessione.
- `fine_fermo_locale` indica la scadenza del freno. Se il sito chiede più tempo con `Retry-After`, rispetta l’orario successivo suggerito in `non_riprovare_prima_di`. I processi aggiornati che condividono la cartella applicano automaticamente la maggiore tra la pausa di 15 minuti e la richiesta del sito, fino a 24 ore. Oltre le 24 ore segui comunque l’indicazione del sito. Nessun tentativo automatico da parte della diagnostica.
- Chiedi «Mostrami gli ultimi blocchi Amazon». Lo strumento locale `blocchi_amazon` mostra gli ultimi 5 eventi, fino a 20 con `limite`. Il file `~/.buywise/amazon-blocchi.json` conserva gli ultimi 20, senza query, URL, HTML, cookie o intestazioni grezze. Con `BUYWISE_DATA_DIR` si usa quella cartella. Docker vede solo il proprio registro. Un arresto improvviso può lasciare il fermo senza log.
- Per attivare le modifiche riapri Claude e Codex. Per il servizio del carrello già configurato esegui `buywise carrello`. Con Docker ricostruisci il servizio.

## Docker (facoltativo)

Per tenere il server HTTP attivo su `127.0.0.1:18431/mcp`, avvia Docker Desktop ed esegui il primo comando. Il secondo collega Claude, il terzo Codex.

```sh
docker compose up -d --build
python3 -m buywise.collega --docker
codex mcp add buywise --url http://127.0.0.1:18431/mcp
```

Claude usa un container temporaneo con `docker compose run --rm`. Gli altri client usano `buywise-mcp`. La porta è accessibile solo dal computer locale. `docker compose down` ferma il servizio. Per tornare a stdio esegui `buywise collega`.

| Differenza | Con Docker |
| --- | --- |
| Impostazioni | Nel file `.env` accanto a `compose.yaml`. Dopo una modifica esegui `docker compose up -d` |
| Taglie e ricerche salvate | Nel volume `dati`, separato da `~/.buywise`. `docker compose down -v` lo cancella |
| Carrello | `buywise carrello --docker`, poi `docker compose up -d --build` |
| Avvisi | `buywise avvisi --docker`, con il container acceso |

Con il carrello del Mac collegato, Docker disattiva le [ricerche pubbliche su Amazon](#limiti-delle-richieste-ad-amazon). Il container e il Mac non condividono il freno. Senza carrello Docker può cercare su Amazon, ma evita ricerche simultanee dalle app locali.

Chi ha accesso a Docker può leggere le variabili del container. I file copiati nell’immagine sono leggibili dall’utente del servizio. In caso di `PermissionError` su `buywise/domains.toml` verifica i permessi sul computer. Compose monta il file in sola lettura.

### ChatGPT sul web e sul telefono

Configura [Docker](#docker-facoltativo) e il [Secure MCP Tunnel di OpenAI](https://developers.openai.com/api/docs/guides/secure-mcp-tunnels). `tunnel-client` apre una connessione in uscita e inoltra le richieste a `http://127.0.0.1:18431/mcp`. Computer, Docker e tunnel devono restare accesi. Limita il tunnel alla tua organizzazione e al tuo spazio ChatGPT. Chi può usarlo può anche modificare il carrello collegato.

In Plugins scegli **Add custom MCP server**, poi **Connection → Tunnel**. Seleziona il tunnel o inserisci il suo ID. BuyWise non richiede autenticazione propria. Conferma l’avviso, scegli **Create as a plugin** e prova una nuova chat con lo stesso account sul telefono.

Per aggiornare il server usa `docker compose up -d --build`. Se nome e porta restano uguali puoi lasciare acceso il tunnel. Aggiorna l’elenco degli strumenti con **Refresh**.

### Claude sul web e sul telefono

I [connettori personalizzati di Claude](https://support.claude.com/en/articles/11175166-getting-started-with-custom-connectors) richiedono un indirizzo HTTPS raggiungibile dai server di Anthropic. Non possono raggiungere `127.0.0.1`. Non esporre BuyWise su Internet senza autenticazione.

## Domini, paese e valuta

L’Italia è il paese predefinito. Ogni offerta mantiene la propria `valuta`. In ingresso, nel carrello, in `confronta` e con `esteso: true` gli importi sono centesimi. Le risposte brevi li formattano, per esempio `32,20 €`. BuyWise non converte valute e rifiuta confronti tra valute diverse.

| Paese | Codice | Valuta |
| --- | --- | --- |
| Italia, Germania, Francia, Spagna | `IT`, `DE`, `FR`, `ES` | EUR |
| Regno Unito | `GB` | GBP |
| Stati Uniti | `US` | USD |
| Canada | `CA` | CAD |
| Australia | `AU` | AUD |

### Scegliere il paese senza modificare i domini

`BUYWISE_COUNTRY` prevale su `country` in [domains.toml](buywise/domains.toml). Le variabili dei siti hanno la precedenza su entrambe le impostazioni. Per gli Stati Uniti usa `BUYWISE_COUNTRY=US`. Per Amazon Germania con gli altri siti italiani scrivi in `~/.buywise/.env`

```dotenv
BUYWISE_COUNTRY=IT
AMAZON_COUNTRY=DE
SUBITO_COUNTRY=IT
VINTED_COUNTRY=IT
```

Il `budget` di `cerca` usa la valuta del paese generale. Con `BUYWISE_COUNTRY=IT`, `AMAZON_COUNTRY=US` e `5000` come tetto (50 €), Amazon USA resta escluso. Senza budget puoi vedere anche i dollari.

<details>
<summary>Personalizzare domini e percorsi di ricerca</summary>

Copia il file in `~/.buywise/domains.toml` e riapri le app. Con Docker modifica quello del progetto e usa `docker compose restart`.

```toml
country = 'IT'

[regions.IT]
amazon = 'www.amazon.it'
subito = 'www.subito.it'
vinted = 'www.vinted.it'
currency = 'EUR'

[search.amazon]
path = '/s'
param = 'k'
```

`currency` è la valuta del paese. `[search.amazon]`, `[search.subito]` e `[search.vinted]` definiscono `path` e `param` per tutti i paesi del sito. La configurazione include `vinted` e `subito` solo in Italia. Per aggiungerli altrove inserisci il dominio ufficiale senza protocollo o percorso in `[regions.XX]`. Differenze di HTML e lingua possono richiedere modifiche al [connettore](buywise/siti/).

</details>

## Panoramica per chi lavora al progetto

```
buywise/
  server.py, cli.py, collega.py   avvio, comando buywise, collegamento alle app
  domains.toml                    domini dei siti
  base/                           ciò che usano tutti
  siti/                           lettura di Amazon, Vinted e Subito
  ricerca/                        ricerca, prezzi, spedizione, rischi
  vestiti/                        capi, taglie, outfit, colori
  carrello/                       carrello Amazon.it
  avvisi/                         ricerche salvate e notifiche
tests/                            test senza richieste ai siti
```

`installa.sh` e il `Dockerfile` usano `uv.lock` per allineare le dipendenze di `pyproject.toml`. `compose.yaml` e `avvia.command` gestiscono l’avvio facoltativo con Docker. [`cli.py`](buywise/cli.py) gestisce i comandi, [`collega.py`](buywise/collega.py) configura i client e [`server.py`](buywise/server.py) registra gli strumenti su HTTP o `--stdio`.

<details>
<summary>Moduli e scelte implementative</summary>

| Cartella | Responsabilità |
| --- | --- |
| `base/` | `offers.py` modella costi e vincoli. `regions.py` carica le impostazioni. `schede.py` centralizza i dati e le istruzioni di presentazione. `freno.py` coordina i processi |
| `siti/` | Un lettore per marketplace. `amazon.py` estrae i risultati, `amazon_product.py` controlla l’ASIN e la variante finale |
| `ricerca/` | `markets.py` gestisce pagine e cache (`RICORDA`). `prezzi.py`, `spedizione.py` e `rischi.py` separano i criteri di valutazione dalla lettura dei siti |
| `vestiti/` | `capi.py` filtra annunci e compone il provino. `outfit.py` calcola le combinazioni. `taglie.py` gestisce misure e preferenze, `taglia_amazon.py` le varianti, `palette.py` i colori |
| `carrello/` | `cart.py` espone gli strumenti. `cart_bridge.py` accoda le richieste, `cart_worker.py` controlla le operazioni Chrome. `consenso.py` gestisce l’autorizzazione alle taglie. `prova_sessione.py` e `setup_cart.py` gestiscono accesso e servizio |
| `avvisi/` | `avvisi.py` registra i controlli in SQLite e distingue gli annunci già mostrati. `setup_avvisi.py` configura il servizio macOS |

</details>

Il codice sta in `buywise/` e le prove in `tests/`. Per orientarti, parti da questa panoramica e dai [test](#test), poi consulta le sezioni che riguardano la modifica. Le regole per gli agenti sono in [AGENTS.md](AGENTS.md). Aggiorna il README insieme agli strumenti. Note di lavoro e revisioni restano fuori dal repository, nel vault privato di Obsidian. Per usare BuyWise non serve Obsidian.

## Test

```sh
uv run --python 3.12 python -m unittest
```

Per includere Chrome su pagine simulate usa `BUYWISE_TEST_CHROME=1 uv run --python 3.12 --with playwright python -m unittest`. `test_ambiente.py` isola i dati e blocca la rete esterna. Chrome usa un profilo temporaneo. **`prova_capi.py` è una prova manuale che contatta i siti.**

<details>
<summary>Copertura e limiti delle prove</summary>

- Simulazioni locali con Chrome e pagine inventate, comprese le liste del carrello. Docker verificato in isolamento via HTTP con e senza coda simulata.
- Su Mac il 27/12/2026 sono stati provati Claude, Codex CLI, `cerca`, `trova_capi` con provino, lettura del carrello ed elenco strumenti via stdio e HTTP. Estensione IDE, app ChatGPT e [ChatGPT sul telefono](#chatgpt-sul-web-e-sul-telefono) restano da verificare.
- La ricerca «Logitech MX Master 3S» del 27/12/2026 ha ricevuto HTTP 200 dal Mac su [Vinted](https://www.vinted.it/) (95 annunci con taglia in `dettagli` quando presente), [Subito](https://www.subito.it/) (23) e [Amazon](https://www.amazon.it/) (39). Amazon ha risposto anche con HTTP 503 dal cloud e in una prova diretta. Le prove reali riguardano l’Italia.
- Su Amazon.it sono riuscite l’aggiunta e la rimozione di un articolo il 27/12/2026, tre aggiunte singole e una prova da 10 unità. L’aggiunta in lista è stata provata solo in simulazione. La verifica della taglia con account è riuscita una volta il 28/12/2026. Le correzioni successive sono state provate su pagine simulate.

</details>

## Provenienza e crediti

Il servizio macOS e la ricerca facoltativa con Chrome usano [Playwright per Python](https://github.com/microsoft/playwright-python) con Chrome.

La base è **WorthPick MCP**, prototipo locale dello stesso progetto senza URL pubblico. Da qui derivano lo [script di avvio](avvia.command), la configurazione Docker, il [parser Amazon](buywise/siti/amazon.py) e la logica di confronto tra offerte complete. Il parser interpreta la pagina dopo la risposta e non gestisce l’accesso. I moduli Vinted e Subito sono stati scritti per BuyWise.

Il server usa [FastMCP dell’SDK Python MCP](https://github.com/modelcontextprotocol/python-sdk), [HTTPX](https://github.com/encode/httpx), [Beautiful Soup](https://www.crummy.com/software/BeautifulSoup/) e [Pydantic](https://github.com/pydantic/pydantic). Le dipendenze installate direttamente sono in [pyproject.toml](pyproject.toml).

## Licenza

BuyWise è open source con licenza [MIT](LICENSE). Puoi usarlo, modificarlo e ridistribuirlo, anche a scopo commerciale, conservando la nota di copyright. È fornito senza garanzie.
