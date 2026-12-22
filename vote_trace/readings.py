"""What a value of a call means beyond its digits.

A document (`vote_trace.document`) keeps every argument as it is in the calldata. Where the library can tell how a value
is read, it writes that next to it, with where the reading comes from, as it does for names:

    {"name": "_new_fee", "type": "uint256", "value": "2000000",
     "reading": {"text": "0.02% · 2 bps", "base": "1e10", "source": "name"}}
    {"name": "gauge_type", "type": "int128", "value": "5",
     "reading": {"text": "Ethereum (crypto pools)", "source": "curve"}}

    name        told by the name of the argument: a fee is a share of 1e10 in the pools and of 1e18 in the markets
                of crvUSD and of lending, and which of the two is told by its size; a `..._fee_multiplier` is a
                count of 1e10, a `..._percentage` a share of 1e18. A hint, not a claim.
    curve       the documentation of Curve (github.com/curvefi/docs): the names of the types of gauges.

`annotate` adds the readings to a document; `vote_trace.record` calls it for every document it makes, and a document
made before can be passed through it again.
"""
from __future__ import annotations

import re
from typing import Optional

from vote_trace import names

GAUGE_CONTROLLER = "0x2f50d538606fa9edd2b11e2446beb18c9d5846bb"
GAUGE_TYPES = "https://raw.githubusercontent.com/curvefi/docs/main/docs/developer/gauges/gauge-controller.md"
FEE = re.compile(r"(^|_)fee$")
GAUGE_TYPE = re.compile(r"^(gauge_)?type(_id)?$")


def _decimal(value: int, decimals: int) -> str:
    """value / 10**decimals, exact, with no trailing zeros."""
    whole, fraction = divmod(value, 10**decimals)
    digits = str(fraction).rjust(decimals, "0").rstrip("0")
    return f"{whole}.{digits}" if digits else str(whole)


def share(value: int, base: int) -> str:
    """A share of 10**base as a percentage and in basis points: 2000000 of 1e10 is `0.02% · 2 bps`."""
    return f"{_decimal(value, base - 2)}% · {_decimal(value, base - 4)} bps" if value else "0%"


def fee(value: int) -> Optional[dict]:
    """A fee by its size: no pool fee is above 1e10 and no fee of a market below it."""
    base = 10 if value <= 10**10 else 18 if value <= 10**18 else None
    return {"text": share(value, base), "base": f"1e{base}", "source": "name"} if base else None


def gauge_types() -> dict:
    """{"0": "Ethereum (stable pools)", ...}: the table of gauge types of the documentation of Curve."""

    def fetch():
        text = names._text(GAUGE_TYPES)
        table = text[text.index("## Gauge Types") :].split("\n### ")[0]
        found = {number: name for name, number in re.findall(r"`([^`|]+)`\s*\|\s*`(\d+)`", table)}
        assert found, "no table of gauge types in the documentation"
        return found

    return names._cached("gauge-types.json", fetch, 86400) or {}


def of(arg: dict, chain_id=None, address: str = "", owner: str = "", remote: bool = True) -> Optional[dict]:
    """The reading of an argument {"name", "type", "value"} of a call or an event of `address`, if there is one.
    `owner` is the function for a returned value, which often has no name of its own."""
    value, kind = arg.get("value"), arg.get("type") or ""
    if not (isinstance(value, str) and value.lstrip("-").isdigit() and "int" in kind and not kind.endswith("]")):
        return None
    number, name = int(value), (arg.get("name") or "").strip("_").lower()
    if str(chain_id) == "1" and address.lower() == GAUGE_CONTROLLER and (GAUGE_TYPE.match(name) or (not name and owner == "gauge_types")):
        found = (gauge_types() if remote else {}).get(value)
        return {"text": found, "source": "curve"} if found else None
    if number < 0 or kind.startswith("int"):
        return None
    if name.endswith("fee_multiplier") and 0 < number <= 10**14:
        return {"text": f"×{_decimal(number, 10)}", "base": "1e10", "source": "name"}
    if FEE.search(name):
        return fee(number)
    if name.endswith("percentage") and 10**12 <= number <= 10**18:  # a share of 1e18 by its own name
        return {"text": share(number, 18), "base": "1e18", "source": "name"}
    return None


def annotate(document: dict, remote: bool = True) -> dict:
    """Write the readings into a document of schema 2: for the arguments of every call, of what it returned and of
    every event, on the chain where the call runs."""

    def read(args, chain_id, address, owner=""):
        for arg in args or []:
            found = of(arg, chain_id, address, owner, remote)
            if found:
                arg["reading"] = found
            else:
                arg.pop("reading", None)

    def walk(frame, chain_id):
        decoded = frame.get("decoded") or {}
        read(decoded.get("args"), chain_id, frame.get("to") or "")
        read(decoded.get("returns"), chain_id, frame.get("to") or "", decoded.get("function") or "")
        for log in frame.get("logs") or []:
            read((log.get("decoded") or {}).get("args"), chain_id, log.get("address") or "")
        for inner in (frame.get("carries") or []) + (frame.get("calls") or []):
            walk(inner, chain_id)

    for action in document.get("actions") or []:
        walk(action["trace"], 1)
        for call in (action.get("broadcast") or {}).get("calls", []):
            walk(call, action["broadcast"].get("chain"))
    for frame in document.get("unmatched") or []:
        walk(frame, None)
    return document
