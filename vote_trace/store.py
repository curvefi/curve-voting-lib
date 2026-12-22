"""
Votes kept on disk, so that a vote is traced once and read from its file afterwards.

    ~/.cache/curve-voting-lib/votes/ownership-1541.json        VOTE_TRACE_HOME names another directory

A vote that was executed does not change: its file is read as it is, with no node. A vote that was not is read
from its file too, and how it stands (the votes for and against, open or not) is asked of the chain again where
there is a node; once it was executed, or when `fresh` is asked, it is traced again. A vote with no file is
traced, which takes about a minute, and its file written.

`latest` is what `vote-trace` shows when no vote is named: the last votes of a DAO, a traced one as its document
and another as its head alone (`"stub": true`): its number, how it stands and its description, which cost one
call and one log of a node each and are kept as well.

    from vote_trace import store
    document = store.load("ownership", 1541, rpc)
"""

from __future__ import annotations

import json
import os
import re
from concurrent.futures import ThreadPoolExecutor
from typing import Callable, Optional

from eth_abi import decode, encode
from eth_utils import keccak

from vote_trace import names
VOTE = ["bool", "bool", "uint64", "uint64", "uint64", "uint64", "uint256", "uint256", "uint256", "bytes"]


def _dao(name: str):
    """The addresses of a DAO, from the library that builds votes: asked only where the chain is."""
    from voting.config import OWNERSHIP, PARAMETER

    return {"ownership": OWNERSHIP, "parameter": PARAMETER}[name]


def home() -> str:
    return os.getenv("VOTE_TRACE_HOME") or os.path.join(names.CACHE, "votes")


def path(dao: str, vote_id: int) -> str:
    return os.path.join(home(), f"{dao}-{vote_id}.json")


def _read(file: str) -> Optional[dict]:
    try:
        return json.load(open(file))
    except (OSError, ValueError):
        return None


def _write(file: str, value: dict):
    os.makedirs(os.path.dirname(file), exist_ok=True)
    json.dump(value, open(file + ".part", "w"))
    os.replace(file + ".part", file)  # a reader never meets half a file


def _call(rpc: str, to: str, signature: str, args: list, returns: list):
    from vote_trace.read import _rpc

    types = signature[signature.index("(") + 1 : -1]
    data = keccak(text=signature)[:4] + encode([t for t in types.split(",") if t], args)
    return decode(returns, bytes.fromhex(_rpc(rpc, "eth_call", {"to": to, "data": "0x" + data.hex()}, "latest")[2:]))


def standing(dao: str, vote_id: int, rpc: str) -> dict:
    """How a vote stands on the chain now: the `state` of a document, read with one call."""
    info = _call(rpc, _dao(dao).voting, "getVote(uint256)", [vote_id], VOTE)
    return {
        "open": info[0], "executed": info[1], "start": info[2], "snapshot": info[3],
        "support_required": str(info[4]), "min_accept_quorum": str(info[5]),
        "yea": str(info[6]), "nay": str(info[7]), "voting_power": str(info[8]),
    }  # fmt: skip


def count(dao: str, rpc: str) -> int:
    return _call(rpc, _dao(dao).voting, "votesLength()", [], ["uint256"])[0]


def cached(dao: str = "") -> list[tuple[str, int]]:
    """The votes that have a file, the latest first."""
    found = []
    for name in os.listdir(home()) if os.path.isdir(home()) else []:
        vote = re.fullmatch(r"(ownership|parameter)-(\d+)\.json", name)
        if vote and dao in ("", vote[1]):
            found.append((vote[1], int(vote[2])))
    return sorted(found, key=lambda v: (-v[1], v[0]))


def load(
    dao: str, vote_id: int, rpc: Optional[str] = None, rpcs: Optional[dict[int, str]] = None, fresh: bool = False,
    tell: Optional[Callable[[str], None]] = None,
) -> dict:  # fmt: skip
    """The document of a vote: from its file where that still tells the truth, traced and written otherwise."""
    file = path(dao, vote_id)
    document = None if fresh else _read(file)
    if document and document.get("schema") != 2:
        document = None
    if document and not (document.get("state") or {}).get("executed") and rpc:
        now = standing(dao, vote_id, rpc)
        if now["executed"]:
            document = None  # executed since: what it did is traced on the block of its execution
        elif any(document["state"].get(key) != value for key, value in now.items()):
            document["state"].update(now)
            _write(file, document)
    if document:
        return document
    assert rpc, f"{dao} {vote_id} was not traced yet: give --rpc or set RPC_URL, a node of Ethereum (with archive state for an executed vote)"
    from vote_trace.read import from_vote

    if tell:
        tell(f"tracing {dao} {vote_id}: up to a few minutes for a vote of many chains, kept in {file} afterwards")
    document = from_vote(_dao(dao), vote_id, rpc, rpcs).trace()
    _write(file, document)
    return document


def stub(dao: str, vote_id: int, rpc: str) -> dict:
    """What is told of a vote that was not traced: how it stands and its description. Marked `"stub": true`."""
    from vote_trace.read import creation

    state = standing(dao, vote_id, rpc)
    file = os.path.join(home(), "heads", f"{dao}-{vote_id}.json")
    head = _read(file)
    if not head:
        created, metadata, description = creation(_dao(dao), vote_id, state["snapshot"], rpc)
        head = {"created": created, "metadata": metadata, "description": description}
        if created and not description.startswith("ipfs:"):  # one that could not be read is asked for again
            _write(file, head)
    return {
        "schema": 2, "stub": True, "vote_id": vote_id, "state": state, "actions": [],
        "dao": {"name": dao, "agent": _dao(dao).agent, "voting": _dao(dao).voting},
        "description": head["description"], "created": head["created"], "executed": None,
    }  # fmt: skip


def latest(dao: str = "ownership", rpc: Optional[str] = None, last: int = 20) -> list[dict]:
    """The last votes of a DAO, the latest first: a document where the vote has a file, a stub where it has
    none. With no node, the votes that have a file."""
    if not rpc:
        return [d for d in (_read(path(*vote)) for vote in cached(dao)[:last]) if d and d.get("schema") == 2]
    total = count(dao, rpc)

    def one(vote_id: int) -> dict:
        try:
            if os.path.exists(path(dao, vote_id)):
                held = _read(path(dao, vote_id)) or {}
                if held.get("schema") == 2 and (held.get("state") or {}).get("executed"):
                    return held
                now = standing(dao, vote_id, rpc)
                if held.get("schema") == 2 and not now["executed"]:
                    held["state"].update(now)
                    return held
            return stub(dao, vote_id, rpc)
        except Exception as error:  # a node that fails on one vote does not take the list with it
            return {
                "schema": 2, "stub": True, "vote_id": vote_id, "state": None, "actions": [], "created": None,
                "executed": None, "dao": {"name": dao, "agent": _dao(dao).agent, "voting": _dao(dao).voting},
                "description": f"could not be read: {type(error).__name__}",
            }  # fmt: skip

    with ThreadPoolExecutor(8) as pool:
        return list(pool.map(one, range(total - 1, max(total - 1 - last, -1), -1)))


def select(words: list[str], dao: str = "ownership") -> list:
    """What the words of a command name: `1541`, `parameter:12`, `1540..1546` are votes, as (dao, number); a
    key of a document (`vote_trace.share`) is ("key", the key); a directory is its documents; anything else is a
    file, as it stands."""
    from vote_trace import share

    chosen: list = []
    for word in words:
        if share.is_key(word) and not os.path.exists(word):
            chosen.append(("key", word))
            continue
        vote = re.fullmatch(r"(?:(ownership|parameter):)?(\d+)(?:\.\.(\d+))?", word)
        if vote:
            first, end = int(vote[2]), int(vote[3] or vote[2])
            chosen += [(vote[1] or dao, n) for n in (range(first, end + 1) if end >= first else range(first, end - 1, -1))]
        elif os.path.isdir(word):
            files = [os.path.join(word, name) for name in os.listdir(word) if name.endswith(".json")]
            chosen += sorted(files, key=os.path.getmtime, reverse=True)  # the draft made last comes first
        else:
            chosen.append(word)
    return chosen
