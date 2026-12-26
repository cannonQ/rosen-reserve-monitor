"""The dashboard's data file, status.json, from the outputs of one run. It works nothing out about the chains: every amount is copied.

    build(custody, traffic, alarms, now)   -> the file as a dict, in the shape the page reads, schema 1 ("the contract" below)
    faults(doc)                            -> [what does not fit the contract]; empty when it fits

custody   the document of state/custody-by-chain.json (checks/reserves.py), also the one a failed run leaves
traffic   the document of state/traffic-by-chain.json (checks/flows.py), or None when it was not read
alarms    [{"kind", "chain", "asset", "since", "text"}], the open alarms

What is not read is null, never zero. Traffic figures whose event list was read more than VALID_H hours before the end of the chain
reads are left out as not read: the page has no place to show how old they are. A dollar amount without a price is null.

The file is good for VALID_H hours after the chains were read. After that the page shows every chain as not read. The reserve check
itself allows 24 hours, which is the most the page accepts. Here it is shorter, so that a monitor that has stopped is seen the same day.

Worked out here, from figures of the documents and nothing else:
  custody_share        custody in dollars of the chain by that of the bridge, both without the assets that have no price
  by_chain percent     the wrapped tokens on one chain by all of them, from the integers
  traffic values       deposits plus withdrawals of the chain. Both are whole cents, so the sum can be one cent off
  rewards              deposits plus withdrawals, for RSN and for eRSN apart: they are two tokens and are not added up. The two
                       percentages are over the units of both, as in checks/flows.py
No check reads the number of watchers of a chain, so `watchers.count` is null.
"""
import re
from decimal import ROUND_HALF_UP, Decimal

from checks import flows, reserves
from checks.reserves import NOT_READ, NOTHING, SHORT, SHORT_EXPLAINED, UNRESOLVED, VERDICTS, WORST_FIRST, seconds, stamp

VALID_H = 2
CHAINS = {  # in the order of the page: name and badge
    "ergo": ("Ergo", "ERG"), "cardano": ("Cardano", "ADA"), "bitcoin": ("Bitcoin", "BTC"), "bitcoin-runes": ("Bitcoin Runes", "RUN"),
    "ethereum": ("Ethereum", "ETH"), "binance": ("Binance", "BNB"), "doge": ("Doge", "DOG"), "firo": ("Firo", "FIR"),
    "handshake": ("Handshake", "HNS")}
STATES = ("covered", "nothing_bridged", "in_flight", "short", "short_explained", "unresolved", "not_read")
VALUES = ("custody_value", "owed_value", "shortfall_value", "shortfall_explained_value", "shortfall_unexplained_value")
NAMED = ("in_flight", "short", "short_explained", "unresolved", "not_read")
ALARM_FIELDS = ("kind", "chain", "asset", "since", "text")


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


def asset(a):
    out = {"key": a["key"], "name": a["asset"], "decimals": a["decimals"], "status": a["status"], "within_dust": bool(a.get("within_dust")),
           "custody": None, "circulating": None, "pending": None, "balance": None, "balance_if_owed": None, "price": None, "cause": None,
           "custody_value": None, "owed_value": None, "shortfall_value": None}
    if a["status"] == NOT_READ:
        return out
    total = a["circulating"]["ours"]
    on = [(chain, x, x["raw"] * 10 ** (total["decimals"] - x["decimals"])) for chain, x in a["circulating"]["by_chain"].items() if x["raw"]]
    b, price = a["baseline"], a["price"]
    out |= {
        "custody": words(a["custody"]["ours"]),
        "circulating": {"total": words(total), "by_chain": [
            {"chain": chain, "amount": words(x), "percent": percent(raw, total["raw"])} for chain, x, raw in sorted(on, key=lambda o: (-o[2], o[0]))]},
        "pending": {"count": a["pending"]["count"], "amount": words(a["pending"]["amount"]), "oldest_since": a["pending"]["oldest_since"]},
        "balance": words(a["balance"]),
        "balance_if_owed": words(a["unresolved"]["balance_if_owed"]) if a["unresolved"] else None,
        "price": {k: price[k] for k in ("usd", "text", "price_time")} if price["usd"] is not None else None}
    if a["status"] in (SHORT, SHORT_EXPLAINED, UNRESOLVED):
        known = b["cause_established"] if b["cause_established"] in (True, "partly") else False
        out["cause"] = {"established": known, "text": b["reason"] or "No cause is on record."}
    return out | {k: value(a[k]) for k in ("custody_value", "owed_value", "shortfall_value")}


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
        known = a["status"] == SHORT_EXPLAINED
        L.append(f"{a['asset']} is short by {short_by(a)}. The cause is " + ("established." if known else
                 "partly established." if a["baseline"]["cause_established"] == "partly" else "not established."))
    for a in c["native_assets"]:
        if a.get("fall_not_checked"):
            part = a["fall_not_checked"]["amount"]["text"]
            L.append(f"{a['asset']}: a further {part} may be a payout in flight and is not checked." if a["status"] in (SHORT, SHORT_EXPLAINED) else
                     f"The {a['asset']} balance is {part} lower. That may be a payout in flight and is not checked.")
    if c["verdict"] == "unresolved":
        L.append("Covered on today's figures.")
    L += [f"{a['asset']} is {a['unresolved']['text']}." for a in of(UNRESOLVED)]
    if c["assets_not_read"]:
        L.append(f"Not read: {', '.join(c['assets_not_read_names'])}.")
    if c["assets_in_flight"]:
        L.append(f"Covered, with transfers in flight: {', '.join(c['assets_in_flight_names'])}.")
    n, total = c["assets_covered"], c["assets_total"]
    if n:
        L.append(f"All {total} assets are covered." if n == total > 1 else "Covered." if total == 1 else f"{n} of {total} assets are covered.")
    if c["assets_within_dust"]:
        L.append(f"Short by dust, and counted as covered: {c['assets_within_dust']}.")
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
    return out | {"custody_share": share and {"percent": share}, "pending_count": c["pending_count"], "pending_oldest_since": c["pending_oldest_since"],
                  "read_error": c["read_error"], "watchers": {"count": None, "source": "not read"}, "traffic": traffic_of(key, traffic),
                  "rewards": rewards_of(key, traffic), "assets": [asset(a) for a in assets]}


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
        "alarms_count": len(alarms)}
    return {"schema": 1, "sample": False, "generated": stamp(now), "read_from": read_from, "read_to": read_to,
            "valid_until": read_to and stamp(seconds(read_to) + VALID_H * 3600), "worst_first": list(WORST_FIRST), "bridge": bridge,
            "alarms": [{k: a[k] for k in ALARM_FIELDS} for a in alarms],
            "chains": [chain_block(i, k, custody["chains"][k], (b["custody_value"] or {}).get("usd"), traffic) for i, k in enumerate(CHAINS, 1)]}


# ---------------------------------------------------------------- the contract, as a check

TOP = ("schema", "sample", "generated", "read_from", "read_to", "valid_until", "worst_first", "bridge", "alarms", "chains")
BRIDGE = ("verdict", "chains_total", *(f"chains_{v}" for v in WORST_FIRST), "assets_total", *(f"assets_{s}" for s in STATES), "assets_within_dust",
          "pending_count", *VALUES, "unresolved_balance_if_owed_value", "pending_overdue", "transfers_completed", "traffic_value_completed", "alarms_count")
CHAIN = ("order", "key", "name", "badge", "verdict", "verdict_line", "assets_total", *(f"assets_{s}" for s in STATES), "assets_within_dust",
         *(f"assets_{s}_names" for s in NAMED), "custody_value", "custody_share", "owed_value", "shortfall_value", "shortfall_explained_value",
         "shortfall_unexplained_value", "pending_count", "pending_oldest_since", "read_error", "watchers", "traffic", "rewards", "assets")
ASSET = ("key", "name", "decimals", "status", "within_dust", "custody", "circulating", "pending", "balance", "balance_if_owed", "price", "cause",
         "custody_value", "owed_value", "shortfall_value")
TIME = re.compile(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ")


def faults(doc):
    """Every way in which the file does not fit the contract, or contradicts itself. A missing field ends the check."""
    try:
        return _faults(doc)
    except (KeyError, TypeError, AttributeError, ValueError) as e:
        return [f"file: {type(e).__name__}: {e}"]


def _faults(doc):
    bad = []

    def fields(x, names, where):
        if set(x) != set(names):
            bad.append(f"{where}: missing {sorted(set(names) - set(x))}, unknown {sorted(set(x) - set(names))}")

    def values(x, where):
        for k, v in x.items():
            if k.endswith("_value") or k in ("value_completed", "traffic_value_completed"):
                if v is not None and not (isinstance(v.get("usd"), str) and re.fullmatch(r"-?\d+\.\d\d", v["usd"]) and isinstance(v.get("text"), str)
                                          and type(v.get("complete")) is bool and type(v.get("assets_unpriced")) is int):
                    bad.append(f"{where}.{k}: not a dollar amount")
    fields(doc, TOP, "file")
    b, chains = doc["bridge"], doc["chains"]
    fields(b, BRIDGE, "bridge")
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
    for a in doc["alarms"]:
        fields(a, ALARM_FIELDS, "alarm")
        if a["chain"] is not None and a["chain"] not in CHAINS:
            bad.append("alarm: a chain that is not in the file")
    for c in chains:
        fields(c, CHAIN, c["key"])
        values(c, c["key"])
        values(c["traffic"], f"{c['key']}.traffic")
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
            if a["status"] == NOTHING and a["custody"]["text"].strip("0.,"):
                bad.append(f"{a['key']}: nothing bridged, and custody is not zero")
    return bad
