"""A vote that is on chain, read: its script, how it stands, and what it does, simulated on forks.

    from vote_trace.read import from_vote
    document = from_vote(OWNERSHIP, 1541, rpc).trace()

`from_vote` gives the recorder of a vote (`vote_trace.record`), whose `trace()` is the document (`vote_trace.document`).
`vote_trace.store` keeps the documents on disk, so that a vote is read from the chain once.

    python -m vote_trace.read ownership 1541 $RPC_URL out
"""
from __future__ import annotations

import sys
from typing import Optional

import boa
import requests
from eth_abi import decode, encode
from eth_utils import keccak, to_checksum_address

from voting.config import OWNERSHIP, PARAMETER, DAOParameters
from vote_trace.document import (
    Decoder, ETHEREUM, fetch_abi, lookup_signatures, parse_actions, _routes, _selector,
)  # fmt: skip
from vote_trace.record import (
    _call, Recorder, _simulated, storage_hook,
)  # fmt: skip

def _logs(rpc: str, address: str, topics: list, start: int, end: int) -> list:
    body = {"jsonrpc": "2.0", "id": 1, "method": "eth_getLogs", "params": [{"address": address, "topics": topics, "fromBlock": hex(start), "toBlock": hex(end)}]}
    return requests.post(rpc, json=body, timeout=30).json().get("result") or []


def _rpc(rpc: str, method: str, *params):
    body = {"jsonrpc": "2.0", "id": 1, "method": method, "params": list(params)}
    return requests.post(rpc, json=body, timeout=30).json()["result"]


def _block_at(rpc: str, timestamp: int) -> int:
    """The last block of a chain that is not later than a time."""
    stamp = lambda number: int(_rpc(rpc, "eth_getBlockByNumber", hex(number), False)["timestamp"], 16)
    low, high = 1, int(_rpc(rpc, "eth_blockNumber"), 16)
    while low < high:
        middle = (low + high + 1) // 2
        if stamp(middle) <= timestamp:
            low = middle
        else:
            high = middle - 1
    return low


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


def creation(dao: DAOParameters, vote_id: int, snapshot: int, rpc: str) -> tuple[Optional[dict], str, str]:
    """How a vote was created: (its transaction, block and creator; its metadata; its description). It was
    created in the block after its snapshot, so one log of a node tells."""
    topics = ["0x" + keccak(text="StartVote(uint256,address,string,uint256,uint256,uint256,uint256)").hex(), "0x" + vote_id.to_bytes(32, "big").hex()]
    try:
        started = _logs(rpc, dao.voting, topics, snapshot + 1, snapshot + 1)
        if not started:
            return None, "", ""
        created = {
            "tx": started[0]["transactionHash"],
            "block": int(started[0]["blockNumber"], 16),
            "creator": to_checksum_address(started[0]["topics"][2][-40:]),
        }
        metadata = decode(["string", "uint256", "uint256", "uint256", "uint256"], bytes.fromhex(started[0]["data"][2:]))[0]
        return created, metadata, _description(metadata)
    except Exception:
        return None, "", ""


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
    Destination chains: the agent makes the calls of each broadcast. For an executed vote, on the block of the
    chain at the time of the execution on Ethereum, before the message was delivered; where the node keeps no
    state that old, and for a vote not executed yet, on the chain as it is now. `rpcs` gives a node per chain id;
    a route's own RPC is the default.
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
    recorder.rpcs = {**rpcs, ETHEREUM: rpc}
    recorder.state = {
        "open": bool(is_open), "executed": bool(executed), "start": int(info[2]), "snapshot": int(snapshot),
        "support_required": str(info[4]), "min_accept_quorum": str(info[5]),
        "yea": str(info[6]), "nay": str(info[7]), "voting_power": str(info[8]),
    }  # fmt: skip
    try:
        recorder.state["vote_time"] = int(voting.voteTime())
    except Exception:
        pass
    recorder.add_abi(abi.voting.abi if hasattr(abi.voting, "abi") else [])

    topic = lambda signature: "0x" + keccak(text=signature).hex()
    number = "0x" + vote_id.to_bytes(32, "big").hex()
    recorder.created, recorder.metadata, recorder.description = creation(dao, vote_id, snapshot, rpc)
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
            try:
                recorder.executed["timestamp"] = int(_rpc(rpc, "eth_getBlockByNumber", hex(block), False)["timestamp"], 16)
            except Exception:
                pass
            boa.fork(rpc, block_identifier=block - 1, allow_dirty=True)
            voting = abi.voting.at(dao.voting)  # the one bound before answers from the other block

    with storage_hook():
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
                recorder.simulation = _simulated()
        with boa.env.anchor():  # each action by the agent: the frames of the actions, and the whole of it without executeVote
            recorder.simulation = recorder.simulation or _simulated()  # a vote that cannot be executed yet has these alone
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
            frames, then = None, (recorder.executed or {}).get("timestamp")
            for at_execution in (True, False) if then else (False,):
                try:
                    fork = {"block_identifier": _block_at(url, then)} if at_execution else {}
                    with boa.fork(url, allow_dirty=True, **fork):
                        agent = route.agent_address(dao)
                        recorder.agents[(route.id, target.lower())] = agent
                        if abis:
                            for to in {m[0] for m in messages}:
                                recorder.add_abi(fetch_abi(route.id, to))
                        with boa.env.anchor():
                            frames = [_call(recorder, to, calldata, 0, agent) for to, calldata in messages]
                except Exception:
                    continue
                recorder.notes[route.id] = (
                    "replayed on the block of each chain at the time the vote was executed on Ethereum"
                    if at_execution
                    else "the vote was executed before: replayed on the chain as it is now, where a call may revert"
                    if executed
                    else "simulated on the chain as it is now"
                )
                break
            if frames is None:
                continue
            # the calls of a chain go before the broadcast that carries them, as a vote being built records them
            at = [i for i, c in enumerate(recorder.calls) if c["chain"] == ETHEREUM][index]
            recorder.calls[at:at] = [{"chain": route.id, "frame": f} for f in frames]
    if abis:
        recorder.resolve()
    return recorder


def main(argv=None):
    """python -m vote_trace.record <ownership|parameter> <vote id> <ethereum rpc> [directory]"""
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
