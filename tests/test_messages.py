"""Offline tests of tools/messages.py: the texts, what is due, the memory, and its place in the hourly run. No network.   python3 -m unittest tests.test_messages"""
import ast
import contextlib
import copy
import io
import json
import os
import pathlib
import re
import sys
import unittest
from unittest import mock

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from checks import late, reserves as R, status  # noqa: E402
import tools  # noqa: E402
from tools import messages as M, publish_live as P, telegram as T  # noqa: E402
from tests import test_late as L, test_publish_live, test_run  # noqa: E402

AT = "2031-01-05T14:40:00Z"
PAGE = "https://some-one.github.io/copy/"
LINK = f" Details: {PAGE}dashboard/#transfer-90607"
TX, TX_ERGO, TX_PAID = "ab" * 32, "cd" * 32, "0x" + "ef" * 32      # invented
LINKS = f" Deposit: https://chainz.cryptoid.info/firo/tx.dws?{TX}.htm Ergo: https://ergexplorer.com/transactions/{TX_ERGO}"
PAYOUT = f" Payout: https://etherscan.io/tx/{TX_PAID}"
WHAT = "Transfer 90607, 64.0 FIRO, Firo to Ethereum. Deposited 10:52 UTC, not paid after 3.8 hours. "
BEGIN = f"{WHAT}Watchers reported it on Ergo at 11:20 UTC. "
TOKEN, CHAT = "1234567890:AAinvented_token-for-tests000000000", "-1009990001112"       # invented
NO_BOT = "No bot is set up: the messages are only printed."
ago = lambda hours: R.stamp(R.seconds(AT) - int(hours * 3600))


def wallet(finding="enough", holds="100", needs="41.7", coin="1", fee="0.0012", token="rsFIRO", fee_coin="ETH", on_top=False, out="0", older=(), older_coin=(), was_read=True):
    """The finding, with figures as text. The two `enough` follow from them."""
    if finding == "not read":
        return {"finding": finding, "token": None, "fee": None, "older_unpaid": [], "wallet_was_read": was_read}
    raw = lambda x: int(R.Decimal(x) * 10 ** 8)
    figure = lambda x: late.figure(raw(x), 8)
    return {"finding": finding, "older_unpaid": list(older), "wallet_was_read": True, "token": {"name": token, "holds": figure(holds), "needs": figure(needs), "enough": raw(holds) >= raw(needs)},
            "fee": {"name": fee_coin, "holds": figure(coin), "needs": fee and figure(fee), "with_payouts": None if on_top else figure(out), "on_top": on_top, "older_unpaid": list(older_coin),
                    "enough": None if fee is None else raw(coin) - raw(needs if on_top else out) >= raw(fee)}}


def row(n=90607, state="slow", deposit="2031-01-05T10:52:00Z", hours="3.8", w=None, maybe=False, **more):
    return {"event": n, "event_id": f"id{n}", "from": "firo", "to": "ethereum", "token": {"from": "FIRO", "to": "rsFIRO"}, "amount": late.figure(64 * 10 ** 8, 8),
            "deposit": {"tx": TX, "time": deposit, "from_chain": True}, "trigger": {"tx": TX_ERGO, "time": "2031-01-05T11:20:00Z", "source": "our own table of Ergo"},
            "payout": {"tx": TX_PAID, "time": AT} if state == "processed" else None, "state": state, "maybe_paid": maybe, "hours": None if state in ("stopped", "not_read") else hours,
            "hot_wallet": (w or wallet()) if state == "slow" else None} | more


def block(*rows, left_out=(), error=None, unread=(), triggers_read=True):
    if error:
        return late.not_read(error)
    return {"read_error": None, "window_hours": 72, "payouts_read": AT, "triggers_read": triggers_read, "transfers": list(rows), "counts": [{"chain": c, "payouts_checked": c not in unread} for c in status.CHAINS], "left_out": [{"event": n, "why": "x"} for n in left_out]}


def slow_text(r, at=AT, page=None, triggers_read=True):
    return M.plain(M.slow_text(r, at, page, triggers_read))


def paid_text(r, page=None):
    return M.plain(M.paid_text(r, page))


class Texts(unittest.TestCase):
    def says(self, end, w=None, start=BEGIN, link=LINKS + LINK, page=PAGE, **more):
        self.assertEqual(slow_text(row(w=w, **more), AT, page), start + end + link)

    def test_enough(self):
        self.says("The Ethereum hot wallet holds enough to pay it.")

    def test_not_enough_of_the_token(self):
        self.says("The Ethereum hot wallet holds 12.5 rsFIRO and needs 41.7. It needs a top-up.", wallet("not enough", "12.5"))
        self.says("The Ethereum hot wallet holds 0.0 rsFIRO and needs 41.7. It needs a top-up.", wallet("not enough", "0", fee=None))

    def test_not_enough_coin_for_the_fee(self):
        self.says("The Ethereum hot wallet holds 0.0 ETH and needs 0.0012 for the chain fee. It needs a top-up.", wallet("not enough", coin="0"))
        self.says("The Ethereum hot wallet holds 50.000 ETH and needs 50.001 with the chain fee. It needs a top-up.",
                  wallet("not enough", "50", "50", "50", token="ETH", on_top=True))
        self.says("The Ethereum hot wallet holds 12.36 ETH and needs 12.37 with the chain fee. It needs a top-up.", wallet("not enough", "12.36", "12.31", "12.36", "0.06", "ETH", on_top=True))
        self.says("The Ethereum hot wallet holds 12.36 ETH and needs 12.37 with the chain fee for this and 2 older unpaid transfers. It needs a top-up.",
                  wallet("not enough", "12.36", "12.31", "12.36", "0.06", "ETH", on_top=True, older=[1], older_coin=[1, 2]))

    def test_the_older_unpaid_ones_are_named(self):
        self.says("The Ethereum hot wallet holds 12.5 rsFIRO and needs 41.7 for this and 1 older unpaid transfer. It needs a top-up.", wallet("not enough", "12.5", older=[5]))
        self.says("The Ethereum hot wallet holds 12.5 rsFIRO and needs 41.7 for this and 2 older unpaid transfers. It needs a top-up.", wallet("not enough", "12.5", older=[5, 6]))
        self.says("The Ethereum hot wallet holds 0.0020 ETH and needs 0.0022 for the chain fee, this payout and older unpaid ones. It needs a top-up.", wallet("not enough", coin="0.002", out="0.001", older_coin=[5]))
        self.says("The Ethereum hot wallet holds enough to pay it.", wallet(older=[5], older_coin=[5]))

    def test_a_real_block_with_older_ones(self):
        """5,000 ADA were asked for before. And an RSN transfer behind an older one in ADA, which takes most of the coin."""
        b = L.Blocks().make([L.event(1, 5), L.event(2, 6, amount=5_000_000_000)], [L.fee_row("ergo", 5)], wallets=L.with_hot("ergo", 10 ** 12, cardano_ADA=1_500_000_000))
        w = {r["event"]: r["hot_wallet"] for r in b["transfers"]}
        self.assertEqual(M.wallet_text("Ergo", w[1]), "The Ergo hot wallet holds 1,500.0 rsADA and needs 5,940.0 for this and 1 older unpaid transfer. It needs a top-up.")
        self.assertEqual(M.wallet_text("Ergo", w[2]), "The Ergo hot wallet holds 1,500.0 rsADA and needs 4,970.0. It needs a top-up.")
        b = L.Blocks().make([L.event(1, 5, "cardano", "ergo", "RSN", 100_000_000), L.event(2, 6, "cardano", "ergo", "rsADA", 500_000_000)], [L.fee_row("cardano", 400_000)],
                            wallets=L.with_hot("cardano", 50_000_000, ergo_RSN=10 ** 12))
        w = {r["event"]: r["hot_wallet"] for r in b["transfers"]}
        self.assertEqual((w[1]["older_unpaid"], w[1]["fee"]["older_unpaid"]), ([], [2]))
        self.assertEqual(M.wallet_text("Cardano", w[1]), "The Cardano hot wallet holds 50.0 ADA and needs 476.4 for the chain fee, this payout and older unpaid ones. It needs a top-up.")

    def test_a_payment_that_only_the_list_names_holds_the_message(self):
        """The list was read after the payouts and names a payment: the wallet is emptied by it. No message says that it is not paid or that a top-up is needed."""
        AT = R.stamp(L.AT + 300)
        paid = L.event(1, 3.4, state="COMPLETED", paymentTxId=L.h(7))
        b = L.Blocks().make([paid], [L.fee_row("ergo", 5)], wallets=L.with_hot("ergo", 10 ** 12, cardano_ADA=5))
        self.assertEqual(M.decide(b, {}, AT, None), ({}, []))
        b = L.Blocks().make([paid | {"status": "processing", "paymentTxId": None}], [L.fee_row("ergo", 5)], wallets=L.with_hot("ergo", 10 ** 12, cardano_ADA=5))
        memory, due = M.decide(b, {}, AT, None)
        self.assertEqual((len(memory), len(due), "It needs a top-up." in due[0]), (1, 1, True))       # nobody names a payment: the message comes

    def test_the_coin_that_goes_out_with_the_payouts_counts(self):
        """The wallet can hold the fee and still lack coin. Then the sum is what it needs."""
        self.says("The Ethereum hot wallet holds 0.0020 ETH and needs 0.0022 for the chain fee and for what goes out with the payout. It needs a top-up.", wallet("not enough", coin="0.002", out="0.001"))
        self.says("The Ethereum hot wallet holds 0.0 ETH and needs 0.0012 for the chain fee. It needs a top-up.", wallet("not enough", coin="0", out="0"))

    def test_neither_is_enough(self):
        self.says("The Ethereum hot wallet holds 12.5 rsFIRO and needs 41.7. It holds 0.0 ETH and needs 0.0012 for the chain fee. It needs a top-up.", wallet("not enough", "12.5", coin="0"))
        self.says("The Ethereum hot wallet holds 12.5 ETH and needs 41.7. It needs a top-up.", wallet("not enough", "12.5", coin="12.5", token="ETH", on_top=True))

    def test_two_amounts_that_differ_never_read_alike(self):
        self.says("The Ethereum hot wallet holds 41.69 rsFIRO and needs 41.70. It needs a top-up.", wallet("not enough", "41.69"))
        self.says("The Ethereum hot wallet holds 0.00001 ETH and needs 0.00002 for the chain fee. It needs a top-up.", wallet("not enough", coin="0.00001", fee="0.00002"))

    def test_the_fee_is_not_known(self):
        self.says("The Ethereum hot wallet holds enough rsFIRO. Whether it has enough ETH for the chain fee could not be judged.", wallet("fee not known", fee=None))

    def test_the_wallet_was_not_read(self):
        self.says("The Ethereum hot wallet was not read.", wallet("not read", was_read=False))
        self.says("It is not known whether the Ethereum hot wallet holds enough to pay it.", wallet("not read"))

    def test_a_real_wallet_that_was_read_is_not_said_to_be_not_read(self):
        unknown = "It is not known whether the Ergo hot wallet holds enough to pay it."
        for events, wallets, want in (([L.event(1, 5, amount="x")], L.CUSTODY, unknown), ([L.event(1, 5), L.event(2, 6, amount="x")], L.CUSTODY, unknown),
                                      ([L.event(1, 5)], L.with_hot("ergo", cardano_ADA=None), unknown), ([L.event(1, 5)], None, "The Ergo hot wallet was not read.")):
            b = L.Blocks().make(events, [L.fee_row("ergo", 5)], wallets=wallets)
            self.assertEqual(M.wallet_text("Ergo", b["transfers"][0]["hot_wallet"]), want)

    def test_a_finding_that_is_new_is_not_guessed(self):
        with self.assertRaises(ValueError):
            slow_text(row(w=wallet("perhaps")), AT, PAGE)

    def test_the_time_from_the_list_is_labelled(self):
        for on_chain, end in ((True, ""), (False, " Deposit time from Rosen's list.")):
            d = {"tx": TX, "time": "2031-01-05T10:52:00Z", "from_chain": on_chain}
            self.assertEqual(slow_text(row() | {"deposit": d}, AT, PAGE), f"{BEGIN}The Ethereum hot wallet holds enough to pay it.{end}{LINKS}{LINK}")
            self.assertEqual(paid_text(row(state="processed", hours="9.4") | {"deposit": d}, PAGE), f"Transfer 90607 was paid after 9.4 hours.{end}{PAYOUT}{LINK}")

    def test_the_date_of_an_earlier_day(self):
        self.says("The Ethereum hot wallet holds enough to pay it.", deposit="2031-01-04T23:59:00Z", hours="14.6",
                  start="Transfer 90607, 64.0 FIRO, Firo to Ethereum. Deposited 2031-01-04 23:59 UTC, not paid after 14.6 hours. Watchers reported it on Ergo at 11:20 UTC. ")

    def test_without_an_address_there_is_no_link(self):
        self.says("The Ethereum hot wallet holds enough to pay it.", link=LINKS, page=None)
        self.assertEqual(paid_text(row(state="processed", hours="9.4"), None), f"Transfer 90607 was paid after 9.4 hours.{PAYOUT}")

    def test_an_amount_that_was_not_read(self):
        self.says("It is not known whether the Ethereum hot wallet holds enough to pay it.", wallet("not read"), amount=None, token={"from": None, "to": None}, start=BEGIN.replace("64.0 FIRO", "amount not known"))

    def test_it_is_one_line(self):
        self.assertEqual(slow_text(row(token={"from": "A\nB", "to": "x"}), AT, None).count("\n"), 0)
        text = slow_text(row(token={"from": "A\x1b[31m\u202eB\x07", "to": "x"}), AT, None)
        self.assertTrue(text.isprintable(), ascii(text))
        self.assertIn("64.0 A?[31m?B?, Firo", text)

    def test_the_names_are_those_of_the_page(self):
        self.assertIn(", Bitcoin Runes to Ethereum. ", slow_text(row(**{"from": "bitcoin-runes"}), AT, None))

    def test_on_real_blocks(self):
        """What checks/late.py makes, for each finding."""
        rows, ada = [L.fee_row("ergo", 1_500_000)], 970_000_000
        cases = ((L.with_hot("ergo", 10 ** 9, cardano_ADA=ada), rows, "holds enough to pay it."), (L.with_hot("ergo", 10 ** 9, cardano_ADA=0), rows, "holds 0.0 rsADA and needs 970.0. It needs a top-up."),
                 (L.with_hot("ergo", 0, cardano_ADA=ada), rows, (r"holds 0\.0 ERG and needs [0-9.]+ for the chain fee( and for what goes out with the payout)?\. It needs a top-up\.")),
                 (L.with_hot("ergo", 10 ** 9, cardano_ADA=ada), [], "holds enough rsADA. Whether it has enough ERG for the chain fee could not be judged."), (None, rows, "was not read."))
        for wallets, payouts, end in cases:
            for lost in ((), (1,)):
                b = L.Blocks().make([L.event(1, 5)], payouts, wallets=wallets, lost=lost)
                new, due = M.decide(b, {}, R.stamp(L.AT), None)
                begin = f"Transfer 1, 1,000.0 ADA, Cardano to Ergo. Deposited {b['transfers'][0]['deposit']['time'][11:16]} UTC, not paid after {'4.9' if lost else '5.0'} hours. Whether the watchers reported it on Ergo was not read. The Ergo hot wallet "
                label = " Deposit time from Rosen's list." if lost else ""
                self.assertEqual(len(due), 1)
                self.assertRegex(due[0], f"^{re.escape(begin)}{end}{re.escape(label)} Deposit: https://cardanoscan.io/transaction/{L.h(1)}$")
                self.assertTrue(M.usable({"transfers": json.loads(json.dumps(new))}))


    def test_a_real_wallet_that_lacks_only_the_coin_that_goes_out(self):
        e = L.event(1, 5, "cardano", "ergo", "RSN", 100_000_000)
        minimum = L.P.MINIMUM["cardano"]
        for coin, finding in ((minimum + 400_000, "enough"), (minimum + 399_999, "not enough"), (400_000, "not enough")):
            b = L.Blocks().make([e], [L.fee_row("cardano", 400_000)], wallets=L.with_hot("cardano", coin, ergo_RSN=10 ** 12))
            w = b["transfers"][0]["hot_wallet"]
            text = M.wallet_text("Cardano", w)
            self.assertEqual((w["finding"], w["token"]["enough"]), (finding, True))
            if finding == "not enough":
                self.assertRegex(text, r"^The Cardano hot wallet holds [\d.]+ ADA and needs [\d.]+ for the chain fee and for what goes out with the payout\. It needs a top-up\.$")
                holds, needs = (R.Decimal(x) for x in re.findall(r"(?:holds|needs) ([\d.]+)", text))
                self.assertLess(holds, needs)
        self.assertEqual((holds, needs), (R.Decimal("0.4"), R.Decimal(minimum + 400_000) / 10 ** 6))

    def test_a_real_transfer_that_is_paid_after_the_window_of_its_deposit(self):
        e = L.event(1, 80)
        slow = L.Blocks().make([L.event(1, 5)], [])["transfers"][0]
        memory, _ = M.decide(block(slow) | {"payouts_read": R.stamp(L.AT)}, {}, R.stamp(L.AT), None)
        for lost in ((), (1,)):
            b = L.Blocks().make([e], [L.match(e, 79)], lost=lost)
            new, due = M.decide(b, memory, R.stamp(L.AT), None)
            label = " Deposit time from Rosen's list." if lost else ""
            self.assertEqual(due, [f"Transfer 1 was paid after {b['transfers'][0]['hours']} hours.{label} Payout: https://ergexplorer.com/transactions/{L.h(5001)}"])
            self.assertEqual(new[e["eventId"]]["closed"]["why"], "paid")


class Links(unittest.TestCase):
    NASTY = 'A<b>&"C'

    def test_the_three_cases_of_the_report_on_ergo(self):
        link = f" Ergo: https://ergexplorer.com/transactions/{TX_ERGO}"
        for trigger, read, want, linked in (({"tx": TX_ERGO, "time": "2031-01-05T11:20:00Z"}, True, "Watchers reported it on Ergo at 11:20 UTC.", True),
                                            ({"tx": TX_ERGO, "time": "2031-01-04T23:58:00Z"}, True, "Watchers reported it on Ergo at 2031-01-04 23:58 UTC.", True),
                                            (None, True, "The watchers have not handed it to the guards on Ergo yet.", False), (None, False, "Whether the watchers reported it on Ergo was not read.", False),
                                            ({"tx": TX_ERGO, "time": None}, True, "A watcher report on Ergo is known, its time was not read.", True),
                                            ({"tx": TX_ERGO, "time": None}, False, "A watcher report on Ergo is known, its time was not read.", True)):
            text = slow_text(row(trigger=trigger), triggers_read=read)
            self.assertTrue(text.startswith(f"{WHAT}{want} The Ethereum hot wallet"), text)
            self.assertEqual((link in text, "Ergo: " in text), (linked, linked))

    def test_the_cases_on_real_blocks(self):
        """What checks/late.py makes: the run has no table, a table without the transfer, one that ended 9 hours ago, a table with it, and only Rosen's list names a report."""
        e, t = L.event(1, 5), {"event": L.h(1 + 10 ** 6), "height": 1, "box": L.h(3), "tx": L.h(4), "time": L.AT - 3600}
        table = lambda *rows, age=1200: {"table": {"triggers": {x["box"]: x for x in rows}, "meta": {"scanned_to_time": L.AT - age}}}
        at = R.stamp(L.AT)
        for scan, more, want in ((None, {}, "Whether the watchers reported it on Ergo was not read."), (table(), {}, "The watchers have not handed it to the guards on Ergo yet."),
                                 (table(age=9 * 3600), {}, "Whether the watchers reported it on Ergo was not read."),
                                 (table(t | {"event": "other"}), {}, "The watchers have not handed it to the guards on Ergo yet."), (table(t), {}, f"Watchers reported it on Ergo at {R.stamp(L.AT - 3600)[11:16]} UTC."),
                                 (table(), {"triggerTxId": L.h(4)}, "A watcher report on Ergo is known, its time was not read."), (None, {"triggerTxId": L.h(4)}, "A watcher report on Ergo is known, its time was not read.")):
            b = L.Blocks().make([e | more], [], scan)
            _, due = M.decide(b, {}, at, None)
            self.assertIn(f" hours. {want} The Ergo hot wallet", due[0])
            self.assertEqual(f" Ergo: https://ergexplorer.com/transactions/{L.h(4)}" in due[0], "not handed" not in want and "Whether" not in want)

    def test_how_many_watchers_reported_it(self):
        yet = "The watchers have not handed it to the guards yet."
        plain, unread = "The watchers have not handed it to the guards on Ergo yet.", "Whether the watchers reported it on Ergo was not read."
        same, before = "2031-01-05T14:12:00Z", "2031-01-04T23:58:00Z"
        for n, m, t, want in ((21, 23, same, f"By 14:12 UTC 21 watchers had reported it on Ergo, 23 are needed now. {yet}"), (2, 23, before, f"By 2031-01-04 23:58 UTC 2 watchers had reported it on Ergo, 23 are needed now. {yet}"),
                              (21, None, same, f"By 14:12 UTC 21 watchers had reported it on Ergo. {yet}"), (1234, 2345, same, f"By 14:12 UTC 1234 watchers had reported it on Ergo, 2345 are needed now. {yet}"),
                              (1, 23, same, f"By 14:12 UTC 1 watcher had reported it on Ergo, 23 are needed now. {yet}"), (1, None, before, f"By 2031-01-04 23:58 UTC 1 watcher had reported it on Ergo. {yet}"),
                              (0, 23, same, "By 14:12 UTC no watcher had reported it on Ergo, 23 are needed now."), (0, None, same, "By 14:12 UTC no watcher had reported it on Ergo."),
                              (0, 23, before, "By 2031-01-04 23:58 UTC no watcher had reported it on Ergo, 23 are needed now."), (None, 23, None, plain), (None, None, None, plain), (None, 23, same, plain),
                              *((n, 23, bad, plain) for n in (0, 1, 21) for bad in (None, "", "x", "14:12", "2031-01-05 14:12:00", 5, True, [], {}))):
            r = row(trigger=None, reports={"count": n, "needed": m, "at": t})
            with self.subTest(n=n, m=m, t=t):
                self.assertEqual(slow_text(r), f"{WHAT}{want} The Ethereum hot wallet holds enough to pay it. Deposit: https://chainz.cryptoid.info/firo/tx.dws?{TX}.htm")
                self.assertIn(f" hours. {unread} The Ethereum", slow_text(r, triggers_read=False))
                self.assertIn("Watchers reported it on Ergo at 11:20 UTC.", slow_text(r | {"trigger": row()["trigger"]}))
        for more in ({}, {"reports": None}, {"reports": {"count": 21, "needed": 23}}, {"reports": {"count": 0, "needed": None}}):        # a row of an earlier version
            self.assertIn(f" hours. {plain} The Ethereum", slow_text(row(trigger=None, **more)))
            for read in (False, None):
                self.assertIn(f" hours. {unread} The Ethereum", slow_text(row(trigger=None, **more), triggers_read=read))

    def test_the_numbers_of_a_real_block(self):
        """What checks/late.py makes of the table and of the watchers, in the message that is due and in the one that is posted in a later run."""
        e, at = L.event(1, 5), R.stamp(L.AT)
        by, yet = f"By {R.stamp(L.AT - 1200)[11:16]} UTC", "The watchers have not handed it to the guards yet."
        for rows, want in (({e["eventId"]: L.commitments((4, None), (9, None))}, f"{by} 2 watchers had reported it on Ergo, 23 are needed now. {yet}"),
                           ({e["eventId"]: L.commitments((4, None))}, f"{by} 1 watcher had reported it on Ergo, 23 are needed now. {yet}"), ({}, f"{by} no watcher had reported it on Ergo, 23 are needed now."),
                           ({e["eventId"]: L.commitments(boxes=[[4, L.h(600), 2000, None], [9, L.h(601), 2001, None]])}, f"{by} 1 watcher had reported it on Ergo, 23 are needed now. {yet}"),     # the table ends at 2000
                           ({e["eventId"]: L.commitments((4, L.h(700)), (9, L.h(701)))}, "The watchers have not handed it to the guards on Ergo yet."),       # all taken back
                           ({e["eventId"]: L.commitments(returned=[4, 9])}, "The watchers have not handed it to the guards on Ergo yet.")):
            b = L.Blocks().make([e], [], L.table(rows), watch=L.agree(cardano=23))
            memory, due = M.decide(b, {}, at, None)
            self.assertIn(f" hours. {want} The Ergo hot wallet", due[0])
            posts = []
            M.deliver(memory, b, at, None, lambda text: posts.append(text) or T.Reply(True, None, None, False, None), lambda *a: None)
            self.assertEqual(len(posts), 1)
            self.assertIn(f" hours. {want} The Ergo hot wallet", posts[0])

    def test_nobody_is_said_as_of_the_end_of_the_table(self):
        """The table ends 28 minutes before the payouts were read. What was reported since is not in it."""
        b = L.Blocks().make([L.event(1, 3.2)], [], L.table({}, age=28 * 60))
        _, due = M.decide(b, {}, R.stamp(L.AT + 600), None)
        self.assertIn(f" hours. By {R.stamp(L.AT - 28 * 60)[11:16]} UTC no watcher had reported it on Ergo. The Ergo hot wallet", due[0])
        self.assertNotIn("on Ergo yet", due[0])

    def test_a_payout_link_only_with_an_id(self):
        r = row(state="processed", hours="9.4")
        self.assertEqual(paid_text(r, PAGE), f"Transfer 90607 was paid after 9.4 hours.{PAYOUT}{LINK}")
        for payout in (None, {"tx": None}, {}):
            self.assertEqual(paid_text(r | {"payout": payout}, PAGE), f"Transfer 90607 was paid after 9.4 hours.{LINK}")

    def test_both_renderings(self):
        r = row(token={"from": self.NASTY, "to": "x"}, w=wallet("not enough", "12.5", token=self.NASTY))
        message = M.slow_text(r, AT, PAGE, True)
        wallet_says = "The Ethereum hot wallet holds 12.5 {} and needs 41.7. It needs a top-up."
        self.assertEqual(M.plain(message), BEGIN.replace("FIRO", self.NASTY) + wallet_says.format(self.NASTY) + LINKS + LINK)
        safe = 'A&lt;b&gt;&amp;"C'
        self.assertEqual(M.markup(message), BEGIN.replace("FIRO", safe) + wallet_says.format(safe) + f'\n<a href="https://chainz.cryptoid.info/firo/tx.dws?{TX}.htm">Deposit</a> · '
                         f'<a href="https://ergexplorer.com/transactions/{TX_ERGO}">Ergo</a> · <a href="{PAGE}dashboard/#transfer-90607">Details</a>')
        paid = M.paid_text(row(state="processed", hours="9.4"), PAGE)
        self.assertEqual(M.markup(paid), f'Transfer 90607 was paid after 9.4 hours.\n<a href="https://etherscan.io/tx/{TX_PAID}">Payout</a> · <a href="{PAGE}dashboard/#transfer-90607">Details</a>')
        self.assertEqual(M.markup(M.Message("x", [])), "x")
        self.assertEqual(M.markup(M.Message("x", [("A", 'https://x.test/?a=1&b="2"<')])), 'x\n<a href="https://x.test/?a=1&amp;b=&quot;2&quot;&lt;">A</a>')

    def test_the_table_is_that_of_the_page(self):
        page = (ROOT / "dashboard/index.html").read_text()
        table = json.loads(re.search(r"const TX_PAGES = (\{.*?\n\});", page, re.S)[1])
        self.assertEqual({k: tuple(x) for k, x in table.items()}, M.TX_PAGES)
        self.assertEqual(set(M.TX_PAGES), set(status.CHAINS))
        self.assertIn("const TX_ID = /^[0-9a-f]{64}$/i, TX_ID_0X = /^0x[0-9a-f]{64}$/i;", page)
        self.assertIn('t.chain === "ethereum" || t.chain === "binance" ? TX_ID_0X : TX_ID', page)

    def test_every_chain_has_its_address(self):
        for chain, (before, after) in M.TX_PAGES.items():
            tx = TX_PAID if chain in ("ethereum", "binance") else TX
            self.assertEqual(M.tx_link("Deposit", chain, tx), [("Deposit", f"{before}{tx}{after}")])

    def test_what_is_no_id_gives_no_link(self):
        bad = ("", "ab" * 31, "ab" * 33, "ab" * 5000, "xy" * 32, f"{TX}\n", f" {TX}", f'{TX[:-2]}">', f"{TX[:-3]}/..", "0x", None, 7, [TX], {"a": 1}, TX_PAID + "0", "０" * 64)
        for tx in bad:
            for chain in M.TX_PAGES:
                self.assertEqual(M.tx_link("Deposit", chain, tx), [], (chain, tx))
        self.assertEqual((M.tx_link("x", "ethereum", TX), M.tx_link("x", "bitcoin", TX_PAID)), ([], []))      # not in the form of that chain
        r = row(deposit="2031-01-05T10:52:00Z", trigger={"tx": "no id", "time": "2031-01-05T11:20:00Z"})
        r["deposit"]["tx"] = "javascript:x"
        self.assertEqual(slow_text(r, AT, PAGE), f"{BEGIN}The Ethereum hot wallet holds enough to pay it.{LINK}")
        with mock.patch.dict(M.TX_PAGES, clear=True):       # a chain without an entry: the sentence stays
            self.assertEqual(slow_text(row()), f"{BEGIN}The Ethereum hot wallet holds enough to pay it.")


class Due(unittest.TestCase):
    def go(self, memory, *rows, at=AT, **more):
        before = copy.deepcopy(memory)
        new, due = M.decide(block(*rows, **more), memory, at, PAGE)
        self.assertEqual(memory, before)
        self.assertTrue(M.usable({"transfers": new}))
        return new, due

    def test_slow_once_then_paid_once(self):
        memory, due = self.go({}, row())
        self.assertEqual((len(due), memory["id90607"]), (1, {"event": 90607, "event_id": "id90607", "to": "ethereum", "first_slow": AT, "slow": {"due": AT, "text": due[0], "sent": None}, "paid": None, "closed": None}))
        for again in (row(hours="4.1"), row(state="not_read"), row(state="active", hours="2.9"), row(hours="5.1", w=wallet("not enough", "0"))):
            new, due = self.go(memory, again)
            self.assertEqual((new, due), (memory, []))
        memory, due = self.go(memory, row(state="processed", hours="9.4"), at="2031-01-05T21:00:00Z")
        self.assertEqual(due, [f"Transfer 90607 was paid after 9.4 hours.{PAYOUT}{LINK}"])
        self.assertEqual((memory["id90607"]["paid"], memory["id90607"]["closed"]), ({"due": "2031-01-05T21:00:00Z", "text": due[0], "sent": None}, {"at": "2031-01-05T21:00:00Z", "why": "paid"}))
        for again in (row(state="processed", hours="9.4"), row(hours="9.9"), row(state="stopped")):
            self.assertEqual(self.go(memory, again), (memory, []))
        self.assertEqual(self.go(memory), (memory, []))

    def test_no_message_for_the_others(self):
        for state in ("active", "processed", "stopped", "not_read"):
            self.assertEqual(self.go({}, row(state=state)), ({}, []))

    def test_the_window(self):
        for deposit, n in ((ago(72), 1), (R.stamp(R.seconds(ago(72)) - 1), 0)):
            memory, due = self.go({}, row(deposit=deposit))
            self.assertEqual((len(due), memory["id90607"]["slow"] is not None, memory["id90607"]["closed"] is None), (n, bool(n), bool(n)))
        self.assertIn("older than 72 hours", memory["id90607"]["closed"]["why"])
        for later in (row(deposit=ago(80)), row(state="processed", deposit=ago(80))):
            self.assertEqual(self.go(memory, later), (memory, []))
        memory, _ = self.go({}, row())
        self.assertEqual(self.go(memory, row(deposit=ago(80)))[0], memory)      # it had its message inside the window
        self.assertEqual(len(self.go(memory, row(state="processed", deposit=ago(80)))[1]), 1)

    def test_stopped_and_gone_close_without_a_message(self):
        first, _ = self.go({}, row())
        for rows, why in (((row(state="stopped"),), "stopped"), ((), "no longer in the list")):
            memory, due = self.go(first, *rows)
            self.assertEqual((due, memory["id90607"]["closed"], memory["id90607"]["slow"]), ([], {"at": AT, "why": why}, first["id90607"]["slow"]))
            for later in (row(state="processed"), row()):
                self.assertEqual(self.go(memory, later), (memory, []))

    def test_a_row_that_could_not_be_used_once_is_not_gone(self):
        first, _ = self.go({}, row())
        self.assertEqual(self.go(first, left_out=[90607]), (first, []))
        self.assertEqual(self.go(first, left_out=[1])[0]["id90607"]["closed"]["why"], "no longer in the list")

    def test_a_possible_payout_holds_the_message(self):
        """No message and no entry while a payout was seen that may be its own. Then the message, or none when it was that payout."""
        self.assertEqual(self.go({}, row(maybe=True)), ({}, []))
        self.assertEqual(self.go({}, row(state="processed")), ({}, []))
        memory, due = self.go({}, row(hours="4.1"))
        self.assertEqual((len(due), memory["id90607"]["first_slow"]), (1, AT))
        self.assertEqual(self.go(memory, row(maybe=True)), (memory, []))
        self.assertEqual(len(self.go(memory, row(state="processed"))[1]), 1)
        e = L.event(1, 5)
        for rows, n in (([L.weak_match(e, 1)], 0), ([L.match(e, 1, time="unconfirmed")], 0), ([], 1)):
            new, due = M.decide(L.Blocks().make([e], rows), {}, R.stamp(L.AT), None)
            self.assertEqual((len(new), len(due)), (n, n))

    def test_the_paid_message_comes_after_a_history_that_was_not_read(self):
        """The list leaves out a finished transfer of which nobody knows whether it was paid. It is not gone, so its entry stays open. Through the choice of the rows and the block."""
        at = R.stamp(L.AT)
        memory, _ = M.decide(L.Blocks().make([L.event(1, 5)]), {}, at, None)

        def later(memory, e, rows=(), unread=()):
            doc = L.payout_file(rows, unread)
            b = late.block(L.step_file(late.candidates([e], doc, L.AT)), doc, None, L.CUSTODY)
            return b, *M.decide(b, memory, at, None)
        for hours in (74, 90):
            e = L.event(1, hours, state="COMPLETED")
            b, new, due = later(memory, e, unread=["ergo"])
            self.assertEqual((b["transfers"], new, due), ([], memory, []))
            self.assertEqual(later(new, e, [L.match(e, hours - 1)])[2], [f"Transfer 1 was paid after {hours - 1}.0 hours. Payout: https://ergexplorer.com/transactions/{L.h(5001)}"])
            self.assertEqual(later(memory, e, unread=["binance"])[1][e["eventId"]]["closed"], None)      # looked for and not found: it is in the list
        gone = L.event(1, 300, state="REJECTED")
        self.assertEqual(later(memory, gone, unread=["binance"])[1][gone["eventId"]]["closed"]["why"], "no longer in the list")
        old = {k: {a: x for a, x in entry.items() if a != "to"} for k, entry in memory.items()}      # an entry of an earlier version is closed as before
        self.assertTrue(M.usable({"transfers": old}))
        self.assertEqual(later(old, e, unread=["ergo"])[1][e["eventId"]]["closed"]["why"], "no longer in the list")

    def test_two_numbers_with_one_id(self):
        first, second = row(1), row(2, state="processed", hours="4.0") | {"event_id": "id1"}
        memory, due = self.go({}, second, first)
        self.assertEqual((len(due), memory["id1"]["event"], memory["id1"]["closed"]), (1, 1, None))
        for state in ("processed", "stopped"):
            self.assertEqual(self.go(memory, second | {"state": state}, first), (memory, []))
        self.assertEqual(len(self.go(memory, second, row(1, state="processed"))[1]), 1)

    def test_several_at_once_the_oldest_deposit_first(self):
        memory, _ = self.go({}, row(1))
        _, due = self.go(memory, row(3, deposit=ago(4)), row(2, deposit=ago(5)), row(1, state="processed", deposit=ago(6)))
        self.assertEqual([x.split()[1].strip(",") for x in due], ["1", "2", "3"])


class Memory(test_publish_live.Case):
    """In a folder as `stage` builds it."""

    def setUp(self):
        super().setUp()
        self.tree = self.dir / "tree"
        self.path = self.tree / M.MEMORY

    def put(self, b, at=AT):
        self.write(self.tree, M.STATUS, json.dumps({"generated": at, "recent_transfers": b}))

    def go(self, repository="Some-One/copy"):
        text = P.slow_transfers(self.tree, repository)
        self.assertNotIn(str(self.dir), text)
        self.assertNotIn(str(ROOT), text)
        self.assertEqual([p.name for p in (self.tree / "state").glob("*.tmp")], [])
        if text.startswith("The messages about slow transfers were not made"):
            return text
        self.assertEqual(text.splitlines().count(NO_BOT), 1, text)
        return text.replace(f"{NO_BOT}\n", "")      # the rest of what a run without a bot says

    def test_the_first_run_and_the_next(self):
        self.put(block(row()))
        text = self.go()
        why, heading, message = text.splitlines()
        self.assertIn("There is no memory of earlier messages.", why)
        self.assertEqual((heading, message), ("Messages that would be posted: 1", f"{BEGIN}The Ethereum hot wallet holds enough to pay it.{LINKS}{LINK}"))
        before = self.path.read_bytes()
        self.assertEqual(json.loads(before)["transfers"]["id90607"]["slow"]["text"], message)
        self.assertEqual(self.go(), "Messages that would be posted: 0")
        self.assertEqual(self.path.read_bytes(), before)

    def test_an_empty_memory_is_kept_too(self):
        self.put(block())
        self.assertIn("There is no memory", self.go())
        self.assertEqual(self.go(), "Messages that would be posted: 0")

    def test_a_list_that_was_not_read_changes_nothing(self):
        self.put(block(row()))
        self.go()
        for raw in (self.path.read_bytes(), b"{ broken"):
            self.path.write_bytes(raw)
            self.put(block(error="down"))
            with mock.patch.object(M, "write", side_effect=AssertionError):
                self.assertEqual(self.go(), "Messages that would be posted: 0\nThe list of recent transfers was not read in this run, so nothing was decided")
            self.assertEqual(self.path.read_bytes(), raw)
        self.path.unlink()
        self.go()
        self.assertFalse(self.path.exists())

    def test_a_memory_that_cannot_be_used_counts_as_empty(self):
        self.put(block(row(), row(1, deposit=ago(90))))
        self.go()
        good = json.loads(self.path.read_text())
        entry = lambda **x: json.dumps({"transfers": {"id90607": good["transfers"]["id90607"] | x}}).encode()
        for raw in (b"", b"{", b"\xff\xfe", b"[]", b"null", b"{}", b'{"transfers": []}', b'{"transfers": {"id90607": null}}', b'{"transfers": {"other": {}}}', b"[" * 200_000,
                    entry(event="90607"), entry(slow="x"), entry(closed=True), entry(first_slow="then"), entry(event_id="x"), entry(to=[]), entry(paid={"due": AT})):
            with self.subTest(raw[:80]):
                self.path.write_bytes(raw)
                why, heading, message = self.go().splitlines()
                self.assertRegex(why, r"^The memory of earlier messages cannot be used, .*\. It counts as empty")
                self.assertEqual((heading, message[:15]), ("Messages that would be posted: 1", "Transfer 90607,"))       # and none for the old one
                self.assertEqual(json.loads(self.path.read_text()), good)
        self.path.unlink()
        self.path.mkdir()       # it cannot be written either, so nothing is said to be due
        self.assertEqual(self.go(), "The messages about slow transfers were not made in this run: IsADirectoryError")

    def test_more_fields_do_no_harm(self):
        self.put(block(row()))
        self.go()
        doc = json.loads(self.path.read_text())
        doc["transfers"]["id90607"]["more"] = doc["more"] = 1
        self.path.write_text(json.dumps(doc))
        self.assertEqual(self.go(), "Messages that would be posted: 0")

    def test_old_closed_entries_are_dropped(self):
        self.put(block(row()))
        self.go()
        doc = json.loads(self.path.read_text())
        entry, day = doc["transfers"]["id90607"], lambda n, s=0: R.stamp(R.seconds(AT) - n * 86400 - s)
        for n, closed in ((1, day(30)), (2, day(30, 1)), (3, day(400))):
            doc["transfers"][f"id{n}"] = entry | {"event": n, "event_id": f"id{n}", "closed": {"at": closed, "why": "paid"}}
        doc["transfers"]["id4"] = entry | {"event": 4, "event_id": "id4", "first_slow": day(400)}       # open, however old
        self.path.write_text(json.dumps(doc))
        self.put(block(row(), row(4)))
        self.assertEqual(self.go(), "Messages that would be posted: 0")
        self.assertEqual(sorted(json.loads(self.path.read_text())["transfers"]), ["id1", "id4", "id90607"])

    def test_a_refused_publish_makes_the_same_messages_again(self):
        """The memory of the refused tree is lost with it."""
        self.put(block(row()))
        first = self.go()
        self.path.unlink()
        self.assertEqual(self.go(), first)
        self.assertIn("If the publish is refused, the next run makes the same\nmessages again", M.__doc__)

    def test_whole_or_not_at_all(self):
        self.put(block(row()))
        self.go()
        before = self.path.read_bytes()
        self.put(block(row(), row(2)))
        for name in ("fsync", "replace"):
            with mock.patch.object(M.os, name, side_effect=OSError(28, "no space", str(self.path))):
                self.assertEqual(self.go(), "The messages about slow transfers were not made in this run: OSError")
            self.assertEqual(self.path.read_bytes(), before)
        self.assertIn("Messages that would be posted: 1\nTransfer 2,", self.go())       # nothing was said, so it is still due

    def test_the_address(self):
        for repository, link in (("Me/me.github.io", " Details: https://me.github.io/dashboard/#transfer-90607"), ("Some-One/copy", " Details: https://some-one.github.io/copy/dashboard/#transfer-90607"), (P.PROJECT, f" Details: {P.page_address(P.PROJECT)}dashboard/#transfer-90607"),
                                 (None, ""), ("", ""), ("no-owner", ""), ("a/b/c", ""), ("a b/c", "")):
            self.put(block(row()))
            self.path.unlink(missing_ok=True)
            self.assertTrue(self.go(repository).endswith(f"holds enough to pay it.{LINKS}{link}"), repository)

    def test_a_status_file_without_the_list(self):
        self.write(self.tree, M.STATUS, json.dumps({"generated": AT}))
        (self.tree / "state").mkdir()
        self.assertEqual(self.go(), "The messages about slow transfers were not made in this run: KeyError")

    def command(self, root, at, env):
        """`stage` as the workflow calls it. -> (exit code, what it printed, the tree)"""
        tree, out = self.dir / f"new-{len(list(self.dir.iterdir()))}", io.StringIO()
        self.write(self.dir, "said.txt", test_publish_live.SAID)
        with mock.patch.object(P, "ROOT", root), mock.patch.dict(os.environ, env), contextlib.redirect_stdout(out):
            code = P.main(["stage", "--tree", str(tree), "--summary", str(self.dir / "said.txt"), "--code", "2", "--since", str(P.seconds(at))])
        return code, out.getvalue(), tree

    def reading_with(self, root, at, *rows):
        self.reading(root, at, {})
        self.write(root, P.STATUS, json.dumps({"generated": at, "read_to": at, "recent_transfers": block(*rows)}))

    def test_from_run_to_run_on_live(self):
        times, ways = ("2031-01-05T14:40:00Z", "2031-01-05T15:40:00Z", "2031-01-05T16:40:00Z"), (row(), row(hours="4.1"), row(state="processed", hours="4.9"))
        for at, r, n in zip(times, ways, (1, 0, 1)):
            root = self.runner()
            self.assertEqual((root / M.MEMORY).exists(), at != times[0])
            self.reading_with(root, at, r)
            here = (root / M.MEMORY).read_bytes() if at != times[0] else None
            code, text, tree = self.command(root, at, {"GITHUB_REPOSITORY": "Some-One/copy"})
            self.assertEqual((code, text.count("Messages that would be posted"), f"Messages that would be posted: {n}\n" in text, text.count(LINK)), (0, 1, True, n), text)
            self.assertEqual((root / M.MEMORY).read_bytes() if here else None, here)       # only the tree has the new one
            P.publish(root, tree, test_publish_live.SAID)
        self.assertEqual(json.loads(self.show(M.MEMORY))["transfers"]["id90607"]["closed"], {"at": times[2], "why": "paid"})

    def test_without_a_repository_name_no_address_is_made_up(self):
        root = self.runner()
        self.reading_with(root, AT, row())
        _, text, _ = self.command(root, AT, {"GITHUB_REPOSITORY": ""})
        self.assertIn("Messages that would be posted: 1\n", text)
        self.assertNotRegex(text, "Details|github")

    def test_no_reading_no_message(self):
        root = self.runner()
        self.reading_with(root, AT, row())
        with mock.patch.object(P, "slow_transfers", side_effect=AssertionError):
            code, text, _ = self.command(root, "2031-01-05T15:00:00Z", {})
        self.assertEqual((code, text.startswith("STOPPED: ")), (1, True), text)

    def test_a_fault_anywhere_leaves_the_rest_as_it_was(self):
        root = self.runner()
        self.reading_with(root, AT, row())
        _, _, good = self.command(root, AT, {})
        good = {name: p.read_bytes() for name, p in P.files_in(good).items() if name != M.MEMORY}
        for name in ("run", "decide", "load", "write", "slow_text", "wallet_text"):
            with self.subTest(name), mock.patch.object(M, name, side_effect=RuntimeError(f"{ROOT} secret words")):
                code, text, tree = self.command(root, AT, {})
                self.assertEqual((code, text), (0, "The tree for the branch is built\nThe messages about slow transfers were not made in this run: RuntimeError\n"))
                self.assertEqual({n: p.read_bytes() for n, p in P.files_in(tree).items()}, good)
                with mock.patch.dict(os.environ, {P.KEY: test_publish_live.KEY}), contextlib.redirect_stdout(io.StringIO()):
                    self.assertEqual(P.main(["sweep", str(tree)]), 0)
        said = []
        P.report("said", "", 2, True, "The price table ends x", out=said.append, stage=text)
        self.assertIn(text, "\n".join(said))
        self.assertIsNotNone(P.publish(root, tree, test_publish_live.SAID))

    def test_the_key_in_a_message_is_found(self):
        root = self.runner()
        self.reading_with(root, AT, row(token={"from": test_publish_live.KEY, "to": "x"}))
        _, text, tree = self.command(root, AT, {})
        self.assertIn(test_publish_live.KEY, text)
        self.assertEqual(dict(P.sweep([tree], test_publish_live.KEY)).keys(), {f"{tree.name}/{M.MEMORY}", f"{tree.name}/{P.STATUS}"})


class Posting(test_publish_live.Case):
    """A run with a bot. What sends one message is a stand-in, so nothing leaves this machine."""
    hour = staticmethod(lambda n: R.stamp(R.seconds(AT) + n * 3600))

    def setUp(self):
        super().setUp()
        self.tree = self.dir / "tree"
        self.path, self.noted = self.tree / M.MEMORY, self.dir / "here" / M.SENT
        self.sent, self.answers = [], []
        os.environ.update(TELEGRAM_BOT_TOKEN=TOKEN, TELEGRAM_CHAT_ID=CHAT)      # put back by Case
        for p in (mock.patch.object(T, "send", side_effect=self.send), mock.patch.object(P, "ROOT", self.dir / "here")):
            p.start()
            self.addCleanup(p.stop)

    def send(self, token, chat, text, thread=None):
        self.assertEqual((token, chat, thread), (TOKEN, CHAT, None))
        self.sent.append(text)
        answer = self.answers.pop(0) if self.answers else None
        if isinstance(answer, BaseException):
            raise answer
        if isinstance(answer, T.Reply):
            return answer
        return T.Reply(not answer, answer and f"api.telegram.org: {answer}", None, answer == "HTTP 429", None)

    def go(self, n, *rows, **more):
        """A run, so many hours after the first. -> (what it printed, the messages it tried to post)"""
        self.write(self.tree, M.STATUS, json.dumps({"generated": self.hour(n), "recent_transfers": block(*rows, **more)}))
        self.sent = []
        text = P.slow_transfers(self.tree, "Some-One/copy")
        self.assertNotIn(TOKEN[11:19], text + (self.path.read_text() if self.path.exists() else ""))
        return text, self.sent

    def memory(self, n=90607):
        return json.loads(self.path.read_text())["transfers"][f"id{n}"]

    def no_bot(self):
        return mock.patch.dict(os.environ, {"TELEGRAM_BOT_TOKEN": ""})

    def test_posted_once_and_then_the_payment_once(self):
        text, sent = self.go(0, row())
        self.assertEqual(sent, [M.markup(M.slow_text(row(), AT, PAGE, True))])
        said = f"{BEGIN}The Ethereum hot wallet holds enough to pay it.{LINKS}{LINK}"
        self.assertEqual(text.splitlines()[1:], ["Messages to post: 1", f"Posted: {said}"])
        self.assertEqual(self.memory()["slow"], {"due": AT, "text": said, "sent": AT})
        self.assertEqual(self.go(1, row(hours="4.8")), ("Messages to post: 0", []))
        text, sent = self.go(2, row(state="processed", hours="5.1"))
        self.assertEqual((len(sent), text.splitlines()[0], text.count("Posted: Transfer 90607 was paid after 5.1 hours.")), (1, "Messages to post: 1", 1))
        self.assertEqual((self.memory()["paid"]["sent"], self.memory()["closed"]["why"]), (self.hour(2), "paid"))
        self.assertEqual(self.go(3, row(state="processed", hours="5.1")), ("Messages to post: 0", []))

    def test_an_entry_of_an_earlier_version_counts_as_posted(self):
        """The shape that the version without a bot wrote."""
        old = {"event": 90607, "event_id": "id90607", "to": "ethereum", "first_slow": ago(1), "slow": {"due": ago(1), "text": "before"}, "paid": None, "closed": None}
        paid = old | {"event": 2, "event_id": "id2", "paid": {"due": ago(1), "text": "before"}, "closed": {"at": ago(1), "why": "paid"}}
        doc = {"about": "x", "transfers": {"id90607": old, "id2": paid}}
        self.write(self.tree, M.MEMORY, json.dumps(doc))
        text, sent = self.go(0, row(), row(2, state="processed"))
        self.assertEqual((text, sent, json.loads(self.path.read_text())), ("Messages to post: 0", [], doc))
        text, sent = self.go(1, row(state="processed", hours="4.8"), row(2, state="processed"))        # what becomes due from now on is posted
        self.assertEqual((len(sent), "was paid after 4.8 hours" in sent[0]), (1, True))

    def test_tried_again_with_the_text_of_the_new_run(self):
        self.answers = ["HTTP 400"]
        text, _ = self.go(0, row())
        self.assertIn("\nNot posted, api.telegram.org: HTTP 400: Transfer 90607, ", text)
        self.assertTrue(text.endswith("\n1 message not posted in this run. The next run tries again"), text)
        self.assertEqual((self.memory()["slow"]["sent"], self.memory()["slow"]["due"]), (None, AT))
        text, sent = self.go(1, row(hours="4.8", w=wallet("not enough", "12.5")))
        self.assertEqual((len(sent), "not paid after 4.8 hours." in sent[0], "needs a top-up" in sent[0]), (1, True, True))
        self.assertEqual((self.memory()["slow"]["sent"], self.memory()["slow"]["due"], "4.8 hours" in self.memory()["slow"]["text"]), (self.hour(1), AT, True))
        self.assertEqual(self.go(2, row(hours="5.8"))[1], [])

    def test_not_tried_again_while_it_is_not_slow_and_unpaid(self):
        self.answers = ["HTTP 400"]
        self.go(0, row())
        for n, r in ((1, row(maybe=True)), (2, row(state="not_read")), (3, row(state="active", hours="2.9"))):
            text, sent = self.go(n, r)
            self.assertEqual((sent, self.memory()["slow"]["sent"]), ([], None))
            self.assertIn("\nWaiting, the list does not show it as slow and unpaid in this run: Transfer 90607, ", text)
        self.assertEqual(len(self.go(4, row(hours="7.8"))[1]), 1)

    def test_stopped_or_gone_ends_it(self):
        for rows in ((row(state="stopped"),), ()):
            self.path.unlink(missing_ok=True)
            self.answers = ["HTTP 400"]
            self.go(0, row())
            self.assertEqual(self.go(1, *rows), ("Messages to post: 0", []))
            self.assertEqual(self.go(2, row()), ("Messages to post: 0", []))

    def test_only_the_payment_when_the_first_message_was_never_posted(self):
        self.answers = ["HTTP 400"]
        self.go(0, row())
        _, sent = self.go(1, row(state="processed", hours="4.5"))
        self.assertEqual((len(sent), "was paid after 4.5 hours" in sent[0]), (1, True))
        self.assertEqual(self.go(2, row(state="processed", hours="4.5"))[1], [])
        self.assertIsNone(self.memory()["slow"]["sent"])

    def test_the_payment_is_given_up_after_24_hours(self):
        self.go(0, row())
        paid = row(state="processed", hours="4.5")
        self.answers = ["HTTP 403"] * 100
        for n in range(1, 25):      # due in hour 1, so hour 24 is the last with less than 24 hours
            self.assertEqual(len(self.go(n, paid)[1]), 1, n)
        text, sent = self.go(25, paid)
        self.assertEqual((sent, text.splitlines()), ([], ["Messages to post: 0", f"Given up, not posted within 24 hours: Transfer 90607 was paid after 4.5 hours.{PAYOUT}{LINK}"]))
        e = self.memory()
        self.assertEqual((e["closed"], e["paid"]["sent"]), ({"at": self.hour(1), "why": "paid, and the message about it could not be posted within 24 hours"}, None))
        self.assertEqual(self.go(26, paid), ("Messages to post: 0", []))

    def test_a_payment_that_the_list_does_not_show_waits_and_is_then_given_up(self):
        self.go(0, row())
        self.answers = ["HTTP 400"]
        self.go(1, row(state="processed"))
        text, sent = self.go(2)
        self.assertEqual(sent, [])
        self.assertIn("\nWaiting, the list does not show it as paid in this run: Transfer 90607 was paid", text)
        self.assertIn("Given up", self.go(25)[0])

    def test_dropped_like_every_closed_entry(self):
        self.go(0, row())
        self.answers = ["HTTP 400"]
        self.go(1, row(state="processed"))
        self.go(1 + 24 * 30 + 1)
        self.assertEqual(json.loads(self.path.read_text())["transfers"], {})

    def test_five_in_one_run_the_oldest_due_first(self):
        rows = [row(n, deposit=ago(3.9 - n / 10)) for n in range(1, 8)]      # 1 is the oldest deposit
        self.answers = ["HTTP 400"] * 2
        self.go(0, *reversed(rows[:2]))
        text, sent = self.go(1, *reversed(rows))
        number = lambda x: int(x.split()[1].strip(","))
        self.assertEqual([number(x) for x in sent], [3, 4, 5, 6, 7])       # the two that failed come after those that were not tried
        self.assertEqual((text.count("Posted: "), text.count("\nWaiting: Transfer "), "\n2 messages not posted in this run. " in text), (5, 2, True), text)
        self.assertEqual([self.memory(n)["slow"]["sent"] for n in (7, 1, 2)], [self.hour(1), None, None])
        rows.append(row(8, deposit=ago(3.95)))
        self.assertEqual([number(x) for x in self.go(2, *rows)[1]], [8, 1, 2])
        self.answers = ["HTTP 400"] * 9
        self.assertEqual(len(self.go(3, *(row(n) for n in range(11, 19)))[1]), 5)       # failed ones count too

    def test_when_telegram_asks_to_wait_the_rest_waits(self):
        self.answers = [None, "HTTP 429"]
        text, sent = self.go(0, *(row(n) for n in (1, 2, 3, 4)))
        self.assertEqual((len(sent), text.count("Posted: "), text.count("Not posted, api.telegram.org: HTTP 429: "), text.count("\nWaiting: ")), (2, 1, 1, 2), text)

    def test_one_that_fails_does_not_hold_the_others(self):
        for fault in ("HTTP 400", RuntimeError(f"words {TOKEN}"), ValueError("words")):
            self.path.unlink(missing_ok=True)
            self.noted.unlink(missing_ok=True)
            self.answers = [fault]
            text, sent = self.go(0, row(1), row(2))
            self.assertEqual((len(sent), text.count("Posted: "), text.count("Not posted, ")), (2, 1, 1), text)
            self.assertNotIn("words", text)

    def test_a_fault_in_posting_costs_the_post_only(self):
        with self.no_bot():
            self.go(0, row())
            want = self.path.read_bytes()
        for what, tried in ((mock.patch.object(M, "deliver", side_effect=RuntimeError("words")), None), (mock.patch.object(M, "markup", side_effect=RuntimeError("words")), AT),
                            (mock.patch.object(T, "from_environment", side_effect=RuntimeError("words")), None), (mock.patch.object(tools, "telegram", None), None)):
            self.path.unlink()
            with what:
                text, sent = self.go(0, row())
            self.assertEqual(sent, [])
            self.assertIn("Transfer 90607, 64.0 FIRO", text)
            self.assertRegex(text, r"RuntimeError|AttributeError")
            self.assertNotIn("words", text)
            doc = json.loads(self.path.read_text())
            self.assertEqual(doc["transfers"]["id90607"]["slow"].pop("tried", None), tried)     # a text that cannot be made is a try that failed
            self.assertEqual(doc, json.loads(want))

    def test_nothing_is_posted_when_the_memory_cannot_be_written(self):
        with mock.patch.object(M, "write", side_effect=OSError(28, "no space")):
            self.assertEqual(self.go(0, row()), ("The messages about slow transfers were not made in this run: OSError", []))
        real, n = M.write, []

        def second_fails(*args):
            n.append(1)
            if len(n) == 2:
                raise OSError(28, "no space")
            real(*args)
        with mock.patch.object(M, "write", side_effect=second_fails):
            text, sent = self.go(0, row())
        self.assertEqual((len(sent), text.count("Posted: ")), (1, 1))
        self.assertIn("\nWhat was posted could not be noted, OSError. It can be posted again", text)

    def test_nothing_that_waits_is_posted_when_the_memory_cannot_be_written(self):
        """Nothing new is due, so the memory would be as it was."""
        self.answers = ["HTTP 400"]
        self.go(0, row())
        with mock.patch.object(M, "write", side_effect=OSError(28, "no space")):
            self.assertEqual(self.go(1, row(hours="4.8")), ("The messages about slow transfers were not made in this run: OSError", []))
        self.assertEqual(len(self.go(2, row(hours="5.8"))[1]), 1)

    def test_five_that_are_always_refused_do_not_hold_the_sixth(self):
        rows = [row(n, deposit=ago(3.9 - n / 10)) for n in range(1, 7)]
        number = lambda x: int(x.split()[1].strip(","))
        self.answers = ["HTTP 400"] * 5
        self.assertEqual([number(x) for x in self.go(0, *rows)[1]], [1, 2, 3, 4, 5])
        self.assertEqual([self.memory(n)["slow"].get("tried") for n in (1, 5, 6)], [AT, AT, None])
        self.answers = [None] + ["HTTP 400"] * 4
        self.assertEqual([number(x) for x in self.go(1, *rows)[1]], [6, 1, 2, 3, 4])
        self.assertEqual(self.memory(6)["slow"]["sent"], self.hour(1))
        self.assertEqual(number(self.go(2, *rows)[1][0]), 5)       # its last try is the oldest

    def test_what_became_due_first_goes_first(self):
        """The payment of an older transfer became due after the message about a newer one that is slow."""
        self.go(0, row(1, deposit=ago(5)))
        with mock.patch.object(M, "POSTS", 0):
            self.go(1, row(1, deposit=ago(5)), row(2, deposit=ago(3)))
        _, sent = self.go(2, row(1, state="processed", deposit=ago(5)), row(2, deposit=ago(3)))
        self.assertEqual([x.split(",")[0].split(" was")[0] for x in sent], ["Transfer 2", "Transfer 1"])

    def test_what_was_posted_is_kept_beside_the_memory_too(self):
        """The publish was refused, so the next run has the memory of before, or none. Nothing is posted again, and the time of the post is the first one."""
        self.go(0, row())
        self.assertEqual(json.loads(self.noted.read_text()), {"id90607": {"slow": AT}})
        before = self.path.read_bytes()
        self.path.unlink()
        text, sent = self.go(1, row(hours="4.8"))
        self.assertEqual((text.splitlines()[1:], sent, self.memory()["slow"]["sent"], self.memory()["slow"]["due"]), (["Messages to post: 0"], [], AT, self.hour(1)))
        self.path.write_bytes(before)
        self.assertEqual(len(self.go(2, row(state="processed"))[1]), 1)
        self.assertEqual(json.loads(self.noted.read_text()), {"id90607": {"slow": AT, "paid": self.hour(2)}})
        self.path.write_bytes(before)
        self.assertEqual(self.go(3, row(state="processed")), ("Messages to post: 0", []))
        self.assertEqual((self.memory()["paid"]["sent"], self.memory()["paid"]["due"], self.memory()["closed"]["why"]), (self.hour(2), self.hour(3), "paid"))

    def test_a_note_that_cannot_be_used_counts_as_empty(self):
        self.noted.parent.mkdir(parents=True)
        for raw in (b"", b"{", b"\xff", b"[]", b"null", b"5", b"[" * 200_000, b'{"id90607": "x"}', b'{"id90607": {"slow": "then"}}', b'{"id90607": {"slow": 5}}', json.dumps({"id90607": {"slow": AT}, "x": {"other": AT}}).encode()):
            with self.subTest(raw[:60]):
                self.path.unlink(missing_ok=True)
                self.noted.write_bytes(raw)
                text, sent = self.go(0, row())
                self.assertEqual((len(sent), text.count("\nPosted: ")), (1, 1), text)
                self.assertEqual(json.loads(self.noted.read_text()), {"id90607": {"slow": AT}})

    def test_an_old_note_is_dropped(self):
        day = lambda n, s=0: R.stamp(R.seconds(AT) - n * 86400 - s)
        self.write(self.noted.parent, self.noted.name, json.dumps({"id1": {"slow": day(30, 1)}, "id2": {"slow": day(31), "paid": day(30)}, "id90607": {"slow": day(31)}}))
        self.assertEqual(len(self.go(0, row())[1]), 1)
        self.assertEqual(json.loads(self.noted.read_text()), {"id2": {"paid": day(30)}, "id90607": {"slow": AT}})

    def test_it_is_kept_after_each_post(self):
        """The run is cut off in the third of three posts."""
        self.answers = [None, None, KeyboardInterrupt()]
        with self.assertRaises(KeyboardInterrupt):
            self.go(0, row(1, deposit=ago(3.9)), row(2, deposit=ago(3.8)), row(3, deposit=ago(3.7)))
        self.assertEqual(json.loads(self.noted.read_text()), {"id1": {"slow": AT}, "id2": {"slow": AT}})
        self.assertEqual([p.name for p in self.noted.parent.iterdir()], ["sent.json"])

    def test_a_note_that_cannot_be_written_stops_nothing(self):
        self.write(self.dir, "here/.cache/telegram", "a file where the folder should be")
        text, sent = self.go(0, row(1), row(2))
        self.assertEqual((len(sent), text.count("\nPosted: "), self.memory(1)["slow"]["sent"], self.memory(2)["slow"]["sent"]), (2, 2, AT, AT))
        self.assertEqual(text.count("What was posted could not be noted in the cache, "), 1, text)
        self.assertNotIn(str(self.dir), text)

    def test_without_a_bot_nothing_is_kept_beside_the_memory(self):
        with self.no_bot():
            self.go(0, row())
            self.go(1, row(state="processed"))
        self.assertFalse(self.noted.exists() or self.noted.parent.exists())

    def test_two_tries_without_an_answer_count_as_posted(self):
        why = "api.telegram.org: no reply in 20 s, it may be in the chat"
        lost = T.Reply(False, why, None, False, None, True)
        self.answers = [lost]
        text, sent = self.go(0, row())
        self.assertEqual((len(sent), text.count(f"\nPerhaps posted, no answer came: {why}: Transfer 90607, "), "Counted" in text), (1, 1, False), text)
        self.assertEqual([self.memory()["slow"].get(k) for k in ("sent", "tried", "maybe")], [None, AT, 1])
        self.assertFalse(self.noted.exists())
        self.answers = ["HTTP 400", lost]       # a refusal does not count
        self.go(1, row(hours="4.8"))
        self.assertEqual([self.memory()["slow"].get(k) for k in ("sent", "tried", "maybe")], [None, self.hour(1), 1])
        text, sent = self.go(2, row(hours="5.8"))
        self.assertEqual((len(sent), text.splitlines()[-1]), (1, "Counted as posted after 2 tries without an answer."), text)
        self.assertEqual([self.memory()["slow"].get(k) for k in ("sent", "maybe")], [self.hour(2), 2])
        self.assertEqual(self.go(3, row(hours="6.8")), ("Messages to post: 0", []))
        self.answers = [lost, None]
        self.go(4, row(state="processed"))      # the message about the payment has a count of its own
        self.assertEqual((self.memory()["paid"]["maybe"], self.memory()["paid"]["sent"]), (1, None))
        self.assertIn("\nPosted: ", self.go(5, row(state="processed"))[0])

    def test_without_a_bot_all_is_as_before(self):
        """Printed in the run in which it became due and not again. When the bot comes later, what still holds is posted."""
        with self.no_bot():
            text, sent = self.go(0, row())
            self.assertEqual((sent, text.splitlines()[1:]), ([], [NO_BOT, "Messages that would be posted: 1", f"{BEGIN}The Ethereum hot wallet holds enough to pay it.{LINKS}{LINK}"]))
            before = self.path.read_bytes()
            self.assertEqual(self.go(1, row(hours="4.8")), (f"{NO_BOT}\nMessages that would be posted: 0", []))
            self.assertEqual((self.path.read_bytes(), self.memory()["slow"]["sent"]), (before, None))
        self.assertEqual(len(self.go(2, row(hours="5.8"))[1]), 1)
        self.path.unlink()
        with self.no_bot():
            self.go(0, row())
            self.go(1, row(state="processed"))
            self.assertEqual(self.go(30, row(state="processed"))[0], f"{NO_BOT}\nMessages that would be posted: 0")
            self.assertEqual(self.memory()["closed"]["why"], "paid")
        self.assertEqual(self.go(31, row(state="processed"))[1], [])

    def test_a_token_that_is_none_is_said_and_not_shown(self):
        with mock.patch.dict(os.environ, {"TELEGRAM_BOT_TOKEN": "no-token-of-a-bot"}):
            text, sent = self.go(0, row())
        self.assertEqual(sent, [])
        self.assertIn(f"\nTELEGRAM_BOT_TOKEN does not look like the token of a bot, so it counts as not set. {NO_BOT}\nMessages that would be posted: 1\n", text)
        self.assertNotIn("no-token", text)

    def test_a_list_that_was_not_read_posts_nothing(self):
        self.answers = ["HTTP 400"]
        self.go(0, row())
        before = self.path.read_bytes()
        self.assertEqual(self.go(1, error="down"), ("Messages to post: 0\nThe list of recent transfers was not read in this run, so nothing was decided", []))
        self.assertEqual(self.path.read_bytes(), before)

    def test_a_time_of_posting_that_is_none_makes_the_memory_unusable(self):
        self.go(0, row())
        doc = json.loads(self.path.read_text())
        for sent, good in ((None, True), (AT, True), ("then", False), (True, False), (5, False)):
            doc["transfers"]["id90607"]["slow"]["sent"] = sent
            self.assertEqual(M.usable(doc), good)


class Alone(unittest.TestCase):
    def test_only_the_other_module_sends(self):
        text = (ROOT / "tools/messages.py").read_text()
        names = {a.name for x in ast.walk(ast.parse(text)) if isinstance(x, ast.Import) for a in x.names} | {x.module for x in ast.walk(ast.parse(text)) if isinstance(x, ast.ImportFrom)}
        self.assertEqual(names, {"collections", "html", "json", "os", "pathlib", "re", "checks", "checks.reserves", "tools"})
        self.assertEqual(set(re.findall(r"https?://[^/]+/", text)), {before[:before.index("/", 8) + 1] for before, _ in M.TX_PAGES.values()})
        self.assertNotRegex(text, r"(?i)api\.telegram|getUpdates|token\b.*secret|TELEGRAM_")

    def test_the_monitor_does_not_know_of_it(self):
        for p in [*(ROOT / "checks").glob("*.py"), *(ROOT / "readers").glob("*.py")]:
            self.assertNotRegex(p.read_text(), r"(?i)transfer-messages|tools[./]messages|import messages|telegram", p.name)


class ByHand(test_run.Live):
    """A run by hand, a plan and a review neither need the memory nor write it."""

    def test_the_memory_stays_as_it_is(self):
        path = self.dir / M.MEMORY
        with mock.patch.object(M, "run", side_effect=AssertionError), mock.patch.object(M, "write", side_effect=AssertionError):
            for raw in (None, b"{ as it was"):
                if raw:
                    path.write_bytes(raw)
                for args in ((), ("--plan",), ("--review", "x", "--reason", "y")):
                    self.go(*args)
                    self.assertEqual(path.read_bytes() if path.exists() else None, raw, args)


class InAReplay(test_run.Replay):
    def test_a_replay_writes_no_memory(self):
        folder, out = self.saved(), self.dir / "out"
        self.go("--out", out, "--triggers", folder, "--payouts", folder / "p", "--traffic", folder / "t")
        self.assertTrue((out / "status.json").exists())
        self.assertEqual([p for p in self.dir.rglob("transfer-messages*")], [])


for case, base in ((ByHand, test_run.Live), (InAReplay, test_run.Replay)):      # the tests of the class below run in test_run.py
    for name in [n for n in dir(base) if n.startswith("test_")]:
        if name not in vars(case):
            setattr(case, name, None)
del case, base      # else they are found here once more

if __name__ == "__main__":
    unittest.main()
