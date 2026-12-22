"""A vote being built, recorded: the calls `boa` makes become a document (`vote_trace.document`).

    with vote(OWNERSHIP, "Set things.") as recorded:
        things.set()
    recorded.save("vote.json")        # the document
    recorded.preview("vote.html")     # the page

A script needs no change: `VOTE_TRACE_DIR=out python script.py` writes both files for every vote it builds.
The `Recorder` is what `vote()` yields. `vote_trace.read` fills one too, of a vote that is on chain already: the
simulation is the same, only where the calls come from differs.
"""
from __future__ import annotations

import json
import os
import sys
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from typing import Optional

import boa
from boa.contracts.abi.abi_contract import ABIFunction
from eth_utils import keccak, to_checksum_address

from voting import context
from vote_trace import names, readings
from voting.config import DAOParameters
from vote_trace.document import (
    _addresses, _carries, CHAINS, _contracts, _dao_name, Decoder, ETHEREUM, evm_script, facts, fetch_contract, _find,
    _frame, _hashed, lookup_signatures, _nested, new_vote_calldata, _precompile, _routes, SCHEMA,
    _selector, _selectors, _stub, _targets, _types,
)  # fmt: skip

# ---- the storage a call writes

_recorded: dict[int, tuple] = {}  # id of a computation -> (the computation, the slots it wrote)
_hooked = 0


@contextmanager
def storage_hook():
    """While this is open, every SSTORE of a boa call is kept with the call that made it: slot, value before, after."""
    global _hooked
    from boa.vm import py_evm

    original = py_evm.SstoreTracer.__call__

    def traced(self, computation):
        # boa wraps the opcode once more on every fork: only the wrapper next to the opcode itself records
        if not isinstance(self.sstore, py_evm.SstoreTracer):
            try:
                value, slot = [py_evm.to_int(t) for t in computation._stack.values[-2:]]
                before = computation.state.get_storage(computation.msg.storage_address, slot)
                _recorded.setdefault(id(computation), (computation, []))[1].append((slot, before, value))
            except Exception:  # the trace is a courtesy: the call goes on without it
                pass
        original(self, computation)

    if not _hooked:
        py_evm.SstoreTracer.__call__ = traced
    _hooked += 1
    try:
        yield
    finally:
        _hooked -= 1
        if not _hooked:
            py_evm.SstoreTracer.__call__ = original
            _recorded.clear()


def raw_frame(frame) -> dict:
    """A call of a boa call trace with everything under it, undecoded."""
    computation = frame.computation
    message = computation.msg
    if message.is_create:
        kind = "create"
    elif message.is_static:
        kind = "staticcall"
    elif message.code_address != message.storage_address:
        kind = "delegatecall"
    else:
        kind = "call"
    storage = to_checksum_address(message.storage_address)
    sha3 = getattr(boa.env, "sha3_trace", {})
    return {
        # a delegate call is made by the contract whose storage it runs on, as a node's tracer tells it
        "from": storage if kind == "delegatecall" else to_checksum_address(message.sender),
        "to": str(frame.address),
        "kind": kind,
        "value": message.value,
        "gas": frame.gas_used,
        "gas_limit": message.gas,
        "failed": bool(frame.is_error),
        "data": bytes(message.data),
        "output": bytes(frame.output),
        "logs": [
            {"position": entry[0], "address": to_checksum_address(entry[1]), "topics": [int(t).to_bytes(32, "big") for t in entry[2]], "data": bytes(entry[3])}
            for entry in getattr(computation, "_log_entries", ())
        ],
        "writes": [
            {"address": storage, "slot": slot, "before": before, "after": after, "hashed": _hashed(slot, sha3)}
            for slot, before, after in _recorded.get(id(computation), (None, ()))[1]
        ],
        "calls": [raw_frame(child) for child in frame.children],
    }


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
        self.events: dict[str, list] = {}  # topic -> ABI entries of the events with it
        self.contracts: dict[tuple, dict] = {}  # (chain id, address) -> what Sourcify knows of the contract
        self.executed: Optional[dict] = None  # {"tx", "block"} of the execution, of a vote that was executed
        self.created: Optional[dict] = None  # {"tx", "block", "creator"} of a vote that is on chain
        self.state: Optional[dict] = None  # how the vote stands on chain: open, votes for and against, what it needs
        self.simulation: dict = {}  # the block the vote was simulated on
        self.labels: dict[str, dict[str, str]] = {}  # chain id or "*" -> address -> name
        self.agents: dict[tuple[int, str], str] = {}  # (chain id, broadcaster) -> the agent that executes there
        self.complete = False  # the block of the vote ended with no error
        self.resolved = False  # verified sources were asked for names: `resolve`
        self.notes: dict[int, str] = {}  # chain id -> how its calls were simulated
        self.rpcs: dict[int, str] = {}  # chain id -> a node of the chain, asked for the symbols of tokens
        self.label(dao.agent, f"Agent ({_dao_name(dao)})", ETHEREUM)
        self.label(dao.voting, f"Voting ({_dao_name(dao)})", ETHEREUM)

    def label(self, address: str, name: str, chain_id: Optional[int] = None):
        """Name an address for whoever reads the trace; with no chain, on every chain."""
        self.labels.setdefault(str(chain_id or "*"), {}).setdefault(address.lower(), name)

    def add_abi(self, abi: list):
        for entry in abi or []:
            if entry.get("type") == "function":
                signature = f"{entry['name']}({','.join(_types(entry['inputs']))})"
                self.abis.setdefault(_selector(signature).hex(), entry)
            elif entry.get("type") == "event" and not entry.get("anonymous"):
                topic = keccak(text=f"{entry['name']}({','.join(_types(entry['inputs']))})").hex()
                if entry not in self.events.setdefault(topic, []):
                    self.events[topic].append(entry)

    def resolve(self):
        """Ask the verified source of every contract that the vote calls, or that runs inside a call: its ABI (of the
        implementation too, for a proxy), the layout of its storage and its name. Only chain ids and addresses are
        sent. After this the document names every address it tells of (`vote_trace.names`)."""
        todo: set[tuple[int, str]] = set()
        for call in self.calls:
            found: set[str] = set()
            _contracts(call["frame"], found)
            todo.update((call["chain"], address) for address in found)
        if self.execution:
            found = set()
            _contracts(self.execution, found)
            todo.update((ETHEREUM, address) for address in found)
        done: set[tuple[int, str]] = set()
        for _ in range(4):  # the contracts that calldata hands a call on to are known once the outer call is decoded
            todo = {(c, a) for c, a in todo if (c, a.lower()) not in done}
            if not todo:
                break
            with ThreadPoolExecutor(8) as pool:
                contracts = list(pool.map(lambda key: (key, fetch_contract(*key)), sorted(todo)))
                inner = {(c, i["address"]) for (c, _), found in contracts for i in found["implementations"]}
                contracts += list(pool.map(lambda key: (key, fetch_contract(*key)), sorted(inner - todo)))
            for (chain_id, address), contract in contracts:
                done.add((chain_id, address.lower()))
                self.contracts[(chain_id, address.lower())] = contract
                self.add_abi(contract["abi"])
            for (chain_id, address), contract in contracts:  # a proxy runs the code of its implementation
                for implementation in contract["implementations"]:
                    inside = self.contracts.get((chain_id, implementation["address"].lower()))
                    if inside and not contract["layout"]:
                        self.contracts[(chain_id, address.lower())] = dict(contract, layout=inside["layout"], language=inside["language"])
            decoder, todo = Decoder(self.abis), set()
            for call in self.calls:
                messages, chain_id = decoder.messages(call["frame"]["data"])
                for to, data in _targets(decoder, call["frame"]["to"], call["frame"]["data"]):
                    # what a broadcast carries runs on its chain: named there once that chain is known
                    inside = messages is not None and (to, data) != (call["frame"]["to"], call["frame"]["data"])
                    if not inside:
                        todo.add((call["chain"], to))
                    elif chain_id or self._route(call["frame"]["to"]):
                        todo.add((chain_id or self._route(call["frame"]["to"]), to))
        self.resolved = True

    name_targets = resolve  # the name of schema 1

    def _route(self, broadcaster: str) -> Optional[int]:
        """The chain of a broadcaster that serves one chain."""
        ids = {r.id for r in _routes() if r.broadcaster.address.lower() == broadcaster.lower()}
        return ids.pop() if len(ids) == 1 else None

    def add_call(self, chain_id: int, frame: dict):
        self.calls.append({"chain": chain_id, "frame": frame})

    @contextmanager
    def recording(self):
        """Record every call of the vote made through an ABI contract while this is open."""
        recorder, call, seen = self, ABIFunction.__call__, set()

        def recorded(self, *args, **kwargs):
            in_vote = ABIFunction.prepare_calldata is not context._clean_prepare_calldata
            result = call(self, *args, **kwargs)
            if id(self.contract) not in seen:
                seen.add(id(self.contract))
                for selector, function in self.contract.method_id_map.items():
                    recorder.abis.setdefault(selector.hex(), function._abi)
                recorder.add_abi([e for e in getattr(self.contract, "abi", None) or [] if e.get("type") == "event"])
            of_voting = str(self.contract.address).lower() == recorder.dao.voting.lower()
            executes = self.name == "executeVote" and of_voting
            if self.name == "newVote" and of_voting and _live():  # the vote itself, created: its number and its text
                recorder.vote_id = result if isinstance(result, int) else None
                recorder.metadata = args[1] if len(args) > 1 and isinstance(args[1], str) else recorder.metadata
            elif self.is_mutable and (in_vote or executes):
                chain_id = boa.env.evm.patch.chain_id
                recorder.rpcs.setdefault(chain_id, _fork_url())
                if chain_id != ETHEREUM:  # inside `xvote`: a fork of the other chain, as the chain is now
                    recorder.notes.setdefault(chain_id, "simulated on the chain as it is now")
                frame = raw_frame(self.contract.call_trace())
                if in_vote:
                    recorder.add_call(boa.env.evm.patch.chain_id, frame)
                else:
                    recorder.execution = frame
                    recorder.simulation = _simulated()
            return result

        ABIFunction.__call__, Recorder.current = recorded, self
        try:
            with storage_hook():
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
        decoder = Decoder(self.abis, events=self.events, contracts=self.contracts)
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

        used, actions, pending = set(), [], []
        for call in self.calls:
            if call["chain"] != ETHEREUM:
                pending.append(call)
                continue
            frame = call["frame"]
            inside = _find(self.execution, self.dao.agent, frame["to"], frame["data"], used) if self.execution else None
            action = {"to": frame["to"], "value": str(frame["value"]), "data": "0x" + frame["data"].hex()}
            action["trace"] = _carries(_frame(inside or frame, decoder, ETHEREUM), decoder, ETHEREUM)
            messages, chain_id = decoder.messages(frame["data"])
            if messages is not None:
                calls = []
                chain_id = chain_id or self._route(frame["to"])  # a broadcaster of one chain names none
                for to, data in messages:
                    hit = next((p for p in pending if p["frame"]["to"].lower() == to.lower() and p["frame"]["data"] == data), None)
                    if hit:
                        pending.remove(hit)
                        chain_id = chain_id or hit["chain"]
                        calls.append(_carries(_frame(hit["frame"], decoder, chain_id), decoder, chain_id))
                    else:  # not simulated: the call alone, decoded
                        calls.append(_carries(dict(_frame(_stub("", to, data), decoder, chain_id), simulated=False), decoder, chain_id))
                agent = self.agents.get((chain_id, frame["to"].lower())) or next((c["from"] for c in calls if c["from"]), "")
                action["broadcast"] = {"chain": chain_id, "agent": agent, "calls": calls}
                if chain_id in self.notes:
                    action["broadcast"]["note"] = self.notes[chain_id]
            actions.append(action)

        script = self.script()
        chain_ids = {ETHEREUM} | {a["broadcast"]["chain"] for a in actions if a.get("broadcast") and a["broadcast"]["chain"]}
        document = {
            "schema": SCHEMA,
            "dao": {"name": _dao_name(self.dao), "agent": self.dao.agent, "voting": self.dao.voting},
            "description": self.description,
            "vote_id": self.vote_id,
            "state": self.state,
            "created": self.created,
            "executed": self.executed,
            "script": "0x" + script.hex(),
            "script_hash": "0x" + keccak(script).hex(),
            "new_vote": {
                "to": self.dao.voting,
                "metadata": self.metadata,
                "data": "0x" + new_vote_calldata(script, self.metadata).hex(),
            },
            "gasUsed": hex(self.execution["gas"]) if self.execution else None,
            "simulation": self.simulation or None,
            "chains": {str(i): {"name": CHAINS.get(i, (str(i), ""))[0], "explorer": CHAINS.get(i, ("", ""))[1]} for i in sorted(chain_ids)},
            "labels": {},
            "actions": actions,
            "unmatched": [_frame(p["frame"], decoder, p["chain"]) for p in pending],  # calls on a chain that no broadcast carries
        }
        document["labels"] = self._labels(actions)
        return readings.annotate(document, remote=signatures)

    def _labels(self, actions: list) -> dict:
        """chain id -> address -> [{"name", "source"}], the most trusted name first: the names given by hand, then
        those of the lists of Curve and of the verified sources (`vote_trace.names`), asked only after `resolve`."""
        from voting.xgov import broadcasters

        hand = {k: dict(v) for k, v in self.labels.items()}
        for (chain_id, _), agent in self.agents.items():
            hand.setdefault(str(chain_id), {}).setdefault(agent.lower(), "Agent")
        for action in actions:  # a vote being built: the agent of a chain is who makes its calls
            broadcast = action.get("broadcast") or {}
            if broadcast.get("agent") and broadcast.get("chain"):
                hand.setdefault(str(broadcast["chain"]), {}).setdefault(broadcast["agent"].lower(), "Agent")
        for name, value in vars(broadcasters).items():
            if isinstance(value, broadcasters.BaseBroadcaster):
                hand.setdefault("1", {}).setdefault(value.address.lower(), f"Broadcaster {name}")
        found: dict[str, set] = {}
        for action in actions:
            _addresses(action["trace"], found.setdefault("1", set()))
            if action.get("broadcast"):
                chain = found.setdefault(str(action["broadcast"]["chain"]), set())
                _addresses(action["broadcast"]["calls"], chain)
                if action["broadcast"]["agent"]:
                    chain.add(action["broadcast"]["agent"])
        found.setdefault("1", set()).update({self.dao.agent, self.dao.voting})

        def named(key):
            chain, address = key
            own = hand.get(chain, {}).get(address.lower()) or hand.get("*", {}).get(address.lower())
            out = [{"name": own, "source": "label"}] if own else []
            if self.resolved and chain.isdigit() and not _precompile(address):
                out += names.lookup(int(chain), address, rpc=self.rpcs.get(int(chain)) or None)
            return key, out

        keys = sorted((chain, address) for chain, addresses in found.items() for address in addresses)
        with ThreadPoolExecutor(8) as pool:
            results = list(pool.map(named, keys)) if self.resolved else [named(k) for k in keys]
        labels: dict = {}
        for (chain, address), out in results:
            if out:
                labels.setdefault(chain, {})[address.lower()] = out
        return labels

    def pin(self) -> str:
        """Pin the description to IPFS as a vote that goes live does (PINATA_JWT), so that the calldata of `newVote`
        in the document is the one to send: with no metadata a vote is created with no description."""
        from voting.create_vote import _pin_to_ipfs

        self.metadata = self.metadata or _pin_to_ipfs(self.description)
        return self.metadata

    def save(self, path: str, **kwargs) -> dict:
        document = self.trace(**kwargs)
        json.dump(document, open(path, "w"))
        return document

    def preview(self, path: str, **kwargs) -> dict:
        from vote_trace.viewer.preview import render

        document = self.trace(**kwargs)
        open(path, "w").write(render(document))
        return document

    def write(self, directory: str, name: Optional[str] = None):
        """`<name>.json`, `<name>.html` and `<name>.txt` into a directory; the name is the script's by default.
        The JSON is the facts of the vote (`vote_trace.document.facts`): what is passed on, small enough for a key
        that is checked. The page and the text show the whole of this simulation; `vote-trace <name>.json` and the
        public page read the facts again."""
        from vote_trace.viewer import text
        from vote_trace.viewer.preview import render

        name = name or os.path.splitext(os.path.basename(sys.argv[0] or "vote"))[0] or "vote"
        Recorder.written[name] = Recorder.written.get(name, 0) + 1
        if Recorder.written[name] > 1:  # a script with several votes
            name = f"{name}-{Recorder.written[name]}"
        os.makedirs(directory, exist_ok=True)
        if os.getenv("VOTE_TRACE_PIN") and self.vote_id is None and self.description:
            self.pin()
        self.resolve()
        document = self.trace()
        json.dump(facts(document), open(os.path.join(directory, name + ".json"), "w"))
        open(os.path.join(directory, name + ".html"), "w").write(render(document))
        open(os.path.join(directory, name + ".txt"), "w").write(text.render(document, names=[name + ".json"]))
        return document


@contextmanager
def recording(dao: DAOParameters, description: str = ""):
    """What `vote()` of `voting` enters, and all that `voting` knows of this package: the recorder of the vote,
    recording while the block and the creation of the vote run. Where both end with no error and VOTE_TRACE_DIR
    names a directory, the document, its page and its text are written there."""
    recorder = Recorder(dao, description)
    with recorder.recording():
        yield recorder
        recorder.complete = True
        if os.getenv("VOTE_TRACE_DIR"):
            recorder.write(os.environ["VOTE_TRACE_DIR"])


def _live() -> bool:
    """Whether boa sends to a network now, and does not simulate."""
    try:
        from boa.network import NetworkEnv

        return isinstance(boa.env, NetworkEnv)
    except Exception:
        return False


def _fork_url() -> Optional[str]:
    """The node that boa forks now, if it tells."""
    try:
        url = boa.env.evm.vm.state._account_db._rpc.identifier
        return url if isinstance(url, str) and url.startswith("http") else None
    except Exception:
        return None


def _simulated() -> dict:
    """Where the simulation stood: the block of the chain it was forked on. The clock of the simulation may run
    ahead of it, as it does while a vote is passed, and is no block of the chain."""
    try:
        database = boa.env.evm.vm.state._account_db
        info = database._block_info
        return {"chain": boa.env.evm.patch.chain_id, "block": int(info["number"], 16), "timestamp": int(info["timestamp"], 16)}
    except Exception:
        return {}


def _call(recorder: Recorder, to: str, data: bytes, value: int, sender: str) -> dict:
    computation = boa.env.execute_code(to_address=to, sender=sender, data=data, value=value, is_modifying=True)
    return raw_frame(computation.call_trace)
