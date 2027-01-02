"""Reserve tie-out: does the bridge hold, on each asset's home chain, what it owes on the other chains?

    python3 -m checks.reserves                     live run (about 5 minutes); writes the two state files
    python3 -m checks.reserves --replay DIR        same computation from the saved replies of a run; writes nothing
    python3 -m checks.reserves --accept-baseline --reason TEXT --asset HOME:NAME [--asset ...] [--accept-shortfall]
                                                   after a live run, record today's balance of the named assets as
                                                   their baseline; --asset may be left out only when none exists

For each asset, from our own chain reads (readers/), in exact integers:

    custody      balance of the lock and cold wallets on the home chain
    circulating  on every other chain: token supply less the holdings of every bridge_held wallet there
    pending      transfers the bridge has taken in and not finished handing out (Rosen event list)
    balance      custody - circulating - pending

Why pending is added to what is owed, whichever way the transfer goes (checked on chain):
    deposit of a native asset      custody is already up, circulating not yet
    return of a wrapped asset      circulating is already down, custody not yet
    move between two wrapped sides circulating is already down on one chain, not yet up on the other
In each case the event's whole amount (payout + both fees) is still to be handed out. When the payout is out
but the event is not completed, only the fees are: they are handed out on Ergo by a later transaction.

Payout made, list behind: the event list can name a payout many minutes after it is on chain. Until then the transfer is pending in full,
and the payout has already left the balances, so it would be counted twice. Two rules, for a transfer in flight that names no payout:
    found      our own reader found it in the history read in this run: matched to that event with no doubt about it, or with a doubt that
               checks/payouts.py holds back (see "held"), confirmed, and not in a block above that of the balances. It counts as a payout the
               list names. What it paid is taken off what is owed, never more than the event is due; if it paid less, the difference stays owed.
               On Ergo the same transaction hands out the fees, so nothing is left
    not read   the history of the target chain was not read, or it showed the payout before it was confirmed, or a payout there fits this
               transfer and an earlier one, and the list has not named it for payouts.HOLD_H hours. Nobody can say whether the transfer was
               paid. It stays pending in full. A fall that the running costs do not cover, that is no larger than what these transfers are due
               and that came since the last run that could look is not called a fall: it has a line of its own (IN-FLIGHT PAYOUT NOT CHECKED),
               and the status is taken without it. What is beyond that is judged as any fall, and so is what that last run had already as a
               fall. If no such run was read since the baseline was accepted, the baseline balance takes its place. A run with such a line gives no
               level for the mark, no last measured run and no balance to compare with. While such a transfer is due more than dust, the
               balance of its asset cannot become a baseline
    held       a payout that fits a waiting transfer and a paid one counts as that of the waiting one while it is less than payouts.HOLD_H hours
               old, here and in the running costs, and the payout check has a note and no alarm. Its age is counted to the end of the run's last
               read, `read_to`, in all places alike and in a replay too. This check reads later than the payout check, so a payout can pass the
               limit between the two. Then this one alarms first, and the payout check in the next run
Fees handed out, list behind: the list can name the fee hand-out late as well. For a transfer to another chain than Ergo the fees are no longer owed
once its trigger in our own table (see Running costs) agrees with the event and is spent by a reward transaction that is confirmed in the Ergo
history read in this run. One such transaction counts for one event. It says nothing about the payout: what is due to the user stays owed until the
payout itself is named and seen, or found, and only a payout nobody could look for is treated as "not read" above. Without a table that can be used
the fees stay owed.
Due is the amount less both fees. On Ergo it is the whole amount, because the fees leave with the payout. The coin beside a payout and the chain fee
are running costs, see there. A payout that confirms between the last read of its history and that of the balances is in neither rule: it
shows as a fall.

Taken in, not paid out: a transfer that is stopped (the Rosen API gives it a status such as Invalid or Seized, with a reason) and whose
payout our own readers looked for and did not find confirmed on chain (if they do, it counts as paid, and only fees not yet handed out are
pending; if the history of its chain could not be read, the asset is not read), one
whose amount does not cover its fees, or one marked COMPLETED with no payout transaction. The money is in custody.
Whether it is owed to the sender is not something the chain says, so it is not taken off the balance: it has its own line, with the balance as it would be if owed.
An asset at or above zero that is balanced only while such money is not owed is never called balanced: it is "short if
unpaid deposits are owed". An asset that is "short, explained" keeps that status when its baseline already counts the
deposit; what it is short if the deposit is owed is shown beside it.

Statuses, worst first (verdict word of the roll-ups in brackets). These are the values in the files. Where the words shown to a reader
differ, they are given after "shown as":
    short [short]
    short if unpaid deposits are owed [unresolved]
    not read [not_read]
    short, explained [short_explained], shown as "balanced, tx fees": the balance is below zero by more than dust, and a person has
        recorded the cause as established in the baseline (cause_established is true, not "partly"), and that baseline is itself below
        zero by more than dust, and the balance has not fallen below it by more than dust. The amount is always shown. An asset with
        deposits taken in and not paid out above dust that its baseline does not already count is not "explained": it stays "short",
        because such a deposit can hide a new loss. The baseline counts a deposit taken in before the baseline counts from that its entry
        names in held_counted, or, in an entry from before that field, that was reviewed at least one full day before the day of the
        acceptance; a review must have found it in custody
    covered, pending in flight [in_flight], shown as "balanced, transfers in flight"
    covered [covered], shown as "balanced", or as "balanced, tx fees" when the balance is below zero by no more than dust (within_dust)
    nothing bridged [covered, counted on its own]: custody 0 and nothing owed
Dust is 10 units of the coarsest decimal scale the asset has on any chain.

Baseline: a fall beyond dust alarms (BALANCE FELL). A rise beyond dust that nobody has explained alarms too
(UNEXPLAINED RISE), and while it stands the status is taken from the baseline balance, not from the higher one.

Running costs: every payout on a chain takes a little of the chain's own coin out of custody that no user paid in that coin: the
chain fee and the minimum that travels with the payout. For the eight chain coins the cost of the payouts made since the
baseline was accepted is measured, transaction by transaction, and a fall is reported only for what that cost leaves over.
    measured   what left the lock and cold wallets in the transaction, less what the event itself hands out in that coin
    allowed    the measured cost, less anything paid above what was due, and never more than COST_LIMIT for one transaction. Where
               that ceiling is a multiple of a fee once seen, the sum is capped as well (SUM_MULTIPLE)
    earned by  a payout that checks/payouts.py matches to one event with no alarm about recipient, status or amount, and a
               move between lock and cold wallets (its chain fee only; no more moves than payouts, plus one). A transaction that
               hands out fees on Ergo earns once per event, if our own reader found the payout of that event, and earns nothing
               unless FEE_HANDOUTS_EARN is True. The payout and the hand-out earn only if the event's trigger is in our own
               table (see trigger)
    nothing    for every other spend, for an event with no trigger or with one that disagrees, and for an event that was already
               paid before the count starts. If those took more than dust, that alarms (SPEND NOT ALLOWED FOR), also when
               other receipts hide it and the balance has not fallen
    trigger    the Rosen event list is not enough: the trigger box on Ergo must be in state/ergo-scan/, which readers/ergo_scan.py
               reads from the chain. It must have the event's id and the same target chain, recipient, amount, both fees and target
               token. Once it is spent, that must be by a reward transaction that names this payout, and a fee hand-out must be that
               transaction. A payout on Ergo or a fee hand-out spends the trigger, so one that our table reaches past and still
               shows unspent earns nothing. One trigger earns for one payout and one fee hand-out, and an event id that is in the
               list more than once for none. An event that is only in the list earns nothing
    behind     a trigger is made before its payout. A payout with no trigger that is up to TRIGGER_WAIT_H hours newer than the table is
               allowed ahead of the table: the report counts it, and it is judged again once the table is read further. If it is newer
               than that, or the run was read that much later than the table, or the table is missing, fails its own check or says
               itself that triggers may be missing from it, nobody can say what the payout earns. Run checks.triggers first. How far
               the table reaches is the time of the block it was read to, or, without that, the time of its newest trigger, which is
               earlier; whether the run is too late for the table cannot be told from that one
    unmeasured when that, an unread history or an unread wallet stands in the way, the running costs of the coin are not measured,
               nothing is allowed for, and it alarms (RUNNING COSTS NOT MEASURED), one line for each reason. A spend that is refused
               whatever the table would say still alarms beside it. If the history of the coin's own chain was not read, a fall
               since the baseline that is no larger than at the last measured run plus one payout ceiling and dust does not raise
               BALANCE FELL: running costs can explain it, so it is not checked. A larger one does, and so does one that the last
               measured run called a fall already. A fee hand-out on Ergo for a payout on a chain whose history was not read is not
               refused: nobody looked for that payout. The costs of ERG are then not measured, and a fall that is explained if
               those payouts were made does not raise BALANCE FELL. The costs of ERG are named as not measured in both cases
    trusted    the trigger is taken as proof that the watchers saw a deposit. Whether the deposit is there is checked by checks/triggers.py
               for the newest ones, not here
    tried      a request that gets no answer (network error, HTTP 429 or 5xx) is asked again. readers/_http.py does that for every request,
               _http.TRIES times in all, or fewer where another source can answer, and it is not done a second time here. A source that
               fails again and again is set aside, by the rules written there, and left out where another one can answer. The report names the
               source that answered where a chain has two (chain_sources()). The run folder keeps what was remembered of the sources, for
               the replay. The calls to NodeReal, for the Binance history, are the
               exception: that reader sends each once. So the read of a Binance wallet that ends there without an answer is made again here,
               HISTORY_TRIES times in all, HISTORY_PAUSE seconds apart; what was read before the failure is kept by the reader. A reply that
               was read and refused is no failed request and is never tried again here. If the last try fails too, the reason of RUNNING
               COSTS NOT MEASURED says how many tries were made and what the last failure was; if a later try works, a note says so.
               Once one wallet has used up its tries, NodeReal is not asked again in that run, for no wallet and in no later read of
               the chains: each history that needs it then fails at once with the same reason. A history that the reader has saved and
               that needs no call is still used. So a source that is down cannot take up the time of the whole run. The run folder keeps
               the failed tries and the rule of the run, so a replay goes the same way
Rest and mark: receipts can offset the costs, and the allowance is then not used up. So that it cannot pay for a later loss, every
run saves the rest (baseline balance less balance less allowed, negative when more came in than the costs explain). A rest above
the mark by more than dust alarms (BALANCE FELL), and the shortfall is then "short", not "short, explained".
A rest counts toward the mark only once it has held for MARK_HOLD_H hours. For each earlier run file in state/ with the same baseline
the highest rest is taken from that run up to the first run at least that many hours later; the mark is the lowest of these levels.
So a deposit that is on its chain a little before its event is in the list does not lower the mark. Until a level has held there is
no mark, and the report says so. The limit of this rule: a rise that lasts longer than the hold across runs still lowers the mark, and
allowance left unused for less than the hold is not yet protected by the mark. Runs further apart than the hold can each see a
different early deposit and take that for a level that held; runs closer together than the hold make this less likely.
A run that could not measure the allowance of a coin says nothing about its level and is left out; the report says how many were.
So is a run made before the allowance asked for a trigger, if a payout, a fee hand-out or a refused spend was in its figures: that rule
refused payouts of dust and allowed events without a trigger, so its rest cannot be compared. Without any of these both rules give the same rest.
The mark is only as strong as the saved files: with files missing it can be higher, and a loss before the first of them is not seen.
A file that cannot be used is named and alarms. A live run saves the mark it used beside its replies, and a replay takes it from there.
The allowance keeps a fall from alarming, and "short, explained" from becoming "short". It changes no other status, it is not
used when the balance is worse than at the baseline by a whole status (balanced then, short now), and it never meets a surplus or a
rise. It is zero, and the report says why, if the lock wallet's history cannot be read, or that of a cold wallet that holds coin
or held some in an earlier run file with the same baseline. The histories are read before the balances,
so a payout that is counted is always in the balance; one that confirms in between shows as a fall, and is read again.
The count runs from the baseline and starts again only with --accept-baseline: from its counted_from (when the chain was read, and the
block of the balances where it is known), or, in a baseline without that field, from the time it was accepted. By block time.

Dollar values: what is held and owed now, so at the price of now (transfers and fees, in checks/flows.py, are valued at the
price on the day of each transfer). One request to DefiLlama per live run, after the chain reads; the identifiers come from
reference/prices-daily.json. An asset without a price, or whose price is older than 24 hours, or more than 3 times above or
below the median of its last 7 days in that table, is "not priced": named, left out of the totals, never zero. A total that is
unknown because amounts were not read says "not read". Prices decide nothing: verdicts, alarms and the exit code come from token amounts only, and
a failed price read leaves them as they are.

Comparison with the Rosen API: a difference in custody or circulating that is not the one on record in the baseline alarms (DIFFERS FROM ROSEN
API). Our readers take a spend off custody when it is in a block. On Handshake the API was seen to take a payout off when it was sent; where it
does not, this rule does not apply. It is a note and no alarm if our custody is the higher one by what all spends of the lock and cold
wallets that are not yet in a block took out, to the precision of the comparison, the circulating figure agrees or differs by what is on
record, and checks/payouts.py finds each of these spends in order:
the payout of a transfer on the list, or a move between bridge wallets. If one of them is not in order, or its miner fee is not known, the alarm stands. The spends come
from the histories read in this run. If one was not read, the alarm stands. The figures stay as they were read, and such an asset is still
read again. The note is in the text report and in the custody file, not on the page.

Exit code: 0 clean; 3 the only alarms are UNEXPLAINED RISE; 2 any other alarm, or nothing could be read.
custody-by-chain.json is good until its valid_until (24 hours after the read); a failed run replaces it with not_read.
"""
import argparse
import base64
import calendar
import collections
import gzip
import hashlib
import json
import os
import pathlib
import re
import statistics
import sys
import textwrap
import time
import urllib.parse
from decimal import ROUND_HALF_UP, Decimal, Inexact, localcontext

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from checks import events as events_mod, payouts  # noqa: E402
import readers  # noqa: E402
from readers import CHAINS, BadReply, ReaderError, SourceError, _evm, _http, batch, binance, ergo_scan, get_reader  # noqa: E402
from readers._http import as_list, fetch, need, to_int  # noqa: E402

STATE = ROOT / "state"
BASELINE = STATE / "reserve-baseline.json"
RUNS = ROOT / ".cache/ws3/runs"
TOKEN_MAP = "reference/tokensMap-public-launch-7.2.0.json"
ROSEN_ASSETS = "https://app.rosen.tech/api/v1/assets"
DUST_UNITS = 10
# True: an asset with no custody at all is not "balanced" because the amount owed is small; dust is then not applied
# and it is short by that amount. False: dust applies there too and it reads "balanced, tx fees".
# The operator's decision; set to False on 2026-12-24 (eight assets, one raw unit each, nothing in custody).
NO_CUSTODY_IS_SHORT = False
COVERED, IN_FLIGHT, SHORT, NOT_READ = "covered", "covered, pending in flight", "short", "not read"
UNRESOLVED, NOTHING = "short if unpaid deposits are owed", "nothing bridged"
SHORT_EXPLAINED = "short, explained"
TX_FEES = "balanced, tx fees"  # the words shown for SHORT_EXPLAINED, and for a balance below zero by no more than dust
REASON_WIDTH = 120  # line width of a baseline reason in the closing list of the report; it is wrapped, never cut
STUCK_AFTER_H = 72
VALID_H = 24
RISE = "UNEXPLAINED RISE"
OPEN_PAYOUT = "IN-FLIGHT PAYOUT NOT CHECKED"
EVENTS_SOURCE = "Rosen API event list (which transfers are unfinished, and their amounts)"
CHAIN_SOURCE = {
    "ergo": "api.ergoplatform.com", "cardano": "api.koios.rest", "bitcoin": "mempool.space or blockstream.info",
    "bitcoin-runes": "open-api.unisat.io", "ethereum": "ethereum-rpc.publicnode.com",
    "binance": "bsc-rpc.publicnode.com", "doge": "api.blockcypher.com",
    "firo": "explorer.firo.org or chainz.cryptoid.info", "handshake": "hsd.ergexplorer.com or hsd.hns.au"}
EITHER = " or "  # between the two sources of a chain in CHAIN_SOURCE
NO_SOURCE = "not read"  # in their place, for a chain that was not read
PRICE_TABLE = "reference/prices-daily.json"
PRICE_URL = "https://coins.llama.fi/prices/current/{ids}?searchWidth=6h"
PRICE_SOURCE = "DefiLlama current prices (coins.llama.fi)"
PRICE_MAX_AGE_H = 24
PRICE_MAX_USD = 10_000_000  # for one whole token: above it the source is wrong, whatever the asset
PRICE_RATIO = 3  # further than this from the median of its last days, a price is not used; the price table has the same rule
PRICE_DAYS, PRICE_MIN_DAYS = 7, 3
LARGEST = 5
NOT_PRICED = "not priced"
# in the price table because rewards are paid in it; not a bridged asset, and not worth the same as RSN
NOT_BRIDGED = {"ergo:dede2cf5c1a2966453ffec198a9b97b53d281e548903a905519b3525d59cdc3c": "eRSN"}
FEE_NAMES = (("networkFee", "network_fee"), ("bridgeFee", "bridge_fee"), ("emission", "emission"))
stamp = events_mod.stamp
# Highest fee of a payout, in the coin's smallest unit, for the chains whose fee is not fixed. Payouts only: no move between own
# wallets, no unmatched spend. The month is the 30 days before 2026-12-24T18:25:41Z. Where each comes from: LIMIT_SOURCE.
PAYOUT_FEE_HIGHEST = {"bitcoin": 381, "ethereum": 44_108_790_937_956, "doge": 366_520, "firo": 23_705, "handshake": 14_011,
                      "binance": 2_636_100_000_000}
FEE_MULTIPLE = 20  # one transaction on those chains may cost this many times that fee
# All of them together may cost, for each payout, no more than the coin beside it and this many times that fee. The operator may
# change it. A lower or higher value changes what earlier runs allowed, so accept a new baseline with it.
SUM_MULTIPLE = 5
# Highest cost of one transaction that is allowed for: (coin sent beside the payout, chain fee), in the coin's smallest unit.
# Sent beside: payouts.MINIMUM; on Ergo also the coin in up to five fee boxes, which is the most a payout there has had.
# Chain fee: cardano and ergo pay a fixed fee, from the guard code's default config (read, not run: cardano.fee and ergo.fee in
# default.yaml at b1f5ab6) and equal to every payout of that month.
ERGO_FEE_BOXES = 5 * payouts.ERGO_FEE_BOX[-1]
COST_LIMIT = {c: (payouts.MINIMUM[c], FEE_MULTIPLE * fee) for c, fee in PAYOUT_FEE_HIGHEST.items()} | {
    "cardano": (payouts.MINIMUM["cardano"], 400_000), "ergo": (payouts.MINIMUM["ergo"] + ERGO_FEE_BOXES, 1_100_000)}
_MONTH = "in the 30 days before 2026-12-24T18:25:41Z"
LIMIT_SOURCE = {
    "cardano": "guard config defaults minUtxoValue and fee (read), equal to every payout measured",
    "ergo": "0.2003 ERG seen beside every payout, five fee boxes of 0.0015 ERG, guard config default fee (read)",
    "bitcoin": f"the payout minimum (546), and 20 times 381, the highest fee of the 6 payouts {_MONTH}",
    "ethereum": f"20 times 44,108,790,937,956 wei, the highest fee of the 18 payouts {_MONTH}; a move between own wallets that cost "
                "90,563,737,788,608 wei is left out",
    "doge": "the payout minimum (1,000,000), and 20 times 366,520, the fee of both payouts in the whole history of the lock wallet "
            "(2025-07-13 and 2026-04-14). The month before the baseline had no payout, so this base is not from it. A spend of 2025-06-28 "
            "with a fee of 11,015,211 matches no event and is left out. One of the two payouts is a weak match: event 4340 is tied to the one "
            "of 2025-07-13 by recipient and amount only, not by a transaction id",
    "firo": f"the payout minimum (500,000), and 20 times 23,705, the highest fee of the 57 payouts {_MONTH}",
    "handshake": f"the payout minimum (1,000), and 20 times 14,011, the highest fee of the 9 payouts {_MONTH}",
    "binance": f"20 times 2,636,100,000,000 wei, the highest fee of the 28 payouts {_MONTH}, from the saved table of the reader. The saved "
               "run of 2026-12-25T05:39:14Z starts seven days before the baseline and reproduces only 7 of the 28 fees"}
# Each transfer to another chain ends with a transaction on Ergo that hands out its fees and costs the reserve about 0.0056 ERG.
# True: it earns an allowance, up to its fee boxes and the chain fee, once per event. False: it is measured and shown only, and
# every transfer to another chain then raises BALANCE FELL on ERG. Switched on 2026-12-25 so that ordinary business does not alarm.
FEE_HANDOUTS_EARN = True
COST_ALARMS_KEPT = {"OVERPAID", "FEE TOO HIGH"}  # a payout with one of these earns its ordinary part, with any other alarm nothing
HANDOUT_ALARMS_KEPT = {"FEE TOO HIGH"}  # the same for a transaction that hands out fees on Ergo
NOTHING_DUE = {"EVENT NOT PAYABLE", "AMBIGUOUS PAYMENT"}  # with one of these it is not known that the event was still owed anything
# How many hours a rest must have held, over the earlier runs, before it counts toward the mark. A chosen default, not measured: how long
# a deposit can sit on its chain before the Rosen list shows its event has not been measured here. The operator may change it. The time
# from a deposit to its trigger was measured on 2026-12-25: over 6 hours for 8 of 462 transfers in 90 days.
MARK_HOLD_H = 6
# How many hours a payout may be newer than our trigger table and still earn without a trigger in it. A chosen default, not measured.
TRIGGER_WAIT_H = 1
# How many hours before the end of the table a payout without a trigger still counts as newer than it, by the chain of the payout. There
# the miners write the block time, and it can lag behind the clock of Ergo. 0 for the other chains. A chosen default, not measured.
CLOCK_LAG_H = {"bitcoin": 1, "bitcoin-runes": 1, "doge": 1, "firo": 1, "handshake": 1}
BLOCK_TIME, NEWEST_TRIGGER = "the last block read", "the newest trigger"  # whose time it is that the table is said to reach
EARNS, AHEAD, REFUSED, NOT_KNOWN = "earns", "earns ahead of the table", "refused", "not known"  # the answers of trigger_doubt()
ALLOWANCE_RULE = "trigger in our own table"  # saved with every figure: a rest under another rule is not compared with one under this
EARLIER_RULE = "earlier rule"
NOT_CHECKED = "a fall that was not checked"  # what saved_figure() says of a run whose rest may hold a payout counted twice
TABLE_TRIES, TABLE_PAUSE = 30, 10  # how often, and after how many seconds, the table is asked for again while another run holds it
# How often a wallet history that ends in an unanswered call to NodeReal is read, and the seconds between. Defaults, not measured. The
# operator may change them; a saved run keeps its own. The first wallet that uses up its tries does so for the whole run.
HISTORY_TRIES, HISTORY_PAUSE = 3, 20
RUN_SCAN = "run the trigger scan first (python3 -m checks.triggers)"
REFUSED_SHOWN = 20
FILES_SHOWN = 10
TRANSFERS_SHOWN = 5
SPENDS_NAMED = 3


def seconds(when):
    """The inverse of stamp()."""
    return calendar.timegm(time.strptime(when, "%Y-%m-%dT%H:%M:%SZ"))


def shown_path(path):
    """A path as the published files may show it: from the repo root, or the bare name when it is outside."""
    path = pathlib.Path(path)
    return str(path.relative_to(ROOT)) if path.is_relative_to(ROOT) else path.name


def error_text(e, path=None):
    """An exception as the published files may show it, without an absolute local path."""
    line = f"{type(e).__name__}: {e}"
    if isinstance(e, OSError) and e.strerror and (path or isinstance(e.filename, str)):
        line = f"{type(e).__name__}: {e.strerror}: {path or shown_path(e.filename)}"
    return line.replace(f"{ROOT}/", "").replace(str(ROOT), "the repo root")


# ---------------------------------------------------------------- amounts (integers only)

def scale(raw, from_dec, to_dec):
    """Raw units at from_dec -> raw units at to_dec >= from_dec, exactly."""
    if to_dec < from_dec:
        raise ValueError(f"scaling {from_dec} -> {to_dec} decimals would lose digits")
    return raw * 10 ** (to_dec - from_dec)


def text(raw, dec):
    whole, part = divmod(abs(raw), 10 ** dec)
    return ("-" if raw < 0 else "") + f"{whole:,}" + (f".{part:0{dec}d}" if dec else "")


def amount(raw, dec, source=None):
    out = {"raw": raw, "decimals": dec, "text": text(raw, dec)}
    return out | {"source": source} if source else out


# ---------------------------------------------------------------- assets and wallets

def norm(token):
    return token.lower() if token.startswith("0x") else token


def load_assets(tokens):
    out, by_token = {}, {}
    for t in tokens:
        homes = [c for c, v in t.items() if v["residency"] == "native"]
        if len(homes) != 1:
            raise ValueError(f"asset with {len(homes)} home chains: {t}")
        home, decs = homes[0], [v["decimals"] for v in t.values()]
        a = {"key": f"{home}:{t[home]['name']}", "name": t[home]["name"], "home": home,
             "chains": {c: {"token": v["tokenId"], "decimals": v["decimals"]} for c, v in t.items()},
             "D": max(decs), "S": min(decs), "coin": t[home]["type"] == "native", "entry": t}
        if a["key"] in out:
            raise ValueError(f"two assets are called {a['key']}")
        out[a["key"]] = a
        for c, v in t.items():
            by_token[c, norm(v["tokenId"])] = a["key"]
    return out, by_token


def plural(n, word):
    return f"{n} {word}" + ("" if n == 1 else "s")


def dust(a):
    return DUST_UNITS * 10 ** (a["D"] - a["S"])


def check_wallets(wallets, assets):
    for c in {c for a in assets.values() for c in a["chains"]}:
        rows = [w for w in wallets if w["chain"] == c]
        if not any(w["role"] == "lock" for w in rows):
            raise ValueError(f"wallets.json has no lock wallet on {c}")
        for w in rows:
            if w["role"] in ("lock", "cold") and w["bridge_held"] is not True:
                raise ValueError(f"wallets.json: {w['role']} wallet {w['address']} is not marked bridge_held")


def fee_name(w):
    """Which fee wallet it is, from its note in wallets.json (inferred there, not proven)."""
    return next((name for word, name in FEE_NAMES if word in w.get("notes", "")), "fee")


# ---------------------------------------------------------------- reading

def tokens_on(chain, assets):
    """tokenIds on a chain, without the chain's own coin (which is a native balance)."""
    return [a["chains"][chain]["token"] for a in assets.values()
            if chain in a["chains"] and not (a["home"] == chain and a["coin"])]


def wrapped_on(chain, assets):
    return [a["chains"][chain]["token"] for a in assets.values() if chain in a["chains"] and a["home"] != chain]


def read_chain(chain, wallets, assets, clock, supplies=None):
    """All wallet balances and wrapped supplies of one chain, or {"error": text}."""
    start = clock()
    try:
        addrs = [w["address"] for w in wallets if w["chain"] == chain]
        got = batch.balances(chain, addrs, tokens_on(chain, assets))
        got["supply"] = batch.supplies(chain, wrapped_on(chain, assets)) if supplies is None else supplies
        got["error"] = None
    except ReaderError as e:
        got = {"error": f"{type(e).__name__}: {e}"[:400]}
    return got | {"read_from": stamp(start), "read_to": stamp(clock())}


def read_rosen_assets():
    """{(chain, token): {locked, bridged, sd}} in the API's own scale (significantDecimals)."""
    out, offset, total = {}, 0, 1
    while offset < total:
        def parse(d):
            items = as_list(d["items"], "items")
            need(items, "empty asset page")
            rows = {}
            for a in items:
                sd = a["significantDecimals"]
                need(type(sd) is int and sd >= 0, f"significantDecimals {sd!r}")
                # the API answers null where it lists no locked wallet; a missing key still raises. This is the
                # comparison column only: against a non-zero chain figure it shows as a difference
                locked = [] if a["lockedPerAddress"] is None else as_list(a["lockedPerAddress"], "lockedPerAddress")
                rows[a["chain"], norm(a["id"])] = {
                    "locked": sum(to_int(x["amount"], "locked amount") for x in locked), "wallets": len(locked),
                    "bridged": to_int(a["bridged"], "bridged"), "sd": sd}
            need(len(rows) == len(items), "asset listed twice")
            return rows, to_int(d["total"], "total")
        rows, total = fetch(f"{ROSEN_ASSETS}?offset={offset}&limit=100", parse)
        out |= rows
        offset += len(rows)
    need(len(out) == total, f"{len(out)} assets read, total says {total}")
    return out


def unfinished(rows):
    return sorted((int(e["id"]), "in flight" if events_mod.in_flight(e) else json.dumps(e["status"], sort_keys=True)[:80], e.get("paymentTxId") or "", e.get("spendTxId") or "")
                  for e in rows if not events_mod.finished(e))


def bare(x):
    return (x or "").lower().removeprefix("0x")


def payout_seen(e, wallets):
    """True if our own reader finds the recorded payout confirmed on the target chain, False if it does not,
    None if that chain's history cannot be read."""
    try:
        for w in wallets:
            if w["chain"] == e["toChain"] and w["role"] == "lock":
                for s in get_reader(e["toChain"]).spends(w["address"], int(e["timestamp"])):
                    if s["confirmed"] and not s["failed"] and (
                            bare(s["txid"]) == bare(e["paymentTxId"]) or bare(s.get("input")).endswith(bare(e["eventId"]))):
                        return True
        return False
    except ReaderError:
        return None


def fees_seen(e, wallets):
    """The same for the transaction that hands out the fees, which leaves the lock wallet on Ergo."""
    try:
        return any(s["confirmed"] and not s["failed"] and bare(s["txid"]) == bare(e["spendTxId"])
                   for w in wallets if w["chain"] == "ergo" and w["role"] == "lock"
                   for s in get_reader("ergo").spends(w["address"], int(e["timestamp"])))
    except ReaderError:
        return None


def confirmations(rows, wallets):
    """What our own readers find of the payouts and fee hand-outs recorded in unfinished events:
    ({event id: payout_seen}, {event id: fees_seen})."""
    paid = [e for e in rows if not events_mod.finished(e) and e.get("paymentTxId")]
    return ({int(e["id"]): payout_seen(e, wallets) for e in paid},
            {int(e["id"]): fees_seen(e, wallets) for e in paid if e.get("spendTxId") and e["toChain"] != "ergo"})


def changed_events(rows, after, seen_before, seen_after):
    """Ids of the events that are new, or whose state or whose confirmations differ between two reads."""
    ids = {x[0] for x in set(unfinished(rows)) ^ set(unfinished(after))}
    ids |= {int(e["id"]) for e in rows} ^ {int(e["id"]) for e in after}
    for a, b in zip(seen_before, seen_after):
        ids |= {i for i in a.keys() | b.keys() if a.get(i) != b.get(i)}
    return sorted(ids)


def counted_from(b):
    """(time, block or None) from which the running costs of a baseline are counted."""
    c = b.get("counted_from") or {"time": b["accepted"]}
    return seconds(c["time"]), c.get("block")


def cost_windows(assets, base):
    """{chain: time from which its spends are read} for the coins with a baseline. It starts some days before the baseline, so that a
    first payment just before it is known and a repeat of it is not taken for the payout. The Ergo history starts with the earliest
    of all, because it shows the fees taken from payouts on every chain. A fee hand-out on Ergo earns only if its payout is found, so
    no other history starts after the one that the ERG baseline needs, and the rune payouts are read for it too."""
    out = {}
    for k, a in assets.items():
        b = base["assets"].get(k)
        if a["coin"] and a["home"] in COST_LIMIT and b:
            out[a["home"]] = max(0, counted_from(b)[0] - payouts.CONTEXT_DAYS * 86400)
    if "ergo" in out:
        out = {c: min(t, out["ergo"]) for c, t in out.items()} | {"bitcoin-runes": out["ergo"]}
        out["ergo"] = min(out.values())
    return out


def book_of(wallets, assets):
    return payouts.Book(wallets, [a["entry"] for a in assets.values()])


def unanswered(e):
    """Did a call to NodeReal get no answer? Its reader sends each call once. An HTTP refusal such as 403 is an answer, and so is an
    HTTP 200 reply with an error in it."""
    m = re.fullmatch(re.escape(binance.HOST) + r": \w+: (?:HTTP (\d+)\b.*|\w+)", str(e))
    return isinstance(e, SourceError) and m is not None and (m[1] is None or int(m[1]) == 429 or int(m[1]) >= 500)


def chain_sources(chains=None):
    """CHAIN_SOURCE as it was in this step: of a chain with two sources those that gave a good reply, then why one was set aside or not asked again.
    chains: those of the snapshot. One whose read ended in an error is NO_SOURCE, whatever a source answered before."""
    out = dict(CHAIN_SOURCE)
    for chain, text in CHAIN_SOURCE.items():
        hosts = text.split(EITHER)
        if len(hosts) > 1:
            states = {h: _http.source_state(h) for h in hosts}
            answered = " and ".join(h for h, (good, _) in states.items() if good) or f"{text}, none answered"
            if chains and chains[chain]["error"]:
                answered = NO_SOURCE
            left = "; ".join(f"{h} {why}" for h, (_, why) in states.items() if why)
            out[chain] = answered + (f" ({left})" if left else "")
    return out


def sources_line(snap):
    """The chains with two sources, for the report."""
    return "chain sources: " + "; ".join(
        f"{c} {'' if snap['sources'][c].startswith(NO_SOURCE) else 'from '}{snap['sources'][c]}" for c, text in CHAIN_SOURCE.items() if EITHER in text)


def times(n):
    return "once" if n == 1 else f"{n} times"


def read_spends(chain, address, since, tape, tried):
    """The spends of one wallet. Adds a line to `tried` if they were read only after a failed try. If they were not read, the error says
    how often it was tried. A saved run from before the tries were kept has none (tape.tries is None): it is read as it was then.
    A wallet that has used up its tries at NodeReal uses up those of the run: tape.gave_up is then the reason for every later one."""
    reader = get_reader(chain)
    if tape is None or tape.tries is None:
        return reader.spends(address, since)
    first, failed = len(tape.tried), []
    while True:
        try:
            rows = reader.spends(address, since)
            break
        except SourceError as e:
            if chain == "binance" and unanswered(e):
                if tape.gave_up:
                    raise SourceError(tape.gave_up) from None
                failed.append(str(e))
                if len(failed) < tape.tries:
                    _http._sleep(tape.pause)
                    continue
                why = f"tried {times(len(failed))}, last failure: {e}"
                if tape.once:
                    tape.gave_up = why
                raise SourceError(why) from None
            last = {}  # the requests that were given up, by the last thing that became of each
            for host, request, why in tape.tried[first:]:
                n = last.get((host, request), (0, None))[0]
                last[host, request] = (n + 1, why) if why else (0, None)
            gave_up = [f"{times(n)} at {host}" for (host, _), (n, why) in last.items() if why]
            if not gave_up:
                raise
            raise type(e)(f"tried {', '.join(gave_up)}, last failure: {e}") from None
    failed += [f"{host}: {why}" for host, _, why in tape.tried[first:] if why]
    if failed:
        seen = "; ".join(f"{why} ({times(n)})" for why, n in collections.Counter(failed).items())
        tried.append(f"running costs: the history of {chain} wallet {address} was read after {len(failed)} failed {'try' if len(failed) == 1 else 'tries'}: {seen}"[:400])
    return rows


def read_histories(windows, wallets, assets, clock, tape=None):
    """{chain: what payouts.read_history gives, with the start and the time of the read, and the tries that failed}. Never raises."""
    book, out = book_of(wallets, assets), {}
    for chain, start in windows.items():
        at, tried = clock(), []
        got = payouts.read_history([chain], start, book, lambda c, address, since: read_spends(c, address, since, tape, tried))[chain]
        out[chain] = got | {"from": start, "read_at": stamp(at), "tried": tried}
    return out


def snapshot(wallets, assets, rows, clock, supplies, windows=None, tape=None):
    """Chains, events and the API's asset list, read again until no event changed while the chains were read, and no
    payout confirmed: a payout that confirms after its chain was read would be off pending and still in custody."""
    for attempt in range(1, 4):
        # before the balances: every payout found here has left them. One that confirms later is missed, which alarms and is read again
        histories = read_histories(windows, wallets, assets, clock, tape) if windows else {}
        start = clock()
        seen_before = confirmations(rows, wallets)
        chains = {}
        for c in CHAINS:
            chains[c] = read_chain(c, wallets, assets, clock, supplies.get(c))
            if chains[c]["error"] is None and c in ("ergo", "bitcoin-runes"):
                supplies[c] = chains[c]["supply"]  # fixed at issue; one slow request each, so read once per run
        after, window = events_mod.recheck(rows)
        seen = confirmations(after, wallets)
        changed = changed_events(rows, after, seen_before, seen)
        stable = not changed
        rows = after
        if stable:
            break
    try:
        rosen, rosen_error = read_rosen_assets(), None
    except ReaderError as e:
        rosen, rosen_error = {}, f"{type(e).__name__}: {e}"[:400]
    return {"chains": chains, "events": rows, "events_window": window, "events_stable": stable, "events_changed": changed,
            "event_reads": attempt, "payout_seen": seen[0], "fees_seen": seen[1], "rosen": rosen, "rosen_error": rosen_error,
            "histories": histories, "read_from": stamp(start), "read_to": stamp(clock())}


# ---------------------------------------------------------------- the ties

def closed_unpaid(e):
    return events_mod.finished(e) and not e.get("paymentTxId")


def own_handouts(snap, wallets, assets):
    """{event id: the transaction that handed out its fees} of the events in flight that are paid on another chain than Ergo, for which the list
    names no hand-out: their trigger in our own table agrees with the event and is spent by a reward transaction that is confirmed in the Ergo
    history read in this run. A transaction that would count for two events counts for none. Says nothing about the payout."""
    table, out = snap.get("triggers"), {}
    try:
        flying = [e for e in snap["events"] if not events_mod.finished(e) and e["toChain"] != "ergo" and not e.get("spendTxId")]
        if not flying or not table or table["error"]:
            return {}
        book, at = book_of(wallets, assets), (snap["chains"]["ergo"].get("at") or {}).get("block")
        txs = {t["txid"]: t for t in payouts.merge(snap["histories"]["ergo"]["spends"])}
        listed = collections.Counter(bare(e["eventId"]) for e in snap["events"])
        taken = collections.Counter(e["spendTxId"] for e in snap["events"] if e.get("spendTxId"))
    except Exception:  # whatever it was, nobody can say that fees were handed out
        return {}
    for e in flying:
        try:
            event = bare(e["eventId"])
            if listed[event] > 1 or ergo_scan.event_id(e["sourceTxId"]) != event or table["only"] is not None and event not in table["only"]:
                continue
            table["asked"].add(event)
            for t in table["rows"].get(event, ()):
                tx = txs.get((t["spent"] or {}).get("tx"))
                if not tx or not tx["confirmed"] or tx["failed"] or at and tx["height"] and tx["height"] > at:
                    continue
                # which payment the transaction names is a question about the payout: it is left out here
                this = tx["txid"], tx["time"]
                if trigger_differs(t | {"spent": t["spent"] | {"payment": this[0]}}, e, book, table["reach"], (*this, None), this) is None:
                    out[int(e["id"])] = this[0]
                    taken[this[0]] += 1
                    break
        except Exception:  # whatever is wrong with this one, its fees stay owed
            continue
    return {i: tx for i, tx in out.items() if taken[tx] == 1}


def with_handouts(events, handed):
    """The event list, with the fee hand-outs that own_handouts() found and the list does not name."""
    return [e | {"spendTxId": handed[int(e["id"])]} if int(e["id"]) in handed else e for e in events]


def reading_time(snap):
    """When the run had read everything, the event list and the histories before it, or None if that is not known: to this time the payout
    check counts the age of a payout that the list does not name. The same for every use of that check on one snapshot."""
    try:
        return seconds(snap["read_to"])
    except (KeyError, TypeError, ValueError):
        return None


def own_payouts(snap, wallets, assets):
    """What the histories read in this run say of the payouts of the events in flight for which the list names none:
    ({event id: (units paid out, transaction)} of those that are out of the balances, {event id: why that is not known}).
    An event is in one of them at most. In neither: its history was read, and there is no payout in it that is without alarm and in the balances."""
    found, unread, histories = {}, {}, snap.get("histories") or {}
    events = {e["id"]: e for e in snap["events"]}
    flying = {i: e for i, e in events.items() if not events_mod.finished(e)}
    book = book_of(wallets, assets) if flying else None
    for c in sorted({e["toChain"] for e in flying.values()}):
        mine = {i: e for i, e in flying.items() if e["toChain"] == c}
        try:
            h = histories[c]
            done = payouts.run([c], histories, snap["events"], book, h["from"], h["from"], as_of=reading_time(snap))
            need(done[c]["covered"] and not any(role == "lock" for role, _, _ in done[c]["not_covered"]), "the lock wallet was not read")
            txs, at = {t["txid"]: t for t in payouts.merge(h["spends"])}, (snap["chains"][c].get("at") or {}).get("block")
            sure = payouts_found(done, events, book)
            here, open_ = {}, {}
            for r in done[c]["rows"]:
                i = r["event"] and r["event"]["id"]
                twice = blocking(r) == ["AMBIGUOUS PAYMENT"]
                if r["class"] != "matched" or i not in mine or mine[i].get("paymentTxId") or blocking(r) and not twice:
                    continue
                tx = txs[r["txid"]]
                if at and tx["height"] and tx["height"] > at:
                    continue  # it is not in the balances yet
                if twice:
                    open_[int(i)] = f"a payout on {c} fits this transfer and an earlier one"
                elif i not in sure or not tx["confirmed"]:
                    open_[int(i)] = f"a payout on {c} was not yet confirmed when its history was read"
                elif sure[i][0] > 0:
                    here[int(i)] = (sure[i][0], tx["txid"])
        except Exception:  # whatever it was, nobody can say what was paid there
            unread |= {int(i): f"the payout history of {c} was not read" for i in mine}
            continue
        found, unread = found | here, unread | open_
    return found, unread


def classify(e, assets, by_token, seen, fees_out, own=({}, {}), handed={}):
    """One unfinished or unpaid event -> {"class": "pending" | "held" | "paid" | "unknown", ...}; amounts in the asset's scale D.
    own: own_payouts(); handed: own_handouts(). A pending event whose payout is not known has "unread", why, and "leaves", what its payout takes out of the balance.
    paid: stopped, but its payout is confirmed and nothing of it is owed any more. Like a completed event it is in no figure."""
    amt, fees = to_int(e["amount"], "event amount"), to_int(e["bridgeFee"], "bridgeFee") + to_int(e["networkFee"], "networkFee")
    out = {"id": int(e["id"]), "event_id": e["eventId"], "from": e["fromChain"], "to": e["toChain"],
           "source_tx": e["sourceTxId"], "payment_tx": e.get("paymentTxId") or None, "since": stamp(int(e["timestamp"]))}
    lt = e.get("lockToken") or {}
    a = assets.get(by_token.get((e["fromChain"], norm(lt.get("id") or ""))))
    if a is None or e["toChain"] not in a["chains"]:
        return out | {"class": "unknown", "asset": None, "note": "the event names no token of the release token map"}
    # event amounts are in the asset's coarsest scale; checked on chain for ETH, DOGE, BTC, FIRO, ERG, HNS
    if lt.get("significantDecimal") != a["S"]:
        return out | {"class": "unknown", "asset": a["key"],
                      "note": f"event scale {lt.get('significantDecimal')!r}, the token map says {a['S']}"}
    home = a["home"]
    out |= {"asset": a["key"], "amount": scale(amt, a["S"], a["D"]), "note": "",
            "kind": "deposit" if e["fromChain"] == home else "return" if e["toChain"] == home else "move"}
    out["owed"], tx = out["amount"], handed.get(out["id"])
    gone = f"fees handed out on Ergo ({tx}), Rosen's list names no hand-out yet"
    out |= {"own_handout": tx} if tx else {}
    if closed_unpaid(e):
        return out | {"class": "held", "note": "marked COMPLETED, but no payout transaction is recorded"}
    stopped = events_mod.own_status(e) is not None      # a status of its own, such as Invalid or Seized
    if stopped and not (out["payment_tx"] and seen.get(out["id"]) is not False):       # None: it could not be looked for, see below
        payout = "; the API names a payout transaction, which is not confirmed on chain" if out["payment_tx"] else "; the API names no payout transaction"
        return out | {"class": "held", "note": events_mod.status_in_full(e) + payout, "short_note": events_mod.status_text(e) + payout}
    if out["payment_tx"]:
        paid = seen.get(out["id"])
        if paid:
            # on Ergo one transaction does both; elsewhere the fees leave in a second transaction, on Ergo
            out["owed"] = 0 if e["toChain"] == "ergo" or fees_out.get(out["id"]) or tx else scale(fees, a["S"], a["D"])
            out["note"] = (f"payout confirmed on chain, {gone}" if tx else
                           "payout confirmed on chain, fees not yet handed out" if out["owed"] else "payout and fees confirmed on chain")
            if stopped:
                out["note"] = f"{events_mod.status_in_full(e)}; {out['note']}"
                if not out["owed"]:
                    return out | {"class": "paid"}
        elif paid is False:
            out["note"] = "payout recorded, not confirmed on chain; counted " + ("without the fees" if tx else "in full")
        else:  # paid or not, nobody can say what is still owed: the asset is not read
            out["note"] = out["problem"] = f"payout to {e['toChain']} cannot be confirmed: that chain's history cannot be read"
    elif amt <= fees and not e.get("triggerTxId"):
        return out | {"class": "held", "note": "amount does not cover the fees: cannot be released"}
    elif out["id"] in own[0]:
        units, out["own_payout"] = own[0][out["id"]]
        less = max(0, amt - fees - units)  # never more than is due, so what was paid too much shows as a fall
        out["owed"] = 0 if e["toChain"] == "ergo" or tx else scale(fees + less, a["S"], a["D"])
        out["note"] = (f"payout found on chain by our own reader ({out['own_payout']}), Rosen's list names none yet; "
                       + ("the same transaction hands out the fees" if e["toChain"] == "ergo" else gone if tx else "fees not yet handed out")
                       + (f"; it paid {text(scale(less, a['S'], a['D']), a['D'])} less than is due, and that is {'not' if tx else 'still'} counted as owed"
                          if less and e["toChain"] != "ergo" else ""))
    if tx and not (out["payment_tx"] and seen.get(out["id"])) and out["id"] not in own[0]:
        # the word of our own table takes the fees off, never what is due to the user
        out["owed"] = scale(max(0, amt - fees), a["S"], a["D"])
        out["note"] = f"{out['note']}; {gone}" if out["note"] else gone
    if out["id"] in own[1] and not (out["payment_tx"] and seen.get(out["id"]) is not None):
        # what classify() takes off "owed" once the payout is known
        out |= {"unread": own[1][out["id"]], "leaves": scale(amt if e["toChain"] == "ergo" else max(0, amt - fees), a["S"], a["D"])}
    return out | {"class": "pending"}


def left_reserve(chain, tx, book):
    """Native coin that left the lock and cold wallets in one transaction, the chain fee included if they paid it."""
    mine = lambda rows: sum(x["amount"] for x in rows if book.reserve(chain, x["address"]))
    fee = tx["fee"] or 0 if chain in payouts.EVM and tx.get("sent_by_addr") else 0  # elsewhere the inputs hold the fee
    return mine(tx["inputs"]) - mine(tx["outputs"]) + (fee if any(book.reserve(chain, x["address"]) for x in tx["inputs"]) else 0)


def payout_cost(chain, tx, row, e, book):
    """(measured cost of a matched payout, part of it paid above what was due), in the coin's smallest unit."""
    due, out = payouts.Due(e, book), left_reserve(chain, tx, book)
    if due.token is not None:
        return out, max(0, (row["native_paid"] or 0) - due.minimum)
    fees = row["fees_taken"] if row["fees_taken"] is not None else row["fees_declared"]
    fees = sum(fees.values()) * due.scale
    # on Ergo the same transaction hands out the fees, so the whole amount of the event leaves
    return out - (due.amount if chain == "ergo" else due.amount - fees), max(0, row["paid"] - due.extra - (due.amount - fees))


def blocked_cost(chain, tx, row, e, book):
    """What a matched payout took that earns nothing: what left the reserve, less what was due to the event if that is known."""
    if set(row["alarms"]) & NOTHING_DUE:
        return left_reserve(chain, tx, book)
    try:
        return payout_cost(chain, tx, row, e, book)[0]
    except (payouts.Unknown, KeyError):
        return left_reserve(chain, tx, book)


def paid_units(row, e, book):
    """What a matched payout sent to the recipient, in units of the event; 0 if it is not known."""
    due = payouts.Due(e, book)
    return ((row.get("paid") or 0) - due.extra) // due.scale


def blocking(row, kept=COST_ALARMS_KEPT):
    return sorted(set(row["alarms"]) - kept)


def payouts_found(checked, events, book):
    """{event id: (units paid out, (transaction, its time, the rule that matched it))} of the payouts that our own readers found, on
    any chain, with no alarm that puts them in doubt. One that the payout check holds back with a note is among them."""
    return {r["event"]["id"]: (paid_units(r, events[r["event"]["id"]], book), (r["txid"], seconds(r["time"].replace(" ", "T") + "Z"), r["rule"]))
            for c in checked.values() for r in c["rows"] if r["class"] == "matched" and r["time"] != "unconfirmed" and not blocking(r)}


def unread_with_coin(chain, not_covered, chains, held):
    """Why nothing may be allowed for although the lock wallet was read, or None: a cold wallet that was not read and holds coin now,
    or held some in an earlier run file with this baseline. A wallet whose balance is not known counts as one that holds coin."""
    native = chains[chain].get("native", {})
    for role, address, why in not_covered:
        if role in payouts.RESERVE and (native.get(address, 1) or address in held):
            return f"{role} wallet {address} holds coin, or did at an earlier run, and its spends were not read: {why}"
    return None


def trigger_table(rows=(), error=None, scanned_to=None, reach=None, reach_is=BLOCK_TIME, gap=None, wait_h=None, only=None):
    """Our own trigger table as the allowance uses it. reach: the time it is read to; reach_is: what that is the time of; gap: why a
    trigger may be missing from it, by its own account; asked: the event ids that were looked up; only: in a replay, the ids the saved
    run looked up, for no others is it known whether they have a trigger."""
    by_event = {}
    for t in rows:
        by_event.setdefault(t["event"], []).append(t)
    return {"error": error, "scanned_to": scanned_to, "reach": reach, "reach_is": reach_is, "gap": gap,
            "wait_h": TRIGGER_WAIT_H if wait_h is None else wait_h, "rows": by_event, "asked": set(), "only": only}


def load_table(folder):
    """ergo_scan.load() under its lock. While another run holds the lock, ask again for some minutes."""
    for left in reversed(range(TABLE_TRIES)):
        held = ergo_scan.lock()
        try:
            held.__enter__()
        except BadReply:
            if not left:
                raise
            _http._sleep(TABLE_PAUSE)
            continue
        try:
            return ergo_scan.load(folder)
        finally:
            held.__exit__(None, None, None)


def read_triggers():
    """The trigger table of today. Never raises: one that is missing, or fails its own check, comes back with "error" set."""
    folder = STATE / "ergo-scan"
    try:
        table = load_table(folder)
        meta, rows = table["meta"], list(table["triggers"].values())
        top, reach, reach_is = meta["scanned_to"], meta.get("scanned_to_time"), BLOCK_TIME
        need(type(top) is int, f"scanned_to is {top!r}")
        if reach is None:  # the newest trigger is older than the last block read: too early, never too late
            reach, reach_is = max((t["time"] for t in rows if t["height"] <= top and t["time"] is not None), default=None), NEWEST_TRIGGER
        need(type(reach) is int and 0 < reach <= seconds(meta["read_to"]) + 3600, f"the time it is read to is {reach!r}")
        # a block can carry a time a little after the read; what came after the read is not in the table
        return trigger_table(rows, scanned_to=top, reach=min(reach, seconds(meta["read_to"])), reach_is=reach_is, gap=table_gap(table))
    except Exception as e:  # whatever is wrong with it, it proves nothing
        try:
            top = json.loads((folder / "meta.json").read_text())["scanned_to"]
        except (OSError, ValueError, KeyError, TypeError):
            top = "not known"
        return trigger_table(error=f"the trigger table (height {top}) cannot be used, {RUN_SCAN}: {error_text(e)}"[:300])


def table_gap(table):
    """Why a trigger can be missing from the table although the scan reached it, or None. The scan itself lists both."""
    unknown = len(table["meta"].get("unknown_contracts") or {})
    unread = sum(r["kind"] == "trigger" and r["readable"] is False for r in table["rejected"].values())
    what = " and ".join([plural(unknown, "contract") + " it does not know"] * bool(unknown) + [plural(unread, "unreadable trigger")] * bool(unread))
    return f"the trigger scan found {what}, so an event without a trigger in our own table may still have one" if what else None


def reach_text(table):
    """How far the table reaches. The time of the newest trigger is not that of the height, so the two are not shown together."""
    if table["reach_is"] == BLOCK_TIME:
        return f"read from Ergo to height {table['scanned_to']}, {stamp(table['reach'])}"
    return f"newest trigger of {stamp(table['reach'])}"


def table_doc(table):
    """What a run folder keeps of the table: how far it reaches, the ids looked up, and their rows."""
    return {k: table[k] for k in ("error", "scanned_to", "reach", "reach_is", "gap", "wait_h")} | {
        "asked": sorted(table["asked"]), "rows": [t for i in sorted(table["asked"]) for t in table["rows"].get(i, ())]}


def saved_table(d):
    # a run saved before the two kinds of time were told apart had that of the newest trigger
    return trigger_table(d["rows"], d["error"], d["scanned_to"], d["reach"], d.get("reach_is", NEWEST_TRIGGER), d.get("gap"), d["wait_h"], set(d["asked"]))


def trigger_differs(t, e, book, reach, payout, handout=None):
    """Where one trigger does not bear out the event of the list, or the transactions we found for it, or None.
    payout: (id, time, rule of the match) of the payout our readers found; handout: (id, time) of the transaction that hands out the
    fees, if that is what is judged."""
    payment, paid_at, rule = payout
    due, show = payouts.Due(e, book), lambda x: ascii(str(x))[1:-1][:80]  # a stranger can write any text into a trigger
    for what, ours, listed in (("target chain", t["to"], e["toChain"]), ("recipient", t["to_address"], e["toAddress"]),
                               ("amount", int(t["amount"]), int(e["amount"])), ("bridge fee", int(t["bridge_fee"]), int(e["bridgeFee"])),
                               ("network fee", int(t["network_fee"]), int(e["networkFee"]))):
        if ours != listed:
            return f"its trigger has another {what}: {show(ours)} on Ergo, {show(listed)} in the event list"
    token = due.token or payouts.NATIVE[due.chain]
    if payouts.norm(t["target_token"]) not in {token, payouts.LEGACY.get((due.chain, token), token)}:
        return f"its trigger has another target token: {show(t['target_token'])} on Ergo, {show(token)} by the event list"
    s = t["spent"]
    if not s:
        # elsewhere the payout is made before the reward transaction; these two are that transaction, on the chain and clock of the table
        spent_at = handout[1] if handout else paid_at if due.chain == "ergo" else None
        return "our table shows the trigger unspent after this transaction" if spent_at is not None and spent_at <= reach else None
    if s["kind"] != "reward":
        return f"its trigger was spent by {show(s['tx'])}, which is no reward transaction ({show(s['kind'])})"
    # written empty, the payment is the reward transaction itself, and so it is for every transfer to Ergo
    named = s["payment"] or (s["tx"] if s["payment"] == "" or due.chain == "ergo" else None)
    # with call data the lock wallet itself named the event; the reward can then name the id of the event list, which need not be the one on chain
    listed = rule == "call-data" and named is not None and bare(named) == bare(e["paymentTxId"])
    if named is None or bare(named) != bare(payment) and not listed:
        return f"the reward transaction of its trigger names {'no payment' if named is None else 'another payment, ' + show(named)}"
    if handout and s["tx"] != handout[0]:
        return f"its trigger was spent by another transaction, {show(s['tx'])}"
    return None


def trigger_doubt(table, e, book, run_at, payout, handout=None):
    """(EARNS, AHEAD, REFUSED or NOT_KNOWN; why, for the last two) of an event by our own trigger table. payout, handout: as in
    trigger_differs(); run_at: when the run read the chains. NOT_KNOWN: the table does not say whether the event has a trigger."""
    try:
        event = ergo_scan.event_id(e["sourceTxId"])
    except (AttributeError, KeyError):
        event = None
    if event is None or event != bare(e["eventId"]):
        return REFUSED, "the event id in the list is not that of its source transaction"
    if table["error"]:
        return NOT_KNOWN, table["error"]
    if table["only"] is not None and event not in table["only"]:
        return NOT_KNOWN, f"this saved run does not say whether event {e['id']} has a trigger"
    table["asked"].add(event)
    rows = table["rows"].get(event, ())
    if rows:
        doubts = [trigger_differs(t, e, book, table["reach"], payout, handout) for t in rows]
        return (EARNS, None) if None in doubts else (REFUSED, doubts[0])
    if table["gap"]:
        return NOT_KNOWN, table["gap"]
    paid_at, wait = payout[1], table["wait_h"] * 3600
    if paid_at <= table["reach"] - CLOCK_LAG_H.get(e["toChain"], 0) * 3600:
        return REFUSED, f"no trigger in our own table for this event, the table is read to height {table['scanned_to']}"
    # only the time of a block says how old the table is: with that of the newest trigger the scan may have been made just now
    if table["reach_is"] == BLOCK_TIME and run_at - table["reach"] > wait:
        return NOT_KNOWN, f"our own trigger table, {reach_text(table)}, is too old for this run, read to {stamp(run_at)}: {RUN_SCAN}"
    if paid_at - table["reach"] > wait:
        return NOT_KNOWN, f"payout {payout[0]} of {stamp(paid_at)} has no trigger in our own table, {reach_text(table)}: {RUN_SCAN}"
    return AHEAD, None


def running_costs(a, snap, wallets, assets, b):
    """What the payouts on the asset's home chain since its baseline cost in its coin. None for an asset that has no allowance:
    a token, or a coin without a usable baseline. With "error" set, nothing is allowed; if the spends were judged all the same, those
    that are refused whatever the reason of the error are still in "refused"."""
    chain = a["home"]
    if not a["coin"] or chain not in COST_LIMIT or not b or b["decimals"] != a["D"]:
        return None
    dec, (since, block) = a["chains"][chain]["decimals"], counted_from(b)
    up = lambda raw: scale(raw, dec, a["D"])
    beside, fee = COST_LIMIT[chain]
    out = {"error": None, "since": b["accepted"], "read_at": None, "allowed": 0, "limit": up(beside + fee), "move_limit": up(fee),
           "handout_limit": up(ERGO_FEE_BOXES + fee) if chain == "ergo" else None}
    histories = snap.get("histories", {})
    h = histories.get(chain)
    clean = lambda why: str(why).replace(f"{ROOT}/", "").replace(str(ROOT), "the repo root")[:300]
    if h is None:
        return out | {"error": "no payout history in this run"}
    out["read_at"] = h["read_at"]
    if h["from"] > since:
        return out | {"error": f"the payout history starts at {stamp(h['from'])}, after the baseline"}
    table = snap.get("triggers") or trigger_table(error="this run has no trigger table")
    if not table["error"]:
        out |= {"table_height": table["scanned_to"], "table_reach": stamp(table["reach"]), "table_reach_is": table["reach_is"]}
    try:
        book, events = book_of(wallets, assets), {e["id"]: e for e in snap["events"]}
        # fees really taken: only from the Ergo history already read, no request is made here
        source = payouts.reward_source(histories, book)
        # the rows of the days before the count are kept: they show what was already paid. ERG needs the payouts on every chain
        done = {c: payouts.run([c], histories, snap["events"], book, histories[c]["from"], histories[c]["from"], lambda e, ask: source(e, False),
                               as_of=reading_time(snap))[c]
                for c in (histories if chain == "ergo" else [chain])}
        checked = done[chain]
        lock = next((why for role, _, why in checked["not_covered"] if role == "lock"), None)
        if lock or not checked["covered"]:
            return out | {"error": clean(lock or checked["not_covered"][0][2]), "chain_not_read": True}
        held = (snap.get("marks") or {}).get("held", {}).get(a["key"], ())
        cold = unread_with_coin(chain, checked["not_covered"], snap["chains"], held)
        if cold:
            return out | {"error": clean(cold), "chain_not_read": True}
        txs = {t["txid"]: t for t in payouts.merge(h["spends"])}
        counts = lambda tx: tx["height"] > block if block and tx["height"] else tx["time"] >= since
        run_at, listed = seconds(snap.get("read_to") or h["read_at"]), collections.Counter(bare(e["eventId"]) for e in events.values())
        doubt = lambda e, *more: (REFUSED, "the event list has this event id more than once") if listed[bare(e["eventId"])] > 1 else (
            trigger_doubt(table, e, book, run_at, *more))
        unread = {c for c, x in done.items() if not x["covered"] or any(role == "lock" for role, _, _ in x["not_covered"])}
        found = add_up(chain, checked["rows"], txs, events, book, snap["chains"][chain].get("at") or {}, counts, payouts_found(done, events, book), doubt, unread)
    except Exception as e:  # whatever it was, nothing was measured
        return out | {"error": clean(error_text(e))}
    for k in ("measured", "allowed", "payout_cost", "move_cost", "handout_cost", "highest", "refused_total", "ceilings", "cap", "not_looked_for"):
        found[k] = found[k] if found[k] is None else up(found[k])
    found["refused"] = [x | {"raw": up(x["raw"])} for x in found["refused"]]
    error, more = table["error"] or next(iter(found.pop("unresolved")), None), found.pop("not_looked_for")
    chains = found.pop("chains_not_read")
    if error:
        return out | {"error": error, "refused": found["refused"], "refused_total": found["refused_total"]}
    if chains:      # the table answers for everything else, so all that is open is whether these payouts were made
        return out | {"error": f"the history of {', '.join(sorted(chains))} was not read, so nobody looked for the payouts behind some fee hand-outs", "chain_not_read": True,
                      "allowed_if_paid": found["allowed"] + more, "refused": found["refused"], "refused_total": found["refused_total"]}
    return out | found | {"unread": [f"{role} wallet {address}: {clean(why)}" for role, address, why in checked["not_covered"]]}


def why_not_earned(row, paid_before, counted):
    """Why a matched payout earns nothing, whatever the trigger table says, or None."""
    if blocking(row):
        return ", ".join(blocking(row))
    if bare(row["event"]["eventId"]) in paid_before:
        return "the event was already paid before the count starts"
    if bare(row["event"]["eventId"]) in counted:
        return "another payout of the same trigger was already counted"
    return None


def add_up(chain, rows, txs, events, book, at, counts, found, doubt, unread=()):
    """The measured and the allowed cost of the classified spends, oldest first, in the coin's smallest unit.
    counts(tx): is it after the baseline. found: payouts_found(). doubt(event, payout, hand-out): trigger_doubt().
    unresolved: why, for each spend of which the table does not say what it earns. Such a spend is in no other figure.
    unread: the chains whose history was not read. A fee hand-out for a payout there that was not found is in no figure either: its chain is in
    chains_not_read, and what it earns if the payout was made is in not_looked_for."""
    beside, fee = COST_LIMIT[chain]
    out = {"payouts": 0, "moves": 0, "handouts": 0, "fees_seen": 0, "measured": 0, "allowed": 0, "payout_cost": 0, "move_cost": 0,
           "handout_cost": 0, "highest": 0, "refused": [], "refused_total": 0, "cap": None, "ahead": 0, "ahead_handouts": 0, "unresolved": [],
           "chains_not_read": set(), "not_looked_for": 0}
    # on the EVM chains the balances are those of a block a little behind the newest
    in_balance = lambda tx: tx["confirmed"] and not (at.get("block") and tx["height"] and tx["height"] > at["block"])
    now = [r for r in rows if in_balance(txs[r["txid"]]) and counts(txs[r["txid"]])]
    before = [r for r in rows if r["event"] and in_balance(txs[r["txid"]]) and not counts(txs[r["txid"]])]
    # by the event id, which is what the trigger has: one trigger bears out one payout and one fee hand-out
    paid_before = {bare(r["event"]["eventId"]) for r in before if r["class"] == "matched" or "DUPLICATE PAYOUT" in r["alarms"]}
    handed, counted, answers = {bare(r["event"]["eventId"]) for r in before if r["class"] == "reward"}, set(), {}
    for r in now:
        if r["class"] == "matched":
            answer, why = REFUSED, why_not_earned(r, paid_before, counted)
            if why is None:
                answer, why = doubt(events[r["event"]["id"]], (r["txid"], txs[r["txid"]]["time"], r["rule"]))
            answers[r["txid"]] = answer, why
            out["ahead"] += answer == AHEAD
            if answer in (EARNS, AHEAD):
                counted.add(bare(r["event"]["eventId"]))
    # an unresolved payout may be a good one: it raises the limits, so that what is refused by them is refused in any case
    good_payouts = sum(answer != REFUSED for answer, _ in answers.values())
    if chain in PAYOUT_FEE_HIGHEST:
        most = SUM_MULTIPLE * PAYOUT_FEE_HIGHEST[chain]
        # the moves share it; the one move that is allowed without a payout adds one fee
        out["cap"] = good_payouts * (beside + most) + (most if any(r["class"] == "internal" for r in now) else 0)

    def refuse(tx, raw, why):
        if raw > 0:
            out["refused"].append({"txid": tx["txid"], "time": stamp(tx["time"]), "raw": raw, "why": why})
            out["refused_total"] += raw

    def earn(tx, cost, over, limit, what):
        """Book one ordinary cost: allowed up to the limit and to what the cap on the sum has left, the rest is refused."""
        cost = max(0, cost)
        one = min(max(0, cost - over), limit)
        good = one if out["cap"] is None else min(one, out["cap"] - out["allowed"])
        out["measured"] += cost
        out["allowed"] += good
        out["highest"] = max(out["highest"], cost)
        refuse(tx, cost - good, f"{what} cost more than the ceiling, or paid more than was due" if good == one else
               f"{what}: the sum of the costs is above its cap")
        return cost
    # no more moves than payouts, plus one: a move is tied to no event, so nothing else bounds how many there are
    moves_left = 1 + good_payouts
    for r in now:
        tx, e = txs[r["txid"]], r["event"] and events[r["event"]["id"]]
        answer, why = answers.get(r["txid"], (None, None))
        if answer == NOT_KNOWN:
            out["unresolved"].append(why)
        elif answer in (EARNS, AHEAD):
            cost, over = payout_cost(chain, tx, r, e, book)
            out["payouts"] += 1
            out["fees_seen"] += r["fees_taken"] is not None
            out["payout_cost"] += earn(tx, cost, over, beside + fee, "payout")
        elif r["class"] == "matched":
            refuse(tx, blocked_cost(chain, tx, r, e, book), why)
        elif r["class"] == "internal" and not blocking(r) and moves_left:
            moves_left -= 1
            out["moves"] += 1
            out["move_cost"] += earn(tx, left_reserve(chain, tx, book), 0, fee, "move")
        elif r["class"] == "reward" and not blocking(r, HANDOUT_ALARMS_KEPT):
            token, _, _, unit = book.asset(e, "ergo")
            paid, payout = found.get(e["id"], (0, None))
            taken, declared = sum(r["fees_taken"].values()), sum(r["fees_declared"].values())
            # the event leaves for fees what was declared, or more if the payout our readers found was smaller by that much
            left = max(declared, int(e["amount"]) - paid) if e["id"] in found else declared
            over = max(0, taken - left) * unit if token is None else 0
            cost = left_reserve(chain, tx, book) - (taken * unit - over if token is None else 0)
            if e["id"] not in found and e["toChain"] in unread and bare(e["eventId"]) not in handed:
                handed.add(bare(e["eventId"]))
                out["chains_not_read"].add(e["toChain"])
                out["not_looked_for"] += min(max(0, cost - over), ERGO_FEE_BOXES + fee) if FEE_HANDOUTS_EARN else 0
                continue
            if e["id"] not in found:
                refuse(tx, cost, "fee hand-out of an event whose payout our readers did not find")
                continue
            answer, why = (REFUSED, "another fee hand-out of the same trigger was already counted") if bare(e["eventId"]) in handed else (
                doubt(e, payout, (tx["txid"], tx["time"])))
            if answer == NOT_KNOWN:
                out["unresolved"].append(why)
                continue
            if answer == REFUSED:
                refuse(tx, cost, f"fee hand-out: {why}")
                continue
            handed.add(bare(e["eventId"]))
            out["ahead_handouts"] += answer == AHEAD and FEE_HANDOUTS_EARN
            out["handouts"] += 1
            out["handout_cost"] += max(0, cost)
            if FEE_HANDOUTS_EARN:
                earn(tx, cost, over, ERGO_FEE_BOXES + fee, "fee hand-out")
        else:
            refuse(tx, left_reserve(chain, tx, book), ", ".join(blocking(r, HANDOUT_ALARMS_KEPT if r["class"] == "reward" else COST_ALARMS_KEPT))
                   or ("more moves than payouts" if r["class"] == "internal" else f"not the payout of an event ({r['class']})"))
    out["ceilings"] = out["payouts"] * (beside + fee) + out["moves"] * fee + (out["handouts"] * (ERGO_FEE_BOXES + fee) if FEE_HANDOUTS_EARN else 0)
    return out


def explained(r, b, d):
    """Is this shortfall the one whose cause the baseline has as established? Only `true` counts, not "partly". The baseline
    must itself be short by more than d, the dust in force: a reason for less does not explain a shortfall. A balance that
    has fallen by more than dust since then is not explained by that reason. After an unexplained rise the status balance is
    the baseline balance, so an explained shortfall stays explained, at the size it had, and the rise alarms. The part of a fall
    that measured running costs explain (r["fall_allowed"]) does not end the explanation."""
    return (bool(b) and b.get("cause_established") is True and b["decimals"] == r["D"]
            and b["balance"] < -d and r["status_balance"] + r["fall_allowed"] >= b["balance"] - d)


def status_at(r, balance, held):
    """The status a balance gives, before any explanation of a shortfall."""
    d = 0 if NO_CUSTODY_IS_SHORT and r["custody"] == 0 and r["circulating"] + r["pending_total"] > 0 else r["dust"]
    return (SHORT if balance < -d else UNRESOLVED if balance - held < -d else IN_FLIGHT if r["pending"] else
            NOTHING if r["custody"] == 0 and r["circulating"] == 0 else COVERED), d


def split_fall(r, b):
    """The fall since the baseline, the part the allowance covers, and what is left of it."""
    r["fall"] = b["balance"] - r["balance"] if b and b["decimals"] == r["D"] and r["balance"] < b["balance"] else 0
    r["fall_allowed"] = min(r["fall"], r["costs"]["allowed"]) if r["costs"] else 0
    r["fall_left"] = r["fall"] - r["fall_allowed"]
    # the rest is signed: receipts make it negative. Above the lowest rest of the earlier runs, something left that no cost explains
    r["rest"] = b["balance"] - r["balance"] - r["costs"]["allowed"] if r["costs"] else None
    r["gap"] = max(0, r["rest"] - r["mark"]["raw"]) if r["costs"] and r.get("mark") else 0
    # what may be a payout in flight that nobody could look for, and what is left when all of these are taken to be paid
    most, r["room"] = max(r["fall_left"], r["gap"]), sum(x["leaves"] for x in unread_payouts(r))
    # only what fell since the last run that could look may be such a payout: what was lower then was no payout in flight
    r["not_checked"] = min(most, r["room"], max(0, last_level(r, b) - r["balance"])) if most > r["dust"] else 0
    r["beyond"] = most - r["not_checked"]


def last_level(r, b):
    """The balance in the last run that could look for every payout, if it was read since the baseline was accepted, else that of the baseline."""
    p = r.get("previous")
    return p["raw"] if p and p["decimals"] == r["D"] and p["read_to"] >= b["accepted"] else b["balance"]


def unread_payouts(r):
    """The transfers in flight of which nobody can say whether they were paid."""
    return [x for x in r.get("pending", ()) if x.get("unread")]


def fell(r):
    """Has more than dust left that neither the allowance nor a payout in flight that could not be looked for covers, since the baseline or
    since an earlier run."""
    return r["beyond"] > r["dust"]


def fall_not_checked(r):
    """Is this a fall that running costs can explain, and nobody can say whether they do because a history was not read? Then it is no alarm: the
    line about the running costs says that it was not checked. A larger fall is an alarm, whatever was not read."""
    c, last = r["costs"], r.get("last_measured")
    if not c or not c.get("chain_not_read"):
        return False
    if "allowed_if_paid" in c:      # the coin's own history was read: only these payouts were not looked for
        rest = r["rest"] - r["not_checked"] - c["allowed_if_paid"]
        return rest <= r["dust"] and (not r["mark"] or rest - r["mark"]["raw"] <= r["dust"])
    # nothing is allowed for, so the rest is the whole fall since the baseline
    return bool(last) and not last["fell"] and r["rest"] - r["not_checked"] <= last["fall"] + c["limit"] + r["dust"]


def refused_beyond_dust(r):
    return bool(r["costs"]) and r["costs"].get("refused_total", 0) > r["dust"]


def settle(r, base, mark=None):
    """The status of an asset whose figures were all read, from its balance, the baseline and the deposits not paid out.
    With such deposits above dust in custody that the baseline does not already count, a shortfall is not "explained": they can hide a new loss.
    mark: the lowest rest of the earlier runs with this baseline, from read_marks(). A shortfall above it is not "explained"."""
    r["mark"] = mark
    b, d, held = base["assets"].get(r["asset"]), r["dust"], held_back_in_custody(r, base)
    r["rise"] = r["balance"] - b["balance"] if b and b["decimals"] == r["D"] and r["balance"] - b["balance"] > d else 0
    split_fall(r, b)
    # an unexplained rise may not improve the verdict: the status is taken from the baseline balance while it stands
    # nor may a fall that was not checked make it worse: it is taken as if those payouts were made, and never better than at the baseline
    r["status_balance"] = r["balance"] - r["rise"] + min(r["not_checked"], r["fall_left"])
    r["if_owed"] = r["status_balance"] - held
    r["status"], d = status_at(r, r["status_balance"], held)
    # a fall that takes the asset to a worse status is no ordinary running cost, whatever it is made of
    r["status_worse"] = bool(r["fall"]) and WORST_FIRST.index(VERDICTS[r["status"]]) < WORST_FIRST.index(
        VERDICTS[status_at(r, b["balance"], held)[0]])
    if r["status"] == SHORT and held_not_in_baseline(r, base) <= r["dust"] and r["gap"] - r["not_checked"] <= r["dust"] and explained(r, b, d):
        r["status"] = SHORT_EXPLAINED
    r["within_dust"] = r["status"] in (COVERED, IN_FLIGHT) and r["status_balance"] < 0


def dust_units(r):
    """How many units of the asset's coarsest scale its balance is below zero, rounded up."""
    return -(r["status_balance"] // 10 ** (r["D"] - r["S"]))


def shown(status, within_dust=False):
    """The words a reader sees for a status. The statuses themselves are values in the files and do not change."""
    if status == IN_FLIGHT:
        return "balanced, transfers in flight"
    return TX_FEES if status == SHORT_EXPLAINED or within_dust else "balanced" if status == COVERED else status


def label(r):
    # no units for a coin in flight: they would read as the amount in flight
    return shown(r["status"], r.get("within_dust")) + (f": {plural(dust_units(r), 'unit')}" if r.get("within_dust") and r["status"] == COVERED else "")


def if_owed_line(r, base):
    ids = [str(x["id"]) for x in r["held_back"] if deposit_in_custody(x, base) is not False]
    return (f"short {text(-r['if_owed'], r['D'])} if {'event' if len(ids) == 1 else 'events'} {', '.join(ids)} "
            f"{'is' if len(ids) == 1 else 'are'} owed")


def compute(snap, assets, by_token, wallets, base):
    """Every asset's figures from one snapshot. Never turns an unread figure into a number."""
    chains, on, handed = snap["chains"], lambda c: [w for w in wallets if w["chain"] == c], own_handouts(snap, wallets, assets)
    paid = snap | {"events": with_handouts(snap["events"], handed)}  # what the payout check judges
    own = own_payouts(paid, wallets, assets)
    classified = [classify(e, assets, by_token, snap["payout_seen"], snap.get("fees_seen", {}), own, handed) for e in snap["events"]
                  if not events_mod.finished(e) or closed_unpaid(e)]
    unknown = [x for x in classified if x["class"] == "unknown" and x["asset"] is None]
    doubt = {}  # {asset key or home chain: [why its figures cannot be trusted]}
    for x in unknown:
        for c in {x["from"], x["to"]}:
            doubt.setdefault(c, []).append(f"event {x['id']} from {x['from']} to {x['to']} names no known token and may be this asset's")
    for e in snap["events"]:
        if int(e["id"]) in snap.get("events_changed", ()):
            key = by_token.get((e["fromChain"], norm((e.get("lockToken") or {}).get("id") or "")))
            for k in {key} if key else {e["fromChain"], e["toChain"]}:
                doubt.setdefault(k, []).append(f"event {e['id']} kept changing while the chains were read")
    result = {}
    for key, a in assets.items():
        home, D, tid = a["home"], a["D"], a["chains"][a["home"]]["token"]
        r = {"asset": key, "name": a["name"], "home": home, "token": tid, "D": D, "S": a["S"], "dust": dust(a),
             "coin": a["coin"], "tokens": {(c, norm(v["token"])) for c, v in a["chains"].items()}, "problems": []}
        bad = [c for c in a["chains"] if chains[c]["error"]]
        r["problems"] += [f"{c}: {chains[c]['error']}" for c in bad]
        mine = [x for x in classified if x["asset"] == key]
        r["problems"] += [f"event {x['id']}: {x['note']}" for x in mine if x["class"] == "unknown"]
        r["problems"] += doubt.get(home, []) + doubt.get(key, [])
        r["pending"] = [x for x in mine if x["class"] == "pending"]
        r["problems"] += [f"event {x['id']}: {x['problem']}" for x in r["pending"] if x.get("problem")]
        r["held_back"] = [x for x in mine if x["class"] == "held"]
        api = snap["rosen"].get((home, norm(tid)))
        r["rosen"] = None
        if api:
            if api["sd"] > D:
                r["problems"].append(f"Rosen API scale {api['sd']} is finer than any chain's")
            else:
                # the API rounds each wallet up to its own scale, and sends the amounts as JSON numbers, which its
                # server holds as doubles: above 2^53 the last digits are lost (seen on ETH, BNB, DOGE and GIF)
                rounded = a["chains"][home]["decimals"] > api["sd"]
                slack = 10 ** (D - api["sd"]) * (max(1, api["wallets"]) if rounded else 1)
                lost = scale(api["locked"], api["sd"], D) >> 52 if api["locked"] > 2 ** 53 else 0
                r["rosen"] = {"custody_slack": max(slack, lost), "custody": scale(api["locked"], api["sd"], D), "circulating": scale(api["bridged"], api["sd"], D),
                              "unit": 10 ** (D - api["sd"])}
        if r["problems"]:
            r["status"] = NOT_READ
            result[key] = r
            continue
        home_dec = a["chains"][home]["decimals"]
        bal = lambda w: chains[home]["native"][w["address"]] if a["coin"] else chains[home]["tokens"][w["address"]][tid]
        r["custody_by_wallet"] = [{"address": w["address"], "role": w["role"], "raw": bal(w), "decimals": home_dec}
                                  for w in on(home) if w["role"] in ("lock", "cold")]
        r["custody"] = scale(sum(x["raw"] for x in r["custody_by_wallet"]), home_dec, D)
        r["retired_home"] = [{"address": w["address"], "raw": bal(w), "decimals": home_dec} for w in on(home)
                             if w["role"] == "retired" and bal(w)]
        r["circulating_by_chain"], r["fee_wallets"], r["retired_wrapped"] = {}, {}, {}
        for c, v in a["chains"].items():
            if c == home:
                continue
            supply = chains[c]["supply"][v["token"]]
            held = {w["address"]: chains[c]["tokens"][w["address"]][v["token"]] for w in on(c) if w["bridge_held"]}
            out = supply - sum(held.values())
            if out < 0:
                r["problems"].append(f"{c}: bridge wallets hold more than the token supply")
            r["circulating_by_chain"][c] = {"raw": out, "decimals": v["decimals"], "supply": supply, "held": held,
                                              "hot": next((w["address"] for w in on(c) if w["role"] == "lock"), None)}
            for w in on(c):
                if w["role"] == "retired" and held.get(w["address"]):  # the bridge's own pre-minted stock, not owed
                    r["retired_wrapped"][c] = r["retired_wrapped"].get(c, 0) + scale(held[w["address"]], v["decimals"], D)
                if w["role"] == "fee":
                    r["fee_wallets"][fee_name(w)] = r["fee_wallets"].get(fee_name(w), 0) + scale(
                        chains[c]["tokens"][w["address"]][v["token"]], v["decimals"], D)
        r["fee_wallets_native"] = {fee_name(w): scale(bal(w), home_dec, D) for w in on(home) if w["role"] == "fee"}
        if r["problems"]:
            r["status"] = NOT_READ
            result[key] = r
            continue
        r["circulating"] = sum(scale(x["raw"], x["decimals"], D) for x in r["circulating_by_chain"].values())
        r["pending_total"] = sum(x["owed"] for x in r["pending"])
        r["held_back_total"] = sum(x["amount"] for x in r["held_back"])
        r["fee_total"] = sum(r["fee_wallets"].values())
        r["balance"] = r["custody"] - r["circulating"] - r["pending_total"]
        r["costs"] = running_costs(a, paid, wallets, assets, base["assets"].get(key))
        r["previous"] = (snap.get("previous") or {}).get(key)
        r["unconfirmed_known"] = known_unconfirmed(home, paid, wallets, assets)
        mark = ((snap.get("marks") or {}).get("assets") or {}).get(key)
        # after --accept-baseline the marks of this run belong to the old baseline
        mark = mark if mark and r["costs"] and (mark["since"], mark["decimals"]) == (r["costs"]["since"], r["D"]) else None
        settle(r, base, mark if mark and mark["raw"] is not None else None)
        r["last_measured"] = mark.get("last") if mark else None
        r["marks_known"], r["earlier_runs"] = snap.get("marks") is not None, mark["runs"] if mark else 0
        r["runs_left_out"], r["runs_old_rule"], r["runs_in_flight"] = (mark.get(k, 0) if mark else 0 for k in ("left_out", "old_rule", "in_flight"))
        r["hold_h"] = (snap.get("marks") or {}).get("hold_h", MARK_HOLD_H)
        result[key] = r
    return result, unknown


def ties(r):
    """Does our figure equal the API's at the API's precision? {custody: bool, circulating: bool} or None."""
    if r["status"] == NOT_READ or not r["rosen"]:
        return None
    return {"custody": abs(r["custody"] - r["rosen"]["custody"]) < r["rosen"]["custody_slack"],
            "circulating": abs(r["circulating"] - r["rosen"]["circulating"]) < r["rosen"]["unit"]}


def on_record(r, b):
    """Is the difference from the API the one written in the baseline, to the API's precision?"""
    known = (b or {}).get("rosen_differs")
    return bool(known) and all(abs(r[k] - r["rosen"][k] - known[k]) < r["rosen"]["unit"] for k in ("custody", "circulating"))


def known_unconfirmed(chain, snap, wallets, assets):
    """Ids of the spends on a chain that are not yet in a block and that the payout check, on the histories of this run, finds in order: the payout
    of a transfer on the list, or a move between bridge wallets. Empty if that cannot be said, and then the alarm stands."""
    h = (snap.get("histories") or {}).get(chain)
    if not h:
        return set()
    try:
        if all(t["confirmed"] for t in h["spends"]):
            return set()
        rows = payouts.run([chain], snap["histories"], snap["events"], book_of(wallets, assets), h["from"], h["from"], as_of=reading_time(snap))[chain]["rows"]
    except Exception:  # a part of the history or the event list is missing or odd, or a reference file cannot be read
        return set()
    return {x["txid"] for x in rows if x["time"] == "unconfirmed" and x["class"] in ("matched", "internal") and not x["alarms"]}


def leaving_unconfirmed(r, snap):
    """{txid: units of the asset that left its lock and cold wallets} of all their spends that are not yet in a block, from the histories read in
    this run. None if the history of one of these wallets was not read, if a spend does not say what tokens it moves, or if the payout check
    does not find a spend of the asset in order, or its miner fee is not known."""
    h, held = (snap.get("histories") or {}).get(r["home"]), {norm(w["address"]) for w in r["custody_by_wallet"]}
    if not h or any(norm(address) in held for _, address, _ in h["not_covered"]):
        return None
    mined, out = {t["txid"] for t in h["spends"] if t["confirmed"]}, {}
    for t in payouts.merge([t for t in h["spends"] if not t["confirmed"] and not t["failed"] and t["txid"] not in mined]):
        left = 0
        for sign, entries in ((1, t["inputs"]), (-1, t["outputs"])):
            for x in entries:
                if not r["coin"] and x["tokens"] is None:
                    return None
                if norm(x["address"] or "") in held:
                    left += sign * (x["amount"] if r["coin"] else sum(k["amount"] for k in x["tokens"] if norm(k["token"]) == norm(r["token"])))
        if left:
            if t["txid"] not in r.get("unconfirmed_known", ()) or t["fee"] is None:  # without the fee nobody knows what went to the miner
                return None
            out[t["txid"]] = scale(left, r["custody_by_wallet"][0]["decimals"], r["D"])
    return out


def unconfirmed_line(r, b, snap):
    """The note in place of DIFFERS FROM ROSEN API, or None if the alarm stands. The API can take a spend off custody when it is sent, our readers do
    when it is in a block. So there is no alarm if our custody is the higher one, each spend that is not yet in a block is in order by the payout
    check, and without all of them the two figures would tie, or differ by what is on record. One that fits among others that do not is no
    explanation."""
    over = r["custody"] - r["rosen"]["custody"]
    sent = leaving_unconfirmed(r, snap) if over > 0 else None
    total = sum(sent.values()) if sent else 0
    later = r | {"custody": r["custody"] - total}
    tied = all(ties(later).values())
    if total <= 0 or not (tied or on_record(later, b)):
        return None
    ids = ", ".join(f"{bare(x)[:8]}.." for x in list(sent)[:SPENDS_NAMED]) + (f" and {len(sent) - SPENDS_NAMED} more" if len(sent) > SPENDS_NAMED else "")
    recorded = 0 if tied else b["rosen_differs"]["custody"]
    return (f"{r['asset']}: custody is {text(over, r['D'])} above the Rosen API's figure; "
            + (f"{text(recorded, r['D'])} is the difference on record, and the rest" if recorded else "that")
            + f" is what {plural(len(sent), 'spend')} of the bridge wallets took out that {'was' if len(sent) == 1 else 'were'} not yet in a block when the history was read "
            f"(txid{'' if len(sent) == 1 else 's'} {ids}), so no alarm")


def waiting_line(r, b, snap):
    """unconfirmed_line, and None if the rows of the histories are not as expected: the alarm stands and the run goes on."""
    try:
        return unconfirmed_line(r, b, snap)
    except Exception:
        return None


# ---------------------------------------------------------------- dollars, at the price of now

def asset_of(key, assets):
    """Our asset key (HOME:NAME) for a key of the price table (HOME:TOKEN_ID), or None."""
    home, token = key.split(":", 1) if ":" in key else (key, "")
    return next((k for k, a in assets.items() if a["home"] == home and norm(a["chains"][home]["token"]) == norm(token)), None)


def price_ids(table, assets):
    """({asset key: identifier at the source}, {asset key: why it has none}, [table keys that are no asset of ours]). Such a
    key is skipped: it can give no asset a price. An asset that is in the table twice, or a bad identifier, raises."""
    ids, why, unmapped = {}, {}, []
    for section in ("assets", "no_price"):
        for key, row in table[section].items():
            if key in NOT_BRIDGED:
                continue
            k = asset_of(key, assets)
            if k is None:
                unmapped.append(key)
            elif k in ids or k in why:
                raise ValueError(f"{PRICE_TABLE}: {k} is in it twice")
            elif section == "no_price":
                why[k] = "no price source: " + str(row["reason"])
            elif row["source"] != "defillama" or not re.fullmatch(r"[^\s,/?#%]+", row["id"]):
                raise ValueError(f"{PRICE_TABLE}: {k} has the identifier {row['id']!r} at {row['source']!r}, not one of DefiLlama")
            else:
                ids[k] = row["id"]
    return ids, {k: f"no price source: not in {PRICE_TABLE}" for k in assets if k not in ids and k not in why} | why, sorted(unmapped)


def price_medians(table, assets, now):
    """{asset key: {"median", "days"}} over the table's daily prices of the last 7 days, today's 00:00 UTC point included, for
    the assets that have at least 3 of them. A day the table lists as suspect is not a price."""
    days, out = {stamp(now - i * 86400)[:10] for i in range(PRICE_DAYS)}, {}
    for key, held in table.get("prices", {}).items():
        known = [Decimal(p) for d, p in held.items() if d in days and d not in table.get("suspect", {}).get(key, {})]
        if asset_of(key, assets) and len(known) >= PRICE_MIN_DAYS:
            out[asset_of(key, assets)] = {"median": f"{statistics.median(known):f}", "days": len(known)}
    return out


def no_prices(error):
    return {"read_at": None, "error": error, "found": {}, "why": {}, "unmapped": []}


def one_price(coin, decimals, read_at, past=None):
    """One entry of the source's reply -> {"usd": Decimal, "time": seconds}. Raises BadReply when it may not be used.
    past: the median of its last days; None when too few are held, and the price is then marked as not checked."""
    p, t = coin["price"], to_int(coin["timestamp"], "price time")
    p = p if isinstance(p, Decimal) else Decimal(to_int(p, "price"))
    need(p.is_finite() and p > 0 and -40 < p.adjusted() < 60 and len(p.as_tuple().digits) <= 60, f"price {str(p)[:40]}")
    need(coin.get("decimals", decimals) == decimals, f"the source counts {coin.get('decimals')} decimals, the token map {decimals}")
    need(read_at - t <= PRICE_MAX_AGE_H * 3600, f"price stale: it is from {stamp(t)}, more than {PRICE_MAX_AGE_H} hours before the read")
    need(t - read_at <= 3600, f"price time {stamp(t)} is after the read")
    need(p <= PRICE_MAX_USD, f"price suspect: {p:f} dollars for one token, above the limit of {PRICE_MAX_USD}")
    if past:
        m = Decimal(past["median"])
        need(exact(lambda: p <= PRICE_RATIO * m and PRICE_RATIO * p >= m),
             f"price suspect: {p:f} against a {PRICE_DAYS}-day median of {past['median']} ({past['days']} days held)")
    return {"usd": p, "time": t, "checked": bool(past)}


def read_prices(assets, tape):
    """The current price of every asset that has a source, in one request. Never raises: without prices the run stands.
    What was asked is saved beside the reply, with the medians the prices are checked against, so a replay does not depend on
    the price table of the day it is played."""
    try:
        if tape.replay:
            if not (tape.folder / "prices.json.gz").exists():
                return no_prices("this saved run has no price reply")
            asked = json.loads(tape.load("prices.json.gz"))
        else:
            try:
                table = json.loads((ROOT / PRICE_TABLE).read_text())
                ids, why, unmapped = price_ids(table, assets)
                asked = {"ids": ids, "why": why, "unmapped": unmapped, "medians": price_medians(table, assets, tape.now()), "error": None}
            except Exception as e:
                asked = {"ids": {}, "why": {}, "error": error_text(e, PRICE_TABLE)[:400]}
            tape.save("prices.json.gz", asked)
        if asked["error"]:
            return no_prices(asked["error"])

        def parse(d):
            need(isinstance(d["coins"], dict), "coins: expected an object")
            return d["coins"]
        coins = fetch(PRICE_URL.format(ids=",".join(sorted(set(asked["ids"].values())))), parse)
        out = {"read_at": tape.last, "error": None, "found": {}, "why": dict(asked["why"]), "unmapped": asked.get("unmapped", [])}
        for k, ident in asked["ids"].items():
            if k not in assets:
                continue
            if ident not in coins:
                out["why"][k] = f"the source gave no price for {ident}"
                continue
            try:
                a = assets[k]
                out["found"][k] = one_price(coins[ident], a["chains"][a["home"]]["decimals"], tape.last,
                                            asked.get("medians", {}).get(k)) | {"id": ident}
            except (BadReply, KeyError, TypeError, AttributeError, ValueError, ArithmeticError, OSError) as e:
                out["why"][k] = str(e) if isinstance(e, BadReply) else f"the source's price is malformed ({type(e).__name__}: {e})"[:200]
        return out
    except Exception as e:  # a price is never a reason to lose the reserve figures
        return no_prices(error_text(e)[:400])


def prices_of(snap):
    return snap.get("prices") or no_prices("no price was read")


def why_unpriced(key, prices):
    return f"price not read: {prices['error']}" if prices["error"] else prices["why"].get(key, "no price source")


def exact(f):
    """f() in Decimal arithmetic that raises rather than drop a digit."""
    with localcontext() as c:
        c.prec = 200
        c.traps[Inexact] = True
        return f()


def worth(raw, dec, price):
    """Dollars, exact and not rounded."""
    return exact(lambda: Decimal(raw).scaleb(-dec) * price)


def usd_doc(x, reason=None, unknown=NOT_PRICED):
    """An exact dollar figure -> {"usd": cents as a decimal string, "text"}: the one place that rounds dollars, half up.
    unknown: what the text says when there is no figure."""
    if x is None:
        return {"usd": None, "text": unknown} | ({"reason": reason} if reason else {})
    with localcontext() as c:
        c.prec = 200
        cents = abs(x).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    if x and not cents:
        return {"usd": "0.00", "text": "less than $0.01" + (" below zero" if x < 0 else "")}
    sign = "-" if x < 0 else ""
    return {"usd": f"{sign}{cents:f}", "text": f"{sign}${cents:,f}"}


def figures(r):
    """The raw amounts of an asset that get a dollar value. A shortfall is what the verdict is taken from (status_balance)."""
    return {"custody": r["custody"], "owed": r["circulating"] + r["pending_total"], "balance": r["balance"],
            "fee_wallets": r["fee_total"]} | (
        {"shortfall": -r["status_balance"], "shortfall_explained" if r["status"] == SHORT_EXPLAINED else "shortfall_unexplained":
         -r["status_balance"]} if r["status"] in (SHORT, SHORT_EXPLAINED) else {}) | (
        {"if_owed": r["if_owed"]} if r["status"] == UNRESOLVED else {}) | (
        {"owed_if_retired_not_bridge": sum(r["retired_wrapped"].values())} if r["retired_wrapped"] else {})


def asset_worth(r, prices):
    """{figure: exact dollars}, or None when the asset was not read or has no price."""
    p = prices["found"].get(r["asset"])
    return None if r["status"] == NOT_READ or p is None else {k: worth(v, r["D"], p["usd"]) for k, v in figures(r).items()}


def asset_values(r, prices):
    """The dollar fields of one asset."""
    p, w = prices["found"].get(r["asset"]), asset_worth(r, prices)
    lost = r["status"] == NOT_READ
    why, unknown = "the token amounts were not read" if lost else why_unpriced(r["asset"], prices), NOT_READ if lost else NOT_PRICED
    price = {"usd": f"{p['usd']:f}", "text": f"${p['usd']:,f}", "price_time": stamp(p["time"]), "read_at": stamp(prices["read_at"]),
             "source": PRICE_SOURCE, "id": p["id"], "checked_against_history": p["checked"]} if p else {
             "usd": None, "text": NOT_PRICED, "price_time": None, "read_at": None, "source": None, "id": None, "checked_against_history": None}
    return {"price": price | {"reason": None if p else why_unpriced(r["asset"], prices)}} | {
        f"{k}_value": usd_doc(w and w[k], why, unknown) for k in ("custody", "owed", "balance")} | {
        "shortfall_value": usd_doc(w and w["shortfall"], why) if r["status"] in (SHORT, SHORT_EXPLAINED) else None,
        "retired_wallet_owed_value": usd_doc(w and w["owed_if_retired_not_bridge"], why) if r.get("retired_wrapped") else None}


def total_values(rows, prices, name=lambda r: r["name"]):
    """The dollar totals over a list of assets. Each is a sum of exact figures, rounded once, and names what it leaves out:
    assets without a price, and assets whose amounts were not read. None, not zero, when nothing in it has a price, or when an
    asset that was not read may belong in it. `complete` is false when an amount is missing from it."""
    read = [(r, asset_worth(r, prices)) for r in rows if r["status"] != NOT_READ]
    unread, any_price = sorted(name(r) for r in rows if r["status"] == NOT_READ), any(w for _, w in read)
    out = {}
    for figure, field in (("custody", "custody_value"), ("owed", "owed_value"), ("shortfall", "shortfall_value"),
                          ("shortfall_explained", "shortfall_explained_value"), ("shortfall_unexplained", "shortfall_unexplained_value"),
                          ("if_owed", "unresolved_balance_if_owed_value"), ("fee_wallets", "fee_wallets_owed_value"),
                          ("owed_if_retired_not_bridge", "retired_wallet_owed_value")):
        mine = [(r, w) for r, w in read if figure in figures(r)]
        known = [w[figure] for _, w in mine if w]
        total = exact(lambda: sum(known, Decimal(0))) if known or (any_price and not mine and not unread) else None
        nonzero = sorted(name(r) for r, w in mine if not w and figures(r)[figure])
        out[field] = usd_doc(total, unknown=NOT_READ if unread else NOT_PRICED) | {
            "complete": total is not None and not unread and not nonzero,
            "assets_counted": len(known), "assets_unpriced": len(mine) - len(known),
            "assets_unpriced_names": sorted(name(r) for r, w in mine if not w),
            "assets_unpriced_nonzero_names": nonzero,
            "assets_not_read": len(unread), "assets_not_read_names": unread}
    return out | {"largest_priced": largest_priced(read, prices, name)} | oldest_price(rows, prices, name)


def largest_priced(read, prices, name):
    """The assets with the most dollars in custody, with their share of the dollar total and the price behind it."""
    held = sorted(((w["custody"], r) for r, w in read if w and w["custody"]), key=lambda x: (-x[0], x[1]["asset"]))
    total, out = exact(lambda: sum((x for x, _ in held), Decimal(0))), []
    for x, r in held[:LARGEST]:
        p = prices["found"][r["asset"]]
        with localcontext() as c:
            c.prec = 200
            share = (100 * x / total).quantize(Decimal("0.1"), rounding=ROUND_HALF_UP)
        out.append({"asset": name(r), "custody_value": usd_doc(x), "share_percent": f"{share:f}", "price": f"${p['usd']:,f}",
                    "price_time": stamp(p["time"]), "id": p["id"]})
    return out


def oldest_price(rows, prices, name=lambda r: r["name"]):
    """The oldest price in use for an asset with anything in custody or owed."""
    used = [(prices["found"][r["asset"]]["time"], name(r)) for r in rows if r["status"] != NOT_READ and r["asset"] in prices["found"]
            and (figures(r)["custody"] or figures(r)["owed"])]
    when, who = min(used, default=(None, None))
    return {"oldest_price_time": when and stamp(when), "oldest_price_asset": who}


def value_basis(rows, prices):
    if prices["read_at"] is None:
        return f"{NOT_PRICED}: {prices['error']}"
    oldest = oldest_price(rows, prices)["oldest_price_time"]
    return f"at the price read at {stamp(prices['read_at'])}" + (f" (oldest price from {oldest})" if oldest else "")


def without_history(rows, prices):
    return sorted(r["asset"] for r in rows if not prices["found"].get(r["asset"], {"checked": True})["checked"])


def prices_doc(rows, prices):
    return {"basis": value_basis(rows, prices), "read_at": None if prices["read_at"] is None else stamp(prices["read_at"]), "error": prices["error"],
            "source": PRICE_SOURCE, "identifiers_from": PRICE_TABLE, "max_age_hours": PRICE_MAX_AGE_H,
            "assets_priced": sum(r["asset"] in prices["found"] for r in rows), "priced_without_history": without_history(rows, prices),
            "unmapped_keys": prices["unmapped"], "unpriced": {r["asset"]: why_unpriced(r["asset"], prices) for r in rows if r["asset"] not in prices["found"]}
            } | oldest_price(rows, prices, lambda r: r["asset"])


# ---------------------------------------------------------------- baseline and alarms

class Alarm(str):
    """The text of an alarm, with the chains it is counted under. JSON writes it as plain text.
    The others are what the trigger check made it from, for the short sentence on the page (checks/plain.py)."""
    chains = ()
    about, facts, triggers, more, earlier = None, {}, (), None, False


def alarm(line, *chains):
    a = Alarm(line)
    a.chains = tuple(dict.fromkeys(chains))
    return a


def exit_code(alarms):
    """0 clean, 3 nothing but unexplained rises, 2 anything else."""
    return 0 if not alarms else 3 if all(a.startswith(RISE) for a in alarms) else 2


def load_baseline(path):
    if not path.exists():
        return {"assets": {}, "reviewed_unpaid_events": {}, "reviewed_stuck_events": {}, "history": []}
    b = json.loads(path.read_text())
    b.setdefault("reviewed_stuck_events", {})
    last = {h["asset"]: h["to"] for h in b["history"]}
    for key, x in b["assets"].items():
        if type(x["balance"]) is not int or type(x["decimals"]) is not int or not str(x["reason"]).strip():
            raise ValueError(f"baseline of {key}: needs an integer balance, decimals and a written reason")
        cause = x.get("cause_established")
        if not (cause is None or cause is True or cause is False or cause == "partly"):
            raise ValueError(f"baseline of {key}: cause_established is {cause!r}; it can be true, false, \"partly\" or null")
        if cause is True and not str(x.get("evidence") or "").strip():
            raise ValueError(f"baseline of {key}: cause_established is true, that needs written evidence")
        try:
            seconds(x["accepted"])
        except (KeyError, TypeError, ValueError) as e:
            raise ValueError(f"baseline of {key}: needs the time it was accepted, as 2026-12-24T18:25:41Z") from e
        try:
            start, block = counted_from(x)
            good = start <= seconds(x["accepted"]) and (block is None or type(block) is int and block > 0)
        except (AttributeError, KeyError, TypeError, ValueError):
            good = False
        if not good:
            raise ValueError(f"baseline of {key}: counted_from needs a time not after the acceptance, and a block number or null")
        held = x.get("held_counted", [])
        if type(held) is not list or any(type(i) is not int for i in held):
            raise ValueError(f"baseline of {key}: held_counted is {held!r}; it needs a list of event numbers")
        if key not in last or last[key] != x["balance"]:
            raise ValueError(f"baseline of {key}: the balance {x['balance']} is not the last one in its history "
                             f"({last.get(key)}); it was changed outside --accept-baseline")
    for i, x in b["reviewed_stuck_events"].items():
        if not str(x.get("reason") or "").strip() or not str(x.get("reviewed") or "").strip():
            raise ValueError(f"reviewed_stuck_events {i}: needs a written reason and the date it was reviewed")
    return b


def saved_figure(a, b, x):
    """(raw rest, wallets that held coin, was the allowance measured) of one coin in an earlier run file with the baseline b, or None if
    that run has none. The rest is None if the allowance was not measured: the figure in the file is then too high. It is None, and the
    last part is EARLIER_RULE, if another rule decided what was allowed, or NOT_CHECKED, if a payout in flight may be counted twice in it. Raises ValueError if the figures do not fit together."""
    if (a.get("baseline") or {}).get("accepted") != b["accepted"] or "balance" not in a:
        return None  # another baseline, or the asset was not read
    held = [w["address"] for w in a["custody"]["by_wallet"] if w["raw"]]
    c = a.get("running_costs")
    if c is None:
        return None, held, None  # from before running costs were measured
    figs = [a["baseline"]["balance"], a["balance"], c["allowed"]] + ([c["rest"]] if "rest" in c else [])
    if any(type(f["raw"]) is not int or f["decimals"] != b["decimals"] for f in figs):
        raise ValueError(f"{x}: a figure is no integer, or has other decimals than the baseline")
    recorded, balance, allowed = (f["raw"] for f in figs[:3])
    rest = recorded - balance - allowed
    if c["since"] != b["accepted"] or recorded != b["balance"] or allowed < 0 or figs[-1]["raw"] != rest and "rest" in c or (
            c["fall"]["raw"] != max(0, recorded - balance)):
        raise ValueError(f"{x}: its running costs do not fit its balance and the baseline")
    if c["status"] not in ("measured", NOT_READ):
        raise ValueError(f"{x}: the file does not say whether its running costs were measured")
    if c["status"] == "measured" and c.get("rule") != ALLOWANCE_RULE and any(c.get(k) for k in ("payouts", "fee_hand_outs", "refused_count")):
        return None, held, EARLIER_RULE  # with none of these the two rules give the same rest
    if c["status"] == "measured" and a.get("fall_not_checked"):
        return None, held, NOT_CHECKED
    return (rest, held, True) if c["status"] == "measured" else (None, held, False)


def last_measured(a, b, file, d):
    """What a run with a measured allowance says of the fall since the baseline. fell: more than the dust d was left that no cost explains."""
    left = [(a["running_costs"].get(k) or {}).get("raw") for k in ("not_explained", "above_the_mark")]
    return {"file": file, "fall": b["balance"] - a["balance"]["raw"], "fell": any(x is None or x > d for x in left)}


def held_level(runs):
    """The lowest rest that has held, from the earlier runs of one coin, each {"file", "read_to", "rest"}: {"raw", "from", "to"}, the
    last two being the files it rests on, or None. A run with no measured allowance has the rest None and is left out. A run gives a
    level if there is a run at least MARK_HOLD_H hours after it: the highest rest from the one to the first such other, both included."""
    runs, levels = sorted((x for x in runs if x["rest"] is not None), key=lambda x: (seconds(x["read_to"]), x["file"])), []
    for i, x in enumerate(runs):
        k = next((k for k in range(i, len(runs)) if seconds(runs[k]["read_to"]) >= seconds(x["read_to"]) + MARK_HOLD_H * 3600), None)
        if k is not None:
            levels.append({"raw": max(y["rest"] for y in runs[i:k + 1]), "from": x["file"], "to": runs[k]["file"]})
    return min(levels, key=lambda x: x["raw"], default=None)


def read_marks(folder, name, base, assets):
    """What the earlier run files say of the coins with an allowance, for the run called `name`:
    assets    {asset key: the mark from held_level(), with raw null while no level has held; how many runs were looked at, how
              many of them were left out because the allowance was not measured, and the time of the oldest; last: the newest of them
              with a measured allowance, its fall since the baseline (negative if more came in) and whether it was called a fall}
    held      {asset key: lock and cold wallets that held coin in one of them}
    used      the files a rest was taken from; older: files from before running costs were measured; unread: files in which no coin
              had a measured allowance; other_rule: files in which every measured allowance was by an earlier rule
    unusable  [[file, why]]: a file that cannot be read, or whose figures do not fit. It gives no mark at all, and it alarms."""
    out = {"assets": {}, "held": {}, "used": [], "older": [], "unread": [], "other_rule": [], "unusable": [], "hold_h": MARK_HOLD_H}
    runs = {}
    coins = {k: b for k, b in base["assets"].items() if k in assets and assets[k]["coin"] and assets[k]["home"] in COST_LIMIT}
    if not re.fullmatch(r"\d{8}T\d{6}Z", name):
        return out
    for p in sorted(folder.glob("reserves-*.json"), key=lambda p: p.name):
        if not re.fullmatch(r"reserves-\d{8}T\d{6}Z\.json", p.name) or p.name >= f"reserves-{name}.json":
            continue
        try:
            d = json.loads(p.read_text())
            read_to = d["read_window"][1]
            seconds(read_to)
            got = {k: saved_figure(d["assets"][k], b, k) for k, b in coins.items() if k in d["assets"]}
        except Exception as e:  # whatever is wrong with it, it is named and not used
            out["unusable"].append([p.name, error_text(e, p.name)[:200]])
            continue
        got = {k: x for k, x in got.items() if x}
        for k, (rest, held, measured) in got.items():
            out["held"][k] = sorted(set(out["held"].get(k, ())) | set(held))
            if measured is None:
                continue
            runs.setdefault(k, []).append({"file": p.name, "read_to": read_to, "rest": rest, "old_rule": measured == EARLIER_RULE, "in_flight": measured == NOT_CHECKED,
                                           "last": last_measured(d["assets"][k], coins[k], p.name, dust(assets[k])) if measured is True else None})
        if got:
            said = {measured for _, _, measured in got.values()}
            out["used" if True in said else "other_rule" if EARLIER_RULE in said else "unread" if said & {False, NOT_CHECKED} else "older"].append(p.name)
    for k, rows in runs.items():
        out["assets"][k] = {"since": coins[k]["accepted"], "decimals": coins[k]["decimals"], "runs": len(rows),
                            "left_out": sum(x["rest"] is None and not x["old_rule"] and not x["in_flight"] for x in rows), "old_rule": sum(x["old_rule"] for x in rows),
                            "oldest": min(x["read_to"] for x in rows), "last": next((x["last"] for x in rows[::-1] if x["last"]), None)} | (held_level(rows) or {"raw": None, "from": None, "to": None})
        if n := sum(x["in_flight"] for x in rows):
            out["assets"][k]["in_flight"] = n
    return out


def previous_balances(folder, name):
    """{asset key: {"raw", "decimals", "read_to", "file"}} from the newest earlier run file; an asset that run did not
    read, or whose balance may hold a payout counted twice, is looked up in the one before it."""
    out = {}
    files = [p for p in folder.glob("reserves-*.json") if re.fullmatch(r"reserves-\d{8}T\d{6}Z\.json", p.name)
             and p.name < f"reserves-{name}.json"]
    for p in sorted(files, key=lambda p: p.name, reverse=True):
        d = json.loads(p.read_text())
        for key, a in d["assets"].items():
            if "balance" in a and not a.get("fall_not_checked"):
                out.setdefault(key, {k: a["balance"][k] for k in ("raw", "decimals")} | {"read_to": d["read_window"][1], "file": p.name})
        if d["assets"].keys() <= out.keys():
            break
    return out


def assets_unknown(result, base, snap):
    """[(chain, what)]: rows of the Rosen asset list with no asset in the token map, and baselines of assets not in it."""
    native = {(r["home"], norm(r["token"])) for r in result.values()}
    return [(c, f"{c} token {t}: the Rosen API lists it, the token map does not") for c, t in sorted(set(snap["rosen"]) - native)] + [
        (k.split(":")[0], f"{k}: it has a baseline, the token map does not list it") for k in sorted(set(base["assets"]) - set(result))]


def overdue(xs, snap):
    """Events in flight for longer than STUCK_AFTER_H when the chains were read."""
    return [x for x in xs if seconds(snap["read_to"]) - seconds(x["since"]) > STUCK_AFTER_H * 3600]


def fall_per_payout(r, b, fall, rows):
    """Payouts since the baseline and the fall per payout, for the line of a BALANCE FELL alarm."""
    def part(n, what):
        return f"{plural(n, 'payout')} {what} since then" + (f", {text(fall // n, r['D'])} each" if n and fall else "")
    done = [e for e in rows if events_mod.finished(e) and e.get("paymentTxId") and stamp(int(e["timestamp"])) >= b["accepted"]]
    line = "; " + part(sum((e["fromChain"], norm((e.get("lockToken") or {}).get("id") or "")) in r["tokens"] for e in done), "of this asset")
    if r["coin"]:  # the coin pays for payouts of every asset on its chain
        line += "; " + part(sum(e["toChain"] == r["home"] for e in done), f"of any asset on {r['home']}")
    return line + ". Payouts are counted if deposited after the baseline; an older deposit paid since then is not in the count"


def refused_text(r):
    """The spends that earned nothing, or less than they cost."""
    c, D = r["costs"], r["D"]
    shown = "; ".join(f"{x['txid']} {text(x['raw'], D)} ({x['why']})" for x in c["refused"][-3:])
    return (f"{plural(len(c['refused']), 'spend')} since {c['since']} took {text(c['refused_total'], D)} that no allowance covers"
            f"{', the newest' if len(c['refused']) > 3 else ''}: {shown}")


def ahead_text(pays, handouts):
    """How much was allowed without a trigger in our table, because the table is a little behind."""
    what = " and ".join([plural(pays, "payout")] * bool(pays) + [plural(handouts, "fee hand-out")] * bool(handouts))
    if not what:
        return "no payout was allowed ahead of the trigger table"
    return f"{what} allowed ahead of the trigger table, judged again once the table is read further"


def trigger_line(table, result):
    """What the allowance rests on, and how far our own table reaches."""
    if table is None or table["error"]:
        return f"running costs: not measured, nothing is allowed for: {table['error'] if table else 'this run has no trigger table'}"
    done = [r["costs"] for r in result.values() if r.get("costs") and not r["costs"]["error"]]
    return (f"running costs: an event earns only if its trigger is in our own table, {reach_text(table)}; "
            f"{ahead_text(sum(c['ahead'] for c in done), sum(c['ahead_handouts'] for c in done))}")


def open_text(r):
    """Why a fall was not checked: what was not read, and the transfers in flight behind it."""
    rows, D = unread_payouts(r), r["D"]
    said = [f"{x['id']} to {x['to']} ({text(x['leaves'], D)} due{', fees included' if x['to'] == 'ergo' else ''})" for x in rows[:TRANSFERS_SHOWN]]
    if rows[TRANSFERS_SHOWN:]:
        said.append(f"{len(rows) - TRANSFERS_SHOWN} more ({text(sum(x['leaves'] for x in rows[TRANSFERS_SHOWN:]), D)} due)")
    names = ", ".join(said[:-1]) + (" and " if said[1:] else "") + said[-1]
    return (f"{', '.join(dict.fromkeys(x['unread'] for x in rows))}, and "
            + (f"transfer {names} is in flight. It" if len(rows) == 1 else f"transfers {names} are in flight. They") + " may have been paid already")


def open_doc(r):
    """The fall that was not checked, for the JSON files, or None."""
    rows, D = unread_payouts(r), r["D"]
    if not r["not_checked"] and not r.get("drop_not_checked"):
        return None
    return {"amount": amount(r["not_checked"] or r["drop_not_checked"], D), "of_the_fall": amount(r["not_checked"], D), "due": amount(r["room"], D, EVENTS_SOURCE),
            "event_ids": [x["id"] for x in rows], "chains": sorted({x["to"] for x in rows}), "text": open_text(r),
            "status_balance": amount(r["status_balance"], D, "the balance the status is taken from: as if these payouts were made")}


def cost_text(r):
    """The fall since the baseline, the running cost measured, the payouts behind it, the ceiling and what is left, in one line."""
    c, t = r["costs"], lambda raw: text(raw, r["D"])
    if c["error"]:
        return (f"fall {t(r['fall'])}; running costs could not be read, nothing is allowed for ({c['error']}); not explained {t(r['fall_left'])}"
                + (f"; {refused_text(r)}" if c.get("refused") else ""))
    each, part = f", {t(c['payout_cost'] // c['payouts'])} each" if c["payouts"] else "", min(r.get("not_checked", 0), r["fall_left"])
    line = (f"fall {t(r['fall'])}; running cost measured {t(c['measured'])}: {plural(c['payouts'], 'payout')} {t(c['payout_cost'])}{each}, "
            f"ceiling {t(c['limit'])} each; {plural(c['moves'], 'move')} between own wallets {t(c['move_cost'])}, ceiling {t(c['move_limit'])} each; "
            f"sum of the ceilings {t(c['ceilings'])}, {'no cap on the sum' if c['cap'] is None else 'capped at ' + t(c['cap'])}; "
            f"allowed {t(c['allowed'])}; not explained {t(r['fall_left'])}"
            + (f", of which {t(part)} may be a payout in flight and is not checked" if part else ""))
    if c["handouts"]:
        line += (f"; {plural(c['handouts'], 'fee hand-out')} on Ergo cost {t(c['handout_cost'])}, ceiling {t(c['handout_limit'])} each, "
                 f"{'in the allowance' if FEE_HANDOUTS_EARN else 'not in the allowance'}")
    if c["ahead"] or c["ahead_handouts"]:
        line += f"; {ahead_text(c['ahead'], c['ahead_handouts'])}"
    if c["refused"]:
        line += f"; {refused_text(r)}"
    if c["allowed"] > r["fall"]:
        line += f"; {t(c['allowed'] - r['fall'])} of the allowance is not used, so other coin came in"
    return line


def mark_text(r):
    """The rest of this run against the mark of the earlier ones, in one line."""
    m, t = r["mark"], lambda raw: text(raw, r["D"])
    line = f"rest {t(r['rest'])} (baseline balance less balance less allowed); "
    left_out = f" ({r['runs_left_out']} left out, the allowance was not measured there)" if r.get("runs_left_out") else ""
    left_out += f" ({r['runs_old_rule']} left out, what was allowed there was decided by an earlier rule)" if r.get("runs_old_rule") else ""
    left_out += f" ({r['runs_in_flight']} left out, a payout in flight was not checked there)" if r.get("runs_in_flight") else ""
    if m:
        level = (f"the lowest level that held for {r['hold_h']} hours, from state/{m['from']} to state/{m['to']}" if "from" in m else
                 f"the lowest rest, in state/{m['file']}, taken by the rule before a rest had to hold")
        return line + (f"the mark is {t(m['raw'])}, {level}; {plural(m['runs'], 'earlier run')} looked at{left_out}, the oldest read {m['oldest']}; "
                       f"{t(r['gap'])} above the mark")
    if not r.get("marks_known"):
        return line + "this run was saved without a mark, so it was compared with no earlier run"
    return line + (f"no level has held for {r['hold_h']} hours yet, so there is no mark to compare with; "
                   f"{plural(r['earlier_runs'], 'earlier run')} with this baseline looked at{left_out}")


def files_text(names):
    if len(names) <= FILES_SHOWN:
        return ", ".join(names) or "none"
    return f"{len(names)}, from {names[0]} to {names[-1]}"


def mark_lines(marks):
    """Which earlier run files the marks rest on."""
    if marks is None:
        return ["running costs: this run was saved without the marks of earlier runs"]
    return [f"running costs: earlier run files used for the marks: {files_text(marks['used'])}"
            + (f"; from before running costs were measured, not used: {files_text(marks['older'])}" if marks["older"] else "")
            + (f"; running costs not measured there, not used: {files_text(marks['unread'])}" if marks.get("unread") else "")
            + (f"; allowed by an earlier rule, not used: {files_text(marks['other_rule'])}" if marks.get("other_rule") else "")
            + (f"; could not be used: {files_text([name for name, _ in marks['unusable']])}" if marks["unusable"] else "")]


def cost_doc(r):
    """The running costs of one coin for the JSON files. A figure that was not measured is null and says so; it is not zero."""
    c, D = r["costs"], r["D"]
    if c is None:
        return None
    known, judged = c["error"] is None, "refused" in c  # the spends can have been judged although the costs were not measured
    fig = lambda k, source=None: amount(c[k], D, source) if known else {"raw": None, "decimals": D, "text": NOT_READ}
    return {"status": "measured" if known else NOT_READ, "reason": c["error"], "chain_not_read": c.get("chain_not_read", False), "text": cost_text(r), "since": c["since"], "history_read_at": c["read_at"],
            "rule": ALLOWANCE_RULE, "trigger_table_height": c.get("table_height"), "trigger_table_read_to": c.get("table_reach"),
            "trigger_table_read_to_is_the_time_of": c.get("table_reach_is"),
            "payouts_allowed_ahead_of_the_trigger_table": c["ahead"] if known else None,
            "fee_hand_outs_allowed_ahead_of_the_trigger_table": c["ahead_handouts"] if known else None,
            "fall": amount(r["fall"], D, "baseline balance less balance"), "measured": fig("measured", "chain read, spends matched by checks/payouts.py"),
            "allowed": amount(c["allowed"], D), "used": amount(r["fall_allowed"], D), "not_explained": amount(r["fall_left"], D),
            "payouts": c["payouts"] if known else None, "payout_cost": fig("payout_cost"), "highest_cost": fig("highest"),
            "payouts_with_fee_hand_out_seen_on_ergo": c["fees_seen"] if known else None,
            "ceiling_per_payout": amount(c["limit"], D, LIMIT_SOURCE[r["home"]]),
            "sum_of_ceilings": fig("ceilings"), "cap_on_the_sum": None if known and c["cap"] is None else fig(
                "cap", f"for each payout the coin beside it and {SUM_MULTIPLE} times the highest payout fee, and one such fee for a move without a payout"),
            "moves": c["moves"] if known else None, "move_cost": fig("move_cost"), "ceiling_per_move": amount(c["move_limit"], D),
            "fee_hand_outs": c["handouts"] if known else None, "fee_hand_out_cost": fig("handout_cost"), "fee_hand_outs_allowed": FEE_HANDOUTS_EARN,
            "ceiling_per_fee_hand_out": None if c["handout_limit"] is None else amount(c["handout_limit"], D, "five fee boxes of 0.0015 ERG and the chain fee"),
            "refused": amount(c["refused_total"], D) if judged else fig("refused_total"), "refused_count": len(c["refused"]) if judged else None,
            "refused_spends": [{"txid": x["txid"], "time": x["time"], "why": x["why"], "amount": amount(x["raw"], D)}
                               for x in c["refused"][-REFUSED_SHOWN:]] if judged else None,
            "wallets_not_read": c["unread"] if known else None,
            "rest": amount(r["rest"], D, "baseline balance less balance less allowed; negative when more came in than the costs explain"),
            "above_the_mark": amount(r["gap"], D), "mark_text": mark_text(r),
            "mark": amount(r["mark"]["raw"], D, "the lowest rest that held over the earlier run files with this baseline") | {
                "from_file": r["mark"].get("from", r["mark"].get("file")), "to_file": r["mark"].get("to", r["mark"].get("file")), "earlier_runs": r["mark"]["runs"], "earlier_runs_left_out": r["runs_left_out"],
                "earlier_runs_by_an_earlier_rule": r["runs_old_rule"],
                "oldest_read_to": r["mark"]["oldest"]} if r["mark"] else None}


def judge(result, unknown, base, snap, rows, previous=None):
    """(alarms, notes). An alarm is anything a person has to look at before the run can be called clean."""
    alarms, notes, unmeasured = [], [], {}
    for h in snap.get("histories", {}).values():
        notes += h.get("tried", ())
    add = lambda line, *chains: alarms.append(alarm(line, *chains))
    if snap["rosen_error"]:
        add(f"NOT READ: the Rosen API asset list, so no comparison was made ({snap['rosen_error']})")
    if not snap["events_stable"]:
        notes.append("events kept changing while the chains were read; the assets concerned are not read: events "
                     + ", ".join(map(str, snap.get("events_changed", []))))
    for x in unknown:
        add(f"UNATTRIBUTED EVENT {x['id']} {x['from']} to {x['to']}: {x['note']}; it is in no asset's pending figure", x["from"], x["to"])
    for c, what in assets_unknown(result, base, snap):
        add(f"NOT IN TOKEN MAP {what}; it is in no figure of this run", c)
    for file, why in (snap.get("marks") or {}).get("unusable", ()):
        add(f"EARLIER RUN NOT USED state/{file}: {why}. It may have held a lower mark for the running costs")
    for key, r in result.items():
        for x in overdue(r["pending"], snap):
            if str(x["id"]) not in base.get("reviewed_stuck_events", {}):
                add(f"STUCK {key}: event {x['id']}, {text(x['amount'], r['D'])} {x['from']} to {x['to']}, in flight since "
                    f"{x['since']}, more than {STUCK_AFTER_H} hours", r["home"])
        if r["status"] == NOT_READ:
            add(f"NOT READ {key}: " + "; ".join(r["problems"]), r["home"])
            continue
        b, D = base["assets"].get(key), r["D"]
        if not snap["rosen_error"] and not r["rosen"]:
            add(f"NOT IN ROSEN API {key}: the asset is in the token map, the API does not list it", r["home"])
        if b is None:
            add(f"NO BASELINE {key}: balance {text(r['balance'], D)}, never reviewed", r["home"])
        elif b["decimals"] != D:
            add(f"BASELINE SCALE {key}: recorded with {b['decimals']} decimals, now {D}", r["home"])
        else:
            change = r["balance"] - b["balance"]
            split_fall(r, b)
            # a baseline this very run has set for a coin that had none: its history was not asked for, and there is nothing to count yet
            new = bool(r["costs"]) and r["costs"]["read_at"] is None and b["accepted"] == snap["read_to"]
            if r["costs"] and r["costs"]["error"] and not new:
                unmeasured.setdefault(r["costs"]["error"], []).append(r)
            against = "against the mark of the earlier runs" if r["gap"] > r["fall_left"] else ""  # what part of the line that is not checked is a part of
            if fell(r) and fall_not_checked(r) and not r["status_worse"]:
                notes.append(f"{key}: {text(r['beyond'] if r['not_checked'] else max(r['fall'], r['gap']), D)} lower, not checked: running costs can explain it, and they could not be measured ({r['costs']['error']})")
            elif fell(r) or (r["status_worse"] and r["fall"] - min(r["not_checked"], r["fall_left"]) > r["dust"]):
                part = r["not_checked"]     # then the line leads with what is beyond it, and leaves out the figures that have both in them
                line = f"BALANCE FELL {key}: " + (f"{text(r['beyond'], D)} more than {'running costs and ' if r['costs'] and not r['costs']['error'] else ''}transfers in flight can explain. The balance: "
                                                  if part and fell(r) else "") + (
                    f"{text(b['balance'], D)} -> {text(r['balance'], D)}, {'down' if change < 0 else 'up'} {text(abs(change), D)} since the baseline of "
                    f"{b['accepted']}" if change else f"{text(r['balance'], D)}, no change since the baseline of {b['accepted']}")
                if part:
                    line += f". Not checked: {text(part, D)} {against or 'of it'}, because {open_text(r)}"
                elif r["gap"] > r["dust"]:
                    line += (f". Against the mark of the earlier runs {text(r['gap'], D)} is covered by no running cost"
                             f"{' that could be read' if r['costs']['error'] else ''}: {mark_text(r)}")
                line += "" if part else fall_per_payout(r, b, max(0, -change), rows)
                if r["costs"]:
                    line += f". Since then: {cost_text(r)}"
                if not fell(r):
                    then = status_at(r, b["balance"], held_back_in_custody(r, base))[0]
                    line += (f". {'The' if part else 'Running costs explain the fall, but the'} asset was \"{shown(then, then in (COVERED, IN_FLIGHT) and b['balance'] < 0)}\" "
                             f"at the baseline and is \"{shown(r['status'], r['within_dust'])}\" now")
                if -change > r["custody"]:
                    line += ". The fall is larger than all custody: look for a bridge wallet missing from wallets.json first"
                add(line, r["home"])
            if change > r["dust"]:
                add(f"{RISE} {key}: {text(b['balance'], D)} -> {text(r['balance'], D)}, up {text(change, D)} since the baseline of "
                    f"{b['accepted']}; the status is taken from the baseline balance until this is explained", r["home"])
            if not fell(r) and refused_beyond_dust(r):
                add(f"SPEND NOT ALLOWED FOR {key}: {refused_text(r)}. " + ("The balance is lower, and that is not checked" if r["not_checked"] else
                                                                           "The balance has not fallen by it, so something else came in"), r["home"])
            p, r["drop_not_checked"] = (previous or {}).get(key), 0
            if p and p["decimals"] == D and p["read_to"] >= b["accepted"]:
                drop = p["raw"] - r["balance"]
                if p["raw"] > b["balance"] + r["dust"] and r["dust"] < drop <= r["room"] + r["dust"]:
                    r["drop_not_checked"] = min(drop, r["room"])
                elif p["raw"] > b["balance"] + r["dust"] and drop > r["dust"]:
                    add(f"ROSE, THEN FELL {key}: baseline {text(b['balance'], D)}, {text(p['raw'], D)} in the run read {p['read_to']}, "
                        f"now {text(r['balance'], D)}: down {text(drop, D)} since that run"
                        + (f". Not checked: {text(r['room'], D)} of it, because {open_text(r)}" if r["room"] else ""), r["home"])
                elif r["balance"] > p["raw"] + r["dust"]:
                    notes.append(f"{key}: balance is {text(r['balance'] - p['raw'], D)} above the run read {p['read_to']}")
            if r["not_checked"] or r["drop_not_checked"]:
                how = (f"lower than in the run read {p['read_to']}" if not r["not_checked"] else f"lower {against}" if against else
                       "of the fall since the baseline is not checked")
                add(f"{OPEN_PAYOUT} {key}: {text(r['not_checked'] or r['drop_not_checked'], D)} {how}; "
                    f"{open_text(r)}", r["home"])
        for x in r["held_back"]:
            if str(x["id"]) not in base["reviewed_unpaid_events"]:
                add(f"UNPAID EVENT, NOT REVIEWED: {x['id']} {key} {text(x['amount'], D)}: {x.get('short_note', x['note'])}", r["home"])
        t = ties(r)
        if t and not all(t.values()):
            if on_record(r, b):
                pass
            elif waiting := waiting_line(r, b, snap):
                notes.append(waiting)
            else:
                add(f"DIFFERS FROM ROSEN API {key}: ours less theirs, custody {text(r['custody'] - r['rosen']['custody'], D)}, "
                    f"circulating {text(r['circulating'] - r['rosen']['circulating'], D)}; not the difference on record", r["home"])
    for why, rs in unmeasured.items():  # one cause, one line
        add(f"RUNNING COSTS NOT MEASURED {', '.join(r['asset'] for r in rs)}: {why}", *(r["home"] for r in rs))
    return alarms, notes


def deposit_in_custody(x, base):
    return base["reviewed_unpaid_events"].get(str(x["id"]), {}).get("in_custody")


def held_back_in_custody(r, base):
    """Taken in and not paid out: amounts that a review found on chain in a bridge wallet, or that nobody reviewed yet."""
    return sum(x["amount"] for x in r["held_back"] if deposit_in_custody(x, base) is not False)


def held_not_in_baseline(r, base):
    """The part of held_back_in_custody() that the baseline of the asset does not already count. A loss of what the baseline counts shows as a
    fall. Any other deposit raises the balance after the baseline and can hide a loss. Which deposits it counts:
    An entry with "held_counted", which accept_baseline() writes, says so itself: those in that list that a review found in custody, if they
    were taken in before the time the baseline counts from. The date of the review plays no part.
    An entry from before that field: a deposit that was taken in before the time the baseline counts from, and that a review found in custody
    at least one full day before the day of the acceptance. This rule cannot see a deposit that was in flight when the baseline was accepted
    and was reviewed before it: the baseline took it off the balance, and it is counted here all the same.
    Whatever is missing or cannot be read counts nothing."""
    b = base["assets"].get(r["asset"])

    def counted(x):
        review = base["reviewed_unpaid_events"].get(str(x["id"]), {})
        try:
            if b["decimals"] != r["D"] or review["in_custody"] is not True:
                return False
            if "held_counted" in b:
                return type(b["held_counted"]) is list and any(type(i) is int and i == x["id"] for i in b["held_counted"]) and (
                    seconds(x["since"]) < counted_from(b)[0])
            return (bool(re.fullmatch(r"\d{4}-\d\d-\d\d", review["reviewed"]))
                    and seconds(review["reviewed"] + "T00:00:00Z") + 2 * 86400 <= seconds(b["accepted"][:10] + "T00:00:00Z")
                    and seconds(x["since"]) < counted_from(b)[0])
        except (AttributeError, KeyError, TypeError, ValueError):  # no baseline, or a part is missing or cannot be read
            return False
    return held_back_in_custody(r | {"held_back": [x for x in r["held_back"] if not counted(x)]}, base)


def suspects(result, base):
    """Assets worth a second read before their figures are called a difference."""
    out = []
    for key, r in result.items():
        b, t = base["assets"].get(key), ties(r)
        if r["status"] == NOT_READ or (b and (fell(r) or r["not_checked"] or refused_beyond_dust(r))) or (
                t and not all(t.values()) and not on_record(r, b)):
            out.append(key)
    return out


def accept_baseline(path, result, base, keys, reason, snap, accept_shortfall=False):
    """Write today's balances as the baseline of `keys`, and of nothing else. The only place that writes the file.
    Returns one alarm for each fall that was accepted, and one for spends that no allowance covers: the run that accepts either is
    not a clean run. A rest above the mark of the earlier runs is a fall, also when the balance is not below the old baseline."""
    if not reason or not reason.strip():
        raise ValueError("a baseline needs a written reason (--reason)")
    if not snap["events_stable"]:
        raise ValueError("events kept changing while the chains were read: no balance of this run can be a baseline")
    falls = []
    for k in keys:
        if k not in result:
            raise ValueError(f"unknown asset {k}")
        r, old = result[k], base["assets"].get(k)
        if r["status"] == NOT_READ:
            raise ValueError(f"{k} was not read, its balance cannot be a baseline")
        if r["room"] > r["dust"]:
            raise ValueError(f"{k}: its balance may be too low and cannot be a baseline: {open_text(r)}")
        down = bool(old) and (old["decimals"] != r["D"] or r["balance"] < old["balance"] or r["gap"] > r["dust"])
        refused = bool(old) and refused_beyond_dust(r)
        if (down or refused or r["balance"] < -r["dust"]) and not accept_shortfall:
            raise ValueError(f"{k}: the balance {text(r['balance'], r['D'])} is " + (f"a fall from {text(old['balance'], old['decimals'])}"
                             if down else f"one that hides spends: {refused_text(r)}" if refused else "below zero") + "; accepting that needs --accept-shortfall")
        if refused:
            falls.append(alarm(f"REFUSED SPENDS ACCEPTED {k}: {refused_text(r)}; reason given: {reason}", r["home"]))
        if down:
            falls.append(alarm(f"FALL ACCEPTED AS BASELINE {k}: {text(old['balance'], old['decimals'])} -> {text(r['balance'], r['D'])}; "
                               f"reason given: {reason}" + (f". Since the old baseline: {cost_text(r)}; {mark_text(r)}" if r["costs"] else ""), r["home"]))
    for k in keys:
        r, old, when = result[k], base["assets"].get(k), snap["read_to"]
        entry = {"accepted": when, "asset": k, "from": old and old["balance"], "to": r["balance"], "reason": reason}
        if old:
            entry["replaced"] = {x: old.get(x) for x in ("accepted", "reason", "evidence", "cause_established")}
            if r["costs"]:  # the count starts again from here: keep what it had reached. Older entries have no such line
                entry["running_costs_until_then"] = cost_text(r)
        base["history"].append(entry)
        home = snap["chains"][r["home"]]  # the balance is from this read, which ended before the run did
        base["assets"][k] = (old or {}) | {"balance": r["balance"], "decimals": r["D"], "text": text(r["balance"], r["D"]),
                                           "accepted": when, "counted_from": {"time": home["read_from"], "block": (home.get("at") or {}).get("block")},
                                           "held_counted": sorted(x["id"] for x in r["held_back"] if deposit_in_custody(x, base) is not False),
                                           "reason": reason, "evidence": None, "cause_established": None}
    write_json(path, base)
    return falls


# ---------------------------------------------------------------- one verdict per chain, one for the bridge

VERDICTS = {SHORT: "short", UNRESOLVED: "unresolved", NOT_READ: "not_read", IN_FLIGHT: "in_flight",
            SHORT_EXPLAINED: "short_explained", COVERED: "covered", NOTHING: "covered"}
WORST_FIRST = ("short", "unresolved", "not_read", "short_explained", "in_flight", "covered")
ASSET_COUNTS = ("total", "covered", "nothing_bridged", "in_flight", "short", "short_explained", "unresolved", "not_read", "within_dust")


def worst(verdicts):
    """The worst of a list of verdicts. Nothing read is "not_read", never "covered"."""
    verdicts = list(verdicts)
    unknown = set(verdicts) - set(WORST_FIRST)
    if unknown:
        raise ValueError(f"unknown verdict {sorted(unknown)}")
    return next((v for v in WORST_FIRST if v in verdicts), "not_read")


def rollup_chain(statuses, read_error=None, within_dust=()):
    """{asset name: status} of the assets native to one chain -> its verdict, counts and names. Every asset is in one
    count; assets_within_dust says how many of the covered and in-flight ones are below zero by no more than dust."""
    v = {name: "nothing_bridged" if s == NOTHING else VERDICTS[s] for name, s in statuses.items()}
    names = lambda want: sorted(n for n, x in v.items() if x == want)
    out = {"verdict": worst([VERDICTS[s] for s in statuses.values()] + (["not_read"] if read_error else [])), "assets_total": len(v)}
    out |= {f"assets_{x}": len(names(x)) for x in ASSET_COUNTS[1:-1]} | {"assets_within_dust": len(within_dust)}
    return out | {f"assets_{x}_names": names(x) for x in ("in_flight", "short", "short_explained", "unresolved", "not_read")} | {
        "assets_within_dust_names": sorted(within_dust)}


def rollup_bridge(chains, read_from, read_to, doubt=False):
    """{chain: rollup_chain result} -> the verdict of the whole bridge. With `doubt` (something is in no asset's
    figures) it is not_read at best."""
    verdicts = [c["verdict"] for c in chains.values()]
    out = {"verdict": worst(verdicts + (["not_read"] if doubt else [])), "chains_total": len(chains)}
    out |= {f"chains_{x}": verdicts.count(x) for x in ("covered", "in_flight", "short", "short_explained", "unresolved", "not_read")}
    out["chains_unresolved_names"] = sorted(k for k, c in chains.items() if c["verdict"] == "unresolved")
    out["assets_unresolved_names"] = sorted(f"{k}:{n}" for k, c in chains.items() for n in c["assets_unresolved_names"])
    for k in ASSET_COUNTS:
        out[f"assets_{k}"] = sum(c[f"assets_{k}"] for c in chains.values())
    return out | {"read_from": read_from, "read_to": read_to}


# ---------------------------------------------------------------- output

def write_json(path, doc, lay=lambda doc: json.dumps(doc, indent=1, ensure_ascii=False)):
    """Whole or not at all. lay: how the document is put into text."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f"{path.name}.{os.getpid()}.tmp")
    tmp.write_text(lay(doc) + "\n")
    os.replace(tmp, path)


def asset_doc(r, base, snap):
    """One asset for the JSON files: every amount with its decimals and its source."""
    b, D, home = base["assets"].get(r["asset"]) or {}, r["D"], r["home"]
    doc = {"asset": r["name"], "key": r["asset"], "home_chain": home, "token_id": r["token"], "decimals": D, "status": r["status"],
           "baseline": {"balance": amount(b["balance"], b["decimals"]) if b else None, "accepted": b.get("accepted"),
                        "reason": b.get("reason"), "evidence": b.get("evidence"), "cause_established": b.get("cause_established"),
                        "source": "state/reserve-baseline.json"},
           "caveat": b.get("caveat"), "dust": amount(r["dust"], D, f"{DUST_UNITS} units of the asset's coarsest scale")}
    doc |= asset_values(r, prices_of(snap))
    if r["status"] == NOT_READ:
        return doc | {"problems": r["problems"]}
    source = snap.get("sources") or CHAIN_SOURCE
    src = f"chain read, {source[home]}"
    api, t = r["rosen"], ties(r)
    api_src = "Rosen API /assets"

    def three(k, own):
        return {"ours": amount(r[k], D, own), "rosen_api": amount(api[k], D, api_src) if api else None,
                "difference": amount(r[k] - api[k], D, "ours less Rosen API") if api else None,
                "agree_at_api_precision": t[k] if t else None}
    fees = {k: amount(v, D) for k, v in r["fee_wallets"].items()}
    computed = "computed from the figures above"
    doc |= {
        "custody": three("custody", src) | {"by_wallet": [amount(x["raw"], x["decimals"], src) | {"address": x["address"], "role": x["role"]}
                                                           for x in r["custody_by_wallet"]]},
        "circulating": three("circulating", "chain reads: token supply less bridge-held balances") | {"by_chain": {
            c: amount(x["raw"], x["decimals"], f"chain read, {source[c]}: supply less bridge-held balances") | {
                "supply": amount(x["supply"], x["decimals"]), "bridge_held": amount(sum(x["held"].values()), x["decimals"]),
                "hot_wallet": amount(x["held"][x["hot"]], x["decimals"], f"chain read, {source[c]}") | {"address": x["hot"]} if x["hot"] in x["held"] else None} for c, x in r["circulating_by_chain"].items()}},
        "pending": {"count": len(r["pending"]), "amount": amount(r["pending_total"], D, EVENTS_SOURCE),
                    "oldest_since": min((x["since"] for x in r["pending"]), default=None),
                    "events": [event_doc(x, D) for x in r["pending"]]},
        "of_which_fee_wallets": {"total": amount(r["fee_total"], D, f"chain read, {source['ergo']}"), "by_wallet": fees,
                                 "note": "wrapped tokens at three Ergo addresses inferred to be Rosen's fee wallets; ownership not proven. "
                                         "Included in circulating."},
        "balance": amount(r["balance"], D, "custody less circulating less pending, " + computed),
        "within_dust": r["within_dust"],
        "fall_not_checked": open_doc(r),
        "payouts_not_looked_for": bool(unread_payouts(r)),
        "unexplained_rise": amount(r["rise"], D, "balance less baseline; the status is taken from the baseline balance") if r["rise"] else None,
        "running_costs": cost_doc(r),
        "unresolved": unresolved_doc(r, base, prices_of(snap)) if r["status"] == UNRESOLVED else None,
        "balance_if_network_fee_wallet_netted": amount(r["balance"] + r["fee_wallets"].get("network_fee", 0), D,
                                                       computed + "; a hypothesis, not a claim of ownership"),
        "taken_in_not_paid_out": {"amount": amount(held_back_in_custody(r, base), D, EVENTS_SOURCE), "events": [
            event_doc(x, D) | {"in_custody": deposit_in_custody(x, base),
                               "review": base["reviewed_unpaid_events"].get(str(x["id"]), {}).get("finding")} for x in r["held_back"]],
            "balance_if_owed": amount(r["balance"] - held_back_in_custody(r, base), D, computed),
            "note": "stopped (Invalid, Seized or the like in the Rosen API, see each event), or closed without a recorded payout. Not taken off the balance; whether the senders are owed is not established"},
        "retired_wallet_holding": [amount(x["raw"], x["decimals"], src) | {"address": x["address"], "note": "not counted as custody"}
                                   for x in r["retired_home"]],
        "read": {"custody": [snap["chains"][home]["read_from"], snap["chains"][home]["read_to"]],
                 "circulating": {c: [snap["chains"][c]["read_from"], snap["chains"][c]["read_to"]] for c in r["circulating_by_chain"]},
                 "events": [snap["events_window"]["read_from"], snap["events_window"]["read_to"]]}}
    return doc


def unresolved_doc(r, base, prices):
    w = asset_worth(r, prices)
    return {"asset": r["name"], "balance_if_owed": amount(r["if_owed"], r["D"], "computed: balance less the deposits not paid out"),
            "short_if_owed": amount(-r["if_owed"], r["D"]),
            "balance_if_owed_value": usd_doc(w and w["if_owed"], why_unpriced(r["asset"], prices)), "text": if_owed_line(r, base),
            "event_ids": [x["id"] for x in r["held_back"] if deposit_in_custody(x, base) is not False]}


def overdue_doc(xs, snap):
    late = overdue(xs, snap)
    return {"count": len(late), "event_ids": sorted(x["id"] for x in late), "limit_hours": STUCK_AFTER_H}


def event_doc(x, D):
    return {k: x[k] for k in ("id", "event_id", "kind", "from", "to", "since", "source_tx", "payment_tx", "note")} | {
        "payout_found_by_our_own_reader": x.get("own_payout"),
        "amount": amount(x["amount"], D), "still_owed": amount(x["owed"], D)}


ABOUT = ("custody against what is owed, by home chain. raw is an integer in units of 10^-decimals; text is raw printed. "
         "Integers can exceed 2^53: a JavaScript reader must use text or a big-integer parser. "
         "Asset names and addresses come from outside: escape them before showing them on a page. "
         "After valid_until (24 hours after the read) a renderer must show every verdict and dollar value as not read. "
         "Verdicts, worst first: short, unresolved (short if deposits taken in and not paid out are owed), not_read, "
         "short_explained, in_flight, covered. "
         "Words to show for them: covered is \"balanced\", or \"balanced, tx fees\" for an asset with within_dust true; short_explained is \"balanced, tx fees\"; "
         "covered, pending in flight is \"balanced, transfers in flight\". "
         "short_explained: the balance is below zero by more than dust, a person has recorded the cause as established in the baseline (the asset's baseline.reason), that baseline "
         "is itself below zero by more than dust, and the balance is not more than dust below that baseline. After a "
         "further fall the whole amount counts as short, not only the new part. An asset with deposits taken in and not paid out above "
         "dust that its baseline does not already count is not short_explained: it stays short. The baseline counts a deposit taken in before the baseline counts from that its entry names in held_counted, "
         "or, in an entry from before that field, that was reviewed at least one full day before the day of the acceptance; "
         "a review must have found it in custody. "
         "assets_short counts the assets that are short and not short_explained; assets_short_explained counts the others. "
         "Assets with nothing bridged have the verdict covered and are counted in assets_nothing_bridged, not in assets_covered. "
         "A fall of the balance after ordinary payouts is expected on coin assets, because the reserve pays running costs that no user "
         "is charged for in that coin. running_costs measures them from the payout transactions since the baseline, with a ceiling for each: "
         "fall, measured, allowed, used and not_explained. A fall alarms for what the allowance leaves over. The allowance never turns the "
         "verdict into covered: at most the asset stays short_explained. It is null for tokens, which have none. When status there is \"not read\" "
         "nothing is allowed for, and it alarms; refused then still has the spends that are refused in any case. "
         "running_costs.text is the whole line, ready to print. running_costs.rest is what the allowance leaves of the "
         "change since the baseline, negative when more came in; mark is the lowest rest that held "
         "for some hours over the earlier run files with the same baseline, null while none has, and a rest above it by more than dust "
         "alarms as a fall. mark_text is that line, ready to print. fall_not_checked is null, or the part of a fall that may be the payout of a transfer in "
         "flight, when the payout history of its chain was not read: it is in balance, in not_explained and in above_the_mark, it is not called a fall, and "
         "the status and the shortfall are taken without it, from its status_balance. payouts_not_looked_for says whether there is a transfer in flight of "
         "which nobody can say whether it was paid. An event earns an allowance only if its trigger is in "
         "the monitor's own table, read from the Ergo chain, and agrees with the Rosen event list. "
         "Dollar values: for value in custody read bridge.custody_value, chains.<chain>.custody_value and, per asset in native_assets, "
         "custody_value; owed_value (circulating plus pending) and shortfall_value sit beside them. In each, text is ready to print and usd is "
         "a decimal string, or null when it is not priced or not read, as text says: null is not zero. shortfall_value adds up the assets that are short or short_explained, "
         "surpluses of other assets are not set against it. shortfall_explained_value is the part of it from assets that are short_explained, "
         "shortfall_unexplained_value the part from assets that are short. An unresolved asset is not in it: what it would be short by, if its unpaid "
         "deposits are owed, is in balance_if_owed_value and unresolved_balance_if_owed_value (signed, negative is short). A total leaves out the assets in its "
         "assets_unpriced_names and assets_not_read_names; assets_unpriced_nonzero_names are those with an amount to value, and a page should "
         "say that they are missing; a page must say so when assets_not_read is not 0. complete is false when an amount is missing from a total for "
         "either cause. retired_wallet_owed_value is in neither owed_value nor shortfall_value: it is the wrapped stock held by the bridge's "
         "old Cardano wallet, pre-minted and not owed to anyone. fee_wallets_owed_value is the part of owed_value "
         "that sits in three wallets inferred, not proven, to be Rosen's fee wallets. Dollar values are amounts times a quoted price, not what a "
         "sale would bring: some of these markets are thin. largest_priced names the assets that carry the total, with share_percent of "
         "custody_value and the price used. A price more than 3 times above or below the median of its last 7 days is not used; the assets in "
         "prices.priced_without_history had too few days to be checked that way. Token amounts are exact integers and prices exact decimals; each figure is rounded once, at the end, to "
         "cents, half up, so a total can differ by cents from the sum of the rounded figures. Verdicts never depend on a price. "
         "Transfer values elsewhere (state/traffic-by-chain.json) use the price on the day of each transfer, not this one. "
         "Identifiers that start with coingecko: are CoinGecko prices served by DefiLlama; CoinGecko asks for attribution when they are shown. ")


def about(rows, prices):
    return ABOUT + "Basis of the dollar values in this file: " + value_basis(rows, prices) + "."


def valid_until(read_to):
    return stamp(seconds(read_to) + VALID_H * 3600)


def failure_doc(assets, error, when, last_good):
    """What replaces the figures of state/custody-by-chain.json when a run fails: every verdict not_read, the error, and the last good read."""
    alarms, prices = [f"NOT READ: {error}"], no_prices(f"the run failed: {error}")
    rows = [{"asset": k, "name": a["name"], "home": a["home"], "status": NOT_READ} for k, a in assets.items()]
    chains = {c: rollup_chain({a["name"]: NOT_READ for a in assets.values() if a["home"] == c}, error) | {
        "value_basis": value_basis(rows, prices), **total_values([r for r in rows if r["home"] == c], prices),
        "alarms_count": 1, "unresolved": [], "caveats": [], "read_window": None, "read_error": error, "pinned_to": None, "wallets": {},
        "pending_count": None, "pending_oldest_since": None, "pending_overdue": None,
        "native_assets": [], "wrapped_assets_circulating_here": []} for c in CHAINS}
    return {"generated": when, "valid_until": when, "about": about(rows, prices), "prices": prices_doc(rows, prices), "error": error, "last_good_read_to": last_good, "alarms": alarms,
            "notes": [], "bridge": rollup_bridge(chains, None, None, doubt=True) | {
                "value_basis": value_basis(rows, prices), **total_values(rows, prices, lambda r: r["asset"]), "caveats": [],
                "alarms_count": 1, "events_stable": None, "exit_code": 2, "error": error, "last_good_read_to": last_good,
                "assets_unknown": None, "assets_with_pending": None, "pending_count": None, "pending_overdue": None},
            "chains": chains}


def last_good_read(path):
    """read_to of the last run that succeeded, from the file it left; None if there is no such file or it cannot be read."""
    try:
        d = json.loads(path.read_text())
        return d["bridge"]["read_to"] or d["bridge"].get("last_good_read_to")
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return None


def by_chain_doc(result, unknown, wallets, assets, base, snap, alarms, notes, meta):
    chains, prices, source = {}, prices_of(snap), snap.get("sources") or CHAIN_SOURCE
    for c in CHAINS:
        ch = snap["chains"][c]
        native = [asset_doc(r, base, snap) for r in result.values() if r["home"] == c]
        roles = {}
        coin_dec = next((v["decimals"] for a in assets.values() if a["coin"] and a["home"] == c for v in [a["chains"][c]]), 8)
        for w in wallets:
            if w["chain"] == c:
                roles.setdefault(w["role"], []).append({
                    "address": w["address"], "bridge_held": w["bridge_held"], "counted_as_custody": w["role"] in ("lock", "cold"),
                    "native_coin": None if ch["error"] else amount(ch["native"][w["address"]], coin_dec, f"chain read, {source[c]}")})
        wrapped = [{"asset": r["asset"]} | amount(r["circulating_by_chain"][c]["raw"], r["circulating_by_chain"][c]["decimals"],
                                                  f"chain read, {source[c]}")
                   for r in result.values() if r["status"] != NOT_READ and c in r["circulating_by_chain"]]
        here = [r for r in result.values() if r["home"] == c]
        pend = [x for r in here for x in r["pending"]]
        chains[c] = rollup_chain({r["name"]: r["status"] for r in here}, ch["error"], [r["name"] for r in here if r.get("within_dust")]) | {
            "value_basis": value_basis(here, prices), **total_values(here, prices),
            "alarms_count": sum(c in a.chains for a in alarms),
            "unresolved": [unresolved_doc(r, base, prices) for r in here if r["status"] == UNRESOLVED],
            "caveats": [{"asset": d["asset"], "text": d["caveat"]} for d in native if d["caveat"]],
            "read_window": [ch["read_from"], ch["read_to"]], "read_error": ch["error"], "pinned_to": ch.get("at"),
            "wallets": roles,
            "pending_count": len(pend), "pending_oldest_since": min((x["since"] for x in pend), default=None),
            "pending_overdue": overdue_doc(pend, snap),
            "native_assets": native, "wrapped_assets_circulating_here": wrapped}
    pend, lost = [x for r in result.values() for x in r["pending"]], assets_unknown(result, base, snap)
    bridge = rollup_bridge(chains, snap["read_from"], snap["read_to"], doubt=bool(unknown or lost or not snap["events_stable"])) | {
        "value_basis": value_basis(result.values(), prices), **total_values(result.values(), prices, lambda r: r["asset"]),
        "caveats": [{"asset": d["key"], "text": d["caveat"]} for c in chains.values() for d in c["native_assets"] if d["caveat"]],
        "alarms_count": len(alarms), "events_stable": snap["events_stable"], "exit_code": exit_code(alarms), "assets_unknown": len(lost),
        "assets_with_pending": sum(bool(r["pending"]) for r in result.values()), "pending_count": len(pend),
        "pending_overdue": overdue_doc(pend, snap)}
    return meta | {
        "valid_until": valid_until(snap["read_to"]), "about": about(result.values(), prices), "prices": prices_doc(result.values(), prices),
        "sources": {"custody and circulating": "our own chain reads (readers/), wallets.json, " + TOKEN_MAP,
                    "pending": EVENTS_SOURCE, "comparison": ROSEN_ASSETS, "prices": PRICE_SOURCE, "chains": source},
        "alarms": alarms, "notes": notes, "bridge": bridge, "chains": chains}


def value_line(what, t):
    """One line of dollar totals, with the assets each leaves out."""
    missing = t["custody_value"]["assets_unpriced_nonzero_names"] + t["owed_value"]["assets_unpriced_nonzero_names"]
    unread = t["custody_value"]["assets_not_read_names"]
    explained_part = t["shortfall_explained_value"]
    fees = bool(explained_part["assets_counted"] or explained_part["assets_unpriced"])  # then the total is not all short
    line = f"value {what:14} in custody {t['custody_value']['text']}, owed {t['owed_value']['text']}, " + (
        f"below what is owed: {t['shortfall_value']['text']}, of which \"{TX_FEES}\" {explained_part['text']}" if fees else f"short {t['shortfall_value']['text']}")
    if t["unresolved_balance_if_owed_value"]["assets_counted"]:
        line += f"; not in short: balance {t['unresolved_balance_if_owed_value']['text']} if unpaid deposits are owed"
    return line + (f"; left out, no price: {', '.join(sorted(set(missing)))}" if missing else "") + (
        f"; left out, not read: {', '.join(unread)}" if unread else "")


def value_lines(result, prices):
    rows = list(result.values())
    whole = total_values(rows, prices, lambda r: r["asset"])
    L = [value_line(c, total_values([r for r in rows if r["home"] == c], prices)) for c in CHAINS] + [""]
    custody, owed, short, if_owed, fees, retired = (whole[k] for k in (
        "custody_value", "owed_value", "shortfall_value", "unresolved_balance_if_owed_value", "fee_wallets_owed_value", "retired_wallet_owed_value"))
    unread = custody["assets_not_read_names"]
    left_out = f"; {plural(len(unread), 'asset')} not read and not in it: {', '.join(unread)}" if unread else ""

    def short_line(what, t):
        n = t["assets_unpriced"]
        return what + (f"; {plural(n, 'such asset')} {'has' if n == 1 else 'have'} no price and {'is' if n == 1 else 'are'} not in it" if n else "") + left_out
    L += [f"dollar values {value_basis(rows, prices)}", f"total value in custody: {custody['text']}{left_out}", f"total owed: {owed['text']}{left_out}",
          f"of which in the fee wallets (ownership inferred): {fees['text']}",
          short_line(f"total below what is owed: {short['text']}, only assets below it by more than dust, no surplus set against it", short),
          short_line(f"of which \"{TX_FEES}\" (more than dust): {whole['shortfall_explained_value']['text']}", whole["shortfall_explained_value"]),
          short_line(f"of which short: {whole['shortfall_unexplained_value']['text']}", whole["shortfall_unexplained_value"])]
    if if_owed["assets_counted"] or if_owed["assets_unpriced"]:
        L.append(f"not in the total below what is owed: {', '.join(r['asset'] for r in rows if r['status'] == UNRESOLVED)}, balance {if_owed['text']} if unpaid deposits are owed")
    held = [r for r in rows if r.get("retired_wrapped") and r["status"] != NOT_READ]
    if held:
        where = " and ".join(sorted({c.capitalize() for r in held for c in r["retired_wrapped"]}))
        names = ", ".join(r["name"] for r in held)
        L.append("not in owed or short: " + (f"{retired['text']} of {names}" if retired["usd"] else f"{names} ({retired['text']})")
                 + f" held by the bridge's old {where} wallet (pre-minted stock){left_out}")
    elif unread:
        L.append("not in owed or short: wrapped tokens held by the bridge's old wallets (pre-minted stock): not read")
    if whole["largest_priced"]:
        L.append("largest in custody: " + ", ".join(f"{x['asset']} {x['custody_value']['text']} ({x['share_percent']}%)" for x in whole["largest_priced"])
                 + "; amounts times a quoted price, not what a sale would bring")
    if without_history(rows, prices):
        L.append(f"priced, but with too few earlier prices to check against: {', '.join(without_history(rows, prices))}")
    if prices["unmapped"]:
        L.append(f"skipped in {PRICE_TABLE}, no asset of the token map: {', '.join(prices['unmapped'])}")
    no_price = [r for r in rows if r["status"] != NOT_READ and r["asset"] not in prices["found"]]
    some = sum(bool(figures(r)["custody"] or figures(r)["owed"]) for r in no_price)
    return L + [f"{len(no_price) + len(unread)} of {len(rows)} assets are in no dollar total: {len(unread)} not read, {len(no_price)} unpriced; "
                f"{some} of the unpriced have tokens in custody or owed", ""]


def explained_line(key, r, b):
    """The amount and the whole written reason, on as many lines as it takes: a cut could drop what qualifies it."""
    line = f"{TX_FEES.upper()} {key}: {text(-r['status_balance'], r['D'])}, cause: {b['reason'].strip()} (from {shown_path(BASELINE)})"
    if r["fall_allowed"]:
        line += f" Of it, {text(r['fall_allowed'], r['D'])} is measured running cost of payouts since the baseline of {b['accepted']}."
    return "\n".join(textwrap.wrap(line, REASON_WIDTH, subsequent_indent="    ", break_long_words=False, break_on_hyphens=False))


def report_lines(result, base, snap, alarms, notes, meta):
    prices = prices_of(snap)
    L = [f"Reserve tie-out, chains read {snap['read_from']} to {snap['read_to']}" + (f" (replay of {meta['replayed_from']})" if meta.get("replayed_from") else ""),
         f"event list rechecked {snap['events_window']['read_from']} to {snap['events_window']['read_to']}",
         "custody and circulating: our own chain reads. pending: Rosen API events. difference: ours less Rosen API.",
         *([sources_line(snap)] if snap.get("sources") else []),
         trigger_line(snap.get("triggers"), result),
         *mark_lines(snap.get("marks")),
         f"dollar values: {value_basis(result.values(), prices)}", ""]
    for key, r in sorted(result.items()):
        D = r["D"]
        L.append(f"{key}  [{label(r)}]  ({D} decimals)")
        if r["status"] == NOT_READ:
            L += [f"    {p}" for p in r["problems"]] + [""]
            continue
        api, t, p = r["rosen"], ties(r), prices["found"].get(key)
        usd = lambda raw: "  = " + usd_doc(worth(raw, D, p["usd"]))["text"] if p else ""
        if p:
            L.append(f"    {'price':12} ${p['usd']:,f}, the source's price of {stamp(p['time'])}, {p['id']}")
        elif not prices["error"]:
            L.append(f"    {'price':12} {NOT_PRICED}: {why_unpriced(key, prices)}")
        L.append(f"    {'':12} {'ours':>34} {'Rosen API':>34} {'difference':>34}")
        for k in ("custody", "circulating"):
            L.append(f"    {k:12} {text(r[k], D):>34} " + (f"{text(api[k], D):>34} {text(r[k] - api[k], D):>34}" if api else f"{'not read':>34}")
                     + ("" if not t or r[k] == api[k] else "  (same at the API's precision)" if t[k] else "  DIFFERS") + usd(r[k]))
        for c, x in r["circulating_by_chain"].items():
            if x["raw"]:
                L.append(f"        on {c:14} {text(x['raw'], x['decimals']):>29}")
        L.append(f"    {'pending':12} {text(r['pending_total'], D):>34}  {len(r['pending'])} in flight" +
                 (f", oldest since {min(x['since'] for x in r['pending'])}: events {', '.join(str(x['id']) for x in r['pending'])}" if r["pending"] else "") + usd(r["pending_total"]))
        L += [f"    {'':12} event {x['id']}: {x['note']}" for x in r["pending"] if x.get("own_payout") or x.get("own_handout")]
        L.append(f"    {'balance':12} {text(r['balance'], D):>34}  custody less circulating less pending" + usd(r["balance"]))
        if r["not_checked"]:
            L.append(f"    {'not checked':12} {text(r['not_checked'], D):>34}  of the fall, and the status is taken without it: {open_text(r)}")
        if r["home"] == "ergo":
            L.append(f"    {'fee wallets':12} {'0':>34}  (home chain is Ergo: what they hold there is not wrapped, not owed)")
        else:
            L.append(f"    {'fee wallets':12} {text(r['fee_total'], D):>34}  of circulating; network-fee wallet {text(r['fee_wallets'].get('network_fee', 0), D)}"
                     " (ownership inferred, not proven)")
        if r["held_back"]:
            L.append(f"    {'not paid out':12} {text(held_back_in_custody(r, base), D):>34}  taken in, stopped (Invalid, Seized or the like in the Rosen API) or closed without a payout: events "
                     + ", ".join(f"{x['id']}{' (nothing arrived)' if deposit_in_custody(x, base) is False else ''}" for x in r["held_back"]))
            L.append(f"    {'  if owed':12} {text(r['balance'] - held_back_in_custody(r, base), D):>34}  the balance if those amounts are owed" + usd(r["balance"] - held_back_in_custody(r, base)))
        b = base["assets"].get(key)
        if r["rise"]:
            L.append(f"    {'rise':12} {text(r['rise'], D):>34}  above the baseline, not explained: the status is taken from the baseline balance")
        if b and b.get("caveat"):
            L.append(f"    caveat       {b['caveat']}")
        L.append(f"    baseline     {text(b['balance'], b['decimals']):>34}  {b['reason']}" if b else "    baseline     none")
        if r["costs"]:
            L.append(f"    since then   {cost_text(r)}")
            L.append(f"    mark         {mark_text(r)}")
            L += [f"    {'':12} not read, so its spends earn nothing: {x}" for x in r["costs"].get("unread", ())]
        L.append("")
    n = lambda s: sum(1 for r in result.values() if r["status"] == s)
    tied = [r for r in result.values() if ties(r) and all(ties(r).values())]
    small = sum(bool(r.get("within_dust")) for r in result.values())
    L += [f"{len(result)} assets: {n(COVERED)} balanced, {n(IN_FLIGHT)} balanced with transfers in flight, {small} of these \"{TX_FEES}\"; "
          f"{n(NOTHING)} with nothing bridged, {n(SHORT)} short, {plural(n(SHORT_EXPLAINED), 'other')} \"{TX_FEES}\", {n(UNRESOLVED)} short if unpaid deposits are owed, {n(NOT_READ)} not read",
          f"{len(tied)} of {len(result)} agree with the Rosen API on both custody and circulating, at its precision", ""]
    L += value_lines(result, prices)
    L += [f"SHORT {k}: {text(-r['status_balance'], r['D'])}" for k, r in sorted(result.items()) if r["status"] == SHORT]
    L += [explained_line(k, r, base["assets"][k]) for k, r in sorted(result.items()) if r["status"] == SHORT_EXPLAINED]
    L += [f"UNRESOLVED {k}: {if_owed_line(r, base)}" for k, r in sorted(result.items()) if r["status"] == UNRESOLVED]
    L += [f"note: {x}" for x in notes]
    L += ["", f"ALARMS: {len(alarms)}"] + [f"  !! {x}" for x in alarms]
    return L


# ---------------------------------------------------------------- saved replies

class Tape:
    """Saves every reply of a live run, or plays a saved run back in order. No request leaves in replay.
    The Binance history has a key in its URL and a table of its own on disk, so its replies are not saved: what the reader
    returns is, and that is played back."""

    def __init__(self, folder, replay):
        self.folder, self.replay, self.count, self.last = pathlib.Path(folder), replay, {}, None
        self.live, self.sleep = _http._transport, _http._sleep
        self.tries, self.pause = (None, 0) if replay else (HISTORY_TRIES, HISTORY_PAUSE)
        self.once = not replay  # the tries at NodeReal are used up once in a run, not once for each wallet and read
        self.gave_up = None  # why NodeReal is not asked again in this run
        self.previous = None  # previous_balances() of this run: only what fell since then may be a payout in flight
        self.set_aside_after = _http.SET_ASIDE_AFTER  # the rule of the run for a source that fails again and again
        self.sources = {}  # what was remembered of the sources when the run began
        self.tried = []  # (host, request, None or why it failed) of every request, in order
        if replay and not (self.folder / "events.json.gz").exists():
            raise SystemExit(f"{folder} holds no saved run")
        if replay and (self.folder / "tries.json.gz").exists():  # the rule of the run, never that of today
            rule = json.loads(self.load("tries.json.gz"))
            self.tries, self.pause, self.once = rule["tries"], rule["pause"], rule.get("once_per_run", False)
            self.set_aside_after, self.sources = rule.get("set_aside_after"), rule.get("sources", {})
        elif replay:  # a run from before there was such a rule
            self.set_aside_after = None
        self.folder.mkdir(parents=True, exist_ok=True)

    def __enter__(self):
        _http._transport = self.exchange
        self.played = 0  # the seconds of the replay: only a try that took long takes any
        if self.replay:
            _http._sleep = lambda s: None
            self.rule_before, _http.SET_ASIDE_AFTER = _http.SET_ASIDE_AFTER, self.set_aside_after
            self.clock_of_requests, _http._clock = _http._clock, lambda: self.played
            self.sources_before = _http.memory()
            _http.set_memory(self.sources)
        self.clock_before, events_mod.now = events_mod.now, self.now
        self.binance_spends, binance.spends = binance.spends, self.spends
        return self

    def spends(self, addr, since):
        """binance.spends, with its result saved or played back."""
        n = self.count[addr] = self.count.get(addr, 0) + 1
        name = f"spends-binance-{addr.lower()}-{n}.json.gz"
        if self.replay:
            if not (self.folder / name).exists():
                raise ReplayMissing(f"not in the saved run: the binance history of {addr}")
            d = json.loads(self.load(name))
            self.last = d["t"]
            self.tried += map(tuple, d.get("tried", ()))
        else:
            _http._transport, first = self.watched, len(self.tried)
            try:
                rows = self.binance_spends(addr, since)
                d = {"spends": rows, "notes": getattr(rows, "notes", []), "unproven": getattr(rows, "unproven", None), "error": None}
            except ReaderError as e:
                d = {"error": [type(e).__name__, str(e)]}
            finally:
                _http._transport = self.exchange
            self.last = time.time()
            self.save(name, d | {"t": self.last, "tried": self.tried[first:]})
        if d["error"]:
            raise getattr(readers, d["error"][0], SourceError)(d["error"][1])
        return _evm.History([s for s in d["spends"] if s["time"] is None or s["time"] >= since], d["notes"], d["unproven"])

    def __exit__(self, *exc):
        if self.replay:
            _http.SET_ASIDE_AFTER, _http._clock = self.rule_before, self.clock_of_requests
            _http.set_memory(self.sources_before)
        binance.spends = self.binance_spends
        _http._transport, _http._sleep, events_mod.now = self.live, self.sleep, self.clock_before

    def now(self):
        if self.replay:
            return self.last if self.last is not None else json.loads(self.load("start.json.gz"))["t"]
        return time.time()

    def load(self, name):
        return gzip.decompress((self.folder / name).read_bytes()).decode()

    def save(self, name, doc):
        (self.folder / name).write_bytes(gzip.compress(json.dumps(doc).encode()))

    def save_rule(self):
        self.save("tries.json.gz", {"tries": self.tries, "pause": self.pause, "once_per_run": self.once,
                                    "set_aside_after": self.set_aside_after, "sources": _http.memory()})

    def note(self, url, body, why):
        request = hashlib.sha256(url.encode() + b"\n" + (body or b"")).hexdigest()[:16]
        self.tried.append((urllib.parse.urlsplit(url).netloc, request, why))

    def watched(self, url, body, headers, timeout):
        """A live request of the Binance reader, not saved. Those to NodeReal hold the key in the address: nothing of them is kept."""
        if urllib.parse.urlsplit(url).hostname == binance.HOST:
            if self.gave_up:
                raise NotAsked
            return self.live(url, body, headers, timeout)
        try:
            status, raw = self.live(url, body, headers, timeout)
        except Exception as e:
            self.note(url, body, type(e).__name__)
            raise
        self.note(url, body, None if status == 200 else f"HTTP {status}")
        return status, raw

    def exchange(self, url, body, headers, timeout):
        key = hashlib.sha256(url.encode() + b"\n" + (body or b"")).hexdigest()[:32]
        n = self.count[key] = self.count.get(key, 0) + 1
        name = f"{key}-{n}.json.gz"
        if self.replay:
            if not (self.folder / name).exists():
                raise ReplayMissing(f"not in the saved run: {url}")
            d = json.loads(self.load(name))
            self.last = d["t"]
            if d.get("long"):
                self.played += _http.TIMEOUT
            if "failed" in d:
                self.note(url, body, d["failed"][0])
                e = type(d["failed"][0], (Exception,), {})(d["failed"][1])
                if "went_wrong" in d:
                    e.went_wrong = tuple(d["went_wrong"])
                raise e
            self.note(url, body, None if d["status"] == 200 else f"HTTP {d['status']}")
            return d["status"], base64.b64decode(d["body"])
        start = _http._clock()
        long = lambda: _http._clock() - start >= _http.TIMEOUT  # it counts as too slow then, also in the replay
        try:
            status, raw = self.live(url, body, headers, timeout)
        except Exception as e:  # no answer at all: saved too, for the replay
            self.last = time.time()
            self.save(name, {"t": self.last, "url": url, "failed": [type(e).__name__, str(e)], "went_wrong": _http.went_wrong(e), "long": long()})
            self.note(url, body, type(e).__name__)
            raise
        self.note(url, body, None if status == 200 else f"HTTP {status}")
        self.last = time.time()
        self.save(name, {"t": self.last, "url": url, "status": status, "long": long(), "body": base64.b64encode(raw).decode()})
        return status, raw


class ReplayMissing(SourceError):
    pass


class NotAsked(Exception):
    """In place of a call to NodeReal, once it is given up for the run."""


# ---------------------------------------------------------------- run

def run(wallets, assets, by_token, base, tape, pause=90, retries=2):
    if tape.replay:
        rows = json.loads(tape.load("events.json.gz"))
    else:
        rows = events_mod.load_events()
        tape.save("start.json.gz", {"t": time.time()})
        tape.save("events.json.gz", rows)
    supplies, reads, windows, marks = {}, [], cost_windows(assets, base), None
    if not tape.replay:
        tape.save("costs.json.gz", windows)
        tape.save_rule()
        marks = read_marks(STATE, str(tape.folder.name), base, assets)
        tape.save("marks.json.gz", marks)
    elif (tape.folder / "costs.json.gz").exists():
        windows = json.loads(tape.load("costs.json.gz"))
    else:
        windows = None  # a run saved before running costs were read
    if tape.replay and (tape.folder / "marks.json.gz").exists():  # never from the files of today
        marks = json.loads(tape.load("marks.json.gz"))
    if not tape.replay:
        table = read_triggers()
    elif (tape.folder / "triggers.json.gz").exists():
        table = saved_table(json.loads(tape.load("triggers.json.gz")))
    else:  # never the table of today
        table = trigger_table(error="this run was saved before the allowance used our own trigger table, and holds no part of it")
    with tape:
        rows, _ = events_mod.recheck(rows)
        for attempt in range(retries + 1):
            snap = snapshot(wallets, assets, rows, tape.now, supplies, windows, tape)
            rows, snap["marks"], snap["triggers"], snap["previous"] = snap["events"], marks, table, tape.previous
            result, unknown = compute(snap, assets, by_token, wallets, base)
            if not tape.replay:
                tape.save("triggers.json.gz", table_doc(table))
            again = suspects(result, base)
            reads.append({"read_from": snap["read_from"], "read_to": snap["read_to"], "read_again_for": again})
            if not again or attempt == retries:
                break
            _http._sleep(pause)
        snap["prices"], snap["sources"] = read_prices(assets, tape), chain_sources(snap["chains"])
    return snap, result, unknown, rows, reads


def failed(error, assets, replay):
    """A run that gave no figures: say so, and take the last run's verdicts off state/custody-by-chain.json."""
    path = STATE / "custody-by-chain.json"
    if not replay:
        write_json(path, failure_doc(assets, error, stamp(time.time()), last_good_read(path)))
    print(f"NOT READ: {error}\nNo figure is reported. " + ("Nothing was written." if replay else
          "state/custody-by-chain.json now says not_read; no run file was written.") + f"\n\nALARMS: 1\n  !! NOT READ: {error}")
    return 2


def main(argv=None):
    ap = argparse.ArgumentParser(description="Reserve tie-out from the chains.")
    ap.add_argument("--replay", metavar="DIR", help="compute from the saved replies of a run; writes nothing")
    ap.add_argument("--accept-baseline", action="store_true", help="record this run's balances as the baseline of the named assets")
    ap.add_argument("--reason", help="why the balance is what it is; required with --accept-baseline")
    ap.add_argument("--asset", action="append", help="HOME:NAME, required with --accept-baseline once a baseline exists")
    ap.add_argument("--accept-shortfall", action="store_true", help="allow --accept-baseline to record a fall or a balance below zero")
    args = ap.parse_args(argv)
    if args.accept_baseline and (args.replay or not (args.reason or "").strip()):
        ap.error("--accept-baseline needs --reason and a live run")
    assets = {}
    try:
        wallets = json.loads((ROOT / "wallets.json").read_text())["wallets"]
        found, by_token = load_assets(json.loads((ROOT / TOKEN_MAP).read_text())["tokens"])
        assets.update(found)
        if set(args.asset or []) - set(assets):
            ap.error(f"unknown asset: {sorted(set(args.asset) - set(assets))}")
        check_wallets(wallets, assets)
        base = load_baseline(BASELINE)
        if args.accept_baseline and base["assets"] and not args.asset:
            ap.error("--accept-baseline needs at least one --asset: a baseline exists")
        return tie_out(args, wallets, assets, by_token, base)
    except Exception as e:  # whatever it was, nothing can be called balanced
        return failed(error_text(e)[:600], assets, args.replay)


def tie_out(args, wallets, assets, by_token, base):
    tape = Tape(args.replay or RUNS / time.strftime("%Y%m%dT%H%M%SZ", time.gmtime()), bool(args.replay))
    name = time.strftime("%Y%m%dT%H%M%SZ", time.gmtime(tape.now())) if args.replay else tape.folder.name
    try:
        previous, lost = previous_balances(STATE, name), []
    except (OSError, ValueError, KeyError, TypeError) as e:
        previous, lost = {}, [alarm(f"PREVIOUS RUN NOT READ: no comparison with its balances was made ({error_text(e)})")]
    tape.previous = previous
    snap, result, unknown, rows, reads = run(wallets, assets, by_token, base, tape)
    alarms, notes = judge(result, unknown, base, snap, rows, previous)
    if args.accept_baseline:
        print("\n".join([f"ALARMS AGAINST THE BASELINE BEFORE THIS RUN: {len(alarms)}"] + [f"  !! {x}" for x in alarms] + [""]))
        try:
            extra = accept_baseline(BASELINE, result, base, args.asset or list(assets), args.reason, snap, args.accept_shortfall)
        except ValueError as e:
            alarms.append(alarm(f"BASELINE NOT CHANGED: {e}"))
        else:
            base = load_baseline(BASELINE)
            result, unknown = compute(snap, assets, by_token, wallets, base)
            alarms, notes = judge(result, unknown, base, snap, rows, previous)
            alarms += extra
    alarms += lost
    meta = {"generated": stamp(tape.now()), "read_window": [snap["read_from"], snap["read_to"]], "reads": reads,
            "saved_replies": shown_path(tape.folder), "replayed_from": args.replay}
    lines, code = report_lines(result, base, snap, alarms, notes, meta), exit_code(alarms)
    if not args.replay:
        doc = by_chain_doc(result, unknown, wallets, assets, base, snap, alarms, notes, meta)
        write_json(STATE / f"reserves-{name}.json", meta | {"exit_code": code, "alarms": alarms, "notes": notes,
                   "assets": {k: asset_doc(r, base, snap) for k, r in sorted(result.items())}})
        write_json(STATE / "custody-by-chain.json", doc)
        lines.append(f"\nwritten: state/custody-by-chain.json, state/reserves-{name}.json; replies saved in {meta['saved_replies']}")
    print("\n".join(lines))
    return code


if __name__ == "__main__":
    sys.exit(main())
