# ETH on the Rosen Bridge: T-chart at 2026-12-25

The files this chart names (`ledger.csv`, `event_tie.csv`) are the working files behind it. They are not in this repository.

**Verdict.** The 0.468221889803597890 ETH surplus is explained to a residual of 0. It is 0.743 ETH that arrived with no bridge event, less 0.194 ETH sent out with no event, less 0.081 ETH of gas. The receipts include one of 0.288 ETH on 2025-01-24 that came through a contract.

Every amount is accounted for. Who sent the receipts, and why, is not known.

Terms. *Wrapped ETH* (rsETH) is the token issued on other chains against ETH held here. *Owed* means wrapped ETH outside the bridge's own wallets. *Lock*, *cold* and *contract cold* are the three bridge wallets on Ethereum. Amounts are in ETH.

Basis. **Ran** means computed for this chart from chain data. **Read** means taken from a file or event list and not checked on its chain.

## T-account 1: ETH held on Ethereum, three wallets together

First movement 2024-10-16. Closing block 26709782, 2026-12-25 20:34:23 UTC. All rows: Ran. Row detail: `ledger.csv`.

| Debit (ETH in) | Rows | ETH | Credit (ETH out) | Rows | ETH |
|---|--:|--:|---|--:|--:|
| Deposits by users, with event | 28 | 11.232363110000000000 | Payouts to users, with event | 12 | 9.147782398000000000 |
| Deposit of an invalid event (4277) | 1 | 0.000010000000000000 | Spends with no event, lock and cold | 3 | 0.194000000000000000 |
| ETH arriving with token deposits | 0 | 0.000000000000000000 | Spend with no event, contract cold | 1 | 0.007014424401279194 |
| Receipts with no event, lock and cold | 5 | 0.455000001000001000 | Gas on payouts of ETH | 12 | 0.002893149130483776 |
| Receipt with no event, through a contract | 1 | 0.288000000000000000 | Gas on payouts of tokens | 275 | 0.059969678183894550 |
| Receipt with no event, contract cold | 1 | 0.007014424401279194 | Gas on moving tokens between own wallets | 43 | 0.015729364844794896 |
| Moves between own wallets | 2 | 0.001100000000000000 | Gas on moving ETH between own wallets | 2 | 0.000712697433313312 |
| | | | Gas on spends with no event | 3 | 0.000571013519643000 |
| | | | Gas on other transactions | 4 | 0.000912207084273576 |
| | | | Moves between own wallets | 2 | 0.001100000000000000 |
| **Total in** | | **11.983487535401280194** | **Total out** | | **9.430684932597682304** |
| **Closing balance** | | **2.552802602803597890** | Wallets, read from chain | | 2.552802602803597890 |

**Ledger less wallet balance: 0.000000000000000000**, for each wallet and in total.

| Wallet | Transactions it sent | Ledger | Chain at the same block | Difference |
|---|--:|--:|--:|--:|
| Lock | 289 | 2.267634005531180444 | 2.267634005531180444 | 0 |
| Cold | 50 | 0.285168597272417446 | 0.285168597272417446 | 0 |
| Contract cold | n/a | 0.000000000000000000 | 0.000000000000000000 | 0 |

Gas is 339 transactions, 0.080788110196403110. None reverted.

## T-account 2: wrapped ETH owed

| Chain and class | Basis | Rows | Issued | Returned | Owed |
|---|---|--:|--:|--:|--:|
| Ergo, paid to users | Ran | 21 | 8.332388076 | | |
| Ergo, fees on deposits to Ergo | Ran | 21 | 0.088075034 | | |
| Ergo, fees on transfers to Cardano | Ran | 8 | 0.046290729 | | |
| Ergo, fees on payouts to Ethereum | Ran | 12 | 0.074271248 | | |
| Ergo, returned by users | Ran | 10 | | 6.497483034 | |
| Ergo, supply never placed in the bridge | Ran | 1 | 0.000000001 | | |
| **Ergo closing** | | | | | **2.043542054** |
| Cardano, issued | Read, events | 8 | 2.769797187 | | |
| Cardano, returned | Read, events | 3 | | 2.728758528 | |
| **Cardano closing** | | | | | **0.041038659** |
| Binance, Bitcoin Runes | Read, run file | 0 | | | 0.000000000 |
| **Total** | | | **11.310822275** | **9.226241562** | **2.084580713** |

| Chain | By this chart | Closing supply in the run file (2026-12-25 18:30 UTC) | Difference |
|---|--:|--:|--:|
| Ergo | 2.043542054 | 2.043542054 | 0 |
| Cardano | 0.041038659 | 0.041038659 | 0 |

Fees are taken in wrapped ETH on Ergo and handed out there. They stay a claim on the reserve, so they are in the owed figure and add nothing to the surplus.

## Event tie

42 events have ETH as the asset. Row by row in `event_tie.csv`.

| Direction | Events | ETH leg on Ethereum | Ergo leg | Differences |
|---|--:|---|---|--:|
| Ethereum to Ergo | 21 | received = event amount | user got amount less both fees | 0 |
| Ethereum to Cardano | 7 | received = event amount | fees paid = both fees | 0 |
| Ergo to Ethereum | 9 | paid = amount less both fees | received = amount; fees paid = both fees | 0 |
| Cardano to Ethereum | 3 | paid = amount less both fees | fees paid = both fees | 0 |
| Ergo to Cardano (3411) | 1 | none | received = amount; fees paid = both fees | 0 |
| Ethereum to Binance (4277, invalid) | 1 | received = event amount, 0.00001 | nothing issued | see below |

**Event 4277 is the only event where value came in and nothing went out.** 0.00001 ETH on 2025-06-26. The event list marks it invalid because the amount is below the fees. The chain shows no return.

## Reconciliation: the surplus down to zero

| Item | Rows | ETH | Basis and source |
|---|--:|--:|---|
| **Surplus** (2.552802602803597890 held less 2.084580713 owed) | | **0.468221889803597890** | run file; ran again, same figure |
| Receipt 2024-10-16, lock, from `0xd7122a51…` | 1 | -0.345000000000000000 | Ran, `ledger.csv` |
| Receipts 2024-11-20, cold, from `0x36bd6e4a…` | 2 | -0.110000000000000000 | Ran, `ledger.csv` |
| Receipt 2025-01-24, cold, through contract `0xaa99fc69…` | 1 | -0.288000000000000000 | Ran, `ledger.csv` |
| Two dust receipts, lock | 2 | -0.000000001000001000 | Ran, `ledger.csv` |
| Invalid event 4277, kept | 1 | -0.000010000000000000 | Ran, `event_tie.csv` |
| Sent out with no event, 2024-10-16, to `0xd7122a51…` | 1 | +0.100000000000000000 | Ran, `ledger.csv` |
| Sent out with no event, 2024-11-20, to `0x36bd6e4a…` | 1 | +0.004000000000000000 | Ran, `ledger.csv` |
| Sent out with no event, 2024-12-21, to `0x7b2eb867…` | 1 | +0.090000000000000000 | Ran, `ledger.csv` |
| Contract cold wallet, in and out again | 2 | 0.000000000000000000 | Ran, `ledger.csv` |
| Gas on payouts of tokens | 275 | +0.059969678183894550 | Ran, `ledger.csv` |
| Gas on payouts of ETH | 12 | +0.002893149130483776 | Ran, `ledger.csv` |
| Gas on everything else | 52 | +0.017925282882024784 | Ran, `ledger.csv` |
| Wrapped ETH never placed in the bridge (counts as owed) | 1 | +0.000000001000000000 | Ran, Ergo token boxes |
| **Residual** | | **0.000000000000000000** | |

A minus line made the surplus. A plus line reduced it.

## Exceptions

### 1. Money in with no event, above 0.001 ETH

None of these senders is in the wallet list, the DefiLlama list or the address list.

| Date (UTC) | Wallet | ETH | Sender | Transaction | What the data shows about the sender |
|---|---|--:|---|---|---|
| 2024-10-16 13:07:59 | lock | 0.345 | `0xd7122a51b6d7b7a78eda8791331fa447e7dcbd74` | `0x5a93dd206bef4a2e37583900a30b4bf63c3f0b52a2cf954dfbb9b7e7ca470b02` | Got 0.1 back from the lock wallet 10 hours later. Sent 0.1 the next morning as event 1879, the first ETH event. In events 1879, 1911, 1913, 1919, 2454, 2456. |
| 2024-11-20 10:22:23 | cold | 0.01 | `0x36bd6e4af27055bbc323b328b3261c0c07db4f86` | `0x7acd8bac475b675d8605fd05500a375a5ac45878ca12937cb4b17b077c78071e` | In no event. Got 0.004 back 4 minutes later. Also made 21 transfers of bridge tokens to the lock wallet and 62 to the cold wallet. |
| 2024-11-20 10:58:11 | cold | 0.1 | same | `0xca83e52c25cca8624180d52c85bbca6379e46ed6ec3beb65f3600e6c9668d86c` | same |
| 2025-01-24 13:23:35 | cold | 0.288 | contract `0xaa99fc695eb1bbfb359fbad718c7c6dafc03a839`, called by `0x45300136662dd4e58fc0df61e6290dffd992b785` | `0xeedad1267f5610c42d0ad976fb31cf659fed892d34e4289b6f8f07c2b974f9cd` | Neither is in any event. The call carried 1.5151565 ETH and named four recipients: 0.7619, 0.288 (this wallet), 0.3237792 and 0.1414773. The other three recipients are in no event and no list. |
| 2025-08-10 10:52:35 | contract cold | 0.007014424401279194 | `0xd74c7dc91b097898619c1ea08fb80bbea0670f35` | `0x0be3ce6e190ba1dcea9d81a6eff070bd0cf6da0549c3462a12ba3b828e1c0a50` | In no event. It also sent the transaction that created this wallet, under three minutes earlier. |

Dust, both to the lock wallet: 0.000000000000001 on 2026-03-09 from `0x6c0622eaa8f5f6b83edc5fc5774dd67580ac85f6`, and 0.000000001 on 2026-08-09 from `0xa8d0525523a0d0aadc6432a0983a50721b5b351c`. Neither is in any event.

### 2. Money out with no event

| Date (UTC) | Wallet | ETH | Recipient | Transaction | What the data shows |
|---|---|--:|---|---|---|
| 2024-10-16 23:16:23 | lock | 0.1 | `0xd7122a51b6d7b7a78eda8791331fa447e7dcbd74` | `0xd1b209cb29ce31c44cbce420f7fe7429064b6a170d77c5e81af4dc6d37694c17` | It had sent 0.345 the same day. |
| 2024-11-20 10:25:59 | cold | 0.004 | `0x36bd6e4af27055bbc323b328b3261c0c07db4f86` | `0x2c795608843df0f592b1629fa65b11d4e79d770090b6ce36aa869393fe887311` | It had sent 0.01 four minutes before. |
| 2024-12-21 07:28:23 | cold | **0.09** | `0x7b2eb867f96d2ee4b882c2cb9df542a8ceae509c` | `0x50dbbc8524c3697ef797b5a07efe8a99002dae077d537c675bff59a3c74a55c2` | It had sent no ETH to the bridge before. It is in 17 events, all later. |
| 2025-10-27 06:17:11 | contract cold | 0.007014424401279194 | `0x153cf7ab447c9758c26b1fbd99b4f9f866ed7799` | `0x636eea7e24f12e35efe29e5eaaa73a480b52aa5ab8711a52dcc4d5a3cd8b81dd` | The wallet's whole balance. Recipient is in no event and no list. |

The 0.09 is the only spend from the lock or cold wallet that no earlier receipt from the same address covers.

### 3. Gas rows with no matching event ("other transactions")

| Date (UTC) | Wallet | Gas | What it did |
|---|---|--:|---|
| 2024-12-10 | cold | 0.000383454709685736 | Empty transaction to the recipient of event 2768, carrying that event's id. The real payout (1.139803566) left the lock wallet the same evening. Paid once. |
| 2026-09-24 | cold | 0.000254042024880930 | Sent 678,874 raw units of RSN to `0x8207a49bd4d17b607aa91ac8ad918fb8fd05bdfc`. That is exactly the sum paid to it in an older RSN token for events 2218 and 2219. |
| 2026-09-24 | cold | 0.000267501019051680 | Sent 5,600,973 raw units of RSN to `0x4d8a6ec510973299d1992d3960a35ba9d5cd30e9`. That is exactly what it was paid in the older token for event 3195. |
| 2026-09-27 | lock | 0.000007209330655230 | Sent 885.1089 rsADA to `0x94edd1cfe4bd54b8e1f5f86d32e896b7fb725382`. That address had sent 885.108931 rsADA in on 2026-09-22 (`0x578e7a5d783e576a78956668aeb7862c17b626ba8d40067cf4febd28bd2932d3`), with no event. The call data ends with an id that is not in the event list. |

### 4. Owed, but can never be claimed

0.003043241 rsETH was burned on Ergo by its holder (Ergo transaction `381df2d2b41a6eca0dba0fc2cda597f5395b6c627c4ddaa4fd57799ee89d0d70`). It is the full payout of event 5080. It is still counted as owed.

## How this was read

| What | Source | Basis |
|---|---|---|
| Transactions, contract transfers, token transfers of the three wallets | Routescan public API, up to block 26709782 | Ran |
| Closing balances and transaction counts | publicnode RPC, same block | Ran |
| Gas of all 339 sent transactions | Checked against receipts from a second source (dRPC). 0 differences | Ran |
| Past balances | 190 reads on dRPC: before and at every block where ETH moved, plus evenly spaced blocks. 0 differences from the ledger | Ran |
| Wrapped ETH on Ergo | All 11,587 boxes that ever held the token, from an indexed Ergo node | Ran |
| Events | Rosen event list, read 2026-12-25 18:24 UTC | Read |
| Wrapped ETH on Cardano, Binance, Runes | Closing supply from the run file; movements on Cardano from the event list | Read |

Not checked:

- A second index of contract transfers. Blockscout refused automated reads. An in and an equal out between two of the 190 balance reads would not show.
- Cardano transactions. The Cardano side ties at the closing supply only.
- Ergo figures against a second provider. The closing figure does match the run file, which used another source.
- Who any sender or recipient is, and why they sent or got money.
