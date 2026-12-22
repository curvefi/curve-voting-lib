"""The document of a vote: what a vote does, as data. Its format, and what reads it; no node and no `boa`.

A trace is one JSON document: the calls of a vote on Ethereum, and for every broadcast the calls that the agent of
the destination chain makes, each with its tree of inner calls, decoded. Interfaces render it as they like;
`vote_trace.viewer.preview` is the page of the library itself and `vote_trace.viewer.text` the same rows for a terminal.

A call is written as the `callTracer` of a node writes it (`type`, `from`, `to`, `input`, `output`, `gas`, `gasUsed`,
`value`, `error`, `calls`, `logs`), so the answer of `debug_traceCall` is a call of this document as it is, and a tool
that reads such traces reads these. What the library adds stands in keys of its own: `decoded` (function, arguments,
returned values), `storage` (the slots the call writes, with the value before and after), `carries` (the call that
calldata hands on to another contract), and `decoded` of every log.

Here: the script of a vote (`evm_script`, `parse_script`, `new_vote_calldata`), the `Decoder` of calldata, the
shaping of a frame, and `verify`, which derives the rows of a document again from the calldata that would be signed.
Who makes a document: `vote_trace.record` (a vote being built) and `vote_trace.read` (a vote that is on chain).
"""
from __future__ import annotations

import json
import os
from typing import TYPE_CHECKING, Optional

import requests
from eth_abi import decode, encode
from eth_utils import keccak, to_checksum_address

from vote_trace import names
if TYPE_CHECKING:
    from voting.config import DAOParameters

SCHEMA = 2
FACTS = 3  # the schema of the facts of a vote: what is passed on, and read into a document by whoever opens it
ETHEREUM = 1
# Name and explorer of a chain, for whoever renders a trace.
CHAINS = {
    1: ("Ethereum", "https://etherscan.io"),
    10: ("Optimism", "https://optimistic.etherscan.io"),
    50: ("XDC", "https://xdcscan.com"),
    56: ("BSC", "https://bscscan.com"),
    100: ("Gnosis", "https://gnosisscan.io"),
    130: ("Unichain", "https://uniscan.xyz"),
    137: ("Polygon", "https://polygonscan.com"),
    143: ("Monad", "https://monadscan.com"),
    146: ("Sonic", "https://sonicscan.org"),
    196: ("X Layer", "https://www.oklink.com/x-layer/evm"),
    239: ("TAC", "https://explorer.tac.build"),
    252: ("Fraxtal", "https://fraxscan.com"),
    988: ("Stable", "https://stablescan.xyz"),
    999: ("HyperEVM", "https://hyperevmscan.io"),
    2222: ("Kava", "https://kavascan.com"),
    4663: ("Robinhood", "https://robinhoodchain.blockscout.com"),
    5000: ("Mantle", "https://mantlescan.xyz"),
    5042: ("Arc", "https://explorer.arc.io"),
    8453: ("Base", "https://basescan.org"),
    9745: ("Plasma", "https://plasmascan.to"),
    42161: ("Arbitrum", "https://arbiscan.io"),
    42220: ("Celo", "https://celoscan.io"),
    42793: ("Etherlink", "https://explorer.etherlink.com"),
    43114: ("Avalanche", "https://snowscan.xyz"),
    57073: ("Ink", "https://explorer.inkonchain.com"),
    98866: ("Plume", "https://explorer.plume.org"),
    167000: ("Taiko", "https://taikoscan.io"),
    1313161554: ("Aurora", "https://explorer.aurora.dev"),
}
PRECOMPILES = {
    1: "ecrecover", 2: "sha256", 3: "ripemd160", 4: "identity", 5: "modexp",
    6: "bn256Add", 7: "bn256Mul", 8: "bn256Pairing", 9: "blake2f", 10: "kzgPointEvaluation",
}
MESSAGES = "(address,bytes)[]"  # what every broadcaster takes: the calls of the agent on the other chain
CACHE = os.path.expanduser("~/.cache/curve-voting-lib")
SIGNATURES = "https://api.openchain.xyz/signature-database/v1/lookup"
MAX_DATA = 40_000  # bytes of calldata kept for one call
MAX_OUTPUT = 4_096  # bytes of returned data kept for one call


# ---- the script of an Aragon vote


def evm_script(agent: str, actions) -> bytes:
    """The script of a vote: every action is `execute(target, value, calldata)` of the agent.
    An action is (target, calldata) or (target, calldata, value)."""
    script = bytes.fromhex("00000001")
    for target, calldata, *value in actions:
        execute = _selector("execute(address,uint256,bytes)") + encode(
            ["address", "uint256", "bytes"], [target, value[0] if value else 0, bytes(calldata)]
        )
        script += bytes.fromhex(agent[2:]) + len(execute).to_bytes(4, "big") + execute
    return script


def parse_script(script: bytes) -> list[tuple[str, bytes]]:
    """The calls of a script, as (contract, calldata): the contract is the agent for the votes of this library."""
    script = bytes(script)
    assert script[:4] == bytes.fromhex("00000001"), "not a script of calls"
    calls, at = [], 4
    while at < len(script):
        length = int.from_bytes(script[at + 20 : at + 24], "big")
        calls.append((to_checksum_address(script[at : at + 20]), script[at + 24 : at + 24 + length]))
        at += 24 + length
    return calls


def parse_actions(dao: DAOParameters, script: bytes) -> list[tuple[str, bytes, int]]:
    """The actions of a vote, as (target, calldata, value): what the agent is told to execute."""
    actions = []
    for contract, calldata in parse_script(script):
        if contract.lower() == dao.agent.lower() and calldata[:4] == _selector("execute(address,uint256,bytes)"):
            target, value, data = decode(["address", "uint256", "bytes"], calldata[4:])
            actions.append((to_checksum_address(target), data, value))
        else:  # a script may call another contract directly
            actions.append((contract, calldata, 0))
    return actions


def new_vote_calldata(script: bytes, metadata: str = "") -> bytes:
    """Calldata of `newVote` on the voting contract: sent by a holder of enough veCRV, it creates the vote."""
    return _selector("newVote(bytes,string,bool,bool)") + encode(
        ["bytes", "string", "bool", "bool"], [bytes(script), metadata, False, False]
    )


def _selector(signature: str) -> bytes:
    return keccak(text=signature)[:4]


# ---- decoding


def _types(inputs) -> list[str]:
    return [
        "(" + ",".join(_types(i["components"])) + ")" + i["type"][5:] if i["type"].startswith("tuple") else i["type"]
        for i in inputs
    ]


def _split(types: str) -> list[str]:
    out, depth, current = [], 0, ""
    for char in types:
        if char == "," and depth == 0:
            out.append(current)
            current = ""
        else:
            depth += (char == "(") - (char == ")")
            current += char
    return out + [current] if current else out


def _plain(value, kind: str = ""):
    """A decoded value as JSON: integers as decimal strings, bytes as hex, addresses with a checksum."""
    if isinstance(value, (bytes, bytearray)):
        return "0x" + bytes(value).hex()
    if isinstance(value, bool):
        return value
    if isinstance(value, int):
        return str(value)
    if isinstance(value, (list, tuple)):
        inner = _split(kind[1 : kind.rindex(")")]) if kind.startswith("(") and not kind.endswith("]") else None
        item = kind[: kind.rindex("[")] if kind.endswith("]") else ""
        return [_plain(v, inner[i] if inner else item) for i, v in enumerate(value)]
    if kind == "address" and isinstance(value, str):
        return to_checksum_address(value)
    return value


def lookup_signatures(selectors) -> dict[str, str]:
    """Signatures of selectors from the public signature database, cached on disk. Only selectors are sent."""
    path = os.path.join(CACHE, "selectors.json")
    cache = {}
    if os.path.exists(path):
        try:
            cache = json.load(open(path))
        except (OSError, ValueError):
            cache = {}
    todo = sorted(s for s in set(selectors) if s not in cache)
    for at in range(0, len(todo), 40):
        part = todo[at : at + 40]
        try:
            response = requests.get(
                SIGNATURES, params={"filter": "true", "function": ",".join("0x" + s for s in part)}, timeout=20
            )
            found = response.json()["result"]["function"]
        except Exception:  # no network, no names: the trace keeps the selectors
            break
        for selector in part:
            names = found.get("0x" + selector) or []
            cache[selector] = names[0]["name"] if names else ""
    if todo:
        try:
            os.makedirs(CACHE, exist_ok=True)
            json.dump(cache, open(path, "w"))
        except OSError:
            pass
    return {s: cache[s] for s in selectors if cache.get(s)}


def fetch_contract(chain_id: int, address: str) -> dict:
    """What Sourcify knows of a verified contract (`vote_trace.names.sourcify`), cached on disk."""
    return names.sourcify(chain_id, address)


def fetch_abi(chain_id: int, address: str) -> list:
    """ABI of a verified contract from Sourcify, of its implementation too if it is a proxy; empty if not there."""
    found = fetch_contract(chain_id, address)
    return found["abi"] + [e for i in found["implementations"] for e in fetch_contract(chain_id, i["address"])["abi"]]


class Decoder:
    """Calldata into a function name and arguments: by the ABIs given, then by the signature database. Logs by the
    events of the same ABIs; the slots a call writes by the storage layouts of the verified sources."""

    def __init__(self, abis: dict, signatures: Optional[dict] = None, events: Optional[dict] = None, contracts: Optional[dict] = None):
        self.abis, self.signatures = abis, signatures or {}
        self.events = events or {}  # topic -> the ABI entries of the events with it
        self.contracts = contracts or {}  # (chain id, address) -> what Sourcify knows of the contract

    def decode(self, data: bytes):
        """(name, signature, [{"name", "type", "value"}] or None) of calldata; None if the selector is unknown."""
        selector, body = data[:4].hex(), data[4:]
        entry = self.abis.get(selector)
        if entry:
            types, names, name = _types(entry["inputs"]), [i.get("name", "") for i in entry["inputs"]], entry["name"]
        elif self.signatures.get(selector):
            signature = self.signatures[selector]
            name, types = signature[: signature.index("(")], _split(signature[signature.index("(") + 1 : -1])
            names = [""] * len(types)
        else:
            return None
        signature = f"{name}({','.join(types)})"
        try:
            values = decode(types, body) if types else ()
        except Exception:
            return name, signature, None
        return name, signature, [{"name": n, "type": t, "value": _plain(v, t)} for n, t, v in zip(names, types, values)]

    def returns(self, data: bytes, output: bytes):
        """[{"name", "type", "value"}] of what a call returned, where an ABI tells its types; None otherwise."""
        outputs = (self.abis.get(data[:4].hex()) or {}).get("outputs")
        if not outputs or not output:
            return None
        types = _types(outputs)
        try:
            values = decode(types, output)
        except Exception:
            return None
        return [{"name": o.get("name", ""), "type": t, "value": _plain(v, t)} for o, t, v in zip(outputs, types, values)]

    def log(self, address: str, topics: list[bytes], data: bytes, position: int) -> dict:
        """A log as a node gives it, and `decoded` where an ABI has its event."""
        out = {"address": address, "topics": ["0x" + t.hex() for t in topics], "data": "0x" + data[:MAX_DATA].hex(), "position": hex(position)}
        for entry in self.events.get(topics[0].hex(), []) if topics else []:
            indexed = [i for i in entry["inputs"] if i.get("indexed")]
            plain = [i for i in entry["inputs"] if not i.get("indexed")]
            if len(indexed) != len(topics) - 1:
                continue  # the same event with other arguments indexed: of another contract
            try:
                values = dict(zip([id(i) for i in plain], decode(_types(plain), data) if plain else ()))
                for i, topic in zip(indexed, topics[1:]):
                    kind = _types([i])[0]
                    dynamic = kind in ("string", "bytes") or kind.endswith("]") or kind.startswith("(")
                    values[id(i)] = topic if dynamic else decode([kind], topic)[0]  # a dynamic value is indexed by its hash
            except Exception:
                continue
            out["decoded"] = {
                "event": entry["name"],
                "signature": f"{entry['name']}({','.join(_types(entry['inputs']))})",
                "args": [
                    {"name": i.get("name", ""), "type": _types([i])[0], "value": _plain(values[id(i)], _types([i])[0]), **({"indexed": True} if i.get("indexed") else {})}
                    for i in entry["inputs"]
                ],
            }
            break
        return out

    def slot(self, chain_id, code: str, write: dict) -> dict:
        """A written slot: {"address", "slot", "before", "after"}, and the variable it belongs to (`var`, `keys` of a
        mapping, `offset` inside the variable) where the layout of the verified source and the hashes of the call tell."""
        out = {"address": write["address"], "slot": _word(write["slot"]), "before": _word(write["before"]), "after": _word(write["after"])}
        contract = self.contracts.get((chain_id, code.lower())) or {}
        variables = _layout(contract.get("layout") or {})
        solidity = (contract.get("language") or "").lower() == "solidity" if contract.get("language") else None
        base, keys, offset = _mapping(write.get("hashed"), solidity) if write.get("hashed") else (write["slot"], [], 0)
        if base is None:
            return out
        kinds: list[str] = []
        for slot, size, name, kind in variables:
            if slot <= base < slot + size:
                out["var"], kinds = name, _key_types(kind)
                offset += 0 if keys else base - slot
                break
        else:
            if not keys:
                return out
            out["var"] = f"slot {base}"
        if keys:
            out["keys"] = [_key(k, kinds[i] if i < len(kinds) else "") for i, k in enumerate(keys)]
        if offset:
            out["offset"] = offset
        return out

    def carried(self, data: bytes):
        """(target, calldata, value) of the call that a call hands on to another contract, as `execute(target,
        calldata)` of an owner proxy does; None for any other call. Told by the arguments: one address, one
        `bytes` that reads as a selector with whole words after it, and at most one number."""
        decoded = self.decode(data)
        if not decoded or decoded[2] is None:
            return None
        args = decoded[2]
        if sorted(a["type"] for a in args) not in (["address", "bytes"], ["address", "bytes", "uint256"]):
            return None
        inner = bytes.fromhex(next(a["value"] for a in args if a["type"] == "bytes")[2:])
        if len(inner) < 4 or (len(inner) - 4) % 32:
            return None
        value = next((int(a["value"]) for a in args if a["type"] == "uint256"), 0)
        return next(a["value"] for a in args if a["type"] == "address"), inner, value

    def messages(self, data: bytes):
        """(calls, chain id) that a broadcast carries, or (None, None) if the call is not a broadcast."""
        decoded = self.decode(data)
        if not decoded or decoded[2] is None:
            return None, None
        calls, chain_id = None, None
        for arg in decoded[2]:
            if arg["type"] == MESSAGES:
                calls = [(to, bytes.fromhex(calldata[2:])) for to, calldata in arg["value"]]
            elif arg["name"].strip("_") == "chain_id" and arg["type"].startswith("uint"):
                chain_id = int(arg["value"])
        return calls, chain_id


# ---- storage


def _word(value: int) -> str:
    return "0x" + value.to_bytes(32, "big").hex()


def _key(value: int, kind: str = ""):
    """A key of a mapping as it reads best: by its type where the layout tells it; otherwise an address, a small
    number, or the word itself."""
    if kind == "address" or (not kind and 2**96 <= value < 2**160):  # an address seldom starts with eight zero bytes
        return to_checksum_address((value % 2**160).to_bytes(20, "big"))
    if kind.startswith("bytes") and kind[5:].isdigit():
        return "0x" + value.to_bytes(32, "big")[: int(kind[5:])].hex()
    if kind.startswith(("uint", "int")) or value < 2**64:
        return str(value)
    return _word(value)


def _key_types(kind: str) -> list[str]:
    """The types of the keys of a mapping, the outer first: of `HashMap[address, HashMap[bytes4, bool]]` of Vyper,
    of `t_mapping(t_address,t_uint256)` of Solidity."""
    out = []
    while True:
        kind = kind.strip()
        opened = next((p for p in ("HashMap[", "t_mapping(") if kind.startswith(p)), None)
        if not opened:
            return out
        inner, depth = kind[len(opened) : -1], 0
        for at, char in enumerate(inner):
            depth += (char in "[(") - (char in "])")
            if char == "," and depth == 0:
                break
        else:
            return out
        key = inner[:at].strip()
        out.append(key[2:] if key.startswith("t_") else key)
        kind = inner[at + 1 :]


def _layout(layout: dict) -> list[tuple[int, int, str, str]]:
    """(slot, slots taken, name, type) of every variable, from the layout that Vyper or Solidity gives."""
    if isinstance(layout.get("storage"), list):  # Solidity: a list of labels with their slots
        slots = sorted({int(e["slot"]) for e in layout["storage"]})
        after = dict(zip(slots, slots[1:] + [slots[-1] + 1])) if slots else {}
        first: dict[int, tuple[str, str]] = {}
        for entry in layout["storage"]:  # variables packed into one slot are named together
            slot = int(entry["slot"])
            first[slot] = (f"{first[slot][0]}, {entry['label']}", "") if slot in first else (entry["label"], str(entry.get("type") or ""))
        return [(slot, after[slot] - slot, name, kind) for slot, (name, kind) in first.items()]
    return [
        (int(e["slot"]), int(e.get("n_slots") or 1), name, str(e.get("type") or ""))
        for name, e in layout.items()
        if isinstance(e, dict) and "slot" in e  # Vyper: name -> slot; names of modules hold their own names inside
    ] + [v for name, e in layout.items() if isinstance(e, dict) and "slot" not in e for v in _layout(e)]


def _hashed(slot: int, sha3: dict, depth: int = 0):
    """How a slot was computed, read back from the hashes the EVM made: {"offset", "of": [word, word]} where the slot
    is `keccak(word, word) + offset`, each word a number or itself hashed; None for a slot that is no hash."""
    if slot < 2**64 or depth > 6:
        return None
    for offset in range(64):
        preimage = sha3.get((slot - offset).to_bytes(32, "big")) if slot >= offset else None
        if preimage and len(preimage) == 64:
            words = [int.from_bytes(preimage[:32], "big"), int.from_bytes(preimage[32:], "big")]
            return {"offset": offset, "of": [_hashed(w, sha3, depth + 1) or w for w in words]}
    return None


def _mapping(hashed: dict, solidity: Optional[bool] = None):
    """(slot of the mapping, keys, offset) of a hashed slot. Vyper hashes (slot, key) and Solidity (key, slot);
    with the language unknown, the word that is itself a hash or the smaller of the two is the slot."""
    first, second = hashed["of"]
    if solidity is None:
        if isinstance(first, dict) != isinstance(second, dict):
            solidity = isinstance(second, dict)
        elif isinstance(first, dict):
            return None, [], 0
        else:
            solidity = second < first
    parent, key = (second, first) if solidity else (first, second)
    if isinstance(key, dict):
        return None, [], 0
    if isinstance(parent, dict):
        base, keys, _ = _mapping(parent, solidity)
        return base, keys + [key], hashed["offset"]
    return parent, [key], hashed["offset"]


# ---- frames


def _precompile(address: str) -> Optional[str]:
    number = int(address, 16)
    return PRECOMPILES.get(number) if number <= 10 else None


def _selectors(frame: dict, into: set):
    if len(frame["data"]) >= 4 and not _precompile(frame["to"]):
        into.add(frame["data"][:4].hex())
    for child in frame["calls"]:
        _selectors(child, into)


def _contracts(frame: dict, into: set):
    """Every contract that runs or logs inside a call."""
    if not _precompile(frame["to"]) and frame["kind"] != "create":
        into.add(frame["to"])
    for child in frame["calls"]:
        _contracts(child, into)


def _revert(output: bytes) -> str:
    if output[:4] == _selector("Error(string)"):
        try:
            return decode(["string"], output[4:])[0]
        except Exception:
            pass
    return "0x" + output[:36].hex() if output else ""


def _frame(frame: dict, decoder: Decoder, chain_id=None, reverted: bool = False) -> dict:
    """A call as a node's callTracer gives it, with `decoded`, `storage` and its inner calls. Vyper's memory copies
    are left out; so are the logs and the writes of a call that was reverted, itself or by a call above it."""
    data, precompile = frame["data"], _precompile(frame["to"])
    reverted = reverted or frame["failed"]
    out = {
        "type": frame["kind"].upper(),
        "from": frame["from"],
        "to": frame["to"],
        "value": hex(int(frame["value"])),
        "gas": hex(frame.get("gas_limit") or 0),
        "gasUsed": hex(frame["gas"]),
        "input": "0x" + data[:MAX_DATA].hex(),
        "output": "0x" + frame["output"][:MAX_OUTPUT].hex(),
    }
    if len(data) > MAX_DATA:
        out["inputSize"] = len(data)
    if frame["failed"]:
        out["error"] = "execution reverted"
        if _revert(frame["output"]):
            out["revertReason"] = _revert(frame["output"])
    if precompile:
        out["precompile"] = precompile
    elif len(data) >= 4 and frame["kind"] != "create":
        decoded = decoder.decode(data)
        if decoded:
            out["decoded"] = {"function": decoded[0], "signature": decoded[1], "args": decoded[2]}
            returned = None if frame["failed"] else decoder.returns(data, frame["output"])
            if returned is not None:
                out["decoded"]["returns"] = returned
    if not reverted:
        logs = [decoder.log(l["address"], l["topics"], l["data"], l["position"]) for l in frame.get("logs", ())]
        storage = [decoder.slot(chain_id, frame["to"], w) for w in frame.get("writes", ()) if w["before"] != w["after"]]
        if logs:
            out["logs"] = logs
        if storage:
            out["storage"] = storage
    out["calls"] = [_frame(c, decoder, chain_id, reverted) for c in frame["calls"] if _precompile(c["to"]) != "identity"]
    return out


def _stub(sender: str, to: str, data: bytes, value: int = 0) -> dict:
    """A call that the script tells of and no simulation made."""
    return {"from": sender, "to": to, "kind": "call", "value": value, "gas": 0, "failed": False, "data": data, "output": b"", "calls": []}


def _nested(decoder: Decoder, data: bytes):
    """Calldata inside calldata, at any depth: the messages of a broadcast, the call that `execute` hands on."""
    carried = decoder.carried(data)
    for inner in [d for _, d in decoder.messages(data)[0] or []] + ([carried[1]] if carried else []):
        yield inner
        yield from _nested(decoder, inner)


def _targets(decoder: Decoder, to: str, data: bytes):
    """A call and every call that its calldata hands on, as (target, calldata)."""
    yield to, data
    carried = decoder.carried(data)
    for inner_to, inner in (decoder.messages(data)[0] or []) + ([carried[:2]] if carried else []):
        yield from _targets(decoder, inner_to, inner)


def _carries(out: dict, decoder: Decoder, chain_id=None) -> dict:
    """Put under a decoded call the call it hands on, decoded the same way, and under that one its own."""
    carried = decoder.carried(bytes.fromhex(out["input"][2:]))
    if carried:
        to, data, value = carried
        out["carries"] = [_carries(dict(_frame(_stub(out["to"], to, data, value), decoder, chain_id), simulated=False), decoder, chain_id)]
    return out


def _find(frame: dict, sender: str, to: str, data: bytes, used: set):
    """The call `sender` makes to `to` with `data` inside a trace, each found once."""
    if (
        frame["kind"] == "call" and id(frame) not in used
        and frame["to"].lower() == to.lower() and frame["from"].lower() == sender.lower() and frame["data"] == data
    ):
        used.add(id(frame))
        return frame
    for child in frame["calls"]:
        found = _find(child, sender, to, data, used)
        if found:
            return found


def _addresses(node, into: set, kind: str = ""):
    """Every address a part of the document tells of: who calls whom, who logs, whose storage, and the arguments."""
    if isinstance(node, dict):
        for key in ("from", "to", "address"):
            if isinstance(node.get(key), str) and len(node[key]) == 42:
                into.add(node[key])
        if "type" in node and "value" in node and "name" in node:  # a decoded argument
            _addresses(node["value"], into, node["type"])
        for key in ("calls", "carries", "logs", "storage", "decoded", "args", "returns", "keys", "trace", "broadcast"):
            if key in node:
                _addresses(node[key], into)
    elif isinstance(node, list):
        for item in node:
            _addresses(item, into, kind)
    elif isinstance(node, str) and len(node) == 42 and node.startswith("0x") and (not kind or "address" in kind):
        into.add(node)


# ---- the facts of a vote


def _script_rows(view: dict):
    """(chain id, frame) of every call the script tells of: the actions, the messages of broadcasts, and under
    each the call its calldata hands on."""

    def under(frame: dict, chain_id):
        yield chain_id, frame
        for carried in frame.get("carries") or []:
            yield from under(carried, chain_id)

    for action in view["actions"]:
        yield from under(action["trace"], ETHEREUM)
        for call in (action.get("broadcast") or {}).get("calls", []):
            yield from under(call, action["broadcast"]["chain"])


def source_selectors(chain_id: int, address: str) -> set[str]:
    """The selectors of the functions that the verified source of a contract names (Sourcify)."""
    return {
        "0x" + _selector(f"{entry['name']}({','.join(_types(entry['inputs']))})").hex()
        for entry in fetch_abi(chain_id, address) if entry.get("type") == "function"
    }  # fmt: skip


def facts(view: dict, public=source_selectors) -> dict:
    """The facts of a vote (schema 3) from its document: what cannot be found again without them, and no more.

    `new_vote`: the call that creates the vote; its script and its description are inside. `debug`: the vote as
    its author wrote it, a short script of Python with its checks (`vote_trace.write`). And what no public source tells:
    `names` given by hand; `functions`, the signature and the argument names of the calls of the script that
    `public(chain_id, address)` does not name; `routes`, the chain of a broadcaster whose call names none.
    Whoever opens the facts reads the calls and looks up the rest (`vote_trace.read.from_facts`, the page)."""
    if view.get("facts"):  # read from facts: they are kept as they came, with the call as it is now
        return {**view["facts"], "new_vote": {"to": view["new_vote"]["to"], "data": view["new_vote"]["data"]}}
    dao, named = view["dao"], daos().get(view["dao"]["name"])
    known = bool(named) and (named.agent.lower(), named.voting.lower()) == (dao["agent"].lower(), dao["voting"].lower())
    out = {"schema": FACTS, "dao": dao["name"] if known else dao, "description": view.get("description", "")}
    out.update({key: view[key] for key in ("vote_id", "state", "created", "executed") if view.get(key) is not None})
    out["new_vote"] = {"to": view["new_vote"]["to"], "data": view["new_vote"]["data"]}
    names, functions, routes = {}, {}, {}
    own = {dao["agent"].lower(), dao["voting"].lower()} if known else set()  # a reader knows the DAOs of Curve
    for chain, addresses in (view.get("labels") or {}).items():
        for address, found in addresses.items():
            if found and found[0]["source"] == "label" and not (chain == str(ETHEREUM) and address in own):
                names.setdefault(chain, {})[address] = found[0]["name"]
    for chain_id, frame in _script_rows(view):
        decoded = frame.get("decoded") or {}
        if decoded.get("args") is not None and not (chain_id and frame["input"][:10].lower() in public(chain_id, frame["to"])):
            functions[decoded["signature"]] = {"signature": decoded["signature"], "names": [a["name"] for a in decoded["args"]]}
    for action in view["actions"]:
        args = (action["trace"].get("decoded") or {}).get("args") or []
        if action.get("broadcast") and action["broadcast"]["chain"] and not any(a["name"].strip("_") == "chain_id" for a in args):
            routes[action["to"].lower()] = action["broadcast"]["chain"]
    found = {"debug": view.get("debug"), "names": names, "functions": list(functions.values()), "routes": routes}
    out.update({key: value for key, value in found.items() if value})
    return out


# ---- what a recorder asks


def _routes() -> list:
    from voting.xgov import chains

    return [c for c in vars(chains).values() if isinstance(c, chains.Chain)]


def daos() -> dict:
    """The DAOs of Curve by name: what the facts of a vote name instead of writing addresses."""
    from voting.config import OWNERSHIP, PARAMETER

    return {"ownership": OWNERSHIP, "parameter": PARAMETER}


def _dao_name(dao: DAOParameters) -> str:
    return next((name for name, known in daos().items() if known == dao), "dao")


def verify(document: dict) -> dict:
    """Derive what a document shows again from what would be signed: {"ok", "checks": [{"ok", "text"}], "rows"}.
    The script is built again from the actions, the calldata of `newVote` from the script, and every row that the
    script tells of (an action, a message of a broadcast, a call handed on) is decoded again from its calldata by
    its signature, whose hash must be its selector. The page does the same in the browser (`VoteTrace.verify`)."""
    checks: list[dict] = []
    rows = 0

    def check(ok, text: str):
        checks.append({"ok": bool(ok), "text": text})
        return ok

    def lower(value):
        if isinstance(value, list):
            return [lower(v) for v in value]
        return value.lower() if isinstance(value, str) and value.startswith("0x") else value

    def row(frame: dict, where: str):
        nonlocal rows
        rows += 1
        decoded = frame.get("decoded")
        if not decoded or decoded.get("args") is None:
            return check(False, f"{where}: not decoded, read its calldata")
        signature, args = decoded["signature"], decoded["args"]
        types = _split(signature[signature.index("(") + 1 : -1])
        data = bytes.fromhex(frame["input"][2:])
        ok = _selector(signature) == data[:4]
        try:
            again = [_plain(v, t) for v, t in zip(decode(types, data[4:]) if types else (), types)]
            ok = ok and lower(again) == lower([a["value"] for a in args])
        except Exception:
            ok = False
        if not ok:
            check(False, f"{where}: {decoded['function']} does not decode to the arguments shown")
        handed = next((a for a in args if a["type"] == "bytes"), None)
        target = next((a for a in args if a["type"] == "address"), None)
        for carried in frame.get("carries") or []:
            fits = handed and target and carried["input"].lower() == handed["value"].lower() and carried["to"].lower() == target["value"].lower()
            if not fits:
                check(False, f"{where}: the call under {decoded['function']} is not the one its calldata hands on")
            row(carried, f"{where} › {(carried.get('decoded') or {}).get('function') or 'call'}")

    try:
        assert document.get("schema") == SCHEMA, f"a document of schema {SCHEMA} is checked"
        dao, actions = document["dao"], document["actions"]
        script = evm_script(dao["agent"], [(a["to"], bytes.fromhex(a["data"][2:]), int(a.get("value") or 0)) for a in actions])
        check("0x" + script.hex() == document["script"].lower(), "the script is the actions listed, each as execute(target, value, calldata) of the agent")
        if document.get("script_hash"):
            check("0x" + keccak(script).hex() == document["script_hash"].lower(), "the hash of the script is the one written in the document")
        new_vote = document.get("new_vote")
        if new_vote:
            data = new_vote_calldata(bytes.fromhex(document["script"][2:]), new_vote.get("metadata") or "")
            check("0x" + data.hex() == new_vote["data"].lower(), "the calldata of newVote carries this script and this metadata")
            check(new_vote["to"].lower() == dao["voting"].lower(), "newVote goes to the voting contract of the DAO")
        for number, action in enumerate(actions, 1):
            where, trace = f"action {number}", action["trace"]
            if trace["input"].lower() != action["data"].lower() or trace["to"].lower() != action["to"].lower():
                check(False, f"{where}: the row is not the call of the script")
            row(trace, where)
            broadcast = action.get("broadcast")
            if broadcast:
                messages = next((a["value"] for a in (trace.get("decoded") or {}).get("args") or [] if a["type"] == MESSAGES), None)
                fits = messages is not None and len(messages) == len(broadcast["calls"]) and all(
                    c["to"].lower() == m[0].lower() and c["input"].lower() == m[1].lower() for c, m in zip(broadcast["calls"], messages)
                )
                if not fits:
                    check(False, f"{where}: the calls under the broadcast are not its messages")
                for at, call in enumerate(broadcast["calls"], 1):
                    row(call, f"{where}, message {at}")
        if all(c["ok"] for c in checks):
            check(True, f"{rows} rows of the script decode again from their calldata to what is shown")
    except Exception as error:
        check(False, f"the check itself failed: {error}")
    return {"ok": all(c["ok"] for c in checks), "checks": checks, "rows": rows}
