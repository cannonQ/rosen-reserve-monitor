"""Which messages about slow transfers are due after a run, and their text. Nothing is sent: they are printed into the log of the run.

    run(tree, page)                     read the list of recent transfers and the memory in the tree for `live`, write the memory. -> what to print
    decide(block, memory, at, page)     -> (the new memory, the texts that are due). Reads and writes nothing

tools/publish_live.py calls it at the end of `stage`, when the tree is built. So the memory goes to `live` with the reading it was made from, and what is printed
is looked through for the key like everything else. A run of the monitor by hand does not come here.

The rules, on the block `recent_transfers` of dashboard/status.json (checks/late.py):
  one message when a transfer is first seen slow, and one when a transfer that had it is paid. None in between and none twice
  none for a slow transfer while a payout was seen that may be its own (`maybe_paid`), and no entry. If that ends and it is still slow, the message comes then
  none for a transfer that is stopped, or of which it is not known whether it was paid. When the list was not read, nothing is decided and the memory stays as it was
  a transfer whose deposit is older than the window of the list when it is first seen slow gets none, and none when it is paid
  a transfer that had its message and is stopped then, or is no longer in the list, gets no other one. One that the list names in `left_out` is still in it, and so
  is one that is missing while nobody could look for payouts on its receiving chain

The memory, state/transfer-messages.json. `transfers` has an entry under the event id of each transfer that was seen slow:
  event, event_id      the number and the id of the transfer. A row with the same id and another number is not this one
  to                   the receiving chain. An entry of an earlier version does not have it
  first_slow           the time of the reading in which it was first slow
  slow, paid           each {"due", "text"}: the time of the reading that made the message due, and the message. Null when there was none
  closed               {"at", "why"}: no message comes after this. Null while the one about the payment can still come
An entry that was closed more than KEEP_DAYS days before the reading is dropped.
It is written before anything is printed. So a message can be lost when a run is cut off after that. If the publish is refused, the next run makes the same
messages again, because it starts from the memory that is on `live`. A memory that is missing or cannot be used
counts as empty: then the transfers that are slow and inside the window get their message again.
"""
import json
import os
import pathlib

from checks import events, late, status
from checks.reserves import seconds, stamp

STATUS, MEMORY = "dashboard/status.json", "state/transfer-messages.json"
ABOUT = "Which messages about slow transfers were due, so that none is made twice. Written by the hourly run (tools/messages.py)."
HEADING = "Messages that would be posted"
KEEP_DAYS = 30
FROM_LIST = "Deposit time from Rosen's list."


# ---------------------------------------------------------------- the texts

def pair(x, y):
    """The short figures of two amounts, or finer ones when they differ and the short ones do not."""
    return (x["short"], y["short"]) if x["short"] != y["short"] else status.short_pair(x, y)


def wallet_text(chain, w):
    """What the hot wallet on the receiving chain holds, from the finding of checks/late.py."""
    it, t, f = f"The {chain} hot wallet", w["token"], w["fee"]
    if w["finding"] == "not read":
        return f"It is not known whether the {chain} hot wallet holds enough to pay it." if w["wallet_was_read"] else f"{it} was not read."
    if w["finding"] == "enough":
        return f"{it} holds enough to pay it."
    if w["finding"] == "fee not known":
        return f"{it} holds enough {t['name']}. Whether it has enough {f['name']} for the chain fee could not be judged."
    if w["finding"] != "not enough":
        raise ValueError("a finding that is not known")
    lacks, older = [], len(f["older_unpaid"] if f["on_top"] else w["older_unpaid"])     # where the coin is paid out, it is needed for older ones in any token
    whom = f" for this and {older} older unpaid transfer{'s' * (older > 1)}" if older else ""
    if not t["enough"]:
        holds, needs = pair(t["holds"], t["needs"])
        lacks.append(f"holds {holds} {t['name']} and needs {needs}{whom}")
    if f["enough"] is False:
        if not f["on_top"]:
            more = int(f["with_payouts"]["raw"])      # a payout of a token carries some coin of the chain
            holds, needs = pair(f["holds"], late.figure(int(f["needs"]["raw"]) + more, f["needs"]["decimals"]))
            what = ", this payout and older unpaid ones" if f["older_unpaid"] else " and for what goes out with the payout" if more else ""
            lacks.append(f"holds {holds} {f['name']} and needs {needs} for the chain fee{what}")
        elif t["enough"]:       # the coin is paid out itself, and only what comes on top is missing
            holds, needs = pair(f["holds"], late.figure(int(t["needs"]["raw"]) + int(f["needs"]["raw"]), f["needs"]["decimals"]))
            lacks.append(f"holds {holds} {f['name']} and needs {needs} with the chain fee{whom}")
    return f"{it} {'. It '.join(lacks)}. It needs a top-up."


def ending(r, page):
    return ("" if r["deposit"]["from_chain"] else f" {FROM_LIST}") + (f" {page}dashboard/#transfer-{r['event']}" if page else "")


def slow_text(r, at, page):
    """at: the time of the reading."""
    what = f"{r['amount']['short']} {r['token']['from']}" if r["amount"] else "amount not known"
    day, clock = r["deposit"]["time"][:10], r["deposit"]["time"][11:16]
    source, target = (status.CHAINS[r[way]][0] for way in status.WAYS)
    text = (f"Transfer {r['event']}, {what}, {source} to {target}. Deposited {'' if day == at[:10] else f'{day} '}{clock} UTC, not paid after {r['hours']} hours. "
            f"{wallet_text(target, r['hot_wallet'])}{ending(r, page)}")
    return events.one_line(text)        # whatever a token is called


def paid_text(r, page):
    return f"Transfer {r['event']} was paid after {r['hours']} hours.{ending(r, page)}"


# ---------------------------------------------------------------- what is due

def decide(block, memory, at, page):
    """block: `recent_transfers`, read. memory: {event id: entry}, left as it is. at: the time of the reading. page: the address of the page, or None."""
    new, due, there = {k: dict(e) for k, e in memory.items()}, [], set()
    start = seconds(block["payouts_read"]) - block["window_hours"] * 3600
    close = lambda e, why: e.update(closed={"at": at, "why": why})
    for r in reversed(block["transfers"]):      # the oldest deposit first
        there.add(r["event_id"])
        e = new.get(r["event_id"])
        if e is None and r["state"] == "slow":
            if r["maybe_paid"]:
                continue
            e = new[r["event_id"]] = {"event": r["event"], "event_id": r["event_id"], "to": r["to"], "first_slow": at, "slow": None, "paid": None, "closed": None}
            if seconds(r["deposit"]["time"]) < start:
                close(e, f"its deposit was older than {block['window_hours']} hours when it was first seen slow, so it gets no message")
            else:
                e["slow"] = {"due": at, "text": slow_text(r, at, page)}
                due.append(e["slow"]["text"])
        elif e is None or e["closed"] or r["event"] != e["event"]:
            continue
        elif r["state"] == "processed":
            e["paid"] = {"due": at, "text": paid_text(r, page)}
            due.append(e["paid"]["text"])
            close(e, "paid")
        elif r["state"] == "stopped":
            close(e, "stopped")
    left_out, unread = [x["event"] for x in block["left_out"]], [c["chain"] for c in block["counts"] if not c["payouts_checked"]]
    for k, e in new.items():
        if not e["closed"] and k not in there and e["event"] not in left_out and e.get("to") not in unread:
            close(e, "no longer in the list")
    return new, due


def kept(entries, at):
    """Without those that were closed more than KEEP_DAYS days before the reading. Times of one form have the order of their text."""
    first = stamp(seconds(at) - KEEP_DAYS * 86400)
    return {k: e for k, e in entries.items() if not e["closed"] or e["closed"]["at"] >= first}


# ---------------------------------------------------------------- the memory

def usable(doc):
    """Whether a document has the shape that write() gives it. More fields than these do no harm."""
    is_time = lambda x: isinstance(x, str) and status.TIME.fullmatch(x) is not None
    part = lambda x, at, words: x is None or isinstance(x, dict) and is_time(x.get(at)) and isinstance(x.get(words), str)

    def entry(k, e):
        return (isinstance(e, dict) and {"event", "event_id", "first_slow", "slow", "paid", "closed"} <= set(e) and type(e["event"]) is int and e["event_id"] == k and isinstance(e.get("to", ""), str)
                and is_time(e["first_slow"]) and part(e["slow"], "due", "text") and part(e["paid"], "due", "text") and part(e["closed"], "at", "why"))
    return isinstance(doc, dict) and isinstance(doc.get("transfers"), dict) and all(entry(k, e) for k, e in doc["transfers"].items())


def load(path):
    """-> (the entries, why they are none or None)"""
    again = "It counts as empty, so transfers that are slow now can get a message again"
    try:
        doc = json.loads(path.read_bytes())
    except FileNotFoundError:
        return {}, f"There is no memory of earlier messages. {again}"
    except Exception as e:      # whatever is in the file
        return {}, f"The memory of earlier messages cannot be used, {type(e).__name__}. {again}"
    return (doc["transfers"], None) if usable(doc) else ({}, f"The memory of earlier messages cannot be used, it does not have the right shape. {again}")


def write(path, entries):
    """Whole or not at all."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f"{path.name}.{os.getpid()}.tmp")
    try:
        with open(tmp, "w") as f:
            f.write(json.dumps({"about": ABOUT, "transfers": entries}, indent=1) + "\n")
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)


def run(tree, page):
    """tree: the folder that goes on `live`. -> the lines for the log, as one text"""
    tree = pathlib.Path(tree)
    doc = json.loads((tree / STATUS).read_text())
    block = doc["recent_transfers"]
    if block["read_error"] is not None:
        return f"{HEADING}: 0\nThe list of recent transfers was not read in this run, so nothing was decided"
    before, why = load(tree / MEMORY)
    after, due = decide(block, before, doc["generated"], page)
    after = kept(after, doc["generated"])
    if why or after != before:
        write(tree / MEMORY, after)
    return "\n".join([*([why] if why else []), f"{HEADING}: {len(due)}", *due])
