from dataclasses import dataclass, field
from typing import Optional, Sequence, TYPE_CHECKING

from voting.config import DAOParameters
import voting.xgov.broadcasters as bd

if TYPE_CHECKING:
    from voting.xgov import BroadcastParams


RPC_NOT_SET = "RPC_NOT_SET"

# XYZRelayer behind MessageDigestVerifier on Curve Block Oracle
# 0x92C093c93D77d02A232228A3Cd0c734D8EaFCE01. Deployed at the same address on every chain,
# those with another route below included: they are to be moved to it later
STORAGE_PROOFS_RELAYER = "0xda06238040D85319Fd21b43B3c2F8Ae315F12E1e"
# Relayer of rollups governed through their native L1 data (Celo, Unichain, Robinhood)
ROLLUP_RELAYER = "0x9090aE8009aa0b2c96defD840470A73c90A72E1e"


@dataclass(frozen=True)
class Chain:
    id: int
    rpc: str
    broadcaster: bd.BaseBroadcaster
    relayer: str
    # defaults for `broadcast`
    params: Optional[bd.BroadcastParams] = field(default=None, compare=False)

    def agent_address(self, dao_agent: DAOParameters) -> str:
        return self.broadcaster.agent_address(self, dao_agent)

    def broadcast(
        self,
        dao_agent: DAOParameters,
        fork_params,
        messages: Sequence[tuple],
        params: Optional["BroadcastParams"] = None,
    ) -> None:
        self.broadcaster.broadcast(
            self, dao_agent, fork_params, messages, params or self.params
        )


GNOSIS = Chain(
    id=100,
    rpc=RPC_NOT_SET,
    broadcaster=bd.STORAGE_PROOFS,
    relayer=STORAGE_PROOFS_RELAYER,
)

INK = Chain(
    id=57073,
    rpc="https://rpc-gel.inkonchain.com",
    broadcaster=bd.OPTIMISM_GENERIC,
    relayer="0xd2002373543Ce3527023C75e7518C274A51ce712",
)

TAC = Chain(
    id=239,
    rpc="https://rpc.tac.build",
    broadcaster=bd.STORAGE_PROOFS,
    relayer=STORAGE_PROOFS_RELAYER,
)

POLYGON = Chain(
    id=137,
    rpc=RPC_NOT_SET,
    broadcaster=bd.STORAGE_PROOFS,
    relayer=STORAGE_PROOFS_RELAYER,
)

SONIC = Chain(
    id=146,
    rpc="https://rpc.soniclabs.com",
    broadcaster=bd.STORAGE_PROOFS_LEGACY,
    relayer="0xE5De15A9C9bBedb4F5EC13B131E61245f2983A69",
)

XDC = Chain(
    id=50,
    rpc="https://rpc.ankr.com/xdc",
    broadcaster=bd.STORAGE_PROOFS,
    relayer=STORAGE_PROOFS_RELAYER,
)

BSC = Chain(
    id=56,
    rpc=RPC_NOT_SET,
    broadcaster=bd.STORAGE_PROOFS,
    relayer=STORAGE_PROOFS_RELAYER,
)

HYPERLIQUID = Chain(
    id=999,
    rpc=RPC_NOT_SET,
    broadcaster=bd.STORAGE_PROOFS,
    relayer=STORAGE_PROOFS_RELAYER,
)

KAVA = Chain(
    id=2222,
    rpc=RPC_NOT_SET,
    broadcaster=bd.STORAGE_PROOFS,
    relayer=STORAGE_PROOFS_RELAYER,
)

CELO = Chain(
    id=42220,
    rpc="https://forno.celo.org",
    broadcaster=bd.STORAGE_PROOFS_LEGACY,
    relayer=ROLLUP_RELAYER,
)

ETHERLINK = Chain(
    id=42793,
    rpc="https://node.mainnet.etherlink.com",
    broadcaster=bd.STORAGE_PROOFS,
    relayer=STORAGE_PROOFS_RELAYER,
)

AVALANCHE = Chain(
    id=43114,
    rpc=RPC_NOT_SET,
    broadcaster=bd.STORAGE_PROOFS,
    relayer=STORAGE_PROOFS_RELAYER,
)

AURORA = Chain(
    id=1313161554,
    rpc=RPC_NOT_SET,
    broadcaster=bd.STORAGE_PROOFS,
    relayer=STORAGE_PROOFS_RELAYER,
)

PLUME = Chain(
    id=98866,
    rpc="https://rpc.plume.org",
    broadcaster=bd.STORAGE_PROOFS,
    relayer=STORAGE_PROOFS_RELAYER,
)

PLASMA = Chain(
    id=9745,
    rpc="https://rpc.plasma.to",
    broadcaster=bd.STORAGE_PROOFS,
    relayer=STORAGE_PROOFS_RELAYER,
)

MONAD = Chain(
    id=143,
    rpc="https://rpc.monad.xyz",
    broadcaster=bd.STORAGE_PROOFS,
    relayer=STORAGE_PROOFS_RELAYER,
)

STABLE = Chain(
    id=988,
    rpc="https://rpc.stable.xyz",
    broadcaster=bd.STORAGE_PROOFS,
    relayer=STORAGE_PROOFS_RELAYER,
)

ARC = Chain(
    id=5042,
    rpc="https://rpc.mainnet.arc.io",
    broadcaster=bd.STORAGE_PROOFS,
    relayer=STORAGE_PROOFS_RELAYER,
)

UNICHAIN = Chain(
    id=130,
    rpc="https://mainnet.unichain.org",
    broadcaster=bd.STORAGE_PROOFS_LEGACY,
    relayer=ROLLUP_RELAYER,
)


OPTIMISM = Chain(
    id=10,
    rpc="https://mainnet.optimism.io",
    broadcaster=bd.OPTIMISM_MAINNET,
    relayer="0x8e1e5001C7B8920196c7E3EdF2BCf47B2B6153ff",
)

FRAXTAL = Chain(
    id=252,
    rpc="https://rpc.frax.com",
    broadcaster=bd.OPTIMISM_GENERIC,
    relayer="0x7BE6BD57A319A7180f71552E58c9d32Da32b6f96",
)

MANTLE = Chain(
    id=5000,
    rpc=RPC_NOT_SET,
    broadcaster=bd.MANTLE,
    relayer="0xB50B9a0D8A4ED8115Fe174F300465Ea4686d86Df",
)

BASE = Chain(
    id=8453,
    rpc=RPC_NOT_SET,
    broadcaster=bd.BASE,
    relayer="0xCb843280C5037ACfA67b8D4aDC71484ceD7C48C9",
)


ARBITRUM = Chain(
    id=42161,
    rpc="https://arb1.arbitrum.io/rpc",
    broadcaster=bd.ARBITRUM,
    relayer="0xb7b0FF38E0A01D798B5cd395BbA6Ddb56A323830",
)


ROBINHOOD = Chain(
    id=4663,
    rpc="https://rpc.mainnet.chain.robinhood.com",
    broadcaster=bd.ARBITRUM_GENERIC,
    relayer=ROLLUP_RELAYER,
    # Not set in the broadcaster yet: (Delayed Inbox on Ethereum, refund address = DAO Vault, relayer)
    params=bd.BroadcastParams(
        destination_data=(
            "0x1A07cc4BD17E0118BdB54D70990D2158AbAD7a2D",
            "0x193110Ce1542d7371e1515BD6A2E470fDefc310D",
            ROLLUP_RELAYER,
        )
    ),
)


X_LAYER = Chain(
    id=196,
    rpc="https://rpc.xlayer.tech",
    broadcaster=bd.POLYGON_ZKEVM_X_LAYER,
    relayer="0x9D9e70CA10fE911Dee9869F21e5ebB24A9519Ade",
)


TAIKO = Chain(
    id=167000,
    rpc="https://rpc.taiko.xyz",
    broadcaster=bd.TAIKO_GENERIC,
    relayer="0xE5De15A9C9bBedb4F5EC13B131E61245f2983A69",
)
