# Regole per gli agenti

BuyWise è un server MCP in Python che cerca offerte e riempie il carrello Amazon.it. Non compra mai.

1. Leggi [README.md](README.md) per strumenti, file e avvio. Leggi `BuyWise.md`, se presente, per obiettivi, prove e prossimi passi. È un file locale, escluso da Git.
2. Rispondi in italiano, con parole semplici.
3. Ogni funzione deve andare sia in Claude sia in Codex.
4. Nessun ordine, checkout o pagamento. Non allentare i controlli in `buywise/carrello/cart_worker.py`.
5. Modifica il carrello reale solo se l'utente lo chiede.
6. Chiavi, cookie e dati personali restano fuori da Git, chat e log.
7. Il codice sta in `buywise/`, nella cartella del suo argomento, e i test in `tests/`. Niente file Python nella cartella principale. La mappa è nel README. Aggiungi un test per ogni correzione. Esegui `uv run --python 3.12 python -m unittest`. Se tocchi il carrello usa anche la prova con Chrome descritta nel README.
8. Aggiorna README e `BuyWise.md` nella stessa modifica. Tieni separati i risultati simulati da quelli sui siti reali.
9. L'installazione normale è senza Docker (`sh installa.sh`), Docker è facoltativo. Ogni modifica deve andare con entrambi.
10. Claude, Codex e avvisi usano i file di questa cartella: una modifica vale appena si riapre l'app. Il servizio del carrello va riattivato con `buywise carrello`.
11. Dati mostrati e impaginazione stanno solo in `buywise/base/schede.py`. Aggiungi un campo solo se aiuta a scegliere.
12. Non pubblicare su GitHub senza richiesta esplicita.
13. Amazon: una pagina alla volta, con pause, mai richieste in parallelo nelle prove. Se chiede una verifica anti-robot fermati, non aggirarla e segna in BuyWise.md da che ora si può riprovare. Prima di una prova vera leggi lì lo stato.
