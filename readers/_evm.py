"""Shared code of the ethereum and binance readers: JSON-RPC on publicnode (one source, no second)."""
import re

from . import TokensNotSupported
from ._http import fetch, mask, need


class Rpc:
    def __init__(self, name, url, coin):
        self.name, self.url, self.coin = name, url, coin

    def call(self, method, params, parse):
        def check(d):
            need(d["id"] == 1 and "result" in d, "no result")
            return parse(d["result"])
        return fetch(self.url, check, body={"jsonrpc": "2.0", "id": 1, "method": method, "params": params})

    def native_balance(self, addr):
        return self.call("eth_getBalance", [_address(addr), "latest"], quantity)

    def nonce(self, addr):
        return self.call("eth_getTransactionCount", [_address(addr), "latest"], quantity)

    def code(self, addr):
        return self.call("eth_getCode", [_address(addr), "latest"], bytecode)

    def _word(self, token, data):
        if token == self.coin:
            raise TokensNotSupported(f"{self.name}: {token} is the native coin, not a token contract")
        return self.call("eth_call", [{"to": _address(token), "data": data}, "latest"], word)

    def token_balance(self, addr, token):
        if token == self.coin:
            return self.native_balance(addr)
        return self._word(token, "0x70a08231" + "0" * 24 + _address(addr)[2:])

    def token_supply(self, token):
        return self._word(token, "0x18160ddd")


def _address(a):
    if not (isinstance(a, str) and re.fullmatch(r"0x[0-9a-fA-F]{40}", a)):
        raise ValueError(f"not an EVM address: {a!r}")
    return a.lower()


def quantity(x):
    need(isinstance(x, str) and re.fullmatch(r"0x[0-9a-fA-F]+", x), mask(f"not a hex quantity: {x!r}")[:100])
    return int(x, 16)


def bytecode(x):
    need(isinstance(x, str) and re.fullmatch(r"0x([0-9a-fA-F]{2})*", x), mask(f"not byte code: {x!r}")[:100])
    return x


def word(x):
    # "0x" is what a call to an address without code returns: that is not a zero balance
    need(isinstance(x, str) and re.fullmatch(r"0x[0-9a-fA-F]{64}", x), mask(f"not a 32-byte word: {x!r}")[:100])
    return int(x, 16)


class History(list):
    """A list of `spends` entries that says how good it is.

    notes      lines a report should print: how completeness was proven, what was dropped
    unproven   None, or why the list cannot be proven complete (its entries are still real)"""

    def __init__(self, rows=(), notes=(), unproven=None):
        super().__init__(rows)
        self.notes, self.unproven = list(notes), unproven
