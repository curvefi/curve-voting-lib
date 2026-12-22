"""A vote written as a script, and what runs it.

A vote is written the way the library builds one, `with vote(...)` and `with xvote(...)`, in one short file with
no header: the calls it makes in turn, and between them what must hold.

    proxy = at("0xeDA010c47aeF0574fe98D02B0de3648f81Daf149")
    pool = at("0x4f493B7dE8aAC7d55F71853688b1F7C8F0243C85")

    with vote(OWNERSHIP, "Set the fee of the USDC+USDT pool to 0.02%."):
        assert pool.fee() == 100_000
        proxy.execute(pool, data(pool.set_new_fee, 2_000_000, 200_000_000_000))
        assert pool.fee() == 2_000_000

Inside `vote` a call that changes state is an action of the vote, made by the agent of the DAO on a fork; a call
that reads, and every `assert`, is a check. The names of the library are there with no import: `vote`, `xvote`,
`vote_test`, `OWNERSHIP`, `PARAMETER`, the chains (`FRAXTAL`, ...), `abi` and `boa`. Two words are added:

    at(address, *functions)   a contract, by the ABI of its verified source; one with none is given its functions:
                              at(address, "set_fee(uint256)", "fee() view -> uint256")
    data(function, *args)     the calldata of a call that another call hands on

`run` checks the form (`style`), makes the calls and the checks, creates and executes the vote in the simulation as
the library does, and gives the document of the vote with the script in it (`debug`). Its facts carry the script
on, so whoever gets them reads how the vote was meant, and runs it again: `same` holds the calls the script makes
against the call that creates the vote.
"""

from __future__ import annotations

import ast
import builtins
import io
import json
import re
import traceback
from contextlib import contextmanager, redirect_stdout
from dataclasses import replace
from functools import partial
from typing import Optional

import boa
from eth_abi.grammar import TupleType, parse

from voting import OWNERSHIP, PARAMETER, abi, vote, vote_test, xvote
from voting.context import use_clean_prepare_calldata
from voting.xgov import chains
from vote_trace.document import fetch_abi

FILE = "the vote"  # the name its lines carry in an error
# What a vote is not written with: it is a list of calls and checks, read from top to bottom.
OUTSIDE = (
    ast.Import, ast.ImportFrom, ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef, ast.Lambda, ast.While, ast.Try,
    ast.Raise, ast.Global, ast.Nonlocal, ast.Delete, ast.Await, ast.Yield, ast.YieldFrom,
)  # fmt: skip
BUILTINS = (
    "abs", "all", "any", "bool", "bytes", "dict", "enumerate", "int", "len", "list", "max", "min", "print", "range",
    "round", "set", "sorted", "str", "sum", "tuple", "zip",
)  # fmt: skip


def style(source: str) -> list[str]:
    """What in a script is not of the form of a vote; empty where it is. The form keeps a vote short and plain to
    read. It narrows what a script can do, and is no sandbox: a script of a stranger is read before it is run."""
    try:
        tree = ast.parse(source)
    except SyntaxError as error:
        return [f"line {error.lineno}: {error.msg}"]
    votes = lambda nodes: [node for node in nodes if isinstance(node, ast.With) and any(getattr(getattr(item.context_expr, "func", None), "id", "") == "vote" for item in node.items)]
    problems = [] if len(votes(tree.body)) == len(votes(ast.walk(tree))) == 1 else ['a file is one vote: one `with vote(DAO, "what it is for"):`, not inside another statement']
    asserts = 0
    for node in ast.walk(tree):
        name = node.id if isinstance(node, ast.Name) else node.attr if isinstance(node, ast.Attribute) else ""
        if isinstance(node, OUTSIDE):
            problems.append(f"line {node.lineno}: no {type(node).__name__} in a vote: calls and checks alone, from top to bottom")
        elif name.startswith("_"):
            problems.append(f"line {node.lineno}: {name}: a name with a leading underscore is no part of a vote")
        elif isinstance(node, ast.Constant) and isinstance(node.value, str) and "://" in node.value:  # a vote is passed on
            problems.append(f"line {node.lineno}: no address of a node in a vote: the node of a chain is its own (FRAXTAL.rpc)")
        asserts += isinstance(node, ast.Assert)
    return problems if asserts else problems + ["nothing is checked: a vote says with `assert` what must hold after its calls"]


def _input(kind) -> dict:
    """An ABI entry of a type as its signature writes it."""
    if not isinstance(kind, TupleType):
        return {"name": "", "type": kind.to_type_str()}
    arrays = "".join(f"[{dimension[0] if dimension else ''}]" for dimension in kind.arrlist or ())
    return {"name": "", "type": "tuple" + arrays, "components": [_input(part) for part in kind.components]}


def _function(text: str) -> dict:
    """The ABI entry of `name(types) [view] [-> types]`; a function that is not marked `view` changes state."""
    call, _, returns = (part.strip() for part in text.partition("->"))
    view = call.endswith(" view")
    call = call[: -len(" view")].strip() if view else call
    name, types = call[: call.index("(")], call[call.index("(") :]
    kinds = lambda written: [_input(kind) for kind in parse(f"({written})").components] if written else []
    plain = lambda written: written.replace(" ", "")  # the grammar of types takes no spaces
    return {"type": "function", "name": name.strip(), "stateMutability": "view" if view else "nonpayable", "inputs": kinds(plain(types)[1:-1]), "outputs": kinds(plain(returns))}


def at(address: str, *functions: str):
    """A contract of the chain the vote is on now, to call."""
    chain_id = boa.env.evm.patch.chain_id
    abi = [_function(text) for text in functions] or fetch_abi(chain_id, address)
    assert abi, f'{address} has no verified source on chain {chain_id}: name its functions, at(address, "set(uint256)", "get() view -> uint256")'
    return boa.loads_abi(json.dumps(abi)).at(address)


def data(function, *args) -> bytes:
    """The calldata of a call that nobody makes here: what another call hands on."""
    with use_clean_prepare_calldata():
        return function.prepare_calldata(*args)


def _names(rpcs: dict[int, str]) -> dict:
    """The names a vote is written with: those of the library, and the two words of this module. A chain has the
    node given for it (`rpcs`) in place of the library's own, so no vote has to name a node."""
    known = {name: replace(chain, rpc=rpcs.get(chain.id, chain.rpc)) for name, chain in vars(chains).items() if isinstance(chain, chains.Chain)}
    return {**known, "xvote": xvote, "vote_test": vote_test, "OWNERSHIP": OWNERSHIP, "PARAMETER": PARAMETER, "abi": abi, "boa": boa, "at": at, "data": data}


@contextmanager
def _kept(recorders: list, dao, description: str):
    """`vote` of the library with its recorder kept. It takes no `live_env`: a vote that is run here is never sent."""
    assert isinstance(description, str) and description.strip(), 'a vote tells what it is for: vote(DAO, "what it is for")'
    with vote(dao, description) as recorder:
        recorders.append(recorder)
        yield recorder


def _told(error: Exception) -> str:
    """What an error says, in a line; of a call that reverts, the innermost call that does."""
    lines = [line.strip() for line in str(error).splitlines() if line.strip()]
    reverted = [line for line in lines if line.startswith("[E]")]  # boa marks the calls of a trace that revert
    if reverted:
        return "reverts in " + re.sub(r"^\[E\] \[\d+\] (None\.)?", "", reverted[-1])[:300]
    return type(error).__name__ + (f": {lines[-1][:300]}" if lines else "")


def run(source: str, rpc: str, rpcs: Optional[dict[int, str]] = None) -> dict:
    """The document of a vote written as a script, with the script in it. An AssertionError tells what is wrong:
    the form, a check that does not hold (with its line), or a vote that cannot be created and executed."""
    problems = style(source)
    assert not problems, "not in the form of a vote:\n  " + "\n  ".join(problems)
    recorders = []
    scope = {"__builtins__": {name: getattr(builtins, name) for name in BUILTINS}, **_names(rpcs or {}), "vote": partial(_kept, recorders)}
    boa.fork(rpc, allow_dirty=True)
    try:
        with redirect_stdout(io.StringIO()):  # the library prints its own preview of a vote
            exec(compile(source, FILE, "exec"), scope)
    except Exception as error:
        raised = [error]  # a call that fails in the script is followed by the failure of the vote it leaves
        while raised[-1].__context__:
            raised.append(raised[-1].__context__)
        written = [(one, frame) for one in raised for frame in traceback.extract_tb(one.__traceback__) if frame.filename == FILE]
        if not written:
            raise AssertionError(f"the vote cannot be created and executed in the simulation: {_told(error)}") from error
        failed, frame = written[-1]
        if not isinstance(failed, AssertionError):
            why = _told(failed)
        elif traceback.extract_tb(failed.__traceback__)[-1].filename == FILE:  # an assert of the vote itself
            why = "the check does not hold" + (f": {failed}" if str(failed) else "")
        else:  # an assert of a word the vote uses: it tells what is wrong
            why = str(failed)
        raise AssertionError(f"line {frame.lineno}: {source.splitlines()[frame.lineno - 1].strip()}\n  {why}") from error
    recorders[0].resolve()
    return {**recorders[0].trace(), "debug": source}


def same(view: dict, rpc: str, rpcs: Optional[dict[int, str]] = None):
    """Run the script that the facts of a vote carry, and hold it against the vote: its checks must hold, and the
    calls it makes must be the calls of `new_vote`. An AssertionError tells where they part."""
    source = (view.get("facts") or view).get("debug")
    assert source, "the vote carries no script"
    again = run(source, rpc, rpcs)
    assert again["new_vote"]["to"].lower() == view["new_vote"]["to"].lower(), "the script is of another DAO than the vote"
    assert again["script"].lower() == view["script"].lower(), "the script makes other calls than the vote: what it checks is not what would be created"
