# ADA on the Rosen Bridge: T-chart at 2026-12-24

The ledgers and notes this chart names (`cardano_ada_ledger.csv`, `event_tie.csv`, `exceptions.md`, `fee_split.csv` and the others) are the working files behind it. They are not in this repository.

**Verdict.** The 5,595.436622 ADA shortfall is explained to a residual of 0.000031 ADA. It exists because every payout to Cardano takes 3.4 ADA from the reserve that no user is charged for in ADA: 3,381 payouts took 11,495.400000 ADA, and other ADA receipts covered only about half of it.

Every amount is accounted for. Who sent the two large receipts (3,998.002669 ADA), and why, is not known. See `exceptions.md`, item 1.

Terms. *Wrapped ADA* (rsADA) is the token the bridge issues on other chains against ADA it holds. *Owed* means wrapped ADA outside the bridge's own wallets. *Token payout* is a payout on Cardano of something other than ADA. Amounts are in ADA.

## T-account 1: ADA held on Cardano (lock + cold wallets)

| Debit (ADA in) | Rows | ADA | Credit (ADA out) | Rows | ADA |
|---|--:|--:|---|--:|--:|
| ADA deposits by users | 484 | 1,517,399.676116 | ADA payouts to users | 419 | 1,396,742.147547 |
| ADA arriving with token deposits | 1,496 | 1,755.786250 | ADA leaving with token payouts | 2,962 | 10,070.800000 |
| Two large receipts, no event | 2 | 3,998.002669 | Paid out, no event | 3 | 12.385078 |
| Other receipts, no event | 18 | 128.889141 | Fees on internal moves | 25 | 8.029203 |
| From issuer wallet | 22 | 37.699570 |  |  |  |
| **Total in** |  | **1,523,320.053746** | **Total out** |  | **1,406,833.361828** |
| **Closing balance** |  | **116,486.691918** | Wallets per Koios |  | 116,486.691918 |

Ledger less wallet balance: 0.000000.

## T-account 2: wrapped ADA owed

| Chain and class | Basis | Rows | Issued | Returned | Owed |
|---|---|---|--:|--:|--:|
| Ergo, paid to users and fee takers inside payouts | Ergo ledger | 459 | 1,504,308.164618 |  |  |
| Ergo, fees paid out in separate transactions | Ergo ledger | 446 | 12,597.386209 |  |  |
| Ergo, returned by users | Ergo ledger | 414 |  | 1,400,091.700215 |  |
| Ergo, supply never placed in the bridge | Ergo ledger | n/a | 0.000002 |  |  |
| **Ergo closing** |  |  |  |  | **116,813.850614** |
| Binance | events only | 8 issued, 4 returned | 12,096.168063 | 7,510.207962 | 4,585.960101 |
| Ethereum | events only | 17 issued, 3 returned | 2,631.897716 | 2,112.276660 | 519.621056 |
| Bitcoin Runes | events only | 2 issued, 0 returned | 162.696800 | 0.000000 | 162.696800 |
| Difference to closing supply, Ethereum | supply read |  |  | 0.000031 | -0.000031 |
| **Total** |  |  | **1,531,796.313408** | **1,409,714.184868** | **122,082.128540** |

Ergo is built from chain data. **Binance, Ethereum and Runes are event-derived, not chain-derived**: issued is the event amount less the fee taken on Ergo, returned is the event amount. Against the closing supply read for each chain:

| Chain | Event-derived | Closing supply read | Closing less derived |
|---|--:|--:|--:|
| binance | 4,585.960101 | 4,585.960101 | 0.000000 |
| ethereum | 519.621056 | 519.621025 | -0.000031 |
| bitcoin-runes | 162.696800 | 162.696800 | 0.000000 |

Transfers from Ergo to Binance (1) and Ergo to Ethereum (1) are in both columns: returned on Ergo, issued on the other chain.

## Reconciliation: owed down to held

| Item | Rows | ADA | File and column |
|---|--:|--:|---|
| **Wrapped ADA owed** |  | **122,082.128540** | T-account 2 |
| ADA sent to the user with each token payout (3.0 each) | 2,962 | -8,886.000000 | cardano_ada_ledger.csv: `recipient_lovelace`, class TOKEN_PAYOUT |
| Cardano transaction fee on token payouts (0.4 each) | 2,962 | -1,184.800000 | cardano_ada_ledger.csv: `tx_fee_lovelace`, class TOKEN_PAYOUT |
| Extra ADA sent to the user with each ADA payout (3.0 each) | 419 | -1,257.000000 | event_tie.csv: `extra_ada_to_recipient` (Cardano `recipient_lovelace` less event amount plus Ergo `actual_fee_raw`) |
| Cardano transaction fee on ADA payouts (0.4 each) | 419 | -167.600000 | cardano_ada_ledger.csv: `tx_fee_lovelace`, class ADA_PAYOUT |
| Cardano transaction fee on moves between the bridge's own wallets | 25 | -8.029203 | cardano_ada_ledger.csv: `delta_bridge_lovelace`, class INTERNAL |
| ADA that arrived together with token deposits | 1,496 | 1,755.786250 | cardano_ada_ledger.csv: `delta_bridge_lovelace`, class TOKEN_DEPOSIT |
| ADA in from the token issuer wallet | 22 | 37.699570 | cardano_ada_ledger.csv: `delta_bridge_lovelace`, class ISSUER_WALLET |
| Two large ADA receipts with no event (2,998.002669 and 1,000.000000) | 2 | 3,998.002669 | cardano_ada_ledger.csv: class UNCLASSIFIED; see exceptions.md item 1 |
| Other ADA receipts with no event | 18 | 128.889141 | cardano_ada_ledger.csv: class UNCLASSIFIED, positive rows |
| ADA paid out with no event | 3 | -12.385078 | cardano_ada_ledger.csv: class UNCLASSIFIED, negative rows |
| rsADA supply never placed in the bridge (counts as owed) | n/a | -0.000002 | control_numbers.json: `emission` less `opening_supply` |
| **unexplained** |  | **0.000031** | all of it is Ethereum: closing supply is lower than the events imply |
| **ADA held on Cardano** |  | **116,486.691918** | T-account 1 |
| Shortfall |  | 5,595.436622 | payout costs 11,495.400000 + internal fees 8.029203 + other out 12.385078 + never placed 0.000002 less receipts 5,920.377630 less Ethereum 0.000031 |

The line "unexplained" is what is left after the named items. It equals the Ethereum difference above, which was computed separately.

## Event tie

903 ADA events touch Cardano. The other 2 of 905 ADA events run Ergo to Binance and Ergo to Ethereum. Row by row in `event_tie.csv`.

| Status | Events |
|---|--:|
| TIES | 903 |
| DIFFERENCE | 0 |
| MISSING_ON_CARDANO | 0 |
| MISSING_ON_ERGO | 0 |

What TIES means:

- Cardano to Ergo: ADA in equals rsADA issued, with no adjustment.
- Cardano to another chain: ADA in equals the event amount. The other chain was not read.
- To Cardano: ADA out equals amount less the fee actually taken on Ergo, **plus exactly 3.4**. The 3.4 is the standing cost in the reconciliation. Without it, none of these payouts would tie.

| Direction | Events | Difference before the 3.4 |
|---|--:|--:|
| cardano>ergo | 459 | 0.000000 |
| ergo>cardano | 412 | 3.400000 |
| cardano>ethereum | 16 | 0.000000 |
| cardano>binance | 7 | 0.000000 |
| binance>cardano | 4 | 3.400000 |
| ethereum>cardano | 3 | 3.400000 |
| cardano>bitcoin-runes | 2 | 0.000000 |

32 of the 903 have a leg on Binance, Ethereum or Runes that was not read from that chain.

## Three questions settled

### 1. Who funds the 3.4 ADA per payout?

The ADA reserve does. The user's network fee is collected in the asset being bridged, not in ADA, and it is paid out on Ergo.

- **Token payouts.** All 2,962 have a network fee above zero, denominated in the event's own token. Not one is in ADA. By token: ERG 2,328, RSN 172, rsPALM 164, BTC 61, rsHOSKY 55, COMET 46, and 29 others. On 2,896 of them the tokens that left the bridge equal amount less both fees exactly, which confirms the unit on chain. On the other 66 the quantity differs.
- **ADA payouts.** The network fee is about 4.0 per payout, taken in rsADA on Ergo. Over the 419 payouts it came to 1,676.062957 rsADA. That is more than the 1,424.600000 ADA these payouts cost the reserve. But the rsADA stays in circulation as a claim on the reserve, so it does not close the gap while it sits there.
- **Where that fee sits.** Ergo address `9hp3fH6LkT5tkKqrYUXX4J2D1TEYcBht62RhU6EXnSXCdrBH5jQ` received the network fee of all 905 ADA events: 1,868.541580 rsADA. It still holds 1,868.541580, and 0 of its 905 rsADA boxes have ever been spent. That amount is part of the 122,082.128540 owed. That Rosen controls this address is inferred from the guard code and the fee pattern.
- **Guard code** (`guard-service` at b1f5ab6, October 2026, may be out of date):
  - `services/guard-service/src/event/eventOrder.ts` lines 34 and 155 to 158: every payment order starts with the chain's minimum native amount.
  - The same file, lines 174 to 183: for ADA, amount less fees is added on top of that minimum. For a token, the token is added beside it. No line deducts the minimum from the user.
  - The same file, lines 532 to 543: the network fee goes to `networkFeeRepoAddress` on Ergo, in the event's token.
  - `packages/chains/cardano/lib/cardanoChain.ts` lines 673 to 679 return `minBoxValue`. Line 279 takes the transaction fee out of the bridge's change.
  - `services/guard-service/config/default.yaml` lines 153 and 154: `minUtxoValue` 3000000 and `fee` 400000. The production config was not seen, but all 3,381 payouts on chain show these two values.
- **What does come back in ADA.** Token deposits brought in 1,755.786250 ADA. That is 17.4% of what token payouts took out.

### 2. Is it a slow drain or a step?

A slow drain that follows the payout count, 3.4 ADA at a time. The only steps are the two large receipts, and they made the shortfall smaller.

| End of | Payouts to Cardano so far | Payout cost | Token deposit ADA | Other small items, net in | Two large receipts | Shortfall | In transit | Events in transit |
|---|--:|--:|--:|--:|--:|--:|--:|--:|
| 2023-12-31 | 49 | 166.600000 | 9.395800 | 5.600000 | 1,000.000000 | -848.395800 | -7,056.743009 | 5 |
| 2024-06-30 | 938 | 3,189.200000 | 451.873330 | 49.836382 | 1,000.000000 | 1,687.490288 | 0.000000 | 0 |
| 2024-12-31 | 1,983 | 6,742.200000 | 821.701500 | 77.789424 | 3,998.002669 | 1,844.706407 | -3,020.000000 | 1 |
| 2025-06-30 | 2,716 | 9,234.400000 | 1,145.800570 | 81.550035 | 3,998.002669 | 4,009.046726 | 0.000000 | 0 |
| 2025-12-31 | 3,126 | 10,628.400000 | 1,481.890060 | 86.695042 | 3,998.002669 | 5,061.812229 | 0.000000 | 0 |
| 2026-06-30 | 3,262 | 11,090.800000 | 1,622.874470 | 88.493142 | 3,998.002669 | 5,381.429719 | 0.000000 | 0 |
| 2026-12-24 | 3,381 | 11,495.400000 | 1,755.786250 | 146.174430 | 3,998.002669 | 5,595.436651 | 0.000000 | 0 |

A negative shortfall is a surplus. *In transit* is a timing effect: one side of an event had happened by that date and the other had not. It is not part of the shortfall shown. For the 7 events from Binance and Ethereum the lock time is the event list timestamp. The last row is -0.000029 different from 5,595.436622: the Ethereum difference and the 0.000002 never placed.

Without the two large receipts the shortfall today would be 9,593.439291 ADA.

### 3. Do the Ergo fee actuals close the 7.8 ADA residual?

Yes. On 8 ADA payouts the fee taken on Ergo was higher than the event's fee fields, by 7.799908 in total. The count that left the residual used the event fields.

| Item | ADA |
|---|--:|
| Fee under-stated by the event fields, 8 events | 7.799908 |
| Ethereum closing less derived | -0.000031 |
| Supply never placed on Ergo | 0.000002 |
| **Sum** | **7.799879** |
| Residual in the count that used the event fields | 7.799879 |

The same 8 events are the payouts that seemed not to get the extra 3 ADA. With the actual fee, all 419 got exactly 3.000000.

## What is proven, inferred and not checked

**Proven from the files**
- The Cardano ledger equals the wallet balances, with 0 difference. The Ergo ledger gives the circulating figure, with 0.000002 never placed.
- All 903 ADA events tie on the Cardano and Ergo ledgers, on the terms above.
- Every payout to Cardano cost 3.4 ADA: 3.0 to the user and 0.4 in Cardano transaction fee.

**Inferred**
- The movements on Binance, Ethereum and Runes. They come from Rosen's own event list.
- That the network fee address belongs to Rosen.
- That the issuer wallet rows are ADA carried along with token stock. The ledger only shows the wallet and the amounts.

**Not checked**
- Who made the two large receipts, and why.
- Token transfers on Binance, Ethereum and Runes, so the 0.000031 on Ethereum has no transaction behind it.
- Ergo figures against a second provider. Cardano detail was cross-checked on 116 transactions, not all 5,431.
- The market value of network fees collected in other tokens. They may be worth more or less than 3.4 ADA.
- Other assets. This chart covers ADA only.

1.006647 rsADA was burned on Ergo by holders and can never be claimed. It is still counted as owed.

## Fees and rewards: who received what (added 2026-12-24)

Source: `fee_split.py`, which reads the reward transaction (`spendTxId`) of each of the 905 ADA events from the
Ergo explorer (`api.ergoplatform.com`, one source, not cross-checked). Per-event rows are in `fee_split.csv`.
The wrapped ADA totals equal the Ergo ledger's fee total of 24,898.526037 exactly.

### Fees taken in wrapped ADA (rsADA)

| Fee | rsADA | Share | Recipient |
|---|--:|--:|---|
| Bridge fee | 23,029.984457 | 92.5% | One script address, `HNJiaJVyw1qz5jgK…72oG4xt3` (full string in `wallets.json`). Not the cold wallet. Not named in release 7.2.0. Holds 317.503989 rsADA on 2026-12-24. |
| Network fee | 1,868.541580 | 7.5% | One wallet, `9hp3fH6LkT5tkKqrYUXX4J2D1TEYcBht62RhU6EXnSXCdrBH5jQ`. Never spent. |
| To watchers or anyone else | 0.000000 | 0% | |
| **Total** | **24,898.526037** | | |

### Rewards paid in RSN and eRSN, out of the bridge's Ergo wallet, in the same transaction

| Reward token | Events | To watchers | Share | To one other script address | Share |
|---|--:|--:|--:|--:|--:|
| RSN (until 2024-09) | 346 | 33,779.975 | 69.98% | 14,493.386 | 30.02% |
| eRSN (from 2024-09-03) | 559 | 161,919.993 | 69.99% | 69,424.174 | 30.01% |
| **Both** | **905** | **195,699.968** | **69.99%** | **83,917.560** | **30.01%** |

- The watcher share rounds to 70% on every one of the 905 events. No event has no reward.
- The other 30% goes to one address on all 905 events, `HNJiaJVyw1z7…wbqPCA`. That it belongs to the guards is
  inferred from the guard config setting `reward.emissionAddress` ("guards address for receiving emitted tokens").
- By year (watchers / other address): 2023 3,376 / 1,449; 2024 58,106 / 24,928; 2025 95,580 / 40,980; 2026 38,638 / 16,561.
- The guard code at `b1f5ab6` defaults to giving watchers 50% of the bridge fee in the transferred token
  (`reward.watchersSharePercent`). On chain, watchers received no rsADA on any ADA event, so production runs a
  different setting. The production config was not seen.
