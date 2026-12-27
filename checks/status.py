"""The dashboard's data file, status.json, from the outputs of one run. It works nothing out about the chains: every amount is copied.

    build(custody, traffic, alarms, now)   -> the file as a dict, in the shape the page reads, schema 1 ("the contract" below)
    faults(doc)                            -> [what does not fit the contract]; empty when it fits

custody   the document of state/custody-by-chain.json (checks/reserves.py), also the one a failed run leaves
traffic   the document of state/traffic-by-chain.json (checks/flows.py), or None when it was not read
alarms    the open alarms, each with the fields of ALARM_FIELDS. The words of `plain` and the letters in `txs` come from checks/plain.py

What is not read is null, never zero. Traffic figures whose event list was read more than VALID_H hours before the end of the chain
reads are left out as not read: the page has no place to show how old they are. A dollar amount without a price is null.

The file is good for VALID_H hours after the chains were read. After that the page shows every chain as not read. The reserve check
itself allows 24 hours, which is the most the page accepts. Here it is shorter, so that a monitor that has stopped is seen the same day.

Worked out here, from figures of the documents and nothing else:
  custody_share        custody in dollars of the chain by that of the bridge, both without the assets that have no price
  by_chain percent     the wrapped tokens on one chain by all of them, from the integers
  sitting              where the wrapped coins are, in dollars: the wrapped amount of each asset on each chain (chain reads: token supply less
                       bridge-held balances, as in `circulating`) times the price of that asset in the same document. That is the price behind
                       `custody_value`. As there, exact figures are added up and each total is rounded once, so the parts can be a cent off.
                       In the bridge each chain also has `complete`: false when something that is not in its figure is there, or could be
  traffic values       deposits plus withdrawals of the chain. Both are whole cents, so the sum can be one cent off
  rewards              deposits plus withdrawals, for RSN and for eRSN apart: they are two tokens and are not added up. The two
                       percentages are over the units of both, as in checks/flows.py
  cause.chart          the T-chart that the evidence of the baseline names, as a path in this repository. The evidence and nothing else: not the reason
The coin a chain has of its own, for `custody_coin`, is the asset of that chain whose token id is that of payouts.NATIVE. Bitcoin Runes has none.
No check reads the number of watchers of a chain, so `watchers.count` is null.
"""
import re
from decimal import ROUND_HALF_UP, Decimal

from checks import flows, payouts, reserves
from checks.reserves import NOT_READ, NOTHING, SHORT, SHORT_EXPLAINED, UNRESOLVED, VERDICTS, WORST_FIRST, exact, seconds, stamp, usd_doc, worth

VALID_H = 2
CHAINS = {  # in the order of the page: name and badge
    "ergo": ("Ergo", "ERG"), "cardano": ("Cardano", "ADA"), "bitcoin": ("Bitcoin", "BTC"), "bitcoin-runes": ("Bitcoin Runes", "RUN"),
    "ethereum": ("Ethereum", "ETH"), "binance": ("Binance", "BNB"), "doge": ("Doge", "DOG"), "firo": ("Firo", "FIR"),
    "handshake": ("Handshake", "HNS")}
STATES = ("covered", "nothing_bridged", "in_flight", "short", "short_explained", "unresolved", "not_read")
VALUES = ("custody_value", "owed_value", "shortfall_value", "shortfall_explained_value", "shortfall_unexplained_value")
NAMED = ("in_flight", "short", "short_explained", "unresolved", "not_read")
ALARM_FIELDS = ("kind", "chain", "asset", "since", "text", "plain", "event", "route", "txs", "reviewed")
TX_FIELDS = ("label", "chain", "txid", "role")
CHART = re.compile(r"reference/[a-z0-9-]+-tchart\.md")
CHART_ALONE = re.compile(rf"(?<![\w./-]){CHART.pattern}(?![\w/-]|\.\w)")     # not a piece of a longer path or address


def value(v):
    """A dollar amount in the contract's four fields, or None when nothing in it is known."""
    if not v or v.get("usd") is None:
        return None
    complete = v.get("complete", True)
    # "at least less than $0.01" says nothing: a part of a total is shown as the cents it was rounded to
    text = v["text"] if complete or v["text"].lstrip("-").startswith("$") else "$0.00"
    return {"usd": v["usd"], "text": text, "complete": complete, "assets_unpriced": v.get("assets_unpriced", 0)}


def traffic_value(*blocks):
    """The sum of value blocks of the traffic file. None when any amount is there and none has a price."""
    known = [b["usd_cents"] for b in blocks if b["usd_cents"] is not None]
    lost = {name for b in blocks for name in b["unpriced_events_by_asset"]}
    if not known or lost and not sum(b["events_exact"] + b["events_carried"] for b in blocks):
        return None
    cents = sum(known)
    out = {"usd": f"{cents // 100}.{cents % 100:02d}", "text": f"${cents // 100:,}.{cents % 100:02d}", "complete": not lost, "assets_unpriced": len(lost)}
    return out | ({"is_minimum": True} if lost else {})


def percent(part, whole, places="0.01"):
    return None if not whole else f"{(Decimal(part) * 100 / Decimal(whole)).quantize(Decimal(places), rounding=ROUND_HALF_UP):f}"


def words(x):
    """The `text` of an amount, alone."""
    return None if x is None else {"text": x["text"]}


def chart(evidence):
    """The one T-chart that the evidence names, or None. None too when it names two different ones."""
    text = str(evidence or "")
    named = set(CHART.findall(text))
    return named.pop() if len(named) == 1 and CHART_ALONE.search(text) else None


def held_if_owed(a):
    """The deposits taken in and not paid out of a coin that is "short, explained" and holds more than dust of them, else None."""
    held = a["taken_in_not_paid_out"] if a["status"] == SHORT_EXPLAINED else None
    return held if held and held["amount"]["raw"] > a["dust"]["raw"] else None


def asset(a):
    out = {"key": a["key"], "name": a["asset"], "decimals": a["decimals"], "status": a["status"], "within_dust": bool(a.get("within_dust")),
           "custody": None, "circulating": None, "pending": None, "balance": None, "balance_if_owed": None, "price": None, "cause": None,
           "custody_value": None, "owed_value": None, "shortfall_value": None}
    if a["status"] == NOT_READ:
        return out
    total = a["circulating"]["ours"]
    on = [(chain, x, x["raw"] * 10 ** (total["decimals"] - x["decimals"])) for chain, x in a["circulating"]["by_chain"].items() if x["raw"]]
    b, price, held = a["baseline"], a["price"], held_if_owed(a)
    out |= {
        "custody": words(a["custody"]["ours"]),
        "circulating": {"total": words(total), "by_chain": [
            {"chain": chain, "amount": words(x), "percent": percent(raw, total["raw"])} for chain, x, raw in sorted(on, key=lambda o: (-o[2], o[0]))]},
        "pending": {"count": a["pending"]["count"], "amount": words(a["pending"]["amount"]), "oldest_since": a["pending"]["oldest_since"]},
        "balance": words(a["balance"]),
        "balance_if_owed": words((a["unresolved"] or held)["balance_if_owed"]) if a["unresolved"] or held else None,
        "price": {k: price[k] for k in ("usd", "text", "price_time")} if price["usd"] is not None else None}
    if a["status"] in (SHORT, SHORT_EXPLAINED, UNRESOLVED):
        known = b["cause_established"] if b["cause_established"] in (True, "partly") else False
        out["cause"] = {"established": known, "text": b["reason"] or "No cause is on record.", "chart": chart(b["evidence"])}
    return out | {k: value(a[k]) for k in ("custody_value", "owed_value", "shortfall_value")}


def wrapped_worth(c):
    """The wrapped coins issued against the assets of one chain: ({chain they are on: exact dollars}, assets with wrapped coins and no price,
    the chains those are on, whether every asset was read). None when the chain was not read, or none of its assets was."""
    read = [a for a in c["native_assets"] if a["status"] != NOT_READ]
    if c["read_error"] or c["native_assets"] and not read:
        return None
    on, unpriced, left_on = {}, 0, set()
    for a in read:
        out = {chain: x for chain, x in a["circulating"]["by_chain"].items() if x["raw"]}
        if a["price"]["usd"] is None:
            unpriced += bool(out)
            left_on |= set(out)
            continue
        for chain, x in out.items():
            part = worth(x["raw"], x["decimals"], Decimal(a["price"]["usd"]))
            on[chain] = exact(lambda: on.get(chain, Decimal(0)) + part)
    return on, unpriced, left_on, len(read) == len(c["native_assets"])


def sitting(found, chains=None):
    """The block `sitting` from what wrapped_worth gave for one chain or for all of them. None when none of them was read.
    chains: the chains of the document, for the bridge. Every one is then listed, also one with nothing on it, with `complete`: false when it was
    not read, when wrapped coins without a price are on it, or when any asset was not read, because that asset could be on it."""
    read = [x for x in found if x is not None]
    if not read:
        return None
    on = {chain: exact(lambda: sum((part.get(chain, Decimal(0)) for part, *_ in read), Decimal(0))) for chain in CHAINS}
    total, unpriced = exact(lambda: sum(on.values(), Decimal(0))), sum(n for _, n, _, _ in read)
    complete = not unpriced and len(read) == len(found) and all(whole for *_, whole in read)
    unread = any(a["status"] == NOT_READ for c in (chains or {}).values() for a in c["native_assets"])
    whole_on = lambda chain: not (chains[chain]["read_error"] or unread or any(chain in left_on for _, _, left_on, _ in read))
    return {"value": value(usd_doc(total) | {"complete": complete, "assets_unpriced": unpriced}), "by_chain": [
        {"chain": chain, "value": usd_doc(x), "percent": percent(x, total) or "0.00"} | ({"complete": whole_on(chain)} if chains else {})
        for chain, x in on.items() if x or chains]}


def short_by(a):
    """What the status is taken from: today's balance, or the baseline balance while an unexplained rise stands. A fall that may be a payout in
    flight and was not checked is not in it."""
    open_ = a.get("fall_not_checked")
    return (a["baseline"]["balance"] if a["unexplained_rise"] else open_["status_balance"] if open_ else a["balance"])["text"].lstrip("-")


def verdict_line(c):
    """One plain sentence or two for the card. Worst first."""
    if c["read_error"]:
        return "Not read. This chain could not be checked."
    of = lambda *states: [a for a in c["native_assets"] if a["status"] in states]
    L = []
    for a in of(SHORT, SHORT_EXPLAINED):
        L.append(f"{a['asset']} is balanced once tx fees of {short_by(a)} are counted." if a["status"] == SHORT_EXPLAINED else
                 f"{a['asset']} is short by {short_by(a)}. The cause " + (
                     "on file may not explain all of it." if a["baseline"]["cause_established"] is True else
                     "is partly established." if a["baseline"]["cause_established"] == "partly" else "is not established."))
        if a["unexplained_rise"]:
            now = a["balance"]["text"]
            today = f"{now.lstrip('-')} {'below' if now.startswith('-') else 'above'} what is owed" if now.strip("-0.,") else "balanced"
            L.append(f"That is the figure of the baseline. Today {a['asset']} is {today}, after a rise that is not explained.")
        held = held_if_owed(a)
        if held:
            # the total is the one figure of the sheet too. While an unexplained rise stands it is not the tx fees and the deposits added up
            ids = [str(i) for i in sorted(x["id"] for x in held["events"] if x["in_custody"] is not False)]
            total, part = held["balance_if_owed"], held["amount"]["text"].lstrip("-")
            if not a["unexplained_rise"] or total["raw"] < 0:
                L.append(f"If {'event' if len(ids) == 1 else 'events'} {', '.join(ids)} {'is' if len(ids) == 1 else 'are'} owed, "
                         f"{a['asset']} is {total['text'].lstrip('-')} below what is owed" + ("." if a["unexplained_rise"] else f": {part} beyond the tx fees."))
    for a in c["native_assets"]:
        if a.get("fall_not_checked"):
            part = a["fall_not_checked"]["amount"]["text"]
            L.append(f"{a['asset']}: a further {part} may be a payout in flight and is not checked." if a["status"] in (SHORT, SHORT_EXPLAINED) else
                     f"The {a['asset']} balance is {part} lower. That may be a payout in flight and is not checked.")
    if c["verdict"] == "unresolved":
        names = [a["asset"] for a in of(UNRESOLVED)]
        L.append(f"{', '.join(names)} {'is' if len(names) == 1 else 'are'} balanced on today's figures.")
    L += [f"{a['asset']} is {a['unresolved']['text']}." for a in of(UNRESOLVED)]
    if c["assets_not_read"]:
        L.append(f"Not read: {', '.join(c['assets_not_read_names'])}.")
    if c["assets_in_flight"]:
        L.append(f"Balanced, with transfers in flight: {', '.join(c['assets_in_flight_names'])}.")
    # a coin with an established cause is balanced too, once tx fees are counted. When it is the only coin, its own sentence above says it all
    fees, total = c["assets_short_explained"], c["assets_total"]
    n, small = c["assets_covered"] + fees, c["assets_within_dust"] + fees
    if n and not fees == total == 1:
        L.append(f"All {total} assets are balanced." if n == total > 1 else "Balanced." if total == 1 else f"{n} of {total} assets are balanced.")
    if small and not fees == total == 1:
        L.append("The 1 asset is balanced once tx fees are counted." if total == 1 else f"Balanced once tx fees are counted: {small}.")
    if c["assets_nothing_bridged"]:
        L.append(f"Nothing bridged: {c['assets_nothing_bridged']}.")
    return " ".join(L) or "Not read. This chain could not be checked."


def traffic_of(chain, traffic):
    if traffic is None:
        return {"deposits": {"count": None}, "withdrawals": {"count": None}, "value_completed": None, "bridge_fee_value": None,
                "network_fee_value": None, "basis": None}
    sides = [traffic["chains"][chain][k] for k in ("deposits", "withdrawals")]
    return {"deposits": {"count": sides[0]["count"]["completed"]}, "withdrawals": {"count": sides[1]["count"]["completed"]}} | {
        k: traffic_value(*(s[field] for s in sides)) for k, field in (
            ("value_completed", "value_completed"), ("bridge_fee_value", "bridge_fee_value_completed"),
            ("network_fee_value", "network_fee_value_completed"))} | {"basis": sides[0]["value_completed"]["basis"]}


def rewards_of(chain, traffic):
    """RSN and eRSN beside each other. "at least" when the reward transactions of some events were not read."""
    none = {"token": None, "watchers": None, "guards": None, "watchers_percent": None, "guards_percent": None}
    if traffic is None:
        return none
    sides = [traffic["chains"][chain][k] for k in ("earned_on_deposits", "earned_on_withdrawals")]
    if not any(s["events_measured"] for s in sides):
        return none
    paid = {t: {who: sum(s["rewards"][t][who] for s in sides) for who in ("watchers", "guards")}
            for t in ("RSN", "eRSN") if any(s["rewards"][t]["events"] for s in sides)}
    some = "at least " if any(s["events_not_read"] for s in sides) else ""
    sums = {who: sum(p[who] for p in paid.values()) for who in ("watchers", "guards")}
    share = lambda who: flows.share_text(sums[who], sum(sums.values())) if sum(sums.values()) else None
    return {"token": " and ".join(paid) or None} | {
        who: {"text": some + (" + ".join(f"{flows.units(p[who], 3)} {t}" for t, p in paid.items()) or "0")} for who in ("watchers", "guards")} | {
        "watchers_percent": share("watchers"), "guards_percent": share("guards")}


def chain_block(order, key, c, bridge_usd, traffic):
    usd = (c["custody_value"] or {}).get("usd")
    # a run that failed as a whole leaves the names of the assets and nothing else
    assets = c["native_assets"] or [{"key": f"{key}:{name}", "asset": name, "decimals": None, "status": NOT_READ} for name in c["assets_not_read_names"]]
    out = {"order": order, "key": key, "name": CHAINS[key][0], "badge": CHAINS[key][1], "verdict": c["verdict"], "verdict_line": verdict_line(c),
           "assets_total": c["assets_total"]} | {f"assets_{s}": c[f"assets_{s}"] for s in STATES} | {"assets_within_dust": c["assets_within_dust"]}
    out |= {f"assets_{s}_names": c[f"assets_{s}_names"] for s in NAMED} | {k: value(c[k]) for k in VALUES}
    share = percent(usd, bridge_usd) if usd is not None and bridge_usd is not None and Decimal(bridge_usd) and not c["read_error"] else None
    return out | {"custody_coin": own_coin(key, c), "custody_share": share and {"percent": share}, "sitting": sitting([wrapped_worth(c)]),
                  "pending_count": c["pending_count"], "pending_oldest_since": c["pending_oldest_since"],
                  "read_error": c["read_error"], "watchers": {"count": None, "source": "not read"}, "traffic": traffic_of(key, traffic),
                  "rewards": rewards_of(key, traffic), "assets": [asset(a) for a in assets]}


def own_coin(key, c):
    """How much of the chain's own coin the bridge holds there, or None when it has none in the list or it was not read."""
    a = next((a for a in c["native_assets"] if a["token_id"] == payouts.NATIVE[key]), None)
    return None if a is None or c["read_error"] or a["status"] == NOT_READ else {"name": a["asset"], "text": a["custody"]["ours"]["text"]}


def traffic_age(traffic, read_to):
    """Seconds from the read of the event list behind the traffic figures to the end of the chain reads."""
    return seconds(read_to) - seconds(traffic["sources"]["events"]["read_from"])


def build(custody, traffic, alarms, now):
    b = custody["bridge"]
    read_from, read_to = b["read_from"], b["read_to"]
    if traffic is not None and (read_to is None or traffic_age(traffic, read_to) > VALID_H * 3600):
        traffic = None
    late = b["pending_overdue"]
    total = traffic and traffic["total"]["traffic"]
    bridge = {"verdict": b["verdict"], "chains_total": b["chains_total"]} | {f"chains_{v}": b[f"chains_{v}"] for v in WORST_FIRST} | {
        "assets_total": b["assets_total"]} | {f"assets_{s}": b[f"assets_{s}"] for s in STATES} | {
        "assets_within_dust": b["assets_within_dust"], "pending_count": b["pending_count"]} | {k: value(b[k]) for k in VALUES} | {
        "unresolved_balance_if_owed_value": value(b["unresolved_balance_if_owed_value"]),
        "pending_overdue": late and {"count": late["count"], "limit_hours": late["limit_hours"]},
        "transfers_completed": total and total["count"]["completed"],
        "traffic_value_completed": total and traffic_value(total["value_completed"]),
        "alarms_count": len(alarms), "sitting": sitting([wrapped_worth(custody["chains"][k]) for k in CHAINS], custody["chains"])}
    return {"schema": 1, "sample": False, "generated": stamp(now), "read_from": read_from, "read_to": read_to,
            "valid_until": read_to and stamp(seconds(read_to) + VALID_H * 3600), "worst_first": list(WORST_FIRST), "bridge": bridge,
            "alarms": [{k: a[k] for k in ALARM_FIELDS} for a in alarms],
            "chains": [chain_block(i, k, custody["chains"][k], (b["custody_value"] or {}).get("usd"), traffic) for i, k in enumerate(CHAINS, 1)]}


# ---------------------------------------------------------------- the contract, as a check

TOP = ("schema", "sample", "generated", "read_from", "read_to", "valid_until", "worst_first", "bridge", "alarms", "chains")
BRIDGE = ("verdict", "chains_total", *(f"chains_{v}" for v in WORST_FIRST), "assets_total", *(f"assets_{s}" for s in STATES), "assets_within_dust",
          "pending_count", *VALUES, "unresolved_balance_if_owed_value", "pending_overdue", "transfers_completed", "traffic_value_completed", "alarms_count")
CHAIN = ("order", "key", "name", "badge", "verdict", "verdict_line", "assets_total", *(f"assets_{s}" for s in STATES), "assets_within_dust",
         *(f"assets_{s}_names" for s in NAMED), "custody_value", "custody_coin", "custody_share", "owed_value", "shortfall_value", "shortfall_explained_value",
         "shortfall_unexplained_value", "pending_count", "pending_oldest_since", "read_error", "watchers", "traffic", "rewards", "assets")
ASSET = ("key", "name", "decimals", "status", "within_dust", "custody", "circulating", "pending", "balance", "balance_if_owed", "price", "cause",
         "custody_value", "owed_value", "shortfall_value")
ADDED = {"sitting"}     # in the bridge and in every chain; a file from before it has it in none of them
TIME = re.compile(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ")


def faults(doc):
    """Every way in which the file does not fit the contract, or contradicts itself. A missing field ends the check."""
    try:
        return _faults(doc)
    except (KeyError, TypeError, AttributeError, ValueError) as e:
        return [f"file: {type(e).__name__}: {e}"]


def sitting_faults(doc):
    """The blocks `sitting`. Every dollar figure was rounded once from an exact sum, so each is at most half a cent off. A total may then
    differ from the sum of its n parts by (n + 1) / 2 cents and no more, and a percent must be one that such figures can give.
    What is left out, and which chains have something on them, must be what the assets of the same file show."""
    b, chains, keys = doc["bridge"], doc["chains"], [c["key"] for c in doc["chains"]]
    have = [x for x in (b, *chains) if "sitting" in x]
    if not have:
        return []
    if len(have) != len(chains) + 1:
        return ["sitting: in some blocks of the file and not in others"]
    bad, half = [], Decimal("0.005")
    usd = lambda v: Decimal(v["usd"])
    adds_up = lambda total, parts: abs(usd(total) - sum(map(usd, parts))) <= half * (len(parts) + 1)

    def amount(v):
        return isinstance(v["usd"], str) and re.fullmatch(r"\d+\.\d\d", v["usd"]) and (
            v["text"] == f"${usd(v):,}" or v["usd"] == "0.00" and v["text"] == "less than $0.01")

    def share(x, total):
        """Can the two rounded figures give this percent?"""
        part, whole = usd(x["value"]), usd(total)
        if not isinstance(x["percent"], str) or not re.fullmatch(r"\d+\.\d\d", x["percent"]):
            return False
        if x["value"]["text"] == "$0.00":
            return x["percent"] == "0.00"
        least = percent(max(part - half, 0), whole + half)
        most = percent(min(part + half, whole - half), whole - half) if whole else "100.00"
        return Decimal(least) <= Decimal(x["percent"]) <= Decimal(most)

    def lies_on(a):
        """The chains with wrapped coins of an asset that was read."""
        return {x["chain"] for x in (a["circulating"] or {"by_chain": []})["by_chain"]}

    def block(s, where, more=frozenset()):
        """Whether the block can be compared with the others."""
        if set(s) != {"value", "by_chain"} or set(s["value"]) != {"usd", "text", "complete", "assets_unpriced"} or any(
                set(x) != {"chain", "value", "percent"} | more or set(x["value"]) != {"usd", "text"} for x in s["by_chain"]):
            bad.append(f"{where}: not the fields of the contract")
            return False
        v, on = s["value"], [x["chain"] for x in s["by_chain"]]
        if type(v["complete"]) is not bool or type(v["assets_unpriced"]) is not int or v["assets_unpriced"] < 0 or not all(
                amount(x) for x in (v, *(x["value"] for x in s["by_chain"]))):
            bad.append(f"{where}: not a dollar amount")
            return False
        if v["complete"] and v["assets_unpriced"]:
            bad.append(f"{where}: complete, and assets are left out")
        if on != [k for k in keys if k in on]:
            bad.append(f"{where}: a chain that is not in the file, or is there twice or out of order")
        if not adds_up(v, [x["value"] for x in s["by_chain"]]):
            bad.append(f"{where}: the chains do not add up to the value")
        if not all(share(x, v) for x in s["by_chain"]):
            bad.append(f"{where}: a percent that does not fit its figures")
        return True

    sound = True
    for c in chains:
        s, where = c["sitting"], f"{c['key']}.sitting"
        lost = c["read_error"] or c["assets"] and all(a["status"] == NOT_READ for a in c["assets"])
        if (s is None) != bool(lost):
            bad.append(f"{where}: null and the reading of the assets do not fit")
        if s is not None:
            fits = block(s, where)
            sound = sound and fits
            if fits and any(x["value"]["text"] == "$0.00" for x in s["by_chain"]):
                bad.append(f"{where}: a chain with nothing on it")
            read = [a for a in c["assets"] if a["status"] != NOT_READ]
            left = sum(a["price"] is None and bool(lies_on(a)) for a in read)
            if fits and (s["value"]["assets_unpriced"] != left or s["value"]["complete"] != (len(read) == len(c["assets"]) and not left)):
                bad.append(f"{where}: what is left out does not fit the assets")
            if fits and {x["chain"] for x in s["by_chain"]} != {k for a in read if a["price"] is not None for k in lies_on(a)}:
                bad.append(f"{where}: not the chains that its assets with a price are on")
    whole, parts = b["sitting"], [c["sitting"] for c in chains if c["sitting"] is not None]
    if (whole is None) != (not parts):
        return bad + ["bridge.sitting: null and the chains do not fit"]
    if whole is None or not block(whole, "bridge.sitting", {"complete"}):
        return bad
    assets = [a for c in chains for a in c["assets"]]
    unread = {c["key"] for c in chains if c["read_error"]} if all(a["status"] != NOT_READ for a in assets) else set(keys)
    not_whole = unread | {k for a in assets if a["status"] != NOT_READ and a["price"] is None for k in lies_on(a)}
    if any(x["complete"] is not (x["chain"] not in not_whole) for x in whole["by_chain"]):
        bad.append("bridge.sitting: complete does not fit the assets on a chain")
    if not sound:
        return bad
    if [x["chain"] for x in whole["by_chain"]] != keys:
        bad.append("bridge.sitting: not every chain of the file")
    if not adds_up(whole["value"], [s["value"] for s in parts]) or not all(
            adds_up(x["value"], [y["value"] for s in parts for y in s["by_chain"] if y["chain"] == x["chain"]]) for x in whole["by_chain"]):
        bad.append("bridge.sitting: not the sum over the chains")
    if whole["value"]["assets_unpriced"] != sum(s["value"]["assets_unpriced"] for s in parts) or whole["value"]["complete"] != (
            len(parts) == len(chains) and all(s["value"]["complete"] for s in parts)):
        bad.append("bridge.sitting: what is left out does not fit the chains")
    return bad


def _faults(doc):
    bad = []

    def fields(x, names, where, added=frozenset()):
        if set(x) - added != set(names):
            bad.append(f"{where}: missing {sorted(set(names) - set(x))}, unknown {sorted(set(x) - set(names) - added)}")

    def values(x, where):
        for k, v in x.items():
            if k.endswith("_value") or k in ("value_completed", "traffic_value_completed"):
                if v is not None and not (isinstance(v.get("usd"), str) and re.fullmatch(r"-?\d+\.\d\d", v["usd"]) and isinstance(v.get("text"), str)
                                          and type(v.get("complete")) is bool and type(v.get("assets_unpriced")) is int):
                    bad.append(f"{where}.{k}: not a dollar amount")
    fields(doc, TOP, "file")
    b, chains = doc["bridge"], doc["chains"]
    fields(b, BRIDGE, "bridge", ADDED)
    values(b, "bridge")
    for k in ("generated", "read_from", "read_to", "valid_until"):
        if doc[k] is not None and not TIME.fullmatch(doc[k]):
            bad.append(f"{k}: not a UTC time")
    if doc["read_to"] and doc["valid_until"] and not 0 < seconds(doc["valid_until"]) - seconds(doc["read_to"]) <= 86400:
        bad.append("valid_until: not within 24 hours after read_to")
    if [c["order"] for c in chains] != list(range(1, len(chains) + 1)) or [c["key"] for c in chains] != list(CHAINS):
        bad.append("chains: not the nine, in order")
    if len({c["badge"] for c in chains}) != len(chains) or not all(re.fullmatch("[A-Z]{1,3}", c["badge"]) for c in chains):
        bad.append("chains: badges")
    if b["chains_total"] != len(chains) or any(b[f"chains_{v}"] != sum(c["verdict"] == v for c in chains) for v in WORST_FIRST):
        bad.append("bridge: the counts of the chains do not fit the list")
    for k in ("assets_total", "assets_within_dust", *(f"assets_{s}" for s in STATES)):
        if b[k] != sum(c[k] for c in chains):
            bad.append(f"bridge.{k}: not the sum over the chains")
    if WORST_FIRST.index(b["verdict"]) > min(WORST_FIRST.index(c["verdict"]) for c in chains):
        bad.append("bridge.verdict: better than the worst chain")
    if b["alarms_count"] != len(doc["alarms"]):
        bad.append("bridge.alarms_count: not the length of the list")
    letter_of = {}
    for a in doc["alarms"]:
        fields(a, ALARM_FIELDS, "alarm")
        if a["chain"] is not None and a["chain"] not in CHAINS:
            bad.append("alarm: a chain that is not in the file")
        if not isinstance(a["plain"], str) or not a["plain"] or a["event"] is not None and type(a["event"]) is not int:
            bad.append("alarm: no sentence, or a transfer that is no number")
        if a["route"] is not None and (set(a["route"]) != {"from", "to"} or not set(a["route"].values()) <= set(CHAINS)):
            bad.append("alarm: a route that is not between two chains of the file")
        if a["reviewed"] is not None and (set(a["reviewed"]) != {"on", "reason"} or not all(isinstance(x, str) for x in a["reviewed"].values())):
            bad.append("alarm: a review without a date and a reason")
        for x in a["txs"]:
            fields(x, TX_FIELDS, "alarm transaction")
            letter_of.setdefault(x["label"], (x["chain"], x["txid"]))
            if x["chain"] not in CHAINS or letter_of[x["label"]] != (x["chain"], x["txid"]):
                bad.append("alarm transaction: a chain that is not in the file, or a letter that stands for two")
    if len(set(letter_of.values())) != len(letter_of):
        bad.append("alarm transaction: one transaction with two letters")
    for c in chains:
        fields(c, CHAIN, c["key"], ADDED)
        values(c, c["key"])
        values(c["traffic"], f"{c['key']}.traffic")
        if c["custody_coin"] is not None and c["custody_coin"] not in [{"name": a["name"], "text": (a["custody"] or {}).get("text")} for a in c["assets"]]:
            bad.append(f"{c['key']}.custody_coin: not the custody of one of its assets")
        if len(c["assets"]) != c["assets_total"] or sum(c[f"assets_{s}"] for s in STATES) != c["assets_total"]:
            bad.append(f"{c['key']}: the counts of the assets do not fit the list")
        found = [VERDICTS[a["status"]] for a in c["assets"]] + (["not_read"] if c["read_error"] else [])
        if c["verdict"] != reserves.worst(found):
            bad.append(f"{c['key']}.verdict: not the worst of its assets")
        for a in c["assets"]:
            fields(a, ASSET, a["key"])
            values(a, a["key"])
            figures = (a["custody"], a["circulating"], a["balance"])
            if a["status"] == NOT_READ and any(figures) or a["status"] != NOT_READ and not all(figures):
                bad.append(f"{a['key']}: figures and status do not fit")
            link = (a["cause"] or {}).get("chart")     # a file from before the field does not have it
            if link is not None and not (isinstance(link, str) and CHART.fullmatch(link)):
                bad.append(f"{a['key']}.cause.chart: not a T-chart of this repository")
            if a["status"] == NOTHING and a["custody"]["text"].strip("0.,"):
                bad.append(f"{a['key']}: nothing bridged, and custody is not zero")
    return bad + sitting_faults(doc)
