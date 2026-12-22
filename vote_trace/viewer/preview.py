"""The page of traces: one list of votes, a row for every call, as a transaction trace is read.

The page is drawn in the browser by `viewer/vote-trace.js` from the JSON documents of `vote_trace.document`, so another
interface can take the same file, or draw the same documents itself. What it shows is checked in the browser
against the calldata that would be signed (`VoteTrace.verify`): the rows of a vote are what its script says.

    python -m vote_trace.viewer.preview vote.json [more.json ...] > votes.html        one file with everything inside
    python -m vote_trace.viewer.preview --serve vote.json                             the same on http://localhost:8642,
                                                                           where a browser wallet can send newVote
    python -m vote_trace.viewer.preview --site out vote.json [more.json ...]          out/index.html and out/votes/*.json,
                                                                           each vote loaded when it is opened

A vote is the row of its `executeVote` (of `newVote` while it is not created). Under it stand its actions, each
marked with the chain it runs on; under a broadcast, the calls of the other chain; under a call that hands calldata
on (`execute` of an owner proxy), the call it carries. That much is read from the script alone. Deeper are the
calls of the simulation with their events and the storage they write.
"""
from __future__ import annotations

import html
import json
import os
import re
import sys
import time
from typing import Optional

VIEWER = os.path.dirname(os.path.abspath(__file__))
TITLE = "Curve DAO votes as call traces"
LEAD = (
    "A row is a call. Under a vote: its actions, each marked with the chain it runs on, and under a call the calls "
    "it carries to another chain or contract. Click any name, number or function for what is behind it."
)


NOTE = (
    "The facts of a vote are what the library writes for a vote it checked (<code>vote-trace vote.py --facts</code>): "
    "the call that creates it, and the script its author wrote it as, with its checks. Pasted or dropped here, they do not leave this page; the page "
    "reads the calls from the calldata that would be signed, and asks the Curve docs and Sourcify for names and ABIs "
    "(chain ids and addresses are sent). Their key is their IPFS hash (<code>vote-trace vote.py --pin</code>): this "
    "page with <code>#key</code> after its address opens the vote, read from public gateways and checked against the key."
)


def _id(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-") or "vote"


def _frames(doc: dict):
    """Every simulated call of a document of schema 2."""

    def walk(frame):
        yield frame
        for child in frame.get("calls") or []:
            yield from walk(child)

    for action in doc["actions"]:
        yield from walk(action["trace"])
        for call in (action.get("broadcast") or {}).get("calls", []):
            yield from walk(call)


def status(doc: dict, now: Optional[float] = None) -> str:
    """How a vote stands: draft (not created), open, passed (can be executed), rejected or executed."""
    state = doc.get("state")
    if doc.get("executed") or (state or {}).get("executed"):
        return "executed"
    if doc.get("vote_id") is None:
        return "draft"
    if not state:
        return "created"
    if state["open"] and (now or time.time()) < state["start"] + state.get("vote_time", 604800):
        return "open"
    yea, nay, unit = int(state["yea"]), int(state["nay"]), 10**18
    passes = yea * unit > int(state["support_required"]) * (yea + nay) and yea * unit > int(state["min_accept_quorum"]) * int(state["voting_power"])
    return "passed" if passes else "rejected"


def head(doc: dict) -> dict:
    """What a list tells of a vote before its document is loaded: `VoteTrace.head` of the page, for a site."""
    assert doc.get("schema") == 2, "a head is made of a document of schema 2"
    frames = list(_frames(doc))
    first = [f for a in doc["actions"] for f in [a["trace"]] + (a.get("broadcast") or {}).get("calls", [])]
    return {
        "key": None if doc.get("vote_id") is None else f"{doc['dao']['name']}-{doc['vote_id']}",
        "dao": doc["dao"]["name"],
        "vote_id": doc.get("vote_id"),
        "state": doc.get("state"),
        "status": status(doc),
        "description": doc.get("description") or "",
        "start": (doc.get("state") or {}).get("start"),
        "actions": len(doc["actions"]),
        "calls": len(frames),
        "logs": sum(len(f.get("logs") or []) for f in frames),
        "writes": sum(len(f.get("storage") or []) for f in frames),
        "reverts": sum(1 for f in first if f.get("error")),
        "chains": [c.get("name") or i for i, c in (doc.get("chains") or {}).items()],
        "gasUsed": int(doc["gasUsed"], 16) if doc.get("gasUsed") else 0,
        "executed": doc.get("executed"),
    }


def _asset(name: str) -> str:
    return open(os.path.join(VIEWER, name), encoding="utf-8").read()


def _json(value) -> str:
    """JSON that can stand inside a script element."""
    return json.dumps(value, separators=(",", ":")).replace("</", "<\\/").replace("<!--", "<\\!--")


def page(votes: list[dict], title: str = TITLE, lead: str = LEAD, note: str = "") -> str:
    """The page of votes, each {"doc": document} or {"src": address of its JSON, "head": `head(document)`}, with
    "name" to put before its description and "key" for its anchor."""
    esc = html.escape
    return f"""<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>{esc(title)}</title>
<style>{_asset("vote-trace.css")}</style></head><body><main>
<header><h1>{esc(title)}</h1>
<p class="muted">{esc(lead)}</p></header>
<div id="votes"></div>
<footer>{note or NOTE}</footer>
</main>
<script type="application/json" id="votes-data">{_json(votes)}</script>
<script>{_asset("vote-trace.js")}</script>
<script>VoteTrace.mount(document.getElementById("votes"), JSON.parse(document.getElementById("votes-data").textContent), {{open: true}});</script>
</body></html>
"""


def _keys(documents, names) -> list[str]:
    """The anchor of each vote: its name, or the DAO and the number of the vote. A name that only repeats the
    number is not written before the description again."""
    keys: list[str] = []
    for i, doc in enumerate(documents):
        assert doc.get("schema") in (1, 2, 3), "unknown schema of a vote"
        dao = doc["dao"] if isinstance(doc["dao"], str) else doc["dao"]["name"]  # the facts of a vote name a DAO of Curve
        own = f"{dao}-{doc['vote_id']}" if doc.get("vote_id") is not None else f"vote-{i + 1}"
        key = _id(names[i] if i < len(names) else own)
        if i < len(names) and key == _id(own):
            names[i] = ""
        while key in keys:
            key += "-x"
        keys.append(key)
    return keys


def render(*documents: dict, names=None, title: str = TITLE, lead: str = LEAD, note: str = "") -> str:
    """One self-contained page of one trace or of many, as one list; it asks for no outside resource.
    `names` puts a name before the description of each vote and makes its anchor."""
    names = list(names or [])
    keys = _keys(documents, names)
    votes = [{"doc": doc, "key": keys[i], "name": names[i] if i < len(names) else ""} for i, doc in enumerate(documents)]
    return page(votes, title, lead, note)


def site(directory: str, *documents: dict, names=None, title: str = TITLE, lead: str = LEAD, note: str = "") -> str:
    """`index.html` and `votes/<key>.json` in a directory: the list is light, a vote is loaded when it is opened.
    For any static host; from a `file://` address a browser loads no JSON, serve the directory instead."""
    names = list(names or [])
    keys = _keys(documents, names)
    os.makedirs(os.path.join(directory, "votes"), exist_ok=True)
    votes = []
    for i, doc in enumerate(documents):
        json.dump(doc, open(os.path.join(directory, "votes", keys[i] + ".json"), "w"), separators=(",", ":"))
        votes.append({"src": f"votes/{keys[i]}.json", "head": head(doc), "key": keys[i], "name": names[i] if i < len(names) else ""})
    path = os.path.join(directory, "index.html")
    open(path, "w", encoding="utf-8").write(page(votes, title, lead, note))
    return path


def serve(text: str, port: int = 8642, browse: bool = False):
    """Serve a page on localhost, where the wallet of the browser reaches it, until interrupted. `browse` opens
    it in the browser. Where the port is taken, the next free one is."""
    from http.server import BaseHTTPRequestHandler, HTTPServer

    body = text.encode()

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(200 if self.path in ("/", "/index.html") else 404)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.end_headers()
            self.wfile.write(body if self.path in ("/", "/index.html") else b"")

        def log_message(self, *args):
            pass

    server = None
    for port in range(port, port + 20):
        try:
            server = HTTPServer(("127.0.0.1", port), Handler)
            break
        except OSError:
            continue
    assert server, "no free port on localhost for the page"
    print(f"http://localhost:{port}  (Ctrl-C to stop)", file=sys.stderr, flush=True)
    if browse:
        import webbrowser

        webbrowser.open(f"http://localhost:{port}")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


def main(argv=None):
    """python -m vote_trace.viewer.preview [--serve | --site <directory>] trace.json [more.json ...] > page.html"""
    argv = list(sys.argv[1:] if argv is None else argv)
    mode = argv.pop(0) if argv and argv[0] in ("--serve", "--site") else ""
    directory = argv.pop(0) if mode == "--site" and argv else ""
    if not argv and not directory:  # a site with no document is the page alone: a vote is pasted into it, or opened by its key
        print(main.__doc__)
        return 1
    documents = [json.load(open(path)) for path in argv]
    names = [os.path.splitext(os.path.basename(p))[0] for p in argv]
    if mode == "--site":
        print(site(directory, *documents, names=names))
    elif mode == "--serve":
        serve(render(*documents, names=names))
    else:
        sys.stdout.write(render(*documents, names=names))
    return 0


if __name__ == "__main__":
    sys.exit(main())
