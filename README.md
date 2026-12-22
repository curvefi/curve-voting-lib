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
  read.py       a vote that is on chain, or given as its facts, read and simulated
  write.py      a vote written as a script: its form, what runs it, what holds it against the vote
  store.py      documents kept on disk (~/.cache/curve-voting-lib/votes, or VOTE_TRACE_HOME), the list of votes
  share.py      a document under a key (its IPFS hash): pin, fetch, check
  viewer/       text.py (the vote-trace command, vim), preview.py and vote-trace.js (the browser)
```

`voting` knows of it at one point: `vote()` enters `vote_trace.record.recording` and yields its recorder. Showing a document loads neither `voting`
nor `boa`; `record`, `read` and `write` simulate, and load both.

**The document** (`vote_trace/document.py`, `schema` 2) is what the viewers draw: the facts of a vote read out in full. A call in it is written as the `callTracer` of a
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

**A vote written as a script** (`vote_trace/write.py`) is one short file with no header, written the way the library
builds a vote, `with vote(...)` and `with xvote(...)`: the calls it makes in turn, and between them what must hold.

```python
proxy = at("0xeDA010c47aeF0574fe98D02B0de3648f81Daf149")
pool = at("0x4f493B7dE8aAC7d55F71853688b1F7C8F0243C85")
price = pool.get_virtual_price()

with vote(OWNERSHIP, "Set the fee of the USDC+USDT pool from 0.001% to 0.02%, through the unified owner proxy."):
    assert pool.fee() == 100_000
    proxy.execute(pool, data(pool.set_new_fee, 2_000_000, 200_000_000_000))
    assert pool.fee() == 2_000_000

    # Nothing else moved: the pool is worth what it was, and still quotes a swap
    assert pool.get_virtual_price() == price
    assert pool.get_dy(0, 1, 10**6) > 0.999 * 10**6
```

Inside `vote` a call that changes state is an action of the vote, made by the agent of the DAO on a fork; a call
that reads, and every `assert`, is a check. The names of the library are there with no import: `vote`, `xvote`,
`vote_test` (calls that try the vote out and are no part of it), `OWNERSHIP`, `PARAMETER`, the chains of
`voting/xgov/chains.py`, `abi` and `boa`. Two words are added:

| | |
|---|---|
| `at(address)` | a contract, by the ABI of its verified source; one with none is given its functions: `at(address, "set_fee(uint256)", "fee() view -> uint256")` |
| `data(function, *args)` | the calldata of a call that another call hands on |

A vote of the parameter DAO is `with vote(PARAMETER, "..."):`. Calls on another chain stand inside `xvote`, and one
vote may hold calls on Ethereum and on several chains:

```python
owner = "0x71F718D3e4d1449D1502A6A7595eb84eBcCB1683"

with vote(OWNERSHIP, "Hand the fee vault of Fraxtal to a new owner."):
    with xvote(FRAXTAL, FRAXTAL.rpc):
        vault = at("0x50eD95CEb917443eE0790Eea97494121CA318a6C", "commit_future_owner(address)", "apply_future_owner()", "owner() view -> address")
        vault.commit_future_owner(owner)
        vault.apply_future_owner()
        assert vault.owner() == owner
```

The node of a chain is the library's own, or `RPC_URL_<chain id>` of whoever runs the file: `FRAXTAL.rpc` stands for
either, and a vote names no node itself, since it is passed on as it is written.

The form is checked before anything runs: one `with vote(...)` at the top level, at least one `assert`, no address
of a node, and no imports, functions, classes, `while` or names with a leading underscore, so a vote stays a list of
calls and checks read from top to bottom. It keeps a vote plain; it is no sandbox, and a script of a stranger is
read before it is run. `vote` takes no `live_env` here: a vote that is checked is never sent, the page sends it.

```sh
vote-trace vote.py              # the form, the calls, the checks, the vote created and executed in the simulation; then its trace
vote-trace vote.py --pin        # the same, and where all holds the vote is put on IPFS: prints its key
vote-trace <key> --facts        # or the small JSON itself, to pass on by hand
vote-trace --page vote.py       # the page of the vote on localhost, with the button that creates it
```

`--facts` on the file itself gives the JSON with nothing published; its description is then not pinned, and the page
says so beside the button, since such a vote would be created with no text.

Whoever gets the key (or the JSON) opens it on the page or in the terminal. They read the trace first: it comes from
the calldata that would be signed, never from the script. *Script .py* on the page shows the vote as it was written,
with its checks. `vote-trace <key or file> --check` runs that script again on a fork and holds it against the vote:
its checks must hold, and the calls it makes must be exactly the calls of `newVote`, so a script cannot check one
thing while the vote does another. *Copy JSON* copies a compact summary of actions, effects and errors.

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

**The facts of a vote** (`vote_trace.document.facts`, `schema` 3) are what is passed on: only what cannot be found
again without them. A reader derives the rest, so nothing shown has to be taken from the sender.

```json
{"schema": 3, "dao": "ownership", "description": "...",
 "new_vote": {"to": "0xE478...", "data": "0xf4b00513..."},
 "debug": "pool = at(\"0x4f49...\")\n\nwith vote(OWNERSHIP, \"Set the fee ...\"):\n    assert pool.fee() == 100_000\n    ...",
 "names": {"1": {"0x...": "my new contract"}},
 "functions": [{"signature": "set_fee(uint256,address)", "names": ["_fee", "_receiver"]}],
 "routes": {"0x...": 42161}}
```

`new_vote` is the call that creates the vote: the script and the description are inside it. `debug` is the vote as
its author wrote it, with its checks (above); a vote built with `vote()` in a program of its own has none. The rest is optional and stands for what no public source tells yet: `names` of new contracts,
`functions` (signature and argument names) of contracts with no verified source, `routes` (the chain of a broadcaster
whose call names none). `vote_id`, `state`, `created` and `executed` are there for a vote that is on chain.
`VOTE_TRACE_DIR` writes the facts as `<name>.json`. They are small: 2 KB for the vote above, and the facts of the 17 votes
measured stay under 64 KB where their documents are 7 to 411 KB.

Whoever opens the facts reads the calls from the calldata: the page (`VoteTrace.fromFacts`) and the terminal
(`vote_trace.read.from_facts`). The page looks up the ABI of every contract (Sourcify, each call read by the ABI of
its own contract), names (the Curve docs first, then Sourcify, then those of the document, marked as not checked)
and unknown selectors (the signature database); it sends chain ids and addresses, nothing else.

**Run** on the page simulates the vote on a node the reader names (kept in the browser alone): one
`debug_traceCall` with `callTracer` and one with `prestateTracer`, so any node with the `debug` namespace does (dRPC
on its free plan, measured 2026-12-22). The script itself is the calldata; the code of the voting contract is replaced
for the call by 69 bytes that make the calls of a script in turn (`RUNNER`, its assembly is in `tests/test_trace.py`),
so every call comes from where it would, after the voting time. A vote that was executed is its own transaction,
traced. Storage and events are shown only once a vote is run: the facts tell none. Ethereum alone is run: calls on other
chains stay read from the script. A link opens the same call in the simulator of Tenderly in the reader's own
account (one call with the code override where the address stays under 16 000 characters, else a link per action).

**Passing a vote on.** The facts are one small file, and a key stands for them: their IPFS hash. `vote-trace vote.py --pin`
(or `--pin vote.json`) puts the facts on IPFS with the Pinata token that pins descriptions (`PINATA_JWT`; the description of a draft is
pinned first, so the vote is created with its text) and prints the key. Whoever has the key reads them from
public gateways, asked together; the key names the bytes themselves (`bafkrei...`, anything under 256 KiB, as the
facts of every vote measured are), so the sha-256 of what a gateway gives is checked against it and no gateway is trusted. `VOTE_TRACE_GATEWAYS` puts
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
