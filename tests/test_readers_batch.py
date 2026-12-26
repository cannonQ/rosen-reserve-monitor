"""Offline tests of readers/batch.py. No network.   python3 -m unittest tests.test_readers_batch"""
import json
import unittest

from readers import BadReply, TokensNotSupported, batch
from tests.test_readers_offline import Stubbed

A1, A2 = "0x" + "11" * 20, "0x" + "22" * 20
T1, T2 = "0x" + "aa" * 20, "0x" + "bb" * 20
word = lambda n: "0x" + f"{n:064x}"
P = "ab" * 28


class Evm(Stubbed):
    def node(self, spoil=lambda rows: rows):
        held = {(T1, A1): 5, (T1, A2): 7, (T2, A1): 0, (T2, A2): 9}

        def reply(url, body):
            q = json.loads(body)
            if isinstance(q, dict):
                return {"jsonrpc": "2.0", "id": 1, "result": hex(1003)}
            rows = []
            for c in q:
                if c["method"] == "eth_getBalance":
                    self.assertEqual(c["params"][1], hex(1000))
                    res = hex(100 if c["params"][0] == A1 else 200)
                elif c["params"][0]["data"] == "0x18160ddd":
                    res = word(1000)
                else:
                    self.assertEqual(c["params"][1], hex(1000))
                    res = word(held[c["params"][0]["to"], "0x" + c["params"][0]["data"][-40:]])
                rows.append({"jsonrpc": "2.0", "id": c["id"], "result": res})
            return spoil(rows[::-1])  # a server may answer in any order
        self.route("publicnode", reply)

    def test_balances_at_one_block(self):
        self.node()
        got = batch.balances("ethereum", [A1, A2], [T1, T2])
        self.assertEqual(got, {"native": {A1: 100, A2: 200}, "tokens": {A1: {T1: 5, T2: 0}, A2: {T1: 7, T2: 9}}, "at": {"block": 1000}})
        self.assertEqual(batch.supplies("binance", [T1, T2]), {T1: 1000, T2: 1000})

    def test_split_into_batches(self):
        self.node()
        old, batch.RPC_BATCH = batch.RPC_BATCH, 2
        self.addCleanup(setattr, batch, "RPC_BATCH", old)
        self.assertEqual(batch.balances("ethereum", [A1, A2], [T1, T2])["tokens"][A2], {T1: 7, T2: 9})
        self.assertEqual(len(self.calls), 1 + 3)

    def test_bad_batches_raise(self):
        def error(rows): rows[0] = {"id": rows[0]["id"], "error": {"code": 1, "message": "no"}}; return rows
        def empty_word(rows): rows[0]["result"] = "0x"; return rows
        def null(rows): rows[0]["result"] = None; return rows
        def twice(rows): rows[0]["id"] = rows[1]["id"]; return rows
        def extra(rows): return rows + [rows[0] | {"result": word(1)}]
        for spoil in (error, empty_word, null, twice, extra, lambda rows: rows[1:], lambda rows: [], lambda rows: {"error": "x"}):
            self.routes.clear()
            self.node(spoil)
            with self.assertRaises(BadReply):
                batch.balances("ethereum", [A1], [T1])


class Others(Stubbed):
    def test_ergo_one_call_per_wallet_absent_token_is_zero(self):
        self.route("/addresses/", {"nanoErgs": 9, "tokens": [{"tokenId": "x", "amount": 4}]})
        self.assertEqual(batch.balances("ergo", ["E"], ["x", "y"]), {"native": {"E": 9}, "tokens": {"E": {"x": 4, "y": 0}}, "at": {}})
        self.assertEqual(len(self.calls), 1)

    def test_empty_replies_raise(self):
        self.route("", b"")
        for chain in ("ergo", "cardano", "bitcoin-runes", "doge"):
            with self.assertRaises(BadReply):
                batch.balances(chain, ["a"], [])

    def test_cardano_supplies(self):
        rows = [{"policy_id": P, "asset_name": "01", "total_supply": "5"}, {"policy_id": P, "asset_name": "02", "total_supply": "6"}]
        self.route("asset_info", lambda u, b: rows)
        self.assertEqual(batch.supplies("cardano", [f"{P}.01", f"{P}.02"]), {f"{P}.01": 5, f"{P}.02": 6})
        rows.pop()
        with self.assertRaises(BadReply):
            batch.supplies("cardano", [f"{P}.01", f"{P}.02"])

    def test_runes_paging_and_early_end(self):
        pages = {"0": [{"runeid": "1:1", "amount": "3"}], "1": [{"runeid": "2:2", "amount": "4"}]}
        self.route("balance-list", lambda u, b: {"code": 0, "data": {"total": 2, "detail": pages[u.split("start=")[1].split("&")[0]]}})
        self.route("/address/", lambda u, b: {"address": "R", "chain_stats": {"funded_txo_sum": 8, "spent_txo_sum": 1}})
        self.assertEqual(batch.balances("bitcoin-runes", ["R"], ["2:2", "3:3"]), {"native": {"R": 7}, "tokens": {"R": {"2:2": 4, "3:3": 0}}, "at": {}})
        pages["1"] = []
        with self.assertRaises(BadReply):
            batch.balances("bitcoin-runes", ["R"], ["2:2"])

    def test_a_supply_of_zero_raises(self):
        self.route("asset_info", [{"policy_id": P, "asset_name": "01", "total_supply": "0"}])
        self.route("publicnode", lambda u, b: [{"jsonrpc": "2.0", "id": c["id"], "result": word(0)} for c in json.loads(b)])
        self.route("/tokens/", {"id": "x", "emissionAmount": 0})
        for chain, token in (("cardano", f"{P}.01"), ("binance", T1), ("ergo", "x")):
            with self.assertRaises(BadReply):
                batch.supplies(chain, [token])

    def test_a_coin_chain_has_no_tokens(self):
        with self.assertRaises(TokensNotSupported):
            batch.balances("doge", ["D"], ["x"])


if __name__ == "__main__":
    unittest.main()
