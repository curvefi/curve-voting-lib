# /// script
# requires-python = "==3.14.10"
# dependencies = [
#   "titanoboa==0.2.8", "vyper==0.4.3", "py-evm==0.12.1b1",
#   "eth-abi==5.2.0", "eth-utils==5.3.0",
# ]
# [tool.uv]
# override-dependencies = ["mkdocs-material==9.8.1"]
# ///
"""Run with uv run --script vote-debug.py and an Ethereum archive RPC in RPC_URL.

Local fork only. Replays the agent's Ethereum calls, including sends to bridges.
Governance permissions and delivery on other chains are outside this replay.
"""

import os

import boa
from eth_abi import encode
from eth_utils import keccak


def script_hash(agent, actions):
    script = bytearray.fromhex("00000001")
    selector = keccak(text="execute(address,uint256,bytes)")[:4]
    for action in actions:
        data = bytes.fromhex(action["data"][2:])
        call = selector + encode(["address", "uint256", "bytes"], [action["to"], int(action["value"]), data])
        script.extend(bytes.fromhex(agent[2:]) + len(call).to_bytes(4, "big") + call)
    return "0x" + keccak(bytes(script)).hex()


def check_storage(slots, phase):
    for slot in slots:
        address, key = slot["address"], slot["slot"]
        actual = boa.env.get_storage(address, int(key, 16))
        expected = int(slot[phase], 16)
        assert actual == expected, (
            f"{phase} {address} {slot['name']} [{key}]: expected {expected:#x}, got {actual:#x}"
        )


def replay(plan):
    if not __debug__:
        raise RuntimeError("Run without -O so that assertions are enabled.")
    if not os.getenv("RPC_URL"):
        raise SystemExit("Set RPC_URL to an Ethereum archive RPC endpoint.")
    agent = plan["agent"]
    assert script_hash(agent, plan["actions"]) == plan["hash"], "actions do not match the vote script"
    with boa.fork(os.environ["RPC_URL"], block_identifier=plan["block"]), boa.env.anchor():
        assert boa.env.evm.patch.chain_id == 1, "expected Ethereum mainnet"
        assert boa.env.evm.patch.block_number == plan["block"], "wrong fork block"
        assert boa.env.timestamp == plan["timestamp"], "wrong fork timestamp"
        print(f"Ethereum fork at {plan['block']}. Destination chains are not replayed.")
        if plan["advance_vote_time"]:
            # The library simulates execution after the voting period, on the same fork.
            period = boa.env.raw_call(plan["voting"], data=keccak(text="voteTime()")[:4]).output
            assert len(period) == 32 and int.from_bytes(period), "missing voteTime()"
            boa.env.time_travel(seconds=int.from_bytes(period))

        check_storage(plan["slots"], "before")
        for number, action in enumerate(plan["actions"], 1):
            print(f"{number}. {action['call']} at {action['to']}")
            result = boa.env.raw_call(
                action["to"], sender=agent, value=int(action["value"]), data=bytes.fromhex(action["data"][2:])
            )
            events = [
                ["0x" + address.hex(), [hex(topic) for topic in topics], "0x" + data.hex()]
                for address, topics, data in result.get_log_entries()
            ]
            assert events == action["events"], f"action {number}: emitted events differ from the trace"
            # Add per-action checks here. For example, inspect result.output or set a breakpoint().
        check_storage(plan["slots"], "after")
        # Add final invariants here, while the fork still contains the effects of the vote.
        print(f"OK: {len(plan['actions'])} actions, {len(plan['slots'])} changed storage slots")


# The viewer inserts data only. Custom Python checks belong in replay() above.
PLAN = {}

if __name__ == "__main__":
    replay(PLAN)
