# ERG on the Rosen Bridge: T-chart at 2026-12-27

Two files this chart names, `ledger.csv` and `event_tie.csv`, are the working files behind it. They are not in this repository.

**Verdict.** The 92.953929594 ERG shortage is explained to a residual of 0. Running costs of transfers took 337.554231594 ERG out of the lock and cold wallets. That is on top of the fees taken from ERG transfers. Another 3.501100000 ERG was sent out with no event. Other receipts of 248.101402000 ERG covered part of it.

The largest cost is ERG added to each payout on Ergo: 313.357100000 ERG over 1,857 payouts. It has been 0.2003 ERG per payout since 2024-02-29. For the ERG transfers in the event list, every deposit on Ergo, Cardano and Ethereum arrived, and no payout on these chains was more than the event amount less the fees taken, apart from this added amount. In 79 of them the fees taken were higher than the event list declares, by 85.140227240 ERG in total. Other assets were not tested here. On Binance and Bitcoin Runes only the closing supply was compared.

The balance first went below zero on 2024-03-10. A single receipt of 200 ERG on 2024-09-09 put it above zero again. It has been below zero since 2025-06-25.

Every amount is accounted for. Who sent the receipts with no event, and why, is not known.

Terms. *Wrapped ERG* (rsERG) is the token issued on other chains against ERG held here. *Owed* means wrapped ERG outside the bridge's own wallets. *Lock* and *cold* are the two wallets on Ergo that hold the bridged ERG. Other addresses of the bridge also hold ERG and are not counted here: the watcher collateral contract, and three wallets that receive fees. An *event* is one transfer in the bridge's public list. A *token payout* is a payout of something other than ERG. Amounts are in ERG.

Basis. **Ran** means computed for this chart from chain data. **Read** means taken from a file or event list and not checked on its chain. The *run file* is `state/reserves-20261227T014441Z.json`, a saved run of this monitor.

## T-account 1: ERG held on Ergo, lock and cold together

First movement 2023-12-05. The first event is of 2023-12-21. Closing height 1947012, 2026-12-27 01:11:14 UTC. ERG amounts: Ran. Which event a row belongs to, and the event amount, come from the event list (Read). The amount and recipient of 3,487 of the 3,489 ERG events equal the bridge's own record on Ergo. The two invalid events have no such record. Row detail: `ledger.csv`, 9,492 transactions.

| Debit (ERG in) | Rows | ERG | Credit (ERG out) | Rows | ERG |
|---|--:|--:|---|--:|--:|
| Deposits by users, with event | 2,439 | 10,101,809.397930862 | Payouts to users, amount due | 996 | 7,282,213.443823666 |
| Deposits of invalid events (5565, 5968) | 2 | 20.004000000 | ERG fees paid out, transfers to Ergo | 996 | 42,488.162360312 |
| ERG arriving with token deposits | 895 | 0.538000000 | ERG fees paid out, transfers to other chains | 2,489 | 65,343.373075185 |
| Receipts with no event | 42 | 227.559402000 | ERG added to ERG payouts | 996 | 182.298800000 |
| | | | ERG added to token payouts | 861 | 131.058300000 |
| | | | ERG placed in fee and reward boxes | 6,082 | 17.471400000 |
| | | | Network fees on payouts and rewards | 6,082 | 6.690200000 |
| | | | Network fees on events closed with no payout | 5 | 0.008200000 |
| | | | Network fees on moves between own wallets | 25 | 0.027500000 |
| | | | Rounding left over from watcher boxes | n/a | -0.000168406 |
| | | | Spends with no event | 2 | 3.501100000 |
| **Total in** | | **10,102,057.499332862** | **Total out** | | **7,390,386.034590757** |
| **Closing balance** | | **2,711,671.464742105** | Wallets, read from chain | | 2,711,671.464742105 |

One transaction can appear in several credit rows. The 25 moves between the two wallets cancel out here, apart from their network fees. They brought 2,404,287.275220730 ERG net to the cold wallet.

**Ledger less wallet balance: 0.000000000**, for each wallet, at two heights:

| Wallet | Ledger at 1947012 | Run file (public explorer) | Ledger at 1947429 | Node at 1947429 | Difference |
|---|--:|--:|--:|--:|--:|
| Lock | 307,368.669720375 | 307,368.669720375 | 306,980.922474628 | 306,980.922474628 | 0 |
| Cold | 2,404,302.795021730 | 2,404,302.795021730 | 2,404,302.795021730 | 2,404,302.795021730 | 0 |

The chart closes at 1947012, the height of the monitor's event records in the run file. The run file read the wrapped ERG supplies about 40 minutes later, from 01:52:52 to 01:53:15 UTC. The wallets did not move between height 1946999 and 1947060, so the figures fit together.

## T-account 2: wrapped ERG owed

| Chain and class | Basis | Rows | Issued | Returned | Owed |
|---|---|--:|--:|--:|--:|
| Cardano, issued | Ran | 2,357 | 9,957,678.865977573 | | |
| Cardano, returned | Ran | 988 | | 7,306,834.552853042 | |
| **Cardano closing** | | | | | **2,650,844.313124531** |
| Ethereum, issued | Ran | 98 | 105,026.850968070 | | |
| Ethereum, returned | Ran | 45 | | 77,949.844380939 | |
| **Ethereum closing** | | | | | **27,077.006587131** |
| Binance, issued | Read, events | 33 | 41,365.032819070 | | |
| Binance, returned | Read, events | 15 | | 9,974.239336767 | |
| **Binance closing** | | | | | **31,390.793482303** |
| Bitcoin Runes, issued | Read, events | 1 | 64.775308519 | | |
| **Bitcoin Runes closing** | | | | | **64.775308519** |
| **Total** | | | **10,104,135.525073232** | **7,394,758.636570748** | **2,709,376.888502484** |

| Chain | By this chart | Closing supply in the run file (a run of 2026-12-27, 01:45 to 01:53 UTC) | Difference |
|---|--:|--:|--:|
| Cardano | 2,650,844.313124531 | 2,650,844.313124531 | 0 |
| Ethereum | 27,077.006587131 | 27,077.006587131 | 0 |
| Binance | 31,390.793482303 | 31,390.793482303 | 0 |
| Bitcoin Runes | 64.775308519 | 64.775308519 | 0 |

The rows above leave out the first placing of the token stock in the bridge's wallets. On Cardano it came in 4 transactions and on Ethereum in 2. Each adds up to the full supply of 97,739,924.5, so no wrapped ERG on these two chains came into circulation outside an event.

For Binance and Runes, issued means the event amount less the fees taken on Ergo. The fees are Ran.

## Event tie

3,489 events have ERG as the asset. Row by row in `event_tie.csv`. *Arrived* is what the bridge received. *Paid* is what the user got, before any added ERG. *Fees* are what the reward transaction on Ergo paid out. "Differences" counts events where arrived is not the event amount, or paid is not arrived less fees.

For payouts on Ergo, *Paid* is the amount due. The check there is that the user's box holds exactly 0.0003 or 0.2003 more, and it does in all 996. For Binance and Bitcoin Runes the amounts come from the event list and the fees, so a 0 there is not a check of those chains.

| Direction | Events | Arrived | Paid | Fees | Differences |
|---|--:|--:|--:|--:|--:|
| Ergo to Cardano | 2,333 | 9,975,819.956861768 | 9,913,376.486624544 | 62,423.466237224 | 1 (event 5968) |
| Cardano to Ergo | 965 | 7,283,148.947476352 | 7,241,397.342539784 | 41,751.604936568 | 0 |
| Ergo to Ethereum | 79 | 90,095.878490749 | 88,693.497761960 | 1,402.380728789 | 0 |
| Ethereum to Ergo | 19 | 32,988.959907336 | 32,368.183216303 | 294.386521818 | 0 |
| Ethereum to Cardano | 25 | 43,967.310478675 | 43,576.580096755 | 390.730381920 | 0 |
| Cardano to Ethereum | 18 | 16,386.674081728 | 16,033.903212354 | 352.770869374 | 0 |
| Ergo to Binance | 28 | 35,813.566578345 | 33,229.016399122 | 523.410179223 | 0 (Ergo side only) |
| Binance to Ergo | 13 | 8,890.088969505 | 8,447.918067579 | 442.170901926 | 0 (added amount only) |
| Cardano to Binance | 5 | 7,298.931294962 | 7,175.347038727 | 123.584256235 | 0 (Cardano side only) |
| Ethereum to Binance | 1 | 993.573994928 | 960.669381221 | 32.904613707 | 0 (Ethereum side only) |
| Binance to Ethereum | 1 | 320.000000000 | 299.449993756 | 20.550006244 | 0 (Ethereum side only) |
| Binance to Cardano | 1 | 764.150367262 | 725.799256274 | 38.351110988 | 0 (Cardano side only) |
| Ergo to Bitcoin Runes | 1 | 100.000000000 | 64.775308519 | 35.224691481 | 0 (Ergo side only) |

- **Taken in and not paid at the closing height, 4 events.** Events 6188 (326.390169215, Ethereum to Ergo) and 6195 (2,061.140000000, Ergo to Binance) were in flight. Together they are the 2,387.530169215 in the reconciliation. Both have since been completed. Events 5565 and 5968 are marked invalid, and no return is seen on chain.
- **Event 5968.** The event says 0.002. The transaction put 0.004 into the lock wallet, in two boxes of 0.002. The second box is in no event.
- **Fees above the declared ones, 79 events.** The fees taken were 85.140227240 higher in total than the event list declares. The user was paid that much less, so this did not change the shortage. The largest is event 5573: 41.574025137 more, on a transfer of 100.
- The Binance and Runes sides of 50 events were not read from their chains.

## Reconciliation: the shortage down to zero

| Item | Rows | ERG | Basis and source |
|---|--:|--:|---|
| **Shortage** (2,711,671.464742105 held, less 2,709,376.888502484 owed, less 2,387.530169215 in flight) | | **-92.953929594** | run file; ran again, same figure |
| ERG added to ERG payouts | 996 | +182.298800000 | Ran, `ledger.csv`: `out_user_extra` |
| ERG added to token payouts | 861 | +131.058300000 | Ran, `ledger.csv`: `out_user_extra` |
| ERG placed in fee and reward boxes | 6,082 | +17.471400000 | Ran, `ledger.csv`: `out_fee_box_min` |
| Network fees on payouts and rewards | 6,082 | +6.690200000 | Ran, `ledger.csv`: `out_miner` |
| Network fees on moves between own wallets | 25 | +0.027500000 | Ran, `ledger.csv` |
| Network fees on events closed with no payout | 5 | +0.008200000 | Ran, `ledger.csv` |
| Rounding left over from watcher boxes | n/a | -0.000168406 | Ran, `ledger.csv`: `out_watch` |
| Spends with no event | 2 | +3.501100000 | Ran, `ledger.csv` |
| Receipt 2024-09-09, lock, 200 ERG | 1 | -200.000000000 | Ran, `ledger.csv` |
| Receipt 2026-08-05, cold, 15 ERG | 1 | -15.000000000 | Ran, `ledger.csv` |
| Other receipts with no event | 40 | -12.559402000 | Ran, `ledger.csv` |
| Invalid events 5565 and 5968, kept | 2 | -20.004000000 | Ran, `event_tie.csv` |
| ERG arriving with token deposits | 895 | -0.538000000 | Ran, `ledger.csv` |
| **Residual** | | **0.000000000** | |

A plus line made the shortage. A minus line reduced it. If the 20.004 of the two invalid events is owed back, the shortage is 112.957929594. At this height the monitor showed 112.955929594, because it counts event 5968 at the listed 0.002 and not the 0.004 that arrived; what it shows since then is in the last paragraph. If the 15 of 2026-08-05 and the 0.002 of 2026-05-07, which also name a Cardano address to send to, are owed back too, it is 127.959929594.

## What one transfer costs the reserve

| Since | Change | Ran, first seen in |
|---|---|---|
| 2023-12-21 | A payout on Ergo adds 0.0003 to the user | event 1 |
| 2024-02-29 | A payout on Ergo adds 0.2003 to the user | event 829 |
| 2024-12-15 | Fee and reward boxes hold 0.0015 each. Before, 0.0003 | event 2899 |
| 2026-08-04 | Some FIRO and HNS transfers have five fee and reward boxes, not three | n/a |

Today a payout on Ergo usually costs the reserve 0.2059: 0.2003 to the user, three boxes of 0.0015, and 0.0011 in network fee. A transfer to another chain usually costs 0.0056: the three boxes and the network fee. Since 2026-08-04, 164 transfers of FIRO and HNS had two more boxes of 0.0015. They cost 0.2089 for a payout on Ergo and 0.0086 otherwise. The cost is paid for transfers of every asset, not only ERG. The ERG comes from the lock wallet.

1,564 payouts carried 0.2003 and 293 carried 0.0003.

## When the gap opened

A steady cost per payout, with a few single receipts against it. There is no single transaction that made the shortage.

| Point | Balance after it |
|---|--:|
| 2024-03-10, first time below zero | -0.191574810 |
| Before the receipt of 200 on 2024-09-09 | -73.138248399 |
| After it | 126.861751601 |
| 2025-06-25, below zero again | -0.108061714 |
| 2026-08-05, lowest point, before the receipt of 15 | -97.388632347 |
| 2026-12-24, the first accepted baseline | -92.292929623 |
| 2026-12-27, closing | -92.953929594 |

By month. *Costs* are the added ERG, the boxes and the network fees. *Other* is receipts, spends with no event, invalid events and ERG with token deposits. Transfers in flight at a month's end are left out of the balance. All Ran.

| Month | Payouts on Ergo | Other reward transactions | Costs | Other | Balance at end |
|---|--:|--:|--:|--:|--:|
| 2023-12 | 48 | 49 | -0.208397773 | 8.543200000 | 8.334802227 |
| 2024-01 | 164 | 313 | -1.003187582 | 0.037400000 | 7.369014645 |
| 2024-02 | 83 | 173 | -0.936892952 | 0.013100000 | 6.445221693 |
| 2024-03 | 106 | 171 | -21.785791519 | 1.010800000 | -14.329769826 |
| 2024-04 | 112 | 105 | -22.868692667 | -0.493600000 | -37.692062493 |
| 2024-05 | 38 | 58 | -7.803395909 | 0.005200000 | -45.490258402 |
| 2024-06 | 55 | 71 | -11.268495865 | 0.011400000 | -56.747354267 |
| 2024-07 | 38 | 61 | -7.810496713 | 0.007200000 | -64.550650980 |
| 2024-08 | 37 | 35 | -7.555097871 | 0.003200000 | -72.102548851 |
| 2024-09 | 26 | 58 | -5.376897884 | 200.007800000 | 122.528353265 |
| 2024-10 | 56 | 155 | -11.642094154 | 0.013502000 | 110.899761111 |
| 2024-11 | 110 | 381 | -23.020484656 | 0.029400000 | 87.908676455 |
| 2024-12 | 148 | 469 | -31.722979338 | 0.048000000 | 56.233697117 |
| 2025-01 | 66 | 340 | -15.498882953 | 0.024300000 | 40.759114164 |
| 2025-02 | 33 | 127 | -7.506993228 | 0.011600000 | 33.263720936 |
| 2025-03 | 50 | 99 | -10.850494949 | 0.008800000 | 22.422025987 |
| 2025-04 | 30 | 127 | -6.888195715 | 0.015400000 | 15.549230272 |
| 2025-05 | 36 | 119 | -8.078795167 | 0.009200000 | 7.479635105 |
| 2025-06 | 47 | 78 | -10.114096187 | 0.006400000 | -2.628061082 |
| 2025-07 | 44 | 123 | -9.749495464 | 0.014800000 | -12.362756546 |
| 2025-08 | 44 | 95 | -9.592695649 | 0.007200000 | -21.948252195 |
| 2025-09 | 39 | 94 | -8.556495820 | 0.010800000 | -30.493948015 |
| 2025-10 | 55 | 96 | -11.862096327 | 0.005600000 | -42.350444342 |
| 2025-11 | 73 | 63 | -15.383496369 | 0.018800000 | -57.715140711 |
| 2025-12 | 49 | 57 | -10.408298401 | 0.028700000 | -68.094739112 |
| 2026-01 | 18 | 37 | -3.913398628 | 0.028000000 | -71.980137740 |
| 2026-02 | 22 | 38 | -4.742598690 | 0.008000000 | -76.714736430 |
| 2026-03 | 16 | 37 | -3.501598836 | 0.014000000 | -80.202335266 |
| 2026-04 | 16 | 22 | -3.417599053 | 0.014000000 | -83.605934319 |
| 2026-05 | 13 | 30 | -2.844699424 | 0.018000000 | -86.432633743 |
| 2026-06 | 30 | 27 | -6.329299027 | 0.018000000 | -92.743932770 |
| 2026-07 | 19 | 17 | -3.996499640 | 0.004100000 | -96.736332410 |
| 2026-08 | 32 | 27 | -6.763999412 | 35.014000000 | -68.486331822 |
| 2026-09 | 21 | 121 | -5.187499347 | 0.014000000 | -73.659831169 |
| 2026-10 | 19 | 93 | -4.549899750 | 0.020000000 | -78.189730919 |
| 2026-11 | 26 | 146 | -6.245199245 | 0.024000000 | -84.410930164 |
| 2026-12 | 38 | 118 | -8.568999430 | 0.026000000 | -92.953929594 |

The 5 events closed with no payout are counted under "Other reward transactions". Moves between own wallets are not counted there, but their network fees are in *Costs*.

## Exceptions

### 1. ERG in with no event, 0.5 or more

"In events" says whether the address is a sender or recipient anywhere in the event list.

| Date (UTC) | Wallet | ERG | Sender | Transaction | What the data shows |
|---|---|--:|---|---|---|
| 2023-12-05 07:58:27 | lock | 3 | `9iD5jMoLjK9azTdigyT8z1QY6qHrA6gVrJamMF8MJ2qt45pJpDc` | `bab9ff392bbe94a06749d48f363cf8e36c6f0a067432ae148bbd91513fef519a` | Before the first event. Sent back three days later. In 10 events, all later. |
| 2023-12-11 13:14:47 | lock | 8 | same | `32c2fdf5a00ebbca32761b00849f3e947fe6583a1556edbae4332b3ef177db86` | Before the first event. No return seen. |
| 2023-12-20 20:33:57 | lock | 0.5 | `9f2PLKatMZRURa7ZAws8Aeifa42VjqMPthNhRU1VxyxnMsCy7iJ` | `07a1ef1b1305186207844a2bf1f6e01b914724fe463001c1531acc7ab6b94874` | Came with RSN tokens. In no event. |
| 2024-03-21 11:04:26 | cold | 1 | `9gC4Y9muW7d9F4arp5CR3vdkWxTmesF9xSeDBqXDHQ3sJxpiyEP` | `293f6c48082f883a6a567a781edd3d7de0af5c69b6d84ad4f465b06c36a4a66b` | Came with 5 RSN. In no event. |
| 2024-09-09 18:33:37 | lock | **200** | `9eYh7EPyDThRJFqMYuRT6rzzd4h7ptDZS3ZJhKNG2rmKreeVbG3` | `900fa3dc93f1421d784d303fa92ecf334fbb0cb0648ddd49ff00a051f7396f2c` | Carries no transfer request. In 20 events, among them the first three of the bridge. |
| 2026-08-05 19:51:55 | cold | **15** | `9f97edWFx1C6pbyETrigLBKQKDmWoEnvjm6RqMpqdweWeBaFbK2` | `8c07e1e5753263ec3d99bfa2dd053c2950aae5e3043cfcd2da2d11e2d01e832b` | Carries a transfer request to a Cardano address, in the form that deposits to the lock wallet have. It went to the cold wallet instead. No event, no payout and no return seen. The same address sent the 20 of invalid event 5565 two days later. |

The other 36 receipts add up to 0.059402000. The largest is 0.01. All but one came with tokens. The one without, 0.002 on 2026-05-07 (`eff4798ff56686ae5abda812ab0927ef0aa55036eb9c3c049e0bd70cded436a2`), names Cardano and a Cardano address but no fees, and has no event.

### 2. ERG out with no event

| Date (UTC) | Wallet | ERG | Recipient | Transaction | What the data shows |
|---|---|--:|---|---|---|
| 2023-12-08 16:14:39 | lock | 3 | `9iD5jMoLjK9azTdigyT8z1QY6qHrA6gVrJamMF8MJ2qt45pJpDc` | `e42399a007d6575261f71bf01b5bffdb644349b2268ccd62cdd8c5260acb21ee` | Returns the 3 of 2023-12-05, less 0.0011 network fee. |
| 2024-04-04 16:20:36 | cold | 0.5011 | `9hsK4t2B2Z7HjcyYE5k7T8nKopX4BNQDFs7JVdYXYGAz7E2VhDH` | `b478f636da8f9e62f708620e68096ba6f8b8260a397c190a068e94921e0fc0d4` | 0.5 and 5 RSN to the recipient, and 0.0011 network fee. The cold wallet had received 5 RSN on 2024-03-21, from another address. In no event. |

### 3. Events closed with no payout

Events 5452, 5453 and 5454 (0.002 each), 6162 and 6185 (0.0011 each). The event list marks them invalid or seized. Their closing transactions on Ergo cost only the network fee.

## How this was read

| What | Source | Basis |
|---|---|---|
| All 9,495 transactions of the two Ergo wallets, to height 1947429 | An indexed Ergo node | Ran |
| Closing balances | The same node at height 1947429; the public explorer in the run file at the closing height | Ran, Read |
| Balances at every height where a wallet moved | All 14,172 boxes the wallets ever held, from the node's box index, 17,654 comparisons with the ledger. 0 differences | Ran |
| Earlier balances and shortages | 19 saved runs of this monitor, 2026-12-24 to 2026-12-27, public explorer. All 19 match the ledger | Read |
| The 8 receipts and spends in exceptions 1 and 2 | Read again on the public explorer. 0 differences | Ran |
| Wrapped ERG on Cardano | Koios, every transaction of the three bridge wallets, to block 14384056. The ledger equals the balances. 5,490 replies were saved on 2026-12-24, the rest are new | Ran |
| Wrapped ERG on Ethereum | Routescan token transfers to block 26722588, balances from publicnode. The ledger equals the balances. Payouts were matched by the event id in the call data | Ran |
| Wrapped ERG on Binance and Bitcoin Runes | Closing supply from the run file, movements from the event list | Read |
| Events | Rosen event list, read 2026-12-27 15:28 UTC | Read |

Not checked:

- Binance and Bitcoin Runes transactions. Their closing supply ties to the events with a difference of 0. An unlisted issue and an equal unlisted return would not show.
- The whole Ergo ledger against a second provider. Balances and the 8 largest exceptions were checked that way.
- Who any sender or recipient is, and why they sent or got ERG.
- Why the added amount was raised from 0.0003 to 0.2003.

After the closing height, up to 1947429, the balance went to -93.171029582. That is the usual cost of one payout on Ergo and two transfers to other chains. The Binance part of that figure comes from event 6195, not from its chain. With the two invalid events owed, the monitor then shows 113.173029582.
