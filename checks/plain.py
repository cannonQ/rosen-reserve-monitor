"""One plain sentence for each open alarm, with the transactions it is about, for the table on the page.

    of_trigger(a, known), of_payout(a, doc, known), of_reserve(kind, ...), of_run(name)     -> Said, from the facts an alarm is made from
    of_memory(key, entry, known)                                                            -> Said, from what the alarm memory kept
    Letters().fill(said)                                                                    -> the fields of status.json

The long text of an alarm has every id, address and figure. It is for a person who checks it. The sentence here is for one who sees the bridge for
the first time: what was expected and what was seen, in words that need no explanation, and no id. It names a transaction by a letter, and `txs`
says which one that is, on which chain, and what it did.

Rules. A sentence is true for every alarm of its kind. A fact that is missing makes it say less, it is never filled in. It gives no cause.
For a thing that was not read it says so, and that nothing is claimed about it.

An alarm that a run did not raise again because it could not look is known only from the alarm memory, which keeps the text and not the facts.
`of_memory` takes the facts out of the key and the text again. What it does not find there is left out of the sentence.

Letters: A to Z, then AA, AB and so on, in the order in which the alarms of one file first name a transaction. One transaction on one chain has one
letter in it.
"""
import dataclasses
import re

from checks import events, payouts, reserves, status, triggers

EVM = ("ethereum", "binance")
MARK = "\x01"       # stands around the place of a transaction in a sentence until the letters are given. No text from outside can hold it, see word()
REFUSED_CITED = 3   # spends named under one alarm, the newest
CLOSINGS_CITED = 6


@dataclasses.dataclass
class Said:
    text: str
    event: int = None
    route: dict = None
    txs: list = dataclasses.field(default_factory=list)     # [(chain, txid, role)]


class Known:
    """What the event list and the payouts of the trigger check say about a transfer, to find its number, its route and its transactions."""

    def __init__(self, scan=None, paid=None):
        """scan: the inputs of the trigger check. paid: the document of the payout check."""
        rows = scan["events"] if scan else ()
        self.by_id = {e["eventId"]: e for e in rows}
        self.by_number = {number(e["id"]): e for e in rows}
        self.closed = {}
        for e in rows:
            if e.get("spendTxId"):
                self.closed.setdefault(e["spendTxId"], []).append(e)
        self.named = {k for k, r in scan["payouts"]["rows"].items() if r.get("named")} if scan else set()
        self.read = {(r["chain"], usual(r["chain"], r["txid"])) for r in scan["payouts"]["rows"].values()} if scan else set()
        self.read |= {(chain, usual(chain, r["txid"])) for chain, c in (paid or {"chains": {}})["chains"].items() for r in c.get("rows", ())}

    def payout_id(self, chain, txid):
        """The id of a payout that Rosen's list or the bridge's transaction on Ergo gives. On Ethereum and Binance it is often no transaction id
        (checks/payouts.py), so there it is one only when a transaction that was read has it. Else None."""
        return txid if chain not in EVM or (chain, usual(chain, txid)) in self.read else None

    def facts(self, e):
        """The facts of a transfer from its row in the event list, or none."""
        return {} if not e else {"n": number(e["id"]), "from": e["fromChain"], "to": e["toChain"], "deposit": e.get("sourceTxId"),
                                 "recorded": self.payout_id(e["toChain"], e.get("paymentTxId")),
                                 "status": (events.own_status(e) or (None,))[0], "completed": e["status"] == "COMPLETED"}


def number(x):
    return int(x) if re.fullmatch("[0-9]{1,15}", str(x)) else None


def usual(chain, txid):
    """A transaction id as a block explorer takes it, or None when it is not one."""
    text = triggers.bare(txid or "")
    if chain not in status.CHAINS or not re.fullmatch("[0-9a-f]{64}", text):
        return None
    return ("0x" if chain in EVM else "") + text


def chain_name(chain):
    return status.CHAINS[chain][0] if chain in status.CHAINS else None


def word(x, limit=40):
    """A coin's name or another short word from outside. One that is no short word is not shown."""
    text = str(x or "")
    return text if 0 < len(text) <= limit and text.isprintable() and not re.search("[0-9a-fA-F]{16}", text) else None


def short(raw, decimals):
    """An amount as every reader of the page sees it."""
    return status.short_figure({"text": reserves.text(raw, decimals)})


def short_two(a, b, decimals):
    """Two raw amounts that one sentence compares, as every reader sees them. Two that differ never read alike."""
    return status.short_pair(*({"text": reserves.text(x, decimals)} for x in (a, b)))


def many(n, one, more=None):
    return f"{n:,} {one if n == 1 else more or one + 's'}"


def both_roles(a, b):
    """One role for a transaction that has two under one alarm."""
    return a if b in a.split(" and ") or a == b else f"{a} and {b}"


def listed(xs):
    xs = [str(x) for x in xs]
    return " and ".join([", ".join(xs[:-1])] * bool(xs[1:]) + xs[-1:])


class Say:
    """The facts of one alarm, and the transactions its sentence names."""

    def __init__(self, **facts):
        self.f, self.txs = facts, []

    def get(self, k):
        return self.f.get(k)

    def cite(self, chain, txid, role):
        """Puts a transaction under the alarm, once: a second role is added to the first. -> its place, or None when there is no such id."""
        txid = usual(chain, txid)
        if txid is None:
            return None
        for i, x in enumerate(self.txs):
            if x[:2] == (chain, txid):
                self.txs[i] = (chain, txid, both_roles(x[2], role))
                return i
        self.txs.append((chain, txid, role))
        return len(self.txs) - 1

    def tx(self, chain, txid, role, start=False):
        i = self.cite(chain, txid, role)
        return ("Transaction " if start else "transaction ") + f"{MARK}{i}{MARK}" if i is not None else "A transaction" if start else "a transaction"

    def route(self):
        a, b = self.get("from"), self.get("to")
        return {"from": a, "to": b} if a in status.CHAINS and b in status.CHAINS and not self.get("mixed") else None

    def transfer(self, start=False):
        n, r = self.get("n"), self.route()
        way = r and f"{chain_name(r['from'])} to {chain_name(r['to'])}"
        text = f"transfer {n}" + (f" ({way})" if way else "") if n is not None else f"a transfer from {way}" if way else "a transfer"
        return text[0].upper() + text[1:] if start else text

    def on(self, chain):
        name = chain_name(chain)
        return f" on {name}" if name else ""

    def closing(self):
        return self.tx("ergo", self.get("closing"), "closed the transfer on Ergo")

    def deposit(self):
        """The deposit of transfer 5 (Cardano to Bitcoin), transaction A,"""
        i = self.cite(self.get("from"), self.get("deposit"), "the deposit")
        return f"The deposit of {self.transfer()}" + (f", transaction {MARK}{i}{MARK}," if i is not None else "")

    def coin(self):
        return word(self.get("coin")) or "a coin"

    def said(self, text):
        return Said(text, self.get("n"), self.route(), self.txs)


# ---------------------------------------------------------------- the trigger check

def odd_form(s):
    s.cite(s.get("from"), s.get("deposit"), "the deposit")
    return f"{s.transfer(True)} names its deposit by an id that is not in the usual form, so two spellings of one deposit could go unnoticed."


def two_records(s):
    deposit = s.cite(s.get("from"), s.get("deposit"), "the deposit")
    for n, tx in s.get("closings") or ():
        s.cite("ergo", tx, f"closed transfer {n} on Ergo" if n is not None else "closed one of the records on Ergo")
    records = many(s.get("records"), "record") if s.get("records") else "more than one record"
    return f"The bridge has {records} on Ergo of one deposit" + (f", transaction {MARK}{deposit}{MARK}" if deposit is not None else "") + ". It should have one, so that it pays once."


DIFFERS = {"from chain": "the chain it comes from", "to chain": "the chain it goes to", "recipient": "the recipient", "source transaction": "the deposit",
           "trigger transaction": "its first transaction on Ergo", "reward transaction": "the transaction that closed it", "amount": "the amount",
           "bridge fee": "the bridge fee", "network fee": "the network fee"}


def list_differs(s):
    wrong = s.get("differs") or ()
    their_chain = next((theirs for k, _, theirs in wrong if k == "from chain"), s.get("from"))
    for k, ours, theirs in wrong:
        chain, what = {"source transaction": (s.get("from"), "the deposit"), "trigger transaction": ("ergo", "recorded the transfer on Ergo"),
                       "reward transaction": ("ergo", "closed the transfer on Ergo")}.get(k, (None, None))
        s.cite(chain, ours, f"{what}, by our own reading")
        s.cite(their_chain if k == "source transaction" else chain, theirs, f"{what}, by Rosen's list")
    names = [DIFFERS[k] for k, *_ in wrong if k in DIFFERS]
    about = f" about {listed(names) if len(names) < 3 else f'{names[0]} and {len(names) - 1} other things'}" if names else ""
    return f"{s.transfer(True)}: Rosen's list does not agree with the bridge's record on Ergo{about}."


def listed_twice(s):
    rows = [n for n in s.get("rows") or () if n is not None]
    names = f", under the numbers {listed(rows)}" if 1 < len(set(rows)) == len(rows) < 4 else ""
    return f"Rosen's list has one transfer {many(len(s.get('rows')), 'time') if s.get('rows') else 'more than once'}{names}. It should be there once."


def not_in_list(s):
    who = s.tx("ergo", s.get("opening"), "recorded the transfer on Ergo", start=True)
    s.cite(s.get("from"), s.get("deposit"), "the deposit")
    r = s.route()
    way = f" from {chain_name(r['from'])} to {chain_name(r['to'])}" if r else ""
    return f"{who} recorded a transfer{way} on Ergo, and Rosen's list does not have it."


def list_only(s):
    for chain, txid, role in (("ergo", s.get("opening"), "recorded the transfer on Ergo"), ("ergo", s.get("closing"), "closed the transfer on Ergo"),
                              (s.get("to"), s.get("recorded"), "the payout")):
        s.cite(chain, txid, f"{role}, by Rosen's list")
    return f"Rosen's list has {s.transfer()}, and our own reading of Ergo found no record of that transfer. Every transfer should have one."


def slashed(s):
    return f"{s.transfer(True)} was closed on Ergo by {s.closing()} as a false report. The usual end of a transfer is a payout."


def closed_otherwise(s):
    return f"{s.transfer(True)} was closed on Ergo by {s.closing()}, which is neither of the two kinds of transaction that may close one."


def no_payout_named(s):
    return f"{s.transfer(True)} was closed on Ergo by {s.closing()}, which " + (
        "paid the recipient nothing. Normally that transaction is the payout." if s.get("to") == "ergo" else "names no payout. Normally it does.")


def none_of_its_token(s):
    return f"{s.transfer(True)} was closed on Ergo by {s.closing()}, which gave the recipient none of the coin that was due."


def one_payment(s):
    payout = s.cite(s.get("to"), s.get("payment"), "the payout that both name")
    closings = s.get("closings") or ()
    for n, tx in closings[:CLOSINGS_CITED]:
        s.cite("ergo", tx, f"closed transfer {n} on Ergo" if n is not None else "closed a transfer on Ergo")
    numbers, count = list(dict.fromkeys(n for n, _ in closings)), s.get("transfers")      # one transfer can have two records
    who = f"Transfers {listed(numbers)}" if numbers and None not in numbers and len(numbers) < 5 else f"{count} transfers" if count else "Several transfers"
    return f"{who} were closed on Ergo with the same payout{f', transaction {MARK}{payout}{MARK}' if payout is not None else ''}. Each should have its own."


def unknown_contract(s):
    return "A contract on Ergo names the bridge's wallet and is not on this monitor's list, so the transfers recorded there are not checked."


def not_readable(s):
    return f"{s.tx('ergo', s.get('opening'), 'recorded a transfer on Ergo', True)} on Ergo recorded a transfer in a form this monitor cannot read, so that transfer is not checked."


def quiet(s):
    if not s.get("since") and not s.get("waiting"):
        return "The bridge has closed no transfer on Ergo for some time."
    s.cite("ergo", s.get("last"), "the last one to close a transfer on Ergo")
    who = f"{many(s.get('waiting'), 'transfer')} wait" if s.get("waiting") else "Transfers wait"
    since = f" since {s.get('since')} UTC" if s.get("since") else ""
    return f"{who}, and the bridge has closed none on Ergo{since}." + (f" The oldest has waited {s.get('hours')} hours." if s.get("hours") else "")


def waiting(s):
    who = many(s.get("waiting"), "transfer") if s.get("waiting") else "Several transfers"
    return (f"{who} recorded on Ergo were not closed within {triggers.UNPAID_HOURS} hours." + (f" The oldest has waited {s.get('hours')} hours." if s.get("hours") else "")
            + (f" For {s.get('paid')} of them a payout was found." if s.get("paid") else ""))


def wrong_pair(s):
    n, r = s.get("count"), s.route()
    return (f"{many(n, 'transfer') if n else 'Transfers'}{' from ' + chain_name(r['from']) + ' to ' + chain_name(r['to']) if r else ''} name{'s' * (n == 1)} a coin to pay out that the "
            "bridge's token list does not pair with the coin paid in.")


def payout_without_record(s):
    chain, txid = s.get("payout") or (None, None)
    what = s.tx(chain, txid, "the payout" if s.get("paid") else "belongs to the transfer" if s.get("matched") else "names the transfer", True)
    return f"{what}{s.on(chain)} {'is matched to' if s.get('matched') else 'names'} {s.transfer()}{' that' if s.get('n') is None else ', which'} has no record on Ergo. Every payout should have one."


def paid_before(s):
    chain, txid = s.get("payout") or (None, None)
    payout = s.tx(chain, txid, "the payout")
    return f"{s.transfer(True)} was paid{s.on(chain)} by {payout}, before {s.tx('ergo', s.get('opening'), 'recorded the transfer on Ergo')} recorded it on Ergo. The record should come first."


def payout_not_found(s):
    i = s.closing()
    payout = s.cite(s.get("to"), s.get("payment"), "the payout named on Ergo")
    named = f", which names transaction {MARK}{payout}{MARK} as the payout" if payout is not None else ""
    return f"{s.transfer(True)} was closed on Ergo by {i}{named}. This monitor could not match a payout{s.on(s.get('to'))} to the transfer."


def deposit_not_found(s):
    return f"{s.deposit()} was not found{s.on(s.get('from'))}."


def deposit_failed(s):
    return f"{s.deposit()} failed{s.on(s.get('from'))}.{'' if s.get('earlier') else ' A transfer should start with a deposit that went through.'}"


def deposit_not_confirmed(s):
    return f"{s.deposit()} was in no block{s.on(s.get('from'))}.{'' if s.get('earlier') else ' A transfer should start with a confirmed deposit.'}"


def deposit_from_bridge(s):
    return f"{s.deposit()} spends from the bridge's own wallet{s.on(s.get('from'))}.{'' if s.get('earlier') else ' A deposit should come from a user.'}"


def deposit_elsewhere(s):
    return f"{s.deposit()} paid nothing to the bridge's wallet{s.on(s.get('from'))}."


def deposit_smaller(s):
    return f"{s.deposit()} brought the bridge less than the transfer claims."


def deposit_larger(s):
    return f"{s.deposit()} brought the bridge more than the transfer claims."


def old_deposits_unusable(s):
    return "The monitor's own file of faulty deposits could not be used, so a finding of an earlier run may be missing here."


def old_deposits_not_kept(s):
    return "The monitor could not save its own file of faulty deposits, so a later run may not look at them again."


def bad_list(s):
    return "The monitor's list of reviewed alarms has a part that cannot be used, so a reviewed alarm may be shown as not reviewed."


def unread_things(s):
    n = s.get("count")
    return f"{many(n, 'thing') if n else 'Some things'} the check of transfers needs could not be read or checked. Nothing is claimed about {'it' if n == 1 else 'them'}."


TRIGGERS = {
    "SOURCE TRANSACTION ID IN AN ODD FORM": odd_form, "TWO TRIGGERS FOR ONE DEPOSIT": two_records, "TRIGGER AND API DISAGREE": list_differs,
    "API LISTS ONE EVENT TWICE": listed_twice, "TRIGGER NOT IN THE API LIST": not_in_list, "API EVENT WITH NO TRIGGER": list_only, "TRIGGER SLASHED": slashed,
    "TRIGGER SPENT OTHERWISE": closed_otherwise, "TRIGGER SPENT, NO PAYOUT NAMED": no_payout_named, "TRANSFER TO ERGO PAID NONE OF ITS TOKEN": none_of_its_token,
    "ONE PAYMENT FOR TWO EVENTS": one_payment, "UNKNOWN TRIGGER CONTRACT": unknown_contract, "TRIGGER NOT READABLE": not_readable, "BRIDGE HAS GONE QUIET": quiet,
    "TRANSFERS WAITING UNPAID": waiting, "TARGET TOKEN DOES NOT BELONG TO THE SOURCE TOKEN": wrong_pair, "PAYOUT WITH NO TRIGGER": payout_without_record,
    "PAID BEFORE THE TRIGGER": paid_before, "TRIGGER SPENT, PAYOUT NOT FOUND": payout_not_found, "DEPOSIT NOT FOUND": deposit_not_found, "DEPOSIT FAILED": deposit_failed,
    "DEPOSIT NOT CONFIRMED": deposit_not_confirmed, "DEPOSIT IS A TRANSACTION OF THE BRIDGE": deposit_from_bridge, "DEPOSIT NOT TO A LOCK WALLET": deposit_elsewhere,
    "DEPOSIT SMALLER THAN CLAIMED": deposit_smaller, "DEPOSIT LARGER THAN CLAIMED": deposit_larger, "DEPOSIT ALARMS OF EARLIER RUNS NOT USABLE": old_deposits_unusable,
    "DEPOSIT ALARMS NOT KEPT": old_deposits_not_kept, "LIST OF REVIEWED ALARMS NOT USABLE": bad_list, "NOT READ": unread_things}
EARLIER = " An earlier run found this. This run could not rule it out."


def transfer_facts(t, known):
    """The facts of a transfer from its trigger."""
    s = t.get("spent") or {}
    e = known.by_id.get(t["event"])
    return {"n": e and number(e["id"]), "from": t["from"], "to": t["to"], "deposit": t["source_tx"], "opening": t.get("tx"), "closing": s.get("tx"),
            "payment": known.payout_id(t["to"], s.get("payment"))}


def of_trigger(a, known):
    """a: an alarm of the trigger check, with the facts it was made from (`Findings.alarm`)."""
    kind, facts, rows = a.split(":")[0], dict(a.facts), a.triggers
    f = transfer_facts(rows[0], known) if rows else {}
    if kind in ("TWO TRIGGERS FOR ONE DEPOSIT", "ONE PAYMENT FOR TWO EVENTS"):
        all_ = [transfer_facts(t, known) for t in rows]
        f["records"], f["transfers"] = len(rows), len({t["event"] for t in rows})
        f["closings"] = [(x["n"], x["closing"]) for x in all_ if x["closing"]]
        f["mixed"] = len({(x["from"], x["to"]) for x in all_}) > 1     # what they do not share is of none of them
        if len({t["event"] for t in rows}) > 1:
            f["n"] = None
    elif kind == "TRIGGER AND API DISAGREE":
        f["differs"] = facts["differs"]
    elif kind == "API LISTS ONE EVENT TWICE":
        same = facts["API rows"]
        f |= {"rows": [number(x["id"]) for x in same]}
        if len({x["id"] for x in same}) == 1:
            f["n"] = number(same[0]["id"])
        if len({(x["fromChain"], x["toChain"]) for x in same}) == 1:
            f |= {"from": same[0]["fromChain"], "to": same[0]["toChain"]}
    elif kind == "API EVENT WITH NO TRIGGER":
        x = facts["API row"]
        f |= {"n": number(x["id"]), "from": x["fromChain"], "to": x["toChain"], "opening": x["triggerTxId"], "closing": x["spendTxId"],
              "recorded": known.payout_id(x["toChain"], x["paymentTxId"])}
    elif kind == "TARGET TOKEN DOES NOT BELONG TO THE SOURCE TOKEN":
        its = facts["its triggers"]
        e = known.by_id.get(its[0]["event"]) if len(its) == 1 else None
        f |= {"from": facts["pair"][0], "to": facts["pair"][2], "count": len(its), "n": e and number(e["id"])}
    elif kind == "PAYOUT WITH NO TRIGGER":
        f |= known.facts(known.by_id.get(a.about)) | {"payout": (facts["chain"], facts["payout"]), "matched": facts["matched"]}
    elif kind == "PAID BEFORE THE TRIGGER":
        f["payout"] = (facts["chain"], facts["payout"])
    elif kind == "TRIGGER NOT READABLE":
        f["opening"] = facts["tx"]
    out = say(TRIGGERS, kind, f | (a.more or {}) | {"earlier": a.earlier})
    if a.earlier:
        out.text += EARLIER
    return out


def say(table, kind, facts):
    s = Say(**facts)
    return s.said(table[kind](s)) if kind in table else no_sentence()


def no_sentence():
    return Said("This monitor has no short sentence for an alarm of this kind. Its full text says what was found.")


# ---------------------------------------------------------------- the payout check

def sent_for(s, start=True):
    chain, txid = s.get("payout") or (None, None)
    return f"{s.tx(chain, txid, s.get('role') or 'sent for the transfer', start)}{s.on(chain)}"


def not_payable(s):
    return f"{sent_for(s)} was sent for {s.transfer()}, and by its status in Rosen's list that transfer should not be paid."


def amounts_not_checked(s):
    if s.get("short"):
        return f"{sent_for(s)} paid less for {s.transfer()} than was due. The fees that may explain it were not read, so nothing is claimed about it."
    return f"The amounts of {sent_for(s, False)}, made for {s.transfer()}, could not be checked, so nothing is claimed about them."


def wrong_recipient(s):
    return f"{sent_for(s)} was sent for {s.transfer()}, and it paid the recipient nothing of what was due."


def extra_output(s):
    return f"{sent_for(s)} was made for {s.transfer()} and also made a payment that the transfer does not call for."


def amount_of(s, way):
    """"5.0000 ADA less than was due", or "less than was due, by less than 0.0001 ADA"."""
    gap = s.get("gap") if word(s.get("coin")) else None
    if not gap:
        return f"{way} than was due"
    return f"{way} than was due, by {gap} {s.coin()}" if gap.startswith("less") else f"{gap} {s.coin()} {way} than was due"


def overpaid(s):
    if s.get("gap"):
        return f"{sent_for(s)} paid the recipient of {s.transfer()} {amount_of(s, 'more')}."
    return f"With {sent_for(s, False)}, more was handed out for {s.transfer()} than the transfer allows, fees included."


def underpaid(s):
    return f"{sent_for(s)} paid the recipient of {s.transfer()} {amount_of(s, 'less')}, and the fees taken do not explain it."


def second_payout(s):
    chain, txid = s.get("payout") or (None, None)
    first, on = s.get("first"), s.on(chain)
    does = "also paid its recipient" if s.get("amount_paid") else "names it as well"      # without an id that names the transfer the amount is known
    if first:
        by_list = triggers.bare(first) == triggers.bare(s.get("recorded") or "")
        a = s.tx(chain, first, "the payout in Rosen's list" if by_list else "the payout matched to the transfer")
        b = s.tx(chain, txid, "the other payout")
        return f"{s.transfer(True)} should be paid once. " + (f"{a[0].upper()}{a[1:]} and {b} both paid its recipient{on}." if s.get("both_paid") else
                                                              f"{a[0].upper()}{a[1:]} is on record as its payout, and {b}{on} {does}.")
    return f"{s.transfer(True)} should be paid once. {s.tx(chain, txid, 'the other payout', True)}{on} {does}, besides the payout already on record."


def in_doubt(s):
    return f"{sent_for(s)} was matched to {s.transfer()} only by the recipient and the amount, so it is not certain that it is this transfer's payout."


def not_reserve(s):
    return f"{sent_for(s)} moved coins out of the bridge's reserve to a wallet that does not count as reserve."


def no_known_payout(s):
    chain, closed, more = (s.get("payout") or (None,))[0], s.get("closed"), ""
    if closed:
        more = f" It closed {s.transfer() if len(closed) == 1 else many(len(closed), 'transfer')}."
    elif s.get("names"):
        more = f" It names a transfer to {chain_name(chain)} that is not in Rosen's list."
    if s.get("moved_nothing"):
        return f"{sent_for(s)} was sent from the bridge's wallet, moved no coins, and belongs to no known transfer.{more}"
    return f"{sent_for(s)} spent from the bridge's wallet and is no known transfer's payout.{more}"


def fee_too_high(s):
    fee = f"a network fee of {s.get('fee')}, above this monitor's limit of {s.get('limit')}" if s.get("fee") else "a network fee above this monitor's limit"
    return f"{sent_for(s)} paid {fee}."


def no_payout(s):
    chain = (s.get("payout") or (None,))[0]
    s.cite(chain, s.get("recorded"), "the payout, by Rosen's list")
    return f"Rosen's list says {s.transfer()} is completed, and no payout for it was found{s.on(chain)}."


def history_not_read(s):
    chain = chain_name(s.get("chain"))
    whose = f"the bridge's {'cold ' * (s.get('role') == 'cold')}wallet{' on ' + chain if chain else ''}"
    if s.get("partly"):
        return f"The payout history of {whose} may not be complete, so nothing is claimed about payouts that are not in it."
    return f"The payout history of {whose} could not be read, so its payouts are not checked and nothing is claimed about them."


def fees_not_read(s):
    n = s.get("count")
    return f"{many(n, 'payout') if n else 'Some payouts'} came to less than was due. The fees that may explain it could not be read, so nothing is claimed about {'it' if n == 1 else 'them'}."


PAYOUTS = {
    "EVENT NOT PAYABLE": not_payable, "NOT CHECKED": amounts_not_checked, "WRONG RECIPIENT": wrong_recipient, "EXTRA OUTPUT": extra_output, "OVERPAID": overpaid,
    "UNDERPAID": underpaid, "DUPLICATE PAYOUT": second_payout, "AMBIGUOUS PAYMENT": in_doubt, "NON-RESERVE WALLET": not_reserve, "UNMATCHED SPEND": no_known_payout,
    "FEE TOO HIGH": fee_too_high, "NO PAYOUT FOUND": no_payout, "NOT READ": history_not_read}
ROLES = {"UNMATCHED SPEND": "a spend that is no known payout", "NON-RESERVE WALLET": "moved the coins", "FEE TOO HIGH": "paid the fee",
         "AMBIGUOUS PAYMENT": "matched by recipient and amount only"}


def units(x):
    """An amount of a payout file, a whole number as text, or None."""
    return int(x) if re.fullmatch("-?[0-9]+", str(x)) else None


def payout_facts(kind, chain, txid, event, known, text):
    """What is known of a payout alarm without its row in the payout file. text: its long text."""
    f = known.facts(known.by_number.get(number(event))) if event is not None else {}
    f |= {"n": number(event), "payout": (chain, txid), "role": ROLES.get(kind)}
    if kind == "UNMATCHED SPEND":
        f["closed"] = known.closed.get(txid, []) if chain == "ergo" else []
        f["names"] = f"{chain} {txid}" in known.named
        if not f["closed"] and ": nothing moved, call data " in text:
            f |= {"moved_nothing": True, "role": "a transaction that moved no coins"}
        if len(f["closed"]) == 1:
            f |= {k: v for k, v in known.facts(f["closed"][0]).items() if k in ("n", "from", "to")}
    elif kind == "DUPLICATE PAYOUT":
        paid = re.search(r": paid ([0-9][0-9,.]*) ", text)
        f["amount_paid"] = bool(paid and re.search("[1-9]", paid[1]))
    return f


def of_payout(a, chain, rows, known):
    """a: an alarm of the payout file, rows: the transactions of that chain in it."""
    kind = a["kind"]
    f = payout_facts(kind, chain, a["txid"], a["event"], known, a["line"])
    row = next((r for r in rows if a["txid"] and r["txid"] == a["txid"]), {})
    gap, decimals = units(row.get("difference")), units(row.get("decimals"))
    f |= {"coin": row.get("asset"), "short": gap is not None and gap < 0}
    if gap and decimals is not None and (gap > 0) == (kind == "OVERPAID"):
        f["gap"] = short(gap, decimals)
    if kind == "FEE TOO HIGH" and units(row.get("miner_fee")) and payouts.FEE_LIMIT.get(chain):
        two = short_two(units(row["miner_fee"]), payouts.FEE_LIMIT[chain], payouts.NATIVE_DECIMALS[chain])
        f |= {k: f"{x} {payouts.NATIVE[chain].upper()}" for k, x in zip(("fee", "limit"), two)}
    if kind == "DUPLICATE PAYOUT":
        first = next((r for r in rows if r.get("class") == "matched" and r["txid"] != a["txid"] and number((r.get("event") or {}).get("id")) == f["n"]), None)
        f["first"] = first["txid"] if first else f.get("recorded") if f.get("recorded") != a["txid"] else None
        f["amount_paid"] = f["amount_paid"] or bool(units(row.get("paid")))
        f["both_paid"] = bool(first and units(first.get("paid")) and units(row.get("paid")))
    return say(PAYOUTS, kind, f)


def of_wallet(chain, role, why):
    # the payout check gives the reason as text only: one wallet that was read and may lack something begins like this
    partly = re.match("[0-9]+ spends read and checked, but ", str(why)) is not None
    return say(PAYOUTS, "NOT READ", {"chain": chain, "role": role, "partly": partly})


def of_unread_fees(n=None):
    s = Say(count=n)
    return s.said(fees_not_read(s))


# ---------------------------------------------------------------- the reserve check

def held_less_owed(s):
    return f"{word(s.get('coin')) or 'A coin'} held by the bridge, less what it owes,"


def since_baseline(s):
    return f" since the baseline of {s.get('baseline')}" if s.get("baseline") else " since the baseline"


def refused_spends(s):
    for txid in s.get("refused") or ():
        s.cite(s.get("chain"), txid, "a spend that no allowed cost covers")


def balance_fell(s):
    who, since, down, rest = held_less_owed(s), since_baseline(s), s.get("fall"), s.get("rest")
    refused_spends(s)
    why = s.get("why")
    if why == "since an earlier run" and rest:
        return f"{who} fell since an earlier run by {rest} more than the bridge's running costs explain."
    if not down:        # against the baseline it may not have fallen at all
        return f"{who} has fallen" + (" since an earlier run. The running costs that may explain it could not be read." if why == "costs not read" else
                                      ". The full text has what is known of the figures.")
    line = f"{who} fell by {down}{since}"
    if why == "costs not read":
        return f"{line}. The running costs that may explain it could not be read."
    if why == "worse" and s.get("part"):
        return f"{line}. Part of that may be a payout on its way and was not checked."
    if why == "worse":
        return f"{line}. That is within what can be explained, but it takes the coin to a worse state."
    if why == "flight" and rest:
        return f"{line}. {rest[0].upper()}{rest[1:]} of that is more than running costs and transfers on their way can explain."
    if rest and not s.get("all"):
        return f"{line}, and {rest} of that is not explained."
    return f"{line}, and that is not explained."


def balance_rose(s):
    return f"{held_less_owed(s)} rose{' by ' + s.get('rise') if s.get('rise') else ''}{since_baseline(s)}, and that is not explained."


def spend_not_allowed(s):
    refused_spends(s)
    n, amt, coin = s.get("count"), s.get("amount"), s.coin()
    who = many(n, "transaction") if n else "Spends"
    return f"{who}{since_baseline(s)} took {f'{amt} {coin}' if amt else coin} from the bridge's wallets that no allowed cost covers."


def rose_then_fell(s):
    return f"{held_less_owed(s)} had risen above the baseline{' of ' + s.get('baseline') if s.get('baseline') else ''}, and it has fallen since an earlier run."


def in_flight_not_checked(s):
    return f"{held_less_owed(s)} is {s.get('amount') + ' ' if s.get('amount') else ''}lower. That may be a payout on its way that could not be looked up, so it is not checked."


def coin_not_read(s):
    return f"The figures of {s.coin()} could not be read in full, so nothing is claimed about whether the bridge holds what it owes in it."


def not_in_rosen_list(s):
    return f"{word(s.get('coin')) or 'A coin'} is on the bridge's token list, and Rosen's public list of coins held does not have it."


def no_baseline(s):
    return f"There is no accepted baseline for {s.coin()} yet, so this run could not say whether its reserve has fallen."


def baseline_scale(s):
    return f"The baseline of {s.coin()} was recorded with another number of decimals than today's figures, so the two were not compared."


def differs(s):
    a, b = s.get("custody"), s.get("owed")
    return f"Our own figures for {s.coin()} and Rosen's do not agree" + (f": held differs by {a}, out on other chains by {b}." if a and b else ".")


def stuck(s):
    for chain, txid, role in ((s.get("from"), s.get("deposit"), "the deposit"), (s.get("to"), s.get("recorded"), "the payout, by Rosen's list")):
        s.cite(chain, txid, role)
    return f"{s.transfer(True)} has been on its way{' since ' + s.get('since') if s.get('since') else ''}, for more than {reserves.STUCK_AFTER_H} hours."


def unattributed(s):
    s.cite(s.get("from"), s.get("deposit"), "the deposit")
    return f"{s.transfer(True)} is for a coin this monitor cannot identify, so it is counted in no coin's figures."


def unpaid(s):
    s.cite(s.get("from"), s.get("deposit"), "the deposit")
    s.cite(s.get("to"), s.get("recorded"), "the payout, by Rosen's list")
    amt = f", {s.get('amount')} {s.coin()}," if s.get("amount") else ""
    mark = s.get("status")
    if s.get("completed"):
        return f"Rosen's list marks {s.transfer()}{amt} as completed, and it names no payout for it."
    if mark and re.fullmatch("[A-Za-z_]{3,20}", mark):
        return f"Rosen's list marks {s.transfer()}{amt} as {mark}, and no confirmed payout for it is known."
    return f"No confirmed payout is known for {s.transfer()}{amt} and it does not count as on its way."


def not_in_token_list(s):
    return f"A coin{s.on(s.get('chain'))} is not on the bridge's token list, so it is in no figure of this monitor."


def earlier_run(s):
    return "The saved figures of an earlier run could not be used, so today's running costs were compared with fewer runs."


def costs_not_measured(s):
    return f"The running costs of {s.coin()} could not be measured, so a fall in it cannot be told apart from ordinary costs."


def rosen_list(s):
    return "Rosen's public list of coins held could not be read, so our own figures were not compared with it."


def whole_check(s):
    return "The check of coins held against coins owed failed, so nothing is claimed about any coin."


def previous_run(s):
    return "The figures of the run before could not be read, so this run was not compared with it."


def chain_not_read(s):
    n = s.get("count")
    also = " or about payouts from it" if s.get("payouts") else ""
    return f"{chain_name(s.get('chain')) or 'A chain'} could not be read in full, so nothing is claimed about {many(n, 'coin') if n else 'the coins'} that need{'s' * (n == 1)} it{also}."


def size_not_known(s):
    return f"How large the difference in {s.coin()} is could not be measured, so it was not compared with the size that was reviewed."


def baseline_not_changed(s):
    return "A new baseline was asked for and not accepted, so the old one still counts."


def fall_accepted(s):
    return "A lower figure was accepted as the new baseline of a coin. The reason given is in the full text."


def refused_accepted(s):
    return "A new baseline was accepted for a coin although some spends were covered by no allowed cost. The reason given is in the full text."


RESERVES = {
    "BALANCE FELL": balance_fell, "UNEXPLAINED RISE": balance_rose, "SPEND NOT ALLOWED FOR": spend_not_allowed, "ROSE, THEN FELL": rose_then_fell,
    "IN-FLIGHT PAYOUT NOT CHECKED": in_flight_not_checked, "NOT READ": coin_not_read, "NOT IN ROSEN API": not_in_rosen_list, "NO BASELINE": no_baseline,
    "BASELINE SCALE": baseline_scale, "DIFFERS FROM ROSEN API": differs, "STUCK": stuck, "UNATTRIBUTED EVENT": unattributed, "UNPAID EVENT, NOT REVIEWED": unpaid,
    "NOT IN TOKEN MAP": not_in_token_list, "EARLIER RUN NOT USED": earlier_run, "RUNNING COSTS NOT MEASURED": costs_not_measured, "PREVIOUS RUN NOT READ": previous_run,
    "BASELINE NOT CHANGED": baseline_not_changed, "FALL ACCEPTED AS BASELINE": fall_accepted, "REFUSED SPENDS ACCEPTED": refused_accepted}
# lines of the reserve check that have a kind of the table and are about something else, by the second part of their key and what follows
OTHER = {"not-read/the-rosen-asset-list": rosen_list, "not-read/the-whole-check": whole_check, "chain-not-read": chain_not_read, "size-not-known": size_not_known}


def fall_facts(a):
    """The figures of BALANCE FELL. a: the coin in the custody document."""
    base, now, D = a["baseline"]["balance"], a["balance"], a["dust"]["decimals"]
    show = lambda raw: short(raw, D)
    fall, dust, c = base["raw"] - now["raw"] if base["decimals"] == now["decimals"] else 0, a["dust"]["raw"], a.get("running_costs")
    part = (a.get("fall_not_checked") or {"of_the_fall": {"raw": 0}})["of_the_fall"]["raw"]
    f = {"fall": show(fall) if fall > 0 else None}
    if c and c.get("status") != "measured":
        return f | {"why": "costs not read"}
    left, gap = (c["not_explained"]["raw"], c["above_the_mark"]["raw"]) if c else (max(0, fall), 0)
    rest = max(left, gap) - part
    why = "worse" if rest <= dust else "since an earlier run" if gap > left else "flight" if part else None
    f |= {"rest": show(rest) if rest > 0 else None, "part": part > 0, "all": rest == fall, "why": why}
    if fall > 0 and rest > 0 and why in ("flight", None):       # the sentence has both
        f["fall"], f["rest"] = short_two(fall, rest, D)
    return f


def coin_facts(kind, a):
    """What a line about one coin says, from the coin in the custody document."""
    f = {"coin": a["asset"], "chain": a["home_chain"], "baseline": day((a.get("baseline") or {}).get("accepted"))}
    costs = a.get("running_costs") or {}
    refused = [x["txid"] for x in costs.get("refused_spends") or ()][-REFUSED_CITED:]
    if kind == "BALANCE FELL":
        f |= fall_facts(a) | {"refused": refused}
    elif kind == "SPEND NOT ALLOWED FOR" and (costs.get("refused") or {}).get("raw"):
        f |= {"amount": status.short_figure(costs["refused"]), "count": costs["refused_count"], "refused": refused}
    elif kind == "UNEXPLAINED RISE" and a.get("unexplained_rise"):
        f["rise"] = status.short_figure(a["unexplained_rise"])
    elif kind == "IN-FLIGHT PAYOUT NOT CHECKED" and a.get("fall_not_checked"):
        f["amount"] = status.short_figure(a["fall_not_checked"]["amount"])
    elif kind == "DIFFERS FROM ROSEN API" and a["custody"]["difference"]:
        f |= {k: status.short_figure(a[there]["difference"]) for k, there in (("custody", "custody"), ("owed", "circulating"))}
    return f


def event_facts(n, a, known):
    """The facts of a transfer that the reserve check has under a coin, by its number. What the coin does not have comes from the event list."""
    f = known.facts(known.by_number.get(n)) | {"n": n}
    x = next((x for field in ("pending", "taken_in_not_paid_out") for x in ((a or {}).get(field) or {"events": ()})["events"] if number(x["id"]) == n), None)
    if x:
        f |= {"from": x["from"], "to": x["to"], "deposit": x["source_tx"], "recorded": known.payout_id(x["to"], x["payment_tx"]), "since": day(x["since"]), "amount": status.short_figure(x["amount"]), "coin": a["asset"]}
    return f


def day(stamp):
    return stamp[:10] if re.match("[0-9]{4}-[0-9]{2}-[0-9]{2}", str(stamp or "")) else None


def reserve_kind(text):
    """The kind of the table that a line of the reserve check begins with, or the text."""
    return next((k for k in RESERVES if text.startswith(k)), text)


def of_reserve(kind, facts, other=None):
    """other: a part of OTHER, for a line that is not what its kind says."""
    s = Say(**facts)
    return s.said(OTHER[other](s)) if other else say(RESERVES, kind, facts)


# ---------------------------------------------------------------- the run itself

STEPS = {"events": "Rosen's list of transfers", "payouts": "the payouts from the bridge's wallets", "triggers": "the records of transfers on Ergo",
         "reserves": "coins held against coins owed", "traffic": "the traffic and the fees", "watchers": "the registered watchers",
         "late": "how long recent transfers have waited"}     # never an alarm: its section says why it was not read
RUN = {"event-statuses": "What Rosen's list says about each transfer was not compared with the run before, so a change may be missing here.",
       "alarm-memory": "Something is wrong with this monitor's own memory of earlier alarms, so which alarms are new may not be right here.",
       "history-file": "The history on this page was not brought up to date by this run.",
       "status-file": "The file behind this page could not be made as usual, so its figures may be missing."}


def of_watchers(chain=None):
    name = "every chain" if chain is None else chain_name(chain) or "a chain"
    return Said(f"The registered watchers of {name} could not be read or did not add up, so none are shown.")


def of_run(name):
    if name in STEPS:
        return Said(f"This run could not check {STEPS[name]} as it should, so nothing is claimed about what is missing.")
    return Said(RUN.get(name, "This run could not do a part of its work, so nothing is claimed about that part."))


# ---------------------------------------------------------------- from the alarm memory

NAMED = re.compile(r"event ([0-9]+|not in the API list) \(([0-9a-f]{64})\) (\S+) to ([^\s,]+)")
IN_TEXT = {"closing": re.compile(r"(?:reward transaction|as a fraud by|:) ([0-9a-f]{64}) (?:of|on|pays|gives|names)\b"), "deposit": re.compile(r"source transaction (\S+?):(?: |$)"),
           "payment": re.compile(r"payment named on Ergo: (\S+?)(?:[.;]|$)")}
QUIET = re.compile(r": ([0-9]+) transfers have .*, and no trigger was spent since ([0-9-]{10} [0-9:]{5}) UTC \(transaction ([0-9a-f]{64})\); the oldest has waited ([0-9.]+) hours ")
PAID_BY = re.compile(r"(?:PAYOUT WITH NO TRIGGER: |: paid by )(\S+) (\S+) (?:of|at) ")


def of_memory(key, e, known):
    """The sentence of an alarm that this run did not raise. e: its entry in the alarm memory. The facts come from the key and the text."""
    kind, source, parts, text = e["kind"], e["source"], key.split("/"), e["text"].split(" AND ALSO ")[0]
    if source == "run":
        return of_run(parts[-1])
    if source == "watchers":
        return of_watchers(e["chain"])
    if source == "payouts":
        if parts[1] == "fees-not-read":
            return of_unread_fees()
        if parts[1] == "not-covered":
            return say(PAYOUTS, "NOT READ", {"chain": e["chain"], "role": parts[3], "partly": " spends read and checked, but " in text})
        return say(PAYOUTS, kind, payout_facts(kind, e["chain"], e["txid"], parts[-1] if parts[-1] != e["txid"] else None, known, text))
    if source == "reserves":
        other = next((k for k in OTHER if key.startswith(f"reserves/{k}")), None)
        f = {"chain": e["chain"], "coin": e["asset"]}
        if kind in ("STUCK", "UNPAID EVENT, NOT REVIEWED", "UNATTRIBUTED EVENT"):
            f |= known.facts(known.by_number.get(number(parts[-1]))) | {"n": number(parts[-1])}
        elif len(parts) > 3:
            f["baseline"] = day(parts[3])
        return of_reserve(reserve_kind(kind), f, other)
    f = {}
    if (m := NAMED.search(text)) and kind not in ("TWO TRIGGERS FOR ONE DEPOSIT", "ONE PAYMENT FOR TWO EVENTS"):
        f = {"n": number(m[1]), "from": m[3], "to": m[4]} | {k: found[1] for k, pattern in IN_TEXT.items() if (found := pattern.search(text))}
        f["payment"] = known.payout_id(f["to"], f.get("payment"))
    if kind == "BRIDGE HAS GONE QUIET" and (m := QUIET.search(text)):
        f = dict(zip(("waiting", "since", "last", "hours"), (int(m[1]), *m.groups()[1:])))
    if m := PAID_BY.search(text):
        f |= {"payout": (m[1], m[2]), "matched": " is matched to event " in text}
        if kind == "PAYOUT WITH NO TRIGGER":
            f |= known.facts(known.by_id.get(parts[1]))
    return say(TRIGGERS, kind, f)


# ---------------------------------------------------------------- the fields of the page

def letters(i):
    """0 -> A, 25 -> Z, 26 -> AA."""
    out = ""
    i += 1
    while i:
        i, rest = divmod(i - 1, 26)
        out = chr(65 + rest) + out
    return out


def together(said):
    """One Said for the alarms that have one key. The sentences that differ stand one after the other while there is room."""
    first, *rest = said
    text, txs = first.text, list(first.txs)
    for x in rest:
        if x.text == first.text and x.txs == first.txs:
            continue
        places = {}
        for i, tx in enumerate(x.txs):
            there = next((j for j, t in enumerate(txs) if t[:2] == tx[:2]), None)
            if there is None:
                txs.append(tx)
            else:
                txs[there] = (*tx[:2], both_roles(txs[there][2], tx[2]))
            places[i] = len(txs) - 1 if there is None else there
        more = re.sub(f"{MARK}([0-9]+){MARK}", lambda m: f"{MARK}{places[int(m[1])]}{MARK}", x.text)
        if more not in text and len(text) + len(more) < 200:
            text += f" {more}"
    return Said(text, first.event, first.route, txs)


class Letters:
    """The letters of one file."""

    def __init__(self):
        self.given = {}

    def fill(self, said):
        """{"plain", "event", "route", "txs"} with the letters in their places. A sentence that cannot be filled in uses up no letter."""
        given = dict(self.given)
        names = [given.setdefault((chain, txid), letters(len(given))) for chain, txid, _ in said.txs]
        out = {"plain": re.sub(f"{MARK}([0-9]+){MARK}", lambda m: names[int(m[1])], said.text), "event": said.event, "route": said.route,
                "txs": [{"label": name, "chain": chain, "txid": txid, "role": role} for name, (chain, txid, role) in zip(names, said.txs)]}
        self.given = given
        return out
