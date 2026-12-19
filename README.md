# Curve DAO Voting Toolkit

A Python package for creating and simulating Curve DAO governance votes.

---

## Features

- **Context Manager Voting:** Use `vote()` context manager to automatically capture contract interactions
- **Simulation & Live Voting:** Fork mainnet for testing or create actual governance proposals
- **IPFS Integration:** Automatic vote description pinning via Pinata

---

## Installation

```sh
git clone <your-repo-url>
cd curve-voting-lib
uv sync
uv run python -m pip install -e .
```

---

## Configuration

Set environment variables:

```env
RPC_URL=your_rpc_url
PINATA_JWT=your_pinata_jwt_token
```

---

## Usage

Scripts can be run using `uv run`:

```sh
uv run scripts/gauges/add_gauge.py
```

### Basic Example

```python
import os
import boa
from voting import vote, abi, OWNERSHIP, BrowserEnv
from eth_utils import keccak

RPC_URL = os.getenv("RPC_URL")
boa.fork(RPC_URL)
factory = abi.twocrypto_ng_mainnet_factory.at("0x98EE851a00abeE0d95D08cF4CA2BdCE32aeaAF7F")


with vote(
    OWNERSHIP,
    "[twocrypto] Add implementations for donations-enabled pools (yb, fx, etc)",
    live=BrowserEnv(),
):

    factory.set_pool_implementation(
        donations_pool:="0xbab4CA419DF4e9ED96435823990C64deAD976a9F",
        donations_hash:=int.from_bytes(keccak(b'donations'), 'big')
    )

    assert factory.pool_implementations(donations_hash) == donations_pool
```

### What a vote calls

Every vote is also recorded as a call trace: its actions on Ethereum, under each broadcast the calls the agent makes
on the destination chain, and under every call its inner calls, decoded.

```sh
# a script needs no change: the trace of each vote it builds, as vote.json and vote.html
VOTE_TRACE_DIR=out uv run scripts/gauges/add_gauge.py

# a vote that is on chain already
uv run python -m voting.trace ownership 1541 $RPC_URL out

# the page of traces written before
uv run python -m voting.preview out/a.json out/b.json > votes.html
```

In a script, `with vote(...) as recorded:` gives the same: `recorded.save("vote.json")`, `recorded.preview("vote.html")`,
`recorded.label(address, "name")`. The JSON document (`voting/trace.py`, `schema` 1) is the interface: `voting.preview`
is the page of the library, and another interface draws the same document in its own style.

The page reads as a transaction trace does: a row for every call, `(who => whom).function(arguments)`. A vote is
one row, the call of `executeVote` (of `newVote`, with its calldata to copy, while the vote is not created), so
many votes make one list. Under a vote stand its actions, each marked with the chain it runs on: under a broadcast
the calls of the other chain, under a call that hands calldata on (`execute` of an owner proxy) the call it
carries. All of that is read from the script alone. Contracts are named by their verified source on Sourcify.

One level deeper are the inner calls and the gas that `boa` records in the simulation, folded. Storage and events
are left to the tools made for transactions: an executed vote shows its transaction, with links to Tenderly and
Phalcon.

### Available Scripts

```sh
# Add gauge
uv run scripts/gauges/add_gauge.py
# or
python scripts/gauges/add_gauge.py

# Set pool implementation
uv run scripts/twocrypto-ng/set_implementation.py
# or
python scripts/twocrypto-ng/set_implementation.py
```
