"""Offline tests for tools/wallet_inventory.py and the files it writes. Run: python3 -m unittest tests.test_wallet_inventory"""
import contextlib
import io
import json
import pathlib
import sys
import unittest
from unittest import mock

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tools"))
import wallet_inventory as wi  # noqa: E402  (no network on import)

# the wallets the Rosen API listed on 2026-12-24
ROSEN_API = {
    "ergo": {
        "nB3L2PD3J4rMmyGk7nnNdESpPXxhPRQ4t1chF8LTXtceMQjKCEgL2pFjPY6cehGjyEFZyHEomBTFXZyqfonvxDozrTtK5JzatD8SdmcPeJNWPvdRb5UxEMXE4WQtpAFzt2veT8Z6bmoWN",
        "HNJiaJVyw1qtkiuQYxDTjaA8rmogotVzADinCt5qqavoyoREWM27WAp6f9Y79meFcMoJLt3yr8nsWC5xU5474ojCxE7VweGpd9sLz79VrSiyu7zBjBXPjgGLFZdJAEJhsH8A4y924MVZa7D9te6t3FUiLcpyTbrvTBhD7SpnD6hUjbGszCEGf1fRX1SmWZikeXcJEkfej42dPRimT6Fw423XAc9Tbeih8ZW8x7f5Y7y8frF5kxEdw998JdLU6UzPSwhrDjfKhySqmssQeQxCFwb19PMCB8ZZtx2mGwczr2H12Yi3hnEWn9ArqRqKWip24pJgm6e4Ky7n7BzGRRTmDtcA2EGH3zEVzpRH6aNSHE1MJ51dbCZSNFnRJfk3vxenkSevCfvEMfn5KyQP9wPU5foZACuHX8TQXvVUe1va3HXJFwCm74gxRssBy61GcYdwVbtxykPrw3t6aDX7c46BejsXvEaz5Ydcu7U8MJCoYia9pZ6zkjAj8d7Su12DMK1aLkBxw4vY2zQYc",
    },
    "cardano": {
        "addr1v8kqhz5lkdxqm8qtkn4lgd9f4890v0j6advjfmk5k9amu4c535lsu",
        "addr1x8x6ca648w25x085dg8xs6k5e69yemr5hakcnl0gshmal6gahwzvy33q3jhr74lurpr9p0n8derw58fh7snq2zwxe8zsdkcqrj",
    },
    "bitcoin": {
        "bc1qs0852en99dfctv0egj2qxnmc79mhjgn9ap975t",
    },
    "ethereum": {
        "0x451698faa07fc68301af622a3ad42205f13c6e4b",
        "0x5f64a7a5fdaa1cf64e4507e7ca5be164e59efbbf",
    },
    "binance": {
        "0x34c9f8a268df15fb38811800cb6e7f6a109cd0e7",
        "0x5f64a7a5fdaa1cf64e4507e7ca5be164e59efbbf",
    },
    "doge": {
        "DBVxmQC82dCLh2WoGd4EBCPWS2VMLV13yd",
    },
    "firo": {
        "aEF6fyd5jjCPcbiEBZJ2g8583caUme8T7Y",
    },
    "handshake": {
        "hs1qmkedeud3es5qhs45k7ft64gpddld599t7c79jf",
    },
    "bitcoin-runes": {
        "bc1q77detc8daahhpndkdphq86zajccea63hc4aeak",
    },
}


def load(name):
    return json.loads((ROOT / name).read_text())


def wrapped_pairs():
    return {(chain, v["tokenId"]) for e in wi.token_map() for chain, v in e.items() if v["residency"] == "wrapped"}


class SourceFlags(unittest.TestCase):
    def setUp(self):
        self.wallets = load("wallets.json")["wallets"]

    def test_release_and_defillama_flags_match_the_reference_files(self):
        release = load("reference/contracts-public-launch-7.2.0.json")
        llama = load("llama_addresses.json")["owners"]
        for w in self.wallets:
            chain, addr = w["chain"], w["address"]
            with self.subTest(wallet=(chain, addr)):
                named = {wi.norm(v) for v in release[chain]["addresses"].values() if v}
                listed = {wi.norm(v) for v in llama.get("bsc" if chain == "binance" else chain, [])}
                self.assertEqual(w["sources"]["release_7_2_0"], addr in named)
                self.assertEqual(w["sources"]["defillama"], addr in listed)

    def test_rosen_api_set(self):
        got = {}
        for w in self.wallets:
            if w["sources"]["rosen_api"]:
                got.setdefault(w["chain"], set()).add(w["address"])
        self.assertEqual(got, ROSEN_API)

    def test_fee_wallets(self):
        fee = [w for w in self.wallets if w["role"] == "fee"]
        self.assertEqual({w["address"] for w in fee}, set(wi.FEE_WALLETS))
        for w in fee:
            self.assertEqual(w["chain"], "ergo")
            self.assertFalse(w["bridge_held"])
            self.assertFalse(w["sources"]["holder_evidence"])
            self.assertIn("ownership not proven", w["evidence"])


class TieOutFile(unittest.TestCase):
    def test_pairs_are_the_token_map_wrapped_pairs(self):
        pairs = load("wallets-tieout.json")["pairs"]
        self.assertEqual(len(pairs), 196)
        self.assertEqual({(p["chain"], p["token_id"]) for p in pairs}, wrapped_pairs())

    def test_held_wallets_are_the_bridge_held_rows(self):
        held = {}
        for w in load("wallets.json")["wallets"]:
            if w["bridge_held"]:
                held.setdefault(w["chain"], set()).add(w["address"])
        for p in load("wallets-tieout.json")["pairs"]:
            with self.subTest(pair=(p["chain"], p["asset"])):
                self.assertEqual(set(p["held"]), held[p["chain"]])
                self.assertEqual(p["circulating"], p["supply"] - sum(p["held"].values()))


class Arithmetic(unittest.TestCase):
    def test_scale_18_against_9_decimals(self):
        self.assertEqual(wi.scale("1234567891", 18, 9), (1234567891 * 10 ** 9, 10 ** 9))

    def test_scale_refuses_fewer_chain_decimals(self):
        with self.assertRaises(RuntimeError):
            wi.scale(1, 6, 9)

    def test_rsn_one_unit_off_is_unexplained(self):
        row = {"asset": "RSN", "chain": "cardano", "held": {wi.CARDANO_RETIRED: wi.RSN_AT_RETIRED},
               "difference": -wi.RSN_AT_RETIRED, "api_unit": 1}
        self.assertEqual(wi.explain(row)[0], "explained")
        for difference in (-wi.RSN_AT_RETIRED + 1, -wi.RSN_AT_RETIRED - 1):
            self.assertEqual(wi.explain({**row, "difference": difference})[0], "unexplained")

    def test_missing_and_negative_differences_are_unexplained(self):
        row = {"asset": "ETH", "chain": "ergo", "held": {}, "api_unit": 10 ** 9}
        for difference in (None, -1):
            self.assertEqual(wi.explain({**row, "difference": difference})[0], "unexplained")


class ApiChanges(unittest.TestCase):
    """W1-1: a rebuild must not absorb a change in the Rosen API's wallet list."""

    def build(self, swap, accept=False):
        api = {chain: set(v) for chain, v in ROSEN_API.items()}
        swap(api)
        assets = [{"name": f"{chain}{n}", "home": chain, "entry": {},
                   "api": {"chain": chain, "lockedPerAddress": [{"address": a, "amount": 1}]}}
                  for chain, v in api.items() for n, a in enumerate(sorted(v))]
        out = io.StringIO()
        with mock.patch.object(wi, "assets_table", lambda: assets), \
                mock.patch.object(wi, "read_wallet", side_effect=LookupError("reached the wallet reads")), \
                mock.patch.object(wi, "write", side_effect=AssertionError("wrote a file")), \
                contextlib.redirect_stdout(out), contextlib.redirect_stderr(io.StringIO()):
            try:
                wi.build(accept)
            except SystemExit as e:
                return e.code, out.getvalue()
            except LookupError:
                return "continued", out.getvalue()

    def test_dropped_wallet_refuses(self):
        code, out = self.build(lambda api: api.pop("bitcoin"))
        self.assertEqual(code, 1)
        self.assertIn("NO LONGER REPORTED bitcoin: bc1qs0852", out)

    def test_unknown_wallet_refuses(self):
        code, out = self.build(lambda api: api["bitcoin"].add("bc1qunknown"))
        self.assertEqual(code, 1)
        self.assertIn("NOT IN THE WALLET TABLE bitcoin: bc1qunknown", out)

    def test_accept_flag_continues(self):
        code, out = self.build(lambda api: api.pop("bitcoin"), accept=True)
        self.assertEqual(code, "continued")
        self.assertIn("NO LONGER REPORTED bitcoin", out)

    def test_newly_reported_wallet_refuses(self):
        code, out = self.build(lambda api: api["ergo"].add(wi.ERGO_DEPLOYER))
        self.assertEqual(code, 1)  # build() helper fails the test if anything is written
        self.assertIn(f"NOW REPORTED ergo: {wi.ERGO_DEPLOYER} (role deployer)", out)
        self.assertNotIn("NOT IN THE WALLET TABLE", out)

    def test_accept_flag_writes_the_newly_reported_wallet(self):
        api = {chain: set(v) for chain, v in ROSEN_API.items()}
        api["ergo"].add(wi.ERGO_DEPLOYER)
        assets, rows = [], []
        for e in wi.token_map():
            home = next(c for c, v in e.items() if v["residency"] == "native")
            name = e["ergo"]["name"]
            assets.append({"name": name, "home": home, "entry": e,
                           "api": {"id": name, "chain": home, "significantDecimals": 0, "bridged": 0,
                                   "lockedPerAddress": [{"address": a, "amount": 0} for a in api.get(home, ())]}})
            rows += [{"asset": name, "chain": c, "token_id": v["tokenId"], "decimals": v["decimals"],
                      "significant_decimals": 0, "supply": 0, "held": {}, "circulating": 0, "rosen_wrapped": 0,
                      "difference": 0, "rosen_locked_on_home": 0}
                     for c, v in e.items() if v["residency"] == "wrapped"]
        read = {"native": 0, "native_source": "test", "wrapped": {}, "code_bytes": 0, "repo_nft_units": 0}
        written, places = {}, []
        with mock.patch.object(wi, "assets_table", lambda: assets), \
                mock.patch.object(wi, "read_wallet", lambda *_: dict(read)), \
                mock.patch.object(wi, "tie_out", lambda _: rows), \
                mock.patch.object(wi, "rosen_detail", lambda _: {"bridged": []}), \
                mock.patch.object(wi, "STAMPS", ["2026-12-24T00:00:00+00:00"]), \
                mock.patch.object(wi, "write", lambda path, obj: (written.__setitem__(path.name, obj), places.append(path.relative_to(wi.ROOT).as_posix()))), \
                contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            wi.build(True)
        row = next(w for w in written["wallets.json"]["wallets"] if w["address"] == wi.ERGO_DEPLOYER)
        self.assertTrue(row["sources"]["rosen_api"])
        self.assertEqual(places, ["wallets.json", "wallets-tieout.json", ".cache/wallets/holders.json", ".cache/wallets/wallet-reads.json"])

    def test_unchanged_api_continues(self):
        self.assertEqual(self.build(lambda api: None), ("continued", ""))


class OutsideTheTokenMap(unittest.TestCase):
    """W1-5: liabilities the token map does not know must raise."""

    def api_assets(self):
        return [{"ergoSideTokenId": e["ergo"]["tokenId"], "name": e["ergo"]["name"]} for e in wi.token_map()]

    def assets_table(self, items):
        with mock.patch.object(wi, "rosen_assets", lambda: items):
            return wi.assets_table()

    def test_extra_asset_raises(self):
        items = self.api_assets() + [{"ergoSideTokenId": "ff" * 32, "name": "NEWCOIN"}]
        with self.assertRaisesRegex(RuntimeError, "NEWCOIN"):
            self.assets_table(items)

    def test_shared_id_raises(self):
        items = self.api_assets()
        items.append({**items[0], "name": "TWIN"})
        with self.assertRaisesRegex(RuntimeError, "TWIN"):
            self.assets_table(items)

    def tie_out(self, chains):
        asset = {"name": "ADA", "home": "cardano", "api": {"id": "ada"},
                 "entry": {"cardano": {"residency": "native"}, "ergo": {"residency": "wrapped", "tokenId": "aa"}}}
        detail = {"bridged": [{"chain": c, "amount": "1"} for c in chains]}
        with mock.patch.object(wi, "assets_table", lambda: [asset]), \
                mock.patch.object(wi, "rosen_detail", lambda _: detail), \
                mock.patch.object(wi, "fetch", side_effect=AssertionError("reached the chain reads")):
            wi.tie_out([])

    def test_unmapped_chain_raises(self):
        for chain in ("solana", "cardano"):
            with self.assertRaisesRegex(RuntimeError, chain):
                self.tie_out(["ergo", chain])

    def test_repeated_chain_raises(self):
        with self.assertRaisesRegex(RuntimeError, "repeats a chain"):
            self.tie_out(["ergo", "ergo"])


if __name__ == "__main__":
    unittest.main()
