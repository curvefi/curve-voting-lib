"""The trace of a vote as data and as a page: the parts that need no chain."""
import json

import pytest
from eth_abi import encode
from eth_utils import keccak

from voting.config import OWNERSHIP
from voting.preview import render
from voting.trace import Decoder, _carries, _frame, evm_script, new_vote_calldata, parse_actions, parse_script

TARGET = "0x0000000000000000000000000000000000001234"
OTHER = "0x0000000000000000000000000000000000005678"
SET = {"type": "function", "name": "set_fee", "inputs": [{"name": "_fee", "type": "uint256"}, {"name": "_receiver", "type": "address"}]}
BROADCAST = {
    "type": "function",
    "name": "broadcast",
    "inputs": [
        {"name": "_chain_id", "type": "uint256"},
        {"name": "_messages", "type": "tuple[]", "components": [{"name": "target", "type": "address"}, {"name": "data", "type": "bytes"}]},
    ],
}


@pytest.fixture(autouse=True)
def fork_chain():
    """Overrides conftest's autouse mainnet fork: nothing here reads a chain."""
    yield


def selector(signature):
    return keccak(text=signature)[:4]


def set_fee(fee=5, receiver=OTHER):
    return selector("set_fee(uint256,address)") + encode(["uint256", "address"], [fee, receiver])


def decoder():
    return Decoder({selector("set_fee(uint256,address)").hex(): SET, selector("broadcast(uint256,(address,bytes)[])").hex(): BROADCAST})


def frame(to=TARGET, data=b"", calls=(), **more):
    return {"from": OWNERSHIP.agent, "to": to, "kind": "call", "value": 0, "gas": 21_000, "failed": False, "data": data, "output": b"", "calls": list(calls), **more}


def test_script_keeps_its_actions():
    actions = [(TARGET, set_fee(), 0), (OTHER, b"\x12\x34\x56\x78", 7)]
    script = evm_script(OWNERSHIP.agent, actions)
    assert [contract for contract, _ in parse_script(script)] == [OWNERSHIP.agent] * 2
    assert parse_actions(OWNERSHIP, script) == actions


def test_script_takes_actions_without_value():
    assert evm_script(OWNERSHIP.agent, [(TARGET, set_fee())]) == evm_script(OWNERSHIP.agent, [(TARGET, set_fee(), 0)])


def test_script_may_call_another_contract():
    call = selector("poke()")
    script = bytes.fromhex("00000001") + bytes.fromhex(TARGET[2:]) + len(call).to_bytes(4, "big") + call
    assert parse_actions(OWNERSHIP, script) == [(TARGET, call, 0)]


def test_new_vote_calldata_carries_script_and_metadata():
    script = evm_script(OWNERSHIP.agent, [(TARGET, set_fee())])
    data = new_vote_calldata(script, "ipfs:abc")
    assert data[:4] == selector("newVote(bytes,string,bool,bool)")
    assert script in data and b"ipfs:abc" in data


def test_decoder_names_function_and_arguments():
    name, signature, args = decoder().decode(set_fee(5, OTHER))
    assert (name, signature) == ("set_fee", "set_fee(uint256,address)")
    assert args == [{"name": "_fee", "type": "uint256", "value": "5"}, {"name": "_receiver", "type": "address", "value": OTHER}]


def test_decoder_falls_back_to_signatures():
    found = Decoder({}, {selector("set_fee(uint256,address)").hex(): "set_fee(uint256,address)"}).decode(set_fee())
    assert found[0] == "set_fee" and [a["value"] for a in found[2]] == ["5", OTHER]
    assert Decoder({}).decode(set_fee()) is None


def test_decoder_keeps_the_name_when_arguments_do_not_fit():
    assert decoder().decode(set_fee()[:20]) == ("set_fee", "set_fee(uint256,address)", None)


def test_broadcast_gives_its_messages_and_chain():
    data = selector("broadcast(uint256,(address,bytes)[])") + encode(["uint256", "(address,bytes)[]"], [100, [(TARGET, set_fee())]])
    assert decoder().messages(data) == ([(TARGET, set_fee())], 100)
    assert decoder().messages(set_fee()) == (None, None)


def test_frame_is_decoded_with_its_inner_calls():
    identity = frame(to="0x0000000000000000000000000000000000000004", data=b"copy")
    failed = frame(to=OTHER, data=set_fee(), failed=True, output=selector("Error(string)") + encode(["string"], ["admin only"]))
    out = _frame(frame(data=set_fee(), calls=[identity, failed]), decoder())
    assert out["function"] == "set_fee" and out["selector"] == "0x" + selector("set_fee(uint256,address)").hex()
    assert len(out["calls"]) == 1, "Vyper's memory copy is left out"
    assert out["calls"][0]["failed"] and out["calls"][0]["revert"] == "admin only"
    json.dumps(out)


def document(vote_id=None):
    call = _frame(frame(data=set_fee()), decoder())
    data = selector("broadcast(uint256,(address,bytes)[])") + encode(["uint256", "(address,bytes)[]"], [100, [(TARGET, set_fee())]])
    script = evm_script(OWNERSHIP.agent, [(TARGET, set_fee()), (OTHER, data)])
    return {
        "schema": 1,
        "dao": {"name": "ownership", "agent": OWNERSHIP.agent, "voting": OWNERSHIP.voting},
        "description": "Set the fee <b>everywhere</b>.",
        "vote_id": vote_id,
        "script": "0x" + script.hex(),
        "new_vote": {"to": OWNERSHIP.voting, "metadata": "", "data": "0x" + new_vote_calldata(script).hex()},
        "gas": 123_456,
        "chains": {"1": {"name": "Ethereum", "explorer": "https://etherscan.io"}, "100": {"name": "Gnosis", "explorer": "https://gnosisscan.io"}},
        "labels": {"1": {TARGET.lower(): "Fee setter"}},
        "actions": [
            {"to": TARGET, "value": "0", "data": "0x" + set_fee().hex(), "trace": call},
            {"to": OTHER, "value": "0", "data": "0x" + data.hex(), "trace": _frame(frame(to=OTHER, data=data), decoder()),
             "broadcast": {"chain": 100, "agent": OTHER, "calls": [call, dict(call, simulated=False)]}},
        ],
        "unmatched": [],
    }


def test_page_has_a_row_for_every_call_marked_with_its_chain():
    page = render(document())
    assert page.startswith("<!DOCTYPE html>")
    assert page.count('class="row eth') == 2 and ">Ethereum</span>" in page, "the two actions of the vote"
    assert page.count('class="row there') == 2 and ">Gnosis</span>" in page, "the two calls the broadcast carries"
    assert "set_fee" in page and "Fee setter" in page and "[1 call ↓]" in page
    assert "https://gnosisscan.io/address/" + TARGET in page
    assert "&lt;b&gt;everywhere&lt;/b&gt;" in page and "<b>everywhere</b>" not in page, "text of a vote is escaped"
    assert "<script src" not in page and "<link" not in page, "the page asks for no outside resource"


def test_a_vote_is_the_row_of_the_call_that_creates_or_executes_it():
    calldata = new_vote_calldata(bytes.fromhex(document()["script"][2:])).hex()
    assert calldata in render(document()) and ">newVote</span>" in render(document())
    tx = "0x" + "ab" * 32
    page = render(dict(document(vote_id=1000), executed={"tx": tx, "block": 1}))
    assert calldata not in page and "executeVote</span>(<span class=\"arg\">_voteId</span> = 1000)" in page
    assert f">{tx}</a>" in page and "tenderly.co/tx/mainnet/" + tx in page


def test_a_call_handed_on_stands_under_the_call_that_carries_it():
    execute = selector("execute(address,bytes)") + encode(["address", "bytes"], [TARGET, set_fee()])
    signatures = {selector("execute(address,bytes)").hex(): "execute(address,bytes)"}
    names = Decoder(decoder().abis, signatures)
    assert names.carried(execute) == (TARGET, set_fee(), 0) and names.carried(set_fee()) is None
    out = _carries(_frame(frame(to=OTHER, data=execute), names), names)
    carried = out["carries"][0]
    assert carried["from"] == OTHER and carried["to"] == TARGET and carried["function"] == "set_fee" and carried["simulated"] is False
    page = render(dict(document(), actions=[{"to": OTHER, "value": "0", "data": "0x" + execute.hex(), "trace": out}]))
    assert "[call ↓]" in page and page.count('class="row eth') == 2, "the call and the one it carries"


def test_several_votes_are_one_list():
    page = render(document(), document(vote_id=7), names=["first", "second"])
    assert page.count('class="row vote') == 2 and 'id="first"' in page and 'id="second"' in page and page.count('class="trace"') == 1
