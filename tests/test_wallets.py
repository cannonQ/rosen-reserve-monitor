"""Offline tests for wallets.json and monitor.py Check C. Run: python3 -m unittest tests.test_wallets"""
import copy
import json
import pathlib
import sys
import unittest

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
import monitor  # noqa: E402  (reads wallets.json on import, no network)

CHAINS = {"ergo", "cardano", "bitcoin", "ethereum", "binance", "doge", "firo", "handshake", "bitcoin-runes"}
ROLES = {"lock", "cold", "retired", "deployer", "fee"}
SOURCES = {"holder_evidence", "release_7_2_0", "rosen_api", "defillama"}
RUNES_COLD = "bc1pzqctqtrxjqmcz4mflsn22taum324uc5caxtm5slg52mjqscue2aq7vq82n"


def load():
    return json.loads((ROOT / "wallets.json").read_text())


def api_view(wallets):
    """What the Rosen API reports when nothing has changed since wallets.json was written."""
    seen = {}
    for w in wallets:
        if w["sources"]["rosen_api"]:
            seen.setdefault(w["chain"], set()).add(w["address"])
    return seen


class Schema(unittest.TestCase):
    def setUp(self):
        self.data = load()
        self.wallets = self.data["wallets"]

    def test_top_level(self):
        self.assertRegex(self.data["read"], r"^\d{4}-\d{2}-\d{2}$")
        self.assertTrue(self.wallets)

    def test_rows(self):
        for w in self.wallets:
            with self.subTest(wallet=(w.get("chain"), w.get("address"))):
                self.assertIn(w["chain"], CHAINS)
                self.assertTrue(w["address"])
                self.assertIn(w["role"], ROLES)
                self.assertIsInstance(w["bridge_held"], bool)
                self.assertEqual(set(w["sources"]), SOURCES)
                self.assertTrue(all(isinstance(v, bool) for v in w["sources"].values()))
                self.assertTrue(w["evidence"])
                self.assertIsInstance(w["notes"], str)

    def test_evm_lower_case(self):
        for w in self.wallets:
            if w["chain"] in ("ethereum", "binance"):
                self.assertEqual(w["address"], w["address"].lower())

    def test_no_duplicates(self):
        keys = [(w["chain"], w["address"]) for w in self.wallets]
        self.assertEqual(len(keys), len(set(keys)))

    def test_lock_and_cold_are_bridge_held(self):
        for w in self.wallets:
            if w["role"] in ("lock", "cold"):
                self.assertTrue(w["bridge_held"], w["address"])

    def test_one_lock_wallet_per_chain(self):
        for chain in CHAINS:
            self.assertEqual(sum(w["chain"] == chain and w["role"] == "lock" for w in self.wallets), 1, chain)


class CheckC(unittest.TestCase):
    def setUp(self):
        self.wallets = load()["wallets"]
        self.seen = api_view(self.wallets)

    def test_unchanged_api_is_quiet(self):
        self.assertEqual(monitor.compare_addresses(self.wallets, self.seen), [])

    def test_runes_cold_wallet_is_not_dropped(self):
        row = [w for w in self.wallets if w["address"] == RUNES_COLD]
        self.assertEqual(len(row), 1)
        self.assertEqual(row[0]["role"], "cold")
        self.assertFalse(row[0]["sources"]["rosen_api"])
        self.assertNotIn(RUNES_COLD, self.seen.get("bitcoin-runes", set()))
        self.assertEqual(monitor.compare_addresses(self.wallets, self.seen), [])

    def test_unknown_address_is_new(self):
        seen = copy.deepcopy(self.seen)
        seen["bitcoin"].add("bc1qunknownwalletforthistest")
        alarms = monitor.compare_addresses(self.wallets, seen)
        self.assertEqual(len(alarms), 1)
        self.assertTrue(alarms[0].startswith("NEW ADDRESS bitcoin: "))

    def test_address_on_the_wrong_chain_is_new(self):
        seen = copy.deepcopy(self.seen)
        seen["bitcoin"].add(RUNES_COLD)
        alarms = monitor.compare_addresses(self.wallets, seen)
        self.assertEqual(len(alarms), 1)
        self.assertTrue(alarms[0].startswith("NEW ADDRESS bitcoin: "))

    def test_vanished_lock_wallet_is_dropped(self):
        seen = copy.deepcopy(self.seen)
        lock = [w for w in self.wallets if w["chain"] == "bitcoin" and w["role"] == "lock"][0]
        seen["bitcoin"].discard(lock["address"])
        alarms = monitor.compare_addresses(self.wallets, seen)
        self.assertEqual(len(alarms), 1)
        self.assertTrue(alarms[0].startswith("ADDRESS DROPPED bitcoin: " + lock["address"]))

    def test_evm_case_is_ignored(self):
        seen = copy.deepcopy(self.seen)
        seen["ethereum"] = {"0x" + a[2:].upper() for a in seen["ethereum"]}
        self.assertEqual(monitor.compare_addresses(self.wallets, seen), [])

    def test_check_a_uses_the_bitcoin_lock_wallet(self):
        self.assertEqual(monitor.lock_address(), ["bc1qs0852en99dfctv0egj2qxnmc79mhjgn9ap975t"])


class NowReported(unittest.TestCase):
    """The API starts to report a wallet that wallets.json marks as not listed by it: one test per role."""

    def check(self, role, chain):
        wallets = load()["wallets"]
        row = next(w for w in wallets if w["chain"] == chain and w["role"] == role)
        row["sources"]["rosen_api"] = False  # lock wallets are all listed today
        seen = api_view(wallets)
        seen.setdefault(chain, set()).add(row["address"])
        alarms = monitor.compare_addresses(wallets, seen)
        self.assertEqual(alarms, [f"ADDRESS NOW REPORTED {chain}: {row['address']} (role {role}) is in wallets.json "
                                  "but was not marked as reported by the Rosen API"])

    def test_lock(self):
        self.check("lock", "bitcoin")

    def test_cold(self):
        self.check("cold", "bitcoin-runes")

    def test_retired(self):
        self.check("retired", "ethereum")

    def test_deployer(self):
        self.check("deployer", "ergo")

    def test_fee(self):
        self.check("fee", "ergo")


class CheckBScaling(unittest.TestCase):
    def test_amounts_use_significant_decimals(self):
        asset = {"name": "DOGE", "decimal": 8, "significantDecimals": 6}
        line = monitor.gap_line("doge", "DOGE", 1495059177, 1495066508, monitor.significant(asset))
        self.assertEqual(line, "doge DOGE: locked 1,495.059177 < wrapped supply 1,495.066508 (short 0.007331)")

    def test_missing_significant_decimals_raises(self):
        for bad in ({}, {"significantDecimals": None}, {"significantDecimals": "6"}):
            with self.assertRaises(RuntimeError):
                monitor.significant({"name": "DOGE", "decimal": 8, **bad})


if __name__ == "__main__":
    unittest.main()
