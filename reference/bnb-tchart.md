# BNB on the Rosen Bridge: T-chart at 2026-12-27

Two files this chart names, `ledger.csv` and `event_tie.csv`, are the working files behind it. They are not in this repository.

**Verdict.** The 0.049076743800000000 BNB surplus is explained to a residual of 0. It is 0.16 BNB that arrived with no bridge event on 2025-02-11, less 0.1 BNB sent out with no event two hours later, less 0.010923255200000000 BNB of gas, less one raw unit of wrapped BNB (0.000000001).

The surplus opened before the first BNB event of 2025-02-20. Since 2025-02-11 gas has only reduced it, apart from one amount that came in on 2025-08-10 and left again on 2025-10-27. Every BNB deposit was matched by the same amount of wrapped BNB, fees included. Every BNB payout was the event amount less the fees in the event list. Payouts of other tokens are counted here only for their gas.

The 0.1 went to an address that then created 66 token contracts on BNB Chain, the last on 2026-11-11, and sent tokens of each to the cold wallet. It spent 0.0514675114 on gas and still holds 0.0485324886. The monitor does not count that address as reserve.

Who sent the 0.16, and why, is not known.

Terms. *Wrapped BNB* (rsBNB) is the token issued on other chains against BNB held here. *Owed* means wrapped BNB outside the bridge's lock and cold wallets on the other chains. It includes 0.033245834 at two Ergo addresses that receive fees, which the monitor does not count as reserve. *Lock*, *cold* and *contract cold* are the three wallets on BNB Chain that the monitor counts as reserve. An *event* is one transfer in the bridge's public list. Amounts are in BNB.

Basis. **Ran** means computed for this chart from chain data. **Read** means taken from a file or event list and not checked on its chain. The *run file* is `state/reserves-20261227T153947Z.json`, a saved run of this monitor.

## T-account 1: BNB held on BNB Chain, three wallets together

First movement 2025-02-11. Closing block 141819265, 2026-12-27 15:50:17 UTC. Amounts and gas: Ran. Which event a row belongs to comes from the event list (Read). Row detail: `ledger.csv`.

| Debit (BNB in) | Rows | BNB | Credit (BNB out) | Rows | BNB |
|---|--:|--:|---|--:|--:|
| Deposits by users, with event | 12 | 5.400734159000000000 | Payouts to users, with event | 10 | 4.425820811000000000 |
| BNB arriving with token deposits | 0 | 0.000000000000000000 | Spend with no event, cold | 1 | 0.100000000000000000 |
| Receipt with no event, cold | 1 | 0.160000000000000000 | Spend with no event, contract cold | 1 | 0.009926973200000000 |
| Receipt with no event, contract cold | 1 | 0.009926973200000000 | Gas on payouts of BNB | 10 | 0.000097956000000000 |
| Moves between own wallets | 2 | 0.059000000000000000 | Gas on payouts of tokens | 268 | 0.003383991300000000 |
| | | | Gas on moving tokens between own wallets | 58 | 0.007132406900000000 |
| | | | Gas on moving BNB between own wallets | 2 | 0.000084000000000000 |
| | | | Gas on the spend with no event | 1 | 0.000063000000000000 |
| | | | Gas on other transactions | 3 | 0.000161901000000000 |
| | | | Moves between own wallets | 2 | 0.059000000000000000 |
| **Total in** | | **5.629661132200000000** | **Total out** | | **4.605671039400000000** |
| **Closing balance** | | **1.023990092800000000** | Wallets, read from chain | | 1.023990092800000000 |

**Ledger less wallet balance: 0.000000000000000000**, for each wallet and in total.

| Wallet | Transactions it sent | Chain's own count | Ledger | Chain at the same block | Difference |
|---|--:|--:|--:|--:|--:|
| Lock | 281 | 281 | 0.972405129700000000 | 0.972405129700000000 | 0 |
| Cold | 61 | 61 | 0.051584963100000000 | 0.051584963100000000 | 0 |
| Contract cold | n/a | n/a | 0.000000000000000000 | 0.000000000000000000 | 0 |

Gas is 342 transactions, 0.010923255200000000. None failed. The two transactions that ran the contract cold wallet were sent and paid for by another address.

## T-account 2: wrapped BNB owed

| Chain and class | Basis | Rows | Issued | Returned | Owed |
|---|---|--:|--:|--:|--:|
| Ergo, paid to users | Ran | 10 | 5.164969056 | | |
| Ergo, fees on transfers to Ergo | Ran | 10 | 0.156633303 | | |
| Ergo, fees on payouts to BNB Chain | Ran | 10 | 0.147321887 | | |
| Ergo, fees on transfers to Cardano | Ran | 3 | 0.042733544 | | |
| Ergo, fees on the transfer to Ethereum | Ran | 1 | 0.019131800 | | |
| Ergo, returned by users | Ran | 9 | | 4.563029388 | |
| Ergo, supply never placed in the bridge | Ran | 1 | 0.000000001 | | |
| **Ergo closing** | | | | | **0.967760203** |
| Cardano, issued | Ran | 3 | 0.082587123 | | |
| Cardano, returned | Ran | 2 | | 0.075433977 | |
| **Cardano closing** | | | | | **0.007153146** |
| Ethereum, issued | Ran | 1 | 0.080868200 | | |
| Ethereum, returned | Ran | 1 | | 0.080868200 | |
| **Ethereum closing** | | | | | **0.000000000** |
| Bitcoin Runes, no event | Read, run file | 0 | | | 0.000000000 |
| **Total** | | | **5.694244914** | **4.719331565** | **0.974913349** |

| Chain | By this chart | Closing supply in the run file (2026-12-27, read 15:48 UTC) | Difference |
|---|--:|--:|--:|
| Ergo | 0.967760203 | 0.967760203 | 0 |
| Cardano | 0.007153146 | 0.007153146 | 0 |
| Ethereum | 0.000000000 | 0.000000000 | 0 |
| Bitcoin Runes | n/a | 0.000000000 | n/a |

The rows leave out the first placing of the token stock in the bridge's wallets. It came in one transaction on each of the three chains: 99,999,999.999999999 of 100,000,000 on Ergo (2025-02-16), the full supply on Cardano and on Ethereum (2025-02-11).

Fees are taken in wrapped BNB on Ergo and handed out there. They stay a claim on the reserve, so they are in the owed figure and add nothing to the surplus.

## Event tie

24 events have BNB as the asset. All are completed. Row by row in `event_tie.csv`. *Arrived* is what the bridge received. *Paid* is what the user got. *Fees* are what the bridge paid out on Ergo as fees. All three are Ran, on both chains of each event. They are compared with the amount and fees in the event list (Read).

| Direction | Events | Arrived | Paid | Fees | Differences |
|---|--:|--:|--:|--:|--:|
| BNB Chain to Ethereum | 1 | 0.100000000 | 0.080868200 | 0.019131800 | 0 |
| Ethereum to Ergo | 1 | 0.080868200 | 0.065320667 | 0.015547533 | 0 |
| Ergo to Cardano | 1 | 0.065320667 | 0.045491825 | 0.019828842 | 0 |
| Cardano to BNB Chain | 2 | 0.075433977 | 0.052477924 | 0.022956053 | 0 |
| BNB Chain to Ergo | 9 | 5.240734159 | 5.099648389 | 0.141085770 | 0 |
| Ergo to BNB Chain | 8 | 4.497708721 | 4.373342887 | 0.124365834 | 0 |
| BNB Chain to Cardano | 2 | 0.060000000 | 0.037095298 | 0.022904702 | 0 |

- Every BNB deposit row has an event, and every BNB payout row has an event. No BNB event lacks its row on either chain.
- Nothing was in flight at the closing block.
- 9 of the 10 BNB payouts on BNB Chain, 121 of the 268 token payouts there, and the one payout on Ethereum have another transaction id than the event list gives. Each carries the event id at the end of its call data.
- Event 6000: 0.017069315 arrived, the declared fees were 0.017069313, and the user got 0.000000002.
- 269 events pay another asset out on BNB Chain. 268 have their transaction. The other is event 4277, which the event list marks invalid.

## Reconciliation: the surplus down to zero

| Item | Rows | BNB | Basis and source |
|---|--:|--:|---|
| **Surplus** (1.023990092800000000 held less 0.974913349 owed) | | **0.049076743800000000** | run file; ran again, same figure |
| Receipt 2025-02-11, cold, from `0x153cf7ab…` | 1 | -0.160000000000000000 | Ran, `ledger.csv` |
| Sent out with no event, 2025-02-11, to `0x4f68032e…` | 1 | +0.100000000000000000 | Ran, `ledger.csv` |
| Contract cold wallet, in and out again | 2 | 0.000000000000000000 | Ran, `ledger.csv` |
| Gas on moving tokens between own wallets | 58 | +0.007132406900000000 | Ran, `ledger.csv` |
| Gas on payouts of tokens | 268 | +0.003383991300000000 | Ran, `ledger.csv` |
| Gas on payouts of BNB | 10 | +0.000097956000000000 | Ran, `ledger.csv` |
| Gas on everything else | 6 | +0.000308901000000000 | Ran, `ledger.csv` |
| Wrapped BNB never placed in the bridge (counts as owed) | 1 | +0.000000001000000000 | Ran, Ergo token boxes |
| **Residual** | | **0.000000000000000000** | |

A minus line made the surplus. A plus line reduced it.

## When the surplus opened

In two steps on one day, then a slow fall from gas.

| Point | Balance after it |
|---|--:|
| 2025-02-11 09:47:58, 0.16 arrives | 0.160000000000000000 |
| 2025-02-11 11:42:58, 0.1 leaves, with its gas | 0.059937000000000000 |
| 2026-12-24, the accepted baseline | 0.049082014800000000 |
| 2026-12-27, closing | 0.049076743800000000 |

The fall since the baseline is 0.000005271, the gas of two token payouts.

By month. *Other* is receipts less spends with no event. The balance at each month's end was computed twice: by adding these columns, and as BNB held less wrapped BNB owed at that moment. The two agree in all 23 months. The one raw unit never placed is taken off from 2025-02. Amounts and gas: Ran. Which transactions are payouts comes from the event list (Read).

| Month | Payouts | Other sent transactions | Gas | Other | Balance at end |
|---|--:|--:|--:|--:|--:|
| 2025-02 | 8 | 46 | -0.007169242000000000 | 0.060000000000000000 | 0.052830757000000000 |
| 2025-03 | 3 | 0 | -0.000096502000000000 | 0.000000000000000000 | 0.052734255000000000 |
| 2025-04 | 35 | 4 | -0.002368614000000000 | 0.000000000000000000 | 0.050365641000000000 |
| 2025-05 | 24 | 0 | -0.000684655200000000 | 0.000000000000000000 | 0.049680985800000000 |
| 2025-06 | 16 | 0 | -0.000072744200000000 | 0.000000000000000000 | 0.049608241600000000 |
| 2025-07 | 14 | 1 | -0.000062666600000000 | 0.000000000000000000 | 0.049545575000000000 |
| 2025-08 | 7 | 0 | -0.000033857600000000 | 0.009926973200000000 | 0.059438690600000000 |
| 2025-09 | 11 | 0 | -0.000043949700000000 | 0.000000000000000000 | 0.059394740900000000 |
| 2025-10 | 8 | 0 | -0.000020228400000000 | -0.009926973200000000 | 0.049447539300000000 |
| 2025-11 | 8 | 7 | -0.000036969600000000 | 0.000000000000000000 | 0.049410569700000000 |
| 2025-12 | 10 | 0 | -0.000022083000000000 | 0.000000000000000000 | 0.049388486700000000 |
| 2026-01 | 5 | 1 | -0.000014927000000000 | 0.000000000000000000 | 0.049373559700000000 |
| 2026-02 | 1 | 0 | -0.000002635500000000 | 0.000000000000000000 | 0.049370924200000000 |
| 2026-03 | 6 | 0 | -0.000014958600000000 | 0.000000000000000000 | 0.049355965600000000 |
| 2026-04 | 1 | 0 | -0.000002636100000000 | 0.000000000000000000 | 0.049353329500000000 |
| 2026-05 | 1 | 0 | -0.000002634900000000 | 0.000000000000000000 | 0.049350694600000000 |
| 2026-06 | 5 | 0 | -0.000009948400000000 | 0.000000000000000000 | 0.049340746200000000 |
| 2026-07 | 2 | 1 | -0.000007025300000000 | 0.000000000000000000 | 0.049333720900000000 |
| 2026-08 | 4 | 0 | -0.000010540800000000 | 0.000000000000000000 | 0.049323180100000000 |
| 2026-09 | 48 | 2 | -0.000114643400000000 | 0.000000000000000000 | 0.049208536700000000 |
| 2026-10 | 17 | 1 | -0.000037172400000000 | 0.000000000000000000 | 0.049171364300000000 |
| 2026-11 | 18 | 1 | -0.000038926100000000 | 0.000000000000000000 | 0.049132438200000000 |
| 2026-12 | 26 | 0 | -0.000055694400000000 | 0.000000000000000000 | 0.049076743800000000 |

A payout costs far less than at the start: up to 0.000052722 in February 2025, 0.0000026355 for each of the last three.

## Exceptions

### 1. BNB in with no event

Neither sender is in the event list, the wallet list or the DefiLlama list.

| Date (UTC) | Wallet | BNB | Sender | Transaction | What the data shows about the sender |
|---|---|--:|---|---|---|
| 2025-02-11 09:47:58 | cold | **0.16** | `0x153cf7ab447c9758c26b1fbd99b4f9f866ed7799` | `0xce04987ce20fa91d55024d0e30f6972ff2a72fc841ca1210ff194853dc76299c` | The first BNB movement of any bridge wallet on this chain. No BNB went back from the cold wallet. The same address received the whole balance of the contract cold wallet on 2025-10-27, here and on Ethereum. |
| 2025-08-10 10:53:24 | contract cold | 0.0099269732 | `0xd74c7dc91b097898619c1ea08fb80bbea0670f35` | `0x0b4cce5f653fa682217c9045a65340ac7851cac5840894f55673748ab3d20e2b` | Came four minutes after the wallet was created. The same address later sent both transactions that ran this wallet. |

### 2. BNB out with no event

| Date (UTC) | Wallet | BNB | Recipient | Transaction | What the data shows |
|---|---|--:|---|---|---|
| 2025-02-11 11:42:58 | cold | **0.1** | `0x4f68032ebe64b353a22fe1d9b7a6af43dd38bacb` | `0x3de548a7d54c78733627a02b1e2c24862d5083402d4586b044d83aebf840324b` | See below. |
| 2025-10-27 06:10:31 | contract cold | 0.0099269732 | `0x153cf7ab447c9758c26b1fbd99b4f9f866ed7799` | `0x8f45404e218be5a82fec007f61e4d2795141dbf8330c917280a3a1f5fefeff84` | The wallet's whole balance. The recipient is the sender of the 0.16. |

**Where the 0.1 went.** It is the only BNB the recipient ever received. Seven minutes later the recipient began to create token contracts. By 2026-11-11 it had created 66 and sent tokens of each of the 66 to the cold wallet, in 132 transactions. Their gas was 0.0514675114. The other 0.0485324886 is still there. The monitor's wallet list calls this address an old hot wallet of the bridge, because DefiLlama's list named it from 2025-02-18 to 2025-11-12. The monitor does not count it as reserve. If it were counted, the surplus would be 0.0976092324.

### 3. Gas rows with no matching event ("other transactions")

Token amounts are in raw units.

| Date (UTC) | Wallet | Gas | What it did |
|---|---|--:|---|
| 2025-04-11 | cold | 0.000156630 | Sent 3,558,042,877,000,000 rsPALM to `0xd852442e9e2bcc4194f2aec5774b00acd6e94bb2` (`0xd9035e73f43baad22320c47f139a94c44bdf297dd9d557e5e2017c0a98375028`). The PALM reason in the baseline names this transaction. |
| 2026-09-27 | lock | 0.0000026361 | Sent 15,297,756,433,100 rsPALM to `0xd8cd25b9d20923d157f438eddca0e7d0bdd224f9` (`0x262283f672ce12a073dc83973b08bae7499a9b29ca6da04035895de441684449`). That address had sent in the same amount on 2026-09-15 with no event. It sent the same total again on 2026-10-01, as events 5750 and 5751. |
| 2026-10-01 | lock | 0.0000026349 | Sent 2,554,655,720 rsADA to `0xdee8f81017ebca8aaa096c3e78db2c417b7fcd45` (`0x4704355e56ff6a5f9707d24d6648f5256b8b330a220480eb285b43cd8dac1afe`). That address had sent in the same amount on 2026-09-10 with no event. It sent it again on 2026-10-15, as event 5801. |

The call data of the last two ends with an id that is not in the event list.

## How this was read

| What | Source | Basis |
|---|---|---|
| Transactions, contract transfers and token transfers of the three wallets and of the address that got the 0.1, in and out | NodeReal, blocks 40,000,000 to 141819265. Balances and transaction counts were 0 just before the first block | Ran |
| Closing balances and transaction counts | publicnode RPC, same block | Ran |
| Balances before and at every block where the ledger moves, plus evenly spaced blocks | NodeReal, 830 reads of past state. 0 differences from the ledger | Ran |
| Balances before and at every block where BNB value moved, plus evenly spaced blocks | Blast public RPC, no key, 183 reads. 0 differences | Ran |
| Gas of all 342 sent transactions, and of the 66 contract creations | Receipts from the Blast public RPC. 0 differences | Ran |
| Wrapped BNB on Ergo | All 7,083 boxes that ever held the token, from an indexed Ergo node | Ran |
| Wrapped BNB on Cardano | Koios, all 877 transactions that ever moved the token. Issued less held equals the only outside holding | Ran |
| Wrapped BNB on Ethereum | Routescan token transfers of the lock and cold wallets, balances from publicnode at block 26722683 | Ran |
| Wrapped BNB on Bitcoin Runes | Run file: the full supply is in the bridge's wallet | Read |
| Events | Rosen event list, read 2026-12-27 15:28 UTC | Read |
| Earlier custody figures | 20 saved runs of this monitor, 2026-12-24 to 2026-12-27. Each equals a balance the ledger shows within an hour of the run | Read |

Not checked:

- A second index of contract transfers. For lock and cold nothing can be hidden: BNB leaves them only in a transaction they send, and all 342 are here. The contract cold wallet's own counter shows 2 executed transactions, and both are here.
- Bitcoin Runes transactions.
- Ergo figures against a second provider. The closing figure matches the run file, which used another source.
- Who any sender or recipient is, and why they sent or got BNB.
