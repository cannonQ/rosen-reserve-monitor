"""Which messages about slow transfers are due after a run, and their text. They are printed into the log of the run, and posted to a Telegram chat when a bot is set up
(tools/telegram.py).

    run(tree, page, root)                       read the list of recent transfers and the memory in the tree for `live`, write the memory, post. -> what to print
    decide(block, memory, at, page)             -> (the new memory, the texts that are due). Reads and writes nothing
    deliver(memory, block, at, page, post, note)
                                                -> (the memory with what was posted, lines for the log). post: what posts one text. note: what keeps that it was posted

tools/publish_live.py calls it at the end of `stage`, when the tree is built. So the memory goes to `live` with the reading it was made from, and what is printed
is looked through for the key like everything else. A run of the monitor by hand does not come here.

The rules, on the block `recent_transfers` of dashboard/status.json (checks/late.py):
  one message when a transfer is first seen slow, and one when a transfer that had it is paid. None in between and none twice, but for the cases named under
  the memory
  none for a slow transfer while a payout was seen that may be its own (`maybe_paid`), and no entry. If that ends and it is still slow, the message comes then
  none for a transfer that is stopped, or of which it is not known whether it was paid. When the list was not read, nothing is decided and the memory stays as it was
  a transfer whose deposit is older than the window of the list when it is first seen slow gets none, and none when it is paid
  a transfer that had its message and is stopped then, or is no longer in the list, gets no other one. One that the list names in `left_out` is still in it, and so
  is one that is missing while nobody could look for payouts on its receiving chain

Posting, when a bot is set up:
  a message that is due and was not posted is tried again in each later run. The one that a transfer is not paid only while the list still shows it as slow and no
  payout was seen that may be its own, with a text made anew from that run. Once the transfer is paid, only the message about the payment goes out
  the message about a payment is tried for POST_FOR_H hours after it became due, and then given up
  at most POSTS messages are tried in one run: first those of which no try failed yet, then those whose last failed try is the oldest. Among equals the one that became
  due first, then the one with the oldest deposit. The rest waits for the next run
  a try without a usable answer may have put the message into the chat. It is tried again in the next run, and after MAYBE such tries it counts as posted
  a fault in posting costs the post and nothing else

The memory, state/transfer-messages.json. `transfers` has an entry under the event id of each transfer that was seen slow:
  event, event_id      the number and the id of the transfer. A row with the same id and another number is not this one
  to                   the receiving chain. An entry of an earlier version does not have it
  first_slow           the time of the reading in which it was first slow
  slow, paid           each {"due", "text", "sent"}: the time of the reading that made the message due, the message, and the time of the reading in which Telegram took it.
                       `sent` is null when it was not posted. An entry of an earlier version does not have it and counts as posted. Null when there was none.
                       After a try that failed also "tried", the time of the reading with the last such try, and after one without a usable answer "maybe", how many
                       of these there were
  closed               {"at", "why"}: no message becomes due after this. Null while the one about the payment can still come. The one about the payment can still
                       be waiting to be posted. When that is given up, `why` says so
An entry that was closed more than KEEP_DAYS days before the reading is dropped.
It is written before anything is posted, so that nothing is posted in a run that cannot write it, and once more with what was posted, before anything is printed.
If the publish is refused, the next run makes the same
messages again, because it starts from the memory that is on `live`. A memory that is missing or cannot be used counts as empty: then the transfers that are slow and
inside the window get their message again.

So that they are not posted again, what was posted is also kept in .cache/telegram/sent.json, {event id: {"slow" or "paid": the time of the reading}}. GitHub keeps the cache
also when the publish is refused. The file is written after each post, and only with a bot. A message that is in it counts as posted, and its time goes into the memory.
What is older than KEEP_DAYS days is dropped, and a file that cannot be used counts as empty.

A message can still be in the chat twice:
  when both are lost, the memory with the post in it and this file. So it is when a run is cut off after the post, or when the key is found and nothing is kept
  when Telegram took it and its answer was lost: it is tried once more, in the next run. The count of such tries is in the memory only, so when the publish is
  refused too it can be tried more often
And when the publish is refused in the run that saw a transfer slow for the first time, and it is paid before the next run, there is no message about the payment.
"""
import collections
import html
import json
import os
import pathlib
import re

from checks import events, late, status
from checks.reserves import seconds, stamp

STATUS, MEMORY = "dashboard/status.json", "state/transfer-messages.json"
SENT = ".cache/telegram/sent.json"      # below the folder of the repository, not in the tree
ABOUT = "Which messages about slow transfers were due, so that none is made twice. Written by the hourly run (tools/messages.py)."
HEADING = "Messages that would be posted"
HEADING_BOT = "Messages to post"
KEEP_DAYS = 30
POSTS = 5               # messages that are tried in one run
POST_FOR_H = 24
MAYBE = 2               # tries without a usable answer after which a message counts as posted
PAID = "paid"           # why an entry is closed
GIVEN_UP = f"paid, and the message about it could not be posted within {POST_FOR_H} hours"
FROM_LIST = "Deposit time from Rosen's list."
TX_PAGES = {  # the page of a transaction: what stands before its id and after it. The table of dashboard/index.html, and a test compares the two
    "ergo": ("https://ergexplorer.com/transactions/", ""),
    "cardano": ("https://cardanoscan.io/transaction/", ""),
    "bitcoin": ("https://mempool.space/tx/", ""),
    "bitcoin-runes": ("https://mempool.space/tx/", ""),
    "ethereum": ("https://etherscan.io/tx/", ""),
    "binance": ("https://bscscan.com/tx/", ""),
    "doge": ("https://dogechain.com/tx/", ""),
    "firo": ("https://chainz.cryptoid.info/firo/tx.dws?", ".htm"),
    "handshake": ("https://shakeshift.com/transaction/", "")}
TX_ID, TX_ID_0X = re.compile(r"[0-9a-fA-F]{64}"), re.compile(r"0x[0-9a-fA-F]{64}")      # as the page has them
Message = collections.namedtuple("Message", "sentence links")       # links: [(label, address)]


# ---------------------------------------------------------------- the texts

def plain(message):
    """For the log and the memory."""
    return " ".join([message.sentence, *(f"{label}: {address}" for label, address in message.links)])


def markup(message):
    """For Telegram, in its HTML. Nothing in the sentence can be a tag, whatever a token is called."""
    links = " · ".join(f'<a href="{html.escape(address)}">{html.escape(label)}</a>' for label, address in message.links)
    return html.escape(message.sentence, quote=False) + (f"\n{links}" if links else "")


def tx_link(label, chain, tx):
    """[(label, address)] of a transaction, or [] for a chain without a page or an id that is not in the form of that chain."""
    form = TX_ID_0X if chain in ("ethereum", "binance") else TX_ID
    return [(label, tx.join(TX_PAGES[chain]))] if chain in TX_PAGES and isinstance(tx, str) and form.fullmatch(tx) else []


def details(r, page):
    return [("Details", f"{page}dashboard/#transfer-{r['event']}")] if page else []


def moment(time, at):
    """The clock of a time, after its day when that is not the day of the reading."""
    return f"{'' if time[:10] == at[:10] else f'{time[:10]} '}{time[11:16]} UTC"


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


def reports_text(reports, at):
    """How many watchers had a report on Ergo that stands, by the time the count is of, and how many are needed. reports: as the row has it, or None for a row from before it
    was there. Without a count or a usable time of it the text gives no number."""
    n, m, t = ((reports or {}).get(k) for k in ("count", "needed", "at"))
    if n is None or not isinstance(t, str) or not status.TIME.fullmatch(t):
        return "The watchers have not handed it to the guards on Ergo yet."
    need = "" if m is None else f", {m} are needed now"
    if n == 0:
        return f"By {moment(t, at)} no watcher had reported it on Ergo{need}."
    return f"By {moment(t, at)} {n} watcher{'s' * (n > 1)} had reported it on Ergo{need}. The watchers have not handed it to the guards yet."


def ergo_text(trigger, at, triggers_read, reports=None):
    """What is known of the trigger on Ergo, by which the watchers hand a transfer to the guards. Without one, `triggers_read` of the block tells "there is none"
    from "nobody looked". Single watchers can have reported a transfer that has no trigger yet: the text says how many, and when that is not known it does not say that none did."""
    if trigger:
        return f"Watchers reported it on Ergo at {moment(trigger['time'], at)}." if trigger["time"] else "A watcher report on Ergo is known, its time was not read."
    return reports_text(reports, at) if triggers_read else "Whether the watchers reported it on Ergo was not read."


def ending(r):
    return "" if r["deposit"]["from_chain"] else f" {FROM_LIST}"


def slow_text(r, at, page, triggers_read):
    """-> Message. at: the time of the reading. triggers_read: as the block has it."""
    what = f"{r['amount']['short']} {r['token']['from']}" if r["amount"] else "amount not known"
    trigger = r.get("trigger")
    source, target = (status.CHAINS[r[way]][0] for way in status.WAYS)
    text = (f"Transfer {r['event']}, {what}, {source} to {target}. Deposited {moment(r['deposit']['time'], at)}, not paid after {r['hours']} hours. "
            f"{ergo_text(trigger, at, triggers_read, r.get('reports'))} {wallet_text(target, r['hot_wallet'])}{ending(r)}")
    links = tx_link("Deposit", r["from"], r["deposit"].get("tx")) + (tx_link("Ergo", "ergo", trigger.get("tx")) if trigger else []) + details(r, page)
    return Message(events.one_line(text), links)        # whatever a token is called


def paid_text(r, page):
    """-> Message"""
    return Message(f"Transfer {r['event']} was paid after {r['hours']} hours.{ending(r)}", tx_link("Payout", r["to"], (r.get("payout") or {}).get("tx")) + details(r, page))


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
                e["slow"] = {"due": at, "text": plain(slow_text(r, at, page, block.get("triggers_read"))), "sent": None}
                due.append(e["slow"]["text"])
        elif e is None or e["closed"] or r["event"] != e["event"]:
            continue
        elif r["state"] == "processed":
            e["paid"] = {"due": at, "text": plain(paid_text(r, page)), "sent": None}
            due.append(e["paid"]["text"])
            close(e, PAID)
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


# ---------------------------------------------------------------- posting

def to_post(e):
    """Which message of an entry is due and not posted: "slow", "paid" or None. One without `sent` is of an earlier version and counts as posted."""
    unsent = lambda kind: e[kind] is not None and e[kind].get("sent", "") is None
    return "paid" if unsent("paid") and e["closed"] and e["closed"]["why"] == PAID else "slow" if unsent("slow") and not e["closed"] else None


def deliver(memory, block, at, page, post, note):
    """memory: as `decide` gives it, left as it is. post(text in HTML) -> an answer with `ok`, `why`, `stop` and `maybe` (tools/telegram.py). note(event id, kind) keeps at once
    that a message counts as posted. Whatever the two do, this goes on."""
    new, lines, todo, n, waiting, stopped, not_noted = {k: dict(e) for k, e in memory.items()}, [], [], 0, 0, False, None
    rows = {(r["event_id"], r["event"]): r for r in block["transfers"]}
    for k, e in new.items():
        kind, r = to_post(e), rows.get((k, e["event"]))
        if kind == "paid" and seconds(at) - seconds(e["paid"]["due"]) >= POST_FOR_H * 3600:
            e["closed"] = e["closed"] | {"why": GIVEN_UP}
            lines.append(f"Given up, not posted within {POST_FOR_H} hours: {e['paid']['text']}")
        elif kind == "paid":
            todo.append((e, kind, paid_text(r, page) if r and r["state"] == "processed" else None, r))
        elif kind:
            todo.append((e, kind, slow_text(r, at, page, block.get("triggers_read")) if r and r["state"] == "slow" and not r["maybe_paid"] else None, r))
    for e, kind, message, _ in sorted(todo, key=lambda x: (x[0][x[1]].get("tried") or "", x[0][x[1]]["due"], x[3]["deposit"]["time"] if x[3] else "")):
        ok, why, tried, maybe = False, None, False, False
        if message is None:
            why = f"the list does not show it as {'paid' if kind == 'paid' else 'slow and unpaid'} in this run"
        elif n < POSTS and not stopped:
            n, tried = n + 1, True
            try:
                answer = post(markup(message))
                ok, why, stopped, maybe = answer.ok is True, answer.why, answer.stop, answer.maybe
            except Exception as x:
                why = f"an unexpected error, {type(x).__name__}"
        text = plain(message) if message else e[kind]["text"]
        if tried and not ok:
            e[kind] = e[kind] | {"tried": at} | ({"maybe": e[kind].get("maybe", 0) + 1} if maybe else {})
        counts = maybe and e[kind]["maybe"] >= MAYBE
        if ok or counts:
            e[kind] = e[kind] | {"text": text, "sent": at}
            try:
                note(e["event_id"], kind)
            except Exception as x:
                not_noted = type(x).__name__
        waiting += not (ok or maybe)
        lines.append(f"{'Posted' if ok else 'Waiting' if why is None else f'Waiting, {why}' if message is None else f'Perhaps posted, no answer came: {why}' if maybe else f'Not posted, {why}'}: {text}")
        lines += [f"Counted as posted after {MAYBE} tries without an answer."] * counts
    lines += [f"What was posted could not be noted in the cache, {not_noted}. If this run is not published, it can be posted again"] * bool(not_noted)
    return new, [f"{HEADING_BOT}: {len(todo)}", *lines, *([f"{waiting} message{'s' * (waiting > 1)} not posted in this run. The next run tries again"] if waiting else [])]


def bot():
    """-> (what posts one text, or None; a line for the log, or None). Never raises."""
    try:
        from tools import telegram      # here, so that a fault in it costs the posts and nothing else
        return telegram.from_environment(os.environ)
    except Exception as e:
        return None, f"The part that posts could not be used, {type(e).__name__}: the messages are only printed."


# ---------------------------------------------------------------- the memory

def usable(doc):
    """Whether a document has the shape that write() gives it. More fields than these do no harm."""
    is_time = lambda x: isinstance(x, str) and status.TIME.fullmatch(x) is not None
    part = lambda x, at, words: x is None or isinstance(x, dict) and is_time(x.get(at)) and isinstance(x.get(words), str) and (x.get("sent") is None or is_time(x["sent"]))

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


def save(path, text):
    """Whole or not at all."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f"{path.name}.{os.getpid()}.tmp")
    try:
        with open(tmp, "w") as f:
            f.write(text)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)


def write(path, entries):
    save(path, json.dumps({"about": ABOUT, "transfers": entries}, indent=1) + "\n")


def load_sent(path, at):
    """-> {event id: {kind: time}}, what was posted in the KEEP_DAYS days before the reading, as the file in the cache has it. Empty when it cannot be used. Never raises."""
    try:
        doc, first = json.loads(path.read_bytes()), stamp(seconds(at) - KEEP_DAYS * 86400)
        if not all(kind in ("slow", "paid") and status.TIME.fullmatch(time) for kinds in doc.values() for kind, time in kinds.items()):
            return {}
        recent = {k: {kind: time for kind, time in kinds.items() if time >= first} for k, kinds in doc.items()}
        return {k: kinds for k, kinds in recent.items() if kinds}
    except Exception:       # whatever is in the file
        return {}


def with_sent(entries, sent):
    """The entries, where a message that is in the file of the cache and has no time of posting gets the time from there."""
    return {k: e | {kind: e[kind] | {"sent": time} for kind, time in sent.get(k, {}).items() if e[kind] and e[kind].get("sent", "") is None} for k, e in entries.items()}


def run(tree, page, root):
    """tree: the folder that goes on `live`. root: the folder of the repository, with .cache. -> the lines for the log, as one text"""
    tree = pathlib.Path(tree)
    doc = json.loads((tree / STATUS).read_text())
    block = doc["recent_transfers"]
    post, said = bot()
    said = [said] if said else []
    if block["read_error"] is not None:
        return "\n".join([*said, f"{HEADING_BOT if post else HEADING}: 0"]) + "\nThe list of recent transfers was not read in this run, so nothing was decided"
    before, why = load(tree / MEMORY)
    after, due = decide(block, before, doc["generated"], page)
    after = kept(after, doc["generated"])
    if post:
        sent = load_sent(pathlib.Path(root) / SENT, doc["generated"])
        after = with_sent(after, sent)
    if why or after != before or post and any(to_post(e) for e in after.values()):
        write(tree / MEMORY, after)
    lines = [f"{HEADING}: {len(due)}", *due]
    if post:
        def note(event_id, kind):
            sent.setdefault(event_id, {})[kind] = doc["generated"]
            save(pathlib.Path(root) / SENT, json.dumps(sent, indent=1) + "\n")
        posted = after
        try:
            posted, lines = deliver(after, block, doc["generated"], page, post, note)
        except Exception as e:
            lines.append(f"Nothing was posted in this run: {type(e).__name__}")
        try:
            if posted != after:
                write(tree / MEMORY, posted)
        except Exception as e:      # what was posted cannot be taken back, so the log still says it
            lines.append(f"What was posted could not be noted, {type(e).__name__}. It can be posted again")
    return "\n".join([*([why] if why else []), *said, *lines])
