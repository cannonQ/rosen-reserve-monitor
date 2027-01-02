"""Payout tie-out: every spend from a bridge-held wallet must be the payout of exactly one event.

    python3 -m checks.payouts --days 30 [--chain NAME]

Read-only, public data, stdlib only. Exit 0 = clean and every chain read; 2 = at least one alarm; 3 = no alarm, but
a wallet's history could not be read, or a chain could not be checked (NOT COVERED is never clean). A wrong command line
also exits 2, with a usage message and no report. Writes state/payout-replay-<UTC time>.json.

Read: every wallet of wallets.json with role lock or cold, or with bridge_held true (the retired Cardano wallet). Only lock
and cold wallets count as inside the reserve, so a move into a retired wallet, or its change back to itself, is an alarm.

What is due (read from guard-service b1f5ab6, eventOrder.ts:150-198, and compared with the payouts on chain):

    due = amount - bridgeFee - networkFee, in the event's asset, plus the chain's minimum in the native coin (MINIMUM)

Event amounts are in the asset's smallest decimal count over all chains; times 10^(decimals here - that) gives chain
units. The guards take max(declared fee, configured fee). The fee configuration is not public here, so the fees really
taken are read from the event's Ergo reward transaction. A payout below `due` is accepted only when those fees explain
it to the unit; one above `due` is always OVERPAID, and so are fees above the whole event amount. A fee above the declared
one is not an alarm: FEES ABOVE DECLARED lists it, and it does not change the exit code.

A spend goes to the first class that fits. Every matched spend names its rule.

  failed     an EVM transaction that reverted. Nothing moved. Listed.
  forged     (EVM) a transaction the wallet did not send, showing no mapped token of ours and no native coin (a contract
             wallet pays native coin in a transaction somebody else sent). Listed, never matched.
  matched    the payout of one event, by
               txid       its id is the event's paymentTxId;
               call-data  (EVM) the wallet sent it and its call data ends with the event id. Tried before txid,
                          because there paymentTxId is often not a transaction id at all;
               amount     WEAK: no id ties them. It pays the event's recipient in the event's asset, within the
                          event's range, and nothing else is known to have paid that event. Only for an event with
                          no recorded payment, or a COMPLETED one whose recorded id is not in a history that reaches
                          back before the event. AMBIGUOUS PAYMENT is raised as well when a paid event fits too (it
                          may be that one's second payment; see Held), and for every weak match to a COMPLETED event.
  no-value   (EVM) call data is exactly one event id and nothing was moved.
  reward     (Ergo) its id is the spendTxId of an event paid on another chain. Outputs may go only to the watcher
             permit contract of the source chain, the fee wallets, the known fee receivers, the miner fee, and back.
  trigger    (Ergo) its id is an event's triggerTxId, under the same output rule.
  internal   every output goes to a lock or cold wallet of the same chain.
  alarm      everything else.

Duplicate rule. An event is "paid" once some spend matched it by any rule, or once it records a payment. DUPLICATE
PAYOUT is raised for
  (a) each further spend that names the same event by txid or call-data AND moves the due asset to its recipient; the
      recorded transaction counts as the payment, otherwise the earliest one. If the event is COMPLETED, records
      another payment and is older than the history read, none of them is the payment and each is raised;
  (b) each spend no id ties to an event, that pays the recipient of an already-paid event in range. If its call data
      names an event that is not in the list, it is an UNMATCHED SPEND that says which paid event the amount fits.
So it does not need paymentTxId to be a real id: two transactions with one event id, or two unlabelled payments of one
event, are caught without it. A transaction that names an event but moves nothing to the recipient (event 2768: a
transfer between two bridge wallets and an empty one) is not a second payment.
Range: from due less a tenth of the fees, up to amount - bridgeFee (or due, if higher), or exactly what the first
payment paid. A payment to a paid recipient outside the range is still an alarm (UNMATCHED SPEND).
Among several events that fit, an unpaid one is preferred, then the closest amount, then the latest event.

Held. Rosen's list can name a payout many minutes after it is on chain. So a weak match to an event that still waits (not
COMPLETED, no payment recorded) raises no AMBIGUOUS PAYMENT while it is less than HOLD_H hours old, if the only doubt is that
paid events fit too. Call data that names an event that is not in the list is another doubt. The row has a note that says so,
and the payout counts as any other weak match. If the list does not name it by then, the alarm is raised.
The age is counted to the time of the reading, never to the clock: the end of the last read of the event list. That holds with
--reuse too, however old the wallet histories are, because the list is read again in every run. If that time is not known, or the
payout is more than AHEAD seconds newer than it, the alarm is raised at once. A payout that is not yet in a block has no age and
has not left the wallet: it has the note until it is in one. The price: a real second payment to a recipient who also waits for
the same amount alarms only after HOLD_H hours. Any other alarm about the payout is raised at once, and so is DUPLICATE PAYOUT.

Alarms: DUPLICATE PAYOUT, AMBIGUOUS PAYMENT, UNMATCHED SPEND, OVERPAID, UNDERPAID (reward transaction read, fees do not
explain it), WRONG RECIPIENT, EXTRA OUTPUT, EVENT NOT PAYABLE, NON-RESERVE WALLET (goes to a fee, retired or deployer
wallet), FEE TOO HIGH (miner fee above FEE_LIMIT, on any class), NOT CHECKED (asset or amounts unknown, or a COMPLETED event
was paid less than due and its reward transaction was not read), NO PAYOUT FOUND (event COMPLETED, no spend pays it).
NO PAYOUT FOUND looks at every event created since the start of the history read, CONTEXT_DAYS before the cut-off, because
the API does not date completion and an event can complete days after its creation. It is not raised for a chain whose lock
wallet was not read, nor, with --reuse, for events newer than the oldest wallet history used; the report says so.

Limits. Trusts the Rosen API for what each event is owed (it is not compared with the user's deposit). The eRSN part of
a reward and the ERG in permit boxes are not checked against a formula. Unconfirmed spends are only seen where the
reader shows them; rune amounts of an unconfirmed transaction are unknown and are not checked.
Reward lag: an Ergo reward the API does not list yet as an event's spendTxId is an UNMATCHED SPEND; how long that lasts is not known.
Reorgs: there is no depth check; a payout in the newest block counts as paid.
"""
import argparse
import collections
import datetime
import json
import os
import pathlib
import sys
import time

import readers
from checks import events as event_list
from readers import _http
from readers._evm import History

ROOT = pathlib.Path(__file__).resolve().parent.parent
ORDER = ("cardano", "firo", "ergo", "bitcoin", "ethereum", "handshake", "doge", "bitcoin-runes", "binance")
NATIVE = {"ergo": "erg", "cardano": "ada", "bitcoin": "btc", "bitcoin-runes": "btc", "ethereum": "eth",
          "binance": "bnb", "doge": "doge", "firo": "firo", "handshake": "hns"}
NATIVE_DECIMALS = {"ergo": 9, "cardano": 6, "bitcoin": 8, "bitcoin-runes": 8, "ethereum": 18, "binance": 18,
                   "doge": 8, "firo": 8, "handshake": 6}
# Native coin sent on top of every payout. From guard code or its default config, except ergo: 200,300,000 is what
# production pays (the default config gives 300,000).
MINIMUM = {"ergo": 200_300_000, "cardano": 3_000_000, "bitcoin": 546, "bitcoin-runes": 330, "ethereum": 0,
           "binance": 0, "doge": 1_000_000, "firo": 500_000, "handshake": 1_000}
EVM = ("ethereum", "binance")
RESERVE = ("lock", "cold")
# ERG every fee box of a reward transaction holds on top of its fee: the default config's 300,000 was seen in 2024,
# 1,500,000 is what production uses now
ERGO_FEE_BOX = (300_000, 1_500_000)
# Two of the fee wallets have a fixed part in a reward transaction (eventOrder.ts:369-394)
EMISSION_WALLET = ("HNJiaJVyw1z7GmWFmy7YmwutB3rDGSMsGc81obWpaStTYhmvW6rKkQfJg8MZxbVqnv5Y63z4Au3FNEeB69jpz4rqa8PyAVmjcPdD3tHWeP"
                   "SYTfzWNgXAoyxAMdZ8ETcPiATVNMKCZK75r8jusU7sr4q7zCCt9L9hrfddaR1HcA7NdGsTPFdNQ68wEF2nuHQPpkAbvMg5WYNYXSD9VZwKLa"
                   "9KnqtnoS1JqMwXJj3PdTzbncA7TGEXw1Z2k3SdMXyE3S4yDJcn49yt18r1eB51JGjMznbY3vSPsuKw5tQMvnCjssGLzjLgs54ZMqv1Hm84Tp"
                   "iPVfmjyCcuxoNeckufito7Ks46EmigKhteMXYHUWNBGoCHLh3x3wuJ7QnnspX9HqEub6t9J1pP7HQfDg8Wgioais1pCMVVSRmbq7hRjXhgHE"
                   "kLeiixxh3XSb8hXkwbdi5JyDDVJ94jXLdRpZfG4rWjrwm5PLCF9sCENPxFrMEqWmQoj3MpMUzkZDEqjrvTgWyshbgwbqPCA")
MINER_FEE = ("2iHkR7CWvD1R4j1yZg5bkeDRQavjAaVPeTDFGGLZduHyfWMuYpmhHocX8GJoaieTx78FntzJbCBVL6rf96ocJoZdmWBL2fci7NqWgAirppPQ"
             "mZ7fN9V6z13Ay6brPriBKYqLp1bT2Fk4FkFLCfdPpe")
NETWORK_WALLET = "9hp3fH6LkT5tkKqrYUXX4J2D1TEYcBht62RhU6EXnSXCdrBH5jQ"
# RSN was paid in older assets that release 7.2.0 no longer maps: 172 payouts on Cardano (2023-12 to 2026-05) and
# 4 on Ethereum (2024-11 to 2025-01)
LEGACY = {("cardano", "4191c1e574abf439c79d86648e4199e44c82dead7db49a13c5303fc1.52534e"):
          "04b95368393c821f180deee8229fbd941baaf9bd748ebcdbf7adbb14.727352534e",
          ("ethereum", "0xeafe171bffb77547c05952c5b9bf314268328fda"): "0xd207d3228ad136d56523ffbf04ee27062da82884"}
# Plain key addresses that reward transactions pay right after the bridge-fee wallet, where eventOrder.ts puts the
# per-chain fee distribution. Observed only; who controls them is not proven. Keyed by the event's source chain.
_SHARED = "9gW1Pqk3B3YsiBo38peWLfYaRuCzWyphD7C2FydRVZBj6vQBx49"
RECEIVERS = {"firo": {"9hGN3Tgxtq7eHmyg77GAGoQqGBdLgZHXCkxaBamsjQBqkfTG4JH", _SHARED},
             "handshake": {"9fEXn4kGujJwqt3R2ZzPkv2SQ15tind34iHbEQuMA7dAnKUfZq1", _SHARED}}
# Held _SHARED's place for firo in rewards of 2026-09 and 2026-10. Not accepted after 2026-11-22, from when every
# reward has been read and none pays it.
FORMER = {("firo", "9ftbNfjPDa7hVsrkb4r15PG84aFaTGYQDYR9bNkW4iYmiahBwzX"): 1795305600}
# FEE TOO HIGH above these, in the native coin's smallest unit: 20 times the highest fee among the chain's spends in the
# 30-day run of 2026-12-24 (state/payout-replay-20261224T184350Z.json).
# Doge had no spend in it: its highest fee comes from the whole-history replay of the same day. Binance has
# none set: the guard code only bounds a fee relative to the network's own (evmChain.ts verifyTransactionFee); a chain without
# a limit is reported.
FEE_LIMIT = {"cardano": 20 * 400_000, "firo": 20 * 23_705, "ergo": 20 * 1_100_000, "bitcoin": 20 * 381,
             "ethereum": 20 * 90_563_737_788_608, "handshake": 20 * 14_011, "bitcoin-runes": 20 * 36, "doge": 20 * 11_015_211,
             "binance": None}
PAYABLE = (event_list.FINISHED, *event_list.IN_FLIGHT)
CONTEXT_DAYS = 7  # history read before the cut-off, so that a first payment just before it is known
# How many hours a payout that fits a waiting event, and paid ones too, has a note and no alarm. A chosen figure, not measured: how
# long Rosen's list can take to name a payout has not been measured here.
HOLD_H = 3
AHEAD = 7200  # seconds a block may be ahead of the time of the reading. Bitcoin allows two hours


class Unknown(Exception):
    """The event's asset on the target chain, or its amounts, cannot be told."""


def utc(t):
    return "unconfirmed" if t is None else time.strftime("%Y-%m-%d %H:%M:%S", time.gmtime(t))


def show(units, decimals):
    sign, units = "-" if units < 0 else "", abs(units)
    whole, part = divmod(units, 10 ** decimals)
    return f"{sign}{whole:,}" + (f".{part:0{decimals}d}" if decimals else "")


def norm(a):
    return a.lower() if isinstance(a, str) and a.startswith("0x") else a


class Book:
    """Wallets, token map and Ergo contract addresses."""

    def __init__(self, wallets=None, tokens=None, contracts=None):
        ref = ROOT / "reference"
        wallets = wallets or json.loads((ROOT / "wallets.json").read_text())["wallets"]
        tokens = tokens or json.loads((ref / "tokensMap-public-launch-7.2.0.json").read_text())["tokens"]
        contracts = contracts or json.loads((ref / "contracts-public-launch-7.2.0.json").read_text())
        self.role = {(w["chain"], norm(w["address"])): w["role"] for w in wallets}
        self.wallets = [(w["chain"], w["role"], w["address"]) for w in wallets if w["role"] in RESERVE or w.get("bridge_held")]
        self.sets = {(c, norm(x["tokenId"])): t for t in tokens for c, x in t.items()}
        self.permit = {c: v["addresses"]["WatcherPermit"] for c, v in contracts.items()
                       if isinstance(v, dict) and "addresses" in v}
        self.rwt = {c: v["tokens"]["RWTId"] for c, v in contracts.items() if isinstance(v, dict) and "addresses" in v}
        self.emission = {contracts["tokens"]["ERSN"], contracts["tokens"]["RSN"]}

    def reserve(self, chain, address):
        return self.role.get((chain, norm(address))) in RESERVE

    def asset(self, e, chain):
        """(token id or None for the native coin, name, decimals, chain units per event unit) on `chain`."""
        for t in (e.get("lockToken"), e.get("originalToken")):
            entry = t and self.sets.get((t["chain"], norm(t["id"])))
            if entry and chain in entry:
                x = entry[chain]
                scale = 10 ** (x["decimals"] - min(y["decimals"] for y in entry.values()))
                return (None if x["type"] == "native" else norm(x["tokenId"])), x["name"], x["decimals"], scale
        raise Unknown(f"event {e['id']}: no token-map entry for its asset on {chain}")


def declared(e):
    """Amount and declared fees of an event, in event units."""
    try:
        amount, bridge, network = (int(e[k]) for k in ("amount", "bridgeFee", "networkFee"))
    except (TypeError, ValueError, KeyError) as x:
        raise Unknown(f"event {e.get('id')}: malformed, {type(x).__name__}: {x}") from x
    return {"event_amount": amount, "fees_declared": {"bridge": bridge, "network": network}}


class Due:
    """What the event is owed on its target chain, in chain units."""

    def __init__(self, e, book):
        try:
            self.chain = e["toChain"]
            self.token, self.name, self.decimals, self.scale = book.asset(e, self.chain)
        except (TypeError, ValueError, KeyError) as x:
            raise Unknown(f"event {e.get('id')}: malformed, {type(x).__name__}: {x}") from x
        self.declared = declared(e)
        amount, (bridge, network) = self.declared["event_amount"], self.declared["fees_declared"].values()
        self.minimum = MINIMUM[self.chain]
        extra = self.minimum if self.token is None else 0
        self.main = (amount - bridge - network) * self.scale + extra
        self.low = self.main - (bridge + network) * self.scale // 10 - extra
        self.high = max((amount - bridge) * self.scale, self.main)
        self.amount, self.extra = amount * self.scale, extra

    def text(self, units):
        return f"{show(units, self.decimals)} {self.name}"

    def paid(self, out):
        """Due-asset units in one output, None if its token content is unknown."""
        if self.token is None:
            return out["amount"]
        if out["tokens"] is None:
            return None
        ids = {self.token, LEGACY.get((self.chain, self.token), self.token)}
        return sum(t["amount"] for t in out["tokens"] if norm(t["token"]) in ids)


def is_miner_fee(chain, address):
    return chain == "ergo" and address == MINER_FEE


def carries(out):
    return out["amount"] > 0 or out["tokens"] is None or any(t["amount"] for t in out["tokens"])


def leaving(chain, tx, book):
    """Outputs that hold value and go neither back to a reserve wallet nor to the Ergo miner fee."""
    return [o for o in tx["outputs"] if carries(o) and not book.reserve(chain, o["address"])
            and not is_miner_fee(chain, o["address"])]


def pays(e, tx, book):
    """Due-asset units the transaction sends to the event's recipient (None = unknown)."""
    due = Due(e, book)
    parts = [due.paid(o) for o in tx["outputs"] if norm(o["address"]) == norm(e["toAddress"])]
    return None if None in parts else sum(parts)


def describe(chain, outs):
    def one(o):
        what = [f"{show(o['amount'], NATIVE_DECIMALS[chain])} {NATIVE[chain]}"] if o["amount"] else []
        what += ["token content unknown"] if o["tokens"] is None else [f"{t['amount']} units of {t['token']}" for t in o["tokens"]]
        return f"{' + '.join(what)} to {o['address'] or 'no address'}"
    return "; ".join(one(o) for o in outs[:4]) + (f"; and {len(outs) - 4} more" if len(outs) > 4 else "")


# ------------------------------------------------------------------ Ergo reward outputs

def reward_parts(e, tx, book):
    """({"bridge": fee taken, "network": fee taken} in event units, outputs that do not belong)."""
    token, _, _, scale = book.asset(e, "ergo")
    fee_wallets = [a for (c, a), r in book.role.items() if c == "ergo" and r == "fee"]
    permit, source = book.permit.get(e["fromChain"]), e["fromChain"]
    allowed = {book.rwt.get(source)} | book.emission | ({token} if token else set())
    receivers = RECEIVERS.get(source, set()) | {a for (c, a), end in FORMER.items() if c == source and (tx["time"] or end) < end}
    bridge = network = 0
    strange = []
    # the emission box holds RSN or eRSN and the box minimum only, so it shows the minimum used
    box = next((o["amount"] for o in tx["outputs"] if o["address"] == EMISSION_WALLET), ERGO_FEE_BOX[-1])
    if box not in ERGO_FEE_BOX:
        box = ERGO_FEE_BOX[-1]
    for o in leaving("ergo", tx, book):
        a = o["address"]
        if e["toChain"] == "ergo" and a == e["toAddress"] and a not in receivers and a not in fee_wallets:
            continue  # the user; every output to that address is counted by the amount check
        if a != permit and a not in fee_wallets and a not in receivers:
            strange.append(o)
            continue
        held = sum(t["amount"] for t in o["tokens"] if t["token"] == token)
        fee_box_ok = a == permit or o["amount"] == box or (token is None and a != EMISSION_WALLET and o["amount"] >= box)
        may_hold = book.emission if a == EMISSION_WALLET else allowed
        if any(t["token"] not in may_hold for t in o["tokens"]) or not fee_box_ok:
            strange.append(o)
        if a == EMISSION_WALLET or (a == permit and (token is None or token in book.emission)):
            continue  # RSN/eRSN shares are not part of the fee taken from the transfer
        part = held if token else o["amount"] - box
        if a == NETWORK_WALLET:
            network += part
        else:
            bridge += part
    return {"bridge": bridge // scale, "network": network // scale}, strange


# ------------------------------------------------------------------ one payout against its event

def assess(e, tx, book, reward=None):
    """Compare a matched payout with its event -> (figures, [(alarm, text)], [note])."""
    chain, alarms, notes = e["toChain"], [], []
    status = e["status"] if isinstance(e["status"], str) else (e["status"] or {}).get("status", "?")
    if event_list.own_status(e) or status not in PAYABLE:
        alarms.append(("EVENT NOT PAYABLE", f"the event's status is {status!r}"))
    try:
        due = Due(e, book)
    except Unknown as x:
        return {}, alarms + [("NOT CHECKED", f"{x}; outputs: {describe(chain, leaving(chain, tx, book))}")], notes
    mine = [o for o in tx["outputs"] if norm(o["address"]) == norm(e["toAddress"])]
    other = [o for o in leaving(chain, tx, book) if o not in mine]
    if chain == "ergo":
        applied, other = reward_parts(e, tx, book)
    else:
        applied = reward and reward_parts(e, reward, book)[0]
    paid = pays(e, tx, book)
    native = sum(o["amount"] for o in mine)
    fig = {"asset": due.name, "token": due.token, "decimals": due.decimals, "due": due.main, "paid": paid,
           "native_due": due.minimum if due.token else None, "native_paid": native if due.token else None,
           "fees_taken": applied, **due.declared}
    if paid is None:
        fig["fit"] = "not checked"
        notes.append("rune amounts of an unconfirmed transaction are not known; amount not checked")
        return fig, alarms, notes
    if not paid:
        alarms.append(("WRONG RECIPIENT", f"nothing of the {due.text(due.main)} due reached {e['toAddress']}; "
                       f"it paid {describe(chain, other) or 'nobody outside the bridge'}"))
        return fig, alarms, notes
    if other:
        alarms.append(("EXTRA OUTPUT", f"besides the recipient it pays {describe(chain, other)}"))
    ids = {due.token, LEGACY.get((chain, due.token))}
    stray = [t for o in mine for t in o["tokens"] or [] if norm(t["token"]) not in ids]
    if stray:
        alarms.append(("OVERPAID", f"the recipient also got {stray}, which the event does not name"))
    if due.token and native > due.minimum:
        alarms.append(("OVERPAID", f"the recipient got {show(native, NATIVE_DECIMALS[chain])} {NATIVE[chain]} with the "
                       f"tokens, {show(due.minimum, NATIVE_DECIMALS[chain])} due"))
    gap = paid - due.main
    fig["difference"] = gap
    taken = None if applied is None else applied["bridge"] + applied["network"]  # None: no reward transaction read
    exact = bool(taken) and paid == due.amount - taken * due.scale + due.extra
    if gap > 0:
        alarms.append(("OVERPAID", f"paid {due.text(paid)}, due {due.text(due.main)}, {due.text(gap)} too much"))
    if taken and paid - due.extra + taken * due.scale > due.amount and gap <= 0:
        alarms.append(("OVERPAID", f"payout {due.text(paid)} plus the fees taken on Ergo {due.text(taken * due.scale)} "
                       f"exceed the event amount {due.text(due.amount)}"))
    if gap == 0:
        fig["fit"] = "exact"
    elif exact:
        fig["fit"] = "exact with the fees taken"
        notes.append(f"{due.text(-gap)} less than the declared fees give; the Ergo transaction took bridge fee "
                     f"{applied['bridge']} and network fee {applied['network']} (declared {e['bridgeFee']} and {e['networkFee']})")
    else:
        fig["fit"] = "no"
        if gap < 0 and taken is not None:
            alarms.append(("UNDERPAID", f"paid {due.text(paid)}, due {due.text(due.main)}; the fees taken on Ergo "
                           f"(bridge {applied['bridge']}, network {applied['network']}) do not explain it"))
        elif gap < 0:
            short = f"paid {due.text(-gap)} less than due; no reward transaction read, so not explained"
            if status == "COMPLETED":
                alarms.append(("NOT CHECKED", short))
            else:
                notes.append(short)
    return fig, alarms, notes


# ------------------------------------------------------------------ the classifier

def merge(spends):
    """One row per transaction; a transaction spending from two wallets shows up in both histories."""
    out = {}
    for s in spends:
        if s["txid"] in out:
            a, b = out[s["txid"]], s
            if b.get("sent_by_addr") and not a["sent_by_addr"]:
                a, b = b, a  # EVM: the sender's row has the call data and the fee
            out[s["txid"]] = dict(a, inputs=a["inputs"] + b["inputs"])
            if "sent_by_addr" in a:  # EVM: each history lists only what left its own wallet
                out[s["txid"]]["outputs"] = a["outputs"] + b["outputs"]
        else:
            out[s["txid"]] = dict(s)
    return sorted(out.values(), key=lambda s: (s["time"] is None, s["time"] or 0, s["txid"]))


def classify(chain, spends, events, book, since=0, history_from=0, rewards=None, complete=True, read_to=None, as_of=None):
    """spends: reader rows back to `history_from`. Rows before `since` give context only and are not reported.
    rewards: callable(event, ask) -> its Ergo reward transaction or None; `ask` allows a request.
    complete: False if the lock wallet was not read; read_to: time the wallets were read, if not now. Both limit
    NO PAYOUT FOUND. as_of: the time of the reading, to which the age of a payout is counted (see Held); None: not known, nothing
    in a block is held. Returns {"rows": [...], "alarms": [...]}."""
    txs = merge(spends)
    mine = [e for e in events if e["toChain"] == chain]
    by_pay = {e["paymentTxId"]: e for e in mine if e.get("paymentTxId")}
    by_id = {e["eventId"].lower(): e for e in mine}
    by_spend = {e["spendTxId"]: e for e in events if e.get("spendTxId") and e["toChain"] != "ergo"}
    by_trigger = {e["triggerTxId"]: e for e in events if e.get("triggerTxId")}
    by_to = collections.defaultdict(list)
    for e in mine:
        by_to[norm(e["toAddress"])].append(e)
    rows, alarms = {}, []
    payer, pending = {}, []  # payer: event id -> the row that pays it

    def row(tx, cls, rule=None, e=None, **more):
        r = {"chain": chain, "txid": tx["txid"], "time": utc(tx["time"]), "class": cls, "rule": rule,
             "weak": rule == "amount", "miner_fee": tx["fee"], "event": e and {"id": e["id"], "eventId": e["eventId"]}, "notes": [], "alarms": []}
        r.update(more)
        rows[tx["txid"]] = r
        return r

    def alarm(tx, r, kind, text, e=None):
        r["alarms"].append(kind)
        who = f" event {e['id']} ({e['eventId']})" if e else ""
        if tx["time"] is None or tx["time"] >= since:
            alarms.append({"kind": kind, "chain": chain, "time": utc(tx["time"]), "txid": tx["txid"],
                           "event": e and e["id"], "line": f"{kind} {chain} {utc(tx['time'])} {tx['txid']}{who}: {text}"})

    def settle(tx, rule, e):
        """Book `tx` as the payment of `e` and check it."""
        r = row(tx, "matched", rule, e)
        payer[e["id"]] = r
        fig, found, notes = assess(e, tx, book)
        # a reward already read is always tied to the payout; one is requested only to explain a shortfall
        reward = rewards(e, fig.get("difference", 0) < 0) if rewards and chain != "ergo" else None
        if reward:
            fig, found, notes = assess(e, tx, book, reward)
        r.update(fig)
        r["notes"] += notes
        for kind, text in found:
            alarm(tx, r, kind, text, e)
        return r

    def label(tx):
        """The id a wallet put at the end of its call data when no listed event has it, else ""."""
        data = (tx.get("input") or "").lower() if tx.get("sent_by_addr") else ""
        return data[-64:] if len(data) in (66, 202) and data[-64:] not in by_id else ""

    def already(e, tx=None):
        first = payer.get(e["id"])
        if not first:
            return f"the event records payment {e['paymentTxId']}, which is not in the history read"
        if first["txid"] != e.get("paymentTxId"):
            return f"the event's payment is {first['txid']} at {first['time']}"
        own = "" if tx is None else "; this one is not recorded" + (" and came first" if utc(tx["time"]) < first["time"] else "")
        return f"the event's recorded payment is {first['txid']} at {first['time']}{own}"

    def duplicate(tx, e, amount, also=()):
        due, others = Due(e, book), f"; the amount also fits paid events {', '.join(map(str, also))}" if also else ""
        if label(tx):
            r = row(tx, "alarm", asset=due.name, paid=amount)
            alarm(tx, r, "UNMATCHED SPEND", f"names event {label(tx)}, not in the list of events to {chain}; the amount also fits paid "
                  f"event {e['id']} ({e['eventId']}): paid {due.text(amount)} to {e['toAddress']}; {already(e)}{others}")
            return
        r = row(tx, "alarm", None, e, asset=due.name, paid=amount, due=0)
        why = already(e, tx)
        again = "" if why.endswith("came first") else " again"
        alarm(tx, r, "DUPLICATE PAYOUT", f"paid {due.text(amount)} to {e['toAddress']}{again}; {why}{others}", e)

    # 1. transactions an id ties to an event
    named = collections.defaultdict(list)
    for tx in txs:
        if tx["failed"]:
            row(tx, "failed")
            continue
        if chain in EVM and not tx.get("sent_by_addr", True):
            real = [o for o in tx["outputs"] if o["amount"] or any((chain, norm(t["token"])) in book.sets and t["amount"] for t in o["tokens"] or [])]
            if not real:
                row(tx, "forged")["notes"].append("not sent by the wallet and moves no mapped token; ignored")
                continue
        data = (tx.get("input") or "").lower() if tx.get("sent_by_addr") else ""
        e, rule = by_id.get(data[-64:]) if len(data) >= 66 else None, "call-data"
        if e is None:
            e, rule = by_pay.get(tx["txid"]), "txid"
        if e is None:
            pending.append(tx)
        elif not tx["outputs"] and data == "0x" + e["eventId"].lower():
            row(tx, "no-value", rule, e)["notes"].append("names the event and moves nothing")
        elif rule == "call-data" and tx["outputs"] and not leaving(chain, tx, book):
            row(tx, "internal", None, e)["notes"].append("names the event and moves value between bridge wallets")
        else:
            named[e["id"]].append((tx, rule, e))
    for group in named.values():
        def reaches(tx, e):
            try:
                return pays(e, tx, book) != 0
            except Unknown:
                return True
        paying = [g for g in group if reaches(g[0], g[2])]
        e = group[0][2]
        first = next((g for g in paying if g[0]["txid"] == e.get("paymentTxId")), None)
        # an event older than the history that records another payment was paid before: nothing here is its payout
        if first is None and paying and not (e.get("paymentTxId") and e["status"] == "COMPLETED" and e["timestamp"] < history_from):
            first = paying[0]
        if first:
            settle(*first)
        for g in group:
            if g is first:
                continue
            if g in paying:
                try:
                    duplicate(g[0], g[2], pays(g[2], g[0], book) or 0)
                except Unknown as x:
                    alarm(g[0], row(g[0], "alarm", None, g[2]), "DUPLICATE PAYOUT", f"{already(g[2])}; {x}", g[2])
            else:
                r = row(g[0], "alarm", None, g[2])
                for kind, text in assess(g[2], g[0], book)[1]:
                    alarm(g[0], r, kind, text, g[2])

    # 2. Ergo bookkeeping and moves inside the bridge
    rest = []
    for tx in pending:
        e = (by_spend.get(tx["txid"]) or by_trigger.get(tx["txid"])) if chain == "ergo" else None
        if e:
            r = row(tx, "reward" if by_spend.get(tx["txid"]) else "trigger", "txid", e, to=e["toChain"])
            try:
                r.update(declared(e))
                fees, strange = reward_parts(e, tx, book)
            except Unknown as x:
                alarm(tx, r, "NOT CHECKED", str(x), e)
                continue
            r["fees_taken"] = fees
            if strange:
                alarm(tx, r, "EXTRA OUTPUT", f"a {r['class']} transaction also pays {describe(chain, strange)}", e)
            taken = fees["bridge"] + fees["network"]
            if taken > int(e["amount"]):
                alarm(tx, r, "OVERPAID", f"a {r['class']} transaction hands out bridge fee {fees['bridge']} and network fee "
                      f"{fees['network']}, more than the whole event amount {e['amount']}", e)
            more = taken - int(e["bridgeFee"]) - int(e["networkFee"])
            if not fees["bridge"] and not fees["network"]:
                r["notes"].append("hands out no fee")
            elif more:
                r["notes"].append(f"takes bridge fee {fees['bridge']} and network fee {fees['network']}, declared "
                                  f"{e['bridgeFee']} and {e['networkFee']}")
        elif tx["outputs"] and not leaving(chain, tx, book):
            row(tx, "internal")
        else:
            rest.append(tx)

    # 3. no id: recipient and amount
    def fits(tx, e):
        """Distance from what is due, or None. Unknown rune amounts only fit an event nobody has paid."""
        if tx["time"] is not None and e["timestamp"] > tx["time"]:
            return None
        try:
            due, amount = Due(e, book), pays(e, tx, book)
        except Unknown:
            return None
        if amount is None:
            return 0 if open_(e) else None
        first = payer.get(e["id"])
        if amount and (due.low <= amount <= due.high or (first and first.get("paid") == amount)):
            return abs(amount - due.main)
        return None

    def open_(e):
        """Nothing is known to have paid this event."""
        if e["id"] in payer or e["status"] not in PAYABLE:
            return False
        return not e.get("paymentTxId") or (e["status"] == "COMPLETED" and e["timestamp"] >= history_from)

    def best(tx, wanted):
        to = {norm(o["address"]) for o in leaving(chain, tx, book)}
        found = [(d, -e["timestamp"], e["id"], e) for a in to for e in by_to.get(a, ()) if wanted(e)
                 for d in [fits(tx, e)] if d is not None]
        return [f[3] for f in sorted(found, key=lambda f: f[:3])]

    def held(tx, e, rivals):
        """The note in place of AMBIGUOUS PAYMENT for a payout of `e` that fits paid events too, or None if the alarm is raised."""
        if event_list.finished(e) or not rivals or label(tx):  # open_() has seen to it that no payment is recorded and that it can be paid
            return None
        if tx["time"] is None:
            until = "It is not yet in a block, so there is no alarm."
        elif type(as_of) in (int, float) and -AHEAD <= as_of - tx["time"] < HOLD_H * 3600:
            until = f"No alarm before it is {HOLD_H} hours old."
        else:
            return None
        ids, more = " and ".join(str(x["id"]) for x in rivals[:5]), len(rivals) > 1
        return (f"Transaction {tx['txid']} on {chain} fits transfer {e['id']}, which waits to be paid, and also transfer{'s' * more} {ids}, for which "
                f"{'payouts are' if more else 'a payout is'} already known. Rosen's list does not name it yet. {until}")

    for tx in rest:
        found = best(tx, open_)
        if found:
            e = found[0]
            rivals = [x for x in best(tx, lambda x: x["id"] in payer or x.get("paymentTxId")) if x["id"] != e["id"]]
            r = settle(tx, "amount", e)
            doubts = [f"it also fits event {x['id']} ({x['eventId']}), which is paid, and may be its second payment: {already(x)}" for x in rivals[:5]]
            if e["status"] == "COMPLETED":
                doubts.append(f"event {e['id']} is COMPLETED and records " + (f"payment {e['paymentTxId']}, which is not in the history read"
                                                                              if e.get("paymentTxId") else "no payment"))
            if note := held(tx, e, rivals):
                r["held"] = note
                r["notes"].append(note)
            elif doubts:
                alarm(tx, r, "AMBIGUOUS PAYMENT", f"booked as this event's payout by recipient and amount only; {'; '.join(doubts)}", e)
            r["notes"].append("WEAK match: recipient and amount only")
            if found[0].get("paymentTxId"):
                r["notes"].append(f"the recorded payment {found[0]['paymentTxId']} is not in the wallet's history")
            continue
        found = best(tx, lambda e: e["id"] in payer or e.get("paymentTxId"))
        if found:
            duplicate(tx, found[0], pays(found[0], tx, book), [e["id"] for e in found[1:6]])
            continue
        outs = leaving(chain, tx, book)
        r = row(tx, "alarm")
        roles = {book.role.get((chain, norm(o["address"]))) for o in outs}
        if outs and None not in roles:
            alarm(tx, r, "NON-RESERVE WALLET", f"moves funds out of the reserve to a {' and '.join(sorted(roles))} wallet: {describe(chain, outs)}")
            continue
        known = [str(e["id"]) for o in outs for e in by_to.get(norm(o["address"]), ())]
        what = describe(chain, outs) or f"nothing moved, call data {str(tx.get('input'))[:74]}"
        hint = f" (events to this address: {', '.join(known[-8:])}; none fits the amount)" if known else ""
        named_id = f"; its call data ends with {label(tx)}, which is no event to {chain} in the list" if label(tx) else ""
        closed = [str(e["id"]) for e in events if e.get("spendTxId") == tx["txid"]] if chain == "ergo" else []
        why = (f"no payout of an event matches it; it is the transaction that closed event{'s' * (len(closed) > 1)} {', '.join(closed[:8])} on Ergo"
               if closed else "no event explains it")
        alarm(tx, r, "UNMATCHED SPEND", f"{why}: {what}{hint}{named_id}")

    # value lost to miner fees, whatever the class
    limit = FEE_LIMIT.get(chain)
    for tx in txs:
        if limit is not None and tx["fee"] is not None and tx["fee"] > limit:
            r, coin = rows[tx["txid"]], NATIVE[chain]
            alarm(tx, r, "FEE TOO HIGH", f"miner fee {show(tx['fee'], NATIVE_DECIMALS[chain])} {coin}, limit "
                  f"{show(limit, NATIVE_DECIMALS[chain])} {coin} ({r['class']} transaction)", r["event"])

    # 4. completed events nobody paid
    for e in mine if complete else ():
        if read_to is not None and e["timestamp"] > read_to:
            continue  # its payment may be newer than the wallet history
        if e["status"] == "COMPLETED" and e["timestamp"] >= history_from and e["id"] not in payer:
            try:
                due = Due(e, book)
                what = f"{due.text(due.main)} due to {e['toAddress']}"
            except Unknown as x:
                what = str(x)
            alarms.append({"kind": "NO PAYOUT FOUND", "chain": chain, "time": utc(e["timestamp"]), "txid": None, "event": e["id"],
                           "line": f"NO PAYOUT FOUND {chain} {utc(e['timestamp'])} (event created) no transaction event {e['id']} ({e['eventId']}): "
                                   f"marked COMPLETED, recorded payment {e.get('paymentTxId') or 'empty'}, spendTxId {e.get('spendTxId')}; {what}; no spend pays it"})
    kept = [rows[t["txid"]] for t in txs if t["time"] is None or t["time"] >= since]
    return {"rows": kept, "alarms": sorted(alarms, key=lambda a: a["time"])}


# ------------------------------------------------------------------ reading and reporting

def read_history(chains, history_from, book, cache=None):
    """{chain: {"spends": [...], "not_covered": [(role, address, reason)], "notes": [...]}}. A failed read is never "no
    spends". A history the reader cannot prove complete is used and is listed as not covered as well."""
    out = {}
    for chain in chains:
        got = out[chain] = {"spends": [], "not_covered": [], "notes": [], "read": 0}
        for c, role, address in book.wallets:
            if c != chain:
                continue
            try:
                rows = cache(chain, address, history_from) if cache else readers.get_reader(chain).spends(address, history_from)
                if not isinstance(rows, list):
                    raise readers.BadReply(f"spends returned {type(rows).__name__}")
            except Exception as x:  # whatever went wrong, the wallet was not read
                got["not_covered"].append((role, address, f"{type(x).__name__}: {x}"))
                continue
            got["read"] += 1
            got["spends"] += rows
            got["notes"] += [f"{role} wallet {address}: {t}" for t in getattr(rows, "notes", ())]
            if getattr(rows, "unproven", None):
                got["not_covered"].append((role, address, f"{len(rows)} spends read and checked, but the history is not proven complete: {rows.unproven}"))
    return out


def reward_source(history, book):
    """callable(event, ask) -> its Ergo transaction: from the history already read, else (if ask) one explorer request."""
    have = {t["txid"]: t for t in history.get("ergo", {}).get("spends", [])}
    lock = next(a for c, r, a in book.wallets if c == "ergo" and r == "lock")

    def get(e, ask=True):
        txid = e.get("spendTxId")
        if not txid:
            return None
        if txid not in have:
            if not ask:
                return None
            from readers import ergo
            try:
                have[txid] = _http.fetch(f"{ergo.API}/transactions/{txid}", lambda d: ergo._parse_tx(d, lock))
            except readers.ReaderError as x:
                print(f"  reward transaction {txid} not read: {x}", file=sys.stderr)
                have[txid] = None
        return have[txid]
    return get


def run(chains, history, events, book, since, history_from, rewards=None, read_to=None, as_of=None):
    results = {}
    for chain in chains:
        h = history[chain]
        if h["not_covered"] and not h["read"]:
            results[chain] = {"rows": [], "alarms": [], "not_covered": h["not_covered"], "covered": False}
            continue
        complete = not any(x[0] == "lock" for x in h["not_covered"])
        try:
            r = classify(chain, h["spends"], events, book, since, history_from, rewards, complete, read_to, as_of)
        except Exception as x:  # one bad row must not cost the other chains their report
            unread = {address for _, address, _ in h["not_covered"]}
            failed = [(role, address, f"read, but the check failed: {type(x).__name__}: {x}")
                      for c, role, address in book.wallets if c == chain and address not in unread]
            results[chain] = {"rows": [], "alarms": [], "not_covered": h["not_covered"] + failed, "covered": False}
            continue
        r.update(not_covered=h["not_covered"], history_notes=h.get("notes", []), covered=True, payouts_checked=complete)
        results[chain] = r
    tied = {r["event"]["id"] for c in results.values() for r in c["rows"]
            if r["class"] == "matched" and r.get("fees_taken") and str(r.get("fit")).startswith("exact")}
    for r in results.get("ergo", {}).get("rows", []):
        if r["class"] == "reward":
            r["tied"] = r["event"]["id"] in tied  # payout + fees taken checked against the event amount
    return results


def held_notes(doc):
    """The notes on the payouts that wait for Rosen's list to name them, from a payout file. For the summary of a run."""
    return [r["held"] for c in doc["chains"].values() for r in c["rows"] if r.get("held")]


def listed_at(window):
    """When the event list was last read, or None if its window does not say."""
    try:
        return datetime.datetime.strptime(window["read_to"], "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=datetime.UTC).timestamp()
    except (KeyError, TypeError, ValueError):
        return None


def unknown_targets(events):
    """A line for each event to a chain this check does not know."""
    return [f"event {e.get('id')} goes to chain {e.get('toChain')!r}, which this check does not know: not checked"
            for e in events if e.get("toChain") not in ORDER]


def fees_above(results):
    """One entry per event whose Ergo transaction took a bridge or network fee above the declared one."""
    out = {}
    for r in (r for c in results.values() for r in c["rows"]):
        taken, declared = r.get("fees_taken"), r.get("fees_declared")
        if not taken or not declared or r["event"]["id"] in out or all(taken[k] <= declared[k] for k in taken):
            continue
        amount = r["event_amount"]
        out[r["event"]["id"]] = {"event": r["event"], "event_amount": amount, "fees": {
            k: {"declared": declared[k], "taken": taken[k], "ratio": f"{taken[k] / declared[k]:.2f}" if declared[k] else None,
                "share_of_amount": f"{taken[k] / amount:.4%}" if amount else None} for k in taken}}
    return [out[k] for k in sorted(out)]


def fee_line(x):
    parts = [f"{k} fee {f['taken']} taken, {f['declared']} declared ({f['ratio'] or 'no'} times, {f['share_of_amount'] or 'no share'} of the amount)"
             for k, f in x["fees"].items()]
    return f"  event {x['event']['id']} ({x['event']['eventId']}), amount {x['event_amount']}: {'; '.join(parts)}"


def report(results):
    """Printed lines and exit code."""
    lines, alarms, missing = [], [], 0
    for chain, r in results.items():
        missing += len(r["not_covered"])
        if r["covered"]:
            n = collections.Counter(x["class"] for x in r["rows"])
            rules = collections.Counter(x["rule"] for x in r["rows"] if x["class"] == "matched")
            fit = collections.Counter(x.get("fit") for x in r["rows"] if x["class"] == "matched")
            other = "".join(f", {k} {n[k]}" for k in ("no-value", "failed", "forged") if n[k])
            lines.append(f"{chain}: {len(r['rows'])} spends, matched {n['matched']} ({', '.join(f'{k} {v}' for k, v in sorted(rules.items())) or 'none'}), "
                         f"internal {n['internal']}, reward or bookkeeping {n['reward'] + n['trigger']}{other}, alarms {len(r['alarms'])}"
                         + (f"; amounts: {', '.join(f'{k} {v}' for k, v in sorted(fit.items(), key=str))}" if fit else ""))
            if n["reward"]:
                tied = sum(x["class"] == "reward" and x["tied"] for x in r["rows"])
                lines.append(f"  rewards tied to a payout read in this run: {tied} of {n['reward']}")
                loose = [x["to"] for x in r["rows"] if x["class"] == "reward" and not x["tied"]]
                if loose:
                    far = loose.count("binance")
                    lines.append(f"  {len(loose)} rewards not checked against a payout (binance {far}, other {len(loose) - far})")
            if not r.get("payouts_checked", True):
                lines.append("  completed events not checked for a payout: lock wallet not read")
            lines += [f"  history of {t}" for t in r.get("history_notes", ())]
            if FEE_LIMIT.get(chain) is None:
                lines.append("  no miner fee limit is set for this chain: fees are unlimited")
        for role, address, why in r["not_covered"]:
            lines.append(f"{chain}: NOT COVERED {role} wallet {address}: {why}")
        for x in r["rows"]:
            lines += [f"  note {x['txid']}{' event ' + str(x['event']['id']) if x['event'] else ''}: {t}" for t in x["notes"]]
        alarms += r["alarms"]
    lines += ["", f"ALARMS: {len(alarms)}"] + [f"  !! {a['line']}" for a in alarms]
    above = fees_above(results)
    lines += [f"FEES ABOVE DECLARED: {len(above)}" + (" (in units of the event amount; not an alarm)" if above else "")] + [fee_line(x) for x in above]
    if missing:
        lines.append(f"NOT COVERED: {missing} wallet(s) could not be read or checked; this is not a clean result for them")
    return lines, 2 if alarms else 3 if missing else 0


def _strings(x):
    """Amounts go into the JSON as strings: some exceed what other JSON readers hold exactly."""
    if isinstance(x, dict):
        return {k: v if k == "id" or k == "decimals" else _strings(v) for k, v in x.items()}
    if isinstance(x, (list, tuple)):
        return [_strings(v) for v in x]
    return str(x) if isinstance(x, int) and not isinstance(x, bool) else x


def disk_cache(max_age, folder=ROOT / ".cache/ws4a"):
    """Development aid (--reuse): keep reader replies on disk and use them again while younger than max_age.
    get.reused lists the read times of the replies used again."""
    def get(chain, address, history_from):
        f = folder / f"spends-{chain}-{address[:14]}.json"
        if f.exists():
            d = json.loads(f.read_text())
            if d["address"] == address and d["from"] <= history_from and time.time() - d["read"] <= max_age:
                get.reused.append(d["read"])
                notes = [n for n in d.get("notes", ()) if not n.startswith("NodeReal calls")]    # this run made none
                return History([s for s in d["spends"] if s["time"] is None or s["time"] >= history_from], notes, d.get("unproven"))
        started = int(time.time())
        rows = readers.get_reader(chain).spends(address, history_from)
        folder.mkdir(parents=True, exist_ok=True)
        f.write_text(json.dumps({"address": address, "from": history_from, "read": started, "spends": rows,
                                 "notes": getattr(rows, "notes", []), "unproven": getattr(rows, "unproven", None)}))
        return rows
    get.reused = []
    return get


def main(argv=None):
    ap = argparse.ArgumentParser(prog="python3 -m checks.payouts", description="Payout tie-out of every bridge wallet spend.")
    ap.add_argument("--days", type=int, default=30)
    ap.add_argument("--chain", choices=ORDER)
    ap.add_argument("--reuse", type=int, default=0, metavar="SECONDS", help="reuse wallet histories read less than this long ago")
    args = ap.parse_args(argv)
    if args.days < 1:
        ap.error("--days must be at least 1")
    book, started = Book(), int(time.time())
    since = started - args.days * 86400
    history_from = max(0, since - CONTEXT_DAYS * 86400)
    chains = [args.chain] if args.chain else list(ORDER)
    cache = disk_cache(args.reuse) if args.reuse else None
    history = read_history(chains, history_from, book, cache)
    oldest = min(cache.reused, default=None) if cache else None
    # after the wallets, so that a payout seen above is not newer than the list
    events, window = event_list.recheck(event_list.load_events(max_age_s=86400))
    results = run(chains, history, events, book, since, history_from, reward_source(history, book), oldest, listed_at(window))
    lines, code = report(results)
    head = [f"payout tie-out, run {utc(started)} UTC, spends since {utc(since)} UTC ({args.days} days)",
            f"events: {len(events)} from the Rosen API, last refreshed {window['read_to']}"]
    if oldest is not None:
        head.append(f"wallet histories reused, oldest read {utc(oldest)} UTC; completed events created after that are not checked for a payout")
    head += unknown_targets(events) + [""]
    print("\n".join(head + lines))
    stamp = datetime.datetime.fromtimestamp(started, datetime.UTC).strftime("%Y%m%dT%H%M%SZ")
    out = ROOT / "state" / f"payout-replay-{stamp}.json"
    out.parent.mkdir(exist_ok=True)
    tmp = out.with_name(f"{out.name}.{os.getpid()}.tmp")
    tmp.write_text(json.dumps({"run": utc(started), "since": utc(since), "days": args.days, "events": len(events),
                               "events_read": window, "wallets_reused_oldest_read": oldest and utc(oldest), "exit": code,
                               "fees_above_declared": _strings(fees_above(results)), "chains": _strings(results)}, indent=1))
    os.replace(tmp, out)
    print(f"\nexit {code}; every spend is in {out}")
    return code


if __name__ == "__main__":
    sys.exit(main())
