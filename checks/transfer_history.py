"""The record of transfers, state/transfers.jsonl: one line for every transfer that the list of recent transfers has shown. It is kept for good and never trimmed.

    keep(path, block, at)           bring the file up to date from the list of a live run (checks/late.py) -> the lines for the summary. Never raises
    update(lines, block, at)        -> (the new lines, what changed). Reads and writes nothing
    union(before, now)              -> (the text to publish, how many lines were put back, in how many others something was taken from `before`).
                                    For tools/publish_live.py: the record cannot get shorter there
    faults(line)                    what is wrong with the shape of a line

checks/run.py calls keep() at the end of a live run, when all other files are written. A replay does not touch the record and writes none. What goes wrong here is one
line in the summary and nothing else: no alarm, no other exit code, nothing on the page.

A line is one JSON object. The lines are in the order of the event number, so a change is a small diff. It has
  the row of the list as it is (ROW), without its `hot_wallet` and its `reports`: both are of the moment of a reading
  first_seen, last_seen   the time of the reading that the line was first made from, and of the one its row is from. This is `generated` of status.json
  was_slow                true once a reading had it slow, or it is paid and took more than the limit of the list (`late_after_hours`)
  slow                    null, or {"first": {"at", "hot_wallet"}, "last": {"at", "hot_wallet"}, "findings": [[at, finding], ...]}: the whole finding about the hot wallet
                          of the first reading that had it slow and of the latest one, and the findings in order, one entry each time it is another than before
A transfer is its event id with its event number. Two numbers with one id are two lines: else one would take the place of the other.

The rules:
  a list that was not read changes nothing
  the state `processed` is final. If a later reading shows another state or another payout transaction, the line stays and the summary names it. That a later reading
  could not tell whether it was paid (`not_read`) is no contradiction, and nothing is said
  the figures of a paid transfer are not final. A later reading with the same payout transaction replaces them if it is at least as good (worse): so a deposit time read
  from the chain takes the place of the one from Rosen's list. `was_slow` is then judged anew, but stays true when a reading had the transfer slow. A reading that is
  not as good changes nothing, and nothing is said. The line is written again only when more than `last_seen` would change
  a row with the state `not_read` makes a line for a new transfer, and never takes the place of a known state
  a transfer that is no longer in the list keeps its line as it is
  a line that cannot be used (faults, or bytes that are not UTF-8) stays byte for byte after the line it stood after, and the summary says how many there are. So does
  a second line of one transfer
  a file that is not there counts as empty. One that cannot be read at all is left alone
A field that is added to a line later must not be demanded by faults(): the lines from before do not have it, and would then all count as not usable.
"""
import collections
import json
import os

from checks import status
from checks.reserves import plural

NAME = "transfers.jsonl"
SHOWN = f"state/{NAME}"
HEAD = "Transfer history: "
ROW = ("event", "event_id", "from", "to", "token", "amount", "due", "deposit", "trigger", "payout", "state", "seconds", "hours", "note", "maybe_paid")
OWN = ("first_seen", "last_seen", "was_slow", "slow")
SHOW = 12       # event numbers in one line of the summary


# ---------------------------------------------------------------- a line

def faults(line):
    """What is wrong with the shape of a line, as a list. line: the object that is in it. More fields than these do no harm."""
    if not isinstance(line, dict):
        return ["no object"]
    if lacks := [k for k in (*ROW, *OWN) if k not in line]:
        return [f"without {', '.join(lacks)}"]
    said, whole = lambda x: isinstance(x, str) and bool(x.strip()), lambda x: type(x) is int and x >= 0
    is_time = lambda x: isinstance(x, str) and status.TIME.fullmatch(x) is not None
    has = lambda x, **kinds: isinstance(x, dict) and all(fits(x.get(k)) for k, fits in kinds.items())
    or_none = lambda fits: lambda x: x is None or fits(x)
    figure, tx = lambda x: has(x, raw=said, text=said, decimals=whole), lambda x: has(x, tx=said, time=or_none(is_time))
    reading = lambda x: has(x, at=is_time, hot_wallet=lambda w: has(w, finding=said))
    finding = lambda x: isinstance(x, list) and len(x) == 2 and is_time(x[0]) and said(x[1])
    slow = lambda x: has(x, first=reading, last=reading, findings=lambda f: isinstance(f, list) and bool(f) and all(map(finding, f)))
    fits = {"event": lambda x: type(x) is int, "event_id": said, "from": said, "to": said, "token": lambda x: has(x, **dict.fromkeys(("from", "to"), or_none(lambda name: isinstance(name, str)))), "amount": or_none(figure),
            "due": or_none(figure), "deposit": lambda x: has(x, tx=said, time=is_time), "trigger": or_none(tx), "payout": or_none(tx), "state": lambda x: isinstance(x, str) and x in status.TRANSFER_STATES,
            "seconds": or_none(whole), "hours": or_none(said), "note": or_none(said), "maybe_paid": lambda x: type(x) is bool, "first_seen": is_time, "last_seen": is_time,
            "was_slow": lambda x: type(x) is bool, "slow": or_none(slow)}
    bad = [f"{k} is not what it should be" for k, test in fits.items() if not test(line[k])]
    if not bad and (line["state"] == "processed") != (line["payout"] is not None):
        bad.append("its state and its payout do not fit")
    if not bad and (line["slow"] or line["state"] == "slow") and not (line["slow"] and line["was_slow"]):
        bad.append("it was slow and does not say so")
    return bad


def read(text):
    """The object in a line, or None when the line cannot be used."""
    try:
        text.encode("utf-8")        # fails when split() found bytes in it that are not UTF-8
        doc = json.loads(text)
        return None if faults(doc) else doc
    except (ValueError, RecursionError):
        return None


def key_of(x):
    return x["event_id"], x["event"]


Line = collections.namedtuple("Line", "place key doc text")      # place: the event number it is sorted by. key and doc are None when it cannot be used


def taken_apart(lines):
    out, seen, place = [], set(), -1
    for text in lines:
        doc = read(text)
        if doc and key_of(doc) not in seen:
            place = doc["event"]
            seen.add(key_of(doc))
            out.append(Line(place, key_of(doc), doc, text))
        else:       # it goes where the line before it goes
            out.append(Line(place, None, None, text))
    return out


def in_order(parts):
    return [x.text for x in sorted(parts, key=lambda x: x.place)]


def split(raw):
    """The lines of a file. Only a line feed ends a line: other signs that Python takes for an end can be inside one. Bytes that are not UTF-8 are
    kept as signs that joined() turns back into the same bytes."""
    lines = raw.decode("utf-8", "surrogateescape").split("\n")
    return lines if lines[-1] else lines[:-1]


def joined(lines):
    return "".join(f"{x}\n" for x in lines).encode("utf-8", "surrogateescape")


def as_text(doc):
    return json.dumps(doc, separators=(",", ":"))


# ---------------------------------------------------------------- the rules

def made(old, row, at, limit_h):
    """The line of a transfer from a row of the list. old: the line so far, or None. If that is paid, the row is of the same payout."""
    slow, was = old and old["slow"], bool(old and old["was_slow"])
    if row["state"] == "slow":
        now, before = {"at": at, "hot_wallet": row["hot_wallet"]}, slow["findings"] if slow else []
        found = row["hot_wallet"]["finding"]
        slow = {"first": slow["first"] if slow else now, "last": now, "findings": before if before and before[-1][1] == found else [*before, [at, found]]}
    if old and old["state"] == "processed":
        was = slow is not None      # what its old figures said does not count any more
    was = was or row["state"] == "slow" or row["state"] == "processed" and row["seconds"] > limit_h * 3600
    return (old or {}) | {k: row[k] for k in ROW} | {"first_seen": old["first_seen"] if old else at, "last_seen": at, "was_slow": was, "slow": slow}


def worse(row, old):
    """Whether a row lacks something that the line has: the time of the deposit from its chain, an amount, the trigger or the time of the trigger."""
    lost = lambda had, has: had is not None and has is None
    return (bool(old["deposit"].get("from_chain") and not row["deposit"]["from_chain"]) or any(lost(old[k], row[k]) for k in ("amount", "due", "trigger"))
            or bool(old["trigger"]) and lost(old["trigger"].get("time"), row["trigger"].get("time")))


def update(lines, block, at):
    """lines: those of the file. block: `recent_transfers`. at: the time of the reading, as text. -> (the new lines, {"kept": the transfers that have a line, "new", "updated",
    "unusable": how many, "against": the events of paid transfers that the block shows in another state or with another payout,
    "refused": those whose new line would not have the right shape})"""
    parts, out = taken_apart(lines), {"new": 0, "updated": 0, "against": [], "refused": []}
    where = {x.key: n for n, x in enumerate(parts) if x.key}
    for row in block["transfers"] if block["read_error"] is None else ():
        n = where.get(key_of(row))
        old = None if n is None else parts[n].doc
        paid = bool(old) and old["state"] == "processed"
        if paid and row["state"] != "not_read" and (row["state"] != "processed" or row["payout"]["tx"] != old["payout"]["tx"]):
            out["against"].append(row["event"])
            continue
        if paid and (row["state"] == "not_read" or worse(row, old)):
            continue
        if old and row["state"] == "not_read" and old["state"] != "not_read":
            continue
        doc = made(old, row, at, block["late_after_hours"])
        if paid and doc | {"last_seen": old["last_seen"]} == old:
            continue
        if faults(doc):     # the next run could not use it, and would add it again
            out["refused"].append(row["event"])
            continue
        line = Line(row["event"], key_of(row), doc, as_text(doc))
        if old is None:
            where[line.key] = len(parts)
            parts.append(line)
            out["new"] += 1
        elif line.text != parts[n].text:
            parts[n] = line
            out["updated"] += 1
    return in_order(parts), out | {"kept": len(where), "unusable": sum(x.key is None for x in parts)}


def better(before, now):
    """Which of two lines of one transfer is published. One that is paid wins over one that is not, and takes over how the older one began: a transfer that is paid now
    may have been slow before. Else the one with the older `first_seen` wins, and `now` when they are the same."""
    paid = [x for x in (before, now) if x.doc["state"] == "processed"]
    if len(paid) != 1:
        return now if now.doc["first_seen"] <= before.doc["first_seen"] else before
    won, lost = paid[0], now if paid[0] is before else before
    if lost.doc["first_seen"] > won.doc["first_seen"]:
        return won
    slow, older = won.doc["slow"], lost.doc["slow"]
    if older:
        slow = (slow or older) | {"first": older["first"]}
    doc = won.doc | {"first_seen": lost.doc["first_seen"], "was_slow": won.doc["was_slow"] or lost.doc["was_slow"], "slow": slow}
    return won if doc == won.doc else won._replace(doc=doc, text=as_text(doc))


def union(before, now):
    """before: the file as it was published last, now: the one that a run left, both as bytes. -> (the bytes to publish, how many lines of `before` were put back,
    in how many lines that both have something was taken from `before`). Put back is each line that `now` lacks, also one that cannot be used. For a transfer that both
    have see better()."""
    ours, back, taken = taken_apart(split(now)), [], 0
    where, others = {x.key: n for n, x in enumerate(ours) if x.key}, collections.Counter(x.text for x in ours if not x.key)
    for x in taken_apart(split(before)):
        if x.key in where:
            n = where[x.key]
            line = better(x, ours[n])
            taken += line.text != ours[n].text
            ours[n] = line
        elif not x.key and others[x.text]:
            others[x.text] -= 1
        else:
            back.append(x)
    return (joined(in_order(ours + back)), len(back), taken) if back or taken else (now, 0, 0)


# ---------------------------------------------------------------- the file

def write(path, lines):
    """Whole or not at all."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f"{path.name}.{os.getpid()}.tmp")
    try:
        with open(tmp, "wb") as f:
            f.write(joined(lines))
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)


def told(n, was_read):
    """The lines for the summary. n: what update() says."""
    events = lambda found: ", ".join(map(str, found[:SHOW])) + (f" and {len(found) - SHOW} more" if len(found) > SHOW else "")
    out = [f"{HEAD}{n['kept']} kept in {SHOWN}, " + (f"{n['new']} new, {n['updated']} updated" if was_read else "unchanged, because the list was not read")]
    if n["unusable"]:
        out.append(f"  {plural(n['unusable'], 'line')} of the file cannot be used and {'stays as it is' if n['unusable'] == 1 else 'stay as they are'}")
    if n["against"]:
        out.append(f"  kept as paid, although this reading shows it otherwise: event {events(n['against'])}")
    if n["refused"]:
        out.append(f"  not kept, because the line would not have the right shape: event {events(n['refused'])}")
    return out


def keep(path, block, at):
    """The end of a live run. -> the lines for the summary, which is public: they have no words of an error."""
    try:
        try:
            lines = split(path.read_bytes())
        except FileNotFoundError:
            lines = []
    except Exception:
        return [f"{HEAD}{SHOWN} cannot be read. It was left as it is, and nothing of this run was added"]
    try:
        new, n = update(lines, block, at)
        out = told(n, block["read_error"] is None)
        if new != lines:
            write(path, new)
        return out
    except OSError:
        return [f"{HEAD}{SHOWN} could not be written. Nothing of this run was added"]
    except Exception:       # whatever it was, the run goes on
        return [f"{HEAD}nothing of this run was added to {SHOWN}, because of an unexpected error"]
