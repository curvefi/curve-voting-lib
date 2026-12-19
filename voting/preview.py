"""The page of traces: one list of votes, a row for every call, as a transaction trace is read.

A vote is the row of its `executeVote` (of `newVote` while it is not created). Under it stand its actions, each
marked with the chain it runs on; under a broadcast, the calls of the other chain; under a call that hands calldata
on (`execute` of an owner proxy), the call it carries. That much is read from the script alone. One level deeper
are the inner calls of the simulation, with their gas. One self-contained HTML file with no outside resources.

    python -m voting.preview vote.json [more.json ...] > votes.html

An interface with its own look reads the same JSON (`voting.trace`) and draws it itself.
"""
from __future__ import annotations

import html
import json
import re
import sys

from voting.trace import MESSAGES, _split

esc = html.escape


def _id(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-") or "vote"


def _label(doc: dict, chain: str, address: str):
    labels, key = doc.get("labels", {}), address.lower()
    return labels.get(str(chain), {}).get(key) or labels.get("*", {}).get(key)


def _who(doc: dict, chain: str, address: str) -> str:
    """An address inside a row: its name where it has one, the address itself otherwise."""
    name, info = _label(doc, chain, address), doc.get("chains", {}).get(str(chain), {})
    text, title = esc(name) if name else address, esc(f"{address} · {info.get('name', chain)}")
    css = "who" if name else "who raw"
    if info.get("explorer"):
        return f'<a class="{css}" href="{esc(info["explorer"])}/address/{address}" title="{title}">{text}</a>'
    return f'<span class="{css}" title="{title}">{text}</span>'


def _value(doc: dict, chain: str, value, kind: str = "") -> str:
    if kind == MESSAGES:  # the calls a broadcast carries are the rows under it
        return f'<span class="muted">[{len(value)} call{"" if len(value) == 1 else "s"} ↓]</span>'
    if isinstance(value, list):
        inner = _split(kind[1 : kind.rindex(")")]) if kind.startswith("(") and not kind.endswith("]") else None
        item = kind[: kind.rindex("[")] if kind.endswith("]") else ""
        return "[" + ", ".join(_value(doc, chain, v, inner[i] if inner and i < len(inner) else item) for i, v in enumerate(value)) + "]"
    if isinstance(value, bool):
        return str(value).lower()
    if kind == "address":
        return _who(doc, chain, value)
    if isinstance(value, str) and value.startswith("0x") and (kind.startswith("bytes") or not kind):
        size = (len(value) - 2) // 2
        return f'<span class="hex" title="{value}">{value[:18]}… ({size} bytes)</span>' if size > 12 else value
    if isinstance(value, str) and re.fullmatch(r"-?\d+", value):
        return f"{int(value):,}".replace(",", " ") if len(value) > 5 else value
    return esc(str(value))


BADGE = {"call": "CALL", "delegatecall": "D·CALL", "staticcall": "S·CALL", "create": "CREATE"}
DOWN = '<span class="muted">[{} ↓]</span>'


def _gas(gas: int) -> str:
    return f"{gas / 1e6:.3f}M" if gas >= 1_000_000 else f"{gas:,}"


def _count(number: int, noun: str) -> str:
    return f"{number} {noun}{'' if number == 1 else 's'}"


def _call(doc: dict, chain: str, frame: dict) -> str:
    """One call as a trace writes it: (who => whom).function(arguments), and how it ended if it failed."""
    if frame.get("precompile"):
        target, call = '<span class="muted">precompile</span>', f'.<span class="fn">{esc(frame["precompile"])}</span>()'
    else:
        target = _who(doc, chain, frame["to"])
        if frame.get("function") is None:
            size = (len(frame["data"]) - 10) // 2
            name = f'<span class="fn unknown">{frame["selector"]}</span>' if frame.get("selector") else '<span class="fn">fallback</span>'
            call = f'.{name}({f"""<span class="muted">{size} bytes</span>""" if size > 0 else ""})'
        elif frame.get("args") is None:
            call = f'.<span class="fn">{esc(frame["function"])}</span>(<span class="muted">not decoded</span>)'
        else:
            args = ", ".join(
                (f'<span class="arg">{esc(a["name"])}</span> = ' if a["name"] else "")
                # the call that this one hands on is the row under it
                + (DOWN.format("call") if a["type"] == "bytes" and frame.get("carries") else _value(doc, chain, a["value"], a["type"]))
                for a in frame["args"]
            )
            call = f'.<span class="fn">{esc(frame["function"])}</span>({args})'
    who = f'({_who(doc, chain, frame["from"])} <span class="to">=&gt;</span> {target})' if frame.get("from") else target
    value = f'<span class="arg">{{value: {int(frame["value"]) / 1e18:g}}}</span>' if int(frame.get("value") or 0) else ""
    failed = ""
    if frame["failed"]:
        failed = f' <span class="to">=&gt;</span> <span class="err">revert{": " + esc(frame["revert"]) if frame.get("revert") else ""}</span>'
    return f"{who}{call}{value}{failed}"


def _row(css: str, badge: str, depth: int, text: str, number="", tag: str = "div") -> str:
    return (
        f'<{tag} class="row {css}"><span class="meta"><span class="n">{number}</span><span class="op">{badge}</span></span>'
        f'<span class="line" style="--d:{depth}"><span class="tw"></span>{text}</span></{tag}>'
    )


def _node(css: str, badge: str, depth: int, text: str, kids: str, number="", opened: bool = False, key: str = "") -> str:
    if not kids:
        return _row(css, badge, depth, text, number)
    was = (' open data-open="1"' if opened else "") + (f' id="{key}"' if key else "")
    return f'<details class="node"{was}>{_row(css, badge, depth, text, number, "summary")}{kids}</details>'


def _inner(doc: dict, chain: str, frame: dict, depth: int) -> str:
    """A call of the simulation with what it calls: the kind of the call before it, its gas after it."""
    kids = "".join(_inner(doc, chain, c, depth + 1) for c in frame["calls"])
    text = f'{_call(doc, chain, frame)} <span class="gas">{_gas(frame["gas"])} gas</span>'
    return _node(frame["kind"] + (" failed" if frame["failed"] else ""), BADGE.get(frame["kind"], frame["kind"]), depth, text, kids)


def _first(doc: dict, chain: str, frame: dict, depth: int, number="", first: str = "") -> str:
    """A call the script itself tells of, marked with its chain. Under it the calls it carries (`first`: those of a
    broadcast, on their chain), then the inner calls of the simulation, folded."""
    own, simulated = first, list(frame["calls"])
    for carried in frame.get("carries", ()):
        made = next((c for c in simulated if c["to"].lower() == carried["to"].lower() and c["data"] == carried["data"]), None)
        if made:  # the simulation made this very call: its row takes the outcome and the inner calls
            simulated.remove(made)
            carried = dict(carried, failed=made["failed"], revert=made.get("revert"), calls=made["calls"], gas=made["gas"])
        own += _first(doc, chain, carried, depth + 1)
    inner = "".join(_inner(doc, chain, c, depth + (2 if own else 1)) for c in simulated)
    if own and inner:
        text = f'<span class="muted">simulated: {_count(len(simulated), "inner call")}, {_gas(frame["gas"])} gas</span>'
        inner = _node("note", "", depth + 1, text, inner)
    name = doc.get("chains", {}).get(str(chain), {}).get("name", f"chain {chain}")
    css = ("eth" if str(chain) == "1" else "there") + (" failed" if frame["failed"] else "")
    return _node(css, esc(name), depth, _call(doc, chain, frame), own + inner, number, opened=bool(own))


def _action(doc: dict, number: int, action: dict) -> str:
    trace, broadcast = action["trace"], action.get("broadcast")
    if not broadcast:
        return _first(doc, "1", trace, 1, number)
    chain = str(broadcast["chain"]) if broadcast["chain"] else "?"
    calls = [dict(c, **{"from": c["from"] or broadcast.get("agent") or ""}) for c in broadcast["calls"]]
    return _first(doc, "1", trace, 1, number, first="".join(_first(doc, chain, c, 2) for c in calls))


def _vote(doc: dict, key: str, heading: str, opened: bool) -> str:
    """A vote as one row, the call that executes it (or creates it), with its actions under it."""
    actions, executed, new = doc["actions"], doc.get("executed"), doc.get("new_vote")
    voting, tail = _who(doc, "1", doc["dao"]["voting"]), []
    if doc.get("vote_id") is not None or not new:
        call = f'{voting}.<span class="fn">executeVote</span>(<span class="arg">_voteId</span> = {doc.get("vote_id")})'
    else:
        call = (
            f'{voting}.<span class="fn">newVote</span>(<span class="arg">_executionScript</span> = '
            f'{DOWN.format(_count(len(actions), "call"))}, <span class="arg">_metadata</span> = "{esc(new.get("metadata") or "")}")'
        )
        tail.append(f'<button type="button" data-copy="{new["data"]}">copy calldata</button>')
    if executed:  # a transaction that exists is traced in full by the tools made for that
        tx = executed["tx"]
        tail.append(
            f'<span class="muted">tx</span> <a href="https://etherscan.io/tx/{tx}">{tx}</a> '
            f'<a href="https://dashboard.tenderly.co/tx/mainnet/{tx}">Tenderly</a> <a href="https://app.blocksec.com/explorer/tx/eth/{tx}">Phalcon</a>'
        )
    failed = sum(1 for a in actions if a["trace"]["failed"] or any(c["failed"] for c in (a.get("broadcast") or {}).get("calls", [])))
    if failed:
        tail.append(f'<span class="err">{_count(failed, "action")} with a revert</span>')
    text = " ".join(part for part in (heading, doc.get("description") or "") if part)
    if text:
        tail.append(f'<span class="muted" title="{esc(text)}">{esc(text[:150])}{"…" if len(text) > 150 else ""}</span>')
    rows = "".join(_action(doc, i, a) for i, a in enumerate(actions, 1))
    for note in sorted({a["broadcast"]["note"] for a in actions if (a.get("broadcast") or {}).get("note")}):
        rows += _row("note", "", 1, f'<span class="muted">other chains: {esc(note)}</span>')
    if doc.get("gas"):
        rows += _row("note", "", 1, f'<span class="muted">simulated: executeVote takes {_gas(doc["gas"])} gas</span>')
    return _node("vote", "vote", 0, call + "".join(f'<span class="tail">{part}</span>' for part in tail), rows, opened=opened, key=key)


def render(*documents: dict, names=None, title: str = "Curve DAO votes: what they call") -> str:
    """The page of one trace or of many, as one list. `names` puts a name before the description of each vote."""
    names, keys = list(names or []), []
    for i, doc in enumerate(documents):
        assert doc.get("schema") == 1, "unknown trace schema"
        key = _id(names[i] if i < len(names) else f"vote-{doc['vote_id']}" if doc.get("vote_id") is not None else f"vote-{i + 1}")
        while key in keys:
            key += "-x"
        keys.append(key)
    rows = "".join(
        _vote(doc, keys[i], names[i] + ":" if i < len(names) else "", opened=len(documents) <= 3) for i, doc in enumerate(documents)
    )
    return f"""<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>{esc(title)}</title>
<style>{STYLE}</style></head><body><main>
<header><h1>{esc(title)}</h1>
<p class="muted">A row is a call. Under a vote: its actions, each marked with the chain it runs on, and under a call the calls it carries to another chain or contract. <button type="button" data-all>expand all</button></p></header>
<div class="trace"><div class="rows">{rows}</div></div>
</main><script>{SCRIPT}</script></body></html>
"""


STYLE = """
:root { --bg: #f6f7f9; --surface: #fff; --fg: #1b2330; --muted: #6b7889; --line: #dfe4ea; --accent: #1b62b3;
  --risk: #c0392b; --arg: #b06a00; --fn: #7a3e9d; --risk-bg: #fcebe7; --hover: #f0f3f7; --eth: #6b4fbb; --there: #0e7a6c;
  --body: system-ui, -apple-system, "Segoe UI", sans-serif; --mono: ui-monospace, "SF Mono", Menlo, Consolas, monospace; }
@media (prefers-color-scheme: dark) { :root { --bg: #11161c; --surface: #171e26; --fg: #e4eaf0; --muted: #8f9dad;
  --line: #2a3541; --accent: #7db4f0; --risk: #f0907a; --arg: #e0a955; --fn: #c9a3e6; --risk-bg: #3a211c;
  --hover: #1f2933; --eth: #a996ee; --there: #5fd0bf; color-scheme: dark } }
body { background: var(--bg); color: var(--fg); font-family: var(--body); font-size: 14px; line-height: 1.5; margin: 0; padding: 16px 12px 48px; }
main { display: flex; flex-direction: column; gap: 10px; }
header { display: flex; flex-wrap: wrap; align-items: baseline; gap: 4px 16px; }
h1 { font-size: 17px; line-height: 1.3; margin: 0; }
p { margin: 0; }
.muted { color: var(--muted); }
header .muted { font-size: 12.5px; }
a { color: var(--accent); text-underline-offset: 2px; }
a:focus-visible, summary:focus-visible, button:focus-visible { outline: 2px solid var(--accent); outline-offset: -2px; }
button { font: inherit; color: var(--accent); background: none; border: 0; padding: 0; cursor: pointer; text-decoration: underline; text-underline-offset: 2px; }
.trace { background: var(--surface); border: 1px solid var(--line); border-radius: 4px; overflow-x: auto; font-family: var(--mono); font-size: 12.5px; line-height: 21px; }
.rows { width: max-content; min-width: 100%; }
.row { display: flex; align-items: center; white-space: nowrap; padding-right: 16px; }
summary.row { cursor: pointer; list-style: none; }
summary.row::-webkit-details-marker { display: none; }
.meta { position: sticky; left: 0; z-index: 1; background: var(--surface); display: grid; grid-template-columns: 20px 78px; gap: 6px; padding: 0 10px 0 6px; align-items: center; flex: none; align-self: stretch; }
.row:hover, .row:hover .meta { background: var(--hover); }
.row.failed, .row.failed .meta { background: var(--risk-bg); }
details.node:not(:first-child) > summary.vote { border-top: 1px solid var(--line); }
.row.vote { line-height: 26px; }
.n { color: var(--muted); text-align: right; font-size: 11.5px; }
.op { --c: #7d8794; font-size: 10px; line-height: 15px; letter-spacing: 0.04em; text-align: center; text-transform: uppercase; border-radius: 3px;
  overflow: hidden; text-overflow: ellipsis; color: color-mix(in srgb, var(--c) 78%, var(--fg));
  background: color-mix(in srgb, var(--c) 12%, transparent); border: 1px solid color-mix(in srgb, var(--c) 32%, transparent); }
.op:empty { background: none; border-color: transparent; }
.eth .op { --c: var(--eth); }
.there .op { --c: var(--there); }
.vote .op { --c: var(--fg); font-weight: 600; }
.staticcall .op { --c: #2f7fbd; }
.create .op { --c: #c58a00; }
.line { padding-left: calc(var(--d) * 20px); }
.tw { display: inline-block; width: 14px; color: var(--muted); }
summary .tw::before { content: "›"; display: inline-block; }
details[open] > summary .tw::before { transform: rotate(90deg); }
.who { color: var(--accent); text-decoration: none; }
a.who:hover { text-decoration: underline; }
.who.raw { color: var(--fg); }
.fn { color: var(--fn); }
.fn.unknown { text-decoration: underline dotted; }
.arg { color: var(--arg); }
.to, .err { color: var(--risk); }
.hex { color: var(--muted); text-decoration: underline dotted; }
.gas { color: var(--muted); font-size: 11.5px; margin-left: 6px; }
.tail { margin-left: 14px; }
.tail a + a { margin-left: 6px; }
"""

SCRIPT = """
document.querySelectorAll('[data-copy]').forEach(b => b.addEventListener('click', async e => {
  e.preventDefault();
  try { await navigator.clipboard.writeText(b.dataset.copy); b.textContent = 'copied'; } catch (err) { b.textContent = 'copying is not allowed here'; }
}));
document.querySelectorAll('[data-all]').forEach(b => b.addEventListener('click', () => {
  const open = b.textContent === 'expand all';
  document.querySelectorAll('.trace details').forEach(d => { d.open = open || d.dataset.open === '1'; });
  b.textContent = open ? 'collapse' : 'expand all';
}));
"""


def main(argv=None):
    """python -m voting.preview trace.json [more.json ...] > page.html"""
    argv = sys.argv[1:] if argv is None else argv
    if not argv:
        print(main.__doc__)
        return 1
    import os

    documents = [json.load(open(path)) for path in argv]
    sys.stdout.write(render(*documents, names=[os.path.splitext(os.path.basename(p))[0] for p in argv]))
    return 0


if __name__ == "__main__":
    sys.exit(main())
