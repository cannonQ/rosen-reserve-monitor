"""What is bridged where, what fees are charged on it, and which group earns them. Aggregated, never by address.

Two sources, kept apart:
  * TRAFFIC AND FEES CHARGED come from the Rosen API event list (.cache/events/all.json). One source, not proven
    by this file.
  * WHO RECEIVED WHAT comes from the Ergo reward transactions themselves (each event's `spendTxId`), read from the public
    Ergo explorer or, with --node, from a local indexed Ergo node. Both give the same cached record; its `source` says
    which. Events whose transaction has not been read are counted as "not read". Nothing is extrapolated.

Direction. A DEPOSIT INTO chain X is an event with fromChain = X: the user locks or returns the asset there.
A WITHDRAWAL OUT OF chain X is an event with toChain = X: the bridge pays there. So each event is counted once as a
deposit and once as a withdrawal; adding figures over chains counts every event twice. A chain's native custody
moves only with assets whose home chain it is (`home: true`); wrapped assets passing through are traffic.

Units. Event amounts and both fees are integers in the asset's `significantDecimal` units, which equal the Ergo
token's own raw units for every asset of release 7.2.0 (checked in build_assets). That is proven per asset wherever
the fee paid out on Ergo, in raw Ergo units, equals the fee charged in the event (`unit_proof`).

Status. COMPLETED = completed; the words in IN_FLIGHT of checks/events.py = in flight. An object with a status word and a reason is a status of
its own that the Rosen API gives an event the bridge has stopped: "Invalid" = invalid, "Seized" = seized, any other word = "status WORD", and
the report says that this monitor does not know it. The words in STOPPED of checks/events.py, which come without a reason, are "status WORD" too.
Such an event is in no completed and no in-flight figure and in no earned sum. Each is listed with the API's reason, whole, if there is one.
Any other status raises.

Grouping of a reward transaction's outputs, in this order:
  1. bridge       output to an Ergo lock or cold wallet (change). Not income.
  2. guards       RSN or eRSN to the guards' emission-share wallet.
  3. bridge-fee wallet / network-fee wallet   the transferred token (ERG: box value less the minimum below).
  4. user         when toChain is ergo the payout sits in the same transaction: output to the event's toAddress.
  5. continuing   an address that is also an input of the transaction (a contract box that goes on). Not income;
                  listed as unplaced when it holds RSN, eRSN or the transferred token.
  6. watchers     a script address (not a plain key address) whose box carries the watcher permit token (RWT), that is
                  a token held by an input that is not a bridge wallet: RSN, eRSN and, if any, the transferred token.
  7. fee receivers  a plain key address of FEE_RECEIVERS that gets the asset it is listed for.
  8. miner fee    the Ergo fee contract.
  Anything else is listed as unplaced, with its amounts, and is in no sum. That includes any other key address that
  gets the transferred token.
Every box on Ergo must hold a little ERG. For ERG events that minimum is taken off fee boxes; it is read from the
guards' emission box in the same transaction, which holds that minimum and nothing else in ERG.
The wallets' roles (the three constants below, checked against the `fee` rows of wallets.json) are inferred from guard-service eventOrder.ts at b1f5ab6. Who controls
them is not proven.

Dollar values. Every amount and fee is valued at the price of its asset on the UTC day of the event's `timestamp`, read
from the committed table reference/prices-daily.json (built by tools/price_history.py). No network. A day the table does
not hold takes the last earlier day, at most CARRY_DAYS back, and is counted as carried. Otherwise the event is unpriced:
counted, named, and in no dollar sum. When the newest event is more than CARRY_DAYS after the table's last day the run stops,
nothing written (--allow-table-behind writes anyway, marked). Rounding: each event's value is rounded to a millionth of a
dollar (half up), those integers are summed, and only a printed or written sum is rounded to cents. Each rounded figure is
within half a cent, so a sum of N rounded parts can differ from the rounded total by up to about N/2 cents (8 cents over the 160 routes on 2026-12-24).

What the user got on Ergo is compared twice: with the amount less the fees PAID (tokens only), and with the amount less
the fees LISTED (tokens and ERG; only a shortfall is an exception). For ERG the user's whole box value counts.

Run: python3 -m checks.flows                 aggregate from the caches, no network
     python3 -m checks.flows --fetch 800     first read up to 800 more explorer requests (recent days, then a sample)
     python3 -m checks.flows --fetch 800 --backfill   the same, then continue with every other event, newest first. checks.run does this
                                             with 200 requests, so an empty cache fills up over a number of runs
     python3 -m checks.flows --refresh-events --fetch 7000 --backfill   the first run in a fresh copy, everything at once
     python3 -m checks.flows --fetch 6000 --backfill --node http://127.0.0.1:9053   read them from the local node instead;
                                             this also reads again the records that lack what the trigger check needs
     python3 -m tools.price_history          add the missing days to the price table (network)
     python3 -m checks.flows --check         also compare with the Bitcoin reference file; on a difference, or without the file,
                                             nothing is written
     python3 -m checks.flows --check --ada-ledger FILE   the same, and compare with FILE, a separate count of the ADA fees by event

When the file is not replaced. A file that measures fewer events is not written over one that measures more, because a failed read looks like
that. The file names the events it measured (`measured_events`), so each one that is missing now is looked at alone. It is accounted for only
if the event list itself takes it out: the API gives it a status of its own, or shows it as not completed and without a reward transaction.
If one is missing for any other reason nothing is written. A file from before `measured_events` is compared by its counts, and then nothing
may be unread, then or now (`fewer`). A file that is there and cannot be used is not replaced either. --allow-fewer writes in each of these cases.
"""
import argparse
import collections
import csv
import datetime
import fcntl
import json
import os
import re
import sys
import urllib.parse
from decimal import ROUND_HALF_UP, Decimal, localcontext

from readers import BadReply, SourceError, _http
from readers._http import fetch, need, to_int
from checks import events as shared

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
REWARDS = os.path.join(ROOT, ".cache/rewards/rewards.jsonl")
PRICE_TABLE = os.path.join(ROOT, "reference/prices-daily.json")
OUT = os.path.join(ROOT, "state/traffic-by-chain.json")
API = "https://api.ergoplatform.com/api/v1"
NODE_READS = "node-reads.jsonl"     # beside the cache: the node's version and heights at the start of each read
NODE_HOSTS = {"127.0.0.1", "localhost"}
NODE_GAP = 0.05                     # seconds between requests to the node
NODE_LAG = 3                        # blocks the node's index may be behind its chain, and its chain behind its headers
NODE_CONFIRMATIONS = 10             # a transaction with fewer is not taken from the node

CHAINS = ["ergo", "cardano", "bitcoin", "bitcoin-runes", "ethereum", "binance", "doge", "firo", "handshake"]
STATES = ["completed", "in_flight", "invalid", "seized"]     # in every row; "status WORD" is added where a status with another word is met
OWN = {"Invalid": "invalid", "Seized": "seized"}    # the statuses of its own, with a reason, that this monitor knows
MINER_FEE = "2iHkR7CWvD1R4j1yZg5bkeDRQavjAaVPeTDFGGLZduHyfWMuYpmhHocX8GJoaieTx78FntzJbCBVL6rf96ocJoZdmWBL2fci7NqWgAirppPQmZ7fN9V6z13Ay6brPriBKYqLp1bT2Fk4FkFLCfdPpe"
SHARE_LOW, SHARE_HIGH = 69, 71      # percent; a watcher share outside this is an exception
REPLACE = "python3 -B -m checks.flows --allow-fewer"
CARRY_DAYS = 3                      # a missing day may take the price of an earlier day, at most this many days back
VALUE_BASIS = "at the price on the day of each transfer"
ROUNDING_NOTE = ("Each rounded figure is within half a cent, so a sum of N rounded parts can differ from the rounded total by up to about "
                 "N/2 cents (8 cents over the 160 routes on 2026-12-24).")
START_OF_DAY = "The price is the source's point nearest 00:00 UTC at the START of that day, not a close and not an average."
LARGE_COINS = {"cardano:ada", "bitcoin:btc", "firo:firo", "ethereum:eth", "binance:bnb", "doge:doge"}
PRICE_GROUPS = ("ERG", "large coins (ADA, BTC, FIRO, ETH, BNB, DOGE)", "small coins with a CoinGecko id", "DefiLlama token-id prices")
TIMESTAMP_USED = ("the event's `timestamp` in the Rosen event list: the time of the source-chain block that holds the user's deposit "
                  "(equal to the block time on all 16 events, on ergo, bitcoin and firo, whose block time was in the caches on 2026-12-24; "
                  "not checked for the other chains). The payout can be on a later day.")

# The three `fee` rows of wallets.json, by role. load_context raises when that set differs.
BRIDGE_FEE_WALLET = "HNJiaJVyw1qz5jgKrEemNwnJd2Mc5FJgsNTDMkMrx73pVyxcinng2m8cDyMktacXQjvBsvNoMxucxmme66RPeCAz9bV3fPFYPo4umKZVwkQosRktScyUvQ8o8PPe64K6fu5iFVCvMbjgi47q3CBQS42e9xDNa8xwVf35a6sL7sXMzDZVfgbo7S9F1ufKhDgC4nFuxucyJp1Q7TXQifbuorHEfACknKoXhyvS7ddHBXPFVdrDTWpi17HUsgZPZQGosjUjkHWHZRuBv8H73JwB3ifA2R8HSriN2xgNNZWE4sWYhvVdVQ6UiXxjD1yqKwABKg189v4chCgTFNd4qy6RVoMVJs17Fe1vxRN9eaMwAowi3ok1hLGjMSsinxKY8vHkRdXPTqLyUTDQVkZ8DrDfsbdoDYrqpybrUjsD6wBPGpqr13NqFbyW727FYwV8SoAnvDRbkcZ21EQ8u4HeYePgDdQMEMwqzqRUHgVY3evBtPfEELbQphjVTm1p5FkRcF5yuvREj72oG4xt3"
GUARDS_WALLET = "HNJiaJVyw1z7GmWFmy7YmwutB3rDGSMsGc81obWpaStTYhmvW6rKkQfJg8MZxbVqnv5Y63z4Au3FNEeB69jpz4rqa8PyAVmjcPdD3tHWePSYTfzWNgXAoyxAMdZ8ETcPiATVNMKCZK75r8jusU7sr4q7zCCt9L9hrfddaR1HcA7NdGsTPFdNQ68wEF2nuHQPpkAbvMg5WYNYXSD9VZwKLa9KnqtnoS1JqMwXJj3PdTzbncA7TGEXw1Z2k3SdMXyE3S4yDJcn49yt18r1eB51JGjMznbY3vSPsuKw5tQMvnCjssGLzjLgs54ZMqv1Hm84TpiPVfmjyCcuxoNeckufito7Ks46EmigKhteMXYHUWNBGoCHLh3x3wuJ7QnnspX9HqEub6t9J1pP7HQfDg8Wgioais1pCMVVSRmbq7hRjXhgHEkLeiixxh3XSb8hXkwbdi5JyDDVJ94jXLdRpZfG4rWjrwm5PLCF9sCENPxFrMEqWmQoj3MpMUzkZDEqjrvTgWyshbgwbqPCA"
NETWORK_FEE_WALLET = "9hp3fH6LkT5tkKqrYUXX4J2D1TEYcBht62RhU6EXnSXCdrBH5jQ"

# Key addresses seen to receive part of a bridge fee: (address, asset key, first event, last event), over all events completed by 2026-12-24.
# Status of every row: RECEIVER_STATUS. Any other key address that gets the transferred token is unplaced.
RECEIVER_STATUS = "seen, controller not proven"
FEE_RECEIVERS = [
    ("9hGN3Tgxtq7eHmyg77GAGoQqGBdLgZHXCkxaBamsjQBqkfTG4JH", "firo:firo", 5551, 6182),
    ("9ftbNfjPDa7hVsrkb4r15PG84aFaTGYQDYR9bNkW4iYmiahBwzX", "firo:firo", 5551, 5950),
    ("9gW1Pqk3B3YsiBo38peWLfYaRuCzWyphD7C2FydRVZBj6vQBx49", "firo:firo", 5954, 6182),
    ("9gW1Pqk3B3YsiBo38peWLfYaRuCzWyphD7C2FydRVZBj6vQBx49", "handshake:hns", 6027, 6174),
    ("9fEXn4kGujJwqt3R2ZzPkv2SQ15tind34iHbEQuMA7dAnKUfZq1", "handshake:hns", 6027, 6174),
]


def clock():
    """Seconds since 1970. Tests replace it."""
    return datetime.datetime.now(datetime.UTC).timestamp()


def iso(ts):
    return datetime.datetime.fromtimestamp(ts, datetime.UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def day(ts):
    return iso(ts)[:10]


def short(address):
    return f"{address[:8]}…{address[-6:]}"


def is_key_address(address):
    """A plain Ergo mainnet pay-to-public-key address: 51 characters, starting with 9."""
    return len(address) == 51 and address.startswith("9")


# ---------------------------------------------------------------- inputs

def load_events(refresh=False, advice="run with --refresh-events"):
    """(rows, source line) from the shared snapshot of checks/events.py, whatever its age; `refresh` re-reads the list.
    advice: what to do when there is no snapshot, in the words of the command that asks."""
    if refresh:
        shared.load_events(refresh=True)
    need(os.path.exists(shared.CACHE), f"no event snapshot at {shared.CACHE}: {advice}")
    before = shared.read_window()
    rows = shared.load_events(max_age_s=10 ** 10)
    need(before == shared.read_window(), "the event snapshot was replaced while it was read: run again")
    need(len({e["eventId"] for e in rows}) == len(rows), "event snapshot: repeated event id")
    return rows, {"source": shared.SOURCE, "read_from": before["read_from"], "read_to": before["read_to"], "events": len(rows)}


def event_state(e):
    s = e["status"]
    if s == "COMPLETED":
        return "completed"
    if shared.in_flight(e):
        return "in_flight"
    if s in shared.STOPPED:
        return f"status {s}"
    if isinstance(s, dict) and all(shared.own_status(e)):
        word, _ = shared.own_status(e)
        return OWN.get(word) or f"status {word}"
    if isinstance(s, dict):     # without the API's reason: this line is cut where it is shown, and the reason is shown whole or not at all
        raise BadReply(f"event {e.get('id')}: unknown status, {shared.status_text(e)}{'' if shared.own_status(e)[1] else ', without a reason'}")
    raise BadReply(f"event {e.get('id')}: unknown status {str(s)[:100]}")


def stopped(state):
    """A status of its own: neither completed nor in flight."""
    return state not in ("completed", "in_flight")


def known_state(state):
    return state in STATES


def states_in(rows):
    """The states every row has, and the others that these rows hold."""
    return STATES + sorted({s for r in rows for s in r if s.startswith("status ")})


def count_text(n):
    """{state: count} in words."""
    return ", ".join(f"{c} {s.replace('_', ' ')}" for s, c in n.items())


def load_context(root=ROOT):
    """Wallets, reward token ids and assets, from the reference files."""
    with open(os.path.join(root, "wallets.json")) as f:
        wallets = [w for w in json.load(f)["wallets"] if w["chain"] == "ergo"]
    with open(os.path.join(root, "reference/contracts-public-launch-7.2.0.json")) as f:
        tokens = json.load(f)["tokens"]
    with open(os.path.join(root, "reference/tokensMap-public-launch-7.2.0.json")) as f:
        entries = json.load(f)["tokens"]
    fee = sorted(w["address"] for w in wallets if w["role"] == "fee")
    known = {"bridge_fee": BRIDGE_FEE_WALLET, "guards": GUARDS_WALLET, "network_fee": NETWORK_FEE_WALLET}
    need(fee == sorted(known.values()), "wallets.json: the Ergo fee wallets are not the three this file knows by role: "
         + ", ".join(short(a) for a in fee))
    assets = build_assets(entries)
    ergo_ids = {a["key"]: a["ergo_id"] for a in assets.values()}
    return {"bridge": {w["address"] for w in wallets if w["role"] in ("lock", "cold")},
            **known, "receivers": {(a, ergo_ids[k]) for a, k, _, _ in FEE_RECEIVERS},
            "rsn": tokens["RSN"], "ersn": tokens["ERSN"], "assets": assets}


def build_assets(entries):
    """{(chain, token id): asset}. Asset decimals are the event unit: the smallest decimals on any chain."""
    index = {}
    for entry in entries:
        homes = [c for c, t in entry.items() if t["residency"] == "native"]
        need(len(homes) == 1 and "ergo" in entry, f"token map: entry without one home chain or without ergo: {homes}")
        home = homes[0]
        dec = min(t["decimals"] for t in entry.values())
        need(entry["ergo"]["decimals"] == dec, f"token map: {entry[home]['name']} has more decimals on ergo than elsewhere")
        asset = {"key": f"{home}:{entry[home]['tokenId']}", "name": entry[home]["name"], "home": home,
                 "decimals": dec, "home_decimals": entry[home]["decimals"], "ergo_id": entry["ergo"]["tokenId"],
                 "in_release": True}
        for chain, t in entry.items():
            index[(chain, t["tokenId"].lower())] = asset
    return index


def asset_of(e, assets, reward=None):
    """The event's asset. A row with no token (the API dropped the asset) is identified from what its reward
    transaction paid to the bridge-fee wallet, if the amounts confirm it (see group_reward); until then, and before
    that transaction is read, it stays unidentified."""
    lt = e["lockToken"]
    if lt:
        a = assets.get((e["fromChain"], lt["id"].lower()))
        need(a, f"event {e['id']}: token {lt['id']} on {e['fromChain']} is not in the token map")
        need(a["decimals"] == lt["significantDecimal"],
             f"event {e['id']}: significantDecimal {lt['significantDecimal']}, token map gives {a['decimals']}")
        return a
    if reward and reward.get("fee_token"):
        tid, name, dec = reward["fee_token"]
        known = assets.get(("ergo", tid))
        if known:
            return known
        return {"key": f"ergo-token:{tid}", "name": f"{name or 'unnamed'} (not in release 7.2.0)", "home": None,
                "decimals": dec, "home_decimals": None, "ergo_id": tid, "in_release": False}
    return {"key": "unidentified", "name": "unidentified (API gives no token)", "home": None, "decimals": None,
            "home_decimals": None, "ergo_id": None, "in_release": False}


# ---------------------------------------------------------------- reward transaction cache

def compact(t, read_at, source="explorer"):
    """Explorer transaction -> small record. Addresses and tokens are written once and referred to by position."""
    addrs, toks = {}, {}

    def a(x):
        need(isinstance(x["address"], str) and x["address"], "box without an address")
        return addrs.setdefault(x["address"], len(addrs))

    def assets(x):
        need(isinstance(x["assets"], list), "assets: expected a list")
        return [[toks.setdefault((s["tokenId"], s.get("name"), s.get("decimals")), len(toks)),
                 to_int(s["amount"], "token amount")] for s in x["assets"]]
    need(t["inputs"] and t["outputs"], "transaction without inputs or outputs")
    ins = [[a(i), to_int(i["value"], "value"), assets(i), i.get("outputTransactionId")] for i in t["inputs"]]
    outs = [[a(o), to_int(o["value"], "value"), assets(o)] for o in t["outputs"]]
    return {"id": t["id"], "source": source, "read_at": read_at, "time": to_int(t["timestamp"]) // 1000,
            "height": to_int(t["inclusionHeight"]), "addr": list(addrs), "tok": [list(k) for k in toks],
            "in": ins, "out": outs}


def node_address(url):
    """The node's base address. Only this machine is accepted."""
    u = urllib.parse.urlsplit(url)
    if u.scheme != "http" or u.hostname not in NODE_HOSTS or u.username or u.path.strip("/") or u.query or u.fragment:
        raise ValueError(f"node address {url!r}: expected http://127.0.0.1:PORT or http://localhost:PORT")
    return f"http://{u.netloc}"


def check_node(base):
    """The node's facts, or BadReply when it is not a mainnet node whose transaction index is up to date."""
    info = fetch(f"{base}/info", lambda d: {"version": d["appVersion"], "network": d["network"], "index": d["isExplorer"],
                                            "chain": to_int(d["fullHeight"], "fullHeight"), "headers": to_int(d["headersHeight"], "headersHeight")})
    need(info["network"] == "mainnet", f"node is on {info['network']!r}, not mainnet")
    need(info["index"] is True, "node has no transaction index (isExplorer is not true)")
    h = fetch(f"{base}/blockchain/indexedHeight", lambda d: {k: to_int(d[k], k) for k in ("indexedHeight", "fullHeight")})
    need(abs(h["fullHeight"] - h["indexedHeight"]) <= NODE_LAG, f"node is still indexing: {h['indexedHeight']} of {h['fullHeight']}")
    need(info["headers"] - info["chain"] <= NODE_LAG, f"node is still syncing: block {info['chain']} of {info['headers']}")
    return {"version": info["version"], "network": info["network"], "indexed_height": h["indexedHeight"], "full_height": h["fullHeight"]}


def from_node(t):
    """The node's indexed transaction -> the explorer fields that `compact` reads. Differences between the two: the node calls
    the transaction that made an input `transactionId`, and gives no token names or decimals. These stay empty (never taken from
    a transaction); names come from the token map where the report needs one."""
    need(isinstance(t.get("blockId"), str) and to_int(t["inclusionHeight"], "inclusionHeight") > 0
         and to_int(t["numConfirmations"], "numConfirmations") >= NODE_CONFIRMATIONS,
         f"not confirmed by {NODE_CONFIRMATIONS} blocks: {t.get('numConfirmations')}")
    need([o["index"] for o in t["outputs"]] == list(range(len(t["outputs"]))), "outputs out of order")
    need(all(isinstance(i["transactionId"], str) and i["transactionId"] for i in t["inputs"]), "input without its origin")
    box = lambda b: {"address": b["address"], "value": b["value"], "assets": [{"tokenId": s["tokenId"], "amount": s["amount"]} for s in b["assets"]]}
    return {"id": t["id"], "timestamp": t["timestamp"], "inclusionHeight": t["inclusionHeight"],
            "inputs": [box(i) | {"outputTransactionId": i["transactionId"]} for i in t["inputs"]], "outputs": [box(o) for o in t["outputs"]]}


def traceable(r):
    """Whether a cached record says which transaction made each input (the trigger check needs it)."""
    return "addr" in r and all(b[3] is not None for b in r["in"])


def expand(r):
    """Either cache format -> {id, source, time, inputs [{address,value,assets,from_tx}], outputs [...], names}. Records from
    before the `source` field came from the explorer. Repeated addresses and token ids share one string in memory."""
    source = r.get("source", "explorer")
    if "addr" in r:
        A, T = [sys.intern(a) for a in r["addr"]], [(sys.intern(t[0]), *t[1:]) for t in r["tok"]]
        box = lambda b: {"address": A[b[0]], "value": b[1], "assets": [(T[i][0], n) for i, n in b[2]],
                         "from_tx": b[3] if len(b) > 3 else None}
        return {"id": r["id"], "source": source, "time": r["time"], "inputs": [box(b) for b in r["in"]],
                "outputs": [box(b) for b in r["out"]], "names": {t[0]: (t[1], t[2]) for t in T}}
    box = lambda b: {"address": b["address"], "value": b.get("value"), "from_tx": None,
                     "assets": [(t, to_int(n)) for t, n in b["assets"]]}
    return {"id": r["id"], "source": source, "time": None, "inputs": [box(b) for b in r["inputs"]],
            "outputs": [box(b) for b in r["outputs"]], "names": {}}


def read_jsonl(path):
    """(records, bytes that are complete lines). A last line cut off by a crash is ignored; any other bad line raises."""
    if not os.path.exists(path):
        return [], 0
    with open(path, "rb") as f:
        raw = f.read()
    good = raw.rfind(b"\n") + 1
    return [json.loads(line) for line in raw[:good].splitlines() if line.strip()], good


def of_the_source(error):
    """Whether a failed read points to the source (no connection, a timeout, 429, 5xx, a refusal such as 403) and not to the one transaction
    that was asked for (HTTP 400, 404 or 410, or a reply that is not usable)."""
    if not isinstance(error, SourceError):
        return False
    status = re.match(r"\S+: HTTP (\d+)\b", str(error))      # any other text of a SourceError names a failed connection
    return not status or int(status[1]) not in (400, 404, 410)


def fetch_rewards(ids, limit, path=None, log=print, node=None):
    """Read the given transactions into the cache, at most `limit` HTTP requests including retries: from the explorer, or from
    `node` (a base address), which is checked first. Returns {requests, read, failed: {id: reason}, stopped}.
    Five failures of the source with no transaction read between them stop the reading. A failure about one transaction does not count."""
    path = path or REWARDS
    os.makedirs(os.path.dirname(path), exist_ok=True)
    used = 0
    real = _http._transport

    def counting(*a):
        nonlocal used
        used += 1
        return real(*a)
    done, failed, streak, stopped = 0, {}, 0, None
    now = lambda: iso(datetime.datetime.now(datetime.UTC).timestamp())
    if node:
        node = node_address(node)
        _http.SLOW_HOSTS[urllib.parse.urlsplit(node).netloc] = NODE_GAP
    url = f"{node}/blockchain/transaction/byId/" if node else f"{API}/transactions/"
    with open(path + ".lock", "w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)  # one reader at a time
        _, good = read_jsonl(path)
        _http._transport = counting
        try:
            if node:
                facts = {"read_from": now()} | check_node(node)
                log(f"node {facts['version']} on {facts['network']}: indexed height {facts['indexed_height']}, full height {facts['full_height']}")
                with open(os.path.join(os.path.dirname(path), NODE_READS), "a") as f:
                    f.write(json.dumps(facts) + "\n")
            with open(path, "ab") as f:
                f.truncate(good)
                for tx in ids:
                    if not re.fullmatch(r"[0-9a-f]{64}", str(tx)):  # the event list is untrusted text; never put it in a URL
                        failed[tx] = "not a transaction id"
                        log(f"unread {tx!r}: {failed[tx]}")
                        continue
                    if used + _http.TRIES > limit:
                        stopped = f"request limit {limit}"
                        break

                    def parse(t, tx=tx):
                        need(t["id"] == tx, "transaction id mismatch")
                        return compact(from_node(t), now(), "node") if node else compact(t, now())
                    try:
                        rec = fetch(url + tx, parse)
                    except (SourceError, BadReply) as e:
                        failed[tx] = str(e)[:200]
                        streak += of_the_source(e)
                        log(f"unread {tx}: {failed[tx]}")
                        if streak >= 5:
                            stopped = "five failures in a row"
                            break
                        continue
                    streak = 0
                    f.write(json.dumps(rec, separators=(",", ":")).encode() + b"\n")
                    f.flush()
                    done += 1
                    if done % 50 == 0:
                        log(f"{now()} read {done} of {len(ids)}, {used} requests")
        finally:
            _http._transport = real
    return {"requests": used, "read": done, "failed": failed, "stopped": stopped}


def reading_plan(events, have, now, recent_days=30, per_chain=60, backfill=False):
    """Event reward transactions still to read, most useful first. The choice does not depend on what is cached,
    so a later run goes on where this one stopped: recent days; rows with no token; first, middle and last event of
    each asset; an even spread over time per source chain; and with `backfill` everything else, newest first."""
    rows = sorted((e for e in events if e.get("spendTxId")), key=lambda e: (e["timestamp"], e["id"]))
    chosen = [e for e in reversed(rows) if e["timestamp"] >= now - recent_days * 86400]
    chosen += [e for e in rows if not e["lockToken"]]

    def spread(group, k):
        n = len(group)
        return group if n <= k else [group[i * (n - 1) // (k - 1)] for i in range(k)]
    by_asset, by_chain = collections.defaultdict(list), collections.defaultdict(list)
    for e in rows:
        if e["lockToken"]:
            by_asset[(e["originalToken"]["chain"], e["originalToken"]["id"])].append(e)
        if e["timestamp"] < now - recent_days * 86400:
            by_chain[e["fromChain"]].append(e)
    for k in sorted(by_asset):
        chosen += spread(by_asset[k], 3)
    for k in sorted(by_chain):
        chosen += spread(by_chain[k], per_chain)
    if backfill:
        chosen += reversed(rows)
    return [t for t in dict.fromkeys(e["spendTxId"] for e in chosen) if t not in have]


def read_so_far(events, have):
    """(reward transactions of the event list that are in the cache, all of them)"""
    ids = {e["spendTxId"] for e in events if e.get("spendTxId")}
    return sum(t in have for t in ids), len(ids)


# ---------------------------------------------------------------- grouping

def group_reward(tx, event, ctx, token=None):
    """One reward transaction -> amounts by group (integers). `token` is the Ergo id of the transferred asset
    ('erg' for ERG); None means unknown, then it is the one token in the bridge-fee wallet's output, provided the event's
    figures confirm it: the fees paid in it are the listed fees, or the user got the amount less the listed or the paid
    fees. Not confirmed: no token is taken as transferred and those outputs are unplaced."""
    if token is None:
        got = {t for o in tx["outputs"] if o["address"] == ctx["bridge_fee"] for t, _ in o["assets"]}
        if len(got) == 1:
            guess = got.pop()
            r = group_reward(tx, event, ctx, guess)
            amount, listed = to_int(event["amount"]), (to_int(event["bridgeFee"]), to_int(event["networkFee"]))
            paid = (bridge_fee_paid(r), r["fees"]["network_fee_wallet"])
            if (sum(paid) and paid == listed) or (r["user"] and r["user"] in (amount - sum(listed), amount - sum(paid))):
                r["fee_token"] = (guess,) + tuple(tx["names"].get(guess, (None, None)))
                return r
    RSN, ERSN = ctx["rsn"], ctx["ersn"]
    ins = {i["address"] for i in tx["inputs"]}
    user = event["toAddress"] if event["toChain"] == "ergo" else None
    permit = {t for i in tx["inputs"] if i["address"] not in ctx["bridge"] for t, _ in i["assets"]} - {RSN, ERSN}
    r = {"RSN": {"watchers": 0, "guards": 0}, "eRSN": {"watchers": 0, "guards": 0},
         "fees": {"bridge_fee_wallet": 0, "fee_receivers": 0, "watchers": 0, "network_fee_wallet": 0},
         "user": 0, "user_nanoerg": 0, "watcher_boxes": 0, "receivers": {}, "unplaced": [], "fee_token": None,
         "permit_addresses": 0, "erg_minimum": None}
    guard_boxes = [o["value"] for o in tx["outputs"] if o["address"] == ctx["guards"]]
    if token == "erg":
        # the emission box holds only the minimum ERG
        r["erg_minimum"] = guard_boxes[0] if guard_boxes else None
    minimum = r["erg_minimum"]
    watcher_addresses = set()

    def unplaced(n, o, why, tokens=None):
        """List output n with the tokens concerned (default: all it holds), and its ERG where that is what moved."""
        held = [(t, amt) for t, amt in o["assets"] if tokens is None or t in tokens]
        known = lambda t: ctx["assets"].get(("ergo", t), {})
        row = {"output": n, "address": o["address"], "why": why, "tokens": []}
        for t, amt in held:
            name, dec = tx["names"].get(t) or (None, None)
            row["tokens"].append({"token": t, "name": name or known(t).get("name"), "amount": amt,
                                  "decimals": dec if dec is not None else known(t).get("decimals")})
        if token == "erg" or not held:
            row["nanoerg"] = o["value"]
        r["unplaced"].append(row)

    def moved(o):
        if token == "erg":
            return None if minimum is None or o["value"] is None else o["value"] - minimum
        return sum(n for t, n in o["assets"] if t == token)

    for n, o in enumerate(tx["outputs"]):
        a, held = o["address"], {t for t, _ in o["assets"]}
        placed = {token}
        if a in ctx["bridge"] or a == MINER_FEE:
            continue
        if a == ctx["guards"]:
            for t, amt in o["assets"]:
                if t in (RSN, ERSN):
                    r["RSN" if t == RSN else "eRSN"]["guards"] += amt
            placed |= {RSN, ERSN}
            if token not in (RSN, ERSN, "erg") and token in held:
                unplaced(n, o, "guards' wallet received the transferred token", {token})
        elif a in (ctx["bridge_fee"], ctx["network_fee"]):
            amt = moved(o)
            if amt is None:
                unplaced(n, o, "ERG fee box, but no emission box to read the minimum ERG from")
            else:
                r["fees"]["bridge_fee_wallet" if a == ctx["bridge_fee"] else "network_fee_wallet"] += amt
        elif a == user:
            r["user"] += moved(o) or 0
            r["user_nanoerg"] = None if o["value"] is None or r["user_nanoerg"] is None else r["user_nanoerg"] + o["value"]
        elif a in ins:
            income = held & {RSN, ERSN, token}
            if income:
                unplaced(n, o, "continuing address holds RSN, eRSN or the transferred token", income)
            continue
        elif not is_key_address(a) and held & permit:
            watcher_addresses.add(a)
            r["watcher_boxes"] += 1
            for t, amt in o["assets"]:
                if t in (RSN, ERSN):
                    r["RSN" if t == RSN else "eRSN"]["watchers"] += amt
                elif t == token:
                    r["fees"]["watchers"] += amt
            placed |= {RSN, ERSN} | permit
        elif is_key_address(a) and (token == "erg" or token in held):
            if (a, token) not in ctx["receivers"]:
                unplaced(n, o, "unknown key address received the transferred token")
                continue
            amt = moved(o)
            if amt is None or amt < 0:
                unplaced(n, o, "ERG box below or without a known minimum")
            else:
                r["fees"]["fee_receivers"] += amt
                r["receivers"][a] = r["receivers"].get(a, 0) + amt
        else:
            unplaced(n, o, "address not in any group")
            continue
        if held - placed:
            unplaced(n, o, "unexpected token", held - placed)
    if token == "erg" and r["watcher_boxes"] and all(i["value"] is not None for i in tx["inputs"]):
        # permits take back the ERG of the event and commitment boxes; more than that would be a fee share
        gain = (sum(o["value"] for o in tx["outputs"] if o["address"] in watcher_addresses)
                - sum(i["value"] for i in tx["inputs"] if i["address"] not in ctx["bridge"]))
        if gain > 0:
            r["fees"]["watchers"] = gain
    r["permit_addresses"] = len(watcher_addresses)
    r["trigger_spent"] = (None if any(i["from_tx"] is None for i in tx["inputs"])
                          else event.get("triggerTxId") in {i["from_tx"] for i in tx["inputs"]})
    return r


def bridge_fee_paid(g):
    return sum(g["fees"][k] for k in ("bridge_fee_wallet", "fee_receivers", "watchers"))


def share_text(part, whole):
    """Percent with three decimals from integers, rounded to the nearest; '-' when there is nothing to divide."""
    if not whole:
        return "-"
    n = (200000 * part + whole) // (2 * whole)
    return f"{n // 1000}.{n % 1000:03d}"


def in_band(watchers, guards):
    return SHARE_LOW * (watchers + guards) <= 100 * watchers <= SHARE_HIGH * (watchers + guards)


# ---------------------------------------------------------------- aggregation

VALUED = ("amount", "bridge_fee", "network_fee")    # figures of completed events that get a dollar value


def new_figures():
    return {"count": 0, "amount": 0, "bridge_fee": 0, "network_fee": 0}


def new_state_row():
    return ({s: new_figures() for s in STATES}
            | {"fees_over_amount": {s: {"count": 0, "bridge_fee": 0, "network_fee": 0} for s in STATES}, "first": None, "last": None,
               "values": {k: {} for k in VALUED}})


def over_amount(e):
    """Fees above the amount cannot have been charged. Such rows are kept out of the fee sums and shown on their own."""
    return to_int(e["bridgeFee"], "bridgeFee") + to_int(e["networkFee"], "networkFee") > to_int(e["amount"], "amount")


def add_traffic(row, e, state, asset, price):
    row.setdefault(state, new_figures())
    row["fees_over_amount"].setdefault(state, {"count": 0, "bridge_fee": 0, "network_fee": 0})
    row[state]["count"] += 1
    row[state]["amount"] += to_int(e["amount"], "amount")
    fees = row["fees_over_amount"][state] if over_amount(e) else row[state]
    fees["count"] += fees is not row[state]
    fees["bridge_fee"] += to_int(e["bridgeFee"], "bridgeFee")
    fees["network_fee"] += to_int(e["networkFee"], "networkFee")
    if state == "completed":
        add_value(row["values"]["amount"], asset, to_int(e["amount"]), price)
        if not over_amount(e):
            add_value(row["values"]["bridge_fee"], asset, to_int(e["bridgeFee"]), price)
            add_value(row["values"]["network_fee"], asset, to_int(e["networkFee"]), price)
    d = day(e["timestamp"])
    row["first"] = min(row["first"] or d, d)
    row["last"] = max(row["last"] or d, d)


def new_earned():
    return {"events_measured": 0, "events_not_read": 0, "events_without_reward_tx": 0, "events_invalid": 0,
            "invalid_not_read": 0, "events_seized": 0, "seized_not_read": 0, "events_other_status": {}, "events_shared_tx": 0, "events_with_unplaced": 0, "trigger_checked": 0, "trigger_failed": 0,
            "trigger_not_checked": 0,
            "rewards": {t: {"events": 0, "watchers": 0, "guards": 0, "value": {"watchers": {}, "guards": {}}} for t in ("RSN", "eRSN")},
            "share": None, "fees": {}, "split_patterns": {}}


FEE_FIGURES = ("bridge_fee_charged", "network_fee_charged", "bridge_fee_wallet", "fee_receivers", "watchers", "network_fee_wallet")


def fee_row(bucket, asset):
    return bucket["fees"].setdefault(asset["key"], {"events": 0, "events_not_read": 0} | {k: 0 for k in FEE_FIGURES}
                                     | {"value": {k: {} for k in FEE_FIGURES}})


def add_earned(bucket, e, asset, g, price, reward_prices):
    bucket["events_measured"] += 1
    bucket["events_with_unplaced"] += bool(g["unplaced"])
    bucket[{None: "trigger_not_checked", False: "trigger_failed", True: "trigger_checked"}[g["trigger_spent"]]] += 1
    w = {t: g[t]["watchers"] for t in ("RSN", "eRSN")}
    u = {t: g[t]["guards"] for t in ("RSN", "eRSN")}
    for t in ("RSN", "eRSN"):
        if w[t] + u[t]:
            bucket["rewards"][t]["events"] += 1
            bucket["rewards"][t]["watchers"] += w[t]
            bucket["rewards"][t]["guards"] += u[t]
            for who, n in (("watchers", w[t]), ("guards", u[t])):
                add_value(bucket["rewards"][t]["value"][who], {"name": t, "decimals": 3}, n, reward_prices[t])
    W, G = sum(w.values()), sum(u.values())
    if W + G:
        s = bucket["share"]
        if s is None:
            bucket["share"] = {"min": [W, W + G], "max": [W, W + G]}
        else:
            if W * s["min"][1] < s["min"][0] * (W + G):
                s["min"] = [W, W + G]
            if W * s["max"][1] > s["max"][0] * (W + G):
                s["max"] = [W, W + G]
    f = fee_row(bucket, asset)
    f["events"] += 1
    if not over_amount(e):
        f["bridge_fee_charged"] += to_int(e["bridgeFee"])
        f["network_fee_charged"] += to_int(e["networkFee"])
        add_value(f["value"]["bridge_fee_charged"], asset, to_int(e["bridgeFee"]), price)
        add_value(f["value"]["network_fee_charged"], asset, to_int(e["networkFee"]), price)
    for k, v in g["fees"].items():
        f[k] += v
        add_value(f["value"][k], asset, v, price)
    paid = bridge_fee_paid(g)
    if paid:
        # wallet / receivers / watchers, nearest whole percent
        p = "/".join(str((200 * g["fees"][k] + paid) // (2 * paid)) for k in ("bridge_fee_wallet", "fee_receivers", "watchers"))
        d = day(e["timestamp"])
        q = bucket["split_patterns"].setdefault(p, {"events": 0, "first": d, "last": d})
        q["events"] += 1
        q["first"], q["last"] = min(q["first"], d), max(q["last"], d)


def finish_earned(b):
    s = b["share"]
    W = sum(b["rewards"][t]["watchers"] for t in b["rewards"])
    G = sum(b["rewards"][t]["guards"] for t in b["rewards"])
    b["share"] = None if s is None else {"watchers_percent": share_text(W, W + G), "guards_percent": share_text(G, W + G),
                                         "watchers_percent_min": share_text(*s["min"]),
                                         "watchers_percent_max": share_text(*s["max"])}
    fees = list(b["fees"].values())
    b["value"] = ({f"rewards_{who}": value_block(*(r["value"][who] for r in b["rewards"].values())) for who in ("watchers", "guards")}
                  | {k: value_block(*(f["value"][k] for f in fees)) for k in FEE_FIGURES}) if b["events_measured"] else None
    for r in b["rewards"].values():
        r["value"] = {who: value_block(v) for who, v in r["value"].items()} if b["events_measured"] else None
    for f in fees:
        f["value"] = {k: value_block(v) for k, v in f["value"].items()}
        if not f["events"]:
            f.update(dict.fromkeys(FEE_FIGURES + ("value",)))  # nothing read: unknown, not zero


def add_receivers(summary, e, asset, g):
    """Who got the fee-receiver part, per asset: each receiver on its own, and each set of receivers with its period."""
    if not g["receivers"]:
        return
    s = summary.setdefault(asset["key"], {"receivers": {}, "sets": {}})
    rows = [(s["receivers"].setdefault(short(a), {"status": RECEIVER_STATUS, "events": 0, "amount": 0}), n)
            for a, n in sorted(g["receivers"].items())]
    rows.append((s["sets"].setdefault(" + ".join(short(a) for a in sorted(g["receivers"])), {"events": 0, "amount": 0}),
                 sum(g["receivers"].values())))
    for row, n in rows:
        row["events"] += 1
        row["amount"] += n
        row.setdefault("first_event", e["id"])  # events come in ascending id
        row.setdefault("first", day(e["timestamp"]))
        row["last_event"], row["last"] = e["id"], day(e["timestamp"])


def build(events, rewards, ctx, table=None):
    """Everything the report needs. `rewards` is {transaction id: expanded transaction}, `table` the daily price table;
    without a table every event is unpriced."""
    assets_seen, routes, traffic, receivers = {}, {}, {}, {}
    chains = {c: {"deposits": {}, "withdrawals": {}, "earned_on_deposits": new_earned(),
                  "earned_on_withdrawals": new_earned()} for c in CHAINS}
    total = new_earned()
    counts = collections.Counter()
    exc, measured, valued, priced, own = [], [], [], [], []
    named_by_reward = collections.Counter()
    proof = collections.defaultdict(lambda: {"events": 0, "fees_equal": 0, "user_payouts": 0, "user_payouts_equal": 0, "user_payouts_short": 0})
    erg_payouts = {"compared": 0, "short": 0, "not_compared": 0, "box_less_due": collections.Counter()}

    def note(kind, e, asset, detail, **figures):
        exc.append({"kind": kind, "id": e["id"], "event": e["eventId"], "from": e["fromChain"], "to": e["toChain"],
                    "asset": asset["name"], "decimals": asset["decimals"], "date": day(e["timestamp"]),
                    "reward_tx": e.get("spendTxId"), "detail": detail, **figures})

    # a reward transaction belongs to the first event that names it and that the API has not given a status of its own; any other event that names it is not summed
    owner = {}
    for e in sorted(events, key=lambda e: (stopped(event_state(e)), e["id"])):
        if e.get("spendTxId"):
            owner.setdefault(e["spendTxId"], e["id"])

    for e in sorted(events, key=lambda e: e["id"]):
        need(e["fromChain"] in chains and e["toChain"] in chains, f"event {e['id']}: unknown chain")
        state = event_state(e)
        counts[state] += 1
        tx = rewards.get(e.get("spendTxId") or "")
        g = None
        if tx:
            named = asset_of(e, ctx["assets"]) if e["lockToken"] else None
            g = group_reward(tx, e, ctx, named["ergo_id"] if named else None)
        asset = asset_of(e, ctx["assets"], g)
        k = asset["key"]
        assets_seen[k] = asset
        if not e["lockToken"]:
            named_by_reward[k] += 1
        if tx and tx.get("source") == "node":
            unnamed = {t["token"] for u in g["unplaced"] for t in u["tokens"] if t["decimals"] is None}
            if asset["ergo_id"] and asset["decimals"] is None:
                unnamed.add(asset["ergo_id"])
            for t in sorted(unnamed):
                note("TOKEN NOT NAMED BY THE NODE", e, asset, f"token {t} in transaction {e['spendTxId']}: not in the token map, and the node gives no name or decimals")
        price = price_on(table, k, e["timestamp"])
        reward_prices = {t: price_on(table, "ergo:" + ctx[i], e["timestamp"]) for t, i in (("RSN", "rsn"), ("eRSN", "ersn"))}
        for side, c in (("deposits", e["fromChain"]), ("withdrawals", e["toChain"])):
            add_traffic(chains[c][side].setdefault(k, new_state_row()), e, state, asset, price)
        add_traffic(routes.setdefault((k, e["fromChain"], e["toChain"]), new_state_row()), e, state, asset, price)
        add_traffic(traffic.setdefault(k, new_state_row()), e, state, asset, price)

        dollars = lambda n: "" if price["basis"] == "unpriced" else f"{Decimal(micros(n, asset['decimals'], price['price'])).scaleb(-6):f}"
        used = {"price_usd": price["price"] or "", "price_day": price["day"] or "", "price_basis": price["basis"], "value_usd": dollars(to_int(e["amount"]))}
        fees_usd = {f: "" if over_amount(e) else dollars(to_int(e[x])) for f, x in (("bridge_fee_usd", "bridgeFee"), ("network_fee_usd", "networkFee"))}
        valued.append({"id": e["id"], "event": e["eventId"], "date": day(e["timestamp"]), "timestamp": iso(e["timestamp"]), "status": state,
                       "from": e["fromChain"], "to": e["toChain"], "asset": asset["name"], "decimals": asset["decimals"], "amount": to_int(e["amount"]),
                       "bridge_fee": to_int(e["bridgeFee"]), "network_fee": to_int(e["networkFee"]), **used, **fees_usd})
        if state == "completed" and price["basis"] != "unpriced" and to_int(e["amount"]):
            priced.append((micros(to_int(e["amount"]), asset["decimals"], price["price"]), k, valued[-1]))
        if over_amount(e):
            note("FEES ABOVE THE AMOUNT", e, asset, f"status {state}; fees left out of the fee sums", amount=to_int(e["amount"]),
                 bridge_fee_charged=to_int(e["bridgeFee"]), network_fee_charged=to_int(e["networkFee"]))
        buckets = [total, chains[e["fromChain"]]["earned_on_deposits"], chains[e["toChain"]]["earned_on_withdrawals"]]
        shared_tx = bool(e.get("spendTxId")) and owner[e["spendTxId"]] != e["id"]
        if shared_tx:
            note("REWARD TRANSACTION SHARED", e, asset, f"event {owner[e['spendTxId']]} names the same reward transaction; this event is not in the earned sums")
        if stopped(state):
            word, reason = shared.own_status(e)
            unread = bool(e.get("spendTxId")) and not g
            own.append({"id": e["id"], "event": e["eventId"], "status": word, "known_status": known_state(state), "reason": reason, "date": day(e["timestamp"]),
                        "from": e["fromChain"], "to": e["toChain"], "asset_key": k, "asset": asset["name"], "decimals": asset["decimals"], "amount": to_int(e["amount"]),
                        "text": shared.status_in_full(e)})
            for b in buckets:
                if known_state(state):
                    b[f"events_{state}"] += 1
                    b[f"{state}_not_read"] += unread
                else:
                    x = b["events_other_status"].setdefault(word, {"events": 0, "not_read": 0})
                    x["events"] += 1
                    x["not_read"] += unread
            if g and (sum(g["RSN"].values()) + sum(g["eRSN"].values()) or sum(g["fees"].values())):
                note("INVALID EVENT PAID" if state == "invalid" else "STOPPED EVENT PAID", e, asset, "an invalid event's Ergo transaction paid a reward or fee"
                     if state == "invalid" else f"{shared.status_text(e)}, and its Ergo transaction paid a reward or fee")
            continue
        if not e.get("spendTxId"):
            for b in buckets:
                b["events_without_reward_tx"] += 1
            note("NO REWARD TRANSACTION", e, asset, f"status {state}, event of {iso(e['timestamp'])}", amount=to_int(e["amount"]))
            continue
        if shared_tx:
            for b in buckets:
                b["events_shared_tx"] += 1
            continue
        if not g:
            for b in buckets:
                b["events_not_read"] += 1
                fee_row(b, asset)["events_not_read"] += 1
            continue
        for b in buckets:
            add_earned(b, e, asset, g, price, reward_prices)
        add_receivers(receivers, e, asset, g)
        W, G = (sum(g[t][x] for t in ("RSN", "eRSN")) for x in ("watchers", "guards"))
        if not W + G:
            note("NO REWARD PAID", e, asset, "no RSN or eRSN to watchers or guards")
        elif not in_band(W, G):
            note("SHARE OUTSIDE BAND", e, asset, f"watcher share {share_text(W, W + G)}%", watchers=W, guards=G)
        for u in g["unplaced"]:
            a = u["address"]
            note("UNPLACED OUTPUT", e, asset, f"output {u['output']} to {a[:14]}…{a[-6:]}: {u['why']}; in no earned sum",
                 tokens=u["tokens"], **{k: u[k] for k in ("nanoerg",) if k in u})
        if g["trigger_spent"] is False:
            note("NOT THIS EVENT", e, asset, "the reward transaction does not spend a box of the event's trigger transaction; the event's figures are still in the earned sums")
        if g["permit_addresses"] > 1:
            note("SEVERAL WATCHER CONTRACTS", e, asset, f"{g['permit_addresses']} watcher contract addresses in one transaction")
        bridge_paid = bridge_fee_paid(g)
        bridge_due, net_due, net_paid = to_int(e["bridgeFee"]), to_int(e["networkFee"]), g["fees"]["network_fee_wallet"]
        measured.append({"id": e["id"], "event": e["eventId"], "date": day(e["timestamp"]), "from": e["fromChain"], "to": e["toChain"],
                         "asset": asset["name"], "decimals": asset["decimals"], "amount": to_int(e["amount"]),
                         "bridge_fee_charged": bridge_due, "bridge_fee_wallet": g["fees"]["bridge_fee_wallet"],
                         "fee_receivers": g["fees"]["fee_receivers"], "bridge_fee_watchers": g["fees"]["watchers"],
                         "network_fee_charged": net_due, "network_fee_wallet": net_paid,
                         "watchers_rsn": g["RSN"]["watchers"], "guards_rsn": g["RSN"]["guards"],
                         "watchers_ersn": g["eRSN"]["watchers"], "guards_ersn": g["eRSN"]["guards"],
                         "watcher_boxes": g["watcher_boxes"], "reward_tx": e["spendTxId"], **used})
        p = proof[k]
        p["events"] += 1
        if (bridge_paid, net_paid) == (bridge_due, net_due):
            p["fees_equal"] += 1
        else:
            note("FEE CHARGED NOT EQUAL TO FEE PAID", e, asset, "event list against reward transaction",
                 bridge_fee_charged=bridge_due, bridge_fee_paid=bridge_paid, network_fee_charged=net_due, network_fee_paid=net_paid)
        if e["toChain"] != "ergo":
            continue
        if asset["ergo_id"] is None:
            note("USER PAYOUT NOT COMPARED", e, asset, "the asset is not identified")
            continue
        is_erg = asset["ergo_id"] == "erg"
        got, due_listed = g["user_nanoerg"] if is_erg else g["user"], to_int(e["amount"]) - bridge_due - net_due
        if got is None:
            erg_payouts["not_compared"] += 1
            note("USER PAYOUT NOT COMPARED", e, asset, "the cached transaction has no ERG value for the user's box")
            continue
        p["user_payouts"] += 1
        if got < due_listed:
            p["user_payouts_short"] += 1
            note("USER PAID LESS THAN AMOUNT LESS LISTED FEES", e, asset, "the user's whole ERG box" if is_erg else "same Ergo transaction",
                 user_due=due_listed, user_paid=got, shortfall=due_listed - got)
        if is_erg:
            p["user_payouts_equal"] = None  # the box also holds a minimum of ERG: only a shortfall can be told
            erg_payouts["compared"] += 1
            erg_payouts["short"] += got < due_listed
            erg_payouts["box_less_due"][got - due_listed] += 1
            continue
        due = to_int(e["amount"]) - bridge_paid - net_paid
        p["user_payouts_equal"] += got == due
        if got != due:
            note("USER PAYOUT NOT EQUAL TO AMOUNT LESS FEES PAID", e, asset, "same Ergo transaction", user_due=due, user_paid=got)
    for b in [total] + [chains[c][s] for c in CHAINS for s in ("earned_on_deposits", "earned_on_withdrawals")]:
        finish_earned(b)
    erg_payouts["box_less_due"] = [{"nanoerg": d, "events": n} for d, n in sorted(erg_payouts["box_less_due"].items(), key=lambda x: (-x[1], x[0]))]
    return {"traffic": traffic, "fee_receivers": receivers, "erg_payouts": erg_payouts, "assets": assets_seen, "chains": chains, "routes": routes, "total": total, "counts": dict(counts), "own_status": own,
            "exceptions": exc, "measured": measured, "valued": valued, "priced": priced, "named_by_reward": named_by_reward, "unit_proof": {k: dict(v) for k, v in proof.items()}}


# ---------------------------------------------------------------- values at the price on the day of the transfer

def load_price_table(path=None):
    """The committed table of tools/price_history.py, checked. Raises BadReply when it is missing or malformed."""
    path = path or PRICE_TABLE
    again = "build it with: python3 -B -m tools.price_history"
    need(os.path.exists(path), f"no price table at {path}: {again}")
    try:
        with open(path) as f:
            table = json.load(f)
        for key, days in table["prices"].items():
            need(key in table["assets"], f"price table: {key} has prices but no source")
            for d, p in days.items():
                need(isinstance(p, str) and Decimal(p).is_finite() and Decimal(p) > 0, f"price table: {key} {d}: price {p!r}")
                need(datetime.date.fromisoformat(d).isoformat() == d, f"price table: {key}: day {d!r}")
        for key, days in table.get("suspect", {}).items():
            need(not set(days) & set(table["prices"].get(key, {})), f"price table: {key}: a suspect day is also held as a price")
        need(all(k in table["prices"] for k in table["assets"]) and isinstance(table["no_price"], dict), "price table: incomplete")
    except (ValueError, ArithmeticError, KeyError, TypeError, AttributeError) as e:
        raise BadReply(f"price table {path} cannot be read ({type(e).__name__}: {e})") from e
    return table


def price_on(table, key, ts):
    """{price, day, basis} of an asset on the UTC day of `ts`. basis: exact, carried (an earlier day, at most CARRY_DAYS
    back) or unpriced (price and day are None)."""
    days = table["prices"].get(key, {}) if table else {}
    for back in range(CARRY_DAYS + 1):
        d = day(ts - back * 86400)
        if d in days:
            return {"price": days[d], "day": d, "basis": "carried" if back else "exact"}
    return {"price": None, "day": None, "basis": "unpriced"}


def half_up(x):
    return int(x.quantize(Decimal(1), rounding=ROUND_HALF_UP))


def micros(amount, decimals, price):
    """Value in whole millionths of a dollar. Exact Decimal arithmetic, one rounding, half up."""
    with localcontext() as c:
        c.prec = 100
        return half_up((Decimal(amount) * Decimal(price)).scaleb(6 - decimals))


def add_value(acc, asset, amount, price):
    """Add one event's amount to acc = {asset name: {micros, exact, carried, unpriced}}. A zero amount is not counted."""
    if not amount:
        return
    v = acc.setdefault(asset["name"], {"micros": 0, "exact": 0, "carried": 0, "unpriced": 0})
    v[price["basis"]] += 1
    if price["basis"] != "unpriced":
        v["micros"] += micros(amount, asset["decimals"], price["price"])


def to_cents(total):
    """Whole millionths of a dollar (never negative) to whole cents, half up, in integers only."""
    return (total + 5000) // 10000


def value_block(*accs):
    """Dollar sum with the events behind it. None when there are amounts and none of them is priced, never zero."""
    n, total, left_out = collections.Counter(), 0, collections.Counter()
    for acc in accs:
        for name, v in acc.items():
            total += v["micros"]
            n.update({k: v[k] for k in ("exact", "carried", "unpriced")})
            left_out[name] += v["unpriced"]
    priced = n["exact"] + n["carried"]
    return {"usd_cents": to_cents(total) if priced or not n["unpriced"] else None, "basis": VALUE_BASIS,
            "events_exact": n["exact"], "events_carried": n["carried"], "events_unpriced": n["unpriced"],
            "unpriced_events_by_asset": {k: c for k, c in sorted(left_out.items()) if c}} | ({"is_minimum": True} if n["unpriced"] else {})


def merged(rows, field):
    return value_block(*(r["values"][field] for r in rows))


def freshness(table, newest):
    """How far the table's last day lies behind `newest`, the day of the newest event, and which feeds ended before it."""
    number = lambda d: datetime.date.fromisoformat(d).toordinal()
    last = {k: max(days) for k, days in table["prices"].items() if days}
    end = max(last.values(), default=None)
    behind = max(0, number(newest) - number(end)) if newest and end else None
    return {"table_last_day": end, "newest_event_day": newest, "table_behind": None if behind is None else behind > 0, "days_behind": behind,
            "feeds_ended": [{"asset": k, "name": table["assets"][k]["name"], "last_day": d} for k, d in sorted(last.items())
                            if number(end) - number(d) > CARRY_DAYS]}


def freshness_text(f):
    n = f["days_behind"]
    return (f"Price table ends {f['table_last_day']}; newest event {f['newest_event_day'] or 'not given'}"
            + (f": TABLE BEHIND by {n} day{'s' * (n > 1)}, run python3 -B -m tools.price_history" if n else ""))


def price_source(table, newest=None):
    """What the JSON output says about the table: everything but the prices."""
    if table is None:
        return None
    return {"basis": VALUE_BASIS, "table": "reference/prices-daily.json", "timestamp_used": TIMESTAMP_USED, "carry_days": CARRY_DAYS,
            **freshness(table, newest), "about": table["about"], "assets": table["assets"], "no_price": table["no_price"],
            "suspect": table.get("suspect", {})}


def price_group(table, key):
    """Which of PRICE_GROUPS the asset's price comes from."""
    if key == "ergo:erg":
        return PRICE_GROUPS[0]
    if key in LARGE_COINS:
        return PRICE_GROUPS[1]
    return PRICE_GROUPS[2 if table["assets"][key]["id"].startswith("coingecko:") else 3]


def largest_events(res, table, n=10):
    """The n completed transfers of the highest value, each with its share of the priced total."""
    total = sum(m for m, _, _ in res["priced"])
    return [{"id": row["id"], "event": row["event"], "date": row["date"], "asset": row["asset"], "amount": units(row["amount"], row["decimals"]),
             "usd_cents": to_cents(m), "share_percent": share_text(m, total), "price_basis": row["price_basis"], "price_source": price_group(table, k)}
            for m, k, row in sorted(res["priced"], key=lambda x: (-x[0], x[2]["id"]))[:n]]


def by_price_source(res, table):
    sums = dict.fromkeys(PRICE_GROUPS, 0)
    for m, k, _ in res["priced"]:
        sums[price_group(table, k)] += m
    return {g: to_cents(m) for g, m in sums.items()}


# ---------------------------------------------------------------- checks against other work

def check_bitcoin(res, path=os.path.join(ROOT, "tests/fixtures/flows/bitcoin-history/reference.json")):
    """[(what, ours, reference)] against a separate count of the Bitcoin traffic, made on 2026-12-24. Holds only while the event snapshot is the same."""
    with open(path) as f:
        ref = json.load(f)
    b = res["chains"]["bitcoin"]
    dep = b["deposits"]["bitcoin:btc"]
    wd = b["withdrawals"]["bitcoin:btc"]
    both = [b["earned_on_deposits"], b["earned_on_withdrawals"]]
    live = lambda k: dep["completed"][k] + dep["in_flight"][k]
    fees = lambda k: sum(x["fees"].get("bitcoin:btc", {}).get(k) or 0 for x in both)  # a side with nothing read holds None
    rew = lambda t, g: sum(x["rewards"][t][g] for x in both)
    T, R = ref["traffic"], ref["rewards"]
    rows = [("deposits, count", live("count"), T["deposits"]["count"]), ("deposits, sats", live("amount"), T["deposits"]["amount"]),
            ("deposits in flight", dep["in_flight"]["count"], T["deposits"]["pending"]),
            ("deposits, bridge fee", live("bridge_fee"), T["deposits"]["bridge_fee"]),
            ("deposits, network fee", live("network_fee"), T["deposits"]["network_fee"]),
            ("withdrawals, all events", sum(wd[s]["count"] for s in states_in([wd])), T["withdrawals"]["count"]),
            ("withdrawals completed", wd["completed"]["count"], T["withdrawals"]["paid"]),
            ("withdrawals invalid", wd["invalid"]["count"], T["withdrawals"]["rejected"]),
            ("withdrawals, sats", wd["completed"]["amount"], T["withdrawals"]["amount"]),
            ("withdrawals, bridge fee", wd["completed"]["bridge_fee"], T["withdrawals"]["bridge_fee"]),
            ("withdrawals, network fee", wd["completed"]["network_fee"], T["withdrawals"]["network_fee"])]
    for t, v in T["deposits"]["to"].items():
        r = res["routes"][("bitcoin:btc", "bitcoin", t)]
        rows.append((f"to {t}, count and sats", [r["completed"][k] + r["in_flight"][k] for k in ("count", "amount")], [v["count"], v["amount"]]))
    for f, v in T["withdrawals"]["from"].items():
        r = res["routes"][("bitcoin:btc", f, "bitcoin")]["completed"]
        rows.append((f"from {f}, count and sats", [r["count"], r["amount"]], [v["count"], v["amount"]]))
    rows += [("events with a reward", sum(x["events_measured"] for x in both), R["events_with_reward"]),
             ("watchers RSN", rew("RSN", "watchers"), R["totals"]["watchers_RSN"]), ("guards RSN", rew("RSN", "guards"), R["totals"]["guards_RSN"]),
             ("watchers eRSN", rew("eRSN", "watchers"), R["totals"]["watchers_eRSN"]), ("guards eRSN", rew("eRSN", "guards"), R["totals"]["guards_eRSN"]),
             ("bridge-fee wallet, sats", fees("bridge_fee_wallet"), R["totals"]["rsbtc_bridge_fee_wallet"]),
             ("network-fee wallet, sats", fees("network_fee_wallet"), R["totals"]["rsbtc_network_fee_wallet"])]
    return rows


def check_ada(res, path):
    """Per event against the file of a separate count of the ADA fees: (events compared, their total, [differences]).
    The file is not part of this repository: --ada-ledger names it. When it is missing `run_checks` says NOT COMPARED, and that counts as a difference."""
    with open(path) as f:
        theirs = {r["event_id"]: r for r in csv.DictReader(f)}
    pairs = (("bridge_fee_wallet", "rsada_to_bridge_fee_address"), ("network_fee_wallet", "rsada_to_network_fee_wallet"),
             ("bridge_fee_charged", "event_bridge_fee"), ("amount", "event_amount"), ("watcher_boxes", "watcher_boxes"))
    n, diffs = 0, []
    for m in res["measured"]:
        t = theirs.get(m["event"])
        if not t:
            if m["asset"] == "ADA":
                diffs.append((m["id"], "not in the ADA file", None, None))
            continue
        n += 1
        mine = [(b, m[a]) for a, b in pairs]
        mine += [("reward_to_watchers", m["watchers_rsn"] + m["watchers_ersn"]), ("reward_to_guards_address", m["guards_rsn"] + m["guards_ersn"]),
                 ("rsada_to_watchers_or_others", m["bridge_fee_watchers"] + m["fee_receivers"])]
        diffs += [(m["id"], k, v, int(t[k])) for k, v in mine if v != int(t[k])]
    return n, len(theirs), diffs


# ---------------------------------------------------------------- report

def units(n, dec):
    if dec is None:
        return f"{n} (unit unknown)"
    sign, n = "-" if n < 0 else "", abs(n)
    whole, frac = divmod(n, 10 ** dec)
    return f"{sign}{whole:,}" + (f".{frac:0{dec}d}" if dec else "")


def usd(cents):
    return "not priced" if cents is None else f"${cents // 100:,}.{cents % 100:02d}"


def counted(v):
    """The events behind a value block, in words."""
    return f"{v['events_exact']} exact, {v['events_carried']} carried, {v['events_unpriced']} unpriced"


def usd_text(v):
    """The dollar sum of a value block; "at least" when unpriced events are left out of it."""
    return ("at least " if v.get("is_minimum") and v["usd_cents"] is not None else "") + usd(v["usd_cents"])


def valued_text(v):
    names = ", ".join(f"{k} {n}" for k, n in v["unpriced_events_by_asset"].items())
    return f"{usd_text(v)} ({counted(v)}{': ' + names if names else ''})"


def counted_states(rows):
    rows = list(rows)
    return {s: sum(r[s]["count"] for r in rows if s in r) for s in states_in(rows)}


def to_json(res, meta, table):
    A = res["assets"]

    over = {s: sum(r["fees_over_amount"].get(s, {"count": 0})["count"] for r in res["traffic"].values()) for s in states_in(res["traffic"].values())}

    def values(*rows):
        return {"value_completed": merged(rows, "amount"), "bridge_fee_value_completed": merged(rows, "bridge_fee"),
                "network_fee_value_completed": merged(rows, "network_fee")}

    def plain(row):
        return {k: v for k, v in row.items() if k != "values"}

    def side(c, rows):
        out = {"count": counted_states(rows.values()), **values(*rows.values()), "by_asset": {}}
        for k in sorted(rows):
            out["by_asset"][k] = {"name": A[k]["name"], "decimals": A[k]["decimals"],
                                  **({"home": A[k]["home"] == c} if c else {"home_chain": A[k]["home"]}), **plain(rows[k]), **values(rows[k])}
        return out
    return {
        "generated_at": meta["generated_at"],
        "read_me": [
            "deposits = events with fromChain equal to this chain (the user locks or returns there); withdrawals = events with toChain equal to it (the bridge pays there).",
            "Every event is one deposit and one withdrawal. Adding figures over chains counts each event twice; use `total.traffic` and `total.earned`, which hold each event once.",
            "Amounts are integers. Divide by 10^decimals of that asset. RSN and eRSN have 3 decimals.",
            "home: true marks the assets that move this chain's own native custody; the others are wrapped traffic.",
            "Counts, amounts and fees charged: Rosen API event list, one source, not checked against the chains here.",
            "earned_* : read from the Ergo reward transactions, only for events_measured. events_not_read are NOT included and not estimated.",
            "earned fees per asset: `events` were read, `events_not_read` were not. With events_not_read above 0 the figures are partial; with `events` 0 they are null, which means unknown, not zero.",
            "events_with_unplaced: measured events with an output that fits no group. Those amounts are in no sum; see the UNPLACED OUTPUT rows in `exceptions`.",
            "events_shared_tx: events whose reward transaction already counts for another event; not in the sums. invalid_not_read, seized_not_read: invalid and seized events whose transaction was not read.",
            "events_with_own_status: every event to which the Rosen API gives a status with a reason, such as Invalid or Seized, or one of the words " + ", ".join(shared.STOPPED) + ": the status word, the event, and the reason whole, in the API's own words, or null when it gives none. known_status false: a status this monitor does not know. Its events stand under \"status WORD\" in the counts and under events_other_status in earned_*.",
            "measured_events: the event ids behind earned_*, as ranges, first and last.",
            "trigger_checked / trigger_failed / trigger_not_checked: measured events whose reward transaction was checked and spends the event's own trigger box / was checked and does not (NOT THIS EVENT in `exceptions`; its figures are still in the earned sums) / was not checked. Each measured event is in one of the three. Not checked means the cached record does not hold what the check needs (the older Bitcoin cache; --node reads those again).",
            "fee_receivers: key addresses that got part of a bridge fee, per asset, and each set of them with its period. Seen, controller not proven.",
            "observations.erg_payouts: the user's whole ERG box less (amount less listed fees), for ERG paid out on Ergo. Only a shortfall is an exception. A surplus is observed; its cause is not proven.",
            "unit_proof: user_payouts_equal compares with the amount less the fees PAID (null for ERG); user_payouts_short with the amount less the fees LISTED.",
            "Fees and rewards in in_flight are quoted, not yet taken. Invalid and seized events, and those with any other status of its own, are counted on their own and never added in.",
            "fees_over_amount: events whose listed fees are larger than the amount, by state (" + count_text(over) + "). Not charged as listed, so kept out of the fee sums.",
            "events_named_by_reward_tx: the API gives these events no token; the asset is the one their Ergo transaction paid the bridge fee in, taken only when the fees or the payout in it match the event.",
            "DOLLAR VALUES: read `value_completed.usd_cents` (whole US cents) on a chain side, a route, an asset or `total.traffic`; fees: `bridge_fee_value_completed`, `network_fee_value_completed`; earned: `value` inside `earned_*`, its `rewards` and its `fees`.",
            "Every dollar value is " + VALUE_BASIS + ", never today's price. The day is the UTC day of " + TIMESTAMP_USED + " Show the words in `basis` with the value.",
            START_OF_DAY,
            "`prices.days_behind` above 0 (`table_behind` true): the price table ends before the newest event. Then show no dollar figure as current. `prices.feeds_ended`: assets whose prices stopped earlier, with the last day.",
            "Traffic value is a minimum: events_unpriced are left out. Show the priced and unpriced counts beside it.",
            "is_minimum: true stands in every value block with events_unpriced above 0. Show such a figure as \"at least\".",
            "`total.traffic.largest_events` (the ten largest completed transfers) and `total.traffic.usd_cents_by_price_source`: thin-market tokens are valued at the quoted price, not at what a sale of that size would have fetched.",
            f"Beside every value: events_exact (price of that day), events_carried (that day is missing from the table, price of an earlier day, at most {CARRY_DAYS} days back), events_unpriced (no price; left out of the sum and named in unpriced_events_by_asset). Events whose amount is zero are in none of the three. usd_cents null means nothing could be priced, not zero.",
            "In `value.rewards_*` an event that pays both RSN and eRSN counts once for each. eRSN has no price source and is not assumed equal to RSN: it is always unpriced.",
            "This is the value of traffic when it moved. The value held in custody now is a different figure: state/custody-by-chain.json.",
            "Rounding: each event to a millionth of a dollar, sums to cents at the end. " + ROUNDING_NOTE,
            "Wallet roles are inferred from guard-service eventOrder.ts at b1f5ab6. Who controls the wallets is not proven.",
        ],
        "sources": meta["sources"], "event_counts": res["counts"],
        "events_with_own_status": res["own_status"], "measured_events": shared.ranges(m["id"] for m in res["measured"]),
        "assets": {k: {x: A[k][x] for x in ("name", "home", "decimals", "home_decimals", "ergo_id", "in_release")}
                   | {"unit_proof": res["unit_proof"].get(k), "events_named_by_reward_tx": 0 if k == "unidentified" else res["named_by_reward"][k]} for k in sorted(A)},
        "chains": {c: {"deposits": side(c, res["chains"][c]["deposits"]), "withdrawals": side(c, res["chains"][c]["withdrawals"]),
                       "earned_on_deposits": res["chains"][c]["earned_on_deposits"],
                       "earned_on_withdrawals": res["chains"][c]["earned_on_withdrawals"]} for c in CHAINS},
        "routes": [{"asset": k, "name": A[k]["name"], "decimals": A[k]["decimals"], "from": f, "to": t, **plain(row), **values(row)}
                   for (k, f, t), row in sorted(res["routes"].items(), key=lambda x: (-x[1]["completed"]["count"], x[0]))],
        "total": {"traffic": side(None, res["traffic"]) | {"largest_events": largest_events(res, table), "usd_cents_by_price_source": by_price_source(res, table)}, "earned": res["total"]},
        "fee_receivers": res["fee_receivers"], "observations": {"erg_payouts": res["erg_payouts"]},
        "prices": price_source(table, meta.get("newest_event_day")), "exceptions": res["exceptions"],
    }


def print_earned(label, b, A, out):
    out(f"  {label}: {b['events_measured']} events measured, {b['events_not_read']} not read, "
        f"{b['events_without_reward_tx']} with no reward transaction, {b['events_invalid']} invalid"
        + (f" ({b['invalid_not_read']} of them not read)" if b["invalid_not_read"] else "") + f", {b['events_seized']} seized"
        + (f" ({b['seized_not_read']} of them not read)" if b["seized_not_read"] else "")
        + "".join(f", {x['events']} status {w}" + (f" ({x['not_read']} of them not read)" if x["not_read"] else "") for w, x in sorted(b["events_other_status"].items()))
        + (f", {b['events_shared_tx']} left out (reward transaction shared)" if b["events_shared_tx"] else ""))
    if b["events_measured"]:
        out(f"    own trigger box spent: checked on {b['trigger_checked']}, failed on {b['trigger_failed']}, not checked on {b['trigger_not_checked']}; "
            f"{b['events_with_unplaced']} events with unplaced outputs, not in these sums")
    for t, r in b["rewards"].items():
        if r["events"]:
            out(f"    {t:5} {r['events']:5} events   watchers {units(r['watchers'], 3):>18}   guards {units(r['guards'], 3):>18}")
    if b["share"]:
        s = b["share"]
        out(f"    watchers {s['watchers_percent']}% / guards {s['guards_percent']}%; watcher share per event "
            f"{s['watchers_percent_min']}% to {s['watchers_percent_max']}%")
    pats = ", ".join(f"{p} on {q['events']} ({q['first']} to {q['last']})"
                     for p, q in sorted(b["split_patterns"].items(), key=lambda x: -x[1]["events"]))
    if b["events_measured"]:
        out(f"    bridge fee, % to bridge-fee wallet/fee receivers/watchers: {pats or 'none paid'}")
    if b["value"]:
        for k, v in b["value"].items():
            if v["events_exact"] + v["events_carried"] + v["events_unpriced"]:
                out(f"    value {k.replace('_', ' ')}: {valued_text(v)}")
    for k, f in sorted(b["fees"].items(), key=lambda x: -x[1]["events"]):
        d = A[k]["decimals"]
        read = f"      {A[k]['name'][:26]:26} {f['events']:5} read, {f['events_not_read']} not read"
        if not f["events"]:
            out(read + "  fees received unknown")
            continue
        out(read + f"  charged {units(f['bridge_fee_charged'], d)} bridge + "
            f"{units(f['network_fee_charged'], d)} network; paid: wallet {units(f['bridge_fee_wallet'], d)}, receivers "
            f"{units(f['fee_receivers'], d)}, watchers {units(f['watchers'], d)}, network-fee wallet {units(f['network_fee_wallet'], d)}")


def print_own(rows, out):
    """The events with a status of its own, by status, each with the API's reason, whole."""
    out(f"\n=== events with a status of its own in the Rosen API: {len(rows)}. They are in no completed figure, in none in flight and in no earned sum")
    for word in sorted({x["status"] for x in rows}):
        of = [x for x in rows if x["status"] == word]
        out(f"  {word}: {len(of)}" + ("" if of[0]["known_status"] else ". THIS MONITOR DOES NOT KNOW THIS STATUS: look at what it means"))
        for x in of:
            out(f"    event {x['id']} {x['event'][:12]}… {x['date']} {x['from']} -> {x['to']} {units(x['amount'], x['decimals'])} {x['asset']}: {x['text']}")


def print_report(res, meta, table, out=print):
    A = res["assets"]
    ev = meta["sources"]["events"]
    out(f"Traffic and fees charged: {ev['source']}, read {ev['read_from']} to {ev['read_to']}, {ev['events']} events {res['counts']}")
    rw = meta["sources"]["rewards"]
    out(f"Rewards and fees received: Ergo reward transactions, {rw['transactions_cached']} read"
        + "".join(f", {n} from the {s}" for s, n in rw.get("by_source", {}).items()))
    for x in rw.get("node_reads", ()):
        out(f"  node read started {x['read_from']}: Ergo node {x['version']}, {x['network']}, indexed height {x['indexed_height']}, full height {x['full_height']}")
    out(f"Dollar values: every one is {VALUE_BASIS}, from reference/prices-daily.json"
        + ("" if table else " (NOT LOADED: nothing is priced)") + f". Day = UTC day of {TIMESTAMP_USED} {START_OF_DAY}")
    if table:
        out("  " + freshness_text(freshness(table, meta.get("newest_event_day"))))
    out(f"  Beside each value: events priced exactly, carried (that day is missing, last earlier price, at most {CARRY_DAYS} days back), unpriced (left out, not zero).")
    out("Deposits = fromChain is this chain. Withdrawals = toChain is this chain. Each event is both, so do not add chains together.")
    for c in CHAINS:
        out(f"\n=== {c}")
        for name in ("deposits", "withdrawals"):
            rows = res["chains"][c][name]
            v = merged(rows.values(), "amount")
            out(f"  {name}: {count_text(counted_states(rows.values()))}; completed value {VALUE_BASIS} {valued_text(v)}")
            for k, r in sorted(rows.items(), key=lambda x: (A[x[0]]["home"] != c, -x[1]["completed"]["count"], x[0])):
                extra = "".join(f"; {s.replace('_', ' ')} {r[s]['count']}: {units(r[s]['amount'], A[k]['decimals'])}" for s in states_in([r])[1:] if r[s]["count"])
                v = merged([r], "amount")
                out(f"    {'*' if A[k]['home'] == c else ' '} {A[k]['name'][:34]:34} {r['completed']['count']:5}  {units(r['completed']['amount'], A[k]['decimals']):>30}"
                    f"  {usd_text(v):>23} ({counted(v)})  {r['first']} to {r['last']}{extra}")
        print_earned("earned on deposits", res["chains"][c]["earned_on_deposits"], A, out)
        print_earned("earned on withdrawals", res["chains"][c]["earned_on_withdrawals"], A, out)
    out("\n* = this is the asset's home chain, so its native custody moves\n\n=== asset by route (completed)")
    for (k, f, t), r in sorted(res["routes"].items(), key=lambda x: (A[x[0][0]]["name"], -x[1]["completed"]["count"])):
        c = r["completed"]
        if c["count"]:
            v = merged([r], "amount")
            out(f"  {A[k]['name'][:34]:34} {f:>13} -> {t:13} {c['count']:5}  {units(c['amount'], A[k]['decimals']):>30}  {usd_text(v):>23} ({counted(v)})")
    out("\n=== fees charged per asset, completed events (Rosen event list)")
    for k, row in sorted(res["traffic"].items(), key=lambda x: -x[1]["completed"]["count"]):
        d, r = A[k]["decimals"], row["completed"]
        b, n = merged([row], "bridge_fee"), merged([row], "network_fee")
        out(f"  {A[k]['name'][:34]:34} {r['count']:5}  bridge {units(r['bridge_fee'], d):>26} {usd_text(b):>20} ({counted(b)})"
            f"  network {units(r['network_fee'], d):>24} {usd_text(n):>20} ({counted(n)})")
    out("\n=== all events")
    out(f"  traffic, each event once: {count_text(counted_states(res['traffic'].values()))}; "
        f"completed value {VALUE_BASIS} {valued_text(merged(res['traffic'].values(), 'amount'))}")
    for what, field in (("bridge fees", "bridge_fee"), ("network fees", "network_fee")):
        out(f"  {what} listed, completed events, {VALUE_BASIS}: {valued_text(merged(res['traffic'].values(), field))}")
    top = largest_events(res, table, 5)
    if top:
        out("  largest completed transfers by value (thin-market tokens: at the quoted price, not what a sale of that size would have fetched):")
    for x in top:
        out(f"    event {x['id']} {x['date']} {x['amount']} {x['asset']}: {usd(x['usd_cents'])}, {x['share_percent']}% of the total; price: {x['price_source']}")
    print_earned("earned", res["total"], A, out)
    print_own(res["own_status"], out)
    out(f"\n=== fee receivers per asset, measured events ({RECEIVER_STATUS})")
    for k, r in sorted(res["fee_receivers"].items()):
        for title, rows in (("receiver", r["receivers"]), ("together", r["sets"])):
            for label, x in rows.items():
                out(f"  {A[k]['name'][:12]:12} {title} {label}: {x['events']} events, {x['first_event']} to {x['last_event']} "
                    f"({x['first']} to {x['last']}), {units(x['amount'], A[k]['decimals'])}")
    p = res["erg_payouts"]
    out(f"\n=== ERG paid out on Ergo: {p['compared']} payouts compared, {p['short']} short, {p['not_compared']} not compared")
    out("  the user's whole box less (amount less listed fees); observed, cause of a surplus not proven")
    for x in p["box_less_due"]:
        out(f"  {x['events']:5} events  {'+' if x['nanoerg'] >= 0 else ''}{units(x['nanoerg'], 9)} ERG")
    out(f"\n=== exceptions: {len(res['exceptions'])}")
    for x in res["exceptions"]:
        fig = "".join(f" {k}={units(x[k], 3 if k in ('watchers', 'guards') else x['decimals'])}" for k in
                      ("amount", "watchers", "guards", "bridge_fee_charged", "bridge_fee_paid", "network_fee_charged", "network_fee_paid", "user_due", "user_paid", "shortfall") if k in x)
        fig += "".join(f" {units(t['amount'], t['decimals'])} {t['name'] or 'unnamed'} ({t['token'][:8]}…)" for t in x.get("tokens", ()))
        if "nanoerg" in x:
            fig += " ERG value not read" if x["nanoerg"] is None else f" {units(x['nanoerg'], 9)} ERG"
        out(f"  {x['kind']}: event {x['id']} {x['event'][:12]}… {x['date']} {x['from']} -> {x['to']} {x['asset']}: {x['detail']}{fig}")


def shown(path):
    """The path as printed: relative to the repo when it is inside it, so that a committed report names no local folder."""
    rel = os.path.relpath(path, ROOT)
    return path if rel.split(os.sep)[0] == os.pardir else rel


def main(argv=None):
    ap = argparse.ArgumentParser(description="Bridge traffic, fees charged and who earned them, by chain.")
    ap.add_argument("--fetch", type=int, default=0, metavar="N", help="read reward transactions first, at most N requests")
    ap.add_argument("--node", metavar="URL", help="with --fetch: read from this machine's indexed Ergo node, e.g. http://127.0.0.1:9053, not from the explorer")
    ap.add_argument("--backfill", action="store_true", help="with --fetch: go on to every event, newest first")
    ap.add_argument("--recent-days", type=int, default=30)
    ap.add_argument("--sample", type=int, default=60, help="older events per source chain in the sample")
    ap.add_argument("--plan", action="store_true", help="only print how many transactions are left to read")
    ap.add_argument("--check", action="store_true", help="compare with the Bitcoin reference file; a missing file counts as a difference")
    ap.add_argument("--ada-ledger", metavar="FILE", help="with --check: compare with this separate count of the ADA fees too (CSV, one row per event); it is not part of this repository")
    ap.add_argument("--events-csv", metavar="FILE", help="write the figures of every measured event (no addresses)")
    ap.add_argument("--all-events-csv", metavar="FILE", help="write amount, listed fees, price used and value of every event in the list")
    ap.add_argument("--refresh-events", action="store_true", help="read the whole Rosen event list again first (about two minutes)")
    ap.add_argument("--allow-fewer", action="store_true", help="write the output although fewer events are measured than in the existing file")
    ap.add_argument("--allow-table-behind", action="store_true", help=f"write although the price table ends more than {CARRY_DAYS} days before the newest event")
    ap.add_argument("--out", default=OUT)
    a = ap.parse_args(argv)
    if a.ada_ledger and not a.check:
        ap.error("--ada-ledger needs --check")
    if a.node:
        try:
            a.node = node_address(a.node)
        except ValueError as e:
            ap.error(str(e))
        if not a.fetch and not a.plan:
            ap.error("--node needs --fetch N")
    try:
        events, ev_source = load_events(a.refresh_events)
    except (SourceError, BadReply) as e:
        print(f"events not read: {e}. Nothing written.")
        return 1
    ctx = load_context()

    def cached():
        return {r["id"]: r for r in read_jsonl(REWARDS)[0]}
    have = cached()
    if a.fetch or a.plan:
        now = max(e["timestamp"] for e in events)
        # the node reads again what cannot be checked against the event's trigger
        usable = {t for t, r in have.items() if traceable(r)} if a.node else have
        todo = reading_plan(events, usable, now, a.recent_days, a.sample, a.backfill)
        print(f"{len(todo)} reward transactions in the plan and not cached")
        if a.plan:
            return 0
        try:
            got = fetch_rewards(todo, a.fetch, log=lambda s: print(s, flush=True), node=a.node)
        except (SourceError, BadReply) as e:
            print(f"node not used: {e}. Nothing written.")
            return 1
        print(f"{'node' if a.node else 'explorer'} requests {got['requests']}, read {got['read']}, failed {len(got['failed'])}, stopped by: {got['stopped'] or 'end of plan'}")
        have = cached()
    read, wanted = read_so_far(events, have)
    # after the reading: what was read is kept whatever is wrong with the prices
    try:
        table = load_price_table()
    except BadReply as e:
        print(f"prices not read: {e}. Nothing written.")
        return 1
    newest = day(max(e["timestamp"] for e in events))
    fresh = freshness(table, newest)
    if (fresh["days_behind"] or 0) > CARRY_DAYS and not a.allow_table_behind:
        print(f"{freshness_text(fresh)}. Nothing written. --allow-table-behind writes anyway, marked as behind. Reward transactions read: {read} of {wanted}.")
        return 1
    try:
        res = build(events, {k: expand(v) for k, v in have.items()}, ctx, table)
    except BadReply as e:
        print(f"NOT READ: {e}. Nothing written.")
        return 1
    by_source = collections.Counter(r.get("source", "explorer") for r in have.values())
    reads = sorted(r["read_at"] for r in have.values() if "read_at" in r)
    node_reads = read_jsonl(os.path.join(os.path.dirname(REWARDS), NODE_READS))[0]
    meta = {"generated_at": iso(clock()), "newest_event_day": newest,
            "sources": {"events": ev_source,
                        "rewards": {"source": API + "/transactions/{spendTxId}" + (" and an indexed Ergo node, /blockchain/transaction/byId/{spendTxId}" if by_source["node"] else ""),
                                    "transactions_cached": len(have), "by_source": dict(sorted(by_source.items())),
                                    "node_reads": [{k: v for k, v in x.items() if k != "version"} for x in node_reads],
                                    "read_from": reads[0] if reads else None, "read_to": reads[-1] if reads else None,
                                    "without_read_time": sum("read_at" not in r for r in have.values()),
                                    "note": "records without a read time come from an earlier read of the explorer, on 2026-12-24"}}}
    # the report on screen says the version of the node, the file does not
    print_report(res, meta | {"sources": meta["sources"] | {"rewards": meta["sources"]["rewards"] | {"node_reads": node_reads}}}, table)
    print()
    bad = run_checks(res, a.ada_ledger) if a.check else 0
    print(f"reward transactions read: {read} of {wanted}")
    try:
        old, damaged = file_before(a.out), None
    except ValueError as e:
        old, damaged = None, str(e)
    out_of_it, not_known = fewer(old, res, events) if old else ({}, [])
    if out_of_it:
        print(f"{len(out_of_it)} event{'s' * (len(out_of_it) > 1)} of the existing file no longer measured, by the event list itself: " + "; ".join(f"event {i}: {why}" for i, why in out_of_it.items()))
    if not_known and not a.allow_fewer:
        print(f"REFUSED: {res['total']['events_measured']} events measured, the existing file has {old['total']['earned']['events_measured']}. "
              f"Not accounted for: {'; '.join(not_known[:5])}{f'; and {len(not_known) - 5} more' if len(not_known) > 5 else ''}. --allow-fewer writes anyway.")
        bad += 1
    if damaged and not a.allow_fewer:
        print(f"REFUSED: the existing file cannot be used, {damaged}. --allow-fewer writes anyway.")
        bad += 1
    if bad:
        print(f"nothing written, {shown(a.out)} is as it was")
        if damaged and not a.allow_fewer:
            print(f"NOT READ: the existing traffic file {shown(a.out)} cannot be used, {damaged}. To replace it: {REPLACE}. "
                  f"Reward transactions read: {read} of {wanted}")
        elif not_known and not a.allow_fewer and read == wanted:
            # short: checks.run cuts this line, and the command must be in it
            print(f"NOT READ, missing now: {not_known[0]}{f'; and {len(not_known) - 1} more' if len(not_known) > 1 else ''}. To accept: {REPLACE}")
        elif not_known and read < wanted:
            print(f"NOT READ IN FULL: reward transactions read: {read} of {wanted}; {shown(a.out)} is not replaced until all are read. "
                  "Every run of checks.run reads some more, newest first")
        return 1
    os.makedirs(os.path.dirname(os.path.abspath(a.out)), exist_ok=True)  # a copy of the code alone has no state folder
    tmp = a.out + ".tmp"
    with open(tmp, "w") as f:
        json.dump(to_json(res, meta, table), f, indent=1)
    os.replace(tmp, a.out)
    print(f"written {shown(a.out)}")
    for path, rows in ((a.events_csv, res["measured"]), (a.all_events_csv, res["valued"])):
        if path:
            with open(path, "w", newline="") as f:
                w = csv.DictWriter(f, fieldnames=list(rows[0]) if rows else [])
                w.writeheader()
                w.writerows(rows)
            print(f"written {shown(path)}")
    return 0


def run_checks(res, ada_ledger=None):
    """Print the comparisons; returns the number of differences. A missing reference file counts as one. ada_ledger: the file for `check_ada`, or None."""
    bad = 0
    try:
        for what, ours, ref in check_bitcoin(res):
            bad += ours != ref
            print(f"  bitcoin {'ok  ' if ours == ref else 'DIFF'} {what}: {ours} / reference {ref}")
    except FileNotFoundError:
        bad += 1
        print("  bitcoin: reference file missing, NOT COMPARED")
    if ada_ledger is None:
        return bad
    try:
        n, total, diffs = check_ada(res, ada_ledger)
        bad += len(diffs)
        print(f"  ada: {n} of {total} reference events measured here, {len(diffs)} differences {diffs[:20]}")
    except FileNotFoundError:
        bad += 1
        print("  ada: reference file missing, NOT COMPARED")
    return bad


def file_before(path):
    """The existing output, or None when there is none. ValueError when it is there and cannot be used."""
    try:
        with open(path) as f:
            doc = json.load(f)
        good = type(doc["total"]["earned"]["events_measured"]) is int
    except FileNotFoundError:
        return None
    except (OSError, ValueError, RecursionError) as e:
        raise ValueError(f"it cannot be read, {type(e).__name__}") from None
    except (KeyError, TypeError, IndexError):
        good = False
    if not good:
        raise ValueError("it does not say how many events it measured")
    return doc


def taken_out(e):
    """Why the event list itself takes this event out of the measured ones, or None if it does not."""
    state = event_state(e)
    if stopped(state):
        return shared.status_text(e)
    return "the Rosen API shows it as not completed, without a reward transaction" if state == "in_flight" and not e.get("spendTxId") else None


def fewer(old, res, events):
    """What the existing file measured and this run did not: ({event id: why the event list takes it out}, [what is not accounted for])."""
    by_id, measured = {e["id"]: e for e in events}, {m["id"] for m in res["measured"]}
    before, spans = old["total"]["earned"]["events_measured"], old.get("measured_events")
    if spans is not None:
        try:
            ids = [i for a, z in spans for i in range(a, z + 1)] if sum(z - a + 1 for a, z in spans) == before else None
        except (TypeError, ValueError):
            ids = None
        if ids is None:
            return {}, ["the list of measured events in the existing file does not fit its count"]
        out, unknown = {}, []
        for i in ids:
            if i in measured:
                continue
            why = taken_out(by_id[i]) if i in by_id else None
            if why:
                out[i] = why
            else:
                unknown.append(f"event {i}, " + ("not in the event list" if i not in by_id else "its reward transaction is not read or counts for another event"
                                                 if by_id[i].get("spendTxId") else "completed, and the event list names no reward transaction"))
        return out, unknown
    # A file without the ids. It counts the events of each route by status, so the ones stopped since then can be named, if nothing is unread
    lost, unread = before - len(measured), res["total"]["events_not_read"]
    if unread and old["total"]["earned"].get("events_not_read") == 0:      # even if none is lost by the count: new events can hide old ones
        return {}, [f"{unread} reward transaction{'s are' if unread > 1 else ' is'} not read, and the existing file, which had all, does not name its events"]
    if lost <= 0:
        return {}, []
    if unread or old["total"]["earned"].get("events_not_read") != 0:
        return {}, [f"{lost} events; the existing file does not name its events, and reward transactions not read now: {unread}"]
    then = {(r["asset"], r["from"], r["to"]): sum(r[s]["count"] for s in r if s in STATES and stopped(s)) for r in old.get("routes", ())}
    rows, tx, out = collections.defaultdict(list), {e["id"]: e.get("spendTxId") for e in events}, {}
    for x in res["own_status"]:
        rows[x["asset_key"], x["from"], x["to"]].append(x["id"])
    for route, ids in rows.items():
        if not then.get(route):     # none was stopped on this route then, so all of these were stopped since. Else it is not known which
            out.update({i: taken_out(by_id[i]) for i in ids if tx[i]})
    out = dict(sorted(out.items()))
    return (out, []) if lost <= len(out) else (out, [f"{lost - len(out)} of {lost} events, which the existing file does not name"])


if __name__ == "__main__":
    sys.exit(main())
