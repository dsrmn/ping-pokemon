# ping-pokemon

Bot che cerca occasioni di prezzo su carte **Pokémon** di tutte le rarità su **Cardtrader** (inglese e giapponese) e le manda su Telegram.
Gira da solo su GitHub Actions. Fratello di `ping-carte` (Yu-Gi-Oh!).

## Come funziona

1. **Indice** – `build_card_index.py` scorre tutte le espansioni Pokémon di
   Cardtrader e tiene le carte con una rarità in `allowed_rarities`
   (`cards_index.json`). Non serve una lista di carte: i set nuovi entrano da
   soli, perché l'indice si rifà ogni lunedì. In `rarities_seen.json` trovi
   tutte le rarità che Cardtrader usa. Le altre rarità (comuni, rare, holo,
   promo, vintage…) stanno in `cards_index_extra.json` se valgono almeno
   `extra_cards.min_price_eur` (1 €), esclusi i mazzi precostruiti e le carte
   giganti (`extra_cards.excluded_rarities`). Per tornare solo alle rarità
   alte: `extra_cards.enabled: false`.
2. **Prezzi Cardmarket** – ogni mattina il workflow "Update Cardmarket
   prices" scarica il listino ufficiale Cardmarket (`listino.py` →
   `listino_prices.json`). I prezzi TCGdex (`cardmarket_prices.json`) restano
   come riserva e per `ping-ebay-lotti`.
3. **Monitor** – `monitor.py` scarica le inserzioni un'espansione alla volta.
   Quella risposta di Cardtrader può restare ferma per ore, quindi le carte che
   valgono abbastanza da poter dare un'occasione (circa 7.800) si chiedono anche
   **una per una** e vale quella risposta: `scan.requests_per_second` (3)
   richieste al secondo, un giro dura circa 50 minuti. Il limite di Cardtrader
   è 10 al secondo, diviso col bot Yu-Gi-Oh!. Se dopo `scan.max_minutes` (75)
   ne mancano, il giro dopo riparte da lì. Poi
   calcola il prezzo di riferimento e manda le occasioni **appena trovate**,
   senza aspettare la fine del giro: un messaggio per carta, più messaggi se
   le inserzioni sono più di 5 (max `notifications.max_messages_per_run` = 500
   per giro). Se Telegram rifiuta un messaggio gli altri partono lo stesso e
   quello si ritenta al giro dopo.

## Quando è un'occasione

**Prezzo di riferimento**: il **prezzo minimo di Cardmarket** ("From") della
carta, dal listino ufficiale. Se il minimo è più alto del trend si usa il
trend: vuol dire che sono rimaste in vendita solo copie a prezzo gonfiato. Per
le reverse holo si usano i prezzi delle reverse. Vale anche per le giapponesi;
le carte senza prezzo o senza vendite recenti vengono saltate. Il prezzo Cardmarket è unico per tutte le
lingue e condizioni.

**Occasione**: inserzione Cardtrader che, rivenduta su Cardmarket al prezzo
minimo (`deal_criteria.sell_price`: `"low"`, oppure `"trend"`), lascia un
**guadagno netto** di almeno `min_profit_eur` (5 €) **e** almeno
`min_profit_pct`% del prezzo d'acquisto (10%):

    guadagno = rivendita × (1 − cardmarket_fee_pct/100) − extra_cost_per_card_eur − prezzo Cardtrader

con commissione Cardmarket `cardmarket_fee_pct` (5%) e un costo extra per
carta `extra_cost_per_card_eur` (0,50 €: quota spedizione CT Zero, bustine).

Le carte con minimo Cardmarket sotto `min_reference_eur` (2 €) vengono
ignorate. Se anche la mediana delle inserzioni Cardtrader (stessa lingua) è
sotto la soglia, il prezzo Cardmarket è quasi certamente di un'altra versione
e la carta viene saltata.

Filtri: solo venditori CT Zero (`ct_zero_only`), lingue in `languages`
(`en`, `jp`), condizione minima `min_condition`, niente carte gradate.
Venditori di tutti i Paesi (`deal_seller_countries` vuoto). Un'inserzione già
segnalata torna solo se scende di almeno `notifications.renotify_if_cheaper_pct`%.

Accanto al trend Cardmarket il messaggio mostra la **variazione a 7 e 30
giorni** (quando lo storico li copre) e avvisa se il prezzo è salito da poco
di almeno il 25%: potrebbe riscendere prima della rivendita.

Gli avvisi arrivano come **scheda** (una sola occasione) o come **tabella** con
una riga per copia (più occasioni); "Mostra la carta" apre l'immagine. Anche il
riepilogo serale è in tabelle. Se Telegram rifiuta il formato, lo stesso
messaggio parte come testo.

## Registro dei prezzi

Ogni mattina `registro.py` salva i prezzi per sempre nella cartella
`registro/`, in file CSV che si aprono con Excel:

- `prezzi-AAAA-MM.csv`: il trend Cardmarket di ogni carta, una colonna al giorno;
- `tendenze.csv`: prezzo di oggi e variazione a 7, 30 e 90 giorni delle carte
  da almeno `daily_summary.min_reference_eur` (5 €), prima le più salite.

## Salute del bot

Arriva un avviso su Telegram se un giro **fallisce** (al massimo uno ogni 2
ore) o se il bot è rimasto **fermo** per più di `health.max_gap_minutes` (180).
Se un giro si interrompe a metà, i messaggi già mandati restano segnati e non
arrivano doppi.

## Verifica quotidiana

Il workflow "Verifica quotidiana" (`verifica.py foto`) scarica il mercato per
conto suo e controlla se ci sono occasioni in vendita che il bot non ha
segnalato. Ricontrolla anche
250 carte una per una, con una risposta di Cardtrader più aggiornata. Non manda messaggi: salva il risultato nel ramo `verifica-dati`.
`python verifica.py rapporto verifica.json` lo riassume. Lo avvia e lo legge
Claude ogni mattina.

## Riepilogo serale

Dopo le `daily_summary.hour` (20:00): occasioni del giorno, carte salite o
scese di almeno `move_pct`% (trend Cardmarket rispetto a 7 giorni prima) e
**quasi occasioni** ancora in vendita: inserzioni con un guadagno netto di
almeno `near_deal_min_profit_eur` (1 €) che però non arrivano al guadagno
minimo o al margine minimo. Al massimo `max_lines` righe, prima il guadagno
più alto.

## Comandi Telegram

| Comando | Cosa fa |
|---|---|
| `/stato` | impostazioni e occasioni di oggi |
| `/pausa` · `/riprendi` | ferma / riattiva le notifiche |
| `/guadagno 8` | guadagno netto minimo in € (`/guadagno` da solo = config) |
| `/margine 15` | guadagno minimo in % del prezzo d'acquisto (`/margine` = config) |
| `/minimo 5` | ignora le carte che valgono meno di 5 € (`/minimo` = config) |
| `/escludi Nome carta` | non segnalare più quella carta (`/escludi` da solo = elenco) |
| `/includi Nome carta` | toglila dagli esclusi |
| `/oggi` | migliori occasioni notificate oggi |
| `/aiuto` | elenco comandi |

Accetta comandi solo dalla chat `TELEGRAM_CHAT_ID`.

## Installazione

1. Crea un repository GitHub **privato** `ping-pokemon` e caricaci questi file.
2. Su Telegram crea un **bot nuovo** con @BotFather (non riusare quello di
   ping-carte: due bot che leggono i comandi dallo stesso token si rubano i
   messaggi a vicenda). Scrivigli `/start`.
3. *Settings → Secrets and variables → Actions*: aggiungi
   `CARDTRADER_TOKEN` (lo stesso di ping-carte), `TELEGRAM_BOT_TOKEN` (del bot
   nuovo) e `TELEGRAM_CHAT_ID` (lo stesso di ping-carte).
4. *Actions → Build card index → Run workflow*. Nel log controlla l'elenco
   "Rarità trovate su Cardtrader": se una rarità che vuoi non ha la ✓,
   aggiungila (in minuscolo) ad `allowed_rarities` in `config.json`.
5. *Actions → Monitor Cardtrader Pokemon → Run workflow* con `dry_run`
   attivo: stampa i messaggi nel log senza mandarli. Se va bene, lancialo
   senza dry_run.
6. Come per ping-carte, su **cron-job.org** crea un job ogni 15 minuti che
   avvia il workflow `monitor.yml` di questo repository (il pianificatore di
   GitHub da solo salta molti giri).

Test senza rete: `python tests/test_offline.py`
