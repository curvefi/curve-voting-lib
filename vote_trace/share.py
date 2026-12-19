"""A document under a key, so that the key is passed on and not the document.

The key is the IPFS hash (CID) of the document. `pin` puts the document on IPFS through Pinata, with the token
that pins the description of a vote already (PINATA_JWT), and gives the key; `fetch` reads the document a key
names from a public gateway. The page does the same in the browser: `<page>#<key>` opens the vote.

A key that names the bytes themselves (`bafkrei...`, what a document under 256 KiB gets) is checked: the sha-256
of what a gateway gives is the one in the key, so no gateway is trusted. A longer document gets a key of
another kind, which is not checked here; the check of the rows against the script (`document.verify`) holds for
any document, wherever it came from.

    key = share.pin(document)         # "bafkrei..."
    document = share.fetch(key)
"""

from __future__ import annotations

import base64
import hashlib
import json
import os
import re
from typing import Optional

import requests

# Public gateways come and go: the first that gives the bytes the key names is taken, so none is trusted and
# one that works is enough. VOTE_TRACE_GATEWAYS (addresses with commas) puts gateways of your own before these.
GATEWAYS = (
    "https://ipfs.filebase.io/ipfs/", "https://gateway.pinata.cloud/ipfs/", "https://gw.ipfs-lens.dev/ipfs/",
    "https://ipfs.io/ipfs/", "https://dweb.link/ipfs/",
)  # fmt: skip
PINATA = "https://api.pinata.cloud/pinning/pinJSONToIPFS"  # the endpoint `voting` pins descriptions with
KEY = re.compile(r"Qm[1-9A-HJ-NP-Za-km-z]{44}|b[a-z2-7]{58,}")


def is_key(text: str) -> bool:
    return bool(KEY.fullmatch(text))


def digest(key: str) -> Optional[bytes]:
    """The sha-256 a key names, where it names one of the bytes themselves (a raw CID); None for another kind."""
    if not key.startswith("b"):
        return None
    try:
        raw = base64.b32decode(key[1:].upper() + "=" * (-len(key[1:]) % 8))
    except ValueError:
        return None
    # version 1, raw bytes (0x55), sha2-256 (0x12) of 32 bytes
    return raw[4:36] if len(raw) >= 36 and raw[:4] == b"\x01\x55\x12\x20" else None


def gateways() -> tuple:
    own = tuple(g.strip().rstrip("/") + "/" for g in os.getenv("VOTE_TRACE_GATEWAYS", "").split(",") if g.strip())
    return own + GATEWAYS


def fetch(key: str, gateways=None) -> dict:
    """The document a key names, from the first gateway that gives it. One that gives other bytes than the key
    names is passed over."""
    assert is_key(key), f"{key} is not a key of a document"
    want, failed = digest(key), []
    for gateway in gateways or globals()["gateways"]():
        try:
            response = requests.get(gateway + key, timeout=15)
            response.raise_for_status()
            if want and hashlib.sha256(response.content).digest() != want:
                raise ValueError("gave other bytes than the key names")
            return json.loads(response.content)
        except Exception as error:
            failed.append(f"{gateway.split('/')[2]}: {error}")
    raise AssertionError(f"no gateway gave the document of {key} ({'; '.join(failed)})")


def pin(document: dict) -> str:
    """Put a document on IPFS and give its key. It is public from then on, and cannot be taken back."""
    token = os.getenv("PINATA_JWT")
    assert token, "PINATA_JWT is not set: the token of Pinata that pins the description of a vote pins its document too"
    body = {
        "pinataContent": document,
        "pinataMetadata": {"name": f"vote_trace_{(document.get('script_hash') or '0x')[2:12]}.json"},
        "pinataOptions": {"cidVersion": 1},
    }
    response = requests.post(PINATA, json=body, headers={"Authorization": f"Bearer {token}"}, timeout=60)
    assert response.ok, f"the document was not pinned: HTTP {response.status_code} {response.text[:200]}"
    return response.json()["IpfsHash"]


def link(key: str) -> Optional[str]:
    """The address that opens the document of a key, where the page is hosted (VOTE_TRACE_SITE)."""
    site = os.getenv("VOTE_TRACE_SITE")
    return f"{site.rstrip('/')}/#{key}" if site else None
