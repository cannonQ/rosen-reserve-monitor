"""The history behind the dashboard page: one compact file, dashboard/history.json, that every run adds to.

    python3 -B -m checks.history                  the backfill: adds what this folder already holds to dashboard/history.json. No request
    python3 -B -m checks.history --out DIR        the same into DIR/history.json, for a look. An empty DIR starts a new
                                                  history, from the runs still in state/.
    update(path, custody, table, alarms, at, watchers)  what the run command calls after its checks (see there)

The file has five blocks. Each says where it comes from and up to when it was read (`read_to`). A block that was never read is null.
If a run could not read the source of a block, the block stays as it was and `missed` holds the time of that run.

reserves   per coin: held (lock and cold wallets on its home chain), owed (circulating on the other chains plus pending), the difference
           and the state, as checks/reserves.py gave them. Copied, not worked out again.
traffic    per UTC day, route and coin: transfers, amount, fees charged and dollar values. From our own table of trigger boxes on Ergo
           (state/ergo-scan/), not from the bridge's API. One transfer is one trigger that a reward transaction has spent. It stands on the
           day of its trigger. The dollar value is at the price of that day (checks/flows.py: price, decimals, rounding and the rule that fees
           above the amount are left out are used from there). No price is null, never zero.
speed      per UTC day: the seconds from trigger to reward transaction of every transfer closed that day, how many were open at the end of
           each day, and the episodes of "the bridge has gone quiet" by the rule of checks/triggers.py. A reward transaction is on Ergo: for a
           transfer to another chain the payout there comes before it.
watchers   per chain: how many watchers are registered, how many must agree, and the RSN (collateral and permits) and ERG they have locked, as
           checks/watchers.py read them. It starts with the first run that has it; a file from before it gets it with the next run. Null in all
           four: that run could not read the chain. Thinned as the reserves: a row stands only where something changed and holds until the next
           one, and of a day that left the window the last reading stays. The page does not draw it yet.
alarms     the log of the run command's memory: when each alarm was first seen, cleared and reviewed. No text of an alarm and no reason of
           a review is copied. It starts with the first run that has a memory.

Thinning of the reserves. Every run of the newest UTC day in the file and of the KEEP_DAYS days before it is kept, so always the last 48 hours
and at most 72. When a day leaves that window its runs become one row for each coin: the last reading of the day, the lowest difference of the day
with its time, and the worst state of the day. Day rows are kept for good. A day is closed once: a run that comes later for a closed day is not
added. The backfill names it, and `update` raises. A file that holds a run of the future is not added to: one wrong clock would close days that
are not over. In both lists a row stands only where something changed: it holds until the next row of that coin. So a coin that does not
move costs nothing, and the file grows with what happens on the bridge and not with the number of runs.
traffic and speed are worked out again from the whole table each time, so nothing can be counted twice. They grow with the transfers.
The alarm log keeps every open alarm and the CLEARED_KEPT cleared ones that cleared last, more if several cleared at the time of the last of them; `log_from` says from when it is whole.

States are the verdict words of checks/reserves.py. null means the reading has no state that can be compared: a kept file shows
that its run was made before the rules of today for dust and for "short, explained" (`judged_today`). Its amounts are used. "not_read" has no amounts.
A coin with unpaid deposits above dust keeps the state its run gave it. Run files made before the rule for such deposits changed on 2026-12-27
judged them more strictly ("short").
A coin with a fall that was not checked, because it may be a payout in flight, is "not_read" too: its difference may be too low.
`read_to` of the reserves is the last run that read at least one coin. If a later run read none, `missed` holds its time.

The file is written whole, under another name, and then renamed. The same run twice gives the same bytes. A file that cannot be read as a
history is never replaced: `update` raises, and the page shows its history as not read. Move it away and run the backfill.
"""
import argparse
import bisect
import collections
import datetime
import json
import os
import pathlib
import re
import sys
import time
from decimal import Decimal
from fractions import Fraction

from checks import flows, reserves, status, triggers
from checks.reserves import NOT_READ, SHORT, SHORT_EXPLAINED, VERDICTS, WORST_FIRST, seconds, stamp

ROOT = pathlib.Path(__file__).resolve().parent.parent
STATE = ROOT / "state"
FILE = ROOT / "dashboard/history.json"
SCHEMA = 1
KEEP_DAYS = 2           # whole UTC days before the newest one whose runs are all kept
CLEARED_KEPT = 500      # cleared alarms in the log
AHEAD = 300             # seconds a run may be ahead of this machine's clock
UNREAD = ("not_read", None, None, None)
AMOUNT = re.compile(r"-?[0-9]+(\.[0-9]+)?")
now = time.time


# ---------------------------------------------------------------- small things

def plain(raw, decimals):
    """An integer amount as an exact decimal text, without separators and without zeros at the end."""
    sign, digits = "-" if raw < 0 else "", str(abs(raw)).rjust(decimals + 1, "0")
    whole, part = digits[:len(digits) - decimals], digits[len(digits) - decimals:].rstrip("0")
    return sign + whole + ("." + part if part else "")


def days_from(first, last):
    """Every UTC day from first to last."""
    a, z = (datetime.date.fromisoformat(d).toordinal() for d in (first, last))
    return [datetime.date.fromordinal(n).isoformat() for n in range(a, z + 1)]


def before(day, n):
    return (datetime.date.fromisoformat(day) - datetime.timedelta(days=n)).isoformat()


# ---------------------------------------------------------------- reserves

def older_rule(a):
    """Does the file itself show that an older rule gave this coin its state? Either it knows no dust, or it calls a coin short that is short
    by dust only, or it calls a coin short whose cause the baseline in the same file has as established, where today's rule says "short,
    explained". As in reserves.settle, an unexplained rise is taken off the balance first.
    A coin with unpaid deposits above dust keeps the state its run gave it: run files made before the rule for such deposits changed on 2026-12-27
    judged them more strictly ("short"), and that is not looked for here."""
    if "within_dust" not in a:
        return True
    if a["status"] not in (SHORT, SHORT_EXPLAINED):
        return False
    dust, b, costs = a["dust"]["raw"], a["baseline"], a.get("running_costs") or {}
    raw = lambda x: x["raw"] if x else 0
    balance = a["balance"]["raw"] - raw(a["unexplained_rise"])
    if balance >= -dust:
        return True
    if a["status"] == SHORT_EXPLAINED or not b["balance"] or raw(a["taken_in_not_paid_out"]["amount"]) > dust or raw(costs.get("above_the_mark")) > dust:
        return False
    return reserves.explained({"D": a["decimals"], "status_balance": balance, "fall_allowed": raw(costs.get("used"))},
                              {"balance": b["balance"]["raw"], "decimals": b["balance"]["decimals"], "cause_established": b["cause_established"]}, dust)


def judged_today(assets):
    """True when nothing in a kept file shows that its states follow an older rule than the one of today."""
    return not any(older_rule(a) for a in assets if a["status"] != NOT_READ)


def reading(a, judged=True):
    """(state, held, owed, difference) of one coin of the reserve check. A balance that may have a payout in flight counted twice is not read."""
    if a["status"] == NOT_READ or a.get("fall_not_checked"):
        return UNREAD
    D, held, pending, balance = a["decimals"], a["custody"]["ours"], a["pending"]["amount"], a["balance"]
    out = a["circulating"]["ours"]
    if {x["decimals"] for x in (held, pending, balance, out)} != {D} or held["raw"] - out["raw"] - pending["raw"] != balance["raw"]:
        raise ValueError(f"{a['key']}: held less owed is not the difference the check gave")
    return (VERDICTS[a["status"]] if judged else None, plain(held["raw"], D), plain(out["raw"] + pending["raw"], D), plain(balance["raw"], D))


def run_of(assets, at, judged):
    """One run for the file: its time, its readings, and what is known of its coins. judged: can its states be compared with those of today?"""
    return {"time": at, "judged": judged, "readings": {a["key"]: reading(a, judged) for a in assets},
            "coins": {a["key"]: {"key": a["key"], "name": a["asset"], "chain": a["home_chain"]} for a in assets}}


def run_of_file(doc):
    """From a kept file state/reserves-TIME.json."""
    if doc["replayed_from"] is not None:
        raise ValueError("it is a replay, not a run")
    assets = list(doc["assets"].values())
    return run_of(assets, doc["read_window"][1], judged_today(assets))


def run_of_custody(doc):
    """From the document of state/custody-by-chain.json, also the one a failed run leaves: then every coin is not read.
    The code of today has just made it, so its states are the ones of today."""
    coins = [a for c in doc["chains"].values() for a in c["native_assets"]] or [
        {"key": f"{chain}:{name}", "asset": name, "home_chain": chain, "status": NOT_READ} for chain, c in doc["chains"].items() for name in c["assets_not_read_names"]]
    return run_of(coins, doc["bridge"]["read_to"] or doc["generated"], judged=True)


def worst(states):
    known = [s for s in states if s is not None]
    return min(known, key=WORST_FIRST.index) if known else None


def day_row(readings):
    """All readings of one coin in one day, in the order of time [(time, reading)] -> (state, held, owed, difference, lowest, its time, worst)."""
    read = [(t, r) for t, r in readings if r[3] is not None]
    if not read:
        return (*UNREAD, None, None, "not_read")
    low_at, low = min(((t, r[3]) for t, r in read), key=lambda x: Decimal(x[1]))      # the first of equals
    # the time is kept only for a low that is not the last reading, or every day would be a change
    return (*read[-1][1], low, low_at if low != read[-1][1][3] else None, worst(r[0] for _, r in readings))


def any_read(readings):
    """Was at least one coin read? For the readings of a run and for the rows of a day."""
    return any(r[3] is not None for r in readings.values())


class Reserves:
    """The reserves block, unfolded. days: {day: (time of the last run that read a coin, or of the last run if none did, runs, {coin: day row})};
    runs: {time: {coin: reading}}."""
    def __init__(self, block=None):
        self.coins, self.days, self.runs, self.unjudged = {}, {}, {}, []
        if block is None:
            return
        self.unjudged = list(block["runs_without_state"])
        stands_d, stands_r = ({c["key"]: {row[0]: tuple(row[1:]) for row in c[k]} for c in block["coins"]} for k in ("days", "runs"))
        self.coins = {c["key"]: {k: c[k] for k in ("key", "name", "chain")} for c in block["coins"]}
        now_d, now_r = {}, {}
        for day, last, n in block["days"]:
            now_d |= {k: rows[day] for k, rows in stands_d.items() if day in rows}
            self.days[day] = (last, n, {k: self._whole(x) for k, x in now_d.items()})
        for t in block["runs"]:
            now_r |= {k: rows[t] for k, rows in stands_r.items() if t in rows}
            self.runs[t] = dict(now_r)
        for x, columns in [(x, n) for stands, n in ((stands_d, 7), (stands_r, 4)) for rows in stands.values() for x in rows.values()]:
            state, held, owed, difference = x[:4]
            amounts = [a for a in (held, owed, difference, *x[4:5]) if a is not None]
            if len(x) != columns or state is not None and state not in WORST_FIRST or not all(isinstance(a, str) and AMOUNT.fullmatch(a) for a in amounts):
                raise ValueError("a row of another form")
            if {held, owed, difference} != {None} and (None in (held, owed, difference) or Fraction(held) - Fraction(owed) != Fraction(difference)):
                raise ValueError("a row whose difference is not held less owed")

    @staticmethod
    def _whole(x):
        state, held, owed, difference, low, low_at, bad = x
        return (state, held, owed, difference, difference if low is None else low, low_at, bad)

    def add(self, new):
        """Adds runs. -> [times of runs that are not added because their day is closed]"""
        late = []
        for run in sorted(new, key=lambda r: r["time"]):
            t = run["time"]
            if t in self.runs:
                continue
            if t[:10] in self.days:
                late.append(t)
                continue
            self.coins |= {k: v for k, v in run["coins"].items()}
            self.runs[t] = dict(run["readings"])
            if not run["judged"]:
                self.unjudged = sorted({*self.unjudged, t})
        self.runs = dict(sorted(self.runs.items()))
        seen = set()
        for readings in self.runs.values():     # a coin that was there and is missing now was not read
            readings.update({k: UNREAD for k in seen - set(readings)})
            seen |= set(readings)
        if self.runs:
            edge = before(max(self.runs)[:10], KEEP_DAYS)
            for day in sorted({t[:10] for t in self.runs if t[:10] < edge}):
                self.close(day)
        self.days = dict(sorted(self.days.items()))
        return late

    def close(self, day):
        times = [t for t in self.runs if t[:10] == day]
        of = collections.defaultdict(list)
        for t in times:
            for k, r in self.runs[t].items():
                of[k].append((t, r))
        read = [t for t in times if any_read(self.runs[t])]
        self.days[day] = ((read or times)[-1], len(times), {k: day_row(x) for k, x in of.items()})
        for t in times:
            del self.runs[t]

    def block(self):
        steps = [(x[0], x[2]) for x in self.days.values()] + list(self.runs.items())
        read_to = max((t for t, readings in steps if any_read(readings)), default=None)
        if read_to is None:     # no coin was ever read
            return None
        last = max(t for t, _ in steps)

        def changes(steps, short=lambda x: x):
            rows, last = collections.defaultdict(list), {}
            for at, readings in steps:
                for k, x in readings.items():
                    if last.get(k) != x:
                        rows[k].append([at, *short(x)])
                        last[k] = x
            return rows
        days = changes(((d, x[2]) for d, x in self.days.items()), lambda x: x[:4] + ((None, None) if x[4] == x[3] else x[4:6]) + x[6:])
        runs = changes(self.runs.items())
        return {"source": "our own reads of the nine chains; pending transfers from the Rosen event list (checks/reserves.py)",
                "read_to": read_to, "missed": last if last > read_to else None,
                "rule": f"every run of the newest UTC day and the {KEEP_DAYS} days before it; before that one row a day: last reading, lowest difference, worst state. "
                        "A row holds until the next row of its coin",
                "runs_without_state": self.unjudged,
                "day_columns": ["day", "state", "held", "owed", "difference", "lowest", "lowest_at", "worst"], "run_columns": ["time", "state", "held", "owed", "difference"],
                "days": [[d, x[0], x[1]] for d, x in self.days.items()], "runs": list(self.runs),
                "coins": [v | {"days": days.get(k, []), "runs": runs.get(k, [])} for k, v in sorted(self.coins.items())]}


# ---------------------------------------------------------------- traffic

def load_assets():
    """{(chain, token id): asset} of checks/flows.py, with the token ids of earlier releases that the map of today no longer has."""
    index = dict(flows.load_context(str(ROOT))["assets"])
    for m in json.loads(triggers.EARLIER_MAPS.read_text())["maps"]:
        for key, asset in flows.build_assets(m["tokens"]).items():
            index.setdefault(key, index.get(("ergo", asset["ergo_id"]), asset))
    return index


def asset_of(t, assets):
    chain, token = t["from"], t["source_token"].lower()
    return assets.get((chain, token)) or {"key": f"{chain}:{token}", "name": f"token {token[:16]}, not in the token map", "home": None, "decimals": None}


def closed(t):
    """Was the transfer paid, as far as the reward transaction says? -> None, or why it is not counted."""
    s = t["spent"]
    if s is None:
        return "still open"
    if s["kind"] != "reward":
        return "whose trigger was spent, but not by a reward transaction"
    # the same three cases as in checks/triggers.py: the first generation of contracts names no payment
    if t["to"] == "ergo" and not s.get("outputs_to_recipient") or t["to"] != "ergo" and not s["payment"] and not (s["payment"] is None and t["contract"].startswith("1:")):
        return "whose trigger was spent with no payout named"
    return None


COLUMNS = ["day", "from", "to", "coin", "transfers", "amount", "bridge_fee", "network_fee", "price", "value", "bridge_fee_value", "network_fee_value", "fees_above_amount"]


def traffic_of(table, prices, assets):
    """The traffic block from the trigger table."""
    groups, coins, left = {}, {}, collections.Counter()
    for t in table["triggers"].values():
        why = closed(t) or ("whose trigger has no known time" if t["time"] is None else None)
        if why:
            left[why] += 1
            continue
        a = asset_of(t, assets)
        coins[a["key"]] = a
        price = flows.price_on(prices, a["key"], t["time"]) if a["decimals"] is not None else flows.price_on(None, "", t["time"])
        row = groups.setdefault((flows.day(t["time"]), t["from"], t["to"], a["key"]), (flows.new_state_row(), price["basis"]))[0]
        flows.add_traffic(row, {"amount": t["amount"], "bridgeFee": t["bridge_fee"], "networkFee": t["network_fee"], "timestamp": t["time"]}, "completed", a, price)
    order = sorted(coins)
    chains = list(status.CHAINS) + sorted({c for k in groups for c in k[1:3]} - set(status.CHAINS))
    rows = []
    for (day, a, z, key), (row, basis) in sorted(groups.items()):
        x, D, over = row["completed"], coins[key]["decimals"], row["fees_over_amount"]["completed"]["count"]
        units = lambda n: None if D is None else plain(n, D)
        dollars = lambda k: None if basis == "unpriced" else row["values"][k].get(coins[key]["name"], {"micros": 0})["micros"]
        fees = over < x["count"]        # all of them above the amount: what was charged is not known
        rows.append([day, chains.index(a), chains.index(z), order.index(key), x["count"], units(x["amount"]), *(units(x[k]) if fees else None for k in ("bridge_fee", "network_fee")),
                     basis, dollars("amount"), *(dollars(k) if fees else None for k in ("bridge_fee", "network_fee")), over])
    return {"source": "our own table of trigger boxes on Ergo (state/ergo-scan); prices from reference/prices-daily.json", "read_to": table["meta"]["read_to"], "missed": None,
            "to_height": table["meta"]["scanned_to"], "day_of": "the UTC day of the trigger on Ergo", "value_basis": flows.VALUE_BASIS,
            "value_unit": "millionths of a US dollar", "prices_to": max((max(d) for d in prices["prices"].values() if d), default=None),
            "transfers_in_table": len(table["triggers"]), "transfers_counted": sum(r[4] for r in rows), "left_out": [{"why": k, "transfers": n} for k, n in sorted(left.items())],
            "chains": chains, "coins": [{"key": k, "name": coins[k]["name"], "chain": coins[k]["home"], "decimals": coins[k]["decimals"]} for k in order],
            "columns": COLUMNS, "rows": rows}


# ---------------------------------------------------------------- how fast the bridge pays

def table_end(table):
    """Up to when the table is known to be whole: the time of its last block, or else of its newest box."""
    times = [x for t in table["triggers"].values() for x in (t["time"], t["spent"] and t["spent"]["time"]) if x is not None]
    return table["meta"].get("scanned_to_time") or max(times, default=None)


def quiet_episodes(rows, end):
    """When the rule of triggers.gone_quiet stood, over the whole table. An episode ends with the next spend of any trigger."""
    made = sorted(t["time"] for t in rows if t["time"] is not None)
    spends, out = sorted({t["spent"]["time"] for t in rows if t["spent"]}), []
    for last, following in zip([None, *spends], [*spends, None]):
        lo = 0 if last is None else bisect.bisect_right(made, last)
        waiting = made[lo:bisect.bisect_left(made, following)] if following else made[lo:]
        if len(waiting) < triggers.QUIET_TRIGGERS:
            continue
        start = max(waiting[triggers.QUIET_TRIGGERS - 1], waiting[0] + triggers.QUIET_HOURS * 3600)
        if start < following if following else start <= end:
            out.append({"from": stamp(start), "to": following and stamp(following), "last_spend": last and stamp(last), "oldest_trigger": stamp(waiting[0]), "waiting": len(waiting)})
    return out


def speed_of(table):
    rows, end = list(table["triggers"].values()), table_end(table)
    if end is None:
        return None
    timed = [t for t in rows if t["time"] is not None and (not t["spent"] or t["spent"]["time"] is not None)]
    waits = collections.defaultdict(list)
    for t in timed:
        if t["spent"] and t["spent"]["kind"] == "reward":
            waits[flows.day(t["spent"]["time"])].append(t["spent"]["time"] - t["time"])
    made, gone = sorted(t["time"] for t in timed), sorted(t["spent"]["time"] for t in timed if t["spent"])
    days = days_from(flows.day(made[0]), flows.day(end)) if made else []
    ends = [min(seconds(f"{d}T00:00:00Z") + 86399, end) for d in days]
    return {"source": "our own table of trigger boxes on Ergo (state/ergo-scan)", "read_to": table["meta"]["read_to"], "missed": None, "to_time": stamp(end),
            "wait_is": "seconds from the trigger to the reward transaction on Ergo that closes the transfer, on the day it was closed",
            "times_not_known": len(rows) - len(timed), "waits": [[d, sorted(waits[d])] for d in sorted(waits)],
            "first_day": days[0] if days else None, "open": [bisect.bisect_right(made, e) - bisect.bisect_right(gone, e) for e in ends],
            "quiet_rule": {"triggers": triggers.QUIET_TRIGGERS, "hours": triggers.QUIET_HOURS}, "quiet": quiet_episodes(timed, end)}


# ---------------------------------------------------------------- the watchers

WATCHER_COLUMNS = ["time", "watchers", "must_agree", "rsn_locked", "erg_locked"]
NOBODY = (None,) * 4


def watchers_of(doc, at):
    """One reading for the block, from the document of checks/watchers.py or None: (its time, {chain: (watchers, must agree, RSN, ERG)})."""
    figures = lambda c: NOBODY if c["read_error"] is not None else (
        c["watchers"], c["must_agree"], plain(c["rsn_collateral"] + c["rsn_for_permits"], 3), plain(c["erg_collateral"], 9))
    return (doc["read_to"], {k: figures(c) for k, c in doc["chains"].items()}) if doc else (stamp(at), dict.fromkeys(status.CHAINS, NOBODY))


def watcher_block(block, when, readings):
    """The block with one more reading. The same reading twice, or an earlier one, changes nothing."""
    any_ = any(x != NOBODY for x in readings.values())
    if block is None and not any_ or block and when <= max(block["read_to"], block["missed"] or ""):
        return block
    chains = {k: list(rows) for k, rows in (block or {"chains": {}})["chains"].items()}
    for k, x in readings.items():
        chains.setdefault(k, []).append([when, *x])
    edge = before(when[:10], KEEP_DAYS)
    for k, rows in chains.items():
        last = {}       # the reading that stands for each closed day: its last one that was read, or else its last
        for r in rows:
            if r[0][:10] < edge and (r[1] is not None or last.get(r[0][:10], r)[1] is None):
                last[r[0][:10]] = r
        rows = [*last.values(), *(r for r in rows if r[0][:10] >= edge)]
        chains[k] = [r for i, r in enumerate(rows) if not i or r[1:] != rows[i - 1][1:]]
    return {"source": "our own reads of the bridge's boxes on Ergo (checks/watchers.py)", "read_to": when if any_ else block["read_to"], "missed": None if any_ else when,
            "rule": f"a row holds until the next one of its chain; of a day more than {KEEP_DAYS} days before the newest one only the last reading; null was not read",
            "columns": WATCHER_COLUMNS, "chains": chains}


def watchers_fit(block):
    """Raises when the block is not one that watcher_block made."""
    if block["columns"] != WATCHER_COLUMNS or block["missed"] is not None and seconds(block["missed"]) < seconds(block["read_to"]):
        raise ValueError("the watchers have another form")
    for rows in block["chains"].values():
        for r in rows:
            if len(r) != 5 or r[1:] != [None] * 4 and not (type(r[1]) is int and type(r[2]) is int and all(isinstance(a, str) and AMOUNT.fullmatch(a) for a in r[3:])):
                raise ValueError("a row of the watchers has another form")
        if [seconds(r[0]) for r in rows] != sorted({seconds(r[0]) for r in rows}):
            raise ValueError("the rows of the watchers are out of order")


# ---------------------------------------------------------------- the alarm log

def about(source, key):
    """What an alarm is about, from its key: a coin, an event or a transaction. Without the kind and the hash of the facts."""
    parts = key.split("/")
    return "/".join(parts[1:-1] if source == "triggers" and len(parts) == 3 else parts[2:])[:160]


def alarm_log(block, memory):
    """The log after one more look at the memory {"last_run", "alarms": {key: entry}} of checks/run.py."""
    if block and memory["last_run"] < block["read_to"]:
        return block
    rows = {(r["key"], r["first_seen"]): dict(r) for r in (block["rows"] if block else [])}
    log_from, current = block["log_from"] if block else None, set()
    for key, e in memory["alarms"].items():
        if e["state"] == "cleared" and log_from and (e["cleared_at"] or e["last_seen"]) <= log_from:
            continue
        current.add((key, e["first_seen"]))
        rows[key, e["first_seen"]] = {
            "key": key, "kind": e["kind"], "about": about(e["source"], key), "chain": e.get("chain"), "asset": e.get("asset"), "level": e["level"], "state": e["state"],
            "first_seen": e["first_seen"], "last_seen": e["last_seen"], "cleared": e.get("cleared_at"), "reviewed": e.get("reviewed"), "looked_at": not e.get("not_looked_at")}
    for k, r in rows.items():
        if r["state"] == "open" and k not in current:   # the memory no longer has it, so when it cleared is not known
            r["state"] = "not followed"
    ended = lambda r: r["cleared"] or r["last_seen"]
    done = sorted((r for r in rows.values() if r["state"] != "open"), key=lambda r: (ended(r), r["key"]), reverse=True)
    if done[CLEARED_KEPT:]:     # alarms that ended at the same time stay or go together
        gone = [r for r in done if ended(r) < ended(done[CLEARED_KEPT - 1])]
        log_from, done = ended(gone[0]) if gone else log_from, done[:len(done) - len(gone)]
    return {"source": "the alarm memory of the run command (state/alarms-seen.json)", "read_to": memory["last_run"], "missed": None, "log_from": log_from,
            "rows": sorted([r for r in rows.values() if r["state"] == "open"] + done, key=lambda r: (r["first_seen"], r["key"]), reverse=True)}


# ---------------------------------------------------------------- the file

BLOCKS = ("reserves", "traffic", "speed", "watchers", "alarms")
FIGURES = ("days", "runs", "coins", "runs_without_state", "read_to")     # what must fold back; the words beside them may change with the code


def load(path):
    """The file, checked, or None when there is none. ValueError when it is there and is not a history."""
    try:
        doc = json.loads(pathlib.Path(path).read_text())
    except FileNotFoundError:
        return None
    except (OSError, UnicodeDecodeError, ValueError, RecursionError) as e:
        raise ValueError(f"the history file cannot be read, {type(e).__name__}") from None
    try:
        doc.setdefault("watchers", None)     # a file from before them
        if doc["schema"] != SCHEMA or doc["sample"] is not False or set(doc) != {"schema", "sample", "read_to", *BLOCKS}:
            raise ValueError("another form")
        for name in BLOCKS:
            if doc[name] is not None:
                seconds(doc[name]["read_to"])
        if doc["reserves"] is not None:
            again = Reserves(doc["reserves"]).block()
            if again is None or any(again[k] != doc["reserves"][k] for k in FIGURES):
                raise ValueError("the reserves do not fold back to themselves")
        if doc["watchers"] is not None:
            watchers_fit(doc["watchers"])
        for r in (doc["alarms"] or {"rows": []})["rows"]:
            r["key"], r["first_seen"], r["last_seen"], r["state"], r["cleared"]
    except (ArithmeticError, AttributeError, IndexError, KeyError, TypeError, ValueError) as e:
        raise ValueError(f"the history file is not one, {type(e).__name__}: {str(e)[:120]}") from None
    return doc


def lay(x):
    """JSON with one row on each line, so that a change is a small change of the file."""
    one = lambda v: json.dumps(v, separators=(",", ":"), ensure_ascii=False)
    if isinstance(x, dict) and any(isinstance(v, (dict, list)) for v in x.values()):
        return "{\n" + ",\n".join(one(k) + ":" + lay(v) for k, v in x.items()) + "\n}"
    if isinstance(x, list) and x and isinstance(x[0], (dict, list)):
        return "[\n" + ",\n".join(map(lay, x)) + "\n]"
    return one(x)


def write(path, doc):
    """Whole or not at all. A file that would not change is not touched."""
    raw = (lay(doc) + "\n").encode()
    if path.exists() and path.read_bytes() == raw:
        return False
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f"{path.name}.{os.getpid()}.tmp")
    try:
        with open(tmp, "wb") as f:
            f.write(raw)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)
    return True


def times_in(old):
    """Every time in the file at which something was read."""
    r = old["reserves"] or {"days": [], "runs": []}
    return [*r["runs"], *(d[1] for d in r["days"]), *(old[k]["read_to"] for k in BLOCKS if old[k])]


def build(old, runs=(), table=None, memory=None, at=None, prices=None, assets=None, watchers=None):
    """(the new document, [runs not added because their day is closed]). A source that is None was not read: its blocks stay, marked.
    watchers: what watchers_of gave for the run, or None when there was no run, as in a backfill: then their block stays as it is."""
    at = now() if at is None else at
    ahead = [r["time"] for r in runs if seconds(r["time"]) > at + AHEAD]
    if ahead:
        raise ValueError(f"a run of {ahead[0]} is ahead of the clock")
    old = old or dict.fromkeys(BLOCKS)
    future = [t for t in times_in(old) if seconds(t) > at + AHEAD]
    if future:
        raise ValueError(f"the history holds a run of the future, {min(future)}, and it is {stamp(at)} now")
    kept = Reserves(old["reserves"])
    late = kept.add(runs)
    out = {"schema": SCHEMA, "sample": False, "read_to": None, "reserves": kept.block()} | {k: old[k] for k in BLOCKS[1:]}
    miss = lambda b: b and b | {"missed": stamp(at)}
    if table is None:
        out["traffic"], out["speed"] = miss(old["traffic"]), miss(old["speed"])
    elif not old["traffic"] or table["meta"]["read_to"] >= old["traffic"]["read_to"]:
        out["traffic"] = traffic_of(table, prices or flows.load_price_table(), assets or load_assets())
        out["speed"] = speed_of(table)
    if watchers is not None:
        if seconds(watchers[0]) > at + AHEAD:
            raise ValueError(f"the watchers of {watchers[0]} are ahead of the clock")
        out["watchers"] = watcher_block(old["watchers"], *watchers)
    out["alarms"] = miss(old["alarms"]) if memory is None else alarm_log(old["alarms"], memory)
    out["read_to"] = max((out[k]["read_to"] for k in BLOCKS if out[k]), default=None)
    return out, late


def update(path, custody, table, alarms, at, watchers=None):
    """After a run. Raises when the file could not be brought up to date; then the file is as it was, all five blocks of it.
    It also raises when the run cannot be added: its day is closed already, or the file holds a run of the future. The error gives the time.

    path      dashboard/history.json, or the same name in the folder of a replay
    custody   the document of the reserve check, or of a run that failed (run.nothing_read): never None
    table     the trigger table the run read ({"triggers", "meta"}), or None when it was not read
    alarms    the entries of the alarm memory after this run, {key: entry}, without the ones on watchers that were not read
    at        the time of the run, in seconds
    watchers  the document of checks/watchers.py, or None when it was not read. Without a reading of the reserves it is not shown, and here it counts as not read
    """
    path = pathlib.Path(path)
    if custody["bridge"]["read_to"] is None:
        watchers = None
    doc, late = build(load(path), [run_of_custody(custody)], table, {"last_run": stamp(at), "alarms": alarms}, at, watchers=watchers_of(watchers, at))
    if late:
        raise ValueError(f"the run of {late[0]} is not added, its day is closed")
    return write(path, doc)


# ---------------------------------------------------------------- the backfill

def kept_runs(folder):
    """([runs], [(file, why it is left out)]) of the reserve files of a folder."""
    runs, out = [], []
    for p in sorted(folder.glob("reserves-*.json")):
        try:
            if not re.fullmatch(r"reserves-\d{8}T\d{6}Z\.json", p.name):
                raise ValueError("not the name of a run")
            runs.append(run_of_file(json.loads(p.read_text())))
        except (AttributeError, KeyError, OSError, TypeError, ValueError) as e:
            out.append((p.name, f"{type(e).__name__}: {e}"))
    return runs, out


def backfill(path, state=STATE, log=print):
    """Adds what the folder holds to the file. -> the exit code: 0, or 3 when a source could not be read."""
    old, code = load(path), 0
    runs, out = kept_runs(state)
    for name, why in out:
        code = 3
        log(f"LEFT OUT {name}: {triggers.no_path(why)}")
    try:
        table = reserves.load_table(state / "ergo-scan")
    except Exception as e:      # whatever is wrong with it, it is not read
        table, code = None, 3
        log(f"NOT READ the trigger table: {triggers.no_path(reserves.error_text(e))}")
    try:
        memory = json.loads((state / "alarms-seen.json").read_text())
    except FileNotFoundError:
        memory = None
        log("The alarm log is not filled: there is no alarm memory yet.")
    doc, late = build(old, runs, table, memory)
    if memory is None and old:
        doc["alarms"] = old["alarms"]
    wrote = write(path, doc)
    log("\n".join(report(doc, late)))
    log(f"{path.name}: {path.stat().st_size:,} bytes, {'written' if wrote else 'unchanged'}")
    return code


def cents(rows, k):
    return flows.usd(flows.to_cents(sum(r[k] for r in rows if r[k] is not None)))


def report(doc, late=()):
    L = []
    if r := doc["reserves"]:
        L.append(f"Reserves: {len(r['coins'])} coins, {len(r['days'])} closed days, {len(r['runs'])} runs kept whole, read to {r['read_to']}")
        L += [f"  amounts only, no state, because the run was made before the rules of today: {t}" for t in r["runs_without_state"]]
    L += [f"  not added, its day is closed: {t}" for t in late]
    if t := doc["traffic"]:
        rows, priced = t["rows"], [r for r in t["rows"] if r[8] != "unpriced"]
        n = lambda x: sum(r[4] for r in x)
        lost = [r for r in rows if r[8] == "unpriced"]
        least = "at least " if lost else ""
        L += [f"Traffic: {t['transfers_counted']} of {t['transfers_in_table']} transfers of our own table, {len({r[0] for r in rows})} days with a transfer from {rows[0][0] if rows else 'none'} "
              f"to {rows[-1][0] if rows else 'none'}, {len({(r[1], r[2]) for r in rows})} routes, {len(t['coins'])} coins, {len(rows)} rows, read to {t['read_to']}",
              f"  value {least}{cents(rows, 9)}: {n(priced)} transfers with a price ({n([r for r in rows if r[8] == 'carried'])} of them of an earlier day), {n(lost)} without",
              f"  bridge fees {least}{cents(rows, 10)}, network fees {least}{cents(rows, 11)}; left out of the fees: {reserves.plural(sum(r[12] for r in rows), 'transfer')} whose fees are above the amount"]
        L += [f"  not counted: {x['transfers']} {x['why']}" for x in t["left_out"]]
    if s := doc["speed"]:
        waits = sorted(w for _, x in s["waits"] for w in x)
        L.append(f"Speed: {len(waits)} transfers closed" + (f", middle wait {waits[(len(waits) - 1) // 2] / 3600:.2f} hours, longest {waits[-1] / 3600:.1f}" if waits else "")
                 + f"; {s['open'][-1] if s['open'] else 0} open at {s['to_time']}; {len(s['quiet'])} quiet episodes")
    if a := doc["alarms"]:
        L.append(f"Alarm log: {len(a['rows'])} rows, read to {a['read_to']}")
    return L


def main(argv=None):
    ap = argparse.ArgumentParser(prog="python3 -m checks.history", description="Adds what this folder holds to the history file of the page. No request.")
    ap.add_argument("--out", metavar="DIR", help="write DIR/history.json and leave the one of the page alone")
    args = ap.parse_args(argv)
    try:
        if args.out:
            return backfill(pathlib.Path(args.out) / FILE.name)
        from checks import run      # here, because the run command imports this file
        with run.one_run():
            return backfill(FILE)
    except Exception as e:
        print(f"NOT DONE, the file is as it was: {triggers.no_path(reserves.error_text(e))}")
        return 3


if __name__ == "__main__":
    sys.exit(main())
