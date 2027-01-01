"""How long recent transfers have waited to be paid, counted from the deposit on the chain the user sent from. It is a list, not an alarm.

    python3 -B -m checks.late --save FILE [--node URL]     read when each deposit was put in a block, and write what the list is made of
    block(late, payouts, scan, custody, watch)             -> the list for status.json, from that file and the documents of the other checks. No request
    lines(block)                                           -> the same for the summary of a run
    not_read(why)                                          -> the block of a run that has no list

checks/run.py starts it as the last step of a run. So a source that hangs here takes no time from any other step, and a fault here costs the list and
nothing else: no alarm, no other exit code, no entry in the alarm memory. The list is made at the end of the run, also in a replay.

Which transfers: every one whose deposit is less than WINDOW_H hours before the read of the payouts, and every older one that is neither paid nor stopped.
An older one that was paid within those hours stays in the list, so that a reader can see that it was paid. It is in no count.
Any other older one that the Rosen list calls COMPLETED is there only when the payout check looked for its payout and found none. A row of the list that cannot be used,
for example one to a chain that this monitor does not know, is named in `left_out` with the reason.

The clock: the time of the block the deposit is in, read from the chain it was made on (readers/deposits.py). If that was not read, the time in the Rosen list
takes its place, `from_chain` is false and `source` says so. If the chain answered and shows no block for the deposit, or does not know it, the time in the
list is used as well, and `source` says that instead. A time already read is used again once it is LATE_AFTER_H hours old: a block can be replaced
before that.

Paid: checks/payouts.py matched a confirmed payout by its id (its rules txid and call-data). A payout it matched by recipient and amount only, or one that is not
confirmed, leaves the transfer unpaid: `maybe_paid` is then true, and `note` says which of the two was seen. It is also true when Rosen's list names a payment or marks the
transfer COMPLETED and the payout file has no confirmed payout with its id: the list can be read after the payouts. The hot wallet of such a transfer is not judged. The wait ends when the payouts were read, not when the run ended. The states:
  processed   paid. `hours` is what it took
  stopped     the Rosen list gives it a status such as Invalid or Seized, and no payout was found
  not_read    whether it was paid is not known: the history of the hot wallet on the receiving chain was not read, or does not go back far enough
  slow        not paid, LATE_AFTER_H hours or more after the deposit
  active      not paid, and less than that

The counts: for each chain one set for the transfers sent from it (`from`) and one for those to be received on it (`to`). So a transfer counts once in each of two chains.
A stopped one is in no set. `processed_late` are those of the processed ones that took more than LATE_AFTER_H hours from the deposit to the payout.

The trigger: `triggers_read` is false when the run has no trigger table to look in, or when the last block of the table is more than OLD_BLOCK seconds older than the read
of the payouts, or not known: the table can be one that this run could not bring up to date. A transfer without a trigger then says nothing.

The reports, `reports` of a transfer without a trigger, null for one with a trigger: each watcher that sees a deposit puts a commitment box on Ergo, and when enough did, one
of them spends these boxes into the trigger.
  count     how many different watchers have a commitment for this event in the same trigger table that nothing has spent. 0 when the table has no row for the event or none of its reports was made by the last block of the table, but only
            when `triggers_read` is true. Null when it was not read: no table, one that ended too long ago, or a row that cannot be used. Null also when a watcher took its
            report back and the row does not show another one of it that stands, made by the last block of the table, and always when a report that was taken back is no longer
            in the row (`returned`): how many reported it is then not told by those that stand.
            Commitments in blocks above the last block of the table are in the table too, from the explorer's lists. They are not counted.
  needed    `must_agree` of the chain the transfer was sent from, out of the watcher figures of this run (checks/watchers.py). It changes as watchers come and go. Null when that
            chain was not read, or when the figures were read more than OLD_BLOCK seconds before or after the payouts
  at        the time of the last block of the trigger table: `count` is as of then. Null when `count` is null

The hot wallet of a slow transfer: the lock wallet on the receiving chain, as the reserve check read it in the same run. It needs what is due to this transfer and
to every older one that is active or slow, in the same token on the same chain (`older_unpaid`). It also needs coin of the chain, for the chain fee and for what goes
out with the payouts (`fee.with_payouts`): a payout of a token carries some of the chain's own coin to the recipient (payouts.MINIMUM), so that much for this
transfer and for each older unpaid one in any token, and also what is due to older unpaid transfers in the coin itself. `fee.older_unpaid` names the older ones
whose coin is counted. A payout of a token on Ethereum or Binance carries none. `finding` is
  enough          it holds the token, and coin for the fee and for what goes out with the payouts
  not enough      it lacks one of them
  fee not known   it holds the token, and the payout file has no payout on that chain, so nobody knows what a fee is. The coin is then not judged
  not read        the wallet or an amount due was not read. The reserve check gives no figure for an asset that it could not read whole.
                  `wallet_was_read` is false only when it was the wallet itself
The fee, `fee.needs`, is the highest chain fee in the payout file for a transaction of the bridge on that chain. Where the coin itself is paid out the fee comes on
top of what is due, and `with_payouts` is null: `token.needs` has it already, with the coin that goes out with older unpaid payouts of tokens. An older transfer that may already be paid, because a payout by recipient and amount
or one that is not confirmed was seen, is left out of what the wallet needs, and `note` names it.
The payouts are read first and the wallets later, so a payout made in between is missing in the wallet and not yet seen: both times are in the finding, and a wallet that has too little says so in `note`.

Due is the amount less both fees, in units of the receiving chain (payouts.Due), with the coin that goes with a payout of the chain's own coin. raw is the integer
as text, because it can be larger than a page can hold as a number.

The reasons in the block are read on a public page: short words, no class name and no path. The step prints the errors in full, for the log of the run.
"""
import argparse
import collections
import json
import pathlib
import re
import sys
import time

from checks import events as event_list
from checks import flows, payouts, reserves, status
from checks.reserves import stamp
from checks.triggers import OLD_BLOCK, no_path, seconds, when
from readers import ReaderError, SourceError, _http, deposits, ergo_scan
from readers._http import need

ROOT = pathlib.Path(__file__).resolve().parent.parent
CACHE = ROOT / ".cache/late/deposit-times.json"
LATE_AFTER_H = 3
WINDOW_H = 72
MARGIN_H = 6            # the Rosen list has times of its own: so much further back the deposits are read
READ_FOR = 90           # seconds after which no further deposit is asked for
TRIES, TIMEOUT = 2, 15  # of one request. Less than usual: a time that was not read has another in its place
TOTAL_LIMIT = 20        # seconds for one whole exchange, less than usual for the same reason: the whole step has a few minutes
AHEAD = 7200            # seconds a block may be ahead of the clock. Bitcoin allows two hours
BY_ID = ("txid", "call-data")
OPEN = ("active", "slow")
LISTED = "deposit time from Rosen's list, chain not read"
LISTED_NO_BLOCK = "deposit time from Rosen's list, the chain shows no block for it"
NO_BLOCK = "the chain has it in no block"       # the error of a deposit whose chain did answer
UNCONFIRMED = "a payout of it was seen that is not confirmed yet"
WEAK = "a payment that may be this one was seen: recipient and amount fit, no id ties them"
WALLET_NOT_READ = "the hot wallet was not read in this run"
MAY_HAVE_LEFT = "a payment of this transfer may already have left the wallet, so it is not judged"
# from the name of a Python class to the end of what one source said. The readers put it after the name of the source, or in brackets
CLASS_NAME = re.compile(r"(?:unexpected shape )?\(?\b(?:\w+(?:Error|Exception)\b|gaierror\b|herror\b|Traceback\b|(?<=: )[A-Z][a-z]+(?:[A-Z][a-z]*)+(?=:|;|$)).*?(?=; |$)")
# why a source is out of its turn, up to the end of what is said of it (readers/_http.py). It can name classes, in brackets
OUT_OF_TURN = re.compile(r"\b(not asked again(?: in this step)?|set aside): .*?(?=; |$)")
SHOW = 12               # transfers in the summary that are not slow
now = time.time
clock = time.monotonic


# ---------------------------------------------------------------- the step: the times of the deposits

def paid_by_id(doc):
    """({event number: its row}, {event number: why a payment of it does not count}) of a payout file."""
    sure, seen = {}, {}
    for c in doc["chains"].values():
        for r in c["rows"]:
            if r.get("class") == "matched" and r["event"]:
                if r["time"] == "unconfirmed":
                    seen[str(r["event"]["id"])] = UNCONFIRMED
                elif r["rule"] not in BY_ID:
                    seen[str(r["event"]["id"])] = WEAK
                else:
                    sure[str(r["event"]["id"])] = r
    return sure, seen


def looked_for(doc, chain):
    """Whether the payout check read the hot wallet of a chain and could look for payouts there."""
    c = doc["chains"].get(chain)
    return bool(c and c["covered"] and c.get("payouts_checked"))


def candidates(events, doc, at):
    """The rows of the Rosen list that can be in the block. doc: a payout file, or None."""
    sure = paid_by_id(doc)[0] if doc else {}

    def wanted(e):
        n = str(e.get("id"))
        if e["timestamp"] >= at - (WINDOW_H + MARGIN_H) * 3600:
            return True
        if n in sure:       # paid: it stays for a while, so that a reader can see that
            return seconds(sure[n]["time"]) >= at - WINDOW_H * 3600
        if event_list.own_status(e):
            return False
        return not event_list.finished(e) or bool(doc) and e["timestamp"] >= seconds(doc["since"]) and looked_for(doc, e["toChain"])
    return [e for e in events if wanted(e)]


def key_of(e):
    return f"{e['fromChain']} {e['sourceTxId']}"


def usable(x, at):
    return isinstance(x, dict) and type(x.get("time")) is int and 0 < x["time"] <= at + AHEAD and isinstance(x.get("source"), str)


def read_times(events, known, ergo, log=None):
    """{"chain txid": {"time", "source"} or {"error": why}}. known: the times of earlier runs. Those not finished come first, then the newest.
    A source that gave no answer is not asked again for another deposit of its chain. One that refused a request (HTTP 4xx) did answer.
    log: a dict that gets the errors in full, under the same keys."""
    out, at, end, silent = {}, now(), clock() + READ_FOR, set()
    for e in sorted(events, key=lambda e: (event_list.finished(e), -e["timestamp"])):
        key, chain = key_of(e), e["fromChain"]
        if key in out:
            continue
        if usable(known.get(key), at) and at - known[key]["time"] >= LATE_AFTER_H * 3600:
            out[key] = known[key]
        elif chain in silent:
            out[key] = {"error": "not asked, the source gave no answer earlier in this run"}
        elif clock() > end:
            out[key] = {"error": "not asked, the time for these reads was used up"}
        else:
            try:
                got = deposits.block_time(chain, e["sourceTxId"], ergo)
                need(got is None or usable(got, at), "the time of its block is no time that can be")
                out[key] = got or {"error": NO_BLOCK}
            except Exception as x:      # whatever went wrong, the time was not read
                if isinstance(x, SourceError) and not re.search(r": HTTP 4(?!29)", str(x)):
                    silent.add(chain)
                out[key] = {"error": said(x)}
                if log is not None:
                    log[key] = in_full(x)
    return out


def in_full(e):
    """An error for the log of the step."""
    return event_list.one_line(_http.mask(no_path(f"{type(e).__name__}: {e}")))[:200]


def said(e):
    """The same for the block: what a reader said, without the name of a class. Of any other error only that there was one."""
    if not isinstance(e, ReaderError):
        return "an unexpected error"
    text = OUT_OF_TURN.sub(r"\1", event_list.one_line(_http.mask(no_path(e))))
    return CLASS_NAME.sub("no usable answer", text)[:200] or "no reason given"


def newest_payouts():
    """The payout file of this run, or None. It only helps to choose: the block is made from the one that checks.run has."""
    try:
        return json.loads(max((ROOT / "state").glob("payout-replay-*.json")).read_text())
    except (OSError, ValueError):
        return None


def cached():
    try:
        known = json.loads(CACHE.read_text())
        return known if isinstance(known, dict) else {}
    except (OSError, ValueError):
        return {}


def source_of(node):
    if not node:
        return ergo_scan.Explorer()
    return ergo_scan.Node(flows.node_address(node))


def main(argv=None):
    ap = argparse.ArgumentParser(prog="python3 -m checks.late", description="When the deposits of recent transfers were put in a block.")
    ap.add_argument("--save", metavar="FILE", required=True, help="where to write what the list is made of")
    ap.add_argument("--node", metavar="URL", help="read Ergo from this machine's indexed node instead of the public explorer")
    args = ap.parse_args(argv)
    _http.TRIES, _http.TIMEOUT, _http.TOTAL_LIMIT = TRIES, TIMEOUT, TOTAL_LIMIT         # this program only
    need(event_list.CACHE.exists(), "no event list in .cache/events")
    window, start = event_list.read_window(), now()
    events = candidates(event_list.load_events(max_age_s=10 ** 10), newest_payouts(), start)
    known, log = cached(), {}
    times = read_times(events, known, source_of(args.node), log)
    reserves.write_json(pathlib.Path(args.save), {"read_from": stamp(start), "read_to": stamp(now()), "events_read": window, "events": events, "deposits": times})
    try:
        reserves.write_json(CACHE, {k: x for k, x in times.items() if "time" in x})
    except OSError as e:
        print(f"the times were not kept for the next run: {in_full(e)}")
    lost = {k: x["error"] for k, x in times.items() if "error" in x}
    print(f"{len(events)} transfers, the deposit time of {len(times) - len(lost)} of {len(times)} read from the chain, {sum(known.get(k) == x for k, x in times.items())} of them in an earlier run")
    print("\n".join(f"  not read: {event_list.one_line(k)[:100]}: {log.get(k, why)}" for k, why in lost.items()))
    return 0


# ---------------------------------------------------------------- the block

def not_read(why):
    return {"read_error": event_list.one_line(no_path(why))[:300] or "no reason given", "late_after_hours": LATE_AFTER_H, "window_hours": WINDOW_H, "payouts_read": None, "wallets_read": None,
            "list_read": None, "triggers_read": None, "sources": None, "counts": None, "transfers": None, "left_out": None}


def figure(raw, decimals):
    text = reserves.text(raw, decimals)
    return {"text": text, "short": status.short_text({"text": text}), "raw": str(raw), "decimals": decimals}


def one_hour_part(s):
    """Hours with one decimal, cut and not rounded: 2.99 hours must not read as 3."""
    return f"{s // 3600}.{s % 3600 // 360}"


def highest_fee(doc, chain):
    """The highest chain fee of the bridge's transactions on a chain in the payout file, in its smallest unit. None without a payout there."""
    rows = (doc["chains"].get(chain) or {}).get("rows", ())
    if not any(r["class"] == "matched" and r["time"] != "unconfirmed" and r.get("miner_fee") is not None for r in rows):
        return None
    return max(int(r["miner_fee"]) for r in rows if r.get("miner_fee") is not None)


def held_in_hot(custody, due, book):
    """The amount of the token of `due` in the hot wallet of its chain, as the reserve check wrote it, or None when it was not read."""
    entry = next(t for (c, _), t in book.sets.items() if c == due.chain and (
        t[c]["type"] == "native" if due.token is None else payouts.norm(t[c]["tokenId"]) == due.token))
    home = next(c for c, x in entry.items() if x["residency"] == "native")
    a = next((a for c in custody["chains"].values() for a in c["native_assets"] if a["home_chain"] == home and payouts.norm(a["token_id"]) == payouts.norm(entry[home]["tokenId"])), None)
    if a is None or a["status"] == reserves.NOT_READ:
        return None
    if home == due.chain:
        x = next((w for w in a["custody"]["by_wallet"] if w["role"] == "lock"), None)
    else:
        x = a["circulating"]["by_chain"][due.chain].get("hot_wallet")       # a run saved before the reserve check wrote it has none
    return x if x and x["decimals"] == due.decimals else None


def hot_wallet(row, rows, dues, doc, custody, book):
    """The finding for a slow transfer. rows: all transfers of the block, dues: {event: payouts.Due or why it is not known}."""
    chain, due, me = row["to"], dues[row["event"]], (row["deposit"]["time"], row["event"])
    c = ((custody or {}).get("chains") or {}).get(chain) or {}
    coin = next(iter((c.get("wallets") or {}).get("lock", ())), None)
    out = {"finding": "not read", "address": coin and coin["address"], "token": None, "fee": None, "older_unpaid": [], "wallet_read": c.get("read_window"), "wallet_was_read": True,
           "payouts_read": stamp(seconds(doc["run"])), "source": f"chain read, {reserves.CHAIN_SOURCE.get(chain)}", "note": None}
    nothing = lambda why: out | {"finding": "not read", "note": why}
    if not c or c.get("read_error") or not coin or not coin["native_coin"]:
        return nothing(WALLET_NOT_READ) | {"wallet_was_read": False}
    if row["maybe_paid"]:
        return nothing(MAY_HAVE_LEFT)
    if isinstance(due, str):
        return nothing(due)
    older = [r for r in rows if r["to"] == chain and r["state"] in OPEN and (r["deposit"]["time"], r["event"]) < me]
    coin_of = lambda n: 0 if isinstance(dues[n], str) else max(0, dues[n].main) if dues[n].token is None else dues[n].minimum     # what a payout takes of the coin
    maybe = [r["event"] for r in older if r["maybe_paid"] and (isinstance(dues[r["event"]], str) or dues[r["event"]].token == due.token or coin_of(r["event"]))]
    older = [r["event"] for r in older if not r["maybe_paid"]]
    unknown = [n for n in older if isinstance(dues[n], str)]
    if unknown:
        return nothing(f"what is due to older transfer {unknown[0]} on this chain is not known")
    same, in_coin = [n for n in older if dues[n].token == due.token], [n for n in older if coin_of(n)]
    held = held_in_hot(custody, due, book)
    if held is None:
        return nothing("the reserve check has no figure for this token in this run")
    out_with_older = sum(map(coin_of, in_coin))
    needs = max(0, due.main) + (out_with_older if due.token is None else sum(max(0, dues[n].main) for n in same))
    with_payouts = None if due.token is None else due.minimum + out_with_older
    enough = held["raw"] >= needs
    fee, dec = highest_fee(doc, chain), payouts.NATIVE_DECIMALS[chain]
    has_fee = None if fee is None else coin["native_coin"]["raw"] - (needs if due.token is None else with_payouts) >= fee
    out |= {"older_unpaid": same, "token": {"name": due.name, "holds": figure(held["raw"], due.decimals), "needs": figure(needs, due.decimals), "enough": enough},
            "fee": {"name": payouts.NATIVE[chain].upper(), "holds": figure(coin["native_coin"]["raw"], dec), "needs": None if fee is None else figure(fee, dec), "with_payouts": None if with_payouts is None else figure(with_payouts, dec), "enough": has_fee,
                    "on_top": due.token is None, "older_unpaid": in_coin, "source": f"the highest chain fee of the bridge on this chain since {doc['since']} UTC, by our own payout check" if fee is not None else
                    f"not known, our own payout check has no payout on this chain since {doc['since']} UTC"}}
    notes = [f"older transfer{'s' * (len(maybe) > 1)} {', '.join(map(str, maybe))} may already be paid and {'are' if len(maybe) > 1 else 'is'} left out of what it needs"] if maybe else []
    if not enough or has_fee is False:
        notes.append("the wallet was read after the payouts: a payout made between the two reads is missing in it and not yet seen")
    return out | {"finding": "not enough" if not enough or has_fee is False else "enough" if has_fee else "fee not known", "note": "; ".join(notes) or None}


def why_unknown(e, book):
    """Why the amount due to a transfer is not known (payouts.Unknown), in words for a reader."""
    for way, side in (("toChain", "receiving"), ("fromChain", "sending")):
        try:
            book.asset(e, e[way])
        except payouts.Unknown:
            return f"the token is not known on the {side} chain"
        except (TypeError, ValueError, KeyError, AttributeError):
            break
    return "its amount, its fees or its token cannot be used as Rosen's list has them"


def reported(scan, event):
    """How many watchers have a commitment for an event that nothing has spent, by the trigger table, in blocks up to its last block. None when it cannot be told: the caller knows if the table is too old.
    Only for an event without a trigger: a commitment that was merged into one, or spent with the reward, does not fit that, so the row is then not used. None also when a watcher
    took its report back. One that took a box back and has another that stands counts once, as long as the row still has both boxes: with the old one in `returned` it is None."""
    try:
        events = scan["table"]["events"]
        need(type(events) is dict, "no table of events")
        if event not in events:
            return 0
        e = events[event]
        need(not e["merged"] and not e["rewarded"] and type(e["boxes"]) is list, "not the row of an event without a trigger")
        need(all(type(who) is int and who >= 0 and type(height) is int and (spent is None or isinstance(spent, str)) for who, _, height, spent in e["boxes"]), "a box that cannot be read")
        top = scan["table"]["meta"]["scanned_to"]
        need(type(top) is int and e["boxes"] and not e["returned"], "no height of the last block, or a report that was taken back")
        boxes = [b for b in e["boxes"] if b[2] <= top]      # the lists of the explorer go further than the last block read, and the count is as of that block
        stand = {who for who, _, _, spent in boxes if spent is None}
        need(stand == {who for who, _, _, _ in boxes}, "a report that was taken back")
        return len(stand)
    except Exception:       # whatever is in the table, it must not cost the transfer
        return None


def reports(scan, event, end, watch, chain, read):
    """`reports` of a transfer without a trigger. end: the time of the last block of the trigger table, or None when the table is too old or there is none."""
    try:
        at = stamp(end) if end is not None and status.TIME.fullmatch(stamp(end)) else None      # stamp(None) is the time of now
    except Exception:       # as above
        at = None
    count = None if at is None else reported(scan, event)
    return {"count": count, "needed": needed(watch, chain, read), "at": None if count is None else at}


def needed(watch, chain, read):
    """How many watchers of a chain must report a transfer, or None when this run does not know. watch: state/watchers.json of the run, or None. read: when the payouts were read."""
    try:
        c = watch["chains"][chain]
        n = c["must_agree"] if c["read_error"] is None and abs(read - seconds(watch["read_to"])) <= OLD_BLOCK else None
        return n if type(n) is int and n > 0 else None
    except Exception:       # as above
        return None


def block(late, doc, scan, custody, watch=None):
    """late: the file of the step. doc: the payout file. scan: the inputs of the trigger check, or None. custody: the document of the reserve check, or None.
    watch: the document of the watchers, or None."""
    if doc is None:
        raise ValueError("the payout check gave no result")
    book, read, since = payouts.Book(), seconds(doc["run"]), seconds(doc["since"])
    (sure, seen), rows, dues, triggers, left_out, taken = paid_by_id(doc), [], {}, {}, [], set()
    text = lambda x: isinstance(x, str) and bool(x.strip())
    end = scan["table"].get("meta", {}).get("scanned_to_time") if scan else None      # unix seconds, as `read`
    triggers_read = end is not None and read - end <= OLD_BLOCK
    for t in sorted(scan["table"]["triggers"].values(), key=lambda t: (t["height"], t["box"]), reverse=True) if scan else ():
        triggers[t["event"]] = t        # the earliest one stays

    def add(e):
        need(e["fromChain"] in status.CHAINS and e["toChain"] in status.CHAINS, "from or to a chain that this monitor does not know")
        need(type(e.get("id")) is int, "its event number is no whole number")
        need(e["id"] not in taken, "the list has this event more than once")
        need(text(e["sourceTxId"]) and text(e["eventId"]), "no deposit transaction or no event id")
        need(e.get("triggerTxId") in (None, "") or text(e["triggerTxId"]), "the id of its trigger is no text")
        need(status.TIME.fullmatch(stamp(e["timestamp"])), "its time in the list is no time that can be")
        taken.add(e["id"])
        n, got, notes = str(e["id"]), late["deposits"].get(key_of(e)) or {"error": "not asked"}, []
        on_chain = "time" in got
        at = got["time"] if on_chain else int(e["timestamp"])
        recent, t, r, named = at >= read - WINDOW_H * 3600, triggers.get(e["eventId"]), sure.get(n), False
        no_block = got.get("error") == NO_BLOCK
        if no_block:
            notes.append("the chain shows no block for the deposit: it is in none, or the chain does not know the transaction")
        elif not on_chain:
            notes.append(f"the deposit was not read from its chain: {got['error']}")
        if r:
            state, spent = "processed", max(0, seconds(r["time"]) - at)
        elif event_list.own_status(e):
            state, spent = "stopped", None
            notes.append(event_list.status_text(e))
        elif not looked_for(doc, e["toChain"]):
            state, spent = "not_read", None
            notes.append("whether it was paid is not known, the hot wallet's history on the receiving chain was not read")
        elif at < since and e.get("paymentTxId"):
            state, spent = "not_read", None
            notes.append(f"whether it was paid is not known, the payouts were read back to {doc['since']} UTC only, and Rosen's list names a payment")
        else:
            spent = max(0, read - at)
            state = "slow" if spent >= LATE_AFTER_H * 3600 else "active"
            if e.get("paymentTxId") or event_list.finished(e):
                named = True        # the list can be read after the payouts, and then it knows of a payment that the payout file does not have yet
                notes.append(f"Rosen's list {'names a payment' if e.get('paymentTxId') else 'marks it COMPLETED'}, and our own check found no confirmed payout with its id")
            if at < since:
                notes.append(f"the payouts were read back to {doc['since']} UTC only, and Rosen's list names no payment")
        if not r and n in seen:
            notes.append(seen[n])
        if not recent and (state == "stopped" or r and seconds(r["time"]) < read - WINDOW_H * 3600 or state == "not_read" and event_list.finished(e)):
            return
        try:
            dues[e["id"]] = due = payouts.Due(e, book)
            _, name, decimals, scale = book.asset(e, e["fromChain"])
            token, amount, to_pay = {"from": name, "to": due.name}, figure(due.declared["event_amount"] * scale, decimals), figure(due.main, due.decimals)
        except payouts.Unknown:
            dues[e["id"]] = f"the amount due is not known: {why_unknown(e, book)}"
            token, amount, to_pay = {"from": None, "to": None}, None, None
            notes.append(dues[e["id"]])
        trigger = ({"tx": t["tx"], "time": None if t["time"] is None else stamp(t["time"]), "source": "our own table of Ergo"} if t else
                   {"tx": e["triggerTxId"], "time": None, "source": "Rosen's list, not in our own table"} if e.get("triggerTxId") else None)
        rows.append({"event": e["id"], "event_id": e["eventId"], "from": e["fromChain"], "to": e["toChain"], "token": token, "amount": amount, "due": to_pay,
                     "deposit": {"tx": e["sourceTxId"], "time": at, "from_chain": on_chain, "source": f"chain read, {got['source']}" if on_chain else LISTED_NO_BLOCK if no_block else LISTED, "listed": stamp(e["timestamp"])},
                     "trigger": trigger, "reports": None if trigger else reports(scan, e["eventId"], end if triggers_read else None, watch, e["fromChain"], read),
                     "payout": {"tx": r["txid"], "time": stamp(seconds(r["time"])), "rule": r["rule"], "source": "our own payout check"} if r else None,
                     "state": state, "seconds": spent, "hours": None if spent is None else one_hour_part(spent), "note": "; ".join(notes) or None, "hot_wallet": None, "recent": recent, "maybe_paid": not r and (n in seen or named)})
    for e in late["events"]:
        try:
            add(e)
        except (ReaderError, KeyError, TypeError, ValueError, AttributeError, OverflowError, OSError) as x:     # one bad row must not cost the others
            left_out.append({"event": e.get("id"), "why": said(x)})
    for row in rows:
        if row["state"] == "slow":
            row["hot_wallet"] = hot_wallet(row, rows, dues, doc, custody, book)
    counts = {c: {way: collections.Counter() for way in status.WAYS} for c in status.CHAINS}
    for row in rows:
        for way in status.WAYS:
            n = counts[row[way]][way]
            if row["recent"]:
                n[row["state"]] += 1
                n["processed_late"] += row["state"] == "processed" and row["seconds"] > LATE_AFTER_H * 3600
            elif row["state"] == "slow":
                n["slow_older"] += 1
    rows.sort(key=lambda r: (-r["deposit"]["time"], -r["event"]))
    for row in rows:
        row["deposit"]["time"] = stamp(row["deposit"]["time"])
        del row["recent"]
    b = (custody or {}).get("bridge") or {}
    return json.loads(json.dumps(not_read("") | {
        "read_error": None, "payouts_read": stamp(read), "wallets_read": [b["read_from"], b["read_to"]] if b.get("read_to") else None, "list_read": late["events_read"]["read_to"], "triggers_read": triggers_read,
        "sources": {"transfers and amounts": "Rosen's event list", "due": "the amount less both fees of the list, in units of the receiving chain",
                    "payouts": f"our own payout check, spends since {doc['since']} UTC", "hot wallets": "chain reads of the reserve check"},
        "counts": [{"chain": c, "payouts_checked": looked_for(doc, c)} | {way: {k: n[way][k] for k in status.TRANSFER_COUNTS} for way in status.WAYS} for c, n in counts.items()], "transfers": rows,
        "left_out": left_out}))


# ---------------------------------------------------------------- the summary

def wallet_words(w):
    if w["finding"] == "not read":
        return f"hot wallet: not read, {w['note']}"
    t, f = w["token"], w["fee"]
    older = f["older_unpaid"] if f["on_top"] else w["older_unpaid"]
    ids = f" with {len(older)} older unpaid" if older else ""
    fee, more = f["needs"]["short"] if f["needs"] else "an amount that is not known", f["with_payouts"]
    coin = f"{fee} on top for the chain fee" if f["on_top"] else f"{fee} for the chain fee" + (f" plus {more['short']} that goes out with the payouts" if int(more["raw"]) else "")
    return (f"hot wallet, read {w['wallet_read'][1]}: {w['finding']}. It holds {t['holds']['short']} {t['name']}, needs {t['needs']['short']}{ids}; it holds {f['holds']['short']} {f['name']}, needs {coin}"
            + (f"; {w['note']}" if w["note"] else ""))


def lines(b):
    if b["read_error"] is not None:
        return [f"Transfers and how long they wait: not read, {b['read_error']}"]
    n = {k: sum(c["to"][k] for c in b["counts"]) for k in status.TRANSFER_COUNTS} | {"stopped": sum(r["state"] == "stopped" for r in b["transfers"])}
    L = [f"Transfers of the last {b['window_hours']} hours: {n['processed']} processed ({n['processed_late']} took more than {b['late_after_hours']} hours), {n['active']} active, {n['slow']} slow, {n['stopped']} stopped, {n['not_read']} not read; "
         f"{n['slow_older']} older and still slow",
         f"  slow: not paid {b['late_after_hours']} hours after the deposit. No alarm. Payouts read {when(seconds(b['payouts_read']))} UTC"]

    def line(r):
        what = f"{r['amount']['short']} {r['token']['from']}" if r["amount"] else "amount not read"
        d = r["deposit"]
        return (f"    {r['state'].replace('_', ' ')}: event {r['event']}, {r['from']} to {r['to']}, {what}, deposit {when(seconds(d['time']))} UTC ({d['source']})"
                + (f", waited {r['hours']} hours" if r["hours"] else "") + (f"; {r['note']}" if r["note"] else ""))
    for c in b["counts"]:
        said = [f"{word} " + ", ".join(f"{c[way][k]} {k}" for k in ("active", "slow", "processed")) + (f" ({c[way]['processed_late']} slow)" if c[way]["processed_late"] else "")
                + "".join(f", {c[way][k]} {k.replace('_', ' ')}" for k in ("not_read", "slow_older") if c[way][k])
                for way, word in (("from", "sent from it"), ("to", "to be received on it")) if any(c[way].values())]
        L += [f"    {c['chain']}: {'; '.join(said)}"] if said else []
    slow, rest = ([r for r in b["transfers"] if r["state"] in states] for states in (("slow",), ("active", "not_read")))
    for r in slow:
        L += [line(r), f"      {wallet_words(r['hot_wallet'])}"]
    L += [line(r) for r in rest[:SHOW]]
    L += [f"    and {len(rest) - SHOW} more, all in status.json"] if len(rest) > SHOW else []
    return L + [f"    left out: event {'without a number' if x['event'] is None else x['event']}: {x['why']}" for x in b["left_out"]]


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (ReaderError, OSError, ValueError, KeyError, TypeError) as e:
        print(f"NOT READ: {in_full(e)}")
        sys.exit(1)
