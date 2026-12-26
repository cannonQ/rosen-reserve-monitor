"""Offline tests of checks/status.py. No network.   python3 -m unittest tests.test_status"""
import copy
import json
import pathlib
import shutil
import subprocess
import sys
import tempfile
import unittest

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from checks import reserves as R, status  # noqa: E402

SNAPSHOT = json.loads((ROOT / "tests/fixtures/reserves/snapshot-2026-12-24.json").read_text())
WALLETS = json.loads((ROOT / "wallets.json").read_text())["wallets"]
EMPTY = {"assets": {}, "reviewed_unpaid_events": {}, "reviewed_stuck_events": {}, "history": []}


def custody(change=None, base=EMPTY, alarms=()):
    """The document of state/custody-by-chain.json, made by the reserve check from its own fixture."""
    s = copy.deepcopy(SNAPSHOT["snapshot"])
    s["rosen"], s["payout_seen"] = {}, {}
    if change:
        change(s)
    assets, by_token = R.load_assets(SNAPSHOT["tokens"])
    s["prices"] = {"error": None, "read_at": R.seconds(s["read_to"]), "found": {k: {
        "usd": R.Decimal("0.5"), "time": R.seconds(s["read_to"]), "id": "x", "checked": True} for k in ("ergo:RSN", "cardano:ADA", "bitcoin:BTC")}, "why": {}, "unmapped": []}
    result, unknown = R.compute(s, assets, by_token, WALLETS, base)
    doc = R.by_chain_doc(result, unknown, WALLETS, assets, base, s, [R.alarm(a) for a in alarms], [], {"generated": s["read_to"], "saved_replies": "x"})
    return json.loads(json.dumps(doc))


def block(cents, priced=1, **unpriced):
    lost = sum(unpriced.values())
    return {"usd_cents": cents, "basis": "at the price on the day of each transfer", "events_exact": priced, "events_carried": 0, "events_unpriced": lost,
            "unpriced_events_by_asset": unpriced} | ({"is_minimum": True} if lost else {})


def traffic(read="2026-12-24T18:20:00Z", **change):
    side = {"count": {"completed": 5, "in_flight": 1, "invalid": 0}, "value_completed": block(123456), "bridge_fee_value_completed": block(100),
            "network_fee_value_completed": block(None, 0, OADA=2)}
    zero = {"events": 0, "watchers": 0, "guards": 0}
    earned = {"events_measured": 4, "events_not_read": 0, "rewards": {"RSN": {"events": 1, "watchers": 7000, "guards": 3000}, "eRSN": zero}} | change
    nothing = {"events_measured": 0, "events_not_read": 0, "rewards": {"RSN": zero, "eRSN": zero}}
    chain = {"deposits": side, "withdrawals": side, "earned_on_deposits": earned, "earned_on_withdrawals": nothing}
    return {"generated_at": read, "sources": {"events": {"read_from": read}}, "chains": {c: chain for c in status.CHAINS}, "total": {"traffic": side, "earned": earned}}


AT = R.seconds("2026-12-24T18:40:00Z")
ALARM = {"kind": "STUCK", "chain": "ergo", "asset": "ERG", "since": "2026-12-24T18:00:00Z", "text": "STUCK ergo:ERG"}


def unread(chain):
    def change(s):
        s["chains"][chain] = {"error": "SourceError: HTTP 503", "read_from": s["read_from"], "read_to": s["read_to"]}
    return change


class Shape(unittest.TestCase):
    def test_the_file_fits_the_contract(self):
        doc = status.build(custody(), traffic(), [ALARM], AT)
        self.assertEqual(status.faults(doc), [])
        self.assertEqual((doc["schema"], doc["sample"], doc["bridge"]["alarms_count"], [c["key"] for c in doc["chains"]]), (1, False, 1, list(R.CHAINS)))
        self.assertEqual(doc["read_to"], SNAPSHOT["snapshot"]["read_to"])
        self.assertEqual(R.seconds(doc["valid_until"]) - R.seconds(doc["read_to"]), status.VALID_H * 3600)
        json.dumps(doc, allow_nan=False)

    def test_an_alarm_of_no_single_chain_fits(self):
        doc = status.build(custody(), traffic(), [ALARM | {"chain": None, "asset": None, "text": "12 firo to ergo: no token"}], AT)
        self.assertEqual((status.faults(doc), doc["alarms"][0]["chain"]), ([], None))
        self.assertEqual(status.faults(status.build(custody(), traffic(), [ALARM | {"chain": "firo and ergo"}], AT)), ["alarm: a chain that is not in the file"])

    def test_the_fields_are_those_of_the_sample(self):
        sample = json.loads((ROOT / "dashboard/sample-status.json").read_text())
        doc = status.build(custody(), traffic(), [ALARM], AT)
        self.assertEqual(set(doc), set(sample))
        self.assertEqual(set(doc["bridge"]), set(sample["bridge"]))
        for part, there in ((doc["chains"][0], sample["chains"][0]), (doc["chains"][0]["assets"][0], sample["chains"][0]["assets"][0]), (doc["alarms"][0], sample["alarms"][0])):
            self.assertEqual(set(part), set(there))
        for k in ("traffic", "rewards", "watchers"):
            self.assertEqual(set(doc["chains"][0][k]), set(sample["chains"][0][k]), k)
        self.assertEqual(status.faults(doc), [])

    def test_amounts_are_copied(self):
        c = custody()
        doc = status.build(c, None, [], AT)
        for key, chain in c["chains"].items():
            mine = next(x for x in doc["chains"] if x["key"] == key)
            self.assertEqual(mine["verdict"], chain["verdict"])
            for a, b in zip(chain["native_assets"], mine["assets"], strict=True):
                self.assertEqual((b["custody"]["text"], b["circulating"]["total"]["text"], b["balance"]["text"], b["pending"]["count"], b["status"]),
                                 (a["custody"]["ours"]["text"], a["circulating"]["ours"]["text"], a["balance"]["text"], a["pending"]["count"], a["status"]))
                on = [float(x["percent"]) for x in b["circulating"]["by_chain"]]
                self.assertTrue(not on or abs(sum(on) - 100) < 0.05, on)

    def test_no_price_is_null_and_a_partial_total_says_so(self):
        doc = status.build(custody(), None, [], AT)
        coins = {a["key"]: a for c in doc["chains"] for a in c["assets"]}
        self.assertIsNone(coins["doge:DOGE"]["price"])
        self.assertIsNone(coins["doge:DOGE"]["custody_value"])
        self.assertEqual(coins["ergo:RSN"]["price"]["usd"], "0.5")
        chains = {c["key"]: c for c in doc["chains"]}
        self.assertIsNone(chains["doge"]["custody_value"])
        self.assertIsNone(chains["doge"]["custody_share"])
        self.assertFalse(doc["bridge"]["custody_value"]["complete"])
        self.assertEqual(chains["bitcoin"]["custody_share"]["percent"], status.percent(chains["bitcoin"]["custody_value"]["usd"], doc["bridge"]["custody_value"]["usd"]))
        self.assertEqual(status.value({"usd": "0.00", "text": "less than $0.01", "complete": False, "assets_unpriced": 1})["text"], "$0.00")
        self.assertEqual(status.value({"usd": "0.00", "text": "less than $0.01"})["text"], "less than $0.01")
        self.assertEqual(status.value({"usd": "-5.00", "text": "-$5.00", "complete": False, "assets_unpriced": 1})["text"], "-$5.00")

    def test_a_payout_in_flight_that_was_not_checked_makes_no_coin_short(self):
        """ADA was covered. 48.5 of it left with a payout that the event list does not name yet, and the history of its chain was not read."""
        ada = next(t["cardano"]["tokenId"] for t in SNAPSHOT["tokens"] if t.get("cardano", {}).get("name") == "ADA")
        event = {"id": 50, "eventId": "50" * 32, "fromChain": "ergo", "toChain": "cardano", "amount": "50000000", "bridgeFee": "1000000", "networkFee": "500000", "sourceTxId": "s",
                 "paymentTxId": None, "spendTxId": None, "triggerTxId": "t", "timestamp": R.seconds("2026-12-24T17:00:00Z"), "status": "processing", "toAddress": "x",
                 "lockToken": {"id": next(t["ergo"]["tokenId"] for t in SNAPSHOT["tokens"] if t.get("cardano", {}).get("tokenId") == ada), "chain": "ergo", "significantDecimal": 6}}
        lock = next(w["address"] for w in WALLETS if w["chain"] == "cardano" and w["role"] == "lock")

        def change(paid, reserve):
            def make(s):
                s["events"] = [event]
                s["chains"]["cardano"]["native"][lock] += reserve - paid
            return make
        coin = lambda doc: next(a for a in doc["chains"]["cardano"]["native_assets"] if a["asset"] == "ADA")
        short = -coin(custody(change(0, 0)))["balance"]["raw"]
        base = EMPTY | {"assets": {"cardano:ADA": {"balance": 0, "decimals": 6, "reason": "tie", "accepted": "2026-12-01T00:00:00Z"}}}
        for paid in (0, 48_500_000):
            doc = custody(change(paid, short), base)
            self.assertEqual((coin(doc)["balance"]["raw"], coin(doc)["status"]), (-paid, R.IN_FLIGHT))
            built = status.build(doc, None, [], AT)
            page = next(c for c in built["chains"] if c["key"] == "cardano")
            self.assertEqual((page["assets_short"], page["shortfall_value"]["usd"], status.faults(built)), (0, "0.00", []))
            self.assertNotIn("ADA is short", page["verdict_line"])
            self.assertEqual("The ADA balance is 48.500000 lower. That may be a payout in flight and is not checked." in page["verdict_line"], bool(paid))
            self.assertNotIn("a further", page["verdict_line"])
        # short by 7 as well: that is what the card says, and the payout beside it
        doc = custody(change(48_500_000, short - 7_000_000), base)
        self.assertEqual((coin(doc)["status"], coin(doc)["balance"]["raw"]), (R.SHORT, -55_500_000))
        self.assertIn("ADA is short by 7.000000. The cause is not established. ADA: a further 48.500000 may be a payout in flight and is not checked.",
                      status.verdict_line(doc["chains"]["cardano"]))

    def test_cause_and_verdict_line(self):
        c = custody()
        ada = next(a for a in c["chains"]["cardano"]["native_assets"] if a["asset"] == "ADA")
        self.assertEqual(ada["status"], "short")
        for known, says in ((None, "not established"), (False, "not established"), ("partly", "partly established")):
            ada["baseline"].update(cause_established=known, reason="why")
            self.assertEqual(status.asset(ada)["cause"], {"established": known or False, "text": "why"})
            self.assertIn(f"ADA is short by {ada['balance']['text'][1:]}. The cause is {says}.", status.verdict_line(c["chains"]["cardano"]))
        ada.update(status="short, explained")
        self.assertIn("The cause is established.", status.verdict_line(c["chains"]["cardano"]))
        ada.update(unexplained_rise={"raw": 1}, balance={"raw": 9, "text": "9"})
        ada["baseline"]["balance"] = {"raw": -4, "text": "-4"}
        self.assertIn("ADA is short by 4.", status.verdict_line(c["chains"]["cardano"]))
        covered = next(a for a in c["chains"]["ergo"]["native_assets"] if a["status"] == "covered")
        self.assertIsNone(status.asset(covered)["cause"])


class NotRead(unittest.TestCase):
    def test_a_chain_that_was_not_read(self):
        doc = status.build(custody(unread("doge")), None, [], AT)
        self.assertEqual(status.faults(doc), [])
        c = next(x for x in doc["chains"] if x["key"] == "doge")
        self.assertEqual((c["verdict"], c["custody_value"], c["custody_share"], c["verdict_line"]), ("not_read", None, None, "Not read. This chain could not be checked."))
        self.assertIn("503", c["read_error"])
        a = c["assets"][0]
        self.assertEqual((a["status"], a["custody"], a["circulating"], a["balance"], a["pending"]), ("not read", None, None, None, None))

    def test_a_run_that_failed(self):
        assets, _ = R.load_assets(SNAPSHOT["tokens"])
        doc = status.build(json.loads(json.dumps(R.failure_doc(assets, "down", "2026-12-24T18:40:00Z", None))), traffic(), [], AT)
        self.assertEqual(status.faults(doc), [])
        self.assertEqual((doc["bridge"]["verdict"], doc["bridge"]["chains_not_read"], doc["read_to"], doc["valid_until"]), ("not_read", 9, None, None))
        self.assertEqual({a["status"] for c in doc["chains"] for a in c["assets"]}, {"not read"})
        self.assertIsNone(doc["bridge"]["transfers_completed"])

    def test_old_traffic_is_not_read(self):
        end = R.seconds(SNAPSHOT["snapshot"]["read_to"])
        for behind, there in ((status.VALID_H * 3600, True), (status.VALID_H * 3600 + 1, False)):
            doc = status.build(custody(), traffic(R.stamp(end - behind)), [], AT)
            self.assertEqual(status.faults(doc), [])
            t = doc["chains"][0]["traffic"]
            self.assertEqual((t["deposits"]["count"], doc["bridge"]["transfers_completed"]), (5, 5) if there else (None, None))
            self.assertEqual(t["value_completed"] is not None, there)
            self.assertEqual(doc["chains"][0]["rewards"]["token"], "RSN" if there else None)

    def test_the_watcher_count_is_never_a_number(self):
        doc = status.build(custody(), traffic(), [], AT)
        self.assertEqual({json.dumps(c["watchers"]) for c in doc["chains"]}, {'{"count": null, "source": "not read"}'})


class Traffic(unittest.TestCase):
    def test_values(self):
        self.assertEqual(status.traffic_value(block(123456), block(44)), {"usd": "1235.00", "text": "$1,235.00", "complete": True, "assets_unpriced": 0})
        part = status.traffic_value(block(100), block(None, 0, OADA=2, MNT=1))
        self.assertEqual((part["usd"], part["complete"], part["assets_unpriced"], part["is_minimum"]), ("1.00", False, 2, True))
        self.assertIsNone(status.traffic_value(block(None, 0, OADA=2), block(None, 0, OADA=2)))
        self.assertIsNone(status.traffic_value(block(0, 0), block(None, 0, OADA=2)))
        self.assertEqual(status.traffic_value(block(0, 0), block(0, 0))["text"], "$0.00")

    def test_rewards(self):
        r = status.rewards_of("ergo", traffic())
        self.assertEqual(r, {"token": "RSN", "watchers": {"text": "7.000 RSN"}, "guards": {"text": "3.000 RSN"}, "watchers_percent": "70.000", "guards_percent": "30.000"})
        two = status.rewards_of("ergo", traffic(events_not_read=1, rewards={"RSN": {"events": 1, "watchers": 7000, "guards": 3000}, "eRSN": {"events": 1, "watchers": 1, "guards": 0}}))
        self.assertEqual((two["token"], two["watchers"]["text"]), ("RSN and eRSN", "at least 7.000 RSN + 0.001 eRSN"))
        self.assertIsNone(status.rewards_of("ergo", traffic(events_measured=0))["watchers"])


class Faults(unittest.TestCase):
    def test_a_file_that_contradicts_itself_is_found(self):
        good = status.build(custody(), traffic(), [ALARM], AT)

        def covered(d):
            next(a for c in d["chains"] for a in c["assets"] if a["status"] == "covered")["custody"] = None
        cases = [lambda d: d.pop("read_from"), lambda d: d["bridge"].pop("alarms_count"), lambda d: d["bridge"].update(verdict="covered"),
                 lambda d: d["bridge"].update(chains_covered=9), lambda d: d["bridge"].update(assets_covered=1), lambda d: d["alarms"].clear(),
                 lambda d: d["alarms"][0].update(chain="birch"), lambda d: d["alarms"][0].update(more=1), lambda d: d["chains"].reverse(),
                 lambda d: d["chains"][0].update(badge="ADA"), lambda d: d["chains"][0]["assets"].pop(), lambda d: d["chains"][1].update(verdict="covered"),
                 lambda d: d["chains"][0]["assets"][0].pop("price"), lambda d: d["chains"][0]["traffic"].update(value_completed={"usd": 1}),
                 lambda d: d.update(valid_until="2026-12-26T18:25:41Z"), lambda d: d.update(generated="today"), lambda d: d["bridge"].update(custody_value={"usd": 0}), covered]
        for n, change in enumerate(cases):
            with self.subTest(n):
                d = copy.deepcopy(good)
                change(d)
                self.assertNotEqual(status.faults(d), [])

    def test_a_verdict_and_an_empty_coin_that_only_their_own_rule_finds(self):
        d = status.build(custody(), traffic(), [], AT)
        d["chains"][1]["verdict"] = "covered"
        d["bridge"]["chains_covered"] += 1
        d["bridge"]["chains_short"] -= 1
        self.assertEqual(status.faults(d), ["cardano.verdict: not the worst of its assets"])
        d = status.build(custody(), traffic(), [], AT)
        c, a = next((c, a) for c in d["chains"] for a in c["assets"] if a["status"] == "covered")
        a["status"], a["custody"]["text"] = R.NOTHING, "5"
        for x in (c, d["bridge"]):
            x["assets_covered"] -= 1
            x["assets_nothing_bridged"] += 1
        self.assertEqual(status.faults(d), [f"{a['key']}: nothing bridged, and custody is not zero"])


PAGE = """
const fs = require("fs"), src = fs.readFileSync("dashboard/check.js", "utf8");
const doc = JSON.parse(fs.readFileSync(process.argv[1], "utf8"));
const head = src.slice(src.indexOf('"use strict"'), src.indexOf("const results = []"))
  .replace("process.argv[2] || path.join(__dirname", 'path.join("dashboard"').replace("path.join(__dirname", 'path.join("dashboard"')
  .replace(/const NOW = [^;]+;/, "const NOW = Date.parse(process.argv[2]);");
new Function("require", "process", "doc", head + `
(async () => {
  const p = await open({ reply: doc }), out = { top: top(p.html()), cards: cardStates(p.html()), landing: text(p.html()), chains: {} };
  let bad = BAD_WORD.test(text(p.html()));
  for (const c of doc.chains) { const h = p.go(c.key); out.chains[c.key] = text(h); bad = bad || BAD_WORD.test(text(h)); }
  out.bad = bad; console.log(JSON.stringify(out));
})();`)(require, process, doc);
"""


def on_page(doc, at):
    """What dashboard/index.html draws from the file, in the stand-in browser of dashboard/check.js."""
    with tempfile.NamedTemporaryFile("w", suffix=".json") as f:
        json.dump(doc, f)
        f.flush()
        got = subprocess.run(["node", "-e", PAGE, f.name, at], cwd=ROOT, capture_output=True, text=True, timeout=60)
    if got.returncode or not got.stdout:
        raise AssertionError(got.stderr[-2000:])
    return json.loads(got.stdout)


@unittest.skipUnless(shutil.which("node"), "node is not installed")
class Page(unittest.TestCase):
    def test_the_page_draws_the_file(self):
        doc = status.build(custody(unread("doge")), traffic(), [ALARM], AT)
        got = on_page(doc, "2026-12-24T18:45:00Z")
        self.assertEqual((got["top"], got["cards"], got["bad"]), (doc["bridge"]["verdict"], [c["verdict"] for c in doc["chains"]], False))
        everything = got["landing"] + "".join(got["chains"].values())
        self.assertNotIn("disagrees", everything)
        self.assertNotIn("SAMPLE", everything)
        self.assertIn("1 open alarm", got["landing"])
        self.assertIn("Watchers Not read", got["chains"]["ergo"])

    def test_the_page_calls_it_stale_in_time(self):
        doc = status.build(custody(), traffic(), [], AT)
        late = R.stamp(R.seconds(doc["valid_until"]) + 1)
        self.assertEqual(set(on_page(doc, late)["cards"]), {"not_read"})
        assets, _ = R.load_assets(SNAPSHOT["tokens"])
        failed = status.build(json.loads(json.dumps(R.failure_doc(assets, "down", "2026-12-24T18:40:00Z", None))), None, [ALARM], AT)
        self.assertEqual(set(on_page(failed, "2026-12-24T18:45:00Z")["cards"]), {"not_read"})


if __name__ == "__main__":
    unittest.main()
