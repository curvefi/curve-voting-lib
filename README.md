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
on the destination chain, and under every call its inner calls with the events they emit and the storage they write.

```sh
# a script needs no change: the trace of each vote it builds, as vote.json, vote.html and vote.txt
VOTE_TRACE_DIR=out uv run scripts/gauges/add_gauge.py

# a vote that is on chain already (an executed one is replayed on the block before its execution)
uv run python -m vote_trace.read ownership 1541 $RPC_URL out

# one page of traces written before; --serve puts it on localhost, where a browser wallet can send newVote
uv run python -m vote_trace.viewer.preview out/a.json out/b.json > votes.html
uv run python -m vote_trace.viewer.preview --serve out/a.json
# a list for a static host: index.html, and a JSON per vote that is loaded when the vote is opened
uv run python -m vote_trace.viewer.preview --site public out/*.json

# the same rows as text, in the terminal
uv run vote-trace out/a.json                    # every call; --script and --changes are the other views
uv run vote-trace --depth 2 out/a.json | less -R
uv run vote-trace --vim out/                    # walk the drafts of a directory in vim as a tree: <CR> opens a row
uv run vote-trace                               # the latest votes, a row each (RPC_URL, or --rpc)
uv run vote-trace 1541                          # a vote by its number: traced once, read from its file afterwards
uv run vote-trace --vim                         # the latest votes in vim: <CR> on one traces it if it was not yet
uv run vote-trace --page out/a.json             # the page in the browser, on localhost: the button that sends newVote
uv run vote-trace --calldata out/a.json         # the calldata of newVote alone, for another tool to send
uv run vote-trace --pin out/a.json              # the document on IPFS (PINATA_JWT): prints its key, to pass on
uv run vote-trace --page bafkrei...             # a key is a vote to every command: the document is read from IPFS
```

In a script, `with vote(...) as recorded:` gives the same: `recorded.save("vote.json")`, `recorded.preview("vote.html")`,
`recorded.label(address, "name")`, and `recorded.pin()` to pin the description so that the calldata of `newVote` in
the document is the one to send (`VOTE_TRACE_PIN=1` does it for every vote written to `VOTE_TRACE_DIR`).

The code is in two packages. `voting/` builds votes: the contracts, the chains, `vote()` and `xvote()`.
`vote_trace/` is everything about what a vote does, as data, and about showing it:

```
vote_trace/
  document.py   the document: its format, the script, the decoder, the check (verify)
  names.py      names of the addresses, from the lists of Curve and the explorers
  readings.py   how a value reads: a fee as a percentage, a gauge type by its name
  record.py     a vote being built, recorded (vote() of voting yields the recorder)
  read.py       a vote that is on chain, read and simulated
  store.py      documents kept on disk (~/.cache/curve-voting-lib/votes, or VOTE_TRACE_HOME), the list of votes
  share.py      a document under a key (its IPFS hash): pin, fetch, check
  viewer/       text.py (the vote-trace command, vim), preview.py and vote-trace.js (the browser)
```

`voting` knows of it at one point: `vote()` enters `vote_trace.record.recording` and yields its recorder. Showing a document loads neither `voting`
nor `boa`; `record` and `read` simulate, and load both.

**The document** (`vote_trace/document.py`, `schema` 2) is the interface. A call in it is written as the `callTracer` of a
node writes it (`type`, `from`, `to`, `input`, `output`, `gas`, `gasUsed`, `value`, `error`, `calls`, `logs`), so the
answer of `debug_traceCall` is a call of the document as it is, and tools that read such traces read these. The
library adds keys of its own: `decoded` (function, arguments, returned values; the event of a log), `storage` (the
slots a call writes: value before and after, and the variable where the verified source gives a layout), `carries`
(the call that calldata hands on, as `execute(target, data)` of an owner proxy does), and `reading` on an argument
whose value means more than its digits (`vote_trace/readings.py`): a fee as `0.02% · 2 bps`, the type of a gauge by its
name in the Curve documentation, each with the source of the reading. Around the calls: `actions`
(each with its `trace`, and `broadcast` with the calls of the other chain), `script`, `new_vote` (the calldata that
creates the vote), `state`, `created`, `executed`, `chains`, and `labels`.

**Names** (`vote_trace/names.py`) are kept with their source, the most trusted first, so a reader can tell a name written
by hand from one a verified source gives: the script itself, the deployments list of the Curve documentation, pools and
gauges of the Curve API, the symbol a token answers with, Sourcify (the implementation of a proxy too), then Etherscan
(`ETHERSCAN_API_KEY`) and Blockscout for what nothing else names. Only chain ids and addresses are sent.

**The page** (`vote_trace/viewer/vote-trace.js`, no dependencies) draws documents in the browser; `vote_trace.viewer.preview` puts
them into one file. It reads as a transaction trace does: a row for every call, `(who => whom).function(arguments)`.
A vote is one row, the call of `executeVote` (of `newVote` while it is not created), so many votes make one list.
Three views: *Script* is what the script alone says, *Trace* adds every call of the simulation with events and
storage, *Changes* is what the vote leaves behind by contract. Every name, number and function can be clicked for
what is behind it. The page checks itself: `VoteTrace.verify` builds the script again from the actions and decodes
every row again from its calldata, in the browser, so what is shown is what would be signed. A vote that is not
created has a button that sends `newVote` from the wallet; one that passed, `executeVote`.

**Review and replay.** *Copy JSON* copies a compact summary of actions, effects and errors. Keep the original
trace or its IPFS CID for replay. *Debug .py* opens, on the page itself, the script that replays a verified trace on an Ethereum
fork at the recorded block and timestamp: read it there, then download or copy it. It leaves the trace untouched. Review the script, set `RPC_URL` to an Ethereum archive
endpoint and run it with [uv](https://docs.astral.sh/uv/).

```sh
uv run --script vote-debug.py
```

The script pins Python and the main dependencies. To freeze transitive dependencies as well, run
`uv lock --script vote-debug.py` and share the adjacent `vote-debug.py.lock` with the script.
Add comments and assertions in `replay()`. For example, inside the action loop, check a known getter on the fork.

```python
if number == 1:
    response = boa.env.execute_code(to_address=pool, data=keccak(text="fee()")[:4], is_modifying=False)
    assert not response.is_error and int.from_bytes(response.output) == expected_fee
```

Define `pool` and `expected_fee` for the vote under review. The script checks the script hash, fork, recorded
storage changes and emitted events. For simulated governance execution of drafts and open votes it advances the
fork by `voteTime()`, as the library does. It calls targets as the DAO agent on the local fork. It never sends a
transaction. Governance authorization, delivery on other chains and the intent of the proposal require separate
checks. A draft that depends on unrecorded local deployments or state overrides may fail to replay.

**In the terminal** (`vote_trace/viewer/text.py`, the `vote-trace` command) the same rows are plain text, a row for a call,
indented under the call that makes or carries it, so a pager, a diff or an editor reads them; it ends with the
addresses behind the names. `--vim` walks it as a tree, the way netrw walks a directory: the votes first, `<CR>`
opens the row under the cursor one level, `s` what the script tells under it, `O` everything, `i` hides the lines
about a vote (`viewer/vote-trace.vim`, which uses no folds; by hand,
`vim -S vote_trace/viewer/vote-trace.vim out/a.txt`). A vote is named by its number (`1541`, `parameter:12`,
`1540..1546`): it is traced once (`RPC_URL` or `--rpc`, a node of Ethereum with archive state for an executed vote;
`RPC_URL_<chain id>` for another chain) and read from its file afterwards, where an executed vote needs no node at
all; `--fresh` traces it again. With no vote named it lists the latest ones, and in vim `<CR>` on one that was not
traced traces it in the background. A document needs no node and nothing beyond the library, and the same check is made first:
`vote_trace.document.verify(document)` is the check of the page in Python.

**Passing a vote on.** A document is one file, and a key stands for it: its IPFS hash. `vote-trace --pin vote.json`
puts the document on IPFS with the Pinata token that pins descriptions (`PINATA_JWT`; the description of a draft is
pinned first, so the vote is created with its text) and prints the key. Whoever has the key reads the document from
public gateways, asked together; where the key names the bytes themselves (`bafkrei...`, a document under 256 KiB)
the sha-256 of what a gateway gives is checked against it, so no gateway is trusted. `VOTE_TRACE_GATEWAYS` puts
gateways of your own first.

**The page for everyone** is the same page with no vote in it: a document is pasted or dropped into it, or the
address carries a key (`https://<page>/#bafkrei...`), and a draft has the button that sends `newVote` from the
wallet. `.github/workflows/pages.yml` builds it (`python -m vote_trace.viewer.preview --site public`, the standard
library alone) and puts it on GitHub Pages once Pages is set to "GitHub Actions" in the settings of the repository.
With `VOTE_TRACE_SITE` set to its address, `--pin` prints the link beside the key.

An interface with its own look takes the same file (`VoteTrace.mount(element, votes)`) or draws the documents itself.
With no document at hand, `VoteTrace.fromScript(script, {dao, abi, signatures, routes})` makes the Script view of a
vote in the browser from the script that `getVote` returns: no node and no simulation, so no inner calls either.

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
