"""The dashboard's data file, status.json, from the outputs of one run. It works nothing out about the chains: every amount is copied.

    build(custody, traffic, alarms, now, watchers)
                                           -> the file as a dict, in the shape the page reads, schema 1 ("the contract" below)
    faults(doc)                            -> [what does not fit the contract]; empty when it fits
    transfer_faults(block)                 -> the same for the block `recent_transfers` alone

custody   the document of state/custody-by-chain.json (checks/reserves.py), also the one a failed run leaves
traffic   the document of state/traffic-by-chain.json (checks/flows.py), or None when it was not read
watchers  the document of state/watchers.json (checks/watchers.py), or None when it was not read
alarms    the open alarms, each with the fields of ALARM_FIELDS. The words of `plain` and the letters in `txs` come from checks/plain.py

What is not read is null, never zero. Traffic figures whose event list was read more than VALID_H hours before the end of the chain
reads are left out as not read: the page has no place to show how old they are. A dollar amount without a price is null.

The file is good for VALID_H hours after the chains were read. After that the page shows every chain as not read. The reserve check
itself allows 24 hours, which is the most the page accepts. Here it is shorter, so that a monitor that has stopped is seen the same day.

Worked out here, from figures of the documents and nothing else:
  custody_share        custody in dollars of the chain by that of the bridge, both without the assets that have no price
  by_chain percent     the wrapped tokens on one chain by all of them, from the integers
  short                beside the `text` of every amount of a coin: the figure a reader sees, by short_figure(). The page shows it and has `text`,
                       the exact one, under the pointer. The sentences here have the short figures too, and two different amounts that one
                       sentence compares never read alike: short_pair(). The price of a coin has a `short` as well, by short_price()
  sitting              where the wrapped coins are, in dollars: the wrapped amount of each asset on each chain (chain reads: token supply less
                       bridge-held balances, as in `circulating`) times the price of that asset in the same document. That is the price behind
                       `custody_value`. As there, exact figures are added up and each total is rounded once, so the parts can be a cent off.
                       In the bridge each chain also has `complete`: false when something that is not in its figure is there, or could be
  traffic values       deposits plus withdrawals of the chain. Both are whole cents, so the sum can be one cent off
  rewards              deposits plus withdrawals, for RSN and for eRSN apart: they are two tokens and are not added up. The two
                       percentages are over the units of both, as in checks/flows.py
  cause.chart          the T-chart that the evidence of the baseline names, as a path in this repository. The evidence and nothing else: not the reason
The coin a chain has of its own, for `custody_coin`, is the asset of that chain whose token id is that of payouts.NATIVE. Bitcoin Runes has none.

The watchers, `watchers` of a chain. Null where they were not read, with the reason in `read_error`:
  count                how many are registered. A file from before 2026-12-28 has null here, and only this field and `source`
  permits              the RWT of all of them, 1 RSN each
  locked               the RSN and ERG collateral and the RSN paid for the permits, and `value` in dollars, with the prices of RSN and ERG that the reserve
                       check read in the same run. They are in `bridge.watchers.prices`. Without one of them the value is a minimum, without both null
  list                 WATCHER_ROW for each watcher, most permits first. Amounts exact, without separators. The dollars are null when a price is missing
Locked by watchers is not held by the bridge and not owed by it: no figure of custody, of what is owed or of a shortfall has any of it.
`bridge.watchers` has the sums over the chains that were read, and how many those are, and the same `release_note` as every chain.

The recent transfers, `recent_transfers` beside `alarms`: how long each has waited to be paid, from checks/late.py, which has the rules. checks/run.py puts the block in.
A file from before it does not have it. It is no alarm and no figure of the bridge or of a chain has anything of it. When it was not read, `read_error` says why and
everything that was to be read is null.
  counts               one row for each chain, with two sets: `from` for the transfers sent from it, `to` for those to be received on it. Each transfer is in the `from` of one chain
                       and the `to` of another. A set has how many of those deposited in the last `window_hours` hours are active, slow, processed or not_read. `processed_late` are
                       the processed ones that took more than `late_after_hours` hours, `slow_older` slow ones deposited before the window. A stopped transfer is in no set.
                       payouts_checked is false where nobody could look for payouts on this chain: the transfers to it are then not_read
                       A transfer deposited before the window and paid within it is in `transfers` and in no count
  triggers_read        false when the run had no trigger table to look in, or the table ends more than two hours before the reading: a `trigger` that is null
                       then does not say that there is none
  transfers            TRANSFER for each, newest deposit first. An amount has `text`, `short`, `raw` (the integer, as text) and `decimals`. `amount` is what was sent, in units of the
                       chain it was sent from, `due` what is to be paid, in units of the receiving chain. `hours` is `seconds` with one decimal, cut
                       `maybe_paid` is true when a payout was seen that does not count as paid: not confirmed yet, matched by recipient and amount only, or named by Rosen's list alone. `note` says which
                       In `hot_wallet`, `fee.needs` is the chain fee alone and `fee.with_payouts` the coin that goes out with the payouts of a token. The wallet must hold both, and
                       `fee.enough` is judged on their sum. with_payouts is null where the coin itself is paid out (`on_top`): the fee is then judged on what is left after `token.needs`,
                       which has the coin that goes out with older unpaid payouts of tokens too. `older_unpaid` are the older unpaid transfers in the same token, `fee.older_unpaid`
                       those in any token whose coin is counted. `wallet_was_read` is false only when the finding is `not read` because the wallet itself was not read
                       `reports` is null beside a trigger. Without one `count` is how many watchers have a report on Ergo that stands, null when that was not read, when
                       one took its report back and no other one of it is seen to stand by the last block of the table, or when a report that was taken back is no longer in the
                       table, `at` the time of the last block it was counted to, null when `count` is, and `needed` how many the sending chain asks for, null when
                       that is not known. A file from before it has it in no transfer
  left_out             rows of the Rosen list that could not be used, with the reason
"""
import json
import re
from decimal import ROUND_HALF_UP, Decimal, localcontext

from checks import flows, payouts, reserves, watchers as watch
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
CARD_MAX = 66       # characters of card_line: what two lines of the narrowest card hold, also in capitals. The page has the same number
BALANCED = ("covered", "in_flight", "short_explained")      # the verdicts whose stamp says it all on a card
NOT_CHECKED = "may be a payout in flight and is not checked."        # how verdict_line ends on a fall that was not checked
UNREAD_CHAIN = "Not read. This chain could not be checked."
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


def printed(text):
    """The integer and the decimals behind the full text of an amount. The inverse of reserves.text, so nothing is lost."""
    whole, _, part = text.replace(",", "").partition(".")
    return {"raw": int(whole + part), "decimals": len(part)}


def short_figure(x):
    """The size of an amount for a reader, without its sign, rounded half up from the integer: one decimal from 10 on, four below. Which of the
    two is decided on the rounded figure, so 9.99995 is 10.0. Zero is 0.0, and anything else that four decimals would show as zero says so.
    Every amount of a coin on the page is made here, but for those of history.json, which the page shortens by the same rule."""
    x = printed(x["text"])
    raw, one = abs(x["raw"]), 10 ** x["decimals"]
    at = lambda places: (2 * raw * 10 ** places + one) // (2 * one)
    if not raw:
        return "0.0"
    if at(4) >= 100_000:
        return reserves.text(at(1), 1)
    return reserves.text(at(4), 4) if at(4) else "less than 0.0001"


def short_text(x):
    """The same with its sign, for a cell of a table."""
    return ("-" if printed(x["text"])["raw"] < 0 else "") + short_figure(x).replace("less than ", "<")


def short_words(text):
    """A text with several full figures, as the rewards have it, with each of them short."""
    return re.sub(r"\d[\d,]*(?:\.\d+)?", lambda m: short_text({"text": m[0]}), text)


def short_pair(x, y):
    """The sizes of two amounts that one sentence compares. They are the short figures, unless the amounts differ and those do not: then both have the
    fewest decimals at which they differ and neither reads as zero. Zeros after the fourth decimal are left off."""
    said, a, b = (short_figure(x), short_figure(y)), printed(x["text"]), printed(y["text"])
    most = max(a["decimals"], b["decimals"])
    a, b = (abs(v["raw"]) * 10 ** (most - v["decimals"]) for v in (a, b))
    if a == b or said[0] != said[1]:
        return said
    places, one = len(said[0].partition(".")[2]), 10 ** most
    while True:
        places += 1
        p, q = ((2 * v * 10 ** places + one) // (2 * one) for v in (a, b))
        if p != q and p and q:
            return tuple(re.sub(r"(\.\d{4}\d*?)0+$", r"\1", reserves.text(v, places)) for v in (p, q))


def adds_up(total, *parts):
    """Whether a reader who adds up the short figures of the parts gets that of the total. "less than 0.0001" adds nothing."""
    size = lambda x: Decimal(0) if short_figure(x).startswith("less") else Decimal(short_figure(x).replace(",", ""))
    return exact(lambda: sum(map(size, parts), Decimal(0))) == size(total)


def short_price(usd):
    """The price of one coin in dollars for a reader, from the exact one, rounded half up: four decimals under 10 dollars, two from there on. Which of the
    two is decided on the rounded figure. A price that four decimals would show as zero says so. It goes from text to Decimal and is never a float."""
    with localcontext() as c:
        c.prec = 200
        usd = Decimal(str(usd))
        at = lambda places: usd.quantize(Decimal(places), rounding=ROUND_HALF_UP)
        if at("0.0001") >= 10:
            return f"${at('0.01'):,f}"
        return "less than $0.0001" if usd and not at("0.0001") else f"${at('0.0001'):,f}"


def words(x):
    """The `text` of an amount and its short form, alone."""
    return None if x is None else {"text": x["text"], "short": short_text(x)}


def chart(evidence):
    """The one T-chart that the evidence names, or None. None too when it names two different ones."""
    text = str(evidence or "")
    named = set(CHART.findall(text))
    return named.pop() if len(named) == 1 and CHART_ALONE.search(text) else None


def held_if_owed(a):
    """The deposits taken in and not paid out of a coin that is "short, explained" and holds more than dust of them, else None."""
    held = a["taken_in_not_paid_out"] if a["status"] == SHORT_EXPLAINED else None
    return held if held and held["amount"]["raw"] > a["dust"]["raw"] else None


def owed_events(a):
    """The numbers of the deposits behind `balance_if_owed`, in order, or None when the coin has no such figure."""
    if a["unresolved"]:
        return sorted(a["unresolved"]["event_ids"])
    held = held_if_owed(a)
    return sorted(x["id"] for x in held["events"] if x["in_custody"] is not False) if held else None


def asset(a):
    out = {"key": a["key"], "name": a["asset"], "decimals": a["decimals"], "status": a["status"], "within_dust": bool(a.get("within_dust")),
           "custody": None, "circulating": None, "pending": None, "balance": None, "balance_if_owed": None, "owed_events": None, "price": None, "cause": None,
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
        "owed_events": owed_events(a),
        "price": {k: price[k] for k in ("usd", "text", "price_time")} | {"short": short_price(price["usd"])} if price["usd"] is not None else None}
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


def status_balance(a):
    """What the status is taken from: today's balance, or the baseline balance while an unexplained rise stands. A fall that may be a payout in
    flight and was not checked is not in it."""
    open_ = a.get("fall_not_checked")
    return a["baseline"]["balance"] if a["unexplained_rise"] else open_["status_balance"] if open_ else a["balance"]


def sentences(c):
    """What there is to say about a chain, worst first: ([what is off], [what is balanced, in flight or not bridged, and how many])."""
    if c["read_error"]:
        return [], []
    of = lambda *states: [a for a in c["native_assets"] if a["status"] in states]
    L = []
    for a in of(SHORT, SHORT_EXPLAINED):
        L.append(f"{a['asset']} is balanced once tx fees of {short_figure(status_balance(a))} are counted." if a["status"] == SHORT_EXPLAINED else
                 f"{a['asset']} is short by {short_figure(status_balance(a))}. The cause " + (
                     "on file may not explain all of it." if a["baseline"]["cause_established"] is True else
                     "is partly established." if a["baseline"]["cause_established"] == "partly" else "is not established."))
        if a["unexplained_rise"]:
            now = a["balance"]
            today = printed(now["text"])["raw"]
            today = f"{short_figure(now)} {'below' if today < 0 else 'above'} what is owed" if today else "balanced"
            L.append(f"That is the figure of the baseline. Today {a['asset']} is {today}, after a rise that is not explained.")
        held = held_if_owed(a)
        if held:
            # the total is the one figure of the sheet too. While an unexplained rise stands it is not the tx fees and the deposits added up
            ids = [str(i) for i in owed_events(a)]
            total, tail = held["balance_if_owed"], "."
            said = short_figure(total)
            # the tail is left off when its figure and that of the tx fees do not add up to the total as they are printed
            if not a["unexplained_rise"] and adds_up(total, status_balance(a), held["amount"]):
                said, part = short_pair(total, held["amount"])
                tail = f": {part} beyond the tx fees."
            if not a["unexplained_rise"] or total["raw"] < 0:
                L.append(f"If {'event' if len(ids) == 1 else 'events'} {', '.join(ids)} {'is' if len(ids) == 1 else 'are'} owed, "
                         f"{a['asset']} is {said} below what is owed{tail}")
    for a in c["native_assets"]:
        if a.get("fall_not_checked"):
            part = short_figure(a["fall_not_checked"]["amount"])
            L.append(f"{a['asset']}: {part + ' more' if part.startswith('less') else 'a further ' + part} {NOT_CHECKED}" if a["status"] in (SHORT, SHORT_EXPLAINED) else
                     f"The {a['asset']} balance is {part} lower. That {NOT_CHECKED}")
    if c["verdict"] == "unresolved":
        names = [a["asset"] for a in of(UNRESOLVED)]
        L.append(f"{', '.join(names)} {'is' if len(names) == 1 else 'are'} balanced on today's figures.")
    for a in of(UNRESOLVED):
        ids = owed_events(a)
        L.append(f"{a['asset']} is short {short_figure(a['unresolved']['balance_if_owed'])} if {'event' if len(ids) == 1 else 'events'} "
                 f"{', '.join(map(str, ids))} {'is' if len(ids) == 1 else 'are'} owed.")
    if c["assets_not_read"]:
        L.append(f"Not read: {', '.join(c['assets_not_read_names'])}.")
    off, L = L, []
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
    return off, L


def verdict_line(c):
    """All of it, for the chain's own page."""
    off, rest = sentences(c)
    return " ".join(off + rest) or UNREAD_CHAIN


def assets_text(n):
    return f"{n} asset" + ("" if n == 1 else "s")


def one_line(said):
    """Names come from outside. A line break in one is a space here."""
    return " ".join(said.split())


def coin_name(name):
    """The name of a coin in the text of a card."""
    return one_line(name) or "a coin"


def card_sentences(c, by_number, lead):
    """What is off on a chain, worst first, in short sentences: [(sentence, how many things it is about)]. A cause, or where the balance is today,
    is 0: it goes with the sentence before it. Coins that are balanced once tx fees are counted are not off and are not here.
    by_number: name up to three deposits by number and up to three coins not read by name, else give the count.
    lead: say first that an unresolved chain is balanced today. The order is WORST_FIRST, so what is cut off is never the reason for the stamp."""
    of = lambda state: [a for a in c["native_assets"] if a["status"] == state]
    L = []
    for a in of(SHORT):
        if a["unexplained_rise"]:
            now, today = a["balance"], printed(a["balance"]["text"])["raw"]
            L += [(f"Short {short_figure(status_balance(a))} {coin_name(a['asset'])} by the baseline.", 1), (
                f"Today {short_figure(now)} {'below' if today < 0 else 'above'} what is owed." if today else "Today balanced.", 0)]
        else:
            known = a["baseline"]["cause_established"]
            L += [(f"Short {short_figure(status_balance(a))} {coin_name(a['asset'])}.", 1),
                  ("Cause on file may not explain all." if known is True else "Cause partly established." if known == "partly" else "Cause not established.", 0)]
    # the two halves are one sentence for the cut: "Balanced today." alone would look better than the stamp
    first = "Balanced today. " if lead and c["verdict"] == "unresolved" and not c["assets_not_read"] else ""
    for a in of(UNRESOLVED):
        ids = owed_events(a)
        one = len(ids) == 1
        which = f"{'event' if one else 'events'} {', '.join(map(str, ids))}" if by_number and len(ids) <= 3 else f"{len(ids)} deposit{'' if one else 's'}"
        L.append((f"{first}Short {short_figure(a['unresolved']['balance_if_owed'])} {coin_name(a['asset'])} if {which} {'is' if one else 'are'} owed.", 1))
        first = ""
    if c["assets_not_read"]:
        names, n = [coin_name(x) for x in c["assets_not_read_names"]], c["assets_not_read"]
        L.append((f"Not read: {', '.join(names) if by_number and n <= 3 else assets_text(n)}.", n))
    for a in c["native_assets"]:
        if a.get("fall_not_checked"):
            part = f"{short_figure(a['fall_not_checked']['amount'])} {coin_name(a['asset'])}"
            L.append((f"Not checked: {part} further down, may be a payout." if a["status"] in (SHORT, SHORT_EXPLAINED) else
                      f"Not checked: {part} lower, may be a payout.", 1))
    return L


def card_line(c):
    """The short text for the card on the front page. Empty when the stamp says balanced, whatever the kind, unless a fall was not checked: the
    chain's own page has the rest. At most CARD_MAX characters, which is two lines of a card, in whole sentences. What does not fit is counted:
    "2 more, see the page." When only what goes with the last sentence is left out, there is no number: "See the page.\""""
    if c["read_error"]:
        return verdict_line(c)
    ways = [card_sentences(c, by_number, lead) for lead in (True, False) for by_number in (True, False)]
    if not ways[0]:
        return "" if c["verdict"] in BALANCED else verdict_line(c)
    for L in ways:
        line = " ".join(said for said, _ in L)
        if len(line) <= CARD_MAX:
            return one_line(line)
    cut = []
    for L in ways:
        for n in range(1, len(L)):
            left = sum(k for _, k in L[n:])
            line = " ".join([said for said, _ in L[:n]] + [f"{left} more, see the page." if left else "See the page."])
            if len(line) <= CARD_MAX:
                cut.append((n, line))
    if cut:
        return one_line(max(cut, key=lambda x: x[0])[1])
    # the first sentence alone is too long, by the name of its coin
    what, n = {"short": ("Short", c["assets_short"]), "unresolved": ("Short if deposits are owed", c["assets_unresolved"])}.get(
        c["verdict"], ("Not checked", sum(bool(a.get("fall_not_checked")) for a in c["native_assets"])))
    others = sum(k for _, k in ways[0]) - n
    return f"{what}: {assets_text(n)}. {f'{others} more. ' if others else ''}See the page."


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
        who: {"text": x, "short": short_words(x)} for who in ("watchers", "guards")
        for x in [some + (" + ".join(f"{flows.units(p[who], 3)} {t}" for t, p in paid.items()) or "0")]} | {
        "watchers_percent": share("watchers"), "guards_percent": share("guards")}


# ---------------------------------------------------------------- the watchers

WATCHER_ROW = ("id", "permits", "reports_allowed", "rsn_locked", "erg_locked", "usd")
WATCHER_NEW = ("must_agree", "reports_allowed", "permits", "locked", "read_error", "release_note", "list")     # not in a file from before them
LOCKED = {"rsn_collateral": 3, "erg_collateral": 9, "rsn_for_permits": 3}       # with the decimals of each
NOT_ASKED = "The watchers were not read in this run."
NOT_SHOWN = "Not shown, because this run has no reading of the reserves."


def worth_of(rsn, erg, prices):
    """Dollars of raw RSN and ERG, with what has no price left out: {"usd", "text", "complete", "assets_unpriced"}, or None when nothing has one."""
    parts = [(raw, dec, prices[coin]) for coin, raw, dec in (("RSN", rsn, 3), ("ERG", erg, 9)) if raw]
    lost = sum(p is None for *_, p in parts)
    if parts and lost == len(parts):
        return None
    total = exact(lambda: sum((worth(raw, dec, Decimal(p)) for raw, dec, p in parts if p is not None), Decimal(0)))
    return value(usd_doc(total) | {"complete": not lost, "assets_unpriced": lost})


def whole_dollars(rsn, erg, prices):
    """The same in whole dollars, for a sentence. None when it has no price."""
    if worth_of(rsn, erg, prices) is None:
        return None
    total = exact(lambda: sum((worth(raw, dec, Decimal(prices[coin])) for coin, raw, dec in (("RSN", rsn, 3), ("ERG", erg, 9)) if prices[coin] is not None), Decimal(0)))
    with localcontext() as c:
        c.prec = 200
        dollars = total.quantize(Decimal(1), rounding=ROUND_HALF_UP)
    return "less than $1" if total and not dollars else f"${dollars:,f}"


def plain_amount(raw, dec):
    """An exact amount without separators and without zeros at its end."""
    whole, _, part = reserves.text(raw, dec).replace(",", "").partition(".")
    return whole + ("." + part.rstrip("0") if part.rstrip("0") else "")


def coin_price(custody, key):
    """The price of a coin as the reserve check of this run read it, or None."""
    a = next((a for c in custody["chains"].values() for a in c["native_assets"] if a["key"] == key), None)
    return ((a or {}).get("price") or {}).get("usd")


def watchers_of(chain, doc, prices, why=NOT_ASKED):
    """The block `watchers` of one chain. why: the reason when there is no document."""
    c = doc and doc["chains"][chain]
    if c is None or c["read_error"] is not None:
        return {"count": None, "source": "not read"} | dict.fromkeys(WATCHER_NEW) | {
            "read_error": f"{c['read_error'][:1].upper()}{c['read_error'][1:]}." if c else why, "release_note": doc and watch.release_note(doc)}
    amount = lambda raw, dec: words({"text": reserves.text(raw, dec)})
    rows = []
    for name, permits, reports, rsn, erg in c["list"]:
        v = worth_of(rsn + permits, erg, prices)
        rows.append([name, plain_amount(permits, 3), reports, plain_amount(rsn + permits, 3), plain_amount(erg, 9), v["usd"] if v and v["complete"] else None])
    return {"count": c["watchers"], "source": f"Ergo, repo box of the chain, block {doc['blocks'][0]}", "must_agree": c["must_agree"], "reports_allowed": c["reports_allowed"],
            "permits": amount(c["permits"], 3), "locked": {k: amount(c[k], dec) for k, dec in LOCKED.items()} | {
                "value": worth_of(c["rsn_collateral"] + c["rsn_for_permits"], c["erg_collateral"], prices)},
            "read_error": None, "release_note": watch.release_note(doc), "list": rows}


def watchers_in_all(doc, prices):
    """The block `watchers` of the bridge: the sums over the chains that were read."""
    read = [c for c in doc["chains"].values() if c["read_error"] is None] if doc else []
    out = {"registrations": None, "chains_read": len(read), "chains_total": len(CHAINS), "source": "not read", "rsn": None, "erg": None, "value": None, "value_whole": None, "prices": prices,
           "release_note": doc and watch.release_note(doc)}
    if not read:
        return out
    rsn, erg = sum(c["rsn_collateral"] + c["rsn_for_permits"] for c in read), sum(c["erg_collateral"] for c in read)
    return out | {"registrations": sum(c["watchers"] for c in read),
                  "source": f"Ergo, one repo box for each chain and one collateral box for each watcher, blocks {doc['blocks'][0]} to {doc['blocks'][1]}, from {doc['source']}",
                  "rsn": words({"text": reserves.text(rsn, 3)}), "erg": words({"text": reserves.text(erg, 9)}), "value": worth_of(rsn, erg, prices), "value_whole": whole_dollars(rsn, erg, prices)}


def lay(doc):
    """The text of status.json: indented as every file of the monitor, with one line for each watcher and for each recent transfer."""
    rows, chains = [], []
    for c in doc["chains"]:
        kept = c["watchers"].get("list")
        if kept:
            c = c | {"watchers": c["watchers"] | {"list": [f"\x00{len(rows) + i}\x00" for i in range(len(kept))]}}
            rows += kept
        chains.append(c)
    recent = doc.get("recent_transfers")
    if recent and recent["transfers"]:
        recent = recent | {"transfers": [f"\x00{len(rows) + i}\x00" for i in range(len(recent["transfers"]))]}
        rows += doc["recent_transfers"]["transfers"]
    text = json.dumps(doc | {"chains": chains} | ({"recent_transfers": recent} if recent else {}), indent=1, ensure_ascii=False)
    text = re.sub(r'"\\u0000(\d+)\\u0000"', lambda m: json.dumps(rows[int(m[1])], separators=(",", ":"), ensure_ascii=False) if int(m[1]) < len(rows) else m[0], text)
    # a text from outside could look like the mark of a row
    return text if json.loads(text) == json.loads(json.dumps(doc)) else json.dumps(doc, indent=1, ensure_ascii=False)


def chain_block(order, key, c, bridge_usd, traffic, watchers=None, prices=None, why=NOT_ASKED):
    usd = (c["custody_value"] or {}).get("usd")
    # a run that failed as a whole leaves the names of the assets and nothing else
    assets = c["native_assets"] or [{"key": f"{key}:{name}", "asset": name, "decimals": None, "status": NOT_READ} for name in c["assets_not_read_names"]]
    out = {"order": order, "key": key, "name": CHAINS[key][0], "badge": CHAINS[key][1], "verdict": c["verdict"], "verdict_line": verdict_line(c),
           "card_line": card_line(c),
           "assets_total": c["assets_total"]} | {f"assets_{s}": c[f"assets_{s}"] for s in STATES} | {"assets_within_dust": c["assets_within_dust"]}
    out |= {f"assets_{s}_names": c[f"assets_{s}_names"] for s in NAMED} | {k: value(c[k]) for k in VALUES}
    share = percent(usd, bridge_usd) if usd is not None and bridge_usd is not None and Decimal(bridge_usd) and not c["read_error"] else None
    return out | {"custody_coin": own_coin(key, c), "custody_share": share and {"percent": share}, "sitting": sitting([wrapped_worth(c)]),
                  "pending_count": c["pending_count"], "pending_oldest_since": c["pending_oldest_since"],
                  "read_error": c["read_error"], "watchers": watchers_of(key, watchers, prices, why), "traffic": traffic_of(key, traffic),
                  "rewards": rewards_of(key, traffic), "assets": [asset(a) for a in assets]}


def own_coin(key, c):
    """How much of the chain's own coin the bridge holds there, or None when it has none in the list or it was not read."""
    a = next((a for a in c["native_assets"] if a["token_id"] == payouts.NATIVE[key]), None)
    return None if a is None or c["read_error"] or a["status"] == NOT_READ else {"name": a["asset"], **words(a["custody"]["ours"])}


def traffic_age(traffic, read_to):
    """Seconds from the read of the event list behind the traffic figures to the end of the chain reads."""
    return seconds(read_to) - seconds(traffic["sources"]["events"]["read_from"])


def build(custody, traffic, alarms, now, watchers=None):
    b = custody["bridge"]
    read_from, read_to = b["read_from"], b["read_to"]
    if traffic is not None and (read_to is None or traffic_age(traffic, read_to) > VALID_H * 3600):
        traffic = None
    why = NOT_ASKED
    if read_to is None and watchers is not None:    # a file without the time of a reading has no figures
        watchers, why = None, NOT_SHOWN
    prices = {coin: coin_price(custody, f"ergo:{coin}") for coin in ("RSN", "ERG")}
    late = b["pending_overdue"]
    total = traffic and traffic["total"]["traffic"]
    bridge = {"verdict": b["verdict"], "chains_total": b["chains_total"]} | {f"chains_{v}": b[f"chains_{v}"] for v in WORST_FIRST} | {
        "assets_total": b["assets_total"]} | {f"assets_{s}": b[f"assets_{s}"] for s in STATES} | {
        "assets_within_dust": b["assets_within_dust"], "pending_count": b["pending_count"]} | {k: value(b[k]) for k in VALUES} | {
        "unresolved_balance_if_owed_value": value(b["unresolved_balance_if_owed_value"]),
        "pending_overdue": late and {"count": late["count"], "limit_hours": late["limit_hours"]},
        "transfers_completed": total and total["count"]["completed"],
        "traffic_value_completed": total and traffic_value(total["value_completed"]),
        "alarms_count": len(alarms), "sitting": sitting([wrapped_worth(custody["chains"][k]) for k in CHAINS], custody["chains"]),
        "watchers": watchers_in_all(watchers, prices)}
    return {"schema": 1, "sample": False, "generated": stamp(now), "read_from": read_from, "read_to": read_to,
            "valid_until": read_to and stamp(seconds(read_to) + VALID_H * 3600), "worst_first": list(WORST_FIRST), "bridge": bridge,
            "alarms": [{k: a[k] for k in ALARM_FIELDS} for a in alarms],
            "chains": [chain_block(i, k, custody["chains"][k], (b["custody_value"] or {}).get("usd"), traffic, watchers, prices, why) for i, k in enumerate(CHAINS, 1)]}


# ---------------------------------------------------------------- the contract, as a check

TOP = ("schema", "sample", "generated", "read_from", "read_to", "valid_until", "worst_first", "bridge", "alarms", "chains")
BRIDGE = ("verdict", "chains_total", *(f"chains_{v}" for v in WORST_FIRST), "assets_total", *(f"assets_{s}" for s in STATES), "assets_within_dust",
          "pending_count", *VALUES, "unresolved_balance_if_owed_value", "pending_overdue", "transfers_completed", "traffic_value_completed", "alarms_count")
CHAIN = ("order", "key", "name", "badge", "verdict", "verdict_line", "assets_total", *(f"assets_{s}" for s in STATES), "assets_within_dust",
         *(f"assets_{s}_names" for s in NAMED), "custody_value", "custody_coin", "custody_share", "owed_value", "shortfall_value", "shortfall_explained_value",
         "shortfall_unexplained_value", "pending_count", "pending_oldest_since", "read_error", "watchers", "traffic", "rewards", "assets")
ASSET = ("key", "name", "decimals", "status", "within_dust", "custody", "circulating", "pending", "balance", "balance_if_owed", "price", "cause",
         "custody_value", "owed_value", "shortfall_value")
ADDED_TOP = {"recent_transfers"}        # a file from before it does not have it
ADDED = {"sitting"}     # in the bridge and in every chain; a file from before it has it in none of them
ADDED_CHAIN = ADDED | {"card_line"}     # in every chain; a file from before it has it in none of them
ADDED_BRIDGE = ADDED | {"watchers"}     # in the bridge; a file from before it does not have it, and no chain of that file has WATCHER_NEW
BRIDGE_WATCHERS = ("registrations", "chains_read", "chains_total", "source", "rsn", "erg", "value", "value_whole", "prices", "release_note")
ADDED_ASSET = {"owed_events"}           # in every asset, likewise. The `short` of a price is in every price, likewise
TRANSFER_STATES = ("active", "slow", "processed", "stopped", "not_read")
WAYS = ("from", "to")
TRANSFER_COUNTS = ("active", "slow", "processed", "processed_late", "not_read", "slow_older")
TRANSFERS = ("read_error", "late_after_hours", "window_hours", "payouts_read", "wallets_read", "list_read", "triggers_read", "sources", "counts", "transfers", "left_out")
TRANSFER = ("event", "event_id", "from", "to", "token", "amount", "due", "deposit", "trigger", "payout", "state", "seconds", "hours", "note", "maybe_paid", "hot_wallet")
ADDED_TRANSFER = {"reports"}            # in every transfer; a file from before it has it in none of them
HOT_WALLET = ("finding", "address", "token", "fee", "older_unpaid", "wallet_read", "wallet_was_read", "payouts_read", "source", "note")
FINDINGS = ("enough", "not enough", "fee not known", "not read")
TIME = re.compile(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ")


def card_fault(c):
    """What is wrong with the short text of a card, or None. Under a stamp that says balanced it is empty, unless verdict_line tells of a fall that
    was not checked. Under any other it starts with what the stamp stands for, and with a coin of that state. Its first figure is one of verdict_line,
    and a number of assets in its place is that of the file."""
    line, figure = c["card_line"], r"(?P<figure>(?:less than )?\d[\d,]*\.\d+)"
    if not isinstance(line, str) or len(line) > CARD_MAX or line and (not line.strip() or line.splitlines() != [line]):
        return f"not one line of at most {CARD_MAX} characters"
    if c["verdict"] in BALANCED:
        if NOT_CHECKED in c["verdict_line"]:
            return figure_fault(re.match(rf"Not checked: (?:{figure} )?", line), c) if line.startswith("Not checked: ") else "does not say what was not checked"
        return "words on a balanced chain" if line else None
    coin = "(?:" + ("|".join(re.escape(coin_name(a["name"])) for a in c["assets"] if VERDICTS[a["status"]] == c["verdict"]) or "(?!)") + ")"
    start = {
        "short": rf"Short(?:: {assets_text(c['assets_short'])}\.| {figure} {coin}(?: by the baseline)?\.)",
        "unresolved": rf"(?:Balanced today\. )?Short (?:if deposits are owed: {assets_text(c['assets_unresolved'])}\.|"
                      rf"{figure} {coin} if (?:events? \d|\d+ deposits? ))",
        "not_read": rf"(?P<figure>)(?:Not read: |{re.escape(UNREAD_CHAIN)}$)"}[c["verdict"]]
    said = re.match(start, line)
    return figure_fault(said, c) if said else "does not say what its verdict says"


def figure_fault(said, c):
    """said: the match of the start of a card. Both texts have their figures from short_figure."""
    figure = said["figure"]
    return None if not figure or re.search(rf"(?<!less than )(?<![\d,.]){re.escape(figure)}(?!\d|[.,]\d)", c["verdict_line"]) else "a figure that verdict_line does not have"


def short_faults(doc):
    """The field `short` of every amount of a coin: in all of them or, in a file from before it, in none, and what short_text gives for the amount."""
    found = []
    for c in doc["chains"]:
        found += [(f"{c['key']}.custody_coin", c["custody_coin"])] + [(f"{c['key']}.rewards.{who}", c["rewards"][who]) for who in ("watchers", "guards")]
        for a in c["assets"]:
            around = a["circulating"] or {"total": None, "by_chain": []}
            found += [(f"{a['key']}.{k}", a[k]) for k in ("custody", "balance", "balance_if_owed")] + [
                (f"{a['key']}.pending", (a["pending"] or {}).get("amount")), (f"{a['key']}.circulating", around["total"])] + [
                (f"{a['key']}.circulating.{x['chain']}", x["amount"]) for x in around["by_chain"]]
    found = [(where, x) for where, x in found if x is not None]
    if not any("short" in x for _, x in found):
        return []
    return ["short: in some amounts of the file and not in others"] * any("short" not in x for _, x in found) + [
        f"{where}: short is not the short form of text" for where, x in found
        if "short" in x and x["short"] != (short_words(x["text"]) if ".rewards." in where else short_text(x))]


def price_faults(doc):
    """The field `short` of every price, likewise: in all of them or in none, and what short_price gives for it."""
    found = [(a["key"], a["price"]) for c in doc["chains"] for a in c["assets"] if a["price"] is not None]
    if not any("short" in x for _, x in found):
        return []
    bad = ["price: short in some prices of the file and not in others"] * any("short" not in x for _, x in found)
    for key, x in found:
        try:
            fits = "short" not in x or x["short"] == short_price(x["usd"])
        except ArithmeticError:     # not a number
            fits = False
        if not fits:
            bad.append(f"{key}.price: short is not the short form of usd")
    return bad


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


def raw_of(x, decimals):
    """The integer behind an exact amount as the list of watchers has it, or None when it is not one."""
    if not isinstance(x, str) or not re.fullmatch(r"\d+(\.\d+)?", x) or len(x.partition(".")[2]) > decimals:
        return None
    whole, _, part = x.partition(".")
    raw = int(whole + part.ljust(decimals, "0"))
    return raw if x == plain_amount(raw, decimals) else None


def watcher_faults(doc):
    """The watchers of every chain and of the bridge. Each sum is made again from the list, and each dollar figure from the amounts and the prices."""
    b, chains = doc["bridge"], doc["chains"]
    new = [k in c["watchers"] for c in chains for k in WATCHER_NEW]
    if "watchers" not in b and not any(new):        # a file from before them
        return [f"{c['key']}.watchers: a count that no check of its time read" for c in chains if c["watchers"]["count"] is not None]
    if "watchers" not in b or not all(new):
        return ["watchers: in some blocks of the file and not in others"]
    bad, all_, whole = [], b["watchers"], lambda n: type(n) is int and n >= 0
    is_price = lambda p: p is None or isinstance(p, str) and re.fullmatch(r"\d+(\.\d+)?([eE][-+]?\d+)?", p)
    if set(all_) != set(BRIDGE_WATCHERS) or set(all_["prices"]) != {"RSN", "ERG"} or not all(map(is_price, all_["prices"].values())):
        return ["bridge.watchers: not the fields of the contract"]
    prices, notes, sums = all_["prices"], {all_["release_note"], *(c["watchers"]["release_note"] for c in chains)}, []
    if len(notes) > 1 or not all(x is None or isinstance(x, str) and x.strip() for x in notes):
        bad.append("watchers: the sentence on the contract release is not one and the same")

    def raw(x, dec):
        """The integer of an amount with `text` and `short`, or None."""
        fits = isinstance(x, dict) and set(x) == {"text", "short"} and isinstance(x["text"], str) and re.fullmatch(rf"\d[\d,]*\.\d{{{dec}}}", x["text"])
        n = printed(x["text"])["raw"] if fits else None
        return n if fits and x == words({"text": reserves.text(n, dec)}) else None
    for c in chains:
        w, where = c["watchers"], f"{c['key']}.watchers"
        if set(w) != {"count", "source", *WATCHER_NEW} or not isinstance(w["source"], str) or not w["source"].strip():
            bad.append(f"{where}: not the fields of the contract")
            continue
        if w["count"] is None:
            if not isinstance(w["read_error"], str) or not w["read_error"].strip() or any(w[k] is not None for k in WATCHER_NEW if k not in ("read_error", "release_note")):
                bad.append(f"{where}: not read, without a reason or with a figure")
            continue
        if w["read_error"] is not None or not all(whole(w[k]) for k in ("count", "must_agree", "reports_allowed")):
            bad.append(f"{where}: a figure that is no number, or one of a chain that was not read")
            continue
        if not isinstance(w["locked"], dict) or set(w["locked"]) != {*LOCKED, "value"}:
            bad.append(f"{where}.locked: not the fields of the contract")
            continue
        locked, permits = {k: raw(w["locked"][k], dec) for k, dec in LOCKED.items()}, raw(w["permits"], 3)
        if permits is None or None in locked.values():
            bad.append(f"{where}: an amount that is none, or whose short is not the short form of text")
            continue
        rows = [[r[0], raw_of(r[1], 3), r[2], raw_of(r[3], 3), raw_of(r[4], 9), r[5]] if isinstance(r, list) and len(r) == len(WATCHER_ROW) else [None] * 6 for r in w["list"]]
        if not all(isinstance(r[0], str) and re.fullmatch("[0-9a-f]{8,64}", r[0]) and None not in r[1:5] and whole(r[2]) for r in rows):
            bad.append(f"{where}.list: a row of another form")
            continue
        if len(rows) != w["count"] or len({r[0] for r in rows}) != len(rows):
            bad.append(f"{where}: the count is not the number of different watchers in the list")
        if [r[1] for r in rows] != sorted((r[1] for r in rows), reverse=True):
            bad.append(f"{where}.list: not in the order of the permits")
        rsn = locked["rsn_collateral"] + locked["rsn_for_permits"]
        if locked["rsn_for_permits"] != permits or [sum(r[i] for r in rows) for i in (1, 2, 3, 4)] != [permits, w["reports_allowed"], rsn, locked["erg_collateral"]]:
            bad.append(f"{where}: the list does not add up to the figures of the chain")
        dollars = [worth_of(r[3], r[4], prices) for r in rows]
        if w["locked"]["value"] != worth_of(rsn, locked["erg_collateral"], prices) or [r[5] for r in rows] != [v["usd"] if v and v["complete"] else None for v in dollars]:
            bad.append(f"{where}: dollars that are not the amounts at the prices of the file")
        sums.append((w["count"], rsn, locked["erg_collateral"]))
    if all_["chains_total"] != len(chains) or all_["chains_read"] != sum(c["watchers"]["count"] is not None for c in chains):
        bad.append("bridge.watchers: not the number of chains that were read")
    if bad:
        return bad
    count, rsn, erg = (sum(x) for x in zip(*sums)) if sums else (None, None, None)
    want = {"registrations": count, "rsn": rsn, "erg": erg, "value": sums and worth_of(rsn, erg, prices) or None, "value_whole": whole_dollars(rsn, erg, prices) if sums else None}
    have = {k: all_[k] for k in ("registrations", "value", "value_whole")} | {"rsn": raw(all_["rsn"], 3), "erg": raw(all_["erg"], 9)}
    if have != want or not isinstance(all_["source"], str) or not all_["source"].strip():
        bad.append("bridge.watchers: not the sum over the chains")
    return bad


def transfer_faults(b):
    """Every way in which the block of the recent transfers does not fit the contract, or contradicts itself."""
    try:
        return _transfer_faults(b)
    except (KeyError, TypeError, AttributeError, ValueError) as e:
        return [f"recent_transfers: {type(e).__name__}: {e}"]


def _transfer_faults(b):
    if set(b) != set(TRANSFERS):
        return ["recent_transfers: not the fields of the contract"]
    whole, said = lambda n: type(n) is int and n >= 0, lambda x: isinstance(x, str) and bool(x.strip())
    is_time = lambda t: isinstance(t, str) and TIME.fullmatch(t) is not None
    if not whole(b["late_after_hours"]) or not whole(b["window_hours"]):
        return ["recent_transfers: limits that are no numbers"]
    if b["read_error"] is not None:
        fits = said(b["read_error"]) and all(b[k] is None for k in TRANSFERS if k not in ("read_error", "late_after_hours", "window_hours"))
        return [] if fits else ["recent_transfers: not read, without a reason or with a figure"]
    bad, start = [], seconds(b["payouts_read"]) - b["window_hours"] * 3600

    def amount(x):
        return set(x) == {"text", "short", "raw", "decimals"} and whole(x["decimals"]) and x["text"] == reserves.text(int(x["raw"]), x["decimals"]) and x["short"] == short_text(x)

    def wallet(w):
        if set(w) != set(HOT_WALLET) or w["finding"] not in FINDINGS or not said(w["source"]) or not is_time(w["payouts_read"]) or w["note"] is not None and not said(w["note"]):
            return False
        if type(w["wallet_was_read"]) is not bool or not w["wallet_was_read"] and w["finding"] != "not read":
            return False
        if w["finding"] == "not read":
            return w["token"] is None and w["fee"] is None and said(w["note"])
        t, f = w["token"], w["fee"]
        if not said(w["address"]) or not all(map(is_time, w["wallet_read"])) or not amount(t["holds"]) or not amount(t["needs"]) or not amount(f["holds"]) or not said(f["source"]):
            return False
        if type(f["on_top"]) is not bool or (f["with_payouts"] is None) != f["on_top"] or f["with_payouts"] is not None and not amount(f["with_payouts"]):
            return False
        goes_out = int((t["needs"] if f["on_top"] else f["with_payouts"])["raw"])
        if type(f["older_unpaid"]) is not list or not all(map(whole, f["older_unpaid"])) or f["older_unpaid"] and not goes_out:
            return False
        left = int(f["holds"]["raw"]) - goes_out
        has_fee = None if f["needs"] is None else amount(f["needs"]) and left >= int(f["needs"]["raw"])
        has = int(t["holds"]["raw"]) >= int(t["needs"]["raw"])
        return t["enough"] is has and f["enough"] is has_fee and w["finding"] == (
            "not enough" if not has or has_fee is False else "enough" if has_fee else "fee not known")

    def reports(x, trigger):
        if trigger is not None or x is None:
            return trigger is not None and x is None
        if set(x) != {"count", "needed", "at"} or (x["at"] is not None if x["count"] is None else not is_time(x["at"])):
            return False
        return (x["count"] is None or whole(x["count"]) and b["triggers_read"] is True) and (x["needed"] is None or whole(x["needed"]) and x["needed"] > 0)
    if not is_time(b["list_read"]) or b["wallets_read"] is not None and not all(map(is_time, b["wallets_read"])) or not all(map(said, b["sources"].values())):
        bad.append("recent_transfers: a time or a source that is none")
    if type(b["triggers_read"]) is not bool:
        bad.append("recent_transfers: it does not say whether the triggers were read")
    counts = {c: {way: dict.fromkeys(TRANSFER_COUNTS, 0) for way in WAYS} for c in CHAINS}
    for r in b["transfers"]:
        where = f"recent_transfers.{r['event']}"
        if set(r) - ADDED_TRANSFER != set(TRANSFER) or type(r["event"]) is not int or r["from"] not in CHAINS or r["to"] not in CHAINS or r["state"] not in TRANSFER_STATES:
            bad.append(f"{where}: not the fields of the contract")
            continue
        d, s = r["deposit"], r["seconds"]
        if not is_time(d["time"]) or not is_time(d["listed"]) or type(d["from_chain"]) is not bool or not said(d["source"]) or not said(d["tx"]):
            bad.append(f"{where}: a deposit without a time or a source")
            continue
        if any(x is not None and (not said(x["source"]) or not said(x["tx"]) or x["time"] is not None and not is_time(x["time"])) for x in (r["trigger"], r["payout"])):
            bad.append(f"{where}: a transaction without a source, or with a time that is none")
        if "reports" in r and not reports(r["reports"], r["trigger"]):
            bad.append(f"{where}.reports: missing, beside a trigger, or a number that is none")
        if not all(x is None or amount(x) for x in (r["amount"], r["due"])) or r["note"] is not None and not said(r["note"]):
            bad.append(f"{where}: an amount that is none, or an empty note")
        if (r["state"] == "processed") != (r["payout"] is not None) or (s is None) != (r["state"] in ("stopped", "not_read")) or s is not None and (
                not whole(s) or r["hours"] != f"{s // 3600}.{s % 3600 // 360}") or s is None and r["hours"] is not None:
            bad.append(f"{where}: its state, its payout and its hours do not fit")
        elif r["state"] in ("active", "slow") and (r["state"] == "slow") != (s >= b["late_after_hours"] * 3600):
            bad.append(f"{where}: slow or active against the limit")
        if type(r["maybe_paid"]) is not bool or r["maybe_paid"] and r["payout"] is not None:
            bad.append(f"{where}: it does not say whether it may be paid, or it is paid and may be")
        if (r["hot_wallet"] is not None) != (r["state"] == "slow") or r["hot_wallet"] is not None and not wallet(r["hot_wallet"]):
            bad.append(f"{where}.hot_wallet: missing, not needed, or against its own figures")
        for n in (counts[r[way]][way] for way in WAYS):
            if seconds(d["time"]) < start:
                n["slow_older"] += r["state"] == "slow"
            elif r["state"] != "stopped":
                n[r["state"]] += 1
                n["processed_late"] += r["state"] == "processed" and s > b["late_after_hours"] * 3600
    if len({"reports" in r for r in b["transfers"]}) > 1:
        bad.append("recent_transfers: some transfers have `reports` and some do not")
    if len({r["event"] for r in b["transfers"]}) != len(b["transfers"]):
        bad.append("recent_transfers: a transfer that is there twice")
    if [c["chain"] for c in b["counts"]] != list(CHAINS) or any(
            {k: v for k, v in c.items() if k not in ("chain", "payouts_checked")} != counts[c["chain"]] or type(c["payouts_checked"]) is not bool for c in b["counts"]):
        bad.append("recent_transfers: the counts do not fit the list")
    if not all(set(x) == {"event", "why"} and said(x["why"]) for x in b["left_out"]):
        bad.append("recent_transfers.left_out: a row without a reason")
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
    fields(doc, TOP, "file", ADDED_TOP)
    if "recent_transfers" in doc:
        bad += transfer_faults(doc["recent_transfers"])
    b, chains = doc["bridge"], doc["chains"]
    fields(b, BRIDGE, "bridge", ADDED_BRIDGE)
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
    if len({"card_line" in c for c in chains}) > 1:
        bad.append("card_line: in some chains of the file and not in others")
    if len({"owed_events" in a for c in chains for a in c["assets"]}) > 1:
        bad.append("owed_events: in some assets of the file and not in others")
    for c in chains:
        wrong = card_fault(c) if "card_line" in c else None
        if wrong:
            bad.append(f"{c['key']}.card_line: {wrong}")
        fields(c, CHAIN, c["key"], ADDED_CHAIN)
        values(c, c["key"])
        values(c["traffic"], f"{c['key']}.traffic")
        if c["custody_coin"] is not None and {k: v for k, v in c["custody_coin"].items() if k != "short"} not in [{"name": a["name"], "text": (a["custody"] or {}).get("text")} for a in c["assets"]]:
            bad.append(f"{c['key']}.custody_coin: not the custody of one of its assets")
        if len(c["assets"]) != c["assets_total"] or sum(c[f"assets_{s}"] for s in STATES) != c["assets_total"]:
            bad.append(f"{c['key']}: the counts of the assets do not fit the list")
        found = [VERDICTS[a["status"]] for a in c["assets"]] + (["not_read"] if c["read_error"] else [])
        if c["verdict"] != reserves.worst(found):
            bad.append(f"{c['key']}.verdict: not the worst of its assets")
        for a in c["assets"]:
            fields(a, ASSET, a["key"], ADDED_ASSET)
            values(a, a["key"])
            figures = (a["custody"], a["circulating"], a["balance"])
            if a["status"] == NOT_READ and any(figures) or a["status"] != NOT_READ and not all(figures):
                bad.append(f"{a['key']}: figures and status do not fit")
            ids = a.get("owed_events")
            if "owed_events" in a and ((ids is None) != (a["balance_if_owed"] is None) or ids is not None and not (
                    isinstance(ids, list) and ids and all(type(i) is int for i in ids))):
                bad.append(f"{a['key']}.owed_events: not the numbers of the deposits behind balance_if_owed")
            link = (a["cause"] or {}).get("chart")     # a file from before the field does not have it
            if link is not None and not (isinstance(link, str) and CHART.fullmatch(link)):
                bad.append(f"{a['key']}.cause.chart: not a T-chart of this repository")
            if a["status"] == NOTHING and a["custody"]["text"].strip("0.,"):
                bad.append(f"{a['key']}: nothing bridged, and custody is not zero")
    return bad + short_faults(doc) + price_faults(doc) + sitting_faults(doc) + watcher_faults(doc)
