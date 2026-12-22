"""The trace of a vote as data and as a page: the parts that need no chain."""
import json
import os
import shutil
import subprocess

import pytest
from eth_abi import encode
from eth_utils import keccak

from voting.config import OWNERSHIP, PARAMETER
from vote_trace import names, readings, share, store
from vote_trace.names import CHAIN_IDS
from vote_trace.viewer import text
from vote_trace.viewer.preview import head, render, site, status
from vote_trace.document import CHAINS, facts, Decoder, _carries, _frame, _hashed, _key_types, _layout, _mapping, verify, evm_script, new_vote_calldata, parse_actions, parse_script

TARGET = "0x0000000000000000000000000000000000001234"
OTHER = "0x0000000000000000000000000000000000005678"
NO_SOURCE = {"abi": [], "name": "", "language": "", "layout": {}, "proxy": "", "implementations": []}  # of a contract Sourcify does not know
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


TRANSFER = {
    "type": "event",
    "name": "Transfer",
    "inputs": [{"name": "sender", "type": "address", "indexed": True}, {"name": "receiver", "type": "address", "indexed": True}, {"name": "value", "type": "uint256"}],
}


def word(value):
    return value.to_bytes(32, "big")


def test_frame_is_a_call_of_a_node_tracer_with_what_the_library_adds():
    identity = frame(to="0x0000000000000000000000000000000000000004", data=b"copy")
    failed = frame(to=OTHER, data=set_fee(), failed=True, output=selector("Error(string)") + encode(["string"], ["admin only"]))
    out = _frame(frame(data=set_fee(), calls=[identity, failed]), decoder())
    assert set(out) >= {"type", "from", "to", "value", "gas", "gasUsed", "input", "output", "calls"}, "the keys of callTracer"
    assert out["type"] == "CALL" and out["gasUsed"] == hex(21_000) and out["value"] == "0x0"
    assert out["decoded"]["function"] == "set_fee" and out["input"][:10] == "0x" + selector("set_fee(uint256,address)").hex()
    assert len(out["calls"]) == 1, "Vyper's memory copy is left out"
    assert out["calls"][0]["error"] and out["calls"][0]["revertReason"] == "admin only"
    json.dumps(out)


def test_returned_values_are_decoded_where_the_abi_tells_their_types():
    getter = {"type": "function", "name": "fee", "inputs": [], "outputs": [{"name": "", "type": "uint256"}]}
    names = Decoder({selector("fee()").hex(): getter})
    out = _frame(frame(data=selector("fee()"), output=word(7)), names)
    assert out["decoded"]["returns"] == [{"name": "", "type": "uint256", "value": "7"}]
    assert "returns" not in _frame(frame(data=set_fee()), decoder())["decoded"]


def test_log_is_decoded_by_its_event():
    topic = keccak(text="Transfer(address,address,uint256)")
    names = Decoder({}, events={topic.hex(): [TRANSFER]})
    log = names.log(TARGET, [topic, word(int(OTHER, 16)), word(int(TARGET, 16))], word(5), 3)
    assert log["topics"][0] == "0x" + topic.hex() and log["position"] == "0x3", "a log as a node gives it"
    assert log["decoded"]["event"] == "Transfer" and [a["value"] for a in log["decoded"]["args"]] == [OTHER, TARGET, "5"]
    assert log["decoded"]["args"][0]["indexed"] is True
    assert "decoded" not in names.log(TARGET, [topic, word(1)], word(5), 0), "another event with the same name: other arguments indexed"


def test_slot_of_a_mapping_is_read_back_from_its_hash():
    owner, slot = int(OTHER, 16), 3
    vyper = keccak(word(slot) + word(owner))  # Vyper hashes (slot, key)
    solidity = keccak(word(owner) + word(slot))  # Solidity hashes (key, slot)
    sha3 = {vyper: word(slot) + word(owner), solidity: word(owner) + word(slot)}
    assert _mapping(_hashed(int.from_bytes(vyper, "big"), sha3)) == (slot, [owner], 0)
    assert _mapping(_hashed(int.from_bytes(solidity, "big"), sha3)) == (slot, [owner], 0)
    assert _mapping(_hashed(int.from_bytes(vyper, "big") + 2, sha3)) == (slot, [owner], 2), "a member of a struct"
    nested = keccak(vyper + word(9))
    sha3[nested] = vyper + word(9)
    assert _mapping(_hashed(int.from_bytes(nested, "big"), sha3)) == (slot, [owner, 9], 0)
    assert _hashed(5, sha3) is None, "a plain slot is no hash"


def test_written_slot_is_named_by_the_layout_of_the_source():
    layout = {"dao": {"slot": 0, "type": "address", "n_slots": 1}, "balances": {"slot": 3, "type": "HashMap[address, uint256]", "n_slots": 1}}
    assert sorted(_layout(layout)) == [(0, 1, "dao", "address"), (3, 1, "balances", "HashMap[address, uint256]")]
    packed = [{"label": "a", "slot": "0"}, {"label": "b", "slot": "0"}, {"label": "c", "slot": "2", "type": "t_mapping(t_address,t_mapping(t_bytes4,t_bool))"}]
    assert _layout({"storage": packed}) == [(0, 2, "a, b", ""), (2, 1, "c", "t_mapping(t_address,t_mapping(t_bytes4,t_bool))")]
    assert _key_types("HashMap[address, HashMap[address, HashMap[bytes4, bool]]]") == ["address", "address", "bytes4"]
    assert _key_types("t_mapping(t_address,t_mapping(t_bytes4,t_bool))") == ["address", "bytes4"] and _key_types("uint256") == []
    names = Decoder({}, contracts={(1, TARGET.lower()): {"layout": layout, "language": "Vyper"}})
    hashed = keccak(word(3) + word(int(OTHER, 16)))
    write = {"address": TARGET, "slot": int.from_bytes(hashed, "big"), "before": 0, "after": 5, "hashed": {"offset": 0, "of": [3, int(OTHER, 16)]}}
    out = names.slot(1, TARGET, write)
    assert (out["var"], out["keys"]) == ("balances", [OTHER]) and out["after"] == "0x" + word(5).hex()
    assert names.slot(1, TARGET, {"address": TARGET, "slot": 0, "before": 1, "after": 2})["var"] == "dao"
    assert "var" not in names.slot(1, OTHER, {"address": OTHER, "slot": 0, "before": 1, "after": 2}), "no layout, no name"


def test_reverted_call_keeps_no_log_and_no_write():
    topic = keccak(text="Transfer(address,address,uint256)")
    effects = {
        "logs": [{"position": 0, "address": TARGET, "topics": [topic, word(1), word(2)], "data": word(5)}],
        "writes": [{"address": TARGET, "slot": 1, "before": 0, "after": 9, "hashed": None}, {"address": TARGET, "slot": 2, "before": 4, "after": 4, "hashed": None}],
    }
    kept = _frame(frame(data=set_fee(), **effects), decoder())
    assert len(kept["logs"]) == 1 and [s["slot"] for s in kept["storage"]] == ["0x" + word(1).hex()], "a slot written with the same value is no change"
    under = _frame(frame(data=set_fee(), failed=True, calls=[frame(data=set_fee(), **effects)]), decoder())
    assert "logs" not in under["calls"][0] and "storage" not in under["calls"][0], "undone with the call above"


def document(vote_id=None, **more):
    call = _frame(frame(data=set_fee()), decoder(), 1)
    data = selector("broadcast(uint256,(address,bytes)[])") + encode(["uint256", "(address,bytes)[]"], [100, [(TARGET, set_fee())]])
    script = evm_script(OWNERSHIP.agent, [(TARGET, set_fee()), (OTHER, data)])
    return {
        "schema": 2,
        "dao": {"name": "ownership", "agent": OWNERSHIP.agent, "voting": OWNERSHIP.voting},
        "description": "Set the fee <b>everywhere</b>.</script>",
        "vote_id": vote_id,
        "state": None,
        "executed": None,
        "script": "0x" + script.hex(),
        "script_hash": "0x" + keccak(script).hex(),
        "new_vote": {"to": OWNERSHIP.voting, "metadata": "", "data": "0x" + new_vote_calldata(script).hex()},
        "gasUsed": hex(123_456),
        "chains": {"1": {"name": "Ethereum", "explorer": "https://etherscan.io"}, "100": {"name": "Gnosis", "explorer": "https://gnosisscan.io"}},
        "labels": {"1": {TARGET.lower(): [{"name": "Fee setter", "source": "label"}]}},
        "actions": [
            {"to": TARGET, "value": "0", "data": "0x" + set_fee().hex(), "trace": call},
            {"to": OTHER, "value": "0", "data": "0x" + data.hex(), "trace": _frame(frame(to=OTHER, data=data), decoder(), 1),
             "broadcast": {"chain": 100, "agent": OTHER, "calls": [dict(call, simulated=False)]}},
        ],
        "unmatched": [],
        **more,
    }


def test_page_holds_its_documents_and_asks_for_nothing_outside():
    page = render(document())
    assert page.startswith("<!DOCTYPE html>") and '"schema":2' in page and "VoteTrace.mount(" in page
    assert "<script src" not in page and "<link" not in page and "@import" not in page, "the page asks for no outside resource"
    assert "<b>everywhere" in page and "<\\/script>" in page and "everywhere</b>.</script>" not in page, "text of a vote cannot end the script it stands in"
    assert page.count("</script>") == 3


def test_several_votes_are_one_list_with_an_anchor_each():
    page = render(document(), document(vote_id=7), names=["first", "ownership-7"])
    assert '"key":"first"' in page and '"key":"ownership-7"' in page
    assert '"name":"first"' in page and '"name":"ownership-7"' not in page, "a name that repeats the number is not written again"


def test_site_keeps_each_vote_in_a_file_of_its_own(tmp_path):
    path = site(str(tmp_path), document(vote_id=7), document())
    page = open(path).read()
    assert '"src":"votes/ownership-7.json"' in page and '"schema":2' not in page, "the list is light"
    assert json.load(open(tmp_path / "votes" / "ownership-7.json"))["vote_id"] == 7 and (tmp_path / "votes" / "vote-2.json").exists()


def test_head_and_status_of_a_vote():
    state = {"open": True, "executed": False, "start": 1_000, "vote_time": 100, "yea": "60", "nay": "40", "voting_power": "100",
             "support_required": str(51 * 10**16), "min_accept_quorum": str(30 * 10**16)}
    assert status(document()) == "draft"
    assert status(document(vote_id=1, state=state), now=1_050) == "open"
    assert status(document(vote_id=1, state=state), now=2_000) == "passed"
    assert status(document(vote_id=1, state=dict(state, yea="20")), now=2_000) == "rejected", "no quorum"
    assert status(document(vote_id=1, state=state, executed={"tx": "0x00", "block": 1})) == "executed"
    summary = head(document(vote_id=1))
    assert (summary["key"], summary["actions"], summary["calls"], summary["chains"]) == ("ownership-1", 2, 3, ["Ethereum", "Gnosis"])


def test_a_call_handed_on_stands_under_the_call_that_carries_it():
    execute = selector("execute(address,bytes)") + encode(["address", "bytes"], [TARGET, set_fee()])
    signatures = {selector("execute(address,bytes)").hex(): "execute(address,bytes)"}
    names = Decoder(decoder().abis, signatures)
    assert names.carried(execute) == (TARGET, set_fee(), 0) and names.carried(set_fee()) is None
    out = _carries(_frame(frame(to=OTHER, data=execute), names), names)
    carried = out["carries"][0]
    assert carried["from"] == OTHER and carried["to"] == TARGET and carried["decoded"]["function"] == "set_fee" and carried["simulated"] is False


# ---- what a value means, and the document as text


def test_fee_reads_as_a_percentage_and_in_basis_points():
    read = lambda name, value, kind="uint256": (readings.of({"name": name, "type": kind, "value": str(value)}) or {}).get("text")
    assert read("_new_fee", 2_000_000) == "0.02% · 2 bps" and read("admin_fee", 5 * 10**9) == "50% · 5000 bps", "a pool fee is a share of 1e10"
    assert read("fee", 6 * 10**15) == "0.6% · 60 bps", "the fee of a market is a share of 1e18, told by its size"
    assert read("_new_offpeg_fee_multiplier", 20 * 10**10) == "×20" and read("fee", 0) == "0%"
    assert read("_admin_percentage", 10**17) == "10% · 1000 bps" and read("percentage", 50) is None
    assert read("fee_gamma", 10**15) is None and read("_max_fee_per_gas", 10**9) is None and read("baseFee", 10**9) is None
    assert read("fee", 2 * 10**18) is None and read("fee", -5, "int256") is None and read("fees", [1], "uint256[]") is None


def test_gauge_type_is_named_by_the_documentation(monkeypatch):
    monkeypatch.setattr(readings, "gauge_types", lambda: {"5": "Ethereum (crypto pools)"})
    arg = {"name": "gauge_type", "type": "int128", "value": "5"}
    assert readings.of(arg, 1, readings.GAUGE_CONTROLLER) == {"text": "Ethereum (crypto pools)", "source": "curve"}
    assert readings.of(arg, 1, OTHER) is None and readings.of(arg, 10, readings.GAUGE_CONTROLLER) is None, "of the gauge controller alone"
    assert readings.of(dict(arg, value="99"), 1, readings.GAUGE_CONTROLLER) is None, "a type the documentation does not list"
    assert readings.of({"name": "", "type": "int128", "value": "5"}, 1, readings.GAUGE_CONTROLLER, "gauge_types")["text"] == "Ethereum (crypto pools)"
    assert readings.of(arg, 1, readings.GAUGE_CONTROLLER, remote=False) is None


def test_readings_are_written_into_a_document_and_leave_its_check_whole():
    doc = readings.annotate(document())
    fee = doc["actions"][0]["trace"]["decoded"]["args"][0]
    assert fee["name"] == "_fee" and fee["reading"] == {"text": "0.00000005% · 0.000005 bps", "base": "1e10", "source": "name"}
    assert doc["actions"][1]["broadcast"]["calls"][0]["decoded"]["args"][0]["reading"]["base"] == "1e10", "on the other chain too"
    assert verify(doc)["ok"] and "reading" not in readings.annotate(json.loads(json.dumps(doc).replace("_fee", "_amount")))["actions"][0]["trace"]["decoded"]["args"][0]


def test_library_derives_the_rows_again_as_the_page_does():
    good, other_script, other_row = document(), document(), document()
    assert verify(good) == {"ok": True, "rows": 3, "checks": verify(good)["checks"]} and len(verify(good)["checks"]) == 5
    other_script["actions"][0]["data"] = "0x" + set_fee(6).hex()
    other_script["actions"][0]["trace"] = _frame(frame(data=set_fee(6)), decoder(), 1)
    assert any("script" in c["text"] for c in verify(other_script)["checks"] if not c["ok"])
    other_row["actions"][0]["trace"]["decoded"]["args"][0]["value"] = "6"
    assert [c["text"] for c in verify(other_row)["checks"] if not c["ok"]][0] == "action 1: set_fee does not decode to the arguments shown"


def test_text_is_the_rows_of_the_page_indented_under_one_another():
    out = text.render(readings.annotate(document(vote_id=7)), view="script").splitlines()
    assert out[0].startswith("ownership 7 · created · 1 other chain") and out[1] == "  description  Set the fee <b>everywhere</b>.</script>"
    assert out[2] == "  check        ✓ rows match the script" and out[3].startswith("  script       0x") and out[4] == "  simulated    no: read from the script alone"
    assert out[5] == "  chains       Gnosis: not simulated, read from the script alone", "what each line about the vote tells stands before it"
    out = out[2:]
    assert out[4] == "  1 ETHEREUM  (0x409075…9968 => Fee setter).set_fee(_fee = 5 (0.00000005% · 0.000005 bps), _receiver = 0x000000…5678)"
    assert out[5] == "  2 ETHEREUM  (0x409075…9968 => 0x000000…5678).broadcast(_chain_id = 100, _messages = [1 call ↓])"
    assert out[6].startswith("    GNOSIS  ") and ".set_fee(" in out[6], "the call of the other chain stands under its broadcast"
    assert out[7] == "  addresses" and out[8] == f"    ETHEREUM  {TARGET}  Fee setter (label)"
    assert out[-1].startswith("    GNOSIS  0x"), "the text ends with the addresses, and holds nothing for an editor"
    assert "\033" not in "\n".join(out) and "\033[35mset_fee\033[0m" in text.render(document(), color=True)


def test_text_cuts_at_a_depth_and_tells_what_it_left_out():
    doc = document(vote_id=7)
    doc["actions"][0]["trace"]["calls"] = [_frame(frame(to=OTHER, data=set_fee()), decoder(), 1)]
    whole = text.render(doc, addresses=False).splitlines()
    assert any(line.startswith("    call  ") for line in whole)
    cut = text.render(doc, depth=1, addresses=False).splitlines()
    assert not any(line.startswith("    ") for line in cut) and cut[-2].endswith("  +1 row") and cut[-1].endswith("  +1 row")
    changed = text.render(doc, view="changes", addresses=False)
    assert "no storage written and no event" in changed


def test_text_tells_a_draft_how_it_is_created_and_refuses_what_does_not_match(capsys, tmp_path):
    doc = document()
    path = tmp_path / "draft.json"
    path.write_text(json.dumps(doc))
    assert "  to create    newVote on" in text.render(doc) and "no description pinned" in text.render(doc)
    assert text.main(["--calldata", str(path)]) == 0 and capsys.readouterr().out.strip() == doc["new_vote"]["data"]
    doc["actions"][0]["trace"]["decoded"]["args"][0]["value"] = "6"
    path.write_text(json.dumps(doc))
    assert text.main(["--calldata", str(path)]) == 1 and capsys.readouterr().out == ""
    assert "✗ rows do not match the script" in text.render(doc)
    assert text.main(["ownership:1", "--rpc", ""]) == 2, "a vote of the chain needs a node"


def raw_key(data: bytes) -> str:
    """The key IPFS gives bytes kept as one block: version 1, raw, sha2-256."""
    import base64, hashlib

    return "b" + base64.b32encode(b"\x01\x55\x12\x20" + hashlib.sha256(data).digest()).decode().lower().rstrip("=")


def test_a_key_names_a_document_and_bytes_it_does_not_name_are_passed_over(monkeypatch, capsys, tmp_path):
    doc = document()
    data = json.dumps(doc).encode()
    key = raw_key(data)
    assert share.is_key(key) and share.is_key("Qm" + "a" * 44) and not share.is_key("1541") and not share.is_key("vote.json")
    assert share.digest(key).hex() == __import__("hashlib").sha256(data).hexdigest() and share.digest("Qm" + "a" * 44) is None
    assert store.select([key, "7"]) == [("key", key), ("ownership", 7)]

    class Answer:
        def __init__(self, content):
            self.content = content

        def raise_for_status(self):
            pass

    asked = []
    monkeypatch.setattr(share.requests, "get", lambda url, timeout: asked.append(url) or Answer(b"{}" if "liar" in url else data))
    assert share.fetch(key, ("https://liar.example/ipfs/", "https://fair.example/ipfs/")) == doc, "the gateway that lies is passed over"
    assert asked == ["https://liar.example/ipfs/" + key, "https://fair.example/ipfs/" + key]
    with pytest.raises(AssertionError, match="other bytes"):
        share.fetch(key, ("https://liar.example/ipfs/",))
    monkeypatch.setattr(share, "GATEWAYS", ())
    monkeypatch.setenv("VOTE_TRACE_GATEWAYS", "https://fair.example/ipfs")
    assert text.main(["--color", "never", key]) == 0 and "newVote on" in capsys.readouterr().out, "a key is a vote to the command"

    monkeypatch.delenv("PINATA_JWT", raising=False)
    monkeypatch.chdir(tmp_path)  # no .env of a project here
    monkeypatch.setattr(names, "sourcify", lambda chain_id, address: NO_SOURCE)  # no verified source is asked here
    path = tmp_path / "draft.json"
    doc["new_vote"]["metadata"] = "ipfs:described"
    doc["new_vote"]["data"] = "0x" + new_vote_calldata(bytes.fromhex(doc["script"][2:]), "ipfs:described").hex()
    path.write_text(json.dumps(doc))
    assert text.main(["--pin", str(path)]) == 1 and "PINATA_JWT is not set" in capsys.readouterr().err
    monkeypatch.setenv("PINATA_JWT", "token")
    monkeypatch.setenv("VOTE_TRACE_SITE", "https://votes.example/")
    sent = {}

    class Pinned:
        ok = True

        def json(self):
            return {"IpfsHash": key}

    monkeypatch.setattr(share.requests, "post", lambda url, json, headers, timeout: sent.update(url=url, body=json, headers=headers) or Pinned())
    assert text.main(["--pin", str(path)]) == 0 and capsys.readouterr().out.split() == [key, "https://votes.example/#" + key]
    assert sent["body"]["pinataContent"] == facts(doc, nothing_public), "the facts are what is passed on"
    assert sent["headers"] == {"Authorization": "Bearer token"} and sent["body"]["pinataOptions"] == {"cidVersion": 1}
    doc["actions"][0]["trace"]["decoded"]["args"][0]["value"] = "6"
    path.write_text(json.dumps(doc))
    assert text.main(["--pin", str(path)]) == 1 and "do not match the script" in capsys.readouterr().err, "what does not check is not passed on"


# ---- the page's own reading of a document, run in Node where there is one

VIEWER = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "vote_trace", "viewer", "vote-trace.js")
node = pytest.mark.skipif(not shutil.which("node"), reason="needs Node")


def in_node(script, *documents):
    code = f"const V = require({json.dumps(VIEWER)}); const docs = JSON.parse(require('fs').readFileSync(0, 'utf8')); (async () => {{ {script} }})().then((out) => console.log(JSON.stringify(out)), (error) => {{ console.error(error); process.exit(1); }});"
    done = subprocess.run(["node", "-e", code], input=json.dumps(list(documents)), capture_output=True, text=True, timeout=60)
    assert done.returncode == 0, done.stderr
    return json.loads(done.stdout)


@node
def test_page_hashes_and_decodes_as_the_library_does():
    out = in_node("return [V.toHex(V.keccak256('')), V.selectorOf('newVote(bytes,string,bool,bool)'), V.decodeAbi(['uint256', '(address,bytes)[]'], docs[0])];",
                  "0x" + encode(["uint256", "(address,bytes)[]"], [100, [(TARGET, set_fee())]]).hex())
    assert out[0] == "0x" + keccak(b"").hex() and out[1] == "0x" + selector("newVote(bytes,string,bool,bool)").hex()
    assert out[2] == ["100", [[TARGET.lower(), "0x" + set_fee().hex()]]]


@node
def test_page_derives_the_rows_again_from_the_calldata():
    good, other_script, other_row = document(), document(), document()
    other_script["actions"][0]["data"] = "0x" + set_fee(6).hex()  # an action that is not in the script
    other_script["actions"][0]["trace"] = _frame(frame(data=set_fee(6)), decoder(), 1)
    other_row["actions"][0]["trace"]["decoded"]["args"][0]["value"] = "6"  # a row that shows another argument
    checks = in_node("return docs.map((d) => { const r = V.verify(d); return [r.ok, r.rows, r.checks.filter((c) => !c.ok).map((c) => c.text)]; });", good, other_script, other_row)
    assert checks[0][0] is True and checks[0][1] == 3, "two actions and the message of the broadcast"
    assert checks[1][0] is False and any("script" in text for text in checks[1][2])
    assert checks[2][0] is False and any("set_fee" in text for text in checks[2][2])


@node
def test_page_reads_a_document_of_the_first_schema():
    old = {
        "schema": 1, "dao": {"name": "ownership", "agent": OWNERSHIP.agent, "voting": OWNERSHIP.voting}, "description": "", "vote_id": 3,
        "script": "0x" + evm_script(OWNERSHIP.agent, [(TARGET, set_fee())]).hex(), "gas": 5, "chains": {"1": {"name": "Ethereum", "explorer": ""}},
        "labels": {"1": {TARGET.lower(): "Fee setter"}}, "unmatched": [],
        "actions": [{"to": TARGET, "value": "0", "data": "0x" + set_fee().hex(), "trace": {
            "from": OWNERSHIP.agent, "to": TARGET, "kind": "call", "value": "0", "gas": 21000, "failed": True, "revert": "no", "data": "0x" + set_fee().hex(),
            "selector": "0x" + selector("set_fee(uint256,address)").hex(), "function": "set_fee", "signature": "set_fee(uint256,address)",
            "args": [{"name": "_fee", "type": "uint256", "value": "5"}, {"name": "_receiver", "type": "address", "value": OTHER}], "calls": []}}],
    }
    out = in_node("const d = V.norm(docs[0]); return [d.actions[0].trace.type, d.actions[0].trace.revertReason, d.labels['1'], V.verify(d).ok, V.head(d).reverts];", old)
    assert out == ["CALL", "no", {TARGET.lower(): [{"name": "Fee setter", "source": "label"}]}, True, 1]


@node
def test_page_folds_what_a_vote_leaves_behind():
    doc = document()
    one, two = "0x" + word(1).hex(), "0x" + word(2).hex()
    doc["actions"][0]["trace"]["storage"] = [{"address": TARGET, "slot": one, "before": one, "after": two}]
    doc["actions"][1]["trace"]["storage"] = [{"address": TARGET, "slot": one, "before": two, "after": one}, {"address": TARGET, "slot": two, "before": one, "after": two}]
    out = in_node("return V.changes(docs[0]).map((g) => [g.chain, g.storage.map((s) => [s.slot, s.before, s.after])]);", doc)
    assert out == [["1", [[two, one, two]]]], "a slot written back to what it was is no change"


@node
def test_page_reads_a_script_with_no_document():
    doc = document(vote_id=7)
    signatures = {"0x" + selector(s).hex(): s for s in ("set_fee(uint256,address)", "broadcast(uint256,(address,bytes)[])")}
    code = """const d = docs[0], mine = V.fromScript(d.script, { dao: d.dao, signatures: docs[1], routes: docs[2], vote_id: 7 });
      const row = (f) => [f.to, f.input, f.decoded.function, f.decoded.args.map((a) => a.value)];
      return [mine.script_hash, mine.new_vote.data, V.verify(mine).ok, mine.actions.map((a) => row(a.trace)), mine.actions[1].broadcast.chain, mine.actions[1].broadcast.calls.map(row)];"""
    out = in_node(code, doc, signatures, {OTHER.lower(): 100})
    assert out[0] == doc["script_hash"] and out[1] == doc["new_vote"]["data"] and out[2] is True
    assert out[3][0] == [TARGET, "0x" + set_fee().hex(), "set_fee", ["5", OTHER]], "addresses are written with their checksum, as the library writes them"
    assert out[4] == 100 and out[5] == [[TARGET, "0x" + set_fee().hex(), "set_fee", ["5", OTHER]]]


def test_a_vote_is_read_from_its_file_and_a_list_tells_the_others_in_a_row(monkeypatch, tmp_path, capsys):
    monkeypatch.setenv("VOTE_TRACE_HOME", str(tmp_path))
    monkeypatch.delenv("RPC_URL", raising=False)
    monkeypatch.delenv("ETH_RPC_URL", raising=False)
    assert store.select(["7", "parameter:3", "5..6", "9..8", "a.json"]) == [
        ("ownership", 7), ("parameter", 3), ("ownership", 5), ("ownership", 6), ("ownership", 9), ("ownership", 8), "a.json",
    ]  # fmt: skip
    state = {"open": False, "executed": True, "start": 1, "snapshot": 1, "support_required": "1", "min_accept_quorum": "1", "yea": "2", "nay": "0", "voting_power": "3"}
    json.dump(document(7, state=state), open(store.path("ownership", 7), "w"))
    json.dump(document(), open(tmp_path / "draft.json", "w"))  # a file that is not a vote of the store
    assert store.cached() == [("ownership", 7)] and store.select([str(tmp_path)])[0].endswith(".json")
    assert store.load("ownership", 7)["vote_id"] == 7, "an executed vote needs no node"
    with pytest.raises(AssertionError, match="not traced yet"):
        store.load("ownership", 8)
    assert text.main(["--color", "never"]) == 0, "with no vote named: the list, here the votes that have a file"
    out = capsys.readouterr()
    assert out.out.startswith("ownership 7 · executed") and len(out.out.splitlines()) == 1 and "no node" in out.err
    assert text.main(["8"]) == 2 and "not traced yet" in capsys.readouterr().err
    stub = {"schema": 2, "stub": True, "vote_id": 8, "state": {**state, "executed": False, "open": True, "start": 2**40}, "actions": [], "dao": {"name": "ownership"}, "description": "Set\nit"}
    assert text.render(stub, document(7, state=state)).splitlines()[:2] == ["ownership 8 · open · not traced · Set", text.render(document(7, state=state)).splitlines()[0]]


@node
def test_page_reads_a_document_by_its_key_and_checks_the_bytes():
    doc = document()
    data = json.dumps(doc)
    key = raw_key(data.encode())
    script = """
      const seen = [];
      globalThis.fetch = async (url) => { seen.push(url); const body = url.includes('liar') ? '{}' : docs[1]; return { ok: true, status: 200, arrayBuffer: async () => new TextEncoder().encode(body).buffer }; };
      const key = docs[2], found = await V.fromKey(key, ['https://liar.example/ipfs/', 'https://fair.example/ipfs/']);
      let refused = '';
      try { await V.fromKey(key, ['https://liar.example/ipfs/']); } catch (error) { refused = error.message; }
      const other = await V.fromKey('Qm' + 'a'.repeat(44), ['https://fair.example/ipfs/']);
      return [V.isKey(key), V.isKey('1541'), V.keyDigest(key), found.checked, found.from, V.verify(V.norm(found.doc)).ok, found.json === docs[1], seen.length, refused.includes('other bytes'), other.checked];
    """
    digest = __import__("hashlib").sha256(data.encode()).hexdigest()
    assert in_node(script, doc, data, key) == [True, False, "0x" + digest, True, "fair.example", True, True, 4, True, False]


@node
def test_viewer_accepts_ipfs_links_but_only_uses_the_cid():
    key = raw_key(b"trace")
    links = [key, f"ipfs:{key}", f"ipfs://{key}", f"https://gateway.example/ipfs/{key}?download=1"]
    invalid = ["ipfs:", "ipfs://bad", f"ipfs://{key}/other.json", '{"text":"ipfs:example"}']
    assert in_node("return docs.map(V.parseKey);", *links, *invalid) == [key] * len(links) + [None] * len(invalid)


@node
def test_viewer_distinguishes_a_vote_description_from_its_trace():
    script = """
      try { V.norm(docs[0]); } catch (error) { return error.message; }
    """
    message = in_node(script, {"text": "Update oracles"})
    assert "description" in message and "vote-trace --pin" in message


@node
def test_vote_summary_keeps_remote_actions_and_nested_effects_without_the_call_tree():
    doc = document()
    read = dict(doc["actions"][0]["trace"], type="STATICCALL", output="0xdeadbeef")
    write = {"address": TARGET, "slot": "0x01", "before": "0x01", "after": "0x02"}
    log = {"address": TARGET, "topics": ["0x12"], "data": "0x34"}
    doc["actions"][0]["trace"]["calls"] = [
        read, dict(read, error="reverted", revertReason="bad price"),
        dict(read, type="CALL", storage=[write], logs=[log]),
    ]
    out = in_node("return V.voteSummary(docs[0]);", doc)
    assert out["script_matches"] and out["script_hash"] == doc["script_hash"]
    assert out["actions"][0]["args"][0]["value"] == "5"
    remote = out["actions"][1]["broadcast"]
    assert remote["chain"] == 100 and remote["calls"][0]["simulated"] is False
    assert remote["calls"][0]["signature"] == "set_fee(uint256,address)"
    assert out["changes"][0]["storage"] == [{"slot": "0x01", "before": "0x01", "after": "0x02"}]
    assert out["changes"][0]["logs"] == [log]
    assert out["errors"][0]["reason"] == "bad price"
    assert "0xdeadbeef" not in json.dumps(out) and "new_vote" not in out and "script" not in out


@node
def test_vote_summary_keeps_raw_data_when_decoding_is_unreliable():
    doc = document()
    del doc["actions"][0]["trace"]["decoded"]
    out = in_node("return V.voteSummary(docs[0]);", doc)
    assert not out["script_matches"]
    assert out["actions"][0]["input"] == doc["actions"][0]["data"]
    assert out["script"] == doc["script"]


# ---- the facts of a vote: what is passed on, read into a document by whoever opens it


def hexword(value):
    return "0x" + word(value).hex()


CHECKS = '''setter = at("0x0000000000000000000000000000000000001234")

with vote(OWNERSHIP, "Set the fee everywhere."):
    setter.set_fee(5, "0x0000000000000000000000000000000000005678")
    assert setter.fee() == 5'''


def checked(**more):
    """A document of a vote that was written as a script."""
    return document(debug=CHECKS, **more)


def nothing_public(chain_id, address):
    return set()


def test_facts_are_the_call_the_checks_of_its_author_and_what_no_source_tells():
    doc = checked()
    told = facts(doc, nothing_public)
    assert told["schema"] == 3 and told["dao"] == "ownership", "a DAO of Curve is named: a reader knows its contracts"
    assert told["new_vote"] == {"to": OWNERSHIP.voting, "data": doc["new_vote"]["data"]}
    assert not {"actions", "script", "labels", "chains"} & set(told), "what the call tells is not written again"
    assert told["debug"] == CHECKS, "the vote as its author wrote it"
    assert told["names"] == {"1": {TARGET.lower(): "Fee setter"}}
    assert told["functions"] == [
        {"signature": "set_fee(uint256,address)", "names": ["_fee", "_receiver"]},
        {"signature": "broadcast(uint256,(address,bytes)[])", "names": ["_chain_id", "_messages"]},
    ]
    assert "routes" not in told, "the broadcast names its chain"
    named = facts(doc, lambda chain_id, address: {"0x" + selector("set_fee(uint256,address)").hex()} if address == TARGET else set())
    assert [f["signature"] for f in named["functions"]] == ["broadcast(uint256,(address,bytes)[])"], "what a verified source names is left to it"
    assert len(json.dumps(told)) < len(json.dumps(doc)) / 2


@node
def test_page_reads_the_facts_of_a_vote_back_into_the_rows_of_its_document():
    doc = checked()
    told = facts(doc, nothing_public)
    script = """
      const view = V.fromFacts(docs[1]), was = V.norm(docs[0]);
      const rows = (d) => JSON.stringify(d.actions.map((a) => [a.to, a.data, a.trace.decoded.signature, a.trace.decoded.args, (a.broadcast || {}).chain,
        ((a.broadcast || {}).calls || []).map((c) => [c.to, c.input, c.decoded.args])])).toLowerCase();
      return [V.verify(view).ok, rows(view) === rows(was), view.script, view.labels['1'], V.changes(view), view.debug, view.chains];
    """
    ok, same, read_script, labels, changes, checks, chains = in_node(script, doc, told)
    assert ok and same and read_script == doc["script"]
    assert labels[OWNERSHIP.agent.lower()] == [{"name": "Agent (ownership)", "source": "label"}]
    assert labels[TARGET.lower()] == [{"name": "Fee setter", "source": "document"}], "a name of the document is told as such"
    assert changes == [], "nothing is told of storage and events until the vote is run"
    assert checks == CHECKS and chains["100"]["name"] == "Gnosis"


@node
def test_page_knows_the_daos_and_the_chains_the_library_knows():
    daos, chains, docs_chains = in_node("return [V.DAOS, V.CHAINS, V.DOCS_CHAINS];")
    assert daos == {name: {"agent": dao.agent, "voting": dao.voting} for name, dao in (("ownership", OWNERSHIP), ("parameter", PARAMETER))}
    assert chains == {str(chain_id): list(known) for chain_id, known in CHAINS.items()}
    assert docs_chains == CHAIN_IDS


# The code a simulation puts in place of the voting contract. i: where the next call of the script starts.
RUNNER = """
    PUSH1 4
loop:
    JUMPDEST DUP1 CALLDATASIZE GT ISZERO PUSH1 @done JUMPI
    DUP1 CALLDATALOAD PUSH1 96 SHR
    DUP2 PUSH1 20 ADD CALLDATALOAD PUSH1 224 SHR
    DUP1 DUP4 PUSH1 24 ADD PUSH1 0 CALLDATACOPY
    PUSH1 0 PUSH1 0 DUP3 PUSH1 0 PUSH1 0 DUP7 GAS CALL
    ISZERO PUSH1 @fail JUMPI
    SWAP1 POP ADD PUSH1 24 ADD PUSH1 @loop JUMP
done:
    JUMPDEST STOP
fail:
    JUMPDEST RETURNDATASIZE PUSH1 0 PUSH1 0 RETURNDATACOPY RETURNDATASIZE PUSH1 0 REVERT
"""
OPCODES = {
    "STOP": 0x00, "ADD": 0x01, "GT": 0x11, "ISZERO": 0x15, "SHR": 0x1C, "CALLDATALOAD": 0x35, "CALLDATASIZE": 0x36,
    "CALLDATACOPY": 0x37, "RETURNDATASIZE": 0x3D, "RETURNDATACOPY": 0x3E, "POP": 0x50, "JUMP": 0x56, "JUMPI": 0x57,
    "GAS": 0x5A, "JUMPDEST": 0x5B, "PUSH1": 0x60, "DUP1": 0x80, "DUP2": 0x81, "DUP3": 0x82, "DUP4": 0x83, "DUP7": 0x86,
    "SWAP1": 0x90, "CALL": 0xF1, "REVERT": 0xFD,
}  # fmt: skip


def assemble(source: str) -> bytes:
    labels, code = {}, []
    for token in source.split():
        if token.endswith(":"):
            labels[token[:-1]] = len(code)
        else:
            code.append(token)
    return bytes(OPCODES[t] if t in OPCODES else labels[t[1:]] if t.startswith("@") else int(t) for t in code)


@node
def test_runner_of_the_page_is_this_assembly():
    assert in_node("return V.RUNNER;") == "0x" + assemble(RUNNER).hex()


def test_runner_makes_the_calls_of_a_script_in_turn_and_reverts_with_the_reason_of_one_that_fails():
    import boa

    source = "x: public(uint256)\ncalls: public(uint256)\n\n@external\ndef set(v: uint256):\n    assert v != 0, 'zero'\n    self.calls += 1\n    self.x = v * self.calls\n"
    target, runner = boa.loads(source), boa.env.generate_address()
    boa.env.set_code(runner, assemble(RUNNER))
    call = lambda v: bytes.fromhex(target.address[2:]) + (36).to_bytes(4, "big") + selector("set(uint256)") + encode(["uint256"], [v])
    boa.env.raw_call(runner, data=bytes.fromhex("00000001") + call(3) + call(4))
    assert (target.calls(), target.x()) == (2, 8)
    with pytest.raises(Exception) as failed:
        boa.env.raw_call(runner, data=bytes.fromhex("00000001") + call(5) + call(0))
    assert b"zero" in failed.value.args[0] and target.calls() == 2, "the reason of the call that failed, and nothing left of the call before it"


@node
def test_a_run_on_a_node_gives_the_calls_the_events_and_the_storage():
    told = facts(checked(), nothing_public)
    action = "0x" + set_fee().hex()
    inner = {"type": "CALL", "from": TARGET, "to": OTHER, "input": "0x", "logs": [{"address": OTHER, "topics": [hexword(9)], "data": "0x", "position": "0x0"}]}
    made = {"type": "CALL", "from": OWNERSHIP.agent.lower(), "to": TARGET, "input": action, "gasUsed": "0x10", "calls": [inner],
            "logs": [{"address": TARGET, "topics": [hexword(7)], "data": "0x01", "position": "0x1"}]}  # emitted after its one call
    top = {"type": "CALL", "from": OWNERSHIP.agent, "to": OWNERSHIP.voting, "input": "0x", "gasUsed": "0x99",
           "calls": [{"type": "CALL", "from": OWNERSHIP.voting, "to": OWNERSHIP.agent, "input": "0x", "calls": [made]}]}
    diff = {"pre": {TARGET.lower(): {"storage": {hexword(0): hexword(0)}}},
            "post": {TARGET.lower(): {"storage": {hexword(0): hexword(5)}}, OTHER.lower(): {"storage": {hexword(1): hexword(3)}}}}
    script = """
      const asked = [];
      globalThis.fetch = async (url, init) => {
        const { method, params } = JSON.parse(init.body);
        asked.push([url, method, params]);
        const result = method === 'eth_getBlockByNumber' ? { number: '0x5', timestamp: '0x3e8' } : method === 'eth_call' ? '0x' + (604800).toString(16).padStart(64, '0')
          : params[params.length - 1].tracer === 'callTracer' ? docs[1] : docs[2];
        return { json: async () => ({ result }) };
      };
      const view = V.fromFacts(docs[0]), seen = V.fromFacts(docs[0], {}, await V.run(view, 'http://node.example'));
      const done = V.fromFacts(Object.assign({}, docs[0], { vote_id: 7, executed: { tx: '0xabc', block: 9 } }));
      const before = asked.length, traced = V.fromFacts(done.facts, {}, await V.run(done, 'http://node.example'));
      return [asked, seen, view.script, traced.ran, asked.slice(before).map((a) => a[1]), V.RUNNER];
    """
    asked, seen, vote_script, traced, methods, runner = in_node(script, told, top, diff)
    assert [a[1] for a in asked[:4]] == ["eth_getBlockByNumber", "eth_call", "debug_traceCall", "debug_traceCall"] and asked[0][2][0] == "latest"
    call, block, config = asked[2][2]
    assert call["to"] == OWNERSHIP.voting and call["data"] == vote_script and block == "0x5", "the script itself, run from the voting contract"
    assert config["stateOverrides"] == {OWNERSHIP.voting: {"code": runner}}
    assert config["blockOverrides"] == {"time": hex(1000 + 604800), "number": hex(5 + 604800 // 12)}, "after the voting time"
    trace = seen["actions"][0]["trace"]
    assert trace["decoded"]["function"] == "set_fee" and "simulated" not in trace and trace["calls"][0]["to"] == OTHER
    assert (trace["calls"][0]["logs"][0]["position"], trace["logs"][0]["position"]) == ("0x0", "0x1"), "logs in the order they were emitted"
    assert seen["simulation"] == {"chain": 1, "block": 5, "timestamp": 1000} and seen["gasUsed"] == "0x99"
    assert seen["ran"] == {"tx": None, "error": ""}
    assert {s["address"].lower(): (s["before"], s["after"]) for s in seen["slots"]} == {TARGET.lower(): (hexword(0), hexword(5)), OTHER.lower(): (hexword(0), hexword(3))}
    assert methods == ["debug_traceTransaction", "debug_traceTransaction"] and traced["tx"] == "0xabc", "an executed vote: its own transaction"


@node
def test_tenderly_is_given_the_whole_vote_or_the_transaction_that_executed_it():
    from urllib.parse import parse_qs, urlparse

    doc = checked()
    script = """
      const view = V.fromFacts(docs[0]), done = V.fromFacts(Object.assign({}, docs[0], { vote_id: 7, executed: { tx: '0xabc', block: 9 } }));
      return [V.tenderly(view), V.tenderly(done), V.RUNNER];
    """
    links, done, runner = in_node(script, facts(doc, nothing_public))
    assert [one["label"] for one in links] == ["the whole vote"] and done == [{"label": "the transaction", "url": "https://dashboard.tenderly.co/tx/mainnet/0xabc"}]
    url = urlparse(links[0]["url"])
    query = {key: value[0] for key, value in parse_qs(url.query).items()}
    assert url.netloc == "dashboard.tenderly.co" and url.path == "/simulator/new" and query["network"] == "1"
    assert query["contractAddress"] == OWNERSHIP.voting.lower() and query["rawFunctionInput"] == doc["script"]
    assert json.loads(query["stateOverrides"]) == {OWNERSHIP.voting.lower(): {"code": runner}}


def test_library_reads_facts_with_no_node_as_calls_told_by_their_calldata(monkeypatch, capsys, tmp_path):
    from vote_trace import read, record

    monkeypatch.setattr(names, "sourcify", lambda chain_id, address: NO_SOURCE)
    monkeypatch.setattr(names, "lookup", lambda *args, **kwargs: [])
    monkeypatch.setattr(record, "lookup_signatures", lambda selectors: {})
    monkeypatch.delenv("RPC_URL", raising=False)
    monkeypatch.delenv("ETH_RPC_URL", raising=False)
    told = facts(checked(), nothing_public)
    view = read.from_facts(told)
    assert verify(view)["ok"] and view["script"] == checked()["script"]
    first = view["actions"][0]["trace"]
    assert first["decoded"]["function"] == "set_fee" and first["simulated"] is False, "named by the functions of the facts, and not simulated"
    assert view["labels"]["1"][TARGET.lower()][0]["name"] == "Fee setter" and view["actions"][1]["broadcast"]["chain"] == 100
    assert facts(view, nothing_public) == told, "the facts are kept as they came"
    path = tmp_path / "vote.json"
    path.write_text(json.dumps(told))
    assert text.main([str(path), "--color", "never"]) == 0
    assert "set_fee" in capsys.readouterr().out


# ---- a vote written as a script


def test_form_of_a_vote_is_one_vote_of_the_library_with_calls_and_checks_and_nothing_else():
    from vote_trace import write

    assert write.style(CHECKS) == []
    one = lambda body, before="": f'{before}with vote(OWNERSHIP, "A vote."):\n    {body}'
    told = lambda source: " ".join(write.style(source))
    assert write.style(one("assert 1")) == [] and write.style(one("with xvote(FRAXTAL, FRAXTAL.rpc):\n        assert 1")) == []
    assert "a file is one vote" in told("x = 1\nassert x") and "a file is one vote" in told(one("assert 1") + "\n" + one("assert 2"))
    assert "a file is one vote" in told("for dao in (OWNERSHIP, PARAMETER):\n    with vote(dao, 'A vote.'):\n        assert 1")
    assert "nothing is checked" in told(one("x = 1"))
    assert "line 1: no Import" in told(one("assert os", "import os\n"))
    assert "no FunctionDef" in told(one("assert f", "def f():\n    pass\n")) and "no While" in told(one("while True:\n        assert 1"))
    assert "leading underscore" in told(one("assert at.__globals__")) and "line 2" in told(one("assert ("))
    assert "no address of a node" in told(one('with xvote(FRAXTAL, "https://node.example/key"):\n        assert 1'))


def test_vote_is_written_with_the_names_of_the_library_and_names_no_node():
    from vote_trace import write
    from voting.xgov import chains

    names_ = write._names({252: "http://fraxtal.example"})
    assert {"xvote", "vote_test", "OWNERSHIP", "PARAMETER", "abi", "boa", "at", "data", "FRAXTAL", "ARBITRUM"} <= set(names_)
    assert names_["FRAXTAL"].rpc == "http://fraxtal.example" and names_["FRAXTAL"].broadcaster is chains.FRAXTAL.broadcaster
    assert names_["ARBITRUM"] == chains.ARBITRUM and chains.FRAXTAL.rpc != "http://fraxtal.example", "the library's own where none is given"


def test_functions_of_a_contract_with_no_source_are_written_as_signatures():
    from vote_trace import write

    assert write._function("set_fee(uint256,address)") == {
        "type": "function", "name": "set_fee", "stateMutability": "nonpayable", "outputs": [],
        "inputs": [{"name": "", "type": "uint256"}, {"name": "", "type": "address"}],
    }  # fmt: skip
    read = write._function("route(uint256, (address,bytes)[]) view -> uint256, bool")
    assert read["stateMutability"] == "view" and [o["type"] for o in read["outputs"]] == ["uint256", "bool"]
    assert read["inputs"][1] == {"name": "", "type": "tuple[]", "components": [{"name": "", "type": "address"}, {"name": "", "type": "bytes"}]}


def test_script_of_a_vote_is_run_with_its_checks_and_held_against_the_vote(monkeypatch):
    import boa
    from contextlib import contextmanager
    from vote_trace import write

    source = "fee: public(uint256)\nowner: address\n\n@deploy\ndef __init__(owner: address):\n    self.owner = owner\n\n@external\ndef set_fee(fee: uint256):\n    assert msg.sender == self.owner, 'agent only'\n    self.fee = fee\n"
    target = boa.loads(source, OWNERSHIP.agent)
    made, described = [], []

    @contextmanager
    def vote(dao, description):  # the calls are made by the agent, as in a vote; nothing of mainnet is here to create one on
        described.append(description)
        class Recorded:
            resolve = lambda self: None
            trace = lambda self: {"script": "0x" + b"".join(made).hex(), "description": description, "new_vote": {"to": dao.voting}}

        with boa.env.anchor(), boa.env.prank(dao.agent):  # a vote leaves the fork as it was
            yield Recorded()

    monkeypatch.setattr(write, "vote", vote)
    monkeypatch.setattr(boa, "fork", lambda url, **more: None)
    written = f'''setter = at("{target.address}", "set_fee(uint256)", "fee() view -> uint256")

with vote(OWNERSHIP, "Set the fee to five."):
    assert setter.fee() == 0
    setter.set_fee(5)
    assert setter.fee() == 5 and data(setter.set_fee, 6) == bytes.fromhex("{(selector("set_fee(uint256)") + encode(["uint256"], [6])).hex()}")'''
    view = write.run(written, "http://node.example")
    assert view["debug"] == written and described == ["Set the fee to five."] and target.fee() == 0
    with pytest.raises(AssertionError, match="line 6: assert setter.fee\\(\\) == 5 .*\n  the check does not hold"):
        write.run(written.replace("setter.set_fee(5)", "setter.set_fee(4)"), "http://node.example")
    with pytest.raises(AssertionError, match="line 5: setter.set_fee\\(5\\)\n  reverts in set_fee.*agent only"):
        write.run(written.replace("OWNERSHIP", "PARAMETER"), "http://node.example")  # made by the agent of the DAO it names
    with pytest.raises(AssertionError, match="line 3: with vote.*\n  a vote tells what it is for"):
        write.run(written.replace('"Set the fee to five."', '" "'), "http://node.example")
    monkeypatch.setattr(write, "fetch_abi", lambda chain_id, address: [])
    with pytest.raises(AssertionError, match="line 1: setter = at.*\n  0x.* has no verified source on chain 1: name its functions"):
        write.run(written.replace(', "set_fee(uint256)", "fee() view -> uint256")', ")"), "http://node.example")
    with pytest.raises(AssertionError, match="not in the form of a vote"):
        write.run("import os\n" + written, "http://node.example")
    doc = {"new_vote": {"to": OWNERSHIP.voting}, "script": "0x", "debug": written}
    write.same(doc, "http://node.example")
    with pytest.raises(AssertionError, match="of another DAO"):
        write.same({**doc, "new_vote": {"to": PARAMETER.voting}}, "http://node.example")
    with pytest.raises(AssertionError, match="other calls than the vote"):
        write.same({**doc, "script": "0x01"}, "http://node.example")
    with pytest.raises(AssertionError, match="carries no script"):
        write.same({"script": "0x"}, "http://node.example")


def test_command_checks_a_vote_file_gives_its_facts_and_checks_the_facts_again(monkeypatch, capsys, tmp_path):
    from vote_trace import write

    monkeypatch.setattr(names, "sourcify", lambda chain_id, address: NO_SOURCE)
    ran = []
    monkeypatch.setattr(write, "run", lambda source, rpc, rpcs=None: ran.append((source, rpc)) or document(debug=source))
    file = tmp_path / "vote.py"
    file.write_text(CHECKS)
    assert text.main([str(file), "--facts", "--rpc", "http://node.example"]) == 0
    told = json.loads(capsys.readouterr().out)
    assert told["debug"] == CHECKS and told["schema"] == 3 and ran == [(CHECKS, "http://node.example")]
    monkeypatch.delenv("RPC_URL", raising=False)
    assert text.main([str(file), "--facts"]) == 2 and "run on a fork" in capsys.readouterr().err, "a vote file is not passed on unchecked"

    kept = tmp_path / "vote.json"
    kept.write_text(json.dumps(told))
    assert text.main([str(kept), "--check"]) == 1 and "give a node" in capsys.readouterr().err
    monkeypatch.setattr(write, "run", lambda source, rpc, rpcs=None: {"script": checked()["script"], "new_vote": checked()["new_vote"]})
    assert text.main([str(kept), "--check", "--rpc", "http://node.example"]) == 0 and "its checks hold" in capsys.readouterr().out
    monkeypatch.setattr(write, "run", lambda source, rpc, rpcs=None: {"script": "0x00000001", "new_vote": checked()["new_vote"]})
    assert text.main([str(kept), "--check", "--rpc", "http://node.example"]) == 1 and "other calls than the vote" in capsys.readouterr().err
    kept.write_text(json.dumps({"text": "not a vote"}))
    assert text.main([str(kept)]) == 2 and "not a vote" in capsys.readouterr().err
