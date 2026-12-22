"""A vote in the terminal: the rows of the page as plain text, for a pager, a diff, or an editor.

    python -m vote_trace.viewer.text vote.json [more.json ...]       every call, as the Trace view of the page
    python -m vote_trace.viewer.text --script vote.json              what the script alone says
    python -m vote_trace.viewer.text --changes vote.json             what the vote leaves behind, by contract
    python -m vote_trace.viewer.text --depth 2 vote.json             rows no deeper than two levels under a vote
    python -m vote_trace.viewer.text --vim vote.json                 walk it in vim as a tree: <CR> opens a row
    python -m vote_trace.viewer.text --calldata draft.json           the calldata of newVote alone, for another tool to send
    python -m vote_trace.viewer.text --vim ownership:1541            trace a vote of the chain first (--rpc, or RPC_URL)

A row is a call, `(who => whom).function(arguments)`, indented under the call that makes or carries it: a vote,
under it its actions marked with their chain, under a broadcast the
calls of the other chain, deeper the calls of the simulation with their events (`event`) and the storage they
write (`store`). The text ends with the addresses behind the names it uses. Before anything is shown the rows are
derived again from the calldata that would be signed (`vote_trace.document.verify`), as the page does.

It reads the documents of `vote_trace.document` and needs nothing but them: no node and no network. Only a vote named
by its number is traced first, on the node given.
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import sys
import tempfile
import textwrap
import time
from typing import Optional

from vote_trace.viewer.preview import head as head_of
from vote_trace.viewer.preview import status as status_of

MESSAGES = "(address,bytes)[]"
KIND = {"CALL": "call", "DELEGATECALL": "dcall", "STATICCALL": "scall", "CREATE": "create", "CREATE2": "create"}
# How a part of a row is painted on a terminal that takes colours.
PAINT = {
    "vote": "1", "chain": "1", "kind": "2", "who": "34", "raw": "36", "fn": "35", "ev": "36", "arg": "33", "var": "33",
    "err": "31", "ok": "32", "muted": "2", "means": "2", "label": "2",
}  # fmt: skip
LABEL = 13  # the width of what a line about a vote tells: description, votes, created, check ...
VIM = os.path.join(os.path.dirname(os.path.abspath(__file__)), "vote-trace.vim")


# ---- values


def group(digits: str) -> str:
    """Digits in threes, joined so that a number stays one word: 2_000_000."""
    if len(digits) <= 4:
        return digits
    first = len(digits) % 3 or 3
    return "_".join([digits[:first]] + [digits[i : i + 3] for i in range(first, len(digits), 3)])


def compact(text: str) -> str:
    """A number as a row writes it: exact, and short where it is a round count of 1e18."""
    sign, digits = ("-", text[1:]) if text.startswith("-") else ("", text)
    if len(digits) >= 16:
        value = int(digits)
        if value == 2**256 - 1:
            return "max uint256"
        if value % 10**12 == 0:
            fraction = str(value % 10**18 // 10**12).rjust(6, "0").rstrip("0")
            return sign + group(str(value // 10**18)) + ("." + fraction if fraction else "") + "e18"
    return sign + group(digits)


def short(address: str) -> str:
    return address[:8] + "…" + address[-4:]


def gas_text(gas: int) -> str:
    return f"{gas / 1e6:.3f}M" if gas >= 1e6 else group(str(gas))


def count(n: int, noun: str) -> str:
    return f"{n} {noun}{'' if n == 1 else 's'}"


def utc(seconds: int) -> str:
    return time.strftime("%Y-%m-%d %H:%M UTC", time.gmtime(seconds))


def vecrv(value) -> str:
    n = int(value) / 1e18
    return f"{n / 1e6:.1f}M" if n >= 1e6 else f"{n / 1e3:.1f}k" if n >= 1e3 else f"{n:.0f}"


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


# ---- rows


class Writer:
    """The rows of one document. A row is (depth, [(style, text), ...])."""

    def __init__(self, doc: dict, view: str = "trace", events=True, storage=True, statics=True, gas=True, senders=False, full=False, sources=None):
        self.doc, self.view = doc, view
        self.events, self.storage, self.statics, self.gas, self.senders, self.full = events, storage, statics, gas, senders, full
        self.sources = sources  # the sources of names to use; all of them when None
        self.rows: list[tuple[int, list]] = []
        self.seen: dict[tuple[str, str], None] = {}  # (chain, address) of every address a row names, in order

    # -- parts of a row

    def names(self, chain, address: str) -> list[dict]:
        labels = self.doc.get("labels") or {}
        found = (labels.get(str(chain)) or {}).get(address.lower()) or (labels.get("*") or {}).get(address.lower()) or []
        return [n for n in found if self.sources is None or n["source"] in self.sources]

    def who(self, chain, address: str) -> list:
        if not address:
            return [("muted", "?")]
        self.seen.setdefault((str(chain), address), None)
        named = self.names(chain, address)
        if named:
            return [("who", named[0]["name"])]
        return [("raw", "address(0)" if int(address, 16) == 0 else address if self.full else short(address))]

    def value(self, chain, value, kind: str = "", reading: Optional[dict] = None) -> list:
        if kind == MESSAGES:
            return [("muted", f"[{count(len(value), 'call')} ↓]")]
        if isinstance(value, list):
            inner = _split(kind[1:-1]) if kind.startswith("(") and not kind.endswith("]") else None
            item = kind[: kind.rindex("[")] if kind.endswith("]") else ""
            out: list = [("", "[")]
            for at, one in enumerate(value[:6]):
                out += ([("", ", ")] if at else []) + self.value(chain, one, (inner[at] if at < len(inner) else "") if inner else item)
            if len(value) > 6:
                out.append(("muted", f", +{len(value) - 6} more"))
            return out + [("", "]")]
        if isinstance(value, bool):
            return [("muted", str(value).lower())]
        if kind == "address":
            return self.who(chain, value)
        if isinstance(value, str) and value.startswith("0x") and (kind.startswith("bytes") or not kind):
            size = (len(value) - 2) // 2
            return [("hex", f"{value[:10]}… {size} bytes" if size > 12 else value)]
        if isinstance(value, str) and value.lstrip("-").isdigit():
            return [("num", compact(value))] + ([("means", f" ({reading['text']})")] if reading else [])
        text = str(value)
        return [("str", '"' + (text[:48] + "…" if len(text) > 48 else text) + '"')]

    def args(self, chain, args: list, carried: bool = False) -> list:
        out: list = []
        for at, arg in enumerate(args):
            out += [("", ", ")] if at else []
            out += [("arg", arg["name"]), ("", " = ")] if arg.get("name") else []
            out += [("muted", "[call ↓]")] if arg["type"] == "bytes" and carried else self.value(chain, arg["value"], arg["type"], arg.get("reading"))
        return out

    def call(self, chain, frame: dict, sender: bool) -> list:
        """One call as a trace writes it: (who => whom).function(arguments) => (what it returned)."""
        decoded = frame.get("decoded")
        target = [("muted", "precompile")] if frame.get("precompile") else self.who(chain, frame["to"])
        out = [("", "(")] + self.who(chain, frame["from"]) + [("muted", " => ")] + target + [("", ")")] if sender and frame.get("from") else target
        data = frame.get("input") or "0x"
        if frame.get("precompile"):
            out += [("", "."), ("fn", frame["precompile"]), ("", "()")]
        elif (frame.get("type") or "").startswith("CREATE"):
            out += [("", "."), ("fn", "constructor"), ("", "("), ("muted", f"{(len(data) - 2) // 2} bytes of code"), ("", ")")]
        elif not decoded:
            size = max(0, (len(data) - 10) // 2)
            out += [("", "."), ("fn", data[:10] if len(data) >= 10 else "fallback"), ("", "("), ("muted", f"{size} bytes" if size else ""), ("", ")")]
        elif decoded.get("args") is None:
            out += [("", "."), ("fn", decoded["function"]), ("", "("), ("muted", "not decoded"), ("", ")")]
        else:
            out += [("", "."), ("fn", decoded["function"]), ("", "(")] + self.args(chain, decoded["args"], bool(frame.get("carries"))) + [("", ")")]
        if int(frame.get("value") or "0x0", 16) > 0:
            out += [("arg", " {value: "), ("num", compact(str(int(frame["value"], 16)))), ("arg", "}")]
        if frame.get("error"):
            out += [("muted", " => "), ("err", "revert" + (": " + frame["revertReason"] if frame.get("revertReason") else ""))]
        elif self.view == "trace" and decoded and decoded.get("returns"):
            out += [("muted", " => "), ("", "(")] + self.args(chain, decoded["returns"]) + [("", ")")]
        return out

    def gas_note(self, frame: dict) -> list:
        used = int(frame.get("gasUsed") or "0x0", 16)
        return [("muted", f"  {gas_text(used)} gas")] if self.gas and self.view == "trace" and used else []

    def row(self, depth: int, badge: str, style: str, line: list, number: str = ""):
        head = ([("muted", number + " ")] if number else []) + ([(style, badge), ("", "  ")] if badge else [])
        self.rows.append((depth, head + line))

    # -- what a call leaves

    def word(self, chain, word: str) -> list:
        value = int(word, 16)
        if 2**96 <= value < 2**160:
            return self.who(chain, "0x" + f"{value:040x}")
        if value < 2**128:
            return [("num", compact(str(value)))]
        return [("hex", f"{word[:10]}… 32 bytes")]

    def log_row(self, chain, log: dict, depth: int):
        decoded = log.get("decoded")
        line = self.who(chain, log["address"]) + [("", ".")]
        if decoded:
            line += [("ev", decoded["event"]), ("", "(")] + self.args(chain, decoded["args"]) + [("", ")")]
        else:
            topic = (log.get("topics") or ["anonymous"])[0][:10]
            line += [("ev", topic), ("", "("), ("muted", f"{count(len(log.get('topics') or []), 'topic')}, {(len(log['data']) - 2) // 2} bytes"), ("", ")")]
        self.row(depth, "event", "kind", line)

    def store_row(self, chain, write: dict, depth: int):
        line = self.who(chain, write["address"]) + [("", ".")]
        if write.get("var"):
            line.append(("var", write["var"]))
            for key in write.get("keys") or []:
                kind = "address" if len(key) == 42 else "uint256" if key.isdigit() else "bytes32"
                line += [("", "[")] + self.value(chain, key, kind) + [("", "]")]
            line += [("muted", f" +{write['offset']}")] if write.get("offset") else []
        else:
            slot = int(write["slot"], 16)
            line.append(("hex", f"slot {slot}" if slot < 2**64 else f"slot {write['slot'][:10]}…"))
        line += [("", ": ")] + self.word(chain, write["before"]) + [("muted", " → ")] + self.word(chain, write["after"])
        self.row(depth, "store", "kind", line)

    def effects(self, chain, frame: dict, depth: int):
        for log in (frame.get("logs") or []) if self.events else []:
            self.log_row(chain, log, depth)
        for write in (frame.get("storage") or []) if self.storage else []:
            self.store_row(chain, write, depth)

    def has_effects(self, frame: dict) -> bool:
        return bool((self.events and frame.get("logs")) or (self.storage and frame.get("storage")))

    def visible(self, frame: dict) -> bool:
        return self.statics or frame.get("type") != "STATICCALL"

    # -- calls

    def inner(self, chain, frame: dict, depth: int):
        """A call of the simulation with what it calls, emits and writes."""
        kind = frame.get("type") or "CALL"
        self.row(depth, KIND.get(kind, kind.lower()), "kind", self.call(chain, frame, self.senders) + self.gas_note(frame))
        for call in frame.get("calls") or []:
            if self.visible(call):
                self.inner(chain, call, depth + 1)
        self.effects(chain, frame, depth + 1)

    def first(self, chain, frame: dict, depth: int, number: str = "", messages=None):
        """A call the script itself tells of, marked with its chain. Under it the calls it carries (`messages`:
        those of a broadcast, each a (chain, frame)), then, in the trace view, what the simulation made of it."""
        simulated = list(frame.get("calls") or [])
        carried = []
        for call in frame.get("carries") or []:
            made = next((s for s in simulated if s["to"].lower() == call["to"].lower() and s["input"] == call["input"]), None)
            if made:  # the simulation made this very call: its row takes the outcome
                simulated = [s for s in simulated if s is not made]
                call = dict(made, carries=call.get("carries"))
            carried.append(call)
        trace = self.view == "trace"
        rest = [s for s in simulated if self.visible(s)] if trace else []
        own = len(messages or []) + len(carried)
        name = ((self.doc.get("chains") or {}).get(str(chain)) or {}).get("name") or f"chain {chain}"
        self.row(depth, name.upper(), "chain", self.call(chain, frame, True) + ([] if own else self.gas_note(frame)), number)
        for there, message in messages or []:
            self.first(there, message, depth + 1)
        for call in carried:
            self.first(chain, call, depth + 1)
        if not trace or not (rest or self.has_effects(frame)):
            return
        deep = depth + 1
        if own:  # under a call that carries others, what the simulation made of it stands apart
            parts = [count(len(rest), "inner call") if rest else "", count(len(frame["logs"]), "event") if self.events and frame.get("logs") else ""]
            parts.append(count(len(frame["storage"]), "slot") + " written" if self.storage and frame.get("storage") else "")
            used = int(frame.get("gasUsed") or "0x0", 16)
            self.row(deep, "", "", [("muted", "simulated: " + ", ".join(p for p in parts if p) + (f", {gas_text(used)} gas" if used else ""))])
            deep += 1
        for call in rest:
            self.inner(chain, call, deep)
        self.effects(chain, frame, deep)

    def action(self, action: dict, number: int):
        broadcast = action.get("broadcast")
        if not broadcast:
            return self.first("1", action["trace"], 1, str(number))
        there = str(broadcast.get("chain") or "?")
        messages = [(there, dict(c, **{"from": c.get("from") or broadcast.get("agent") or ""})) for c in broadcast["calls"]]
        self.first("1", action["trace"], 1, str(number), messages)

    def changes(self):
        """What the vote leaves behind: per chain and contract, the slots that end with another value and the events."""
        groups: dict[tuple[str, str], dict] = {}

        def walk(frame, chain):
            for write in frame.get("storage") or []:
                slots = groups.setdefault((chain, write["address"].lower()), {"address": write["address"], "slots": {}, "logs": []})["slots"]
                slots[write["slot"]] = dict(slots[write["slot"]], after=write["after"]) if write["slot"] in slots else dict(write)
            for log in frame.get("logs") or []:
                groups.setdefault((chain, log["address"].lower()), {"address": log["address"], "slots": {}, "logs": []})["logs"].append(log)
            for call in frame.get("calls") or []:
                walk(call, chain)

        for action in self.doc["actions"]:
            walk(action["trace"], "1")
            for call in (action.get("broadcast") or {}).get("calls", []):
                walk(call, str(action["broadcast"].get("chain") or "?"))
        shown = 0
        for (chain, _), found in groups.items():
            written = [w for w in found["slots"].values() if w["before"] != w["after"]]
            if not (written or found["logs"]):
                continue
            shown += 1
            name = ((self.doc.get("chains") or {}).get(chain) or {}).get("name") or f"chain {chain}"
            parts = [count(len(written), "slot") if written else "", count(len(found["logs"]), "event") if found["logs"] else ""]
            self.row(1, name.upper(), "chain", self.who(chain, found["address"]) + [("muted", "  " + ", ".join(p for p in parts if p))])
            for write in written:
                self.store_row(chain, write, 2)
            for log in found["logs"]:
                self.log_row(chain, log, 2)
        if not shown:
            self.row(1, "", "", [("muted", "no storage written and no event: the vote was not simulated, or it changes nothing")])

    # -- a vote

    def fact(self, label: str, parts: list):
        """A line about the vote: what it tells, then the fact, so that the lines read apart from one another."""
        self.rows.append((1, [("label", label.ljust(LABEL))] + parts))

    def about(self, check: dict, width: int, source: str = ""):
        doc, state = self.doc, self.doc.get("state")
        label = "description"
        for paragraph in (doc.get("description") or "").splitlines():
            for line in textwrap.wrap(paragraph, max(40, width - 4 - LABEL)):
                self.fact(label, [("", line)])
                label = ""
        if state:
            share = int(state["yea"]) * 10000 // (int(state["voting_power"]) or 1) / 100
            self.fact("votes", [("", f"for {vecrv(state['yea'])} veCRV ({share:.1f}% of all) · against {vecrv(state['nay'])}")])
        created = doc.get("created")
        if state or created:
            line = [("", utc(state["start"]))] if state else []
            if created:
                line += ([("", " by ")] if line else [("", "by ")]) + self.who("1", created["creator"]) + [("muted", " · tx "), ("hex", created["tx"])]
            self.fact("created", line)
        executed = doc.get("executed")
        if executed:
            self.fact("executed", ([("", utc(executed["timestamp"])), ("muted", " · tx ")] if executed.get("timestamp") else [("muted", "tx ")]) + [("hex", executed["tx"])])
        self.fact("check", [("ok", "✓ rows match the script")] if check["ok"] else [("err", "✗ rows do not match the script")])
        for failed in [c for c in check["checks"] if not c["ok"]]:
            self.fact("", [("err", failed["text"])])
        self.fact("script", [("hex", doc.get("script_hash") or ""), ("muted", " (its hash)")])
        simulation = doc.get("simulation") or {}
        if simulation.get("block"):
            self.fact("simulated", [("", f"on block {group(str(simulation['block']))} of Ethereum")])
        elif not any(a["trace"].get("calls") for a in doc["actions"]):
            self.fact("simulated", [("", "no: read from the script alone")])
        noted: dict[str, list[str]] = {}
        unread: list[str] = []
        for action in doc["actions"]:
            broadcast = action.get("broadcast")
            if not broadcast:
                continue
            name = ((doc.get("chains") or {}).get(str(broadcast.get("chain"))) or {}).get("name") or f"chain {broadcast.get('chain')}"
            if broadcast.get("note"):
                noted.setdefault(broadcast["note"], [])
                noted[broadcast["note"]] += [] if name in noted[broadcast["note"]] else [name]
            elif all(c.get("simulated") is False for c in broadcast["calls"]) and name not in unread:
                unread.append(name)
        label = "chains"
        for note, chains in noted.items():
            self.fact(label, [("", f"{', '.join(chains) if unread else 'the other chains'}: {note}; the sender is the agent the library lists for the chain")])
            label = ""
        if unread:
            self.fact(label, [("", f"{', '.join(unread)}: not simulated, read from the script alone")])
        new_vote = doc.get("new_vote")
        if status_of(doc) == "draft" and new_vote:
            line = [("", "newVote on ")] + self.who("1", new_vote["to"])
            line += [("", f" with the description {new_vote['metadata']}")] if new_vote.get("metadata") else [("err", " with no description pinned (metadata is empty)")]
            self.fact("to create", line + [("muted", f" · the page with the button: vote-trace --page {source or 'vote.json'}")])
        if status_of(doc) == "passed":
            self.fact("to execute", [("", f"it passed: anyone can call executeVote({doc['vote_id']}) on ")] + self.who("1", doc["dao"]["voting"]))

    def vote(self, name: str = "", width: int = 100, source: str = ""):
        from vote_trace.document import verify

        doc = self.doc
        assert doc.get("schema") == 2, "a document of schema 2 is read: make it again with this version of the library"
        head, state = head_of(doc), status_of(doc)
        title = f"{doc['dao']['name']} {doc['vote_id']}" if doc.get("vote_id") is not None else f"draft {name}".strip()
        parts = [state] if state != "draft" else []
        parts += [count(len(head["chains"]) - 1, "other chain")] if len(head["chains"]) > 1 else []
        parts += [count(head["reverts"], "revert")] if head["reverts"] else []
        parts += [count(head["writes"], "write"), count(head["logs"], "event")] if head["writes"] or head["logs"] else []
        parts += [f"{gas_text(head['gasUsed'])} gas"] if head["gasUsed"] else []
        first = (doc.get("description") or "").strip().splitlines()[0:1]
        line = [("vote", title)] + [p for part in parts for p in (("muted", " · "), ("err" if "revert" in part else "", part))]
        line += [("muted", " · " + (first[0][:70] + "…" if len(first[0]) > 70 else first[0]))] if first else []
        self.rows.append((0, line))
        self.about(verify(doc), width, source)
        if self.view == "changes":
            self.changes()
        else:
            for number, action in enumerate(doc["actions"], 1):
                self.action(action, number)
        return self

    def legend(self):
        """The addresses behind the names of the rows, by chain: a name can be searched for, an address copied."""
        if not self.seen:
            return
        self.rows.append((1, [("muted", "addresses")]))
        chains = self.doc.get("chains") or {}
        for chain, address in sorted(self.seen, key=lambda key: (key[0] != "1", key[0].rjust(12), (self.names(*key) or [{"name": "~"}])[0]["name"].lower())):
            named = self.names(chain, address)
            line = [("chain", ((chains.get(chain) or {}).get("name") or f"chain {chain}").upper()), ("", "  "), ("raw", address), ("", "  ")]
            line += [p for i, n in enumerate(named) for p in ((("", ", ") if i else ("", "")), ("who", n["name"]), ("muted", f" ({n['source']})"))] or [("muted", "no name")]
            self.rows.append((2, line))


def render(
    *documents: dict, names=None, view: str = "trace", depth: Optional[int] = None, color: bool = False, width: int = 100,
    addresses: bool = True, sources=None, **options,
) -> str:  # fmt: skip
    """The text of one document or of many. `view` is trace, script or changes; `depth` cuts the rows deeper than
    that many levels under a vote; `options` are those of the page: events, storage, statics, gas, senders, full.
    `names` are the names of the files, for a draft."""
    lines: list[str] = []
    for at, doc in enumerate(documents):
        name = (list(names or []) + [""] * len(documents))[at]
        if doc.get("stub"):  # a vote that was not traced: what a list tells of it (vote_trace.store)
            first = (doc.get("description") or "").strip().splitlines()[0:1]
            parts = [("vote", f"{doc['dao']['name']} {doc['vote_id']}"), ("muted", " · "), ("", status_of(doc) if doc.get("state") else "?")]
            parts += [("muted", " · not traced")] + ([("muted", " · " + (first[0][:70] + "…" if len(first[0]) > 70 else first[0]))] if first else [])
            lines.append("".join(f"\033[{PAINT[style]}m{part}\033[0m" if color and style in PAINT and part else part for style, part in parts))
            continue
        writer = Writer(doc, view, sources=sources, **options).vote(os.path.splitext(os.path.basename(name))[0], width, name)
        if addresses:
            writer.legend()
        rows = writer.rows
        for index, (level, parts) in enumerate(rows):
            if depth is not None and level > depth:
                continue
            text = "".join(f"\033[{PAINT[style]}m{part}\033[0m" if color and style in PAINT and part else part for style, part in parts)
            hidden = 0
            if depth is not None and level == depth:
                for below, _ in rows[index + 1 :]:
                    if below <= level:
                        break
                    hidden += 1
            more = f"  +{count(hidden, 'row')}"
            lines.append("  " * level + text + ((f"\033[2m{more}\033[0m" if color else more) if hidden else ""))
    return "\n".join(lines) + "\n"


def open_in_vim(text: str, command: Optional[list[str]] = None):
    """Walk the text in vim (or `$VOTE_TRACE_EDITOR`) as a tree, the way netrw walks a directory: only the votes
    at first, <CR> opens the row under the cursor (`viewer/vote-trace.vim`). `command` is what vim runs to get
    the text of a vote that was not traced yet: the vote is added to it. The process becomes the editor."""
    editor = os.getenv("VOTE_TRACE_EDITOR") or shutil.which("vim") or shutil.which("nvim")
    assert editor, "no vim on the PATH: set VOTE_TRACE_EDITOR, or write the text to a file"
    handle, path = tempfile.mkstemp(prefix="vote-trace-", suffix=".txt")
    os.write(handle, text.encode())
    os.close(handle)
    tells = ["--cmd", "let g:vote_trace_command = " + json.dumps(command)] if command else []
    os.execvp(editor, [editor] + tells + ["-S", VIM, path])


def _rpcs() -> dict[int, str]:
    """Nodes of the other chains, where the library's own are not enough: RPC_URL_42161=https://..."""
    return {int(key[8:]): value for key, value in os.environ.items() if key.startswith("RPC_URL_") and key[8:].isdigit() and value}


def _document(chosen, rpc: Optional[str], fresh: bool = False) -> dict:
    """A document from a file, from the input (`-`), by its key, or of a vote (vote_trace.store: its file, or the
    chain). The facts of a vote are read into its document here (`vote_trace.read.from_facts`): with a node its
    calls are simulated, with none they are told by their calldata alone."""
    from vote_trace import share, store

    if isinstance(chosen, str) and chosen.endswith(".py"):  # a vote written as a script: checked and run here
        from vote_trace import write

        assert rpc, "a vote written as a script is run on a fork: give a node (--rpc, RPC_URL)"
        return write.run(open(chosen, encoding="utf-8").read(), rpc, _rpcs())
    if isinstance(chosen, str) or chosen[0] == "key":
        doc = json.load(sys.stdin) if chosen == "-" else json.load(open(chosen)) if isinstance(chosen, str) else share.fetch(chosen[1])
        assert isinstance(doc, dict) and ("actions" in doc or "new_vote" in doc), "not a vote: neither its document nor its facts"
        if "actions" in doc:  # a document, not the facts of a vote
            return doc
        from vote_trace.read import from_facts

        return from_facts(doc, rpc, _rpcs())
    return store.load(*chosen, rpc=rpc, rpcs=_rpcs(), fresh=fresh, tell=lambda text: print(f"vote-trace: {text}", file=sys.stderr, flush=True))


def _pin(chosen: list, documents: list[dict]) -> int:
    """Put documents on IPFS and print the key of each. A draft whose description is not pinned gets it pinned
    first, and its file written again: with no metadata a vote is created with no text."""
    from vote_trace import share
    from vote_trace.document import facts, new_vote_calldata, verify

    try:  # the token may stand in the .env of the project, where `voting` reads it
        from dotenv import load_dotenv

        load_dotenv()
    except ImportError:
        pass
    for one, doc in zip(chosen, documents):
        name = one if isinstance(one, str) else f"{one[0]}:{one[1]}"
        try:
            assert not doc.get("stub"), "not traced: name the vote or its document"
            failed = [c["text"] for c in verify(doc)["checks"] if not c["ok"]]
            assert not failed, f"the rows do not match the script, nothing to pass on: {failed[0]}"
            if status_of(doc) == "draft" and not doc["new_vote"].get("metadata") and doc.get("description"):
                from voting.create_vote import _pin_to_ipfs

                doc["new_vote"]["metadata"] = _pin_to_ipfs(doc["description"])
                doc["new_vote"]["data"] = "0x" + new_vote_calldata(bytes.fromhex(doc["script"][2:]), doc["new_vote"]["metadata"]).hex()
                if isinstance(one, str) and one.endswith(".json"):
                    json.dump(facts(doc) if doc.get("facts") else doc, open(one, "w"))
                print(f"vote-trace: {name}: the description is pinned ({doc['new_vote']['metadata']})", file=sys.stderr)
            key = share.pin(facts(doc))  # the facts are what is passed on: small, so the key is checked against them
        except (AssertionError, ValueError, OSError) as error:
            print(f"vote-trace: {name}: {error}", file=sys.stderr)
            return 1
        print(key if not share.link(key) else f"{key}  {share.link(key)}")
    return 0


def main(argv=None):
    parser = argparse.ArgumentParser(prog="vote-trace", description="The trace of a vote as text: a row for every call. With no vote named, the latest votes.")
    parser.add_argument(
        "documents", nargs="*",
        help="votes by number (1541, parameter:12, 1540..1546): traced once and kept; documents (vote.json), or a directory of them; - reads one from the input",
    )  # fmt: skip
    parser.add_argument("--rpc", default=os.getenv("RPC_URL") or os.getenv("ETH_RPC_URL"), help="a node of Ethereum, for a vote that was not traced yet and for the list (default: RPC_URL)")
    parser.add_argument("--dao", choices=("ownership", "parameter"), default="ownership", help="the DAO of a bare number and of the list")
    parser.add_argument("--last", type=int, default=20, help="how many votes the list shows")
    parser.add_argument("--fresh", action="store_true", help="trace the votes again, though they have files")
    view = parser.add_mutually_exclusive_group()
    view.add_argument("--script", dest="view", action="store_const", const="script", default="trace", help="what the script alone says")
    view.add_argument("--changes", dest="view", action="store_const", const="changes", help="storage and events by contract")
    parser.add_argument("--depth", type=int, help="rows no deeper than this many levels under a vote")
    parser.add_argument("--no-events", dest="events", action="store_false")
    parser.add_argument("--no-storage", dest="storage", action="store_false")
    parser.add_argument("--no-static", dest="statics", action="store_false", help="leave static calls out")
    parser.add_argument("--no-gas", dest="gas", action="store_false")
    parser.add_argument("--no-addresses", dest="addresses", action="store_false", help="leave out the addresses behind the names")
    parser.add_argument("--senders", action="store_true", help="the sender of every call of the simulation")
    parser.add_argument("--full", action="store_true", help="whole addresses where there is no name")
    parser.add_argument("--names", help="sources of names to use, with commas: label,curve,curve-api,token,sourcify,etherscan,blockscout")
    parser.add_argument("--width", type=int, help="where the description wraps")
    parser.add_argument("--color", choices=("auto", "always", "never"), default="auto")
    parser.add_argument("--vim", action="store_true", help="walk it in vim as a tree: <CR> opens the row under the cursor")
    parser.add_argument("--page", action="store_true", help="the page in the browser, on localhost: a draft has the button that sends newVote from the wallet")
    parser.add_argument("--calldata", action="store_true", help="only the calldata of newVote, to send with another tool")
    parser.add_argument("--facts", action="store_true", help="only the facts of the vote as JSON: what is passed on, small enough to paste")
    parser.add_argument("--check", action="store_true", help="run the script that the vote carries on a fork: its checks must hold and its calls must be those of the vote")
    parser.add_argument("--pin", action="store_true", help="put the documents on IPFS (PINATA_JWT) and give the key of each, to pass on in place of the document")
    args = parser.parse_args(argv)
    from vote_trace import store

    try:
        chosen = store.select(args.documents, args.dao)
        assert chosen or not args.calldata, "--calldata takes the document of a draft"
        if chosen:
            assert not (args.check and any(isinstance(one, str) and one.endswith(".py") for one in chosen)), "--check takes the facts of a vote: a vote file is checked whenever it is read"
            reading = None if args.check else args.rpc  # a check runs the script itself: its calls need no simulation before it
            documents = [_document(one, reading, args.fresh) for one in chosen]
        else:  # the list: the latest votes, those traced before as they are and the others as one row each
            documents = store.latest(args.dao, args.rpc, args.last)
            if not args.rpc:
                print(f"vote-trace: no node (--rpc, RPC_URL): the {len(documents)} votes traced before, from {store.home()}", file=sys.stderr)
            args.depth = args.depth if args.depth is not None or args.vim else 0
    except (AssertionError, OSError, ValueError, KeyError) as error:
        print(f"vote-trace: {error}", file=sys.stderr)
        return 2
    if args.facts:
        from vote_trace.document import facts

        for doc in documents:
            print(json.dumps(facts(doc), separators=(",", ":")))
        return 0
    if args.check:
        from vote_trace import write

        try:
            assert args.rpc, "a script is run on a fork: give a node (--rpc, RPC_URL)"
            for one, doc in zip(chosen, documents):
                write.same(doc, args.rpc, _rpcs())
                print(f"✓ {one if isinstance(one, str) else one[1]}: its checks hold, and the calls its script makes are those of the vote")
        except AssertionError as error:
            print(f"vote-trace: {error}", file=sys.stderr)
            return 1
        return 0
    args.documents = [one if isinstance(one, str) else one[1] if one[0] == "key" else f"{one[0]}:{one[1]}" for one in chosen] or [""] * len(documents)
    if args.pin:
        return _pin(chosen, documents)
    if args.page:
        from vote_trace.viewer import preview

        shown = [(doc, name) for doc, name in zip(documents, args.documents) if not doc.get("stub")]  # a page shows what was traced
        if not shown:
            print("vote-trace: nothing traced to show: name a vote or a document", file=sys.stderr)
            return 2
        names = [os.path.splitext(os.path.basename(name))[0] for _, name in shown]
        # facts go to the page as they are: it reads them itself
        preview.serve(preview.render(*[doc.get("facts") or doc for doc, _ in shown], names=names), browse=not os.getenv("VOTE_TRACE_NO_BROWSER"))
        return 0
    if args.calldata:
        from vote_trace.document import verify

        for path, doc in zip(args.documents, documents):
            failed = [c["text"] for c in verify(doc)["checks"] if not c["ok"]]
            if failed:
                print(f"{path}: the rows do not match the script, nothing to send: {failed[0]}", file=sys.stderr)
                return 1
            if not doc["new_vote"].get("metadata"):
                print(f"{path}: no description pinned, the vote would be created with no text", file=sys.stderr)
            print(doc["new_vote"]["data"])
        return 0
    color = args.color == "always" or (args.color == "auto" and sys.stdout.isatty() and not args.vim and not os.getenv("NO_COLOR"))
    text = render(
        *documents, names=args.documents, view=args.view, depth=args.depth, color=color, addresses=args.addresses,
        width=args.width or min(shutil.get_terminal_size((100, 24)).columns, 110), sources=args.names.split(",") if args.names else None,
        events=args.events, storage=args.storage, statics=args.statics, gas=args.gas, senders=args.senders, full=args.full,
    )  # fmt: skip
    if args.vim:
        if args.rpc:
            os.environ["RPC_URL"] = args.rpc  # the editor traces with the same node
        flags = [f"--{args.view}"] if args.view != "trace" else []
        flags += [f"--no-{flag}" for flag, on in (("events", args.events), ("storage", args.storage), ("static", args.statics), ("gas", args.gas), ("addresses", args.addresses)) if not on]
        flags += [f"--{flag}" for flag, on in (("senders", args.senders), ("full", args.full)) if on]
        flags += (["--names", args.names] if args.names else []) + (["--width", str(args.width)] if args.width else [])
        open_in_vim(text, [sys.executable, "-m", "vote_trace", "--color", "never"] + flags)
    try:
        sys.stdout.write(text)
    except BrokenPipeError:  # a pager that was closed
        pass
    return 0


if __name__ == "__main__":
    sys.exit(main())
