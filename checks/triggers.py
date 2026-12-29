"""Triggers against deposits, payouts and the Rosen API: is each transfer set up once, paid once, and known to everybody?

    python3 -B -m checks.triggers                  read what is new from the public Ergo explorer, and each new block from public Ergo
                                                   nodes, into state/ergo-scan/, then check
    python3 -B -m checks.triggers --node URL       the same from this machine's indexed Ergo node, e.g. http://127.0.0.1:9053
    python3 -B -m checks.triggers --no-read        no request at all: the saved table and the deposits already read
    python3 -B -m checks.triggers --save DIR       also save everything the checks used, for --replay
    python3 -B -m checks.triggers --replay DIR     the same checks from a saved run; no request, writes nothing (but see --review). A run whose list of blocks
                                                   has a gap, or does not end at the table's height, is damaged: exit 3. That does not
                                                   catch a forgery: whoever writes the folder can write a list that holds together
    python3 -B -m checks.triggers --replay DIR --review KEY --reason TEXT
                                                   put one alarm of that run on the list of reviewed alarms; also with --no-read or a new run
    python3 -B -m checks.triggers --full --node URL     read the whole history again (took 40 minutes; it now also opens the 49,539
                                                   transactions that returned a commitment: 41 minutes more, calculated)

The list of transfers is the trigger boxes on Ergo (readers/ergo_scan.py says what counts as one). The Rosen API list
(.cache/events/all.json, used as it is, its read time is printed) and the payouts found by checks/payouts.py
(state/payout-replay-*.json) are compared with it. One run at a time uses the table; a second one ends with exit 3. Checks:

  1 two triggers    TWO TRIGGERS FOR ONE DEPOSIT: two trigger boxes with one event id, or from one source transaction written in
                    two ways (case, 0x), which gives two ids, whatever chain the triggers name: bitcoin and bitcoin-runes are one.
                    That is a second payout being set up. SOURCE TRANSACTION ID IN AN ODD FORM: not 64 lower-case hex digits (with
                    0x in front for ethereum and binance, and only there), so two spellings of one id could hide in it.
  2 chain and API   TRIGGER NOT IN THE API LIST, unless it is newer than the list. API EVENT WITH NO TRIGGER, if the API says it is
                    completed or names a trigger, reward or payment; an event the API itself shows as stopped or as not triggered
                    is a listed difference. TRIGGER AND API DISAGREE on chains, recipient, source or Ergo transactions, or on an
                    amount by more than one unit. One unit, the token written otherwise, the sender, and a new trigger that the list
                    does not name yet for an event it does not show as triggered, stopped or completed are listed. API LISTS ONE EVENT
                    TWICE; each of its rows is compared. An API list more than a day older than the scan counts as not read.
  3 what became     reward or fraud (the two ways EventTrigger.es allows), or unspent, listed with its age.
    of it           TRIGGER SLASHED: spent as a fraud. TRIGGER SPENT OTHERWISE. TRIGGER SPENT, NO PAYOUT NAMED: the reward transaction
                    names no payment, or, for a transfer to Ergo, pays nothing to the recipient. ONE PAYMENT FOR TWO EVENTS. No
                    reward transaction of generation 1 names a payment (0 of 1,016), so there it is counted, not an alarm.
                    TRANSFER TO ERGO PAID NONE OF ITS TOKEN: the recipient got outputs, and nothing of the target token in them. What
                    he got is compared with the amount less both fees the trigger names. Less than that is listed, not an alarm: the
                    fees really taken can be above the declared ones.
                    TRIGGER SPENT, PAYOUT NOT FOUND: checks/payouts.py read the target chain for that time and matched no payout.
                    PAYOUT WITH NO TRIGGER: a payout matched to an event, or naming one in its call data, that has no trigger.
                    PAID BEFORE THE TRIGGER.
  4 the deposit     DEPOSIT NOT FOUND, FAILED, NOT CONFIRMED, NOT TO A LOCK WALLET, SMALLER or LARGER THAN CLAIMED, or IS A TRANSACTION OF
                    THE BRIDGE (one of its inputs is a lock, cold or retired wallet), on the source chain, for the newest DEPOSITS
                    triggers of each chain, every trigger an alarm of checks 1 to 3 names, every trigger that a deposit alarm on the
                    list of reviewed alarms is about, and every trigger whose deposit raised an alarm in an earlier run or was not read
                    in full then (see Deposit alarms). The others are counted as not checked. The first three stand alone. After
                    them each fault of a deposit is its own alarm; one that sends nothing to a lock wallet is not also called too small. A
                    deposit whose success no source confirms counts as not read, whatever else is wrong with it. One that was
                    not read is kept in a list and asked for again by every run until it is read in full.
  quiet             BRIDGE HAS GONE QUIET: at least QUIET_TRIGGERS triggers were made after the newest spend of any trigger, none of them
                    is spent, and the oldest of them has waited at least QUIET_HOURS hours. Triggers from before that spend do not
                    count. Times are those of the Ergo blocks, and the wait is counted up to the last block read, not up to the run: a
                    spend after that block is not known. When the last block of the table is more
                    than OLD_BLOCK seconds older than the run, or its time is not known, this counts as not read. The key holds the
                    transaction of that newest spend and the box of the oldest waiting trigger. So more transfers that wait do not
                    make a reviewed alarm new until they are more than twice as many (see Reviewed alarms), and the next spend ends it.
  waiting unpaid    TRANSFERS WAITING UNPAID: at least UNPAID_TRIGGERS triggers are not spent and have each waited UNPAID_HOURS hours or
                    more, whatever was spent since. The wait is counted up to the last block read, and a table that ends too early
                    counts as not read, both as for the quiet alarm. A transfer with a payout already found counts too, until its trigger
                    is spent, and the alarm says for how many that is so. The key holds the newest group: the trigger that last brought
                    the number of those that wait so long from below UNPAID_TRIGGERS to it (of several made in one block, the lowest
                    box id). The number is kept twice, for all of them and for those younger than STUCK_AFTER_H hours, from where the
                    reserve check calls a transfer STUCK. So a review holds while transfers join a group or are paid, up to twice the
                    number (see Reviewed alarms), and the next group is a new alarm, also while old ones are never spent. The table has the time of every trigger and every
                    spend, so the group is found again in each run and no run needs to have seen it.
  token pair        TARGET TOKEN DOES NOT BELONG TO THE SOURCE TOKEN: the token map does not pair the two. One line for each pair. A pair
                    that only an earlier official map had is accepted and listed (reference/tokensMap-earlier-releases.json).
  5 commitments     event ids that watchers reported and that never got a trigger: listed with age. No quorum agreed, nothing is owed.
  scan              UNKNOWN TRIGGER CONTRACT: a script with the lock wallet built in that contracts.json does not have.
                    TRIGGER NOT READABLE: a box with the watcher token whose registers cannot be read.
                    Blocks above the last one read, or a last block older than two hours, count as not read. So do, in every run, heights
                    that only the explorer's lists covered, until the whole history is read again from a node.

Not covered: whether the deposit asks for the recipient and target chain the trigger names; payouts outside the time and chains of
the state/payout-replay files; a contract made from a new template (it would show as API EVENT WITH NO TRIGGER, if the API lists it).
What a run did not look at is counted with the words NOT CHECKED. It does not change the exit code.

Reviewed alarms: state/trigger-reviewed.json lists alarms the operator has looked at, each with the date and a written reason. Such an
alarm is not resolved. Each run that raises it prints it, after the new ones, and it does not change the exit code. An
entry fits by the alarm's key: the kind, the thing it is about, and a hash of the facts it rests on (see `Findings.alarm` and `pinned`).
When a fact changes, the key changes and the alarm is new again. The payouts found for the event of a trigger are such facts, so an alarm
about a trigger is new again with the first payout and with each further one. The alarms about a token pair and about rows of the API list
leave them out. Ages, counts of other things, the status text of the API and the wording are not in the key.
The text of an alarm about a trigger names the payouts found for its event. A new alarm of the same kind about the same thing as an entry
that this run did not raise is printed with that entry: when it was reviewed, why, and its text at that time.
The keys of BRIDGE HAS GONE QUIET and TRANSFERS WAITING UNPAID do not say how many transfers wait. --review writes the number into the entry,
and the entry counts while at most twice as many wait. With more, the alarm is new. An entry without a number counts for any number.

Deposit alarms: a run that reads keeps every deposit alarm it raises in state/ergo-scan/deposit-alarms.json, reviewed or not: the trigger,
the kind, when it was first raised, and why. Every later run looks these deposits up again, whatever the age of the trigger. Such an alarm
leaves the file, and the report, only when the deposit was read and the fault is ruled out, and that run prints a line that says so. If the
deposit cannot be read, the alarm stands: "not read this run, raised before". If it was read and the fault is not ruled out, because
nothing proves that it succeeded or because another fault hides it, the alarm says that. It keeps its key, so a review of it holds. So does
an alarm whose trigger is no longer in the table. A deposit alarm that is only on the reviewed list stands in the same way. What such an
alarm rested on is not on that list, so a smaller, larger or bridge-paid deposit then shows as new, and the report says that it could not
be matched to the review. What an earlier run read of a deposit in this file is not used again: the source is asked.
The same file has a second list, of deposits that a run could not read in full and that have no alarm in the first: the trigger, since when,
and why. They are looked up again by every run, whatever their age, and each run that cannot read one counts it as not read. One leaves the
list when it is read in full, or when it raises an alarm and so is in the first list. A file without this list is valid.
--no-read uses the file and does not write it. --save keeps the file as the run found it, --replay uses that and never today's, and a run
saved before there was such a file is judged without one. A file that cannot be used, or cannot be written, is an alarm that cannot be
reviewed; one that cannot be used is left as it is.

A missing file is an empty list. A file or an entry that cannot be used is an alarm, and that alarm cannot be reviewed.
Only --review writes the file. It adds one entry for an alarm that its own run raised, and changes no other entry. It takes the place of an
entry only if that holds a size and the alarm has grown beyond it; the old size, date and reason stay in the new entry, under "earlier".
--save keeps the list as the run used it, and --replay uses that one, never today's.

Exit code: 0 no new alarm in what was checked, see the NOT CHECKED lines; 2 at least one alarm that is not on the list of reviewed
alarms; 3 no new alarm, but something could not be read. A wrong command line also exits 2. With --review: 0 the entry was written, 2 it
was refused, also when another run was at work just then, 3 the run could not be made.
"""
import argparse
import calendar
import collections
import fcntl
import fractions
import gzip
import hashlib
import json
import os
import pathlib
import re
import sys
import time
import urllib.parse

from checks import events as event_list
from checks import flows
from checks.reserves import STUCK_AFTER_H, alarm
from checks.reserves import text as raw_text
from readers import ReaderError, SourceError, _http, deposits, ergo_scan
from readers._http import need

ROOT = pathlib.Path(__file__).resolve().parent.parent
PAYOUTS = ROOT / "state"
DEPOSIT_CACHE = ROOT / ".cache/ergo-scan/deposits.json"
TOKEN_MAP = ROOT / "reference/tokensMap-public-launch-7.2.0.json"
REVIEWED = ROOT / "state/trigger-reviewed.json"
EARLIER_MAPS = ROOT / "reference/tokensMap-earlier-releases.json"
DEPOSITS = 20           # newest triggers of each source chain whose deposit is looked up
LIST_LAG = 3600         # seconds the API list may be behind the chain
NOT_TRIGGERED_YET = ("CREATED", "processing")   # statuses with which the API list may still lack the trigger; "processing" is the old word for all in flight
LIST_AGE = 86400        # seconds the API list may be older than the scan before it counts as not read
SHOW = 40               # lines of one listed difference
SHORT = "transfers to Ergo that got less than the amount less both fees, the largest shortfall by share first"
NOT_RAISED = "reviewed, not raised by this run"
CLEARED = "deposit alarms raised by an earlier run that this run clears"
SHOW_OF = {SHORT: 10, NOT_RAISED: 10 ** 9, CLEARED: 10 ** 9}
QUIET_TRIGGERS = 3      # this many triggers made since the newest spend of any trigger, all of them unspent
QUIET_HOURS = 12        # and the oldest of them has waited this many hours: then the bridge has gone quiet
UNPAID_TRIGGERS = 3     # this many triggers unspent, whatever was spent since
UNPAID_HOURS = 12       # and each of them for this many hours: then transfers are waiting unpaid
DEPOSIT_KINDS = ("DEPOSIT NOT FOUND", "DEPOSIT FAILED", "DEPOSIT NOT CONFIRMED", "DEPOSIT IS A TRANSACTION OF THE BRIDGE", "DEPOSIT NOT TO A LOCK WALLET",
                 "DEPOSIT SMALLER THAN CLAIMED", "DEPOSIT LARGER THAN CLAIMED")
# the keys of these rest on what was read of the deposit, those of the other kinds only on the trigger
HAS_FACTS = ("DEPOSIT IS A TRANSACTION OF THE BRIDGE", "DEPOSIT SMALLER THAN CLAIMED", "DEPOSIT LARGER THAN CLAIMED")
NOT_IN_FULL = "deposit not read in full"        # stands for the kind of an entry in the list of unread deposits
# what a trigger box says. Its height and time are left out: they change when a block is replaced
SAYS = ("box", "tx", "contract", "event", "source_tx", "from", "to", "from_address", "to_address", "amount", "bridge_fee", "network_fee", "source_token",
        "target_token")
API_SAYS = ("id", "eventId", "fromChain", "toChain", "fromAddress", "toAddress", "sourceTxId", "triggerTxId", "spendTxId", "paymentTxId", "amount", "bridgeFee",
            "networkFee")
OLD_BLOCK = 7200        # seconds the last block read may be older than the scan. It has 10 confirmations, which take about 20 minutes
BLOCK = 120             # seconds, for the age of a box whose time was not read
now = time.time


def seconds(text):
    """Unix seconds of "2026-12-24T18:43:50Z" or "2026-12-24 18:43:50"."""
    return calendar.timegm(time.strptime(text[:19].replace("T", " "), "%Y-%m-%d %H:%M:%S"))


def when(t):
    return "unknown time" if t is None else time.strftime("%Y-%m-%d %H:%M", time.gmtime(t))


def age(s):
    return f"{s / 86400:.1f} days" if s >= 86400 else f"{s / 3600:.1f} hours"


def shown(text, limit=80):
    """Text a stranger wrote, safe for a terminal."""
    text = ascii(str(text))[1:-1]
    return text if len(text) <= limit else text[:limit] + "..."


def no_path(text):
    """The text of a system error can hold a path of this machine."""
    return re.sub(r"(/[\w.~-]+){2,}", "(path)", str(text))


def said(e):
    """A reader's error for the report."""
    return shown(f"{type(e).__name__}: {no_path(e)}", 200) if isinstance(e, ReaderError) else type(e).__name__


def bare(txid):
    text = str(txid).strip().lower()
    return text[2:] if text.startswith("0x") else text


def usual_form(chain, txid):
    return re.fullmatch(("0x" if chain in ("ethereum", "binance") else "") + "[0-9a-f]{64}", txid) is not None


def api_status(e):
    """The API's status in a few words. The reason the API gives with a status like Invalid or Seized is left out here: a line of an alarm has
    no room for all of it, and a part of it can say something else than the whole. The traffic report and the custody file have it whole."""
    return shown(event_list.status_text(e), 160) if event_list.own_status(e) else f"API status {shown(e['status'], 90)}"


def name(t, api):
    e = api.get(t["event"])
    said_there = f", {api_status(e)}" if e and e["status"] != "COMPLETED" else ""
    return (f"event {e['id'] if e else 'not in the API list'} ({t['event']}) {shown(t['from'], 20)} to {shown(t['to'], 20)}, trigger {t['box']} of "
            f"{when(t['time'])}{said_there}")


def pinned(t):
    """The facts of a trigger that a review rests on: what the box says, and which transaction spent it, how, and naming which payment."""
    return {k: t[k] for k in SAYS} | {"spent": t["spent"] and {k: t["spent"][k] for k in ("tx", "kind", "payment")}}


def api_pinned(e):
    """The same for a row of the API list. Its status text is left out, and so are the name and the decimals of its token."""
    return {k: None if e.get(k) is None else str(e[k]) for k in API_SAYS} | {"token": (e.get("lockToken") or {}).get("id"), "completed": e["status"] == "COMPLETED"}


def in_order(rows):
    return sorted(rows, key=lambda x: json.dumps(x, sort_keys=True))


def key_of(kind, about, facts):
    """KIND/THING/HASH, safe to paste into a shell. The hash is over the kind, the thing and the facts, all in full."""
    digest = hashlib.sha256(json.dumps([kind, about, facts], sort_keys=True).encode()).hexdigest()[:32]
    return "/".join([re.sub("[^a-z]+", "-", kind.lower()), re.sub("[^0-9A-Za-z._-]", "_", str(about))[:80], digest])


def payouts_of(rows):
    """{event: [[chain, txid], ...]}: the payouts matched to an event and those that name it, in an order of their own."""
    found = collections.defaultdict(set)
    for r in rows:
        for event in {r["event"], *r["named"]} - {None}:
            found[event].add((r["chain"], r["txid"]))
    return {event: [list(x) for x in sorted(ids)] for event, ids in found.items()}


class Findings:
    def __init__(self, payouts=None):
        """payouts: what `payouts_of` gives. flagged: the triggers whose deposit is looked up whatever their age."""
        self.alarms, self.lists, self.unread, self.flagged, self.payouts = [], collections.OrderedDict(), [], {}, payouts or {}
        self.deposit_alarms, self.passed = {}, {}       # what judge_deposits raised, and which faults it ruled out, by trigger box
        self.not_in_full = {}       # the deposits it could not judge in full, as entries of the list of unread deposits

    def alarm(self, kind, about, facts, text, *triggers, chain=None, size=None, more=None):
        """about: the id of the thing. facts: what the alarm rests on besides its triggers, whose own facts and payouts always go into the key.
        size: how large it is, for an alarm whose key does not say it (see `SIZES`).
        more: figures for the short sentence on the page (checks/plain.py) that are in no fact. They are not in the key."""
        for event in dict.fromkeys(t["event"] for t in triggers if self.payouts.get(t["event"])):
            text += (f"; payouts found for {'this event' if len({t['event'] for t in triggers}) == 1 else f'event {event}'}: "
                     + ", ".join(f"{shown(on, 20)} {shown(txid)}" for on, txid in self.payouts[event]))
        a = alarm(f"{kind}: {text}", *([chain] if chain else []), *(t["to"] for t in triggers))
        a.key = key_of(kind, about, {"triggers": in_order(pinned(t) | {"payouts": self.payouts.get(t["event"], [])} for t in triggers), **facts})
        a.whole = a.key.split("/")[1] == str(about)      # else the key does not show all of what the alarm is about
        a.size = size
        a.about, a.facts, a.triggers, a.more = about, facts, triggers, more
        a.no_facts = False      # True: what it rests on was not read this run, so its key says nothing about the review
        self.alarms.append(a)
        self.flagged.update((t["box"], t) for t in triggers)

    def note(self, title, line):
        self.lists.setdefault(title, []).append(line)


# ---------------------------------------------------------------- the checks, on data already read

def two_triggers(triggers, api, F):
    groups = collections.defaultdict(dict)
    for t in triggers:
        groups["source", bare(t["source_tx"])][t["box"]] = t
        groups["id", t["event"]][t["box"]] = t
        if not usual_form(t["from"], t["source_tx"]):
            F.alarm("SOURCE TRANSACTION ID IN AN ODD FORM", t["event"], {}, f"{name(t, api)}: {shown(t['source_tx'])}", t)
    told = set()
    for group in groups.values():
        if len(group) > 1 and frozenset(group) not in told:
            told.add(frozenset(group))
            rows = sorted(group.values(), key=lambda t: t["height"])
            ids = {t["event"] for t in rows}
            what = "one event id" if len(ids) == 1 else f"{len(ids)} event ids, one source transaction"
            F.alarm("TWO TRIGGERS FOR ONE DEPOSIT", rows[0]["event"] if len(ids) == 1 else bare(rows[0]["source_tx"]), {},
                    f"{len(rows)} trigger boxes, {what} {shown(rows[0]['source_tx'])}: "
                    + "; ".join(f"{name(t, api)}, {'unspent' if not t['spent'] else 'spent (' + t['spent']['kind'] + ') by ' + t['spent']['tx']}" for t in rows), *rows)
    return len(told)


def compare(t, e, api, window, scan_time, counts, F):
    """One trigger with one row of the API list."""
    wrong = [(k, a, b) for k, a, b in (
        ("from chain", t["from"], e["fromChain"]), ("to chain", t["to"], e["toChain"]), ("recipient", t["to_address"], e["toAddress"]),
        ("source transaction", t["source_tx"], e["sourceTxId"])) if a != b]
    if e["triggerTxId"] != t["tx"]:
        if e["triggerTxId"] is None and e["status"] in NOT_TRIGGERED_YET and t["time"] is not None and t["time"] > seconds(window["read_from"]) - LIST_LAG:
            F.note("trigger not yet named in the API list", name(t, api))
        else:
            wrong.append(("trigger transaction", t["tx"], e["triggerTxId"]))
    spent = t["spent"] and t["spent"]["tx"]
    if e["spendTxId"] != spent:
        if e["spendTxId"] is None and t["spent"]["time"] > seconds(window["read_from"]) - LIST_LAG or spent is None and seconds(window["read_to"]) > scan_time:
            F.note("spent after the older of the two reads", name(t, api))
        else:
            wrong.append(("reward transaction", spent, e["spendTxId"]))
    for k, a, b in (("amount", t["amount"], e["amount"]), ("bridge fee", t["bridge_fee"], e["bridgeFee"]), ("network fee", t["network_fee"], e["networkFee"])):
        if int(a) != int(b):
            if abs(int(a) - int(b)) > 1:
                wrong.append((k, str(int(a)), str(int(b))))
            else:
                F.note("trigger and API differ by one unit", f"event {e['id']} ({t['event']}): {k} {a} on chain, {b} in the API")
    if wrong:
        F.alarm("TRIGGER AND API DISAGREE", t["event"], {"API row": str(e["id"]), "differs": wrong},
                name(t, api) + ": " + "; ".join(f"{k} {shown(a)} on chain, {shown(b)} in the API" for k, a, b in wrong), t)
    if t["spent"] and t["spent"]["payment"] and t["to"] != "ergo" and bare(t["spent"]["payment"]) != bare(e["paymentTxId"] or ""):
        F.note("payment named on Ergo is not the one the API gives", f"{name(t, api)}: {shown(t['spent']['payment'])} on Ergo, "
               f"{shown(e['paymentTxId'] or 'none')} in the API")
    counts["token"] += t["source_token"] != ((e["lockToken"] or {}).get("id"))
    counts["sender"] += t["from_address"] != e["fromAddress"]


def against_api(triggers, by_event, events, window, scan_time, F):
    listed_from = seconds(window["read_from"])
    api, rows = {e["eventId"]: e for e in events}, collections.defaultdict(list)
    for e in events:
        rows[e["eventId"]].append(e)
    for event, es in rows.items():
        if len(es) > 1:
            F.alarm("API LISTS ONE EVENT TWICE", event, {"API rows": in_order(map(api_pinned, es))}, f"{len(es)} rows with event id {shown(event)}: events "
                    + ", ".join(shown(e["id"], 20) for e in es), chain=es[0]["toChain"])
    if scan_time - listed_from > LIST_AGE:
        F.unread.append(f"the API list: it was read {age(scan_time - listed_from)} before the scan, so a trigger it lacks may only be newer. Run checks.events")
    counts = collections.Counter()
    for t in triggers:
        if t["event"] not in rows:
            counts["trigger only"] += 1
            if t["time"] is not None and t["time"] > listed_from - LIST_LAG:
                F.note("triggers newer than the API list", name(t, api))
            else:
                F.alarm("TRIGGER NOT IN THE API LIST", t["event"], {}, name(t, api), t)
            continue
        counts["both"] += 1
        for e in rows[t["event"]]:
            compare(t, e, api, window, scan_time, counts, F)
    if counts["token"]:
        F.note("other figures", f"source token written differently in the API, or missing there: {counts['token']} events")
    if counts["sender"]:
        F.note("other figures", f"sender address written differently in the API: {counts['sender']} events")
    for e in events:
        if e["eventId"] in by_event:
            continue
        counts["API only"] += 1
        line = (f"event {e['id']} ({shown(e['eventId'])}) {shown(e['fromChain'], 20)} to {shown(e['toChain'], 20)}, deposit {when(e['timestamp'])}, "
                f"{api_status(e)}")
        names = [f"{k} {shown(e[k])}" for k in ("triggerTxId", "spendTxId", "paymentTxId") if e.get(k)]
        if not names and e["status"] != "COMPLETED":
            F.note("API events with no trigger, which the API does not show as triggered either", line)
        elif e["timestamp"] > scan_time - 86400 and seconds(window["read_to"]) > scan_time:
            F.note("API events newer than the scan", line)
        else:
            F.alarm("API EVENT WITH NO TRIGGER", e["eventId"], {"API row": api_pinned(e)}, f"{line}; {', '.join(names) or 'no transaction named'}",
                    chain=e["toChain"])
    return counts


def outcomes(triggers, api, at, F):
    kinds, payers, unnamed = collections.Counter(), collections.defaultdict(list), 0
    for t in triggers:
        s = t["spent"]
        kinds[s["kind"] if s else "unspent"] += 1
        if s is None:
            F.note("unspent triggers", f"{name(t, api)}: open for {age(at - t['time'])}")
        elif s["kind"] == "fraud":
            F.alarm("TRIGGER SLASHED", t["event"], {}, f"{name(t, api)}: spent as a fraud by {s['tx']} on {when(s['time'])}", t)
        elif s["kind"] != "reward":
            F.alarm("TRIGGER SPENT OTHERWISE", t["event"], {}, f"{name(t, api)}: {s['tx']} on {when(s['time'])} is neither a reward nor a fraud transaction", t)
        elif t["to"] == "ergo":
            if not s["outputs_to_recipient"]:
                F.alarm("TRIGGER SPENT, NO PAYOUT NAMED", t["event"], {},
                        f"{name(t, api)}: the reward transaction {s['tx']} pays nothing to {shown(t['to_address'])}", t)
            elif s.get("paid_to_recipient") == "0":
                F.alarm("TRANSFER TO ERGO PAID NONE OF ITS TOKEN", t["event"],
                        {"outputs to the recipient": s["outputs_to_recipient"], "paid": s["paid_to_recipient"]},
                        f"{name(t, api)}: the reward transaction {s['tx']} gives {shown(t['to_address'])} "
                        f"{s['outputs_to_recipient']} outputs and nothing of token {shown(t['target_token'])}", t)
            if s["payment"]:
                F.note("other figures", f"{name(t, api)}: a transfer to Ergo whose reward transaction names another payment, {shown(s['payment'])}")
        elif s["payment"] is None and t["contract"].startswith("1:"):
            unnamed += 1
        elif not s["payment"]:
            F.alarm("TRIGGER SPENT, NO PAYOUT NAMED", t["event"], {}, f"{name(t, api)}: the reward transaction {s['tx']} of {when(s['time'])} names no payment", t)
        else:
            payers[t["to"], bare(s["payment"])].append(t)
    for (_, payment), rows in payers.items():
        if len({t["event"] for t in rows}) > 1:
            F.alarm("ONE PAYMENT FOR TWO EVENTS", payment, {}, f"payment {shown(payment)} is named by {len(rows)} reward transactions: "
                    + "; ".join(name(t, api) for t in rows), *rows)
    return kinds, unnamed


def read_up_to(triggers, meta, at, what, F):
    """(until when a wait is counted, what the table ends with), or None when the table ends too long before the run, and then `what` counts as
    not read. `at`: the time of the run. A wait ends with the table: a spend after its last block is not known."""
    times = [x for t in triggers for x in (t["time"], t["spent"] and t["spent"]["time"]) if x is not None]
    # without the time of the last block the table is only known to reach its newest box
    end = meta.get("scanned_to_time") or max(times, default=None)
    if end is None or at - end > OLD_BLOCK:
        F.unread.append(f"{what}: not checked: the table ends at {when(end)} UTC, "
                        f"{age(at - end) if end else 'an unknown time'} before this run{'' if meta.get('scanned_to_time') else '. That is its newest box, the time of its last block is not in it'}")
        return None
    return min(at, end), "the last block read" if meta.get("scanned_to_time") else "the newest box of the table"


def waiting_line(t, api):
    return (f"event {api[t['event']]['id'] if t['event'] in api else 'not in the API list, ' + t['event']}, {shown(t['from'], 20)} to {shown(t['to'], 20)}, "
            f"trigger of {when(t['time'])}")


def first_of(rows):
    return f"{'; '.join(rows[:SHOW])}{f'; and {len(rows) - SHOW} more' if len(rows) > SHOW else ''}"


def gone_quiet(triggers, api, meta, at, F):
    """Several transfers wait, and no trigger was spent since the first of them. `at`: the time of the run."""
    reach = read_up_to(triggers, meta, at, "whether the bridge has gone quiet", F)
    if reach is None:
        return
    seen, ends_with = reach
    last = max((t["spent"] for t in triggers if t["spent"]), key=lambda s: (s["time"], s["height"], s["tx"]), default=None)
    waiting = sorted((t for t in triggers if not t["spent"] and (last is None or t["time"] > last["time"])), key=lambda t: (t["time"], t["height"], t["box"]))
    if len(waiting) < QUIET_TRIGGERS or seen - waiting[0]["time"] < QUIET_HOURS * 3600:
        return
    F.alarm("BRIDGE HAS GONE QUIET", last["tx"] if last else "no-spend", {"oldest waiting trigger": waiting[0]["box"]},
            f"{len(waiting)} transfers have a trigger on Ergo that is not spent, and no trigger was spent since "
            f"{when(last['time']) + ' UTC (transaction ' + last['tx'] + ')' if last else 'the table begins'}; the oldest has waited "
            f"{(seen - waiting[0]['time']) / 3600:.1f} hours up to {ends_with}, {when(seen)} UTC. This alarm stands from {QUIET_TRIGGERS} such transfers and {QUIET_HOURS} hours on. "
            f"Waiting: {first_of([waiting_line(t, api) for t in waiting])}", size={"waiting": len(waiting)},
            more={"waiting": len(waiting), "last": last and last["tx"], "since": last and when(last["time"]), "hours": f"{(seen - waiting[0]['time']) / 3600:.1f}"})


def long_unspent(triggers, seen):
    """The triggers that at `seen` have been unspent for UNPAID_HOURS or more, oldest first."""
    return sorted((t for t in triggers if not t["spent"] and seen - t["time"] >= UNPAID_HOURS * 3600), key=lambda t: (t["time"], t["height"], t["box"]))


def still_waiting(inputs):
    """The events of those triggers in the inputs of a run, by their number in the API list, or None when the table ends too long before the run."""
    rows, numbers = list(inputs["table"]["triggers"].values()), {e["eventId"]: e["id"] for e in inputs["events"]}
    reach = read_up_to(rows, inputs["table"]["meta"], inputs["now"], "", Findings())
    return None if reach is None else [shown(numbers.get(t["event"], t["event"])) for t in long_unspent(rows, reach[0])]


def newest_group(triggers, seen):
    """(when, the trigger) of the last time that a trigger, on being unspent for UNPAID_HOURS, brought the number of those that wait so long to
    UNPAID_TRIGGERS. Counted twice: all of them, and only those younger than STUCK_AFTER_H hours, so that old ones that are never spent do not
    hide new ones. What happens in one block counts together, and of several triggers made in it the lowest id is taken."""
    never, found = float("inf"), []
    for limit in (never, STUCK_AFTER_H * 3600):
        change, joins = collections.Counter(), collections.defaultdict(list)
        for t in triggers:
            begin, end = t["time"] + UNPAID_HOURS * 3600, min(t["time"] + limit, t["spent"]["time"] if t["spent"] else never)
            if begin <= seen and begin < end:
                joins[begin].append(t)
                change[begin] += 1
                change[end] -= 1
        n = 0
        for x in sorted(change):
            if n < UNPAID_TRIGGERS <= n + change[x]:
                found.append((x, min(joins[x], key=lambda t: t["box"])))
            n += change[x]
    return max(found, key=lambda f: (f[0], f[1]["box"]))


def waiting_unpaid(triggers, api, meta, at, F):
    """Several transfers have each waited long, whatever was spent since. `at`: the time of the run."""
    reach = read_up_to(triggers, meta, at, "whether transfers are waiting unpaid", F)
    if reach is None:
        return
    seen, ends_with = reach
    waiting = long_unspent(triggers, seen)
    if len(waiting) < UNPAID_TRIGGERS:
        return
    complete, start = newest_group(triggers, seen)

    def row(t):
        e, payouts = api.get(t["event"]), F.payouts.get(t["event"])
        return (waiting_line(t, api) + (f", {api_status(e)}" if e and event_list.own_status(e) else "")
                + (", payouts found for this event: " + ", ".join(f"{shown(on, 20)} {shown(txid)}" for on, txid in payouts) if payouts else ""))
    paid = sum(bool(F.payouts.get(t["event"])) for t in waiting)
    F.alarm("TRANSFERS WAITING UNPAID", "ergo", {"group": start["box"]},
            f"{len(waiting)} transfers have a trigger on Ergo that is still not spent after {UNPAID_HOURS} hours or more"
            f"{f'; for {paid} of them a payout was already found' if paid else ''}; the oldest has waited since "
            f"{when(waiting[0]['time'])} UTC, {(seen - waiting[0]['time']) / 3600:.1f} hours up to {ends_with}, {when(seen)} UTC. "
            f"This alarm stands from {UNPAID_TRIGGERS} such transfers on. Its newest group was complete at {when(complete)} UTC. "
            f"Waiting: {first_of([row(t) for t in waiting])}", size={"waiting": len(waiting)},
            more={"waiting": len(waiting), "paid": paid, "hours": f"{(seen - waiting[0]['time']) / 3600:.1f}"})


def ergo_amounts(triggers, api, book, F):
    """What the recipients of transfers to Ergo got, against the amount less both fees of the trigger."""
    counts, short = collections.Counter(), []
    for t in triggers:
        s = t["spent"]
        if t["to"] != "ergo" or not s or s["kind"] != "reward":
            continue
        token = book["tokens"].get(("ergo", t["target_token"].lower()))
        if s.get("paid_to_recipient") is None or token is None:
            counts["unknown"] += 1
            continue
        got, due = int(s["paid_to_recipient"]), (int(t["amount"]) - int(t["bridge_fee"]) - int(t["network_fee"])) * token[1]
        counts["equal" if got == due else "more" if got > due else "less"] += 1
        if got < due:
            short.append((fractions.Fraction(got, due), t["height"], f"{name(t, api)}: got {got} units of {shown(t['target_token'])}, amount less both fees is "
                          f"{due}: {got / due:.4f} of it"))
    for _, _, line in sorted(short):
        F.note(SHORT, line)
    lowest = f", lowest {float(min(short)[0]):.4f} of it" if short else ""
    return (f"   transfers to Ergo, the token the recipient got against the amount less both fees: equal {counts['equal']}, more {counts['more']}, "
            f"less {counts['less']}{lowest}" + (f"; NOT CHECKED: the amount of {counts['unknown']} transfers to Ergo" if counts["unknown"] else ""))


def token_pairs(triggers, book, F):
    """Whether the target token of each trigger is the one the token map pairs with its source token."""
    groups = collections.defaultdict(list)
    for t in triggers:
        a, b = (t["from"], t["source_token"].lower()), t["target_token"].lower()
        if a not in book["pairs"]:
            kind = "unknown"
        elif book["pairs"][a].get(t["to"]) == b:
            kind = "map"
        else:
            kind = next((release for release, pairs in book["earlier"] if pairs.get(a, {}).get(t["to"]) == b), "alarm")
        groups[kind, t["from"], t["source_token"], t["to"], t["target_token"]].append(t)
    counts = collections.Counter()
    for (kind, *pair), rows in sorted(groups.items()):
        counts[kind if kind in ("map", "unknown", "alarm") else "earlier"] += len(rows)
        times = [t["time"] for t in rows if t["time"] is not None]
        line = (f"{len(rows)} triggers from {shown(pair[0], 20)} token {shown(pair[1])} to {shown(pair[2], 20)} token {shown(pair[3])}, "
                f"{when(min(times, default=None))} to {when(max(times, default=None))}")
        if kind == "alarm":
            F.alarm("TARGET TOKEN DOES NOT BELONG TO THE SOURCE TOKEN", "_".join(pair), {"pair": pair, "its triggers": in_order(map(pinned, rows))},
                    f"{line}: the token map does not pair them; first event {rows[0]['event']}", chain=pair[2])
        elif kind == "unknown":
            F.note("NOT CHECKED: token pairs whose source token the token map does not have", line)
        elif kind != "map":
            F.note("token pairs accepted because an earlier official token map had them", f"{line}: token map of release {kind}")
    return (f"   token pairs: {counts['map']} as in the token map, {counts['earlier']} as in an earlier official map, {counts['alarm']} in none; "
            f"NOT CHECKED: {counts['unknown']} whose source token the token map does not have")


def load_payouts(folder):
    """{"rows": {(chain, txid): row}, "read": {chain: [[from, to], ...]}} from every payout-replay file; a later file wins."""
    rows, read, files = {}, collections.defaultdict(list), []
    for path in sorted(pathlib.Path(folder).glob("payout-replay-*.json")):
        doc = json.loads(path.read_text())
        files.append(path.name)
        for chain, c in doc["chains"].items():
            if not c.get("covered"):
                continue
            named = collections.defaultdict(set)
            for a in c["alarms"]:
                named[a["txid"]] |= set(re.findall(r"(?:names event|its call data ends with) ([0-9a-f]{64})", a["line"]))
            if c.get("payouts_checked"):
                read[chain].append([seconds(doc["since"]), seconds(doc["run"])])
            for r in c["rows"]:
                if r["class"] in ("matched", "alarm", "no-value"):
                    rows[f"{chain} {r['txid']}"] = {"chain": chain, "txid": r["txid"], "time": None if r["time"] == "unconfirmed" else seconds(r["time"]),
                                                    "class": r["class"], "event": r["event"] and r["event"]["eventId"].lower(), "named": sorted(named[r["txid"]])}
    return {"rows": rows, "read": dict(read), "files": files}


def against_payouts(triggers, by_event, api, payouts, F):
    paid, counts = collections.defaultdict(list), collections.Counter()
    for r in payouts["rows"].values():
        ids = [r["event"]] if r["event"] else r["named"]
        counts["NOT CHECKED: payouts that name no event"] += not ids
        for i in ids:
            if i not in by_event:
                counts["no trigger"] += 1
                F.alarm("PAYOUT WITH NO TRIGGER", i, {"chain": r["chain"], "payout": r["txid"], "matched": bool(r["event"])}, f"{r['chain']} {r['txid']} of {when(r['time'])} "
                        f"{'is matched to' if r['event'] else 'names'} event {i}, which has no trigger box on Ergo", chain=r["chain"], more={"paid": r["class"] == "matched"})
                continue
            counts["with a trigger"] += 1
            if r["class"] == "matched":
                paid[i].append(r)
                first = min(by_event[i], key=lambda t: t["height"])
                if r["time"] is not None and first["time"] is not None and r["time"] < first["time"]:
                    F.alarm("PAID BEFORE THE TRIGGER", i, {"chain": r["chain"], "payout": r["txid"], "paid at": r["time"], "trigger at": first["time"]},
                            f"{name(first, api)}: paid by {r['chain']} {r['txid']} at {when(r['time'])}", first)
    for t in triggers:
        s = t["spent"]
        if not s or s["kind"] != "reward" or t["to"] == "ergo":
            continue
        if t["event"] in paid:
            counts["spent and paid"] += 1
        elif any(a <= t["time"] and s["time"] <= b for a, b in payouts["read"].get(t["to"], ())):
            counts["spent, not found"] += 1
            F.alarm("TRIGGER SPENT, PAYOUT NOT FOUND", t["event"], {}, f"{name(t, api)}: spent by reward transaction {s['tx']} of {when(s['time'])}, and no payout "
                    f"on {shown(t['to'], 20)} is matched to it; payment named on Ergo: {shown(s['payment']) if s['payment'] else 'none'}", t)
        else:
            counts["NOT CHECKED: target chain not read for its time"] += 1
    return counts


def commitments_only(table, by_event, api, F):
    tip, rows = table["meta"].get("chain_height", table["meta"]["scanned_to"]), []
    for event, e in table["events"].items():
        if event not in by_event:
            spent = sum(b[3] is not None for b in e["boxes"])
            rows.append((e["first"], f"event {'not in the API list' if event not in api else api[event]['id']} ({event}) at contract {e['contract']}: "
                         f"{len(e['boxes'])} commitments, {len(e['boxes']) - spent} unspent, first at height {e['first']}, about {age((tip - e['first']) * BLOCK)} ago"))
    unknown = [r for r in rows if "not in the API list" in r[1]]
    for title, group in (("commitments, no trigger, no API event", unknown), ("commitments and an API event, no trigger", [r for r in rows if r not in unknown])):
        for _, line in sorted(group, reverse=True):
            F.note(title, line)
    # the table proves itself here: the commitments spent into a trigger are as many as the watcher ids it counts
    for event, ts in by_event.items():
        e = table["events"].get(event, {"merged": [], "boxes": []})
        merged = len(e["merged"]) + sum(b[3] in {t["tx"] for t in ts} for b in e["boxes"])
        if merged != sum(t["watchers"] for t in ts):
            F.note("triggers whose commitments do not add up", f"{name(ts[0], api)}: {merged} commitments spent into it, it counts {sum(t['watchers'] for t in ts)}")
    return len(rows)


def scan_findings(table, F):
    for address, x in table["meta"].get("unknown_contracts", {}).items():
        if "first_seen" in x:       # a table from before the ids were kept
            n, first, facts = x["boxes"], x["first_seen"], {"boxes": x["boxes"], "first seen": x["first_seen"]}
        else:
            n, first, facts = len(x["boxes"]), min(x["boxes"], key=lambda k: (x["boxes"][k] or 0, k)), {"boxes": sorted(x["boxes"])}
        F.alarm("UNKNOWN TRIGGER CONTRACT", address, facts,
                f"{n} boxes at {address[:16]}...{address[-8:]}, whose script names the bridge's lock wallet; first seen: "
                f"box {first}. Its triggers are in no other check. Add it to contracts.json and read the history again")
    meta = table["meta"]
    ahead = meta.get("chain_height", 0) - meta["scanned_to"]
    if ahead > ergo_scan.QUIET:
        F.unread.append(f"heights {meta['scanned_to'] + 1} to {meta['chain_height']} of the trigger table: these blocks were not read one by one, and the explorer's "
                        "lists do not say how far they go. The table's height was not moved past them, and the next run goes on from there")
    elif meta["source"] == "explorer" and "scanned_to_time" in meta and seconds(meta["read_from"]) - meta["scanned_to_time"] > OLD_BLOCK:
        F.unread.append(f"the newest blocks of the trigger table: the last one the public nodes gave, height {meta['scanned_to']}, was "
                        f"{age(seconds(meta['read_from']) - meta['scanned_to_time'])} old at the time of the scan")
    if meta.get("lists_only"):
        low, high = meta["lists_only"]
        F.unread.append(f"NOT CHECKED: heights {low} to {high} of the trigger table: only the explorer's lists covered them, and a trigger these did not show is not in the "
                        "table. Only the whole history read again from a node (--full --node URL) covers them")
    for r in table["rejected"].values():
        line = f"{r['kind']} box {r['box']} at contract {r['contract']}, height {r['height']}: {shown(r['why'], 160)}"
        if r["readable"]:
            F.note("boxes at a bridge contract that do not count", line)
        elif r["kind"] == "trigger":
            F.alarm("TRIGGER NOT READABLE", r["box"], {"tx": r["tx"], "contract": r["contract"]}, line)
        else:
            F.note("commitments that cannot be read", line)


# ---------------------------------------------------------------- the deposit behind a trigger

def paired(entry):
    """{(chain, token id): {chain: token id}} of one entry of a token map."""
    ids = {chain: x["tokenId"].lower() for chain, x in entry.items()}
    return {(chain, token): ids for chain, token in ids.items()}


def load_book():
    """Lock wallets per chain; every wallet that holds or held the reserves, per chain; (chain, token id) -> (native, chain units per
    event unit); the token pairs of the token map, and those of earlier releases."""
    wallets = json.loads((ROOT / "wallets.json").read_text())["wallets"]
    locks, bridge, tokens, pairs = collections.defaultdict(list), collections.defaultdict(list), {}, {}
    for w in wallets:
        if w["role"] == "lock":
            locks[w["chain"]].append(w["address"].lower())
        if w["role"] in ("lock", "cold", "retired"):
            for chain in ("bitcoin", "bitcoin-runes") if w["chain"].startswith("bitcoin") else (w["chain"],):
                bridge[chain].append(w["address"].lower())
    for entry in json.loads(TOKEN_MAP.read_text())["tokens"]:
        least = min(x["decimals"] for x in entry.values())
        for chain, x in entry.items():
            tokens[chain, x["tokenId"].lower()] = (x["type"] == "native", 10 ** (x["decimals"] - least))
        pairs.update(paired(entry))
    earlier = [(m["release"], {k: v for entry in m["tokens"] for k, v in paired(entry).items()}) for m in json.loads(EARLIER_MAPS.read_text())["maps"]]
    return {"locks": dict(locks), "bridge": dict(bridge), "tokens": tokens, "pairs": pairs, "earlier": earlier}


def wanted_deposits(triggers, flagged, per_chain):
    """The newest triggers of each source chain, and the flagged ones."""
    by_chain = collections.defaultdict(list)
    for t in sorted(triggers, key=lambda t: (-t["height"], t["box"])):
        by_chain[t["from"]].append(t)
    chosen = {t["box"]: t for rows in by_chain.values() for t in rows[:per_chain]}
    chosen.update(flagged)
    return [chosen[k] for k in sorted(chosen, key=lambda k: (chosen[k]["from"], -chosen[k]["height"], k))]


def behind_the_list(by_event, text):
    """The triggers that a deposit alarm on the list of reviewed alarms is about: the event id is the second part of its key."""
    events = {key.split("/")[1] for key in reviewed_list(text)[0] if re.match("deposit-[^/]*/", key)}
    return [t for event in sorted(events) for t in by_event.get(event, ())]


def deposit_key(t):
    return f"{t['from']} {t['source_tx']}"


def read_deposits(wanted, cache, source, log, again=()):
    """{"chain txid": {"found": ..., ...} or {"error": text}}. What was seen confirmed and successful is not asked for again, unless it is
    in `again`: those that an earlier run alarmed about or did not read in full. A wrong answer must not stand for ever."""
    out = {}
    for t in wanted:
        key = deposit_key(t)
        if (key not in again or source is None) and key in cache and cache[key]["failed"] is False and "inputs" in cache[key]:
            out[key] = cache[key]
        elif t["from"] not in deposits.CHAINS:
            out[key] = {"error": "NOT COVERED: no reader for this chain"}
        elif source is None:
            out[key] = {"error": "not read: run without --no-read"}
        elif key not in out:
            try:
                got = deposits.outputs(t["from"], t["source_tx"], source)
                out[key] = {"found": got is not None, **({k: got[k] for k in ("confirmed", "failed", "inputs", "outputs", "receipt_from") if k in got} if got else {})}
                if got and got["confirmed"] and got["failed"] is False:
                    cache[key] = out[key]
            except (ReaderError, KeyError, IndexError, TypeError, ValueError, AttributeError) as e:
                out[key] = {"error": said(e)}
                log(f"deposit not read: {shown(key, 100)}")
    return out


def from_the_bridge(d, chain, book):
    """The bridge wallet among the inputs of a deposit, or None. On Ethereum and Binance anyone can write a Transfer log that names the
    wallet as sender, so there a log counts only if it moves something of a token of the map."""
    for i in d.get("inputs", ()):
        moved = any(x["amount"] and (chain, x["token"].lower()) in book["tokens"] for x in i["tokens"] or ())
        if (i["address"] or "").lower() in book["bridge"].get(chain, ()) and (moved or not i["tokens"] or i["amount"]):
            return i["address"]


def judge_deposits(wanted, read, book, api, F, at=0):
    counts, no_inputs = collections.defaultdict(collections.Counter), 0        # the alarms here bind the source transaction with the trigger

    def fault(kind, facts, why):
        F.alarm(kind, t["event"], facts, f"{here}: {why}", t)
        F.deposit_alarms[t["box"], kind] = {"kind": kind, "event": t["event"], "box": t["box"], "from": t["from"], "to": t["to"], "source_tx": t["source_tx"],
                                            "raised": ergo_scan.stamp(at), "why": why, "facts": facts, "key": F.alarms[-1].key}

    def not_in_full(why):
        F.not_in_full[t["box"], NOT_IN_FULL] = {"event": t["event"], "box": t["box"], "from": t["from"], "to": t["to"], "source_tx": t["source_tx"],
                                                "since": ergo_scan.stamp(at), "why": why}
    for t in wanted:
        d, chain = read[deposit_key(t)], shown(t["from"], 20)
        here = f"{name(t, api)}: source transaction {shown(t['source_tx'])}"
        if "error" in d:
            counts[chain]["not read"] += 1
            F.unread.append(f"deposit of {here}: {shown(d['error'], 200)}")
            not_in_full(shown(d["error"], 200))
            continue
        no_inputs += d["found"] and "inputs" not in d
        bad = None
        if not d["found"]:
            bad = ("DEPOSIT NOT FOUND", "the source chain knows no such transaction")
        elif d["failed"]:
            bad = ("DEPOSIT FAILED", "the transaction was reverted")
        elif not d["confirmed"]:
            bad = ("DEPOSIT NOT CONFIRMED", "it is in no block")
        if bad:
            counts[chain]["alarm"] += 1
            fault(bad[0], {}, bad[1])
            # each of these is asked only when the ones before it were ruled out
            F.passed[t["box"]] = ({"DEPOSIT NOT FOUND"} if d["found"] else set()) | ({"DEPOSIT NOT CONFIRMED"} if d["found"] and d["confirmed"] else set())
            continue
        # from here on nothing hides anything else: an alarm that was reviewed must not cover a fault, or a gap, that it does not name
        if d["failed"] is not False:
            F.unread.append(f"deposit of {here}: no source says whether the transaction succeeded")
        before, payer, native_scale = len(F.alarms), from_the_bridge(d, t["from"], book), book["tokens"].get((t["from"], t["source_token"].lower()))
        mine = [o for o in d.get("outputs", ()) if (o["address"] or "").lower() in book["locks"].get(t["from"], ())]
        if payer:
            fault("DEPOSIT IS A TRANSACTION OF THE BRIDGE", {"paid by": payer.lower()}, f"it spends from the bridge's own wallet {shown(payer)}")
        if not mine:
            fault("DEPOSIT NOT TO A LOCK WALLET", {}, "none of its outputs goes to the bridge's lock wallet")
        elif native_scale is None:
            F.unread.append(f"deposit of {here}: it goes to the lock wallet, but token {shown(t['source_token'])} is not in the token map, amount not checked")
        else:
            native, scale = native_scale
            got = sum(o["amount"] if native else sum(x["amount"] for x in o["tokens"] or () if x["token"].lower() == t["source_token"].lower()) for o in mine)
            want = int(t["amount"]) * scale
            if got < want:
                fault("DEPOSIT SMALLER THAN CLAIMED", {"reached": str(got), "claimed": str(want)},
                      f"{got} units of {shown(t['source_token'])} reached the lock wallet, the trigger claims {want}")
            elif got >= want + scale:
                fault("DEPOSIT LARGER THAN CLAIMED", {"reached": str(got), "claimed": str(want)},
                      f"{got} units of {shown(t['source_token'])} reached the lock wallet, the trigger claims {want}")
        # a fault is ruled out only by a deposit that is known to have succeeded and of which nothing was left unread
        if d["failed"] is False and "inputs" in d and native_scale is not None:
            F.passed[t["box"]] = {k for k in DEPOSIT_KINDS if (t["box"], k) not in F.deposit_alarms and (mine or "CLAIMED" not in k)}
        else:
            not_in_full("no source says whether the transaction succeeded" if d["failed"] is not False else "its inputs are not known" if "inputs" not in d
                        else f"token {shown(t['source_token'])} is not in the token map, amount not checked")
        # each deposit is counted once
        counts[chain]["alarm" if len(F.alarms) > before else "token not in the map" if native_scale is None
                      else "not proven: as claimed by its call data, no source says that it succeeded" if d["failed"] is not False
                      else "found, to the lock wallet, token and amount as claimed"] += 1
    if no_inputs:
        F.unread.append(f"the inputs of {no_inputs} deposits: this saved run does not hold them, so whether the bridge itself paid is not known")
    return counts


# ---------------------------------------------------------------- the deposit alarms of earlier runs

def alarms_file():
    return ergo_scan.FOLDER / "deposit-alarms.json"


def file_text():
    """The file as it is on disk, or None if there is none. One that cannot be read is "", which is no such file either."""
    try:
        return alarms_file().read_bytes().decode()
    except FileNotFoundError:
        return None
    except (OSError, UnicodeDecodeError):
        return ""


def a_time(x):
    try:
        return re.fullmatch("[0-9]{4}(-[0-9]{2}){2}T([0-9]{2}:){2}[0-9]{2}Z", x) is not None and seconds(x) > 0
    except (TypeError, ValueError):
        return False


def raised_before(text):
    """({(box, kind): entry}, [what is wrong with the file]). The entries of the second list, the unread deposits, have the kind NOT_IN_FULL."""
    if text is None:
        return {}, []
    try:
        doc = json.loads(text, object_pairs_hook=once)
        rows = doc["deposit_alarms"]
        if not isinstance(rows, list):
            raise TypeError
    except (ValueError, TypeError, KeyError, RecursionError):
        return {}, ["the file is not a JSON object with a list named \"deposit_alarms\", so no alarm of it is known"]
    entries, wrong = {}, []
    for n, x in enumerate(rows, 1):
        x = x if isinstance(x, dict) else {}
        good = (x.get("kind") in DEPOSIT_KINDS and all(written(x.get(k)) for k in ("event", "box", "from", "to", "source_tx", "why", "key")) and a_time(x.get("raised"))
                and isinstance(x.get("facts"), dict) and len(x["key"].split("/")) == 3)
        if not good or (x["box"], x["kind"]) in entries:
            wrong.append(f"entry {n} ({shown(x.get('key'), 200)}) {'stands twice' if good else 'is not complete'}")
        else:
            entries[x["box"], x["kind"]] = x
    rows = doc.get("unread_deposits", [])       # a file from before this list has none
    if not isinstance(rows, list):
        rows, wrong = [], [*wrong, "\"unread_deposits\" is not a list, so no unread deposit of it is known"]
    for n, x in enumerate(rows, 1):
        x = x if isinstance(x, dict) else {}
        good = all(written(x.get(k)) for k in ("event", "box", "from", "to", "source_tx", "why")) and a_time(x.get("since"))
        if not good or (x["box"], NOT_IN_FULL) in entries:
            wrong.append(f"entry {n} of the unread deposits (event {shown(x.get('event'), 200)}) {'stands twice' if good else 'is not complete'}")
        else:
            entries[x["box"], NOT_IN_FULL] = x
    return entries, wrong


def file_doc(entries):
    """The file that holds these entries."""
    first = lambda x: x.get("raised") or x["since"]
    alarms, unread = ([entries[k] for k in entries if (k[1] == NOT_IN_FULL) is late] for late in (False, True))
    return {"about": "deposit_alarms: raised by checks/triggers.py. unread_deposits: deposits it could not read in full, with no alarm in the other list. Each "
                     "deposit is looked up again by every run until it is found correct, or read. Written by the runs, not by hand.",
            "deposit_alarms": sorted(alarms, key=lambda x: (first(x), x["event"], x["box"], x["kind"])),
            "unread_deposits": sorted(unread, key=lambda x: (first(x), x["event"], x["box"]))}


def dated(x, other):
    """The entry x, with the earlier of the two first dates."""
    k = "raised" if "raised" in x else "since"
    return dict(x, **{k: min(x[k], other[k])})


def its_triggers(x, by_box, by_event):
    """The triggers of the table that an entry is about: its own box or, when a replaced block took that away, those of its event."""
    return [by_box[x["box"]]] if x["box"] in by_box else by_event.get(x["event"], [])


def index(triggers):
    by_box, by_event = {t["box"]: t for t in triggers}, collections.defaultdict(list)
    for t in triggers:
        by_event[t["event"]].append(t)
    return by_box, by_event


def of_earlier_runs(inputs, triggers, api, F):
    """After judge_deposits: raises the deposit alarms of earlier runs that this run did not rule out, and says which it did.
    -> the entries the file should have after this run."""
    saved = inputs.get("deposit_alarms")
    if saved is None:       # a run from before there was such a file
        return {}
    entries, wrong = raised_before(saved["file"])
    (by_box, by_event), after = index(triggers), dict(F.deposit_alarms)

    def stands(mine):
        """Why an alarm of an earlier run stands."""
        read = mine and all("error" not in inputs["deposits"][deposit_key(t)] for t in mine)
        return "read this run, but this fault could not be ruled out, raised before" if read else "not read this run, raised before"
    for (box, kind), x in entries.items():
        if kind == NOT_IN_FULL:
            continue
        mine = its_triggers(x, by_box, by_event)
        again = [t["box"] for t in mine if (t["box"], kind) in F.deposit_alarms]
        since = f"first raised {when(seconds(x['raised']))} UTC"
        if again:
            for k in again:
                after[k, kind] = dated(after[k, kind], x)
        elif mine and all(kind in F.passed.get(t["box"], ()) for t in mine):
            others = sorted({k for t in mine for b, k in F.deposit_alarms if b == t["box"]})
            F.note(CLEARED, f"{kind}: {name(mine[0], api)}: source transaction {shown(x['source_tx'])}: {since}, "
                   + (f"and this fault is no longer there. The deposit has another: {', '.join(others)}" if others else "and now found correct"))
        else:
            after[box, kind] = x
            if box in by_box:
                F.alarm(kind, x["event"], x["facts"], f"{name(mine[0], api)}: source transaction {shown(x['source_tx'])}: {stands(mine)}, "
                        f"{since}: {shown(x['why'], 400)}", mine[0])
                F.alarms[-1].earlier = True
            else:       # its key cannot be made again without the trigger
                a = alarm(f"{kind}: event {shown(x['event'])}, {shown(x['from'], 20)} to {shown(x['to'], 20)}: source transaction {shown(x['source_tx'])}: not read this run, "
                          f"raised before, {since}: {shown(x['why'], 400)}; its trigger {shown(box)} is no longer in the table", x["to"])
                a.key, a.whole, a.no_facts = x["key"], True, False
                a.about, a.facts, a.triggers, a.earlier = x["event"], x["facts"], (x,), True
                F.alarms.append(a)
    # an alarm that was reviewed before the file had it
    for key, x in reviewed_list(inputs.get("reviewed"))[0].items():
        slug, event = key.split("/")[:2] if key.count("/") == 2 else ("", "")
        kind = next((k for k in DEPOSIT_KINDS if key_of(k, "", {}).split("/")[0] == slug), None)
        for t in by_event.get(event, ()) if kind else ():
            if (t["box"], kind) not in after and kind not in F.passed.get(t["box"], ()):
                F.alarm(kind, event, {}, f"{name(t, api)}: source transaction {shown(t['source_tx'])}: {stands([t])}, reviewed {x['reviewed']}", t)
                F.alarms[-1].no_facts, F.alarms[-1].earlier = kind in HAS_FACTS, True
    # the deposits not read in full. One with an alarm in the file is looked up for that, and stands there only
    unread = dict(F.not_in_full)
    for k, x in entries.items():
        if k[1] == NOT_IN_FULL:
            mine = its_triggers(x, by_box, by_event)
            for t in mine:
                if (t["box"], NOT_IN_FULL) in unread:
                    unread[t["box"], NOT_IN_FULL] = dated(unread[t["box"], NOT_IN_FULL], x)
            if not mine:
                unread[k] = x
                F.unread.append(f"deposit of event {shown(x['event'])}, {shown(x['from'], 20)} to {shown(x['to'], 20)}: source transaction {shown(x['source_tx'])}: "
                                f"not read in full since {when(seconds(x['since']))} UTC, and its trigger {shown(x['box'])} is no longer in the table")
    with_alarm = {box for box, _ in after}
    after.update((k, x) for k, x in unread.items() if k[0] not in with_alarm)
    for why in wrong:
        keyless(F, f"DEPOSIT ALARMS OF EARLIER RUNS NOT USABLE: state/ergo-scan/{alarms_file().name}: {why}. This run did not change the file")
    if saved["not_saved"]:
        keyless(F, f"DEPOSIT ALARMS NOT KEPT: state/ergo-scan/{alarms_file().name} could not be written ({saved['not_saved']}), so a later run may not look up the "
                "deposits this run alarms about")
    return after


def keyless(F, text):
    a = alarm(text)
    a.key = None
    F.alarms.append(a)


def keep_deposit_alarms(before, after):
    """Brings the file from `before` to `after`. Another run may have written meanwhile: only what this run changed is changed."""
    path, lock = alarms_file(), DEPOSIT_CACHE.with_name("deposit-alarms.lock")
    try:
        lock.parent.mkdir(parents=True, exist_ok=True)
        with open(lock, "a") as held:
            fcntl.flock(held, fcntl.LOCK_EX)       # held for the moment of the write only
            if path.is_symlink():       # the rename would replace the link and leave the file behind it as it was
                return "it is a symbolic link"
            text = file_text()
            now_there, wrong = raised_before(text)
            if wrong:
                return "what is there now cannot be used"
            new = dict(now_there)
            for k in before.keys() - after.keys():
                if now_there.get(k) == before[k]:
                    del new[k]
            for k, x in after.items():
                if before.get(k) != x:
                    new[k] = dated(x, now_there.get(k, x))
            if text is not None and new == now_there:
                return None
            tmp = path.with_name(path.name + ".tmp")
            with open(tmp, "w") as f:
                f.write(json.dumps(file_doc(new), indent=1) + "\n")
                f.flush()
                os.fsync(f.fileno())
            os.replace(tmp, path)
    except OSError as e:
        return type(e).__name__
    return None


# ---------------------------------------------------------------- the alarms the operator has reviewed

class Refused(Exception):
    """No entry was written, and why."""


# How large an alarm was when it was reviewed, for the kinds whose key does not say it: the fields that an entry of the list has for it.
# A fall, a rise or a spend: raw units. A difference from the Rosen API: both parts, ours less theirs. Transfers that wait: how many.
SIZES = (("figure", "decimals"), ("custody", "circulating", "decimals"), ("waiting",))
TIMES_WAITING = 2       # a review of waiting transfers counts for up to this many times their number


def size_of(x):
    """The size in an entry of the list, or None."""
    return next(({k: x[k] for k in names} for names in SIZES if all(type(x.get(k)) is int for k in names)
                 and 0 <= x.get("decimals", 0) < 100), None)


def still_covers(x, size):
    """Whether an entry of the list counts for an alarm that is this large now. size: as in SIZES, with the dust in raw units; None for an alarm
    without a size. It is compared with the size in the entry, never with an earlier run, so small steps add up."""
    if size is None:
        return True
    if "waiting" in size:       # an entry without a number counts for any number
        return "waiting" not in x or type(x["waiting"]) is int and size["waiting"] <= TIMES_WAITING * x["waiting"]
    old, more = size_of(x), size.get("dust", 0)
    if not old or old.keys() != size.keys() - {"dust"} or old["decimals"] != size["decimals"]:
        return False
    return all(min(0, old[k]) - more <= size[k] <= max(0, old[k]) + more for k in old if k != "decimals")       # another sign is another difference


def size_text(size, asset=None):
    if "waiting" in size:
        return f"{size['waiting']} transfer{'s' * (size['waiting'] != 1)} waiting"

    def plain(raw):
        text = raw_text(raw, size["decimals"])
        return text.rstrip("0").rstrip(".") if "." in text else text
    return (plain(size["figure"]) if "figure" in size else f"custody {plain(size['custody'])}, circulating {plain(size['circulating'])}") + (f" {asset}" if asset else "")


def what_it_covers(entry, asset=None):
    """[line] for the one who has just written this entry: up to what size it counts, and which review it takes the place of."""
    size, before = size_of(entry), (entry.get("earlier") or [None])[-1]
    if not size:
        return []
    L = [f"It counts for up to {TIMES_WAITING * size['waiting']} waiting transfers, twice the number now. With more, the alarm is open again" if "waiting" in size else
         f"It counts up to the size of now, {size_text(size, asset)}. If that grows by more than dust, the alarm is open again"]
    if before:
        L.append(f"It takes the place of the review of {before['reviewed']} at {size_text(before, asset)}, which is kept in the entry")
    return L


def written(x):
    return isinstance(x, str) and any(ch.isalnum() for ch in x)


def a_date(x):
    try:
        return re.fullmatch("[0-9]{4}-[0-9]{2}-[0-9]{2}", x) is not None and bool(time.strptime(x, "%Y-%m-%d"))
    except (TypeError, ValueError):
        return False


def once(pairs):
    """A JSON object in which no name stands twice. Python would keep the last one and drop the others without a word."""
    d = dict(pairs)
    if len(d) != len(pairs):
        raise ValueError("a name stands twice in one object")
    return d


def list_text():
    """The list as it is on disk, or None if there is no file. One that cannot be read is "", which is no list either."""
    try:
        return REVIEWED.read_bytes().decode()
    except FileNotFoundError:
        return None
    except (OSError, UnicodeDecodeError):
        return ""


def reviewed_list(text):
    """({key: entry}, [what is wrong with the list]). An entry that is not complete does not count."""
    if text is None:
        return {}, []
    try:
        rows = json.loads(text, object_pairs_hook=once)["reviewed"]
        if not isinstance(rows, list):
            raise TypeError
    except (ValueError, TypeError, KeyError, RecursionError):
        return {}, ["the file is not a JSON object with a list named \"reviewed\", so no entry of it counts"]
    entries, wrong = {}, []
    for n, x in enumerate(rows, 1):
        x = x if isinstance(x, dict) else {}
        lacks = [what for what, ok in (("the key of an alarm", written(x.get("key"))), ("the date it was reviewed, as YYYY-MM-DD", a_date(x.get("reviewed"))),
                                       ("a written reason", written(x.get("reason"))), ("the text of the alarm", written(x.get("alarm")))) if not ok]
        if lacks:
            wrong.append(f"entry {n} ({shown(x.get('key'), 200)}) does not count, it needs {', '.join(lacks)}")
        elif x["key"] in entries:
            wrong.append(f"entry {n} ({shown(x['key'], 200)}) does not count, an earlier entry has the same key")
        else:
            entries[x["key"]] = x
    return entries, wrong


def sort_alarms(F, text, events=()):
    """([(new alarm, [entry of the same kind and thing that this run did not raise, or its own entry if that is for a smaller size])],
    [(alarm, its entry)]) by the list of the run.
    What is wrong with the list is a new alarm without a key. events: those with a trigger in the table.
    checks.run --review writes alarms of the payout check and the reserve check into the same list. This check never raises them, so it does
    not list them as not raised."""
    entries, wrong = reviewed_list(text)
    for why in wrong:
        keyless(F, f"LIST OF REVIEWED ALARMS NOT USABLE: {why}")
    raised, gone = {a.key for a in F.alarms}, collections.defaultdict(list)
    for key, x in entries.items():
        if key not in raised and not key.startswith(("payouts/", "reserves/")):
            gone[key.rpartition("/")[0]].append(x)
            unseen = "; its event has no trigger in the table, so its deposit was not looked up" if re.match("deposit-[^/]*/", key) and key.split("/")[1] not in events else ""
            F.note(NOT_RAISED, f"{shown(key, 200)}, reviewed {x['reviewed']}: {shown(x['reason'], 2000)}; the alarm was: {shown(x['alarm'], 2000)}{unseen}")
    counts = lambda a: a.key in entries and still_covers(entries[a.key], getattr(a, "size", None))
    return [(a, [entries[a.key]] if a.key in entries else gone.get(a.key.rpartition("/")[0], []) if a.key else []) for a in F.alarms if not counts(a)], [
        (a, entries[a.key]) for a in F.alarms if counts(a)]


def add_review(key, reason, alarms):
    """Writes one entry for an alarm of this run. The only code that writes the list. An entry that is there is replaced only if it holds the size
    of the alarm and the alarm has grown beyond it."""
    if not written(reason):
        raise Refused("the reason is blank")
    found = next((a for a in alarms if a.key == key), None)
    if found is None:
        raise Refused(f"this run raised no alarm with the key {shown(key, 200)}")
    try:
        with ergo_scan.lock():      # two commands at once would lose an entry
            if REVIEWED.is_symlink():       # the rename would replace the link and leave the file behind it as it was
                raise Refused("the list is a symbolic link: put the file itself in its place")
            text = list_text()
            entries, wrong = reviewed_list(text)
            if wrong:
                raise Refused("the list must be put right first: " + "; ".join(wrong))
            old, size = entries.get(key), getattr(found, "size", None)
            if old and still_covers(old, size):
                raise Refused(f"this alarm is on the list already, reviewed {old['reviewed']}")
            if old and not size_of(old):
                raise Refused("the entry on the list does not say how large the alarm was, so it does not count: remove it by hand first")
            doc = {"reviewed": []} if text is None else json.loads(text)
            entry = {"key": key, "reviewed": time.strftime("%Y-%m-%d", time.gmtime(now())), "reason": " ".join(reason.split()), "alarm": str(found)} | {
                k: v for k, v in (size or {}).items() if k != "dust"}
            if old:
                before = old["earlier"] if isinstance(old.get("earlier"), list) else []
                entry = old | entry | {"earlier": before + [{"reviewed": old["reviewed"], "reason": old["reason"]} | size_of(old)]}
                doc["reviewed"][[x["key"] for x in doc["reviewed"]].index(key)] = entry
            else:
                doc["reviewed"].append(entry)
            tmp = REVIEWED.with_name(REVIEWED.name + ".tmp")
            try:
                tmp.write_text(json.dumps(doc, indent=1) + "\n")
                tmp.replace(REVIEWED)
            except OSError as e:
                raise Refused(f"the file could not be written: {type(e).__name__}") from None
    except ReaderError:     # only the lock raises it
        raise Refused("another run is at work, try again") from None
    return entry


# ---------------------------------------------------------------- report

def check(inputs):
    """Everything but the deposits. -> (Findings, facts for the report)."""
    table, F = inputs["table"], Findings(payouts_of(inputs["payouts"]["rows"].values()))
    triggers = sorted(table["triggers"].values(), key=lambda t: (t["height"], t["box"]))
    by_event = collections.defaultdict(list)
    for t in triggers:
        by_event[t["event"]].append(t)
    api = {e["eventId"]: e for e in inputs["events"]}
    scan_time = seconds(table["meta"]["read_from"])
    facts = {"triggers": triggers, "api": api}
    scan_findings(table, F)
    facts["doubled"] = two_triggers(triggers, api, F)
    facts["api_counts"] = against_api(triggers, by_event, inputs["events"], inputs["window"], scan_time, F)
    facts["kinds"], facts["unnamed"] = outcomes(triggers, api, inputs["now"], F)
    facts["payouts"] = against_payouts(triggers, by_event, api, inputs["payouts"], F)
    facts["commitments_only"] = commitments_only(table, by_event, api, F)
    gone_quiet(triggers, api, table["meta"], inputs["now"], F)
    waiting_unpaid(triggers, api, table["meta"], inputs["now"], F)
    F.flagged.update((t["box"], t) for t in behind_the_list(by_event, inputs.get("reviewed")))
    by_box = {t["box"]: t for t in triggers}
    of_file = [t for x in raised_before((inputs.get("deposit_alarms") or {}).get("file"))[0].values() for t in its_triggers(x, by_box, by_event)]
    F.flagged.update((t["box"], t) for t in of_file)
    facts["again"] = {deposit_key(t) for t in of_file}
    return F, facts


def to_keep(inputs, facts, wanted, book):
    """({(box, kind): entry} of the file as the run found it, the same as the run should leave it). None: the file is not to be touched."""
    before, wrong = raised_before(inputs["deposit_alarms"]["file"])
    F = Findings()
    F.payouts = payouts_of(inputs["payouts"]["rows"].values())
    judge_deposits(wanted, inputs["deposits"], book, facts["api"], F, inputs["now"])
    return None if wrong else (before, of_earlier_runs(inputs, facts["triggers"], facts["api"], F))


def at_size(a, x):
    """The number of waiting transfers at the review and now, for an entry that has one."""
    return f" at {size_text(size_of(x))}, now {a.size['waiting']}" if getattr(a, "size", None) and size_of(x) else ""


def report(inputs, F, facts, wanted, book):
    deposit_counts = judge_deposits(wanted, inputs["deposits"], book, facts["api"], F, inputs["now"])
    of_earlier_runs(inputs, facts["triggers"], facts["api"], F)
    sources, receipts = collections.defaultdict(collections.Counter), {}      # of each chain: who gave the receipts, None if not said
    for chain, key in {(t["from"], deposit_key(t)) for t in wanted}:
        sources[chain][inputs["deposits"][key].get("receipt_from")] += 1
    for chain, by in sources.items():
        if len(by) == 1:        # no number: every deposit looked up on this chain has its receipt from there
            receipts[chain] = "".join(f"receipts from {host}" for host in by if host)
        else:
            receipts[chain] = ", ".join(f"{by[host]} receipt{'s' if by[host] > 1 else ''} from {host}" for host in sorted(set(by) - {None}))
    ergo_line, pair_line = ergo_amounts(facts["triggers"], facts["api"], book, F), token_pairs(facts["triggers"], book, F)
    table, meta, triggers = inputs["table"], inputs["table"]["meta"], facts["triggers"]
    F.unread = list(inputs["errors"]) + F.unread
    new, reviewed = sort_alarms(F, inputs.get("reviewed"), {t["event"] for t in facts["triggers"]})      # a run saved before there was a list has none
    c, n = meta["counts"], facts["api_counts"]
    L = [f"Trigger check, {when(inputs['now'])} UTC",
         f"trigger table: Ergo read to height {meta['scanned_to']} from the {meta['source']}, {meta['read_from']} to {meta['read_to']}; whole history read "
         f"from the {meta['full_read']['source']} up to height {meta['full_read']['height']}",
         f"API list: {len(inputs['events'])} events, read {inputs['window']['read_from']} to {inputs['window']['read_to']}, used as it is",
         f"payouts: {len(inputs['payouts']['rows'])} rows of {', '.join(inputs['payouts']['files']) or 'no file'}"]
    if meta.get("chain_height", 0) > meta["scanned_to"]:
        L.append(f"NOT CHECKED: heights {meta['scanned_to'] + 1} to {meta['chain_height']}, where the blocks were not read")
    L += inputs["notes"]
    per = collections.Counter((t["contract"].split(":")[0], t["contract"].split(":")[1]) for t in triggers)
    L += ["", f"{c['triggers']} trigger boxes, {len({t['event'] for t in triggers})} event ids; {c['commitments']} commitment boxes for "
          f"{c['events_with_commitments']} event ids by {c['watchers']} watcher ids; {c['rejected']} boxes at these contracts do not count"]
    for g in sorted({g for g, _ in per}):
        L.append(f"  generation {g}: {sum(v for (x, _), v in per.items() if x == g)} triggers ("
                 + ", ".join(f"{chain} {v}" for (x, chain), v in sorted(per.items()) if x == g) + ")")
    L += ["", f"1. deposits with more than one trigger: {facts['doubled']}",
          f"2. in both lists {n['both']}, trigger only {n['trigger only']}, API only {n['API only']}",
          "3. triggers: " + ", ".join(f"{k} {v}" for k, v in sorted(facts["kinds"].items()))
          + (f"; NOT CHECKED: {facts['unnamed']} rewards of generation 1 name no payment" if facts["unnamed"] else ""),
          "   against the payouts on the target chains: " + (", ".join(f"{k} {v}" for k, v in sorted(facts["payouts"].items())) or "nothing to compare"),
          ergo_line, pair_line,
          f"4. deposits looked up: {len(wanted)} of {len(triggers)} triggers, the newest {inputs['per_chain']} of each source chain and every trigger an alarm "
          f"names. NOT CHECKED: the other {len(triggers) - len(wanted)}"]
    for chain in sorted({shown(t["from"], 20) for t in triggers} | set(deposits.CHAINS)):
        got = deposit_counts.get(chain)
        L.append(f"   {chain}: " + (", ".join(f"{k} {v}" for k, v in sorted(got.items())) if got
                                    else "no trigger looked up" if chain in deposits.CHAINS else "NOT COVERED")
                 + (f" ({receipts[chain]})" if receipts.get(chain) else ""))
    if "deposit_alarms" in inputs:
        kept = inputs["deposit_alarms"]["file"]
        kinds = [kind for _, kind in raised_before(kept)[0]]
        L.append("   deposit alarms of earlier runs, looked up again whatever their age: " + (
            f"{len(kinds) - kinds.count(NOT_IN_FULL)}, from state/ergo-scan/{alarms_file().name}" if kept is not None else
            f"none known, there was no file state/ergo-scan/{alarms_file().name}"))
        if NOT_IN_FULL in kinds:
            L.append(f"   deposits that earlier runs did not read in full, looked up again whatever their age: {kinds.count(NOT_IN_FULL)}")
    L.append(f"5. event ids with commitments and no trigger: {facts['commitments_only']}")
    L += ["", f"ALARMS: {len(new)} new, {len(reviewed)} reviewed"]
    for a, before in new:
        L += [f"  !! {a}", f"     key: {a.key or 'none, this alarm cannot be reviewed'}"]
        for x in before:
            if x["key"] == a.key:
                L += [f"     REVIEWED BEFORE, WHEN FEWER WAITED: this alarm was reviewed {x['reviewed']}: {shown(x['reason'], 2000)}",
                      f"     {size_text(size_of(x))} then, {a.size['waiting']} now; a review counts for up to twice the number" if size_of(x) else
                      "     its entry holds no usable number, so it does not count"]
                continue
            L.append(f"     {'REVIEWED BEFORE, NEW AGAIN: this alarm' if a.whole else 'PERHAPS REVIEWED BEFORE: an alarm whose key begins the same, but does not show all it is about,'} "
                     f"was reviewed {x['reviewed']}: {shown(x['reason'], 2000)}")
            L.append("     its facts could not be read this run, so it cannot be matched to the review" if a.no_facts
                     else "     the facts it rests on have changed since" if a.whole else "     either the facts have changed since, or it was about something else")
            if x["alarm"] != a:
                L.append(f"     its text when reviewed: {shown(x['alarm'], 2000)}")
    if reviewed:
        L += ["", f"REVIEWED, NOT EXPLAINED: {len(reviewed)}; the operator has seen these alarms and they still stand. They do not change the exit code"]
    for a, x in reviewed:
        L += [f"  -- {a}", f"     key: {a.key}", f"     reviewed {x['reviewed']}{at_size(a, x)}: {shown(x['reason'], 2000)}"]
        if x["alarm"] != a:
            L.append(f"     its text when reviewed: {shown(x['alarm'], 2000)}")
    for title, rows in F.lists.items():
        L += ["", f"listed, not an alarm: {title}: {len(rows)}"] + [f"  {x}" for x in rows[:SHOW_OF.get(title, SHOW)]]
        if len(rows) > SHOW_OF.get(title, SHOW):
            L.append(f"  and {len(rows) - SHOW_OF.get(title, SHOW)} more")
    if F.unread:
        L += ["", f"COULD NOT READ: {len(F.unread)}; this is not a clean result for them"] + [f"  {x}" for x in F.unread]
    code = 2 if new else 3 if F.unread else 0
    return L + ["", f"exit {code}"], code


# ---------------------------------------------------------------- reading, saving, replaying

class Counter:
    """Counts the requests of a run, per host."""

    def __enter__(self):
        self.hosts, self.real = collections.Counter(), _http._transport

        def counting(url, *rest):
            self.hosts[urllib.parse.urlsplit(url).netloc] += 1
            return self.real(url, *rest)
        _http._transport = counting
        return self

    def __exit__(self, *exc):
        _http._transport = self.real


def read_notes(got):
    """What a top-up did, for the report."""
    notes = [f"this run read from height {max(0, got['from_height'])}: {got['triggers_read']} triggers ({got['new_triggers']} new), {got['spends_read']} spends of "
             f"triggers, {got['commitments_read']} commitments, {got['other_deployments']} boxes of other deployments of the same contracts; "
             f"{got['opened']} other transactions that spent a commitment opened, {got['found_by_commitments']} triggers found in them. "
             f"NOT CHECKED: {got['not_asked']} unspent commitments of older contracts, not looked up again"]
    b = got["blocks"]
    if b and b["rows"]:
        first, end = b["rows"][0], b["rows"][-1]
        notes.append(f"blocks {first[0]} to {end[0]} read one by one from {', '.join(sorted({r[6] for r in b['rows']}))}: {len(b['rows'])} blocks, "
                     f"{sum(r[5] for r in b['rows'])} transactions, {sum(len(r[7]) for r in b['rows'])} boxes with a script of the bridge; the last is {end[1]}")
    elif b and not b["stopped"]:
        notes.append(f"no new block with {ergo_scan.BLOCK_CONFIRMATIONS} confirmations: the block at height {b['to']} is still the one saved")
    if b and b["nodes"]:
        notes.append(f"the headers come from {b['nodes'][0]}, and {b['nodes'][1]} has the same block at the top")
    for node, why in b["dropped"] if b else ():
        notes.append(f"public node not used: {node}: {shown(no_path(why), 200)}")
    for what, rows in got["missed"].items():
        for at, k in rows:
            notes.append(f"FOUND ONLY BY READING THE BLOCKS, now in the table: {'box' if what == 'boxes' else 'the spend of box'} {k} at height {at}")
    for at, k, txid in got["denied"]:
        notes.append(f"NOT TAKEN FROM THE EXPLORER: it says that transaction {txid} spent commitment box {k} at height {at}, and the block there does not hold that "
                     "spend. The box stays open in the table")
    for t in got["gone"]:
        notes.append(("NO LONGER ON CHAIN after a block was replaced: " if t["replaced"] else "NOT IN THE MAIN CHAIN by the answer to its own id, and never read in a block that "
                      "still stands: ") + f"trigger {t['box']} of event {t['event']}, last seen at height {t['height']}")
    for txid in got["odd"]:
        notes.append(f"COMMITMENT SPENT OTHERWISE: transaction {txid} is no trigger or reward, and its first output is not a watcher permit")
    return notes


def read_inputs(args, log):
    """What the checks need, from the chain and from disk. A failed top-up leaves the saved table as it was and is reported."""
    errors, notes, source, blocks = [], [], None, None
    with ergo_scan.lock():      # from the load to the end of the save, so that no other run saves in between
        contracts = ergo_scan.load_contracts()
        table = ergo_scan.new_table() if args.full else ergo_scan.load()
        if not args.no_read:
            try:
                if args.node:
                    base = flows.node_address(args.node)
                    _http.SLOW_HOSTS[urllib.parse.urlsplit(base).netloc] = flows.NODE_GAP
                    flows.check_node(base)
                    source = ergo_scan.Node(base)
                else:
                    source = ergo_scan.Explorer()
                got = ergo_scan.update(table, source, contracts, log)
                ergo_scan.save(table)
                notes += read_notes(got)
                blocks = got["blocks"]
                if blocks and blocks["stopped"]:
                    errors.append(f"the blocks above height {table['meta']['scanned_to']}: {said(SourceError(blocks['stopped']))}")
            except ReaderError as e:
                if args.full:
                    raise
                errors.append(f"top-up of the trigger table: {said(e)}. The checks use the table as saved")
    need(event_list.CACHE.exists(), "no event list in .cache/events: run python3 -B -m checks.payouts first, it reads the list")
    window = event_list.read_window()
    events = event_list.load_events(max_age_s=10 ** 10)
    payouts = load_payouts(PAYOUTS)
    if not payouts["files"]:
        errors.append("no state/payout-replay file: triggers are not compared with payouts")
    return {"now": int(now()), "table": table, "events": events, "window": window, "payouts": payouts, "errors": errors, "notes": notes,
            "per_chain": args.deposits, "deposits": {}, "blocks": blocks, "reviewed": list_text(),
            "deposit_alarms": {"file": file_text(), "not_saved": None}}, source


def check_blocks(inputs):
    """Raises when the saved list of blocks is damaged: heights and parents without a gap, up to the block the table's height names."""
    b, meta = inputs.get("blocks"), inputs["table"]["meta"]
    if not b or not b["rows"]:
        return
    rows = b["rows"]
    need(all(y[0] == x[0] + 1 and y[2] == x[1] for x, y in zip(rows, rows[1:])), "the saved run is damaged: its blocks do not follow each other")
    # without an id the table is from before the block reads, and the blocks did not get as far as its height
    need("scanned_to_id" not in meta or (rows[-1][0], rows[-1][1]) == (meta["scanned_to"], meta["scanned_to_id"]),
         "the saved run is damaged: its last block is not the one at the height of the table")


def tie_out(args, log=lambda s: print(s, file=sys.stderr, flush=True)):
    """(lines of the report, exit code, alarms)"""
    book = load_book()
    if args.replay:
        inputs = json.loads(gzip.decompress((pathlib.Path(args.replay) / "inputs.json.gz").read_bytes()))
        check_blocks(inputs)
        F, facts = check(inputs)
        return *report(inputs, F, facts, wanted_deposits(facts["triggers"], F.flagged, inputs["per_chain"]), book), F.alarms
    with Counter() as used:
        inputs, source = read_inputs(args, log)
        F, facts = check(inputs)
        wanted = wanted_deposits(facts["triggers"], F.flagged, args.deposits)
        try:
            cache = json.loads(DEPOSIT_CACHE.read_text())
        except (OSError, ValueError):
            cache = {}
        inputs["deposits"] = read_deposits(wanted, cache, source, log, facts["again"])
    if not args.no_read:
        DEPOSIT_CACHE.parent.mkdir(parents=True, exist_ok=True)
        tmp = DEPOSIT_CACHE.with_name("deposits.json.tmp")
        tmp.write_text(json.dumps(cache))
        tmp.replace(DEPOSIT_CACHE)
        change = to_keep(inputs, facts, wanted, book)
        if change:
            inputs["deposit_alarms"]["not_saved"] = keep_deposit_alarms(*change)
    inputs["notes"].append("requests of this run: " + (", ".join(f"{h} {n}" for h, n in sorted(used.hosts.items())) or "none"))
    if args.save:
        folder = pathlib.Path(args.save)
        folder.mkdir(parents=True, exist_ok=True)
        (folder / "inputs.json.gz").write_bytes(gzip.compress(json.dumps(inputs).encode()))
    result = report(inputs, F, facts, wanted, book)
    if args.save:
        (folder / "transfers-to-ergo-below-amount-less-fees.txt").write_text("".join(f"{x}\n" for x in F.lists.get(SHORT, ())))
    return *result, F.alarms


def main(argv=None):
    ap = argparse.ArgumentParser(prog="python3 -m checks.triggers", description="Triggers on Ergo against deposits, payouts and the Rosen API.")
    ap.add_argument("--node", metavar="URL", help="read from this machine's indexed Ergo node instead of the public explorer")
    ap.add_argument("--full", action="store_true", help="read the whole history again; thousands of requests, so only with --node")
    ap.add_argument("--no-read", action="store_true", help="no request: use what is saved")
    ap.add_argument("--deposits", type=int, default=DEPOSITS, metavar="N", help="look up the deposits of the newest N triggers of each source chain")
    ap.add_argument("--save", metavar="DIR", help="save what the checks used, for --replay")
    ap.add_argument("--replay", metavar="DIR", help="check a saved run again; no request, writes nothing")
    ap.add_argument("--review", metavar="KEY", help="put the alarm with this key, which this run must raise, on the list of reviewed alarms; needs --reason")
    ap.add_argument("--reason", metavar="TEXT", help="why this alarm need not change the exit code; kept with the entry")
    args = ap.parse_args(argv)
    if (args.review is None) != (args.reason is None):
        ap.error("--review and --reason go together")
    if args.reason is not None and not written(args.reason):
        ap.error("--reason is blank")
    if args.full and not args.node:
        ap.error("--full needs --node")
    if args.no_read and (args.node or args.full) or args.replay and (args.node or args.full or args.no_read or args.save):
        ap.error("--no-read and --replay read nothing: leave the other options out")
    if args.node:
        try:
            flows.node_address(args.node)
        except ValueError as e:
            ap.error(str(e))
    try:
        lines, code, alarms = tie_out(args)
        if args.review is not None:
            entry = add_review(args.review, args.reason, alarms)
            print(f"WRITTEN to state/{REVIEWED.name}, one entry:\n  {shown(entry['alarm'], 2000)}\n  key: {entry['key']}\n  reviewed {entry['reviewed']}: "
                  f"{shown(entry['reason'], 2000)}\n" + "".join(f"  {x}\n" for x in what_it_covers(entry)) + "exit 0")
            return 0
    except Refused as e:
        print(f"NOT WRITTEN: {e}\nexit 2")
        return 2
    except (ReaderError, OSError, ValueError, KeyError) as e:
        print(f"NOT READ: {said(e)}\nNothing was checked. exit 3")
        return 3
    print("\n".join(lines))
    return code


if __name__ == "__main__":
    sys.exit(main())
