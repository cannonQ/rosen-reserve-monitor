"""Chain readers for the Rosen Bridge reserve monitor. Read-only, public data, stdlib only.

Every chain module has the same four functions:

    native_balance(addr) -> int      confirmed balance of the chain's native coin
    token_balance(addr, token) -> int
    token_supply(token) -> int
    spends(addr, since) -> list      transactions that spend from `addr`, confirmed at or after `since`

All amounts are ints in the chain's smallest unit (see each module docstring). `token` is the
tokenId exactly as written in the token map for that chain. A reply that is empty, null,
non-numeric, HTML or an error object raises; it never becomes a zero.

Shape of one `spends` entry (same on every chain):

    {"txid": str,
     "time": int | None,        Unix seconds, None if unconfirmed
     "height": int | None,      None if unconfirmed or not given by the source
     "confirmed": bool,
     "fee": int | None,         native units, None if the source does not give it
     "failed": bool,            True for an EVM transaction that reverted (fee paid, nothing moved)
     "inputs":  [entry, ...],   only the inputs spent from `addr`
     "outputs": [entry, ...]}   every output, including change back to `addr`

    entry = {"address": str | None,   None when the output has no address (OP_RETURN, private output)
             "amount": int,           native units
             "tokens": [{"token": str, "amount": int}, ...] | None}
                                      None means the token content is not known (Runes, unconfirmed)

Three modules add keys to an entry:

    bitcoin    "prevouts": [(txid, vout), ...]   the coins spent from `addr`, in the order of "inputs"
                                                 (the bitcoin-runes reader consumes and removes it)
    ethereum,  "input": str | None               call data of a transaction `addr` sent
    binance    "sent_by_addr": bool              True when `addr` itself sent the transaction; False
                                                 for a mapped token (on binance also native coin)
                                                 moved out of `addr` by a transaction someone else
                                                 sent. On binance True also for an execution of a
                                                 Safe that is not a plain payment or the transfer()
                                                 of a mapped token; "input" is its inner call data

Unconfirmed spends are always returned (when the source shows them), whatever `since` is.
Entries are ordered newest first.
"""
import importlib

CHAINS = ("ergo", "cardano", "bitcoin", "bitcoin-runes", "ethereum", "binance", "doge", "firo", "handshake")


class ReaderError(Exception):
    """Base class of every error a reader raises on purpose."""


class SourceError(ReaderError):
    """No source gave a usable answer (network, HTTP status, or all replies rejected)."""


class BadReply(ReaderError):
    """A source answered, but the reply is empty, null, non-numeric, HTML or an error object."""


class NotAvailable(ReaderError):
    """The function cannot be provided for this chain. The message says why."""


class TokensNotSupported(NotAvailable):
    """This chain (or this asset) has no token balance or supply."""


def get_reader(chain):
    """Return the module for a Rosen chain name."""
    if chain not in CHAINS:
        raise ReaderError(f"unknown chain {chain!r}")
    return importlib.import_module(f"{__name__}.{chain.replace('-', '_')}")
