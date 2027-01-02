"""One command for every check: what is new, what still stands, what is not paid yet, and what was not read.

    python3 -B -m checks.run                          a live run, some minutes; writes the state files of the checks,
                                                      state/alarms-seen.json, state/event-status.json, state/transfers.jsonl,
                                                      dashboard/status.json and dashboard/history.json, and a dated copy of status.json in dashboard/readings/
    python3 -B -m checks.run --node URL               the same, with this machine's indexed Ergo node for what comes from Ergo's history
    python3 -B -m checks.run --replay --out DIR [--reserves DIR] [--triggers DIR] [--payouts FILE] [--traffic FILE] [--watchers FILE]
                              [--late FILE] [--reviewed FILE]
                                                      the summary, the alarm memory, status.json and history.json from saved runs. No
                                                      request; writes alarms-seen.json, status.json and history.json in DIR, and nothing else
    python3 -B -m checks.run --review KEY --reason TEXT
                                                      put one open alarm of any check on the list of reviewed alarms. No request
    python3 -B -m checks.run --plan                   list the old run files that the next live run would remove, and why. Removes nothing
    python3 -B -m checks.run --keep-all-days N        a live run, or with --plan a plan, that keeps all run files for N days and not for 7
    python3 -B -m checks.run --step-minutes N --step-minutes NAME=N --minutes M
                                                      a live run in which no step gets more than N minutes, the step NAME its own N instead, and all steps
                                                      together get M. Each can be left out, and NAME=N can be given for more than one step

Each check still works alone. This command starts them as separate programs, one after the
other. So each check keeps its own exit code and its own state files, what one of them changes in memory cannot reach the next, one that
crashes or hangs takes nothing with it, and the memory it used is given back. Their full reports are kept in .cache/run/TIME/.

The order, and why (`steps`; a list in another order is refused):
  events     the Rosen event list. The other four use it. It is read before the scan because the trigger check calls an API event without
             a trigger an alarm only if the scan had the time to see it. A list less than 15 minutes old is used again
  payouts    before the triggers: the trigger check compares each trigger with the state/payout-replay files
  triggers   the scan of Ergo and the trigger check
  reserves   directly after the scan: its allowance for running costs counts a payout only if the trigger is in the table, and a table
             more than an hour behind counts as "not measured"
  watchers   after the reserves, whose prices its dollars are made with. It reads who is registered as a watcher of each chain, some 22 requests in
             half a minute. It raises no alarm. A chain whose figures do not add up is "not read"
  traffic    after those: nothing waits for it, and it must not stand between the scan and the reserves. It reads at most FETCH reward
             transactions a run. In a fresh copy it has thousands to read: it says how far it is, and it replaces its file when it has all
  late       last, so that nothing it waits for takes time from another step. It reads when the deposits of recent transfers were put in a block, at most some
             requests a run (checks/late.py)
A step that fails does not stop the next ones. Each says itself what it could not measure without it, and the run is not clean.
A step has a limit of its own (`Step.minutes`), long enough for a first run from nothing. --step-minutes and --minutes make it shorter, never longer.
A step that is stopped says which host it was waiting for, and which hosts took the most time (readers/_http.py). One with less than a minute left is
not started. Both are NOT CHECKED.

A step counts as done only if its program ended with one of its known exit codes AND left the file it writes, made by this run. Anything
else is NOT CHECKED, with the reason. The exit code of the trigger check is compared with that of its saved run, checked again.
A source that was read more than 2 hours before the end of the run, or more than 5 minutes after it, counts as not read, and so does a payout or
reserve file that says another exit code than its program gave. No figure of it is shown and it clears no alarm. The alarms it raises are kept.

Alarm memory, state/alarms-seen.json. One entry for each alarm, by its key: when it was first seen, last seen, when it last became new
(`new_at`), its text now, and whether it is on the operator's list. An alarm is
  new        when its key is not in the memory as open. One that cleared and comes back is new again. So is one that was on the operator's
             list and no longer is or that has grown beyond the size it was reviewed at, and a fall, an unexplained rise, a spend not allowed for
             or a difference from the Rosen API that has grown by more than dust above its lowest figure since it was last reported as new.
             Steps within dust do not move that figure, so small steps add up. A run in which a payout of the coin could not be looked for does
             not lower it: its figure may be too low. A fall whose running costs were not measured has no size
  standing   when its key is open in the memory
  reviewed   when its key is on state/trigger-reviewed.json, up to the size in that entry (see Reviewed alarms). It still stands, and it does not
             change the exit code. An entry with the key of the alarm counts for every source, whether or not this run looked at the alarm
  cleared    when this run looked at the thing it is about and did not raise it
  not looked at   when this run did not raise it and could not have: its check failed, its chain or coin was not read, what it compares with was
             not there, its payment is older than the time the payout check goes back, its deposit is no longer among those looked up. It stays open
An alarm whose facts changed has a new key. It is new, it says which earlier alarm it replaces, and that one is not called cleared.
If two alarms of a run have one key they are one alarm, with both texts.

A chain that could not be read is not an alarm. The reserve check gives a line for each coin that needs the chain, up to 57. Here they are one line,
"not checked", with the number of coins. A coin that was not read for another reason as well keeps its alarm, for that reason. The same holds for
the running costs of a coin when the history of its own chain was not read, for a fall that is no larger than what transfers in flight to a chain
are due and that came since the last run that could look for their payouts, when nobody can say whether they were paid (IN-FLIGHT PAYOUT NOT CHECKED), and for payouts below what was due when the bridge's transactions
on Ergo, which show the fees taken, were not read. An alarm from before stays open, not looked at, and is not new when the chain is read again.
The reserve check alone still lists each coin and ends with 2.

Reviewed alarms: --review puts an alarm on the list, one list for all checks (state/trigger-reviewed.json, see checks/triggers.py for its rules).
Without --replay it takes an alarm that is open in the alarm memory and that a file of a saved run raises: a payout-replay file, the custody file or
a reserve file in state/, or the inputs of the trigger check in .cache/run/. An alarm of an older payout file that the memory does not know can be
reviewed too, unless a later file looked at the same payment and has no alarm. With --replay and --payouts, --reserves or --triggers it takes an
alarm of those. checks.triggers --review works as before, for the alarms of the trigger check. An entry is taken off the list by hand.
A thing that was not read or not checked (`NOT_CHECKED`), and an alarm about the monitor's own files, cannot be reviewed. An entry for one that was
written by hand does not count, and the summary says so. Exit code of --review: 0 the entry was written, 2 it was refused, 3 the saved runs could
not be read.
How large it may become: the keys of the four kinds in GROWS do not say how large the alarm is, so --review writes that into the entry, and the entry
counts while the alarm is no larger than that plus dust. For a difference from the Rosen API that holds for both parts, custody and circulating,
each with its sign. Beyond that the alarm is not reviewed: new once, then standing. Back within the size it is reviewed again, also after it had
cleared. An entry of these kinds without a size does not count. If the size is not known in a run, because running costs were not measured, the last
known one decides, and if the alarm stays reviewed a line says that its size is not known: that is not checked. BRIDGE HAS GONE QUIET and TRANSFERS
WAITING UNPAID have the number of waiting transfers as their size, and a review counts for up to twice that number. An entry of these two without a
number counts for any. --review takes the place of an entry only when the alarm is beyond the size in it. The old size, date and reason stay in it.

Old run files: a live run removes them at its end, after the alarm memory is written (checks/retention.py has the rule and what is kept). A replay
never does. --keep-all-days changes only how long every file is kept. The last run of each day after that, and all that something still needs, stay.
If there is no memory file, every alarm is new and the summary says so. It is NOT CHECKED if there are signs of an earlier run.

Memory of event statuses, state/event-status.json. The Rosen API can change what it says about an old event, for example from COMPLETED to
Seized. The file holds the status of every event at the last live run (ranges of ids, some kilobytes; checks/events.py). The next run says which
events were COMPLETED, or had or got a status of their own such as Invalid or Seized, and changed. An alarm that is gone because of such a
change says so where it is listed as cleared, if the list of the run shows the change (`cleared_by_status`). The file is written after the
alarm memory, so a run that is ended before that leaves the change for the next one to tell. A replay does not compare, and does not write the file. Without the file, or
with a damaged one, the comparison is NOT CHECKED if there are signs of an earlier run, and the run goes on and writes a new one.

Watchers, state/watchers.json: written whole by the step of that name (checks/watchers.py). A replay reads the file it is given and asks for nothing.
Once a day the step looks for a new release of Rosen's contracts. If there is one, the summary and the page say so in one sentence, and no alarm rises.

Recent transfers, checks/late.py: how long each transfer of the last 72 hours, and each older one that is not paid, has waited since its deposit, and for one that waits
3 hours or more whether the hot wallet on the receiving chain can pay it. The summary has them in a section of their own and status.json in `recent_transfers`.
This is a list and no alarm. It never changes the exit code, it is not in the alarm memory and it cannot be reviewed. If its step fails, or anything goes wrong when
it is made, it says "not read" with the reason, and the rest of the run is as without it. The step leaves .cache/run/TIME/late.json. A replay takes the file of --late, or the
late.json beside the folder of --triggers. Without one the list is not read.
The file counts only if it was read after the payouts of the run and within 2 hours of them. Else it is of another run, and the list is not read.
In a replay its time does not move the time of the run.

Payouts that are not named yet: a payout that fits a waiting transfer and a paid one has a note, "note: ...", and no alarm until it is payouts.HOLD_H hours old
(checks/payouts.py, Held). It is not in the alarm memory and does not change the exit code. After that it is an alarm, and new.
An alarm that was already given for such a payout (DUPLICATE PAYOUT, AMBIGUOUS PAYMENT, UNMATCHED SPEND) is not cleared by the note. It stands until the list
names the payout, or until the alarm after those hours takes its place.

Record of transfers, state/transfers.jsonl: at its end a live run puts every transfer of that list into it, one line each. The file is kept for good and never trimmed
(checks/transfer_history.py has the rules). What goes wrong with it is one line in the summary and nothing else. A replay neither reads nor writes it, and writes none in
--out: its list is of an old moment, and the record has the time of each reading.

History, dashboard/history.json: brought up to date from this run and its alarm memory (checks/history.py). A file there that is not a
history stays as it is, and the run says so.

Kept readings, dashboard/readings/: a live run puts a dated copy of status.json there, byte for byte, and brings the list for the page up to date
(checks/readings.py has the rule for how long they stay). --keep-all-days does not change that rule. A replay, a review and a plan write none.

The keys. The trigger check gives its own. The others are made here, from the saved files:
  payouts    the kind, the chain, and the transaction with the event it was matched to; or the event, if there is no transaction.
             Left out: amounts, fees, times, and what the text says about other transactions
  reserves   the kind and the coin. For STUCK, UNPAID EVENT and UNATTRIBUTED EVENT also the event. For alarms that compare with the
             baseline also the time the baseline was accepted, so after a new baseline the alarm is new. ROSE, THEN FELL compares with
             one earlier run, so it also has the time that run was read: the next one is another event.
             Left out: balances, differences, reasons. RUNNING COSTS NOT MEASURED is one line for several coins and is one alarm for each here
  watchers   the chain, or "all" when none was read. These are only things not read
  An alarm of a kind this file does not know has its whole text in its key: it can look new when a figure in it changes, never old.

Exit code: 0 clean; 2 an alarm is open that is not on the operator's list, new or not; 3 no such alarm, and something was not read or not
checked. An UNEXPLAINED RISE is an alarm: the reserve check alone ends with 3 for it, this run with 2. A wrong command line also exits 2,
with a usage message and no report. One run at a time: a second one ends with 3 and changes nothing.
"""
import argparse
import collections
import contextlib
import dataclasses
import fcntl
import gzip
import hashlib
import json
import os
import pathlib
import re
import signal
import subprocess
import sys
import time

from checks import events as event_list
from checks import flows, history, late, payouts, plain, readings, reserves, retention, status, transfer_history, triggers, watchers
from checks.reserves import stamp, write_json
from checks.triggers import age, seconds, when
from readers import _http

ROOT = pathlib.Path(__file__).resolve().parent.parent
STATE = ROOT / "state"
CUSTODY = STATE / "custody-by-chain.json"
TRAFFIC = STATE / "traffic-by-chain.json"
WATCHERS = STATE / "watchers.json"
MEMORY = STATE / "alarms-seen.json"
STATUS = ROOT / "dashboard/status.json"
EVENTS = event_list.CACHE
STATUSES = "event-status.json"      # beside the alarm memory
REPORTS = ROOT / ".cache/run"
LOCK_FILE = ROOT / ".cache/run.lock"
FRESH_H = status.VALID_H    # a source read longer than this before the end of the run counts as not read
WATCH = "watchers"          # the step whose figures can be left out of the page alone
LATE = "late"               # the step of the recent transfers. What goes wrong with it is said in its own section and is nothing of the run
AHEAD = 300                 # seconds a source, or the memory, may be ahead of the clock of this run
FETCH = 200                 # requests for reward transactions in one run, retries included; at one a second the step stays under some minutes
ALSO = " AND ALSO "         # between the texts of alarms that have one key
CUT, SHOW = 230, 12         # characters of one alarm, and lines of one group, in the summary. The memory file has all. New and standing alarms are all shown
SHOW_REVIEWED = 40          # the same for the reviewed ones, which take one line each
ALARM, UNREAD = "alarm", "not checked"
BAD_LIST = "LIST OF REVIEWED ALARMS NOT USABLE"
LAST_WORDS = 5              # seconds a step that is stopped has to say what it was waiting for
now = time.time
clock = time.monotonic      # for the time that is left: it does not jump


@dataclasses.dataclass(frozen=True)
class Step:
    name: str
    does: str
    argv: tuple
    after: tuple        # the steps whose output it uses
    minutes: int        # stopped after that
    codes: tuple = (0, 2, 3)


def steps(folder, node=None):
    on = ("--node", node) if node else ()
    return (
        Step("events", "the Rosen event list", ("-c", "from checks import events; events.load_events()"), (), 15, (0,)),
        Step("payouts", "every spend of the bridge wallets against the event list", ("-m", "checks.payouts"), ("events",), 45),
        Step("triggers", "the trigger scan and the trigger check", ("-m", "checks.triggers", "--save", str(folder / "triggers"), *on), ("events", "payouts"), 45),
        Step("reserves", "custody against what is owed", ("-m", "checks.reserves"), ("events", "triggers"), 45),
        Step("watchers", "the registered watchers of each chain", ("-m", "checks.watchers"), (), 6, (0, 3)),
        Step("traffic", "traffic and fees", ("-m", "checks.flows", "--fetch", str(FETCH), "--backfill", *on), ("events",), 45, (0,)),
        Step(LATE, "when recent deposits were made", ("-m", "checks.late", "--save", str(folder / "late.json"), *on), ("events", "payouts"), 4, (0,)))


def in_order(plan):
    """The plan, or ValueError when a step comes before one it needs, or something stands between the scan and the reserves."""
    names = [s.name for s in plan]
    for i, s in enumerate(plan):
        lacks = [n for n in s.after if n not in names[:i]]
        if lacks:
            raise ValueError(f"step {s.name} needs {', '.join(lacks)} first")
    if "reserves" in names and names[names.index("reserves") - 1] != "triggers":
        raise ValueError("the reserve check must come directly after the trigger scan")
    return plan


@dataclasses.dataclass
class Alarm:
    source: str
    kind: str
    text: str
    key: str
    about: str = None       # the key without the facts it binds, for alarms that can be raised again on other facts
    chain: str = None
    asset: str = None
    level: str = ALARM
    figure: int = None      # the size of a fall, a rise or a difference, in raw units. None when it is not known
    dust: int = 0
    time: str = None        # payouts: the time of the transaction or of the event
    txid: str = None
    whole: bool = True      # False: a payout of the coin could not be looked for, so the figure may be too low
    size: dict = None       # for a review: how large it is, as in triggers.SIZES, with the dust in raw units. None when it has none or it is not known
    said: plain.Said = None     # the short sentence for the page. It is not in the alarm memory


def clean(text):
    """Text from outside, safe for a terminal, on one line and without a path of this machine."""
    return "".join(ch if ch.isprintable() else "?" for ch in " ".join(triggers.no_path(text).split()))


def cut(text, limit=CUT):
    return text if len(text) <= limit else text[:limit].rstrip() + " ..."


def brief(text):
    """An alarm for the summary: ids of 64 hex digits by their first 8. The memory file and the reports of the checks have them whole."""
    return cut(re.sub(r"\b((?:0x)?[0-9a-f]{8})[0-9a-f]{56}\b", r"\1..", text))


def slug(kind):
    return re.sub("[^a-z]+", "-", kind.lower()).strip("-")


def problem(name, text):
    """Something this run could not do."""
    return Alarm("run", "NOT CHECKED", clean(text), f"run/{name}", level=UNREAD, said=in_words(plain.of_run, name) or plain.no_sentence())


def in_words(make, *args):
    """The short sentence for the page, or None: then `for_status` makes it from the alarm memory, which says less. A fault in the wording must
    never cost an alarm."""
    try:
        return make(*args)
    except Exception:
        return None


# ---------------------------------------------------------------- the alarms of each check, with a key

FELL_BACK = "ROSE, THEN FELL"
BOUND = ("BALANCE FELL", "UNEXPLAINED RISE", "SPEND NOT ALLOWED FOR", FELL_BACK)   # what they say is relative to the baseline
OF_ASSET = (reserves.OPEN_PAYOUT, "NOT READ", "NOT IN ROSEN API", "NO BASELINE", "BASELINE SCALE", "DIFFERS FROM ROSEN API") + BOUND
FROM_ROSEN = ("NOT IN ROSEN API", "DIFFERS FROM ROSEN API", "NOT IN TOKEN MAP")
COSTS = "RUNNING COSTS NOT MEASURED"
NO_LIST = "reserves/not-read/the-rosen-asset-list"
NO_HISTORY = re.compile(r"event \d+: payout to (\S+) cannot be confirmed: that chain's history cannot be read")
NO_REWARD = "no reward transaction read, so not explained"      # the last words of a payout alarm that only the bridge's transaction on Ergo can settle


def fall_of(a):
    """How large a fall is, in raw units: what no running cost explains, since the baseline or above the mark of the earlier runs,
    without the part that was not checked because it may be a payout in flight."""
    if "balance" not in a or not a["baseline"]["balance"]:
        return None
    c, part = a["running_costs"], (a.get("fall_not_checked") or {"of_the_fall": {"raw": 0}})["of_the_fall"]["raw"]
    if c and c.get("status") != "measured":
        return None         # without the costs the whole fall looks unexplained
    return (max(c["not_explained"]["raw"], c["above_the_mark"]["raw"]) if c else a["baseline"]["balance"]["raw"] - a["balance"]["raw"]) - part


def difference_of(a):
    """The larger of the two differences from the Rosen API, in raw units."""
    return max((abs(a[k]["difference"]["raw"]) for k in ("custody", "circulating") if k in a and a[k]["difference"]), default=None)


def not_read_by_chain(doc, coin):
    """({chain: why}, [the rest]): what kept a coin from being read, apart by the chains that could not be read and anything else."""
    chains, rest = {}, []
    for why in coin.get("problems", ()) if coin["status"] == reserves.NOT_READ else ():
        chain = next((c for c, x in doc["chains"].items() if x.get("read_error") and why == f"{c}: {x['read_error']}"), None)
        if chain:
            chains[chain] = doc["chains"][chain]["read_error"]
        elif m := NO_HISTORY.fullmatch(why):
            chains.setdefault(m[1], "its history could not be read")
        else:
            rest.append(why)
    return chains, rest


def reserve_alarms(doc, known=plain.Known()):
    """[Alarm] from the document of the reserve check. A chain that could not be read is one line, "not checked", and not an alarm for each coin."""
    coins = {a["key"]: a for c in doc["chains"].values() for a in c["native_assets"]}
    lost = {}       # {chain: ([why], [coins that could not be checked because of it])}

    def coin_at(text):
        return max((k for k in coins if text.startswith(k) and text[len(k):len(k) + 1] in (":", ",", " ", "")), key=len, default=None)

    def words(kind, coin=None, n=None, other=None, **facts):
        """The short sentence. n: the number of the transfer the line is about."""
        a = coins.get(coin)
        return in_words(lambda: plain.of_reserve(kind, (plain.event_facts(n, a, known) if n else plain.coin_facts(kind, a) if a else {}) | facts, other))

    def one(text):
        make = lambda kind, about, chain=None, asset=None, bound=None, **more: Alarm(
            "reserves", kind, clean(text), "/".join(["reserves", slug(kind), clean(about)] + ([bound] if bound else [])),
            f"reserves/{slug(kind)}/{clean(about)}" if bound else None, chain, asset, **more)
        for kind in OF_ASSET:
            coin = coin_at(text[len(kind) + 1:]) if text.startswith(kind + " ") else None
            if coin:
                a, more, bound = coins[coin], {}, coins[coin]["baseline"]["accepted"] if kind in BOUND else None
                unit = {"decimals": a["dust"]["decimals"], "dust": a["dust"]["raw"]}
                if kind == "NOT READ":
                    chains, rest = not_read_by_chain(doc, a)
                    for c, why in chains.items():
                        reasons, names = lost.setdefault(c, ([], []))
                        names.append(coin)
                        if why not in reasons:
                            reasons.append(why)
                    if chains and not rest:
                        return []
                    text = f"{kind} {coin}: {'; '.join(rest)}" if chains else text      # what is left has another cause, so it stays an alarm
                if kind == reserves.OPEN_PAYOUT:
                    more = {"level": UNREAD}
                elif kind == "BALANCE FELL":
                    more = {"figure": fall_of(a), "dust": a["dust"]["raw"]}
                elif kind == "SPEND NOT ALLOWED FOR" and a.get("running_costs"):
                    more = {"figure": a["running_costs"]["refused"]["raw"], "dust": a["dust"]["raw"]}
                elif kind == reserves.RISE and a.get("unexplained_rise"):
                    more = {"figure": a["unexplained_rise"]["raw"], "dust": a["dust"]["raw"]}
                elif kind == "DIFFERS FROM ROSEN API":
                    both = {k: a[k]["difference"]["raw"] for k in ("custody", "circulating") if k in a and a[k]["difference"]}
                    more = {"figure": difference_of(a), "dust": a["dust"]["raw"], "size": both | unit if len(both) == 2 else None}
                if "figure" in more:
                    more["whole"] = not a.get("payouts_not_looked_for")
                if kind != "DIFFERS FROM ROSEN API" and more.get("figure") is not None:
                    more["size"] = {"figure": more["figure"]} | unit
                elif kind == FELL_BACK:
                    # Keys of earlier versions end at the baseline. Such an entry in the memory meets no alarm with its key: it is cleared, as
                    # every alarm of this kind is one run later. It has no `about`: the next one is another event and replaces nothing
                    run = re.search(r" in the run read ([^\s,]+), now ", text)
                    bound = f"{bound}/{clean(run[1]) if run else hashlib.sha256(text.encode()).hexdigest()[:32]}"
                    return [dataclasses.replace(make(kind, coin, a["home_chain"], a["asset"], bound, said=words(kind, coin)), about=None)]
                return [make(kind, coin, a["home_chain"], a["asset"], bound, **more, said=words(kind, coin))]
        if m := re.match(r"STUCK (.+?): event (\d+),", text):
            coin = coins.get(m[1])
            return [make("STUCK", f"{m[1]}/{m[2]}", m[1].split(":")[0], coin and coin["asset"], said=words("STUCK", m[1], int(m[2])))]
        if m := re.match(r"UNATTRIBUTED EVENT (\d+) (\S+) to (\S+): ", text):     # about two chains, so it is of neither; the text names both
            return [make("UNATTRIBUTED EVENT", m[1], m[2] if m[2] == m[3] else None,
                         said=words("UNATTRIBUTED EVENT", None, int(m[1]), **{"from": m[2], "to": m[3]}))]
        if m := re.match(r"UNPAID EVENT, NOT REVIEWED: (\d+) ", text):
            coin = coin_at(text[m.end():])
            return [make("UNPAID EVENT, NOT REVIEWED", m[1], coin and coin.split(":")[0], coin and coins[coin]["asset"],
                         said=words("UNPAID EVENT, NOT REVIEWED", coin, int(m[1])))]
        if m := re.match(r"NOT IN TOKEN MAP (.+?); it is in no figure", text):
            chain = re.split("[ :]", m[1])[0]
            return [make("NOT IN TOKEN MAP", m[1], chain, said=words("NOT IN TOKEN MAP", chain=chain))]
        if m := re.match(r"EARLIER RUN NOT USED (\S+?): ", text):
            return [make("EARLIER RUN NOT USED", m[1], said=words("EARLIER RUN NOT USED"))]
        if text.startswith(COSTS + " "):
            rest, found = text[len(COSTS) + 1:], []
            while coin := coin_at(rest):
                found.append(coin)
                rest = rest[len(coin):]
                if not rest.startswith(", "):
                    break
                rest = rest[2:]
            if found and rest.startswith(": "):
                # the history of the coin's own chain was not read: that is "not checked" too
                level = lambda k: UNREAD if (coins[k].get("running_costs") or {}).get("chain_not_read") else ALARM
                return [dataclasses.replace(make(COSTS, k, coins[k]["home_chain"], coins[k]["asset"]), text=clean(f"{COSTS} {k}{rest}"), level=level(k),
                                            said=words(COSTS, k)) for k in found]
        if text.startswith("NOT READ: the Rosen API asset list"):
            return [dataclasses.replace(make("NOT READ", "-"), key=NO_LIST, said=words("NOT READ", other="not-read/the-rosen-asset-list"))]
        if doc.get("error") and text.startswith("NOT READ: "):
            return [make("NOT READ", "the-whole-check", said=words("NOT READ", other="not-read/the-whole-check"))]
        if text.startswith("PREVIOUS RUN NOT READ: "):
            return [make("PREVIOUS RUN NOT READ", "-", said=words("PREVIOUS RUN NOT READ"))]
        return [make(text.split(":")[0][:60], hashlib.sha256(text.encode()).hexdigest()[:32], said=words(plain.reserve_kind(text)))]
    out = [a for text in doc["alarms"] for a in one(text)]
    return out + [Alarm("reserves", "NOT READ", clean(f"NOT READ {c}: {'; '.join(reasons)}. Not checked because of it: "
                                                      + (", ".join(names) if len(names) < 4 else f"{len(names)} coins")), f"reserves/chain-not-read/{clean(c)}", chain=c, level=UNREAD,
                        said=words("NOT READ", other="chain-not-read", chain=c, count=len(names)))
                  for c, (reasons, names) in lost.items()]


def rewards_unread(doc):
    """Whether the payout check could not read the bridge's transactions on Ergo. They show the fees taken from a payout on another chain."""
    ergo = doc["chains"].get("ergo")
    return ergo is not None and not (ergo["covered"] and ergo.get("payouts_checked"))


def payout_alarms(doc, known=plain.Known()):
    out, waiting = [], collections.Counter()
    for chain, c in doc["chains"].items():
        for a in c["alarms"]:
            if a["kind"] == "NOT CHECKED" and a["line"].endswith(NO_REWARD) and rewards_unread(doc):
                waiting[chain] += 1
                continue
            thing = "/".join(str(x) for x in (a["txid"], a["event"]) if x is not None)
            out.append(Alarm("payouts", a["kind"], clean(a["line"]), f"payouts/{slug(a['kind'])}/{chain}/{clean(thing)}", chain=chain, time=a["time"], txid=a["txid"],
                             said=in_words(plain.of_payout, a, chain, c.get("rows", ()), known)))
        for role, address, why in c["not_covered"]:
            out.append(Alarm("payouts", "NOT READ", clean(f"payouts on {chain}: {role} wallet {address}: {why}"), f"payouts/not-covered/{chain}/{role}/{clean(address)}",
                             chain=chain, level=UNREAD, said=in_words(plain.of_wallet, chain, role, why)))
    if waiting:
        out.append(Alarm("payouts", "NOT READ", clean(f"payouts below what was due, not checked against the fees because Ergo could not be read: {', '.join(f'{n} on {c}' for c, n in waiting.items())}"),
                         "payouts/fees-not-read/ergo", chain="ergo", level=UNREAD, said=in_words(plain.of_unread_fees, sum(waiting.values()))))
    return out


def watcher_alarms(doc):
    """The chains whose watchers were not read. There is no other line about watchers: their figures raise no alarm."""
    lost = {c: x["read_error"] for c, x in doc["chains"].items() if x["read_error"] is not None}
    if len(lost) == len(doc["chains"]) and len(set(lost.values())) == 1:
        return [Alarm("watchers", "NOT READ", clean(f"NOT READ the watchers of all chains: {next(iter(lost.values()))}"), "watchers/not-read/all", level=UNREAD,
                      said=in_words(plain.of_watchers))]
    return [Alarm("watchers", "NOT READ", clean(f"NOT READ the watchers of {c}: {why}"), f"watchers/not-read/{clean(c)}", chain=c, level=UNREAD, said=in_words(plain.of_watchers, c))
            for c, why in lost.items()]


def one_line_for_a_chain(alarms, found):
    """When the reserve check and the payout check both could not read a chain at all, the line of the reserve check says both."""
    lines, wallets = {a.chain: a for a in alarms if a.key.startswith("reserves/chain-not-read/")}, collections.Counter()
    whole = {c for c, x in (found.payouts or {"chains": {}})["chains"].items() if not x["covered"]} & set(lines)
    kept = []
    for a in alarms:
        if a.chain in whole and a.key.startswith("payouts/not-covered/"):
            wallets[a.chain] += 1
        else:
            kept.append(a)
    more = lambda a: f". Nor were the payouts from it, {reserves.plural(wallets[a.chain], 'wallet')}" if a is lines.get(a.chain) and wallets[a.chain] else ""
    also = lambda a: a.said and dataclasses.replace(a.said, text=a.said.text + " Nor were the payouts from it read.") if more(a) else a.said
    return [dataclasses.replace(a, text=a.text + more(a), said=also(a)) for a in kept]


def trigger_alarms(found, unread, known=plain.Known()):
    out = []
    for a in found:
        kind = a.split(":")[0]
        key = a.key or f"triggers/{slug(kind)}/{hashlib.sha256(a.encode()).hexdigest()[:32]}"
        # a key that does not show all of what the alarm is about does not say that another alarm is about the same thing
        about = a.key.rpartition("/")[0] if a.key and getattr(a, "whole", False) else None
        out.append(Alarm("triggers", kind, clean(a), key, about, a.chains[0] if len(a.chains) == 1 else None, size=getattr(a, "size", None),
                         said=in_words(plain.of_trigger, a, known)))
    if unread:
        out.append(Alarm("triggers", "NOT READ", clean(f"the trigger check could not read {len(unread)} thing{'s' * (len(unread) > 1)}: " + "; ".join(unread)),
                         "triggers/could-not-read", level=UNREAD, said=in_words(plain.say, plain.TRIGGERS, "NOT READ", {"count": len(unread)})))
    return out


# ---------------------------------------------------------------- reading what the checks left

@dataclasses.dataclass
class Found:
    """What a run has to go on. A document that is None was not read, and `problems` says why."""
    custody: dict = None
    payouts: dict = None
    traffic: dict = None
    watchers: dict = None
    late: dict = None           # the times of the deposits of recent transfers
    late_error: str = None      # why that was not read, in short words for the page
    late_detail: str = None     # what the error was, for the summary only
    scan: dict = None           # the inputs of the trigger check
    scan_alarms: list = None
    scan_unread: list = None
    scan_code: int = None
    problems: list = dataclasses.field(default_factory=list)
    notes: list = dataclasses.field(default_factory=list)
    first: list = dataclasses.field(default_factory=list)           # what the summary says about a run without a memory
    listed: tuple = None                                            # (rows, window) of the Rosen list this run read, for the memory of statuses
    changed: list = dataclasses.field(default_factory=list)         # events whose status changed since the run before
    changes: list = dataclasses.field(default_factory=list)         # those and the ones of earlier runs
    alarms_only: set = dataclasses.field(default_factory=set)       # sources whose alarms are kept and whose document is not used

    def failed(self, name, why, short=None):
        """short: the same without the words of an error, for the page."""
        if name == LATE:        # no alarm, and nothing that the run did not check
            self.late_error, self.late_detail = clean(short or why), clean(why) if short else None
            return
        self.problems.append(problem(name, f"{name}: {why}"))

    def forget(self, name):
        for field in FIELDS.get(name, ()):
            setattr(self, field, None)


def load_scan(folder):
    """The trigger check of a saved run, made again without a request."""
    inputs = json.loads(gzip.decompress((pathlib.Path(folder) / "inputs.json.gz").read_bytes()))
    lines, code, found = triggers.tie_out(argparse.Namespace(replay=str(folder), node=None, full=False, no_read=False, deposits=triggers.DEPOSITS,
                                                             save=None, review=None, reason=None))
    unread, on = [], False
    for line in lines:
        on = line.startswith("COULD NOT READ: ") or on and line.startswith("  ")
        if on and line.startswith("  "):
            unread.append(line.strip())
    return {"scan": inputs, "scan_alarms": found, "scan_unread": unread, "scan_code": code}


def token_assets():
    return reserves.load_assets(json.loads((ROOT / reserves.TOKEN_MAP).read_text())["tokens"])


def load_reserves(folder):
    """The document of state/custody-by-chain.json, computed again from the saved replies of a run. Writes nothing."""
    folder = pathlib.Path(folder)
    if not (folder / "events.json.gz").exists():
        raise ValueError("this folder holds no saved run of the reserve check")
    wallets = json.loads((ROOT / "wallets.json").read_text())["wallets"]
    assets, by_token = token_assets()
    base, tape = reserves.load_baseline(reserves.BASELINE), reserves.Tape(folder, True)
    name = time.strftime("%Y%m%dT%H%M%SZ", time.gmtime(tape.now()))
    snap, result, unknown, rows, reads = reserves.run(wallets, assets, by_token, base, tape)
    found, notes = reserves.judge(result, unknown, base, snap, rows, reserves.previous_balances(reserves.STATE, name))
    meta = {"generated": stamp(tape.now()), "read_window": [snap["read_from"], snap["read_to"]], "reads": reads,
            "saved_replies": reserves.shown_path(folder), "replayed_from": folder.name}
    return json.loads(json.dumps(reserves.by_chain_doc(result, unknown, wallets, assets, base, snap, found, notes, meta)))


def nothing_read(why, at):
    """The document of a reserve check that did not run: every coin not read."""
    return json.loads(json.dumps(reserves.failure_doc(token_assets()[0], why, stamp(at), None)))


def read_times(found):
    """{source: unix seconds}: when each source that is there was read."""
    out = {}
    if found.scan:
        out["triggers"] = seconds(found.scan["table"]["meta"]["read_to"])
    if found.custody and found.custody["bridge"]["read_to"]:
        out["reserves"] = seconds(found.custody["bridge"]["read_to"])
    if found.payouts:
        out["payouts"] = seconds(found.payouts["run"])
    if found.traffic:
        out["traffic"] = seconds(found.traffic["sources"]["events"]["read_from"])
    if found.watchers:
        out["watchers"] = seconds(found.watchers["read_to"])
    if found.late:
        out[LATE] = seconds(found.late["read_to"])
    return out


FIELDS = {"triggers": ("scan", "scan_alarms", "scan_unread"), "reserves": ("custody",), "payouts": ("payouts",), "traffic": ("traffic",), "watchers": ("watchers",), LATE: ("late",)}


def drop_unusable(found, at):
    """A source that was read long before the end of the run says nothing about now, and neither does one with a time to come: it counts as
    not read. Called when the alarms of every source are made: they are kept, but nothing else is taken from it.
    The times of the deposits belong to the payouts of the same run and are read after them, so they are judged against those."""
    times = read_times(found)
    for name, t in times.items():
        if name == LATE and "payouts" in times:
            gap = t - times["payouts"]
            if -AHEAD <= gap <= FRESH_H * 3600:
                continue
            found.failed(name, f"read {when(t)} UTC, {age(abs(gap))} {'after' if gap > 0 else 'before'} the payouts, so it is not of the same run; that counts as not read")
        elif at - t > FRESH_H * 3600:
            found.failed(name, f"read {when(t)} UTC, {age(at - t)} before the end of this run; older than {FRESH_H} hours counts as not read")
        elif t - at > AHEAD:
            found.failed(name, f"read {when(t)} UTC, {age(t - at)} after the end of this run by the clock of this machine; that counts as not read")
        else:
            continue
        found.forget(name)
    for name in found.alarms_only:
        found.forget(name)


# ---------------------------------------------------------------- the live run

def last_words(text):
    lines = [x.strip() for x in text.splitlines() if x.strip()]
    said = [x for x in lines if x.startswith("NOT READ")] or lines[-1:]
    return cut(clean(said[0]), 300) if said else ""


def what_it_waited_for(text):
    """The line of a step that was stopped (readers/_http.py), or that there is none."""
    said = [x.removeprefix(_http.WAITED) for x in text.splitlines() if x.startswith(_http.WAITED)]
    return said[-1] if said else "It did not say what it was waiting for"


def call(step, folder, minutes):
    """Runs one check for at most so many minutes. -> (exit code, its report), or when it was stopped (None, what it was waiting for). Nothing of it
    is left running."""
    out, err = folder / f"{step.name}.txt", folder / f"{step.name}.errors.txt"
    with open(out, "w") as o, open(err, "w") as e:
        child = subprocess.Popen([sys.executable, "-B", *step.argv], cwd=ROOT, stdin=subprocess.DEVNULL, stdout=o, stderr=e, start_new_session=True,
                                 env=os.environ | {_http.IN_A_STEP: "1"})
        try:
            code = child.wait(minutes * 60)
        except subprocess.TimeoutExpired:
            code = None
            os.killpg(child.pid, signal.SIGTERM)
            end = clock() + LAST_WORDS      # WNOWAIT: its number stays taken until all that it started is ended too
            while clock() < end and not os.waitid(os.P_PID, child.pid, os.WEXITED | os.WNOHANG | os.WNOWAIT):
                time.sleep(0.05)
        finally:
            if child.returncode is None:
                os.killpg(child.pid, signal.SIGKILL)
                child.wait()
    if code is None:
        return None, what_it_waited_for(err.read_text(errors="replace")[-2000:])
    return code, last_words(out.read_text(errors="replace")) or last_words(err.read_text(errors="replace")[-2000:])


def one_new(before, folder, pattern):
    """The one file that was not there before, or ValueError."""
    fresh = sorted(set(folder.glob(pattern)) - before)
    if len(fresh) != 1:
        raise ValueError(f"it left {len(fresh)} new files {pattern}, not one")
    return fresh[0]


def take(found, step, code, folder, before, started):
    """The output of one step, if it is there, whole, and of this run. Else ValueError."""
    if step.name == "payouts":
        doc = json.loads(one_new(before, STATE, "payout-replay-*.json").read_text())
        found.payouts = doc
        if doc["exit"] != code:
            found.failed(step.name, f"it ended with exit {code}, and its file says {doc['exit']}; only the alarms of the file are used")
            found.alarms_only.add(step.name)
    elif step.name == "triggers":
        for k, v in load_scan(folder / "triggers").items():
            setattr(found, k, v)
        if found.scan_code != code:     # its alarms are used all the same
            found.failed(step.name, f"it ended with exit {code}, and its saved run, checked again, with exit {found.scan_code}")
    elif step.name == "reserves":
        doc = json.loads(CUSTODY.read_text())
        if seconds(doc["generated"]) < int(started):
            raise ValueError("it did not write state/custody-by-chain.json")
        if doc["bridge"]["exit_code"] != code:
            found.failed(step.name, f"it ended with exit {code}, and its file says {doc['bridge']['exit_code']}; only the alarms of the file are used")
            found.alarms_only.add(step.name)
        elif not doc.get("error"):
            one_new(before, STATE, "reserves-*.json")
        found.custody = doc
    elif step.name == "traffic":
        doc = json.loads(TRAFFIC.read_text())
        if seconds(doc["generated_at"]) < int(started):
            raise ValueError("it did not write state/traffic-by-chain.json")
        found.traffic = doc
    elif step.name == "watchers":
        doc = watchers.load(WATCHERS)
        if seconds(doc["generated"]) < int(started):
            raise ValueError("it did not write state/watchers.json")
        if doc["exit"] != code:
            raise ValueError(f"it ended with exit {code}, and its file says {doc['exit']}")
        found.watchers = doc
    elif step.name == LATE:
        found.late = json.loads((folder / "late.json").read_text())
    read_times(found)       # raises when a time is missing


PATTERN = {"payouts": "payout-replay-*.json", "reserves": "reserves-*.json"}


def live(folder, node, log, step_minutes=None, minutes=None):
    """step_minutes: {name of a step: its limit, None: the limit of every step without one}. minutes: all steps together. None: only the limit of
    each step holds."""
    caps = step_minutes or {}
    found, end = Found(), None if minutes is None else clock() + minutes * 60
    plan = in_order(steps(folder, node))
    for n, step in enumerate(plan, 1):
        log(f"{n} of {len(plan)}, {step.name}: {step.does}")
        left = None if end is None else (end - clock()) / 60
        limit = min(x for x in (step.minutes, caps.get(step.name, caps.get(None)), left) if x is not None)
        if left is not None and left < 1:
            found.notes.append(f"{step.name}: not run")
            found.failed(step.name, f"not run, because no time was left of the {minutes} minutes for all steps")
            continue
        started, before = now(), set(STATE.glob(PATTERN[step.name])) if step.name in PATTERN else set()
        code, words = call(step, folder, limit)
        found.notes.append(f"{step.name}: {'stopped' if code is None else f'exit {code}'} after {now() - started:.0f} s")
        if code is None:
            applied = f"{limit:.2g}"
            short = f"stopped after {applied} minute{'s' * (applied != '1')} without an end"
            why = cut(clean(f"{short}. {words}"), 300)
            log(f"{step.name}: {why}")
            found.failed(step.name, why, short)
        elif code not in step.codes:
            found.failed(step.name, f"it ended with exit {code} and gave no result: {words}", "its step ended without a result")
        else:
            try:
                take(found, step, code, folder, before, started)
            except Exception as e:  # whatever is wrong with its output, it was not checked
                found.forget(step.name)
                found.failed(step.name, f"its output cannot be used, {type(e).__name__}: {e}; it said: {words}", "what its step left cannot be used")
    try:
        found.listed = read_list()
    except Exception as e:
        found.failed("event-statuses", f"not compared with the run before, the Rosen event list of this run cannot be used, {type(e).__name__}: {e}")
    return found


def read_list():
    """(rows, window) of the event list on disk after the checks, or ValueError when it is not of now."""
    doc = json.loads(EVENTS.read_text())
    read = seconds(doc["read_to"])
    if not -AHEAD <= now() - read <= FRESH_H * 3600:
        raise ValueError(f"it was read {when(read)} UTC")
    return doc["items"], {k: doc[k] for k in ("read_from", "read_to")}


def recent_transfers(found):
    """(the block `recent_transfers` of status.json, its lines for the summary). Never raises: what goes wrong here is the reason why it was not read.
    The block has that in short words, and only the lines have the error itself."""
    def lost(why, detail=None):
        b = late.not_read(why)
        return b, late.lines(b) + ([f"  {cut(clean(detail), 300)}"] if detail else [])
    if found.late is None:
        return lost(found.late_error or "its step gave no result", found.late_detail)
    if found.payouts is None:
        return lost("the payout check gave no result")
    try:
        b = late.block(found.late, found.payouts, found.scan, found.custody, found.watchers)
        if wrong := status.transfer_faults(b):
            return lost("it would not fit the contract of status.json", "; ".join(wrong[:3]))
        return b, [clean_line(x) for x in late.lines(b)]
    except Exception as e:
        return lost("the list could not be made", f"{type(e).__name__}: {e}")


def clean_line(text):
    """The same as `clean`, with the indent."""
    return text[:len(text) - len(text.lstrip(" "))] + clean(text)


def compare_statuses(found, path, at, been_here):
    """Fills found.changed and found.changes. -> a function that writes the memory for the next run."""
    rows, window = found.listed
    old, moved = None, None
    try:
        old = event_list.load_memory(path)
        if old is None:
            why = "no memory of event statuses found, so it is not known whether the Rosen list changed a status since the run before"
            if been_here:
                found.failed("event-statuses", f"not compared: {why}. This run writes one")
            else:
                found.first.append(f"{why[0].upper()}{why[1:]}")
        elif seconds(old["read_from"]) > seconds(window["read_from"]):
            found.failed("event-statuses", f"not compared: the memory is of a list read {when(seconds(old['read_from']))} UTC, later than the one of this run. It is written again")
        else:
            found.changed = event_list.compare(old, rows, window, at)
    except ValueError as e:
        moved = f"{path.stem}.damaged-{time.strftime('%Y%m%dT%H%M%SZ', time.gmtime(at))}.json"
        found.failed("event-statuses", f"not compared: the file {path.name} {e}. It is kept as {moved}, and this run writes a new one")
    found.changes = (old["changes"] if old else []) + found.changed

    def write():
        if moved:
            path.replace(path.with_name(moved))
        write_json(path, event_list.memory_of(rows, window, found.changes))
    return write


# ---------------------------------------------------------------- the alarm memory

ABOUT = ("The alarms that checks.run has seen, by key. state: open or cleared. new_at: the run in which it last became new. reviewed: the date the operator "
         "put it on the list of reviewed alarms, or null. level: \"alarm\", or \"not checked\" for something that could not be read. not_looked_at: why the last "
         "run could not tell whether it still stands, or null. size, only where the key does not say it: how large the alarm is, as last known, and "
         "reviewed_size: the size up to which its review counts. A reader that sends messages: open, not reviewed, and new_at later than its own last message.")
ENTRY = {"source": str, "kind": str, "text": str, "level": str, "state": str, "first_seen": str, "last_seen": str, "new_at": str}
OR_NULL = {"chain": str, "asset": str, "about": str, "time": str, "txid": str, "reviewed": str, "figure": int}


def load_memory(path):
    """(the entries, the time of the last run or None when there is no file). ValueError when the file is there and is not a memory."""
    try:
        doc = json.loads(path.read_text())
    except FileNotFoundError:
        return {}, None
    except (OSError, UnicodeDecodeError, ValueError, RecursionError) as e:
        raise ValueError(f"cannot be read, {type(e).__name__}") from None
    try:
        for key, e in doc["alarms"].items():
            if any(type(e[k]) is not kind for k, kind in ENTRY.items()) or e["state"] not in ("open", "cleared") or e["level"] not in (ALARM, UNREAD):
                raise ValueError(f"has an entry that is not complete, {clean(key[:80])}")
            if any(e[k] is not None and type(e[k]) is not kind for k, kind in OR_NULL.items()) or (
                    e["source"] == "triggers" and e["level"] == ALARM and key.count("/") != 2):
                raise ValueError(f"has an entry of another form, {clean(key[:80])}")
            for k in ("size", "reviewed_size"):
                if e.get(k) is not None and not (isinstance(e[k], dict) and triggers.size_of(e[k]) and type(e[k].get("dust", 0)) is int):
                    raise ValueError(f"has an entry of another form, {clean(key[:80])}")
            if e["source"] == "payouts" and e["level"] == ALARM and e["time"] != "unconfirmed":
                seconds(e["time"])
            for k in ("first_seen", "last_seen", "new_at"):
                seconds(e[k])
        return doc["alarms"], seconds(doc["last_run"])
    except (AttributeError, KeyError, TypeError) as e:
        raise ValueError(f"is not an alarm memory, {type(e).__name__}") from None


def not_looked_at(e, key, found):
    """Why this run could not have raised this alarm, or None if it could have, and so the alarm is gone."""
    source, thing = e["source"], key.split("/")
    if source == "watchers":
        return "the watchers were not read" if found.watchers is None else None
    if source == "triggers":
        if found.scan is None:
            return "the trigger check did not run"
        if e["level"] == UNREAD:
            return None
        if found.scan_unread:
            return "the trigger check could not read everything"
        rows, of_event = found.scan["payouts"]["rows"].values(), [t for t in found.scan["table"]["triggers"].values() if t["event"] == thing[1]]
        paid = any(thing[1] in (r["event"], *r["named"]) for r in rows)
        if thing[0].startswith("deposit-") and any(f"{t['from']} {t['source_tx']}" not in found.scan["deposits"] for t in of_event):
            return "its deposit was not looked up, it is no longer among the newest"
        if thing[0] == "payout-with-no-trigger" and not of_event or thing[0] in ("trigger-spent-payout-not-found", "paid-before-the-trigger") and not paid:
            return "no file of the payout check that was used covers it"
    elif source == "payouts":
        if found.payouts is None:
            return "the payout check did not run"
        c = found.payouts["chains"].get(e["chain"])
        if e["level"] == UNREAD:
            return "its chain was not read" if key.startswith("payouts/not-covered/") and c and not c["covered"] else None
        if c is None or not c["covered"] or not e["txid"] and not c.get("payouts_checked"):
            return "the payouts of its chain were not read"
        row = next((r for r in c["rows"] if r["txid"] == e["txid"]), None) if e["txid"] else None
        if row:
            # only the kinds that the note can take the place of: every other alarm of this payout would have been raised again
            if row.get("held") and e["kind"] in ("DUPLICATE PAYOUT", "AMBIGUOUS PAYMENT", "UNMATCHED SPEND"):
                return "the payout fits a waiting transfer now, and Rosen's list does not name it yet"
            if e["kind"] in ("NOT CHECKED", "UNDERPAID", "OVERPAID") and rewards_unread(found.payouts):
                return "the fees taken for it were not read, Ergo could not be read"
            return None
        start = seconds(found.payouts["since"]) - (0 if e["txid"] else payouts.CONTEXT_DAYS * 86400)
        if e["time"] != "unconfirmed" and seconds(e["time"]) < start:
            return "it is older than the time the payout check goes back"
        if e["txid"] and c["not_covered"]:
            return "not every wallet of its chain was read"
    elif source == "reserves":
        if found.custody is None or found.custody.get("error"):
            return "the reserve check gave no figures"
        coin = next((a for c in found.custody["chains"].values() for a in c["native_assets"] if (a["home_chain"], a["asset"]) == (e["chain"], e["asset"])), None)
        if coin and coin["status"] == reserves.NOT_READ and e["kind"] != "STUCK":
            return "its coin was not read"
        if e["kind"] in FROM_ROSEN and any(x.startswith("NOT READ: the Rosen API asset list") for x in found.custody["alarms"]):
            return "the Rosen API asset list was not read"
        if coin and e["kind"] == "DIFFERS FROM ROSEN API" and not coin["custody"]["rosen_api"]:
            return "the Rosen API does not list its coin, so there was nothing to compare with"
        costs = coin and coin.get("running_costs") or {}
        if coin and e["kind"] == "SPEND NOT ALLOWED FOR" and (not costs or costs["refused"]["raw"] is None or costs.get("chain_not_read")):
            return "the spends of its coin were not judged"
        if e["kind"] == "BALANCE FELL" and costs.get("chain_not_read") and max(costs["not_explained"]["raw"], costs["above_the_mark"]["raw"]) > coin["dust"]["raw"]:
            return "the balance is lower, and the running costs that may explain it were not measured"
        if e["kind"] in ("BALANCE FELL", reserves.RISE) and coin and coin.get("fall_not_checked"):
            return "the balance is lower, and that may be a payout in flight that was not checked"
        if e["kind"] == FELL_BACK and any(x.startswith("PREVIOUS RUN NOT READ: ") for x in found.custody["alarms"]):
            return "the balances of the run before were not read"
    return None


NOT_IN_FLIGHT = "so it no longer counts as in flight"


def not_resolved(e):
    """Whether a cleared alarm is gone without a sign that what it was about is settled."""
    return e["kind"] == FELL_BACK or "nothing says that" in (e["note"] or "") or (e["note"] or "").endswith(NOT_IN_FLIGHT)


def cleared_by_status(e, key, found):
    """Why this alarm is gone, if it is because the Rosen list says something else about its event now, or None. Only for the kinds of alarm
    that hang on the status alone, and only for changes that were seen since the alarm was last raised: from the first of them to the newest."""
    source, event = e["source"], key.rpartition("/")[2]
    since = [c for c in found.changes if str(c["event"]) == event and seconds(c["seen"]) >= seconds(e["last_seen"])]
    if source not in ("payouts", "reserves") or not since or since[-1]["now"] in (None, since[0]["was"]):
        return None
    was, c = since[0]["was"], since[-1]
    changed = f"the Rosen list has another status for event {event}: it was {was}, it is {c['now']} (list read {c['list_read']})"
    if e["kind"] == "NO PAYOUT FOUND" and was == "COMPLETED":
        paid = any((r.get("event") or {}).get("id") == c["event"] for r in found.payouts["chains"][e["chain"]]["rows"])
        return None if paid else f"cleared because {changed}. The check looks for a payout only for events marked COMPLETED; nothing says that this one was paid"
    if e["kind"] == "EVENT NOT PAYABLE" and c["now"] in payouts.PAYABLE:
        return f"cleared because {changed}"
    if e["kind"] == "UNPAID EVENT, NOT REVIEWED" and was not in payouts.PAYABLE and c["now"] in payouts.PAYABLE:
        return f"cleared because {changed}, so it no longer counts as stopped"
    if e["kind"] == "STUCK" and c["own"]:
        coin = next((a for x in (found.custody or {"chains": {}})["chains"].values() for a in x["native_assets"] if (a["home_chain"], a["asset"]) == (e["chain"], e["asset"])), None)
        if coin is None or coin["status"] == reserves.NOT_READ:
            return f"cleared because {changed}, {NOT_IN_FLIGHT}"
        listed = lambda field: any(str(x["id"]) == event for x in coin[field]["events"])
        if listed("pending"):       # still waiting for its fees: the status is not why the alarm is gone
            return None
        # a stopped event is in neither list only if its payout is confirmed and nothing of it is owed
        return f"cleared because {changed}, " + (f"{NOT_IN_FLIGHT}; nothing says that it was paid" if listed("taken_in_not_paid_out") else "and its payout and fees are confirmed on chain")
    return None


def cleared_with_some_left(e, found):
    """What to say when TRANSFERS WAITING UNPAID is gone and some of the transfers still wait, or None."""
    left = triggers.still_waiting(found.scan) if e["kind"] == "TRANSFERS WAITING UNPAID" and found.scan else None
    if not left:
        return None
    return (f"fewer than {triggers.UNPAID_TRIGGERS} transfers have waited {triggers.UNPAID_HOURS} hours now; nothing says that all are paid: "
            f"{len(left)} still wait{'s' * (len(left) == 1)}, event{'s' * (len(left) > 1)} {', '.join(left)}")


Groups = collections.namedtuple("Groups", "new standing reviewed cleared unread")


def off_the_list(was):
    return f"it was on the list of reviewed alarms, reviewed {was['reviewed']}, and is no longer"


def last_size(was, item, dust=0):
    """The last known size of an alarm in the memory, or None. An entry of an earlier version has only the figure."""
    if was and not was.get("size") and was.get("figure") is not None and item and "figure" in item:
        return {"figure": was["figure"], "decimals": item.get("decimals"), "dust": dust}
    return was and was.get("size")


def judge_entry(key, kind, item, size, asset):
    """(whether this entry of the list, or None, counts for the alarm, why it does not). size: the last known one, or None."""
    if item is None:
        return False, None
    if not can_be_reviewed(key):
        return False, "its entry on the list of reviewed alarms does not count: this cannot be set aside"
    old = triggers.size_of(item)
    if not old and (kind in GROWS or "waiting" in item):
        return False, "its entry on the list of reviewed alarms does not count: it does not say how large the alarm was"
    if not triggers.still_covers(item, size):
        return False, (f"reviewed {item['reviewed']} at {triggers.size_text(old, asset)}, now {triggers.size_text(size, asset)}: "
                       + ("more than twice as many" if "waiting" in size else "beyond the size it was reviewed at"))
    return True, None


def size_line(key):
    return "reserves/size-not-known/" + key.partition("/")[2]


def remember(old, alarms, reviewed, found, at):
    """The memory after this run, and its entries by group. old is not changed. reviewed: {key: entry of the list}, or None when the list is not known."""
    at, entries, same = stamp(at), {k: dict(e) for k, e in old.items()}, {}

    def listed(key, was):       # without a list, what the memory has of it
        return reviewed.get(key) if reviewed is not None else {"reviewed": was["reviewed"]} | (was.get("reviewed_size") or {}) if was and was.get("reviewed") else None

    def put(e, item, counts, size):
        e["reviewed"] = item["reviewed"] if counts else None
        for k, x in (("size", size), ("reviewed_size", triggers.size_of(item) if counts else None)):
            e.pop(k, None)
            if x:
                e[k] = x
    for a in alarms:
        same.setdefault(a.key, {}).setdefault(a.text, a)
    raised = {key: dataclasses.replace(next(iter(texts.values())), text=ALSO.join(texts)) for key, texts in same.items()}
    groups = Groups([], [], [], [], [])
    fresh, waiting = {}, list(raised.items())
    for key, a in waiting:
        was = old.get(key)
        is_open, note = bool(was) and was["state"] == "open", None
        item = listed(key, was)
        size = a.size or last_size(was, item, a.dust)
        on_list, why = judge_entry(key, a.kind, item, size, a.asset)
        e = {"source": a.source, "kind": a.kind, "chain": a.chain, "asset": a.asset, "text": a.text, "level": a.level, "state": "open", "about": a.about,
             "time": a.time, "txid": a.txid, "first_seen": was["first_seen"] if is_open else at, "last_seen": at, "new_at": was["new_at"] if is_open else at,
             "reviewed": None, "not_looked_at": None, "cleared_at": None, "figure": a.figure}
        put(e, item, on_list, size)
        if on_list and a.kind in GROWS and a.size is None:
            text = (f"{a.kind} {a.chain}:{a.asset}: its size is not known in this run, so it was not checked against the review of {item['reviewed']} at "
                    f"{triggers.size_text(triggers.size_of(item), a.asset)}")
            more = Alarm(a.source, "NOT CHECKED", clean(text), size_line(key), chain=a.chain, asset=a.asset, level=UNREAD)
            raised[more.key] = more
            waiting.append((more.key, more))
        if is_open:
            before = was.get("figure")
            if was["reviewed"] and not on_list:
                note = why or off_the_list(was)
            elif not on_list and a.figure is not None and before is not None and a.figure > before + a.dust:
                note = f"it has grown by more than dust since its lowest figure after it was last reported as new, {when(seconds(was['new_at']))} UTC"
            elif before is not None:
                # the lowest since it was reported: small steps up add up, and one that went down and comes back has grown
                e["figure"] = a.figure if a.figure is not None and a.whole and a.figure < before - a.dust else before
            if a.figure is None:
                e["figure"] = before    # its size is not known now
            if note:
                e["new_at"] = at
        elif was:
            note = f"it was seen before, from {when(seconds(was['first_seen']))} to {when(seconds(was['last_seen']))} UTC, and had cleared"
        e["note"] = note
        entries[key] = e
        if e["new_at"] == at and (not is_open or note):
            fresh[key] = e
    heirs = list(fresh.values())        # raised by this run
    for key, was in old.items():
        if was["state"] != "open" or key in raised:
            continue
        e = entries[key]
        heir = next((x for x in heirs if x["about"] and x["about"] == was.get("about")), None)
        why = not_looked_at(was, key, found)
        if why:
            e |= {"not_looked_at": why, "note": None}
            if reviewed is not None:
                item = listed(key, was)
                size = last_size(was, item)
                counts, wrong = judge_entry(key, was["kind"], item, size, was["asset"])
                put(e, item, counts, size)
                if was["reviewed"] and not e["reviewed"]:
                    e |= {"new_at": at, "note": wrong or off_the_list(was)}
                    fresh[key] = e
        elif heir:
            heir["note"] = f"it replaces an alarm about the same thing whose facts have changed, first seen {when(seconds(was['first_seen']))} UTC" + (
                f" and reviewed {was['reviewed']}" if was.get("reviewed") else "")
            e |= {"state": "cleared", "cleared_at": at, "note": "replaced by an alarm on other facts", "not_looked_at": None}
        else:
            e |= {"state": "cleared", "cleared_at": at, "note": cleared_by_status(was, key, found) or cleared_with_some_left(was, found), "not_looked_at": None}
            groups.cleared.append(e)
    for key, e in entries.items():
        if e["state"] == "open":
            (groups.unread if e["level"] == UNREAD else groups.reviewed if e["reviewed"] else groups.new if key in fresh else groups.standing).append(e)
    return entries, groups


def exit_code(groups):
    return 2 if groups.new or groups.standing else 3 if groups.unread else 0


# ---------------------------------------------------------------- the summary

def unpaid(found):
    """(triggers that nobody has spent, oldest first; the newest reward transaction or None)"""
    rows = found.scan["table"]["triggers"].values()
    open_ = sorted((t for t in rows if t["spent"] is None), key=lambda t: (t["time"] or 0, t["box"]))
    return open_, max((t["spent"]["time"] for t in rows if t["spent"] and t["spent"]["kind"] == "reward" and t["spent"]["time"]), default=None)


def amounts_in_flight(custody):
    """{event id of the API: "amount coin"} of the transfers the reserve check has as pending."""
    return {str(x["id"]): f"{x['amount']['text']} {a['asset']}" for c in (custody or {"chains": {}})["chains"].values() for a in c["native_assets"]
            for x in (a.get("pending") or {"events": []})["events"]}


def unpaid_lines(found, at):
    if found.scan is None:
        return ["Taken in and not yet paid: NOT READ, the trigger table was not read in this run"]
    rows, last = unpaid(found)
    ids, amounts = {e["eventId"]: str(e["id"]) for e in found.scan["events"]}, amounts_in_flight(found.custody)
    L = [f"Taken in and not yet paid: {len(rows)} triggers unspent (our own table of Ergo)",
         "  the bridge last paid: " + (f"{when(last)} UTC, {age(at - last)} before this run (the newest reward transaction that spent a trigger)" if last else
                                       "never, by this table")]
    paid = {e for r in found.scan["payouts"]["rows"].values() if r["class"] == "matched" for e in [r["event"]]}
    later = [t for t in rows if last is None or t["time"] is None or t["time"] > last]
    if rows and last:
        L.append(f"  {len(later)} of the {len(rows)} were made after that" + (f", the first {when(later[0]['time'])} UTC" if later else ""))
    for t in rows:
        n = ids.get(t["event"])
        L.append(f"    {'event ' + clean(n) if n else 'not in the API list'}  {clean(t['from'])} to {clean(t['to'])}, {amounts.get(n, 'amount not read')}: "
                 f"trigger of {when(t['time'])}, open {age(at - t['time']) if t['time'] else 'for an unknown time'}"
                 + ("; the payout check found a payout, the reward transaction is still to come" if t["event"] in paid else ""))
    return L


def coin_lines(custody):
    if custody is None:
        return ["Coins: NOT READ"]
    b, coins = custody["bridge"], [a for c in custody["chains"].values() for a in c["native_assets"]]
    names = lambda s: ", ".join(a["key"] for a in coins if a["status"] == s)
    small = b["assets_within_dust"]
    state = {"covered": reserves.COVERED, "in_flight": reserves.IN_FLIGHT, "short_explained": reserves.SHORT_EXPLAINED}.get(b["verdict"])
    worst = reserves.shown(state, state == reserves.COVERED and small > 0) if state else b["verdict"].replace("_", " ")
    L = [f"Coins: {b['assets_total']}, worst state \"{worst}\". {b['assets_covered']} balanced, "
         f"{b['assets_nothing_bridged']} nothing bridged, {b['assets_in_flight']} balanced with transfers in flight; {small} of these \"{reserves.TX_FEES}\""]
    for n, state in ((b["assets_short"], reserves.SHORT), (b["assets_unresolved"], reserves.UNRESOLVED), (b["assets_not_read"], reserves.NOT_READ),
                     (b["assets_short_explained"], reserves.SHORT_EXPLAINED)):
        if n:
            word = f"{'other' if n == 1 else 'others'} \"{reserves.TX_FEES}\"" if state == reserves.SHORT_EXPLAINED else state
            L.append(f"  {n} {word}" + (f": {cut(names(state))}" if names(state) else ""))
    return L


def read_lines(found):
    L = []
    if found.scan:
        m, w = found.scan["table"]["meta"], found.scan["window"]
        L += [f"event list      {w['read_from']} to {w['read_to']}, {len(found.scan['events'])} events",
              f"trigger table   {m['read_from']} to {m['read_to']}, up to height {m['scanned_to']}"
              + (f", a block of {when(m['scanned_to_time'])} UTC" if m.get("scanned_to_time") else "")]
    if found.custody and found.custody["bridge"]["read_to"]:
        L.append(f"chains          {found.custody['bridge']['read_from']} to {found.custody['bridge']['read_to']}")
        named = (found.custody.get("sources") or {}).get("chains")      # what the reserve check wrote: who answered it, and who was set aside
        if isinstance(named, dict) and all(isinstance(named.get(c), str) for c, text in reserves.CHAIN_SOURCE.items() if reserves.EITHER in text):
            L.append(f"                {clean(reserves.sources_line({'sources': named}))}")
    if found.payouts:
        L.append(f"payouts         {found.payouts['run']} UTC, spends since {found.payouts['since']} UTC")
    if found.traffic:
        L.append(f"traffic         from the event list read {found.traffic['sources']['events']['read_from']}")
        if lost := found.traffic["total"].get("earned", {}).get("events_not_read"):
            L.append(f"                the reward transactions of {lost} events are not read yet, so the fees and rewards earned are not whole")
        for word in sorted({x["status"] for x in found.traffic.get("events_with_own_status", ()) if not x["known_status"]}):
            L.append(f"                the Rosen API gives events the status {word}, which this monitor does not know: look at the traffic report")
    if w := found.watchers:
        read = [c for c in w["chains"].values() if c["read_error"] is None]
        L.append(f"watchers        {sum(c['watchers'] for c in read)} registered on {len(read)} of {len(w['chains'])} chains"
                 + (f", {w['source']}, blocks {w['blocks'][0]} to {w['blocks'][1]}" if w["source"] else ""))
    return ["Read:"] + [f"  {x}" for x in L or ["nothing"]]


def group_lines(title, rows, line, limit=SHOW):
    return [f"{title}: {len(rows)}"] + [x for e in rows[:limit] for x in line(e)] + (
        [f"  and {len(rows) - limit} more, all in the alarm memory"] if limit is not None and len(rows) > limit else [])


def change_line(c):
    is_now = f"is {c['now']} now" if c["now"] else "is no longer in the list"
    return f"event {c['event']}{', ' + c['from'] + ' to ' + c['to'] if c['from'] else ''}: was {c['was']}, {is_now} (list read {c['list_read']})"


def summary(found, groups, at, how, entries=None, listed=None, old_files=(), recent=()):
    """recent: the lines about the recent transfers. entries: the alarm memory, for the keys. listed: the list of reviewed alarms, for the reasons. old_files: what became of the old run files."""
    keys, listed = {id(e): k for k, e in (entries or {}).items()}, listed or {}
    code, open_ = exit_code(groups), len(groups.new) + len(groups.standing)
    unread = f"{len(groups.unread)} thing{'s' * (len(groups.unread) != 1)} not read or not checked"
    head = {0: f"{'NO OPEN ALARM but the reviewed ones' if groups.reviewed else 'CLEAN: no open alarm'}, and nothing this run set out to read is missing",
            2: f"ALARM: {len(groups.new)} new, {len(groups.standing)} standing, not reviewed" + (f"; {unread}" if groups.unread else ""),
            3: f"NOT FULLY CHECKED: no open alarm in what was checked; {unread}"}[code]
    since = lambda e: f"since {when(seconds(e['first_seen']))} UTC"
    unseen = lambda e: f"not looked at in this run: {e['not_looked_at']}" if e["not_looked_at"] else ""
    whole = lambda e: judge_entry(keys.get(id(e), ""), e["kind"], listed.get(keys.get(id(e))), e.get("size"), e["asset"])[1]     # why its review does not count
    key = lambda e: f"key: {keys[id(e)]}" if id(e) in keys and can_be_reviewed(keys[id(e)]) else ""

    def at_size(e, k):
        if not e.get("reviewed_size"):
            return ""
        now_, there = triggers.size_of(e.get("size") or {}), (entries or {}).get(size_line(k))
        unknown = not now_ or there and there["last_seen"] == e["last_seen"]
        return f" at {triggers.size_text(e['reviewed_size'], e['asset'])}" + (", now not known" if unknown else "" if now_ == e["reviewed_size"] or e["not_looked_at"] else
                                                                             f", now {triggers.size_text(now_, e['asset'])}")

    def shown(mark, e, extra=()):
        first, *more = e["text"].split(ALSO)
        return [f"  {mark} [{e['source']}] {brief(first)}"] + [f"       and also: {brief(x)}" for x in more] + [f"       {x}" for x in extra if x]
    L = [f"Rosen Bridge monitor, {when(at)} UTC{how}", head, "",
         f"Alarms: {len(groups.new)} new, {len(groups.standing)} standing, {len(groups.cleared)} cleared, {len(groups.reviewed)} reviewed"] + found.first
    if groups.new:
        L += group_lines("NEW", groups.new, lambda e: shown("!!", e, dict.fromkeys((e["note"], whole(e), unseen(e), key(e)))), None)
    if groups.standing:
        L += group_lines("STANDING", groups.standing, lambda e: shown("!", e, ("; ".join(x for x in (since(e), unseen(e)) if x), whole(e), key(e))), None)
    if groups.cleared:
        L += group_lines("CLEARED", groups.cleared, lambda e: shown("--" if not_resolved(e) else "ok", e, (
            since(e), e["note"], "it compares one run with the one before, so it is raised once; nothing says the fall is made good" if e["kind"] == FELL_BACK else None)))
    if groups.reviewed:
        kinds = collections.Counter(e["kind"] for e in groups.reviewed)
        L.append(f"REVIEWED: {', '.join(f'{n} {k}' for k, n in sorted(kinds.items()))}. They still stand")
        for e in groups.reviewed[:SHOW_REVIEWED]:
            k = keys.get(id(e), "")
            thing = brief(history.about(e["source"], k).replace("/", " ")) if k else brief(e["text"])
            L.append(f"  = [{e['source']}] {e['kind']} {thing}, reviewed {e['reviewed']}{at_size(e, k)}" + (f": {cut(clean(listed[k]['reason']))}" if k in listed else ""))
            if e["note"]:
                L.append(f"       {e['note']}")
        if len(groups.reviewed) > SHOW_REVIEWED:
            L.append(f"  and {len(groups.reviewed) - SHOW_REVIEWED} more, all in the list of reviewed alarms")
    if wrong := [k for k in listed if not can_be_reviewed(k)]:
        L.append(f"NOT COUNTED on the list of reviewed alarms: {len(wrong)}. What was not read or not checked, or is about the monitor's own files, cannot be set aside: "
                 + cut(", ".join(brief(triggers.shown(k, 200)) for k in wrong)))
    if found.changed:
        L += [f"STATUS CHANGED in the Rosen event list since the run before: {len(found.changed)}"] + [f"  {change_line(c)}" for c in found.changed[:SHOW]]
        if len(found.changed) > SHOW:
            L.append(f"  and {len(found.changed) - SHOW} more; state/{STATUSES} has the newest {event_list.CHANGES_KEPT}")
    L += [""] + coin_lines(found.custody) + [""] + unpaid_lines(found, at) + [""] + ([*recent, ""] if recent else []) + read_lines(found)
    if groups.unread:
        L += group_lines("NOT READ OR NOT CHECKED, this is not a clean result for them", groups.unread, lambda e: shown("??", e, (since(e),)))
    if found.notes:
        L.append(f"Steps: {'; '.join(found.notes)}")
    L += [f"note: {clean(x)}" for x in (payouts.held_notes(found.payouts) if found.payouts else [])]
    L += [clean(x) for x in (watchers.notes(found.watchers) if found.watchers else [])]
    return L + list(old_files), code


# ---------------------------------------------------------------- an alarm the operator has reviewed

GROWS = ("BALANCE FELL", reserves.RISE, "SPEND NOT ALLOWED FOR", "DIFFERS FROM ROSEN API")      # their key does not hold how large they are
# the kinds that say something was not read or not checked, by the second part of their key
NOT_CHECKED = tuple(slug(k) for k in ("NOT READ", COSTS, "PREVIOUS RUN NOT READ", "EARLIER RUN NOT USED", "NOT CHECKED", reserves.OPEN_PAYOUT)) + (
    "not-covered", "fees-not-read", "chain-not-read", "size-not-known")


def no_review(key):
    """Why an alarm with this key can never be reviewed, or None. What was not checked stays so whatever anybody writes about it, and what is wrong
    with the monitor's own files is no alarm about the bridge."""
    first, _, rest = key.partition("/")
    if first in ("run", "watchers") or first in ("payouts", "reserves") and rest.startswith(NOT_CHECKED) or key == "triggers/could-not-read":
        return "this is something that was not read or not checked, not an alarm"
    return "an alarm about the monitor's own files cannot be reviewed" if first == "triggers" else None


def can_be_reviewed(key):
    return no_review(key) is None


def source_of(key):
    return next((x for x in ("payouts", "reserves") if key.startswith(f"{x}/")), "triggers")


def compact(t):
    return time.strftime("%Y%m%dT%H%M%SZ", time.gmtime(t))


def runs_of(folder, pattern, until):
    """The saved runs in a folder, newest first, none that began after `until`. The time is the one in the name."""
    found = [(m[1], p) for p in folder.glob("*") if (m := re.fullmatch(pattern, p.name)) and m[1] <= compact(until)]
    return [p for _, p in sorted(found, reverse=True)]


def kept_reserves(path):
    """The part of the custody document that the alarms are made from, out of a state/reserves file."""
    doc, chains = json.loads(path.read_text()), {}
    for a in doc["assets"].values():
        chains.setdefault(a["home_chain"], {"native_assets": []})["native_assets"].append(a)
    return {"alarms": doc["alarms"], "chains": chains}


def saved_alarms(source, until):
    """(what it is, a function that gives the alarms, the document) of each saved run of one check, newest first. No request."""
    if source == "payouts":
        for p in runs_of(STATE, r"payout-replay-(\d{8}T\d{6}Z)\.json", until):
            doc = json.loads(p.read_text())
            yield p.name, payout_alarms(doc), doc
    elif source == "reserves":
        if CUSTODY.exists() and seconds((doc := json.loads(CUSTODY.read_text()))["generated"]) <= until:
            yield CUSTODY.name, reserve_alarms(doc), doc
        for p in runs_of(STATE, r"reserves-(\d{8}T\d{6}Z)\.json", until):
            yield p.name, reserve_alarms(kept_reserves(p)), None
    else:
        for p in runs_of(REPORTS, r"(\d{8}T\d{6}Z)", until):
            if (p / "triggers/inputs.json.gz").exists():
                got = load_scan(p / "triggers")
                yield p.name, got["scan_alarms"], got["scan"]


def for_the_list(alarms):
    """Alarms as the list takes them: the text, with its key. Those with one key are one."""
    texts, out = {}, []
    for a in alarms:
        if a.level == ALARM and can_be_reviewed(a.key):
            texts.setdefault(a.key, {}).setdefault(a.text, a)
    for key, said in texts.items():
        out.append(reserves.alarm(ALSO.join(said)))
        first = next(iter(said.values()))
        out[-1].key, out[-1].kind, out[-1].asset, out[-1].size = key, first.kind, first.asset, first.size
    return out


def find_alarm(key):
    """The alarm with this key, from the alarm memory and the saved runs, or Refused. An alarm that no saved run raises cannot be reviewed."""
    no = triggers.Refused
    try:
        entries, last = load_memory(MEMORY)
    except ValueError as e:
        raise no(f"the alarm memory {e}") from None
    e, source, name = entries.get(key), source_of(key), triggers.shown(key, 200)
    if e and e["level"] == UNREAD:
        raise no("this is something that was not read or not checked, not an alarm")
    if e and e["state"] != "open":
        raise no(f"this alarm cleared at {e['cleared_at']}")
    later = []
    for _, alarms, doc in saved_alarms(source, seconds(e["last_seen"]) if e else now()):
        found = next((a for a in (alarms if source == "triggers" else for_the_list(alarms)) if a.key == key), None)
        if found is not None:
            if later:       # the memory does not know it. A later run that looked at the same thing decides
                a = next(a for a in alarms if a.key == key)
                was = {"source": source, "kind": a.kind, "level": a.level, "chain": a.chain, "asset": a.asset, "time": a.time, "txid": a.txid}
                if any(not_looked_at(was, key, Found(payouts=x)) is None for x in later):
                    raise no("a later saved run looked at the same thing and does not raise this alarm")
            return found
        if e is None:
            if source != "payouts":     # the newest run alone says what stands
                break
            later.append(doc)
    raise no(f"no saved run raises an alarm with the key {name}")


def review(args):
    """Puts one alarm on the list. No request. -> the exit code, as that of checks.triggers --review."""
    try:
        if why := no_review(args.review):
            raise triggers.Refused(why)
        if args.replay:
            found = []
            if args.triggers:
                found += load_scan(args.triggers)["scan_alarms"]
            if args.payouts:
                found += for_the_list(payout_alarms(json.loads(pathlib.Path(args.payouts).read_text())))
            if args.reserves:
                found += for_the_list(reserve_alarms(load_reserves(args.reserves)))
        else:
            found = [find_alarm(args.review)]
        a = next((a for a in found if a.key == args.review), None)
        if getattr(a, "kind", None) in GROWS and not a.size:
            raise triggers.Refused("the run does not know how large this alarm is, so a review could not say up to what size it counts. Review it after a run that does")
        entry = triggers.add_review(args.review, args.reason, found)
    except triggers.Refused as e:
        print(f"NOT WRITTEN: {e}\nexit 2")
        return 2
    except Exception as e:
        print(f"NOT READ: {clean(reserves.error_text(e))}\nNothing was written. exit 3")
        return 3
    print(f"WRITTEN to state/{triggers.REVIEWED.name}, one entry:\n  {clean(entry['alarm'])}\n  key: {entry['key']}\n  reviewed {entry['reviewed']}: {clean(entry['reason'])}")
    for line in triggers.what_it_covers(entry, getattr(a, "asset", None)):
        print(f"  {line}")
    print("The next run lists it under REVIEWED\nexit 0")
    return 0


# ---------------------------------------------------------------- the end of a run, live or replayed

def sentences(alarms):
    """{key: the short sentence} of the alarms of this run."""
    same = {}
    for a in alarms:
        same.setdefault(a.key, []).append(a.said)
    return {key: in_words(plain.together, said) for key, said in same.items() if None not in said}


def on_watchers(e, key):
    """Whether an entry of the alarm memory is about watchers that were not read. The page says so in their own place: there it is no alarm, open or past."""
    return e["source"] == WATCH or key == f"run/{WATCH}"


def for_status(groups, entries=None, listed=None, said=None, known=plain.Known()):
    """The open alarms as the data file wants them. entries: the alarm memory, for the keys. listed: the list of reviewed alarms, for the reasons.
    said: the short sentences, by key. known: the event list, for an alarm that has none because this run did not raise it.
    Watchers that were not read are left out: the page says so in their own place, and nothing about them is an alarm there."""
    out, keys, letters = [], {id(e): k for k, e in (entries or {}).items()}, plain.Letters()
    unread = [e for e in groups.unread if not on_watchers(e, keys.get(id(e)))]

    def in_short(e):
        key = keys.get(id(e))
        words = (said or {}).get(key) or key and in_words(plain.of_memory, key, e, known) or plain.no_sentence()
        return dataclasses.replace(words, text=words.text + " It was not looked at again in the last run.") if e["not_looked_at"] else words

    def on_the_page(e):
        return in_words(lambda: letters.fill(in_short(e))) or {"plain": plain.no_sentence().text, "event": None, "route": None, "txs": []}

    def reviewed(e):
        item = (listed or {}).get(keys.get(id(e)))
        return {"on": e["reviewed"], "reason": clean(item["reason"]) if item else ""} if e["reviewed"] else None

    def review(e):
        if not e["reviewed"]:
            return ""
        item = (listed or {}).get(keys.get(id(e)))
        reason = clean(item["reason"]) if item else ""
        if e["not_looked_at"]:      # another sentence follows
            reason = reason.removesuffix(".")
        return f". Reviewed {e['reviewed']}" + (f": {reason}" if reason else "")
    for e in groups.new + groups.standing + groups.reviewed + unread:
        text = e["text"].removeprefix(e["kind"]).lstrip(": ") + review(e) + (
            f". Not looked at in the last run: {e['not_looked_at']}" if e["not_looked_at"] else "")
        out.append({"kind": e["kind"], "chain": e["chain"] if e["chain"] in status.CHAINS else None, "asset": e["asset"], "since": e["first_seen"], "text": text}
                   | on_the_page(e) | {"reviewed": reviewed(e)})
    return out


def finish(found, reviewed_text, at, memory_path, status_path, how="", keep=print, live=False, been_here=False, tidy=None):
    """Judges, writes the files, prints the summary. -> the exit code.
    live: not a replay. been_here: there are signs of an earlier run, other than status.json.
    tidy: removes old run files, once the alarm memory is written: (found, entries of the memory, keys on the list) -> lines for the summary."""
    alarms, reviewed, listed, old_files, kept = [], None, {}, (), []
    if reviewed_text is not False:
        listed, wrong = triggers.reviewed_list(reviewed_text)
        reviewed = listed
        alarms += [Alarm("triggers", BAD_LIST, clean(f"{BAD_LIST}: {why}"), f"triggers/list-not-usable/{hashlib.sha256(why.encode()).hexdigest()[:32]}",
                         said=in_words(plain.say, plain.TRIGGERS, BAD_LIST, {}) or plain.no_sentence()) for why in wrong]
    # what is wrong with the list is said by the list in use, not by the one the saved run had
    own = lambda: [a for a in found.scan_alarms if reviewed_text is False or not a.startswith(BAD_LIST)]
    known = in_words(plain.Known, found.scan, found.payouts) or in_words(plain.Known, found.scan) or plain.Known()
    for name, there, make in (("triggers", found.scan, lambda: trigger_alarms(own(), found.scan_unread, known)), ("payouts", found.payouts, lambda: payout_alarms(found.payouts, known)),
                              ("reserves", found.custody, lambda: reserve_alarms(found.custody, known)), ("watchers", found.watchers, lambda: watcher_alarms(found.watchers))):
        if there is not None:
            try:
                alarms += make()
            except Exception as e:
                found.forget(name)
                found.failed(name, f"its alarms cannot be read, {type(e).__name__}: {e}")
    alarms = one_line_for_a_chain(alarms, found)
    drop_unusable(found, at)
    recent, recent_lines = recent_transfers(found)
    old, moved, keep_memory, write_statuses = {}, None, True, None
    if live and found.listed:
        try:
            write_statuses = compare_statuses(found, memory_path.with_name(STATUSES), at, been_here or status_path.exists() or memory_path.exists())
        except Exception as e:
            found.failed("event-statuses", f"the statuses of the events were not compared with the run before, {type(e).__name__}: {e}")
    try:
        old, last = load_memory(memory_path)
        if last is None:
            no_memory = "no alarm memory found: first run, or it was lost"
            if been_here or status_path.exists():
                found.failed("alarm-memory", f"{no_memory}. There are signs of an earlier run: what only the memory held is not known, and every alarm counts as new")
            else:
                found.first.append(no_memory[0].upper() + no_memory[1:] + ". Every alarm counts as new")
        elif last > at and live:        # the lock leaves no room for a later run, so a clock was wrong
            if last > at + AHEAD:
                found.failed("alarm-memory", f"it was last written at {when(last)} UTC, {age(last - at)} ahead of the clock of this machine. "
                                             "Its entries are kept, and it is written again")
        elif last > at:
            keep_memory = False
            found.failed("alarm-memory", f"it was last written by a run of {when(last)} UTC, later than this one; nothing is written")
    except ValueError as e:
        moved = memory_path.with_name(f"{memory_path.stem}.damaged-{time.strftime('%Y%m%dT%H%M%SZ', time.gmtime(at))}.json")
        found.failed("alarm-memory", f"the file {e}. It is kept as {moved.name}, and every alarm counts as new")

    def judged():
        return remember(old, alarms + found.problems, reviewed, found, at)

    def open_alarms():
        return for_status(groups, entries, listed, sentences(alarms + found.problems), known)
    entries, groups = judged()
    if keep_memory:
        try:
            history.update(status_path.with_name("history.json"), found.custody or nothing_read("the reserve check gave no result", at),
                           found.scan and found.scan["table"], {k: e for k, e in entries.items() if not on_watchers(e, k)}, at, found.watchers)
        except Exception as e:
            found.failed("history-file", f"history.json was not brought up to date, {type(e).__name__}: {e}. The page still has the file before")
            entries, groups = judged()
        try:
            try:
                doc = status.build(found.custody or nothing_read("the reserve check gave no result", at), found.traffic, open_alarms(), at, found.watchers)
                wrong = status.faults(doc)
            except Exception as e:
                doc, wrong = None, [f"it could not be built, {type(e).__name__}: {e}"]
            if wrong and found.watchers:        # a fault in the figures of the watchers must not cost those of the reserves
                with contextlib.suppress(Exception):
                    without = status.build(found.custody or nothing_read("the reserve check gave no result", at), found.traffic, [], at)
                    if not status.faults(without):
                        found.failed(WATCH, f"not shown, because they would not fit the contract of status.json: {'; '.join(wrong[:3])}")
                        found.forget(WATCH)
                        entries, groups = judged()
                        doc = status.build(found.custody or nothing_read("the reserve check gave no result", at), found.traffic, open_alarms(), at)
                        wrong = status.faults(doc)
            if wrong:
                found.failed("status-file", f"status.json shows every coin as not read, because it would not fit its contract: {'; '.join(wrong[:3])}")
                entries, groups = judged()
                doc = status.build(nothing_read("the figures of this run did not fit the data contract", at), None, open_alarms(), at)
            doc["recent_transfers"] = recent        # last: it was checked alone, so it cannot be what does not fit
            write_json(status_path, doc, status.lay)
            if live:
                kept = readings.keep(status_path, at)
        except Exception as e:
            found.failed("status-file", f"status.json was not written, {type(e).__name__}: {e}. The page still has the file before")
            entries, groups = judged()
        remembered = lambda: write_json(memory_path, {"about": ABOUT, "last_run": stamp(at), "last_exit": exit_code(groups), "alarms": entries})
        try:
            if moved:
                memory_path.replace(moved)
            remembered()
            written = True
        except OSError as e:
            written = False
            found.failed("alarm-memory", f"not written, {type(e).__name__}: the next run will call the same alarms new")
            entries, groups = judged()
        if write_statuses:      # last: a run that is ended before this leaves the changes for the next one to tell
            try:
                write_statuses()
            except Exception as e:
                found.failed("event-statuses", f"the statuses of the events were not kept for the next run, {type(e).__name__}: {e}")
                entries, groups = judged()
                with contextlib.suppress(OSError):
                    remembered()
        if tidy:
            why = "the alarm memory was not written" if not written else "the list of reviewed alarms cannot be used" if any(a.kind == BAD_LIST for a in alarms) else None
            old_files = [f"Old run files: none removed, because {why}"] if why else tidy(found, entries, set(listed))
    if live:        # after everything else is written and judged
        recent_lines = recent_lines + transfer_history.keep(memory_path.with_name(transfer_history.NAME), recent, stamp(at))
    lines, code = summary(found, groups, at, how, entries, listed, [*kept, *old_files], recent_lines)
    keep("\n".join(lines + ["", f"exit {code}"]))
    return code


def keys_raised(path):
    """The keys of the alarms in a state/payout-replay or state/reserves file."""
    return {a.key for a in (payout_alarms(json.loads(path.read_text())) if path.name.startswith("payout-") else reserve_alarms(kept_reserves(path)))}


def tidy_up(folder):
    """What a live run does with the old run files (checks/retention.py) and the kept readings of the page (checks/readings.py) at its end."""
    def tidy(found, entries, listed):
        table = found.scan and found.scan["table"]
        at, block_time = now(), table and table["meta"].get("scanned_to_time")
        return retention.clean_up(ROOT, at, block_time, folder / "removed.txt", entries=entries, listed=listed, raised=keys_raised, table=table) + readings.clean_up(ROOT, at, block_time)
    return tidy


def show_plan():
    """What the next live run would remove, from what is on disk now. Removes and writes nothing, and makes no request."""
    try:
        entries, _ = load_memory(MEMORY)
        listed, wrong = triggers.reviewed_list(triggers.list_text())
        if wrong:
            raise ValueError(f"the list of reviewed alarms: {wrong[0]}")
        scans = [p / "triggers/inputs.json.gz" for p in runs_of(REPORTS, r"(\d{8}T\d{6}Z)", now()) if (p / "triggers/inputs.json.gz").exists()]
        table = json.loads(gzip.decompress(scans[0].read_bytes()))["table"] if scans else {"triggers": {}}
        at = now()
        items = retention.plan(ROOT, at, entries, set(listed), keys_raised, table)
        kept = readings.plan_lines(ROOT, at)
    except Exception as e:
        print(f"NO PLAN, and a live run would remove nothing: {clean(reserves.error_text(e))}\nexit 3")
        return 3
    print("\n".join([f"Old run files, {when(at)} UTC. This is a plan: nothing was removed"] + retention.lines_of(items, ROOT, at) + kept + ["", "exit 0"]))
    return 0


@contextlib.contextmanager
def one_run():
    LOCK_FILE.parent.mkdir(parents=True, exist_ok=True)
    with open(LOCK_FILE, "a") as f:
        try:
            fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise BlockingIOError("another run is at work") from None
        yield


def replay(args):
    found = Found()
    beside = pathlib.Path(args.triggers).resolve().parent / "late.json" if args.triggers else None      # as a live run leaves it
    for name, given, load in (("payouts", args.payouts, lambda p: {"payouts": json.loads(pathlib.Path(p).read_text())}), ("triggers", args.triggers, load_scan),
                              ("reserves", args.reserves, lambda p: {"custody": load_reserves(p)}),
                              ("traffic", args.traffic, lambda p: {"traffic": json.loads(pathlib.Path(p).read_text())}),
                              ("watchers", args.watchers, lambda p: {"watchers": watchers.load(p)}),
                              (LATE, args.late or (beside if beside and beside.is_file() else None), lambda p: {"late": json.loads(pathlib.Path(p).read_text())})):
        if given is None:
            found.failed(name, "not part of this replay")
            continue
        try:
            for k, v in load(given).items():
                setattr(found, k, v)
            read_times(found)
        except Exception as e:
            found.forget(name)
            found.failed(name, f"the saved run cannot be used, {type(e).__name__}: {e}", "the saved run cannot be used")
    times = read_times(found)
    times.pop(LATE, None)       # it is no check, and it does not say when the run was
    if not times:
        print("NOTHING READ: none of the saved runs can be used\n" + "\n".join(f"  ?? {p.text}" for p in found.problems) + "\nNothing was written.\nexit 3")
        return 3
    if args.reviewed:
        text = pathlib.Path(args.reviewed).read_text()
    else:
        text = found.scan.get("reviewed") if found.scan else False
    out = pathlib.Path(args.out)
    return finish(found, text, max(times.values()), out / "alarms-seen.json", out / "status.json", ", a replay of saved runs, no request was made")


def end_on_signals():
    """So that a check at work is ended too. A run that was told to live on when its terminal closes (nohup) does."""
    for s in (signal.SIGTERM, signal.SIGHUP):
        if signal.getsignal(s) != signal.SIG_IGN:
            signal.signal(s, lambda *_: sys.exit(3))


def whole_days(text):
    """The value of --keep-all-days. Below one day nothing would keep the runs of today."""
    if not re.fullmatch(r"[1-9][0-9]{0,3}", text):
        raise argparse.ArgumentTypeError("a whole number of days, 1 or more")
    return int(text)


def whole_minutes(text):
    if not re.fullmatch(r"[1-9][0-9]{0,3}", text):
        raise argparse.ArgumentTypeError("a whole number of minutes, 1 or more")
    return int(text)


def step_limit(text):
    """N or NAME=N. -> (the name of the step or None for every step, the minutes)"""
    name, named, number = text.rpartition("=")
    names = [s.name for s in steps(ROOT)]
    if named and name not in names:
        raise argparse.ArgumentTypeError(f"no step has the name {name!r}. The steps are {', '.join(names)}")
    return name if named else None, whole_minutes(number)


def main(argv=None):
    ap = argparse.ArgumentParser(prog="python3 -m checks.run", description="Every check in the right order, with a short summary.")
    ap.add_argument("--node", metavar="URL", help="read Ergo's history from this machine's indexed node instead of the public explorer")
    ap.add_argument("--replay", action="store_true", help="work from saved runs: no request, writes only in --out")
    ap.add_argument("--out", metavar="DIR", help="with --replay: where alarms-seen.json, status.json and history.json go; the memory and the history there are used and updated")
    ap.add_argument("--reserves", metavar="DIR", help="with --replay: a folder of .cache/ws3/runs")
    ap.add_argument("--triggers", metavar="DIR", help="with --replay: a folder written by checks.triggers --save")
    ap.add_argument("--payouts", metavar="FILE", help="with --replay: a state/payout-replay file")
    ap.add_argument("--traffic", metavar="FILE", help="with --replay: a traffic-by-chain.json")
    ap.add_argument("--watchers", metavar="FILE", help="with --replay: a watchers.json")
    ap.add_argument("--late", metavar="FILE", help="with --replay: the late.json of a saved run, if it is not beside the folder of --triggers")
    ap.add_argument("--reviewed", metavar="FILE", help="with --replay: the list of reviewed alarms to use instead of the one the saved run had")
    ap.add_argument("--plan", action="store_true", help="list the old run files that the next live run would remove, and why. Removes nothing")
    ap.add_argument("--keep-all-days", metavar="N", type=whole_days, help=f"for how many days a live run keeps all old run files, {retention.KEEP_ALL_DAYS} without this option; also with --plan")
    ap.add_argument("--step-minutes", metavar="N", type=step_limit, action="append", default=[],
                    help="a live run in which no step runs longer than N minutes. NAME=N is the limit of the step NAME instead. Can be given more than once")
    ap.add_argument("--minutes", metavar="M", type=whole_minutes, help="a live run whose steps get M minutes together. One with less than a minute left is not started")
    ap.add_argument("--review", metavar="KEY", help="put the open alarm with this key on the list of reviewed alarms; needs --reason. No request. With --replay, an alarm of the saved runs that are named")
    ap.add_argument("--reason", metavar="TEXT", help="why the alarm is set aside; kept with the entry")
    args = ap.parse_args(argv)
    if (args.review is None) != (args.reason is None):
        ap.error("--review and --reason go together")
    if args.reason is not None and not triggers.written(args.reason):
        ap.error("--reason is blank")
    saved = [args.reserves, args.triggers, args.payouts, args.traffic, args.watchers, args.late, args.reviewed]
    if args.keep_all_days is not None:
        if args.replay or args.review is not None:
            ap.error("--keep-all-days goes with a live run or with --plan")
        retention.KEEP_ALL_DAYS = args.keep_all_days
    if (args.step_minutes or args.minutes) and (args.replay or args.plan or args.review is not None):
        ap.error("--step-minutes and --minutes go with a live run")
    for name, number in collections.Counter(name for name, _ in args.step_minutes).items():
        if number > 1:
            ap.error(f"--step-minutes is given more than once for {'every step' if name is None else f'the step {name}'}")
    if args.plan:
        if args.node or args.replay or args.out or args.review is not None or any(saved):
            ap.error("--plan stands alone")
        return show_plan()
    if args.review is not None:
        if args.node or args.out or args.traffic or args.watchers or args.late or args.reviewed or args.replay != any(saved[:3]):
            ap.error("--review stands alone, or with --replay and at least one of --reserves, --triggers, --payouts")
        return review(args)
    if args.replay:
        if args.node or not args.out or not any(saved[:5]):
            ap.error("--replay needs --out and at least one of --reserves, --triggers, --payouts, --traffic, --watchers, and takes no --node")
        if any(pathlib.Path(args.out).resolve().is_relative_to(p.resolve()) for p in (STATE, STATUS.parent)):
            ap.error("--out: a replay does not write into state/ or dashboard/")
        if args.reviewed and not pathlib.Path(args.reviewed).is_file():
            ap.error("--reviewed: no such file")
        return replay(args)
    if args.out or any(saved):
        ap.error("these options go with --replay")
    if args.node:
        try:
            flows.node_address(args.node)
        except ValueError as e:
            ap.error(str(e))
    end_on_signals()
    try:
        with one_run():
            folder = REPORTS / time.strftime("%Y%m%dT%H%M%SZ", time.gmtime(now()))
            been_here = REPORTS.exists() and any(REPORTS.iterdir())
            folder.mkdir(parents=True)
            found = live(folder, args.node, lambda s: print(s, file=sys.stderr, flush=True), dict(args.step_minutes), args.minutes)

            def keep(text):
                with contextlib.suppress(OSError):
                    (folder / "summary.txt").write_text(text + "\n")
                print(text)
            return finish(found, triggers.list_text(), now(), MEMORY, STATUS, keep=keep, live=True, been_here=been_here, tidy=tidy_up(folder))
    except Exception as e:      # whatever it was, this is no result
        print(f"NOT DONE: {clean(reserves.error_text(e))}\nThis run gives no result. exit 3")
        return 3


if __name__ == "__main__":
    sys.exit(main())
