"""What a vote does, as data.

A trace is one JSON document: the calls of a vote on Ethereum, and for every broadcast the calls that the agent of
the destination chain makes, each with its tree of inner calls, decoded. Interfaces render it as they like;
`voting.preview` is the page of the library itself.

    with vote(OWNERSHIP, "Set things.") as recorded:
        things.set()
    recorded.save("vote.json")        # the document
    recorded.preview("vote.html")     # the page

A script needs no change: `VOTE_TRACE_DIR=out python script.py` writes both files for every vote it builds.
`from_vote` makes the same document of a vote that is on chain already.
"""
from __future__ import annotations

import json
import os
import sys
from contextlib import contextmanager
from typing import Optional

import boa
import requests
from boa.contracts.abi.abi_contract import ABIFunction
from eth_abi import decode, encode
from eth_utils import keccak, to_checksum_address

from voting import context
from voting.config import OWNERSHIP, PARAMETER, DAOParameters

SCHEMA = 1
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
SOURCIFY = "https://sourcify.dev/server/v2/contract"
MAX_DATA = 40_000  # bytes of calldata kept for one call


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
    """{"abi", "name"} of a verified contract from Sourcify, cached on disk; empty if it is not there."""
    path = os.path.join(CACHE, "contract", f"{chain_id}_{address.lower()}.json")
    if os.path.exists(path):
        try:
            return json.load(open(path))
        except (OSError, ValueError):
            pass
    try:
        response = requests.get(f"{SOURCIFY}/{chain_id}/{address}", params={"fields": "abi,compilation"}, timeout=20)
        body = response.json() if response.status_code == 200 else {}
    except Exception:
        return {"abi": [], "name": ""}
    found = {"abi": body.get("abi") or [], "name": (body.get("compilation") or {}).get("name") or ""}
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        json.dump(found, open(path, "w"))
    except OSError:
        pass
    return found


def fetch_abi(chain_id: int, address: str) -> list:
    """ABI of a verified contract from Sourcify; empty if it is not there."""
    return fetch_contract(chain_id, address)["abi"]


class Decoder:
    """Calldata into a function name and arguments: by the ABIs given, then by the signature database."""

    def __init__(self, abis: dict, signatures: Optional[dict] = None):
        self.abis, self.signatures = abis, signatures or {}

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


# ---- frames


def raw_frame(frame) -> dict:
    """A call of a boa call trace with everything under it, undecoded."""
    message = frame.computation.msg
    if message.is_create:
        kind = "create"
    elif message.is_static:
        kind = "staticcall"
    elif message.code_address != message.storage_address:
        kind = "delegatecall"
    else:
        kind = "call"
    return {
        "from": to_checksum_address(message.sender),
        "to": str(frame.address),
        "kind": kind,
        "value": message.value,
        "gas": frame.gas_used,
        "failed": bool(frame.is_error),
        "data": bytes(message.data),
        "output": bytes(frame.output),
        "calls": [raw_frame(child) for child in frame.children],
    }


def _precompile(address: str) -> Optional[str]:
    number = int(address, 16)
    return PRECOMPILES.get(number) if number <= 10 else None


def _selectors(frame: dict, into: set):
    if len(frame["data"]) >= 4 and not _precompile(frame["to"]):
        into.add(frame["data"][:4].hex())
    for child in frame["calls"]:
        _selectors(child, into)


def _revert(output: bytes) -> str:
    if output[:4] == _selector("Error(string)"):
        try:
            return decode(["string"], output[4:])[0]
        except Exception:
            pass
    return "0x" + output[:36].hex() if output else ""


def _frame(frame: dict, decoder: Decoder) -> dict:
    """A call as the trace gives it: decoded, with its inner calls. Vyper's memory copies are left out."""
    data, precompile = frame["data"], _precompile(frame["to"])
    out = {
        "from": frame["from"],
        "to": frame["to"],
        "kind": frame["kind"],
        "value": str(frame["value"]),
        "gas": frame["gas"],
        "failed": frame["failed"],
        "data": "0x" + data[:MAX_DATA].hex(),
    }
    if frame["failed"]:
        out["revert"] = _revert(frame["output"])
    if precompile:
        out["precompile"] = precompile
    elif len(data) >= 4:
        out["selector"] = "0x" + data[:4].hex()
        decoded = decoder.decode(data)
        if decoded:
            out["function"], out["signature"], out["args"] = decoded
    out["calls"] = [_frame(c, decoder) for c in frame["calls"] if _precompile(c["to"]) != "identity"]
    return out


def _nested(decoder: Decoder, data: bytes):
    """Calldata inside calldata, at any depth: the messages of a broadcast, the call that `execute` hands on."""
    carried = decoder.carried(data)
    for inner in [d for _, d in decoder.messages(data)[0] or []] + ([carried[1]] if carried else []):
        yield inner
        yield from _nested(decoder, inner)


def _carries(out: dict, decoder: Decoder) -> dict:
    """Put under a decoded call the call it hands on, decoded the same way, and under that one its own."""
    carried = decoder.carried(bytes.fromhex(out["data"][2:]))
    if carried:
        to, data, value = carried
        stub = {"from": out["to"], "to": to, "kind": "call", "value": value, "gas": 0, "failed": False, "data": data, "output": b"", "calls": []}  # fmt: skip
        out["carries"] = [_carries(dict(_frame(stub, decoder), simulated=False), decoder)]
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


# ---- recording


def _routes() -> list:
    from voting.xgov import chains

    return [c for c in vars(chains).values() if isinstance(c, chains.Chain)]


def _dao_name(dao: DAOParameters) -> str:
    return {OWNERSHIP: "ownership", PARAMETER: "parameter"}.get(dao, "dao")


class Recorder:
    """Collects what a vote does while it is built and simulated; `trace()` turns it into the document."""

    current: Optional["Recorder"] = None  # the recorder of the vote being built, for `xvote` and for labels
    written: dict[str, int] = {}  # file name -> how many votes of this run took it

    def __init__(self, dao: DAOParameters, description: str = ""):
        self.dao, self.description = dao, description
        self.metadata = ""  # what `newVote` takes beside the script: "ipfs:<hash>" of the description once pinned
        self.vote_id: Optional[int] = None
        self.calls: list[dict] = []  # recorded calls in order: {"chain", "frame"}
        self.execution: Optional[dict] = None  # the frame of executeVote
        self.abis: dict[str, dict] = {}  # selector -> ABI entry, of every contract called
        self.names: dict[str, dict[str, str]] = {}  # chain id -> address -> the name its verified source gives
        self.executed: Optional[dict] = None  # {"tx", "block"} of the execution, of a vote that was executed
        self.labels: dict[str, dict[str, str]] = {}  # chain id or "*" -> address -> name
        self.agents: dict[tuple[int, str], str] = {}  # (chain id, broadcaster) -> the agent that executes there
        self.complete = False  # the block of the vote ended with no error
        self.notes: dict[int, str] = {}  # chain id -> how its calls were simulated
        self.label(dao.agent, f"Agent ({_dao_name(dao)})", ETHEREUM)
        self.label(dao.voting, f"Voting ({_dao_name(dao)})", ETHEREUM)

    def label(self, address: str, name: str, chain_id: Optional[int] = None):
        """Name an address for whoever reads the trace; with no chain, on every chain."""
        self.labels.setdefault(str(chain_id or "*"), {}).setdefault(address.lower(), name)

    def add_abi(self, abi: list):
        for entry in abi:
            if entry.get("type") == "function":
                signature = f"{entry['name']}({','.join(_types(entry['inputs']))})"
                self.abis.setdefault(_selector(signature).hex(), entry)

    def name_targets(self):
        """Name the contracts that the vote calls by their verified source on Sourcify, and take their ABIs.
        Only chain ids and addresses are sent."""
        todo, done = [(c["chain"], c["frame"]["to"], c["frame"]["data"]) for c in self.calls], set()
        while todo:
            chain_id, address, data = todo.pop()
            if (chain_id, address.lower()) not in done:
                done.add((chain_id, address.lower()))
                contract = fetch_contract(chain_id, address)
                self.add_abi(contract["abi"])
                if contract["name"] and contract["name"] != "Vyper_contract":  # what an explorer calls a source with no name
                    self.names.setdefault(str(chain_id), {})[address.lower()] = contract["name"]
            carried = Decoder(self.abis).carried(data)  # the contract that `execute` hands the call on to
            if carried:
                todo.append((chain_id, carried[0], carried[1]))

    def add_call(self, chain_id: int, frame: dict):
        self.calls.append({"chain": chain_id, "frame": frame})

    @contextmanager
    def recording(self):
        """Record every call of the vote made through an ABI contract while this is open."""
        recorder, call = self, ABIFunction.__call__

        def recorded(self, *args, **kwargs):
            in_vote = ABIFunction.prepare_calldata is not context._clean_prepare_calldata
            result = call(self, *args, **kwargs)
            for selector, function in self.contract.method_id_map.items():
                recorder.abis.setdefault(selector.hex(), function._abi)
            executes = self.name == "executeVote" and str(self.contract.address).lower() == recorder.dao.voting.lower()
            if self.is_mutable and (in_vote or executes):
                frame = raw_frame(self.contract.call_trace())
                if in_vote:
                    recorder.add_call(boa.env.evm.patch.chain_id, frame)
                else:
                    recorder.execution = frame
            return result

        ABIFunction.__call__, Recorder.current = recorded, self
        try:
            yield self
        finally:
            ABIFunction.__call__, Recorder.current = call, None

    def actions(self) -> list[tuple[str, bytes, int]]:
        """The actions of the vote as recorded: (target, calldata, value)."""
        return [(c["frame"]["to"], c["frame"]["data"], c["frame"]["value"]) for c in self.calls if c["chain"] == ETHEREUM]

    def script(self) -> bytes:
        return evm_script(self.dao.agent, self.actions())

    def trace(self, signatures: bool = True) -> dict:
        """The document. `signatures=False` asks no signature database: unknown functions stay selectors."""
        selectors: set[str] = set()
        for call in self.calls:
            _selectors(call["frame"], selectors)
        if self.execution:
            _selectors(self.execution, selectors)
        decoder = Decoder(self.abis)
        for call in self.calls:  # the calls inside a broadcast are calldata too
            for to, data in decoder.messages(call["frame"]["data"])[0] or []:
                selectors.add(data[:4].hex())
        unknown = [s for s in selectors if s not in self.abis]
        decoder.signatures = lookup_signatures(unknown) if signatures and unknown else {}
        asked = set(unknown)
        for _ in range(3):  # calldata inside calldata is named too, a level at a time
            inside = {d[:4].hex() for call in self.calls for d in _nested(decoder, call["frame"]["data"])}
            more = sorted(s for s in inside if s not in self.abis and s not in asked)
            if not (signatures and more):
                break
            asked.update(more)
            decoder.signatures.update(lookup_signatures(more))

        routes, used, actions, pending = _routes(), set(), [], []
        for call in self.calls:
            if call["chain"] != ETHEREUM:
                pending.append(call)
                continue
            frame = call["frame"]
            inside = _find(self.execution, self.dao.agent, frame["to"], frame["data"], used) if self.execution else None
            action = {"to": frame["to"], "value": str(frame["value"]), "data": "0x" + frame["data"].hex()}
            action["trace"] = _carries(_frame(inside or frame, decoder), decoder)
            messages, chain_id = decoder.messages(frame["data"])
            if messages is not None:
                calls = []
                for to, data in messages:
                    hit = next((p for p in pending if p["frame"]["to"].lower() == to.lower() and p["frame"]["data"] == data), None)
                    if hit:
                        pending.remove(hit)
                        chain_id = chain_id or hit["chain"]
                        calls.append(_carries(_frame(hit["frame"], decoder), decoder))
                    else:  # not simulated: the call alone, decoded
                        stub = {"from": "", "to": to, "kind": "call", "value": 0, "gas": 0, "failed": False, "data": data, "output": b"", "calls": []}
                        calls.append(_carries(dict(_frame(stub, decoder), simulated=False), decoder))
                if chain_id is None:  # a broadcaster of one chain names none
                    ids = {r.id for r in routes if r.broadcaster.address.lower() == frame["to"].lower()}
                    chain_id = ids.pop() if len(ids) == 1 else None
                agent = self.agents.get((chain_id, frame["to"].lower())) or next((c["from"] for c in calls if c["from"]), "")
                action["broadcast"] = {"chain": chain_id, "agent": agent, "calls": calls}
                if chain_id in self.notes:
                    action["broadcast"]["note"] = self.notes[chain_id]
            actions.append(action)

        script = self.script()
        chain_ids = {ETHEREUM} | {a["broadcast"]["chain"] for a in actions if a.get("broadcast") and a["broadcast"]["chain"]}
        labels = {k: dict(v) for k, v in self.labels.items()}
        for (chain_id, _), agent in self.agents.items():
            labels.setdefault(str(chain_id), {}).setdefault(agent.lower(), "Agent")
        from voting.xgov import broadcasters

        for name, value in vars(broadcasters).items():
            if isinstance(value, broadcasters.BaseBroadcaster):
                labels.setdefault("1", {}).setdefault(value.address.lower(), f"Broadcaster {name}")
        for chain_id, names in self.names.items():  # a name given by hand stands before the one of the source
            for address, name in names.items():
                if address not in labels.get("*", {}):
                    labels.setdefault(chain_id, {}).setdefault(address, name)
        return {
            "schema": SCHEMA,
            "dao": {"name": _dao_name(self.dao), "agent": self.dao.agent, "voting": self.dao.voting},
            "description": self.description,
            "vote_id": self.vote_id,
            "executed": self.executed,
            "script": "0x" + script.hex(),
            "new_vote": {
                "to": self.dao.voting,
                "metadata": self.metadata,
                "data": "0x" + new_vote_calldata(script, self.metadata).hex(),
            },
            "gas": self.execution["gas"] if self.execution else None,
            "chains": {str(i): {"name": CHAINS.get(i, (str(i), ""))[0], "explorer": CHAINS.get(i, ("", ""))[1]} for i in sorted(chain_ids)},
            "labels": labels,
            "actions": actions,
            "unmatched": [_frame(p["frame"], decoder) for p in pending],  # calls on a chain that no broadcast carries
        }

    def save(self, path: str, **kwargs) -> dict:
        document = self.trace(**kwargs)
        json.dump(document, open(path, "w"))
        return document

    def preview(self, path: str, **kwargs) -> dict:
        from voting.preview import render

        document = self.trace(**kwargs)
        open(path, "w").write(render(document))
        return document

    def write(self, directory: str, name: Optional[str] = None):
        """`<name>.json` and `<name>.html` into a directory; the name is the script's by default."""
        from voting.preview import render

        name = name or os.path.splitext(os.path.basename(sys.argv[0] or "vote"))[0] or "vote"
        Recorder.written[name] = Recorder.written.get(name, 0) + 1
        if Recorder.written[name] > 1:  # a script with several votes
            name = f"{name}-{Recorder.written[name]}"
        os.makedirs(directory, exist_ok=True)
        self.name_targets()
        document = self.trace()
        json.dump(document, open(os.path.join(directory, name + ".json"), "w"))
        open(os.path.join(directory, name + ".html"), "w").write(render(document))


# ---- a vote that is on chain already


def _call(recorder: Recorder, to: str, data: bytes, value: int, sender: str) -> dict:
    computation = boa.env.execute_code(to_address=to, sender=sender, data=data, value=value, is_modifying=True)
    return raw_frame(computation.call_trace)


def _logs(rpc: str, address: str, topics: list, start: int, end: int) -> list:
    body = {"jsonrpc": "2.0", "id": 1, "method": "eth_getLogs", "params": [{"address": address, "topics": topics, "fromBlock": hex(start), "toBlock": hex(end)}]}
    return requests.post(rpc, json=body, timeout=30).json().get("result") or []


def _description(metadata: str) -> str:
    """The text behind `ipfs:<hash>`, from a public gateway; the metadata itself if it cannot be read."""
    if not metadata.startswith("ipfs:"):
        return metadata
    for gateway in ("https://ipfs.io/ipfs/", "https://dweb.link/ipfs/", "https://gateway.pinata.cloud/ipfs/"):
        try:
            text = requests.get(gateway + metadata[5:], timeout=15).json().get("text")
        except Exception:
            continue
        if text:
            return text
    return metadata


def from_vote(
    dao: DAOParameters,
    vote_id: int,
    rpc: str,
    rpcs: Optional[dict[int, str]] = None,
    abis: bool = True,
) -> Recorder:
    """The recorder of a vote that exists: its script read from the voting contract, simulated on forks.

    Ethereum: `executeVote` itself where the vote can be executed in a simulation (an executed vote is replayed
    on the block before its execution, an open one after its voting time); otherwise the agent makes each call.
    Destination chains: the agent makes the calls of each broadcast on the chain as it is now, so a vote that was
    delivered long ago may not replay there. `rpcs` gives a node per chain id; a route's own RPC is the default.
    `abis=False` asks Sourcify for no ABI: functions are then named by the signature database alone.
    """
    from voting import abi

    rpcs = rpcs or {}
    boa.fork(rpc, allow_dirty=True)
    voting = abi.voting.at(dao.voting)
    info = voting.getVote(vote_id)
    is_open, executed, snapshot, script = info[0], info[1], info[3], bytes(info[9])
    recorder = Recorder(dao)
    recorder.vote_id = vote_id
    recorder.add_abi(abi.voting.abi if hasattr(abi.voting, "abi") else [])

    topic = lambda signature: "0x" + keccak(text=signature).hex()
    number = "0x" + vote_id.to_bytes(32, "big").hex()
    try:  # the vote was created in the block after its snapshot
        started = _logs(rpc, dao.voting, [topic("StartVote(uint256,address,string,uint256,uint256,uint256,uint256)"), number], snapshot + 1, snapshot + 1)
        if started:
            recorder.metadata = decode(["string", "uint256", "uint256", "uint256", "uint256"], bytes.fromhex(started[0]["data"][2:]))[0]
            recorder.description = _description(recorder.metadata)
    except Exception:
        pass
    if executed:
        head, at, block = boa.env.evm.patch.block_number, snapshot, None
        while at <= head and block is None and at < snapshot + 600_000:
            try:
                found = _logs(rpc, dao.voting, [topic("ExecuteVote(uint256)"), number], at, min(at + 9_999, head))
            except Exception:
                break
            block = int(found[0]["blockNumber"], 16) if found else None
            at += 10_000
        if block:
            recorder.executed = {"tx": found[0]["transactionHash"], "block": block}
            boa.fork(rpc, block_identifier=block - 1, allow_dirty=True)
            voting = abi.voting.at(dao.voting)  # the one bound before answers from the other block

    actions = parse_actions(dao, script)
    if abis:
        for target in {a[0] for a in actions}:
            recorder.add_abi(fetch_abi(ETHEREUM, target))
    with boa.env.anchor():
        if is_open and not executed:
            boa.env.time_travel(seconds=voting.voteTime())
        try:
            can_execute = voting.canExecute(vote_id)
        except Exception:
            can_execute = False
        if can_execute:
            execute = _selector("executeVote(uint256)") + encode(["uint256"], [vote_id])
            recorder.execution = _call(recorder, dao.voting, execute, 0, dao.agent)
    with boa.env.anchor():  # each action by the agent: the frames of the actions, and the whole of it without executeVote
        for target, data, value in actions:
            recorder.add_call(ETHEREUM, _call(recorder, target, data, value, dao.agent))

    decoder = Decoder(recorder.abis)
    for index, (target, data, value) in enumerate(actions):
        messages, chain_id = decoder.messages(data)
        if messages is None:  # no ABI named it: a broadcast is told by its argument all the same
            messages, chain_id = Decoder({}, lookup_signatures([data[:4].hex()])).messages(data)
        if not messages:
            continue
        routes = [r for r in _routes() if r.broadcaster.address.lower() == target.lower() and (chain_id is None or r.id == chain_id)]
        route = routes[0] if len({r.id for r in routes}) == 1 else None
        url = rpcs.get(route.id if route else chain_id) or (route.rpc if route and route.rpc != "RPC_NOT_SET" else None)
        if not (route and url):
            continue
        try:
            with boa.fork(url, allow_dirty=True):
                agent = route.agent_address(dao)
                recorder.agents[(route.id, target.lower())] = agent
                recorder.notes[route.id] = (
                    "the vote was executed before: replayed on the chain as it is now, where a call may revert"
                    if executed
                    else "simulated on the chain as it is now"
                )
                if abis:
                    for to in {m[0] for m in messages}:
                        recorder.add_abi(fetch_abi(route.id, to))
                with boa.env.anchor():
                    frames = [_call(recorder, to, calldata, 0, agent) for to, calldata in messages]
        except Exception:
            continue
        # the calls of a chain go before the broadcast that carries them, as a vote being built records them
        at = [i for i, c in enumerate(recorder.calls) if c["chain"] == ETHEREUM][index]
        recorder.calls[at:at] = [{"chain": route.id, "frame": f} for f in frames]
    if abis:
        recorder.name_targets()
    return recorder


def main(argv=None):
    """python -m voting.trace <ownership|parameter> <vote id> <ethereum rpc> [directory]"""
    argv = sys.argv[1:] if argv is None else argv
    if len(argv) < 3:
        print(main.__doc__)
        return 1
    dao = {"ownership": OWNERSHIP, "parameter": PARAMETER}[argv[0]]
    recorder = from_vote(dao, int(argv[1]), argv[2])
    recorder.write(argv[3] if len(argv) > 3 else ".", f"{argv[0]}-{argv[1]}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
