"""Names of contracts, each kept with the source that gave it.

A trace names an address by a list of {"name", "source"}, the most trusted first, so a reader can tell a name
written by hand from one that a verified source gives, and an interface can leave any source out:

    label       given in the script (`recorded.label`) or by the library itself
    curve       the deployments list of the Curve documentation (github.com/curvefi/docs)
    curve-api   pools and gauges of api.curve.finance
    token       the symbol the contract itself answers with, read from the chain: anyone can deploy any symbol
    sourcify    the name of the verified source; of the implementation, for a proxy
    etherscan   the same from Etherscan (asked with ETHERSCAN_API_KEY, where Sourcify has nothing)
    blockscout  the same from the Blockscout of the chain (where the others have nothing)

Only chain ids and addresses are sent. Every answer is cached on disk.
"""
from __future__ import annotations

import json
import os
import time
from typing import Optional

import requests

CACHE = os.path.expanduser("~/.cache/curve-voting-lib")
SOURCES = ("label", "curve", "curve-api", "token", "sourcify", "etherscan", "blockscout")
DEPLOYMENTS = "https://raw.githubusercontent.com/curvefi/docs/main/static/deployments.json"
GAUGES = "https://api.curve.finance/v1/getAllGauges"
SOURCIFY = "https://sourcify.dev/server/v2/contract"
ETHERSCAN = "https://api.etherscan.io/v2/api"
# How the Curve lists call a chain.
CHAIN_IDS = {
    "ethereum": 1, "optimism": 10, "xdc": 50, "bsc": 56, "gnosis": 100, "xdai": 100, "unichain": 130, "polygon": 137,
    "monad": 143, "sonic": 146, "x-layer": 196, "tac": 239, "fantom": 250, "fraxtal": 252, "stable": 988,
    "hyperliquid": 999, "moonbeam": 1284, "kava": 2222, "robinhood": 4663, "mantle": 5000, "arc": 5042, "base": 8453,
    "plasma": 9745, "arbitrum": 42161, "celo": 42220, "etherlink": 42793, "avalanche": 43114, "ink": 57073,
    "plume": 98866, "taiko": 167000, "aurora": 1313161554,
}  # fmt: skip
BLOCKSCOUT = {
    1: "https://eth.blockscout.com", 10: "https://optimism.blockscout.com", 100: "https://gnosis.blockscout.com",
    137: "https://polygon.blockscout.com", 239: "https://explorer.tac.build", 4663: "https://robinhoodchain.blockscout.com",
    8453: "https://base.blockscout.com", 42161: "https://arbitrum.blockscout.com", 42793: "https://explorer.etherlink.com",
    57073: "https://explorer.inkonchain.com", 98866: "https://explorer.plume.org",
}  # fmt: skip
UNNAMED = {"", "Vyper_contract"}  # what an explorer calls a source with no name


def _cached(name: str, fetch, age: Optional[float] = None):
    """What `fetch` returns, kept in a file of the cache; asked again once the file is older than `age` seconds."""
    path = os.path.join(CACHE, name)
    if os.path.exists(path) and (age is None or time.time() - os.path.getmtime(path) < age):
        try:
            return json.load(open(path))
        except (OSError, ValueError):
            pass
    try:
        found = fetch()
    except Exception:  # no network: an old answer is better than none
        try:
            return json.load(open(path))
        except (OSError, ValueError):
            return None
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        json.dump(found, open(path, "w"))
    except OSError:
        pass
    return found


def _text(url: str) -> str:
    response = requests.get(url, timeout=20)
    response.raise_for_status()
    return response.text


def _get(url: str, **params):
    response = requests.get(url, params=params or None, timeout=20)
    response.raise_for_status()
    return response.json()


def _walk(node, path=()):
    if isinstance(node, dict):
        for key, value in node.items():
            yield from _walk(value, path + (key,))
    elif isinstance(node, str) and node.startswith("0x") and len(node) == 42:
        yield path, node


def curve_deployments() -> dict:
    """chain id -> address -> name, from the deployments list of the Curve documentation."""

    def fetch():
        out: dict = {}
        for chain, groups in _get(DEPLOYMENTS).items():
            if chain in CHAIN_IDS and isinstance(groups, dict):
                for path, address in _walk(groups):
                    out.setdefault(str(CHAIN_IDS[chain]), {}).setdefault(address.lower(), "/".join(path))
        return out

    return _cached("names/curve-docs.json", fetch, age=86_400) or {}


def curve_gauges() -> dict:
    """chain id -> address -> name of the pools, LP tokens and gauges that api.curve.finance lists."""

    def fetch():
        out: dict = {}
        for gauge in _get(GAUGES)["data"].values():
            name = gauge.get("shortName") or gauge.get("name") or ""
            chain = CHAIN_IDS.get(gauge.get("blockchainId") or "ethereum")
            if not (name and chain):
                continue
            name = name.split(" (0x")[0]
            for key, kind, where in (("swap", "pool", chain), ("gauge", "gauge", chain), ("rootGauge", "root gauge", 1)):
                if gauge.get(key):
                    out.setdefault(str(where), {}).setdefault(gauge[key].lower(), f"{name} {kind}")
            if gauge.get("swap_token") and gauge["swap_token"].lower() != (gauge.get("swap") or "").lower():
                out.setdefault(str(chain), {}).setdefault(gauge["swap_token"].lower(), f"{name} LP")
        return out

    return _cached("names/curve-api.json", fetch, age=86_400) or {}


def sourcify(chain_id: int, address: str) -> dict:
    """{"abi", "name", "layout", "proxy", "implementations"} of a verified contract; empty values if it is not there."""

    def fetch():
        response = requests.get(
            f"{SOURCIFY}/{chain_id}/{address}", params={"fields": "abi,compilation,storageLayout,proxyResolution"}, timeout=20
        )
        if response.status_code not in (200, 404):
            response.raise_for_status()
        body = response.json() if response.status_code == 200 else {}
        compilation, proxy = body.get("compilation") or {}, body.get("proxyResolution") or {}
        return {
            "abi": body.get("abi") or [],
            "name": compilation.get("name") or "",
            "language": compilation.get("language") or "",
            "layout": body.get("storageLayout") or {},
            "proxy": proxy.get("proxyType") or "",
            "implementations": [i for i in proxy.get("implementations") or [] if i.get("address")],
        }

    empty = {"abi": [], "name": "", "language": "", "layout": {}, "proxy": "", "implementations": []}
    found = _cached(f"sourcify/{chain_id}_{address.lower()}.json", fetch)
    return {**empty, **found} if isinstance(found, dict) else empty


def etherscan(chain_id: int, address: str) -> dict:
    """{"abi", "name", "implementation"} from Etherscan; empty with no ETHERSCAN_API_KEY or no verified source."""
    key = os.getenv("ETHERSCAN_API_KEY")
    empty = {"abi": [], "name": "", "implementation": ""}
    if not key:
        return empty

    def fetch():
        body = _get(ETHERSCAN, chainid=chain_id, module="contract", action="getsourcecode", address=address, apikey=key)
        result = body.get("result")
        if body.get("status") != "1" or not isinstance(result, list):
            raise ValueError(result)  # a chain the plan leaves out, or a limit: not an answer to keep
        entry = result[0]
        try:
            abi = json.loads(entry.get("ABI") or "[]")
        except ValueError:
            abi = []
        return {"abi": abi, "name": entry.get("ContractName") or "", "implementation": entry.get("Implementation") or ""}

    found = _cached(f"etherscan/{chain_id}_{address.lower()}.json", fetch)
    return {**empty, **found} if isinstance(found, dict) else empty


def blockscout(chain_id: int, address: str) -> dict:
    """{"name", "token", "implementations"} from the Blockscout of a chain that has one."""
    empty = {"name": "", "token": "", "implementations": []}
    if chain_id not in BLOCKSCOUT:
        return empty

    def fetch():
        response = requests.get(f"{BLOCKSCOUT[chain_id]}/api/v2/addresses/{address}", timeout=20)
        if response.status_code == 404:
            return empty
        response.raise_for_status()
        body = response.json()
        return {
            "name": body.get("name") or "",
            "token": (body.get("token") or {}).get("symbol") or "",
            "implementations": [
                {"address": i.get("address_hash") or i.get("address"), "name": i.get("name") or ""}
                for i in body.get("implementations") or []
            ],
        }

    found = _cached(f"blockscout/{chain_id}_{address.lower()}.json", fetch)
    return {**empty, **found} if isinstance(found, dict) else empty


def token(rpc: str, chain_id: int, address: str) -> str:
    """The symbol a contract answers with, read from the chain; empty if it has none."""

    def fetch():
        body = {"jsonrpc": "2.0", "id": 1, "method": "eth_call", "params": [{"to": address, "data": "0x95d89b41"}, "latest"]}
        answer = requests.post(rpc, json=body, timeout=20).json()
        if "result" not in answer:
            if (answer.get("error") or {}).get("code") in (3, -32000, -32015):  # the call reverts: no symbol
                return ""
            raise ValueError(answer)
        raw = bytes.fromhex(answer["result"][2:])
        if len(raw) >= 96:  # a string
            raw = raw[64 : 64 + int.from_bytes(raw[32:64], "big")]
        text = raw.rstrip(b"\0").decode("utf-8", "ignore")
        return text if 0 < len(text) <= 32 and text.isprintable() else ""

    found = _cached(f"token/{chain_id}_{address.lower()}.json", fetch)
    return found if isinstance(found, str) else ""


def _of_source(found: dict, source: str) -> Optional[dict]:
    """The name a source gives: the implementation's for a proxy, with the proxy told beside it."""
    implementations = found.get("implementations") or ([{"address": found["implementation"], "name": ""}] if found.get("implementation") else [])
    inner = next((i.get("name") for i in implementations if i.get("name") and i["name"] not in UNNAMED), "")
    name = found.get("token") or inner or found.get("name") or ""
    if name in UNNAMED:
        return None
    out = {"name": name, "source": source}
    if implementations and implementations[0].get("address"):
        out["implementation"] = implementations[0]["address"]
        if found.get("name") and found["name"] != name:
            out["proxy"] = found["name"]
    return out


def lookup(chain_id: int, address: str, remote: bool = True, sources=SOURCES, rpc: Optional[str] = None) -> list[dict]:
    """Every name of an address, as [{"name", "source"}] in the order of `sources`. The lists of Curve are always
    read; the chain (through `rpc`) and Sourcify are asked when `remote`; Etherscan and Blockscout only for an
    address nothing else names."""
    key, names = address.lower(), []
    if "curve" in sources and key in curve_deployments().get(str(chain_id), {}):
        names.append({"name": curve_deployments()[str(chain_id)][key], "source": "curve"})
    if "curve-api" in sources and key in curve_gauges().get(str(chain_id), {}):
        names.append({"name": curve_gauges()[str(chain_id)][key], "source": "curve-api"})
    if not remote:
        return names
    if "token" in sources and rpc:
        symbol = token(rpc, chain_id, address)
        if symbol:
            names.append({"name": symbol, "source": "token"})
    if "sourcify" in sources:
        found = _of_source(sourcify(chain_id, address), "sourcify")
        if found:
            names.append(found)
    for source, ask in (("etherscan", etherscan), ("blockscout", blockscout)):
        if not names and source in sources:
            found = _of_source(ask(chain_id, address), source)
            if found:
                names.append(found)
    return names
