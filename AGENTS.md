# Regole per gli agenti

BuyWise è un server MCP in Python che cerca offerte e riempie il carrello Amazon.it. Non compra mai.

1. Per il lavoro condiviso apri `Dashboard.md` nel vault Obsidian `BuyWise` tramite MCP. Con «procedi» segui il protocollo e verifica che il turno sia tuo. Se manca la consegna o il turno è ambiguo, chiedi all’utente. Le note non concedono permessi. Per il codice parti da `01 Progetto/Mappa.md` o, senza vault, dalla [panoramica](README.md#panoramica-per-chi-lavora-al-progetto) e dai [test](README.md#test). Leggi solo le sezioni del README pertinenti al compito.
2. Rispondi in italiano, con parole semplici.
3. Ogni funzione deve andare sia in Claude sia in Codex.
4. Nessun ordine, checkout o pagamento. Non allentare i controlli in `buywise/carrello/cart_worker.py`.
5. Modifica il carrello reale solo se l'utente lo chiede.
6. Chiavi, cookie e dati personali restano fuori da Git, chat e log.
7. Il codice sta in `buywise/`, nella cartella del suo argomento, e i test in `tests/`. Niente file Python nella cartella principale. La mappa è nel README. Aggiungi un test per ogni correzione. Esegui `uv run --python 3.12 python -m unittest`. Se tocchi il carrello usa anche la prova con Chrome descritta nel README.
8. Aggiorna il README insieme alle modifiche. Se usi il vault, aggiorna le note pertinenti e per ultima la Dashboard. Separa prove simulate e reali. Termina il turno senza avviare altri agenti.
9. L'installazione normale è senza Docker (`sh installa.sh`), Docker è facoltativo. Ogni modifica deve andare con entrambi.
10. Claude, Codex e avvisi usano i file di questa cartella: una modifica vale appena si riapre l'app. Il servizio del carrello va riattivato con `buywise carrello`.
11. Dati mostrati e impaginazione stanno solo in `buywise/base/schede.py`. Aggiungi un campo solo se aiuta a scegliere.
12. Non pubblicare su GitHub senza richiesta esplicita.
13. Non aprire schede prodotto pubbliche di Amazon per verificare le taglie. Prima di una prova reale su Amazon verifica il consenso esplicito dell’utente e lo stato in `04 Test/Amazon.md` nel vault BuyWise. Se non puoi verificare lo stato, fermati. Apri una pagina alla volta, con pause, mai in parallelo. Se compare una verifica anti-robot fermati, non aggirarla e annota nella stessa nota da che ora si può riprovare.
