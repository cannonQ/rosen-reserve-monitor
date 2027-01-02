## https://cannonq.github.io/rosen-reserve-monitor/

# Rosen Reserve Monitor

An independent, read-only monitor of Rosen Bridge, built from public chain data.

This project is not part of Rosen Bridge and is not endorsed by its team.

## Why this exists

A bridge takes an asset on one chain and issues a wrapped token for it on another. People who use it rely on two promises:

1. The bridge holds every asset it owes.
2. Every transfer is paid out once, and only once.

This project checks both promises from public data and raises an alarm when one of them stops being true. Anyone can run it. Nobody has to trust the person who runs it, because every figure can be read again from the chains.

## Goals

**1. Prove the reserves.** This is the goal that matters most. For each bridged asset, compare what the bridge wallets hold with the wrapped tokens in circulation, counting transfers still in flight. Show every difference, however small, with its cause where the cause is known. An asset that holds what is owed is labelled "balanced". One that is below it by no more than dust, or by an amount with an established cause, is labelled "balanced, tx fees". One that is further below it is labelled "short". One that is balanced only if a deposit that was never paid out is not owed is labelled "short if unpaid deposits are owed", and its chain "unresolved". A coin that is "balanced, tx fees" by an established cause keeps its label when that cause was recorded with the deposit already in custody and confirmed by a review, and its sheet shows what it would be short if the deposit is owed. "Balanced, transfers in flight" means that transfers are still on their way. "Nothing bridged" means that nothing is held and nothing is owed. If a balance rises and nobody has explained why, the label stays as it was at the baseline until the rise is explained. So a coin can be labelled "short" on a day when it holds more than it owes.

**2. Prove the payouts.** Match every spend from a bridge wallet to exactly one transfer. Flag a transfer that was paid twice, not paid, paid too much or paid too little. Flag a spend that belongs to no transfer.

**3. Watch the bridge itself, not its own report.** The bridge records every transfer on the Ergo chain before it pays. The monitor keeps its own table of those records, read from Ergo, and compares it with the payouts on each chain and with the bridge's public list of transfers. A payout with no record behind it, a record that was closed without a payout, and a bridge that has stopped paying are all alarms.

**4. Map the traffic and the fees.** Show what moved from which chain to which chain, the fees charged, and who earned them. Dollar values use the price on the day of each transfer.

**5. Make it readable at a glance.** One page for the whole bridge with one card per chain. Each card shows the health of that chain and opens a full sheet for it, with its history. Where the cause shown for a coin has a T-chart, the sheet links to it in this repository on GitHub. The first page also has a table of the open alarms. Each row says in plain words what was found, with the transfer, the transactions and the review. Three bars show dollar values by chain: what the bridge holds, where the wrapped coins of each chain sit now, and what sits on each chain. A table under them gives the figures. Coins without a price are left out.

## Principles

- **Read-only.** No wallet keys, no signing, no transactions. It is safe to run anywhere.
- **Public data only.** Balances, supplies, spends and the bridge's records are read from the chains. The Rosen API supplies a list of transfers and serves as a second figure to compare against. A difference from it raises an alarm unless it is on record. It is a note and not an alarm when the bridge wallets hold more than the API says by what their own spends took out that are not yet in a block, if the payout check finds each of them in order, as the payout of a known transfer or a move between bridge wallets, if the miner fee of each is known, and if the figures for coins in circulation agree.
- **Every number states its source.** A figure that could not be read is shown as "not read". It is never shown as zero.
- **Nothing is accepted silently.** A difference is accepted only with a written reason, kept in a baseline file. A difference that comes only from spends that are not yet in a block needs no written reason, under the conditions above. Each run that finds one writes it down as a note. An alarm is set aside only with a written reason, kept in a list. Both files are in this repository. A later change against either raises the alarm again.
- **No dependencies.** Python standard library only.

## What it covers

Nine chains: Ergo, Cardano, Bitcoin, Bitcoin Runes, Ethereum, Binance, Dogecoin, Firo and Handshake. 57 bridged assets.

| Part | Status |
|---|---|
| Wallet inventory, with the evidence for each wallet | Built |
| Chain readers (balances, token supplies, spends) | Built |
| Reserve check, with an allowance for the running costs of payouts | Built |
| Payout check | Built for all nine chains |
| The monitor's own table of the bridge's records on Ergo | Built. Every transfer since 2023-12-21, over 6,000 |
| Traffic, fees and rewards | Built. A fresh copy first has to read about 6,100 reward transactions, see "The first run in a fresh copy" |
| Registered watchers of each chain, and what they have locked | Built. See "The registered watchers" |
| Recent transfers, and how long each waits to be paid | Built. See "Recent transfers" |
| Daily price table | Built |
| One command that runs every check and remembers its alarms | Built |
| Page with one card per chain, and history | Built. Open `dashboard/index.html` from a local web server |
| Hourly runs on GitHub and a hosted page | Built. See "Running it every hour on GitHub". The page is at the address at the top |
| Messages about slow transfers | Built. The hourly run writes them into its log, and posts them to a Telegram chat when a bot is set up. There are none about alarms |

## How to run it

Python 3 and nothing else.

```
python3 -B -m checks.run                         # every check, in order; about 20 minutes
python3 -B -m unittest discover -s tests -t .    # the offline tests
```

`checks.run` prints a short summary: alarms that are new, alarms that still stand, events whose status changed in the bridge's public list, transfers taken in and not yet paid, and anything it could not read. It ends with 0 when nothing is open, with 2 when an alarm is open that nobody has reviewed, and with 3 when there is no such alarm but something could not be read or checked. A chain that could not be read is one line under "not checked", not an alarm for each of its coins. Sometimes nobody can say whether a transfer in flight was already paid: the payout history of its chain could not be read, the payout was not yet confirmed, or one payout fits two transfers and the bridge's public list has not said for three hours which one it paid. A fall that came since the last run that could look, and that is no larger than what these transfers are due, is then also "not checked", not a fall. Alarms from before stay open until the chain is read again.

It writes its results into `state/` and the page's two data files into `dashboard/`. To see the page:

```
cd dashboard && python3 -m http.server 8000 --bind 127.0.0.1
```

Then open `http://127.0.0.1:8000/`. The page loads nothing from outside its own folder. A reading counts for two hours. After that the page still shows it, with its time and age at the top and every label in grey. After a new run the page shows the new reading. If the file is damaged or has a wrong time, the page shows no figures and says why. It does the same if the file cannot be loaded when the page opens. A page that is already open keeps its last sound reading when a load fails, and marks it as old in time.

The list at the top of the page opens an earlier reading. The page then says which reading it is, and whether it is also the latest one. The list is there once a run has kept a reading.

Each check also runs alone:

```
python3 -B -m checks.reserves                    # reserve check, reads the chains
python3 -B -m checks.payouts --days 30           # payout check for the last 30 days
python3 -B -m checks.triggers                    # the bridge's records on Ergo, and the checks on them
python3 -B -m checks.flows --refresh-events      # traffic and fees
python3 -B -m checks.watchers                    # the registered watchers of each chain
python3 -B -m tools.price_history                # top up the daily price table
```

### The registered watchers

For each chain the page shows how many watchers are registered, how many of them must agree on a transfer, and what they have locked: collateral in RSN and in ERG, and the RSN paid for their permits. A table lists every watcher by the first eight characters of its id, with its permits and the number of reports they allow at one time. The dollars use the prices of RSN and ERG that the reserve check read in the same run. What the watchers have locked is not held by the bridge and not owed by it, so it is in no total of the reserves.

All of it is read from Ergo. One box for each chain holds the number of its watchers, and a second one the rule for how many must agree. One box for each watcher holds its collateral and says how many permits it has. The monitor takes the figures of a chain only if the boxes fit each other: as many watcher boxes as the chain's box says, and permits that add up to the RSN paid for them. Else that chain is shown as "not read", with the reason. The step makes about 22 requests a run to the public explorer. If the explorer fails or is too slow, it reads everything from a public node.

Registered means that a watcher holds permits and has not given them back. It does not mean that its program is running, and the monitor does not check that. No figure about watchers raises an alarm.

The ids of these boxes belong to one release of Rosen's contracts. Once a day the step looks up the newest release on GitHub. If Rosen has published another one, the run and the page say in one sentence that the watcher figures may be out of date. If the look fails, the summary has one line about it and nothing else changes.

`dashboard/history.json` keeps the number of watchers, how many must agree, and the RSN and ERG locked for each chain. The page has no chart of them yet.

### Recent transfers

The front page shows ten transfers, slow ones first. A second view has all of the last 72 hours, newest first, and older ones that are still not paid. Each chain's card counts the ones sent from it and the ones to be received on it: active, slow and processed.

The clock starts with the block of the deposit, read from the chain the coins were sent from. A transfer is slow when it has not been paid three hours after that. Three hours is this project's own limit. A transfer counts as paid only when the payout check found a confirmed payout that carries its id.

For a slow transfer the page says whether the bridge's hot wallet on the receiving chain holds enough to pay it: the token, and the chain's own coin for the fee and for what goes out with the payout. The fee is taken as the highest chain fee the bridge paid on that chain in the last 30 days.

If a deposit could not be read from its chain, the time in Rosen's list is used, and the page says so. A slow transfer is not an alarm, and it does not change how a run ends.

The hourly run on GitHub also makes two messages for a slow transfer: one when it is first seen slow, and one when it is paid. They are written into its log, and posted to a Telegram chat when a bot is set up. `state/transfer-messages.json` on `live` remembers which messages were due and which were posted. A message can still come twice when that file is lost together with the run's cache, or when the answer of Telegram is lost.

Since this record was begun on 2026-12-30, every transfer the list shows is kept in `state/transfers.jsonl` on `live`, one line each. That file is never trimmed.

### Setting an alarm aside

The summary shows a key under each open alarm that can be set aside. When you have looked at an alarm and want to set it aside, give the key and your reason:

```
python3 -B -m checks.run --review 'KEY' --reason 'TEXT'
```

This works for the alarms of every check, and it makes no request. It adds one entry to `state/trigger-reviewed.json`. The alarm still stands: the next run shows it under REVIEWED with your reason, and it no longer changes the exit code. Only an alarm that a saved run raises can be set aside. The same thing about another transaction or another event has another key, so it is new. What could not be read or checked can never be set aside. An entry for it that was written by hand does not count, and the summary says so.

For four kinds the key does not hold the amount: BALANCE FELL, UNEXPLAINED RISE, SPEND NOT ALLOWED FOR and DIFFERS FROM ROSEN API. The command writes the amount into the entry. The review counts up to that amount. If the amount grows by more than dust, the alarm is open again. For BRIDGE HAS GONE QUIET and TRANSFERS WAITING UNPAID the entry holds the number of waiting transfers, and the review counts for up to twice that number. The summary shows both sizes, for example `reviewed 2026-12-25 at 0.0011 ERG, now 500 ERG`.

An alarm that has grown beyond its reviewed size can be reviewed again with the same command. The new entry takes the place of the old one and keeps the old size, date and reason. No other entry can be replaced. To undo a review, remove the entry from the file.

For an alarm in a saved file that you name, add for example `--replay --payouts state/payout-replay-TIME.json`.

### Old run files

Each run leaves about 45 MB: its reports, the replies it saved and two files in `state/`. A run of `checks.run` keeps all of them for 7 days, then the last run of each UTC day for 90 days, then none. It keeps an older file if a check still compares with it, if it is the source of an open alarm or of a reviewed alarm of the payout check or the reserve check, or if it is named in this repository. The summary says how many were removed. The page keeps its history of those runs, but they can no longer be replayed.

Each run also keeps a copy of its reading for the page, in `dashboard/readings/`. All of the last 7 days stay, then the last reading of each UTC day. This rule is the same on GitHub, also when old run files are kept for fewer days. The folder is not in the code of this repository. On GitHub it is on the branch `live`.

```
python3 -B -m checks.run --plan                  # list what the next run would remove, and why; removes nothing
```

The files in `state/` are part of this repository. If you commit that folder, git shows the removed ones as deleted. Older commits still have them.

### The first run in a fresh copy

What the checks read is kept in the folder `.cache/`, which is not in this repository. So a fresh copy starts without the Rosen event list.

`checks.run` needs no command before it: its first step reads the list. Of the single checks, `checks.payouts` and `checks.reserves` read the list themselves. `checks.triggers` and `tools.price_history` need it on disk and stop without it, so run `checks.payouts` before them.

The traffic step needs the reward transactions on Ergo, about 6,100 of them, which are not in this repository. Each run of `checks.run` reads up to about 200 of them, the newest first, in three to four minutes, and keeps them. So a fresh copy has them all after about 31 runs. Until then the run reports traffic as not checked and says how many it has read. `state/traffic-by-chain.json` stays as it is until all are read, and the cards on the page show no traffic figures. No other step waits for it.

One command reads them all at once:

```
python3 -B -m checks.flows --refresh-events --fetch 7000 --backfill
```

It takes about one hour and 45 minutes. That is calculated from a trial of 82 transactions at one per second, not measured over the whole. If it stops early, run it again: it goes on where it stopped.

The first run compares the status of each transfer in the public list with `state/event-status.json` in this repository, and reports what changed since that file was written. A transfer that went from in flight to completed is the usual way and is not reported.

The step also needs prices. If the price table ends more than three days before the newest transfer, the step writes nothing and says so. `python3 -B -m tools.price_history` adds the missing days.

### The Binance key

The list of transactions of the bridge's Binance wallets comes from NodeReal and needs a free key (`dashboard.nodereal.io`). Put it in a file named `.env` in this folder as `NODEREAL_API_KEY=` followed by the key. The file is git-ignored and the key is never printed or saved anywhere else. Without it everything else runs, and Binance payouts are reported as not covered.

The call data of each transaction, which names the recipient and the amount of a token payment, is read from two public nodes, and they must agree. If one of them does not give it, NodeReal stands in for that node, for up to 60 transactions in one read. If two sources do not agree, the wallet is reported as not read. Call data that two sources confirmed is saved and not read again.

### An Ergo node of your own

Everything works from public sources. With an indexed Ergo node on the same machine, the parts that read Ergo's history are faster and rest on nobody else:

```
python3 -B -m checks.run --node http://127.0.0.1:9053
```

Requests to public services carry the client name `rosen-reserve-monitor/0` and no personal details. The NodeReal request also carries your key, as part of its address. When a bot is set up, a request to Telegram carries the bot's token, as part of its address, and the id of the chat.

Each try of a request has 60 seconds in all, and 20 in the last step, which reads when recent deposits were made. Bitcoin, Firo and Handshake have two sources each. A source that fails twice in a row is set aside and the other one is asked first; a source that was too slow stays set aside for the rest of that step. If both sources of a chain are dropped, that chain is reported as not read and the other chains are still read. A chain with one source is always asked, with all the usual tries.

### Transfers the bridge has stopped

The bridge's public list gives some transfers a status with a reason, such as Invalid or Seized. The monitor counts these on their own, never as completed and never as in flight. The traffic report shows each one with the reason in full, in quotation marks, as the words of the Rosen API. They are not the monitor's words, and the monitor does not check them. A status it does not know gets its own line and is named as unknown. If the payout of a stopped transfer is confirmed on chain, the reserve check counts it as paid.

If a transfer that the traffic file counted is missing now and the public list does not say why, the run keeps the old file, names the transfer and gives the command that accepts the change: `python3 -B -m checks.flows --allow-fewer`.

## Running it every hour on GitHub

The file `.github/workflows/monitor.yml` runs the monitor on a machine of GitHub. It starts every hour, at 17 minutes past, and can also be started by hand from the Actions tab. GitHub can start a run some minutes late.

GitHub's clock can also skip hours. A timer on any machine where the GitHub command line tool is logged in, with an account that may start workflows in the repository, can run `tools/start_run.py` once an hour. It starts the run on GitHub, and does nothing when a run is going or one began in the last 50 minutes. A run that is still unfinished after 8 hours is taken as stuck and does not count as going. Such a timer is separate from `schedule` in the workflow file: to stop the hourly runs, turn off the timer as well.

```
python3 -B tools/start_run.py --repo OWNER/NAME
```

There are two branches. `main` is the code, the page, the baseline and the list of reviewed alarms. `live` is written by the hourly run and is what GitHub Pages serves. Nobody else writes to it.

Each run does this:

1. It takes the code from `main` and the results of the last run from `live`. So an alarm keeps the date on which it was first seen. The first run finds no `live` and starts from the state on `main`.
2. It adds the missing days to the price table, about once a day, and keeps the table on `live`. If the price source does not answer, the run goes on with the table as it is and says so.
3. It runs `checks.run` against public sources. It keeps the files of all runs for 1 day, not 7, then the last run of each UTC day for 90 days, and any older file that a check still compares with.
4. It makes the messages about slow transfers, and posts them when a bot is set up. Then it looks for the NodeReal key and the bot token in everything it is about to publish or to keep. If one is there, the run stops and nothing is published.
5. It adds one commit to `live`, with the page, the new results, the kept readings, the price table and the time of the reading.

What the checks have read is kept between runs in GitHub's cache. If GitHub drops the cache, the next run takes longer, and the traffic figures are missing until the history is read again. A run on GitHub does not keep the replies that the reserve check saved, so that check cannot be repeated from the cache with `--replay`.

To run your own:

1. Fork this repository and turn on Actions in the fork.
2. Add your own NodeReal key as a repository secret with the name `NODEREAL_API_KEY`. If there is none, the run still works and reports Binance payouts as not checked.
3. Start the workflow "Monitor" by hand on the branch `main`. Tick `fill` the first time: it reads the whole traffic history before the run and can take some hours. If it does not finish, start it with `fill` again. It goes on where it stopped.
4. In the settings of the repository, let GitHub Pages serve the branch `live`, folder `/ (root)`.
5. Then turn on the clock: in a fork GitHub keeps scheduled runs off until you enable the workflow "Monitor" in the Actions tab. To stop the clock later, put `# ` in front of the two lines of `schedule` in the workflow file on `main`.

When a run finds alarms, or could not read something, it still publishes, and the page says so. When a run crashes, is stopped or gives no reading, it is marked as failed and nothing is published. The page then keeps the last reading and marks it as old after two hours. If somebody else has written to `live` during a run, that run fails too and changes nothing. The next run starts again from what is on `live`.

The run can post its messages about slow transfers to a Telegram chat. It needs two repository secrets, `TELEGRAM_BOT_TOKEN` and `TELEGRAM_CHAT_ID`, and for a chat with topics also `TELEGRAM_THREAD_ID`. Without them the messages are only printed into the log of the run. The hourly run only sends and never reads the chat. A message can be posted twice when the answer of Telegram is lost. When a run posts it and then neither its results nor its cache are kept, for example because the key was found, the next run posts it again, and so on each hour until a run is kept. After two runs in which Telegram gave no usable answer, the message counts as posted, so in a long fault of Telegram a message can also be missing.

## Trusting the data in this repository

This repository holds the monitor's table of the bridge's records (`state/ergo-scan/`), so a first run does not have to read three years of Ergo's history. You can take that table, check it, or build it yourself.

```
python3 -B -m checks.seed --sample 500           # look up 500 random rows on two public Ergo nodes
python3 -B -m checks.seed                        # every row, about four and a half hours
python3 -B -m checks.seed --node URL             # every row against your own node, about half an hour
python3 -B -m checks.triggers --full --node URL  # build the table fresh from your own node
```

`checks.seed` shows that each row it looked up is a real record on the chain with the same contents. It cannot show that no record is missing. Only building the table fresh shows that. Its output says what was proved and what was not.

The accepted baseline (`state/reserve-baseline.json`) and the list of reviewed alarms (`state/trigger-reviewed.json`) hold the written reason for every difference and alarm that was set aside. If you disagree with a reason, remove the entry and the alarm stands again. The second list holds alarms of every check, not only those of the trigger check.

The operator, in the texts of this project, is whoever runs the monitor and keeps the baseline and the list of reviewed alarms.

## Other files

Some saved texts name older run files and notes. Those are not in this repository. A saved run file keeps the reasons as they stood when it ran. The current ones are in `state/reserve-baseline.json` and `state/trigger-reviewed.json`.

- `reference/ada-tchart.md`: the T-chart behind the ADA reason in the baseline: every ADA movement of the bridge's Cardano wallets against the transfers, at 2026-12-24.
- `reference/eth-tchart.md`: the same for ETH: every ETH movement of the bridge's Ethereum wallets against the transfers, at 2026-12-25.
- `reference/erg-tchart.md`: the same for ERG: every ERG movement of the bridge's two Ergo wallets against the transfers, at 2026-12-27.
- `reference/bnb-tchart.md`: the same for BNB: every BNB movement of the bridge's three BNB Chain wallets against the transfers, at 2026-12-27.
- `reference/tokensMap-public-launch-7.2.0.json` and `reference/contracts-public-launch-7.2.0.json`: copies from the Rosen Bridge `contract` repository, release `public-launch-7.2.0`. MIT licence, Copyright (c) 2025 Rosen Bridge, see `reference/LICENSE-rosen-bridge-contract.txt`. `reference/tokensMap-earlier-releases.json` holds entries of earlier releases of the same repository, under the same licence.
- `llama_addresses.json`: public wallet addresses of the bridge from the DefiLlama registry, read on 2026-12-24.
- `tools/wallet_inventory.py`: gathers the evidence for each wallet and writes `wallets.json` and `wallets-tieout.json`.
- `tests/readers_vs_rosen.py`: a live comparison of the chain readers with the Rosen API and with figures recorded on 2026-12-24. It is not one of the offline tests.
- `dashboard/check.js`: the offline checks of the page. It needs Node.js: `node dashboard/check.js`.
- `dashboard/sample-status.json`: invented figures for the page design and its checks.
- `monitor.py` and `state/reserves.json`: the first, simpler version and its saved figures. It checks payouts on Bitcoin only, and for the reserves it compares the bridge's own figures with each other. It is kept for reference and is not part of the run.

## Limits

- The regular run checks the payouts of the last 30 days. Of the saved files, only two go back further: `state/payout-replay-20261225T044334Z.json` and `state/payout-replay-20261225T051418Z.json` cover 700 days, for Binance alone.
- The second of those files holds six alarms: five spends that match no event, and one move to a retired wallet. Three of the spends and the move are not on the page.
- A wallet the bridge uses but that appears in no public list cannot be seen.
- The table of the bridge's records is read from public Ergo nodes and the public explorer unless you use your own node. The proof of work of the blocks is not checked.
- Deposits on the other chains are looked up for the newest transfers of each chain, not for all of them.
- One Ethereum cold wallet is a contract, and its internal transfers are not read. It is reported as not checked.
- Prices: DefiLlama, including CoinGecko data.
- Prices come from public price feeds. Some small tokens have no price and are left out of dollar totals, which are then stated as minimums.
- This is a monitor. It reports what the chains show. It does not explain intent, and it gives no assurance about the future.

## Licence

GNU Affero General Public License, version 3. See `LICENSE`.
