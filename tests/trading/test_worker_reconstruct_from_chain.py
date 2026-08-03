import sys
import types
from decimal import Decimal

import pytest

from helios.constants import USDC_MINT_ADDRESS


@pytest.fixture(scope="module", autouse=True)
def _stub_modules():
    # Stub heavy external modules
    sys.modules.setdefault("solana", types.ModuleType("solana"))
    sys.modules.setdefault("solana.rpc", types.ModuleType("solana.rpc"))
    commitment = types.ModuleType("solana.rpc.commitment")

    class Finalized:  # noqa: N801
        pass

    commitment.Finalized = Finalized
    sys.modules["solana.rpc.commitment"] = commitment

    # Stub helios.config to avoid python-dotenv dependency on import
    cfg_mod = types.ModuleType("helios.config")

    class AppConfig:  # noqa: N801
        pass

    cfg_mod.AppConfig = AppConfig
    sys.modules["helios.config"] = cfg_mod

    # Stub database package and submodules to avoid psycopg2 import via __init__ side-effects
    db_pkg = types.ModuleType("helios.database")
    sys.modules["helios.database"] = db_pkg
    db_core_mod = types.ModuleType("helios.database.core")

    class DbCore:  # noqa: N801
        pass

    db_core_mod.DbCore = DbCore
    sys.modules["helios.database.core"] = db_core_mod
    db_trading_mod = types.ModuleType("helios.database.trading")

    class TradingDataAccess:  # noqa: N801
        def __init__(self, core):
            pass

    db_trading_mod.TradingDataAccess = TradingDataAccess
    sys.modules["helios.database.trading"] = db_trading_mod
    db_exc_mod = types.ModuleType("helios.database.exceptions")

    class QueryError(Exception):  # noqa: N801
        pass

    db_exc_mod.QueryError = QueryError
    sys.modules["helios.database.exceptions"] = db_exc_mod

    # Stub trading submodules imported by worker to avoid importing httpx/etc
    exec_mod = types.ModuleType("helios.trading.executor")

    class ExecutorError(Exception):
        pass

    class SlippageOnchainError(ExecutorError):
        pass

    class PermanentProgramError(ExecutorError):
        pass

    class DustTradeError(Exception):
        pass

    class JupiterExecutor:
        pass

    exec_mod.ExecutorError = ExecutorError
    exec_mod.SlippageOnchainError = SlippageOnchainError
    exec_mod.PermanentProgramError = PermanentProgramError
    exec_mod.DustTradeError = DustTradeError
    exec_mod.JupiterExecutor = JupiterExecutor
    sys.modules["helios.trading.executor"] = exec_mod

    reg_mod = types.ModuleType("helios.trading.registry")

    class OpenPositionRegistry:  # noqa: N801
        pass

    reg_mod.OpenPositionRegistry = OpenPositionRegistry
    sys.modules["helios.trading.registry"] = reg_mod

    bnk_mod = types.ModuleType("helios.trading.bankroll")

    class BankrollManager:  # noqa: N801
        pass

    bnk_mod.BankrollManager = BankrollManager
    sys.modules["helios.trading.bankroll"] = bnk_mod

    log_mod = types.ModuleType("helios.trading.logger")

    class ExecutedTradesLogger:  # noqa: N801
        pass

    log_mod.ExecutedTradesLogger = ExecutedTradesLogger
    sys.modules["helios.trading.logger"] = log_mod

    met_mod = types.ModuleType("helios.trading.metrics")

    class TradingMetricsManager:  # noqa: N801
        pass

    met_mod.TradingMetricsManager = TradingMetricsManager
    sys.modules["helios.trading.metrics"] = met_mod

    sec_mod = types.ModuleType("helios.trading.security_client")

    class SecurityClient:  # noqa: N801
        pass

    sec_mod.SecurityClient = SecurityClient
    sys.modules["helios.trading.security_client"] = sec_mod

    try:
        yield
    finally:
        # Drop our stubs so subsequent tests can import real modules
        _STUBBED = [
            "solana",
            "solana.rpc",
            "solana.rpc.commitment",
            "helios.config",
            "helios.database",
            "helios.database.core",
            "helios.database.trading",
            "helios.database.exceptions",
            "helios.trading.executor",
            "helios.trading.registry",
            "helios.trading.bankroll",
            "helios.trading.logger",
            "helios.trading.metrics",
            "helios.trading.security_client",
        ]
        for name in _STUBBED:
            sys.modules.pop(name, None)


@pytest.fixture(scope="module")
def TradingWorker():  # noqa: N802
    # Import after stubs are active
    from helios.trading.worker import TradingWorker as _TW

    return _TW


class _FakePubkey:
    def __init__(self, s: str):
        self._s = s

    def __str__(self):
        return self._s

    def pubkey(self):
        # Allow using the same object as a pubkey() return value in simple fakes
        return self


class _FakeExecutor:
    def __init__(self, wallet_pubkey: str, tx_resp: dict):
        self.wallet = _FakePubkey(wallet_pubkey)

        class _FakeRPC:
            async def get_transaction(self, *args, **kwargs):
                return tx_resp

        self.rpc_client = _FakeRPC()


class _Cfg:
    # Minimal attributes required by TradingWorker dependencies (TradeExecutionHandler, fee checks)
    SLIPPAGE_RETRY_ENABLED = False
    SLIPPAGE_RETRY_MAX_ATTEMPTS = 0
    SLIPPAGE_RETRY_STEP_BPS = 50
    SLIPPAGE_RETRY_CEILING_BPS = 300


class _Null:
    pass


@pytest.mark.asyncio
async def test_reconstruct_buy_from_chain_happy_path():
    # Arrange: craft a fake transaction where wallet spends 8 USDC and receives 123.45 tokens
    wallet = "WALLET_PUBKEY_ABC"
    output_mint = "TOKENMINTXYZ"

    tx_resp = {
        "value": {
            "slot": 123456,
            "blockTime": 1_700_000_000,
            "meta": {
                "fee": 5000,
                "preTokenBalances": [
                    {
                        "owner": wallet,
                        "mint": USDC_MINT_ADDRESS,
                        "uiTokenAmount": {
                            "amount": "100000000",
                            "decimals": 6,
                            "uiAmountString": "100.000000",
                        },
                    }
                ],
                "postTokenBalances": [
                    {
                        "owner": wallet,
                        "mint": USDC_MINT_ADDRESS,
                        "uiTokenAmount": {
                            "amount": "92000000",
                            "decimals": 6,
                            "uiAmountString": "92.000000",
                        },
                    },
                    {
                        "owner": wallet,
                        "mint": output_mint,
                        "uiTokenAmount": {
                            "amount": "123450000000",
                            "decimals": 9,
                            "uiAmountString": "123.45",
                        },
                    },
                ],
            },
        }
    }

    # Use RecoveryManager.reconstruct_buy_from_chain, which owns this logic
    from helios.trading.recovery.manager import RecoveryManager
    from helios.database.trading import TradingDataAccess
    from helios.trading.bankroll import BankrollManager
    from helios.trading.logger import ExecutedTradesLogger
    from helios.trading.metrics import TradingMetricsManager

    cfg = _Cfg()
    db_core = _Null()
    db = TradingDataAccess(db_core)
    executor = _FakeExecutor(wallet, tx_resp)
    recovery = RecoveryManager(
        config=cfg,
        db_core=db_core,
        db=db,
        bankroll=BankrollManager(),
        executor=executor,
        trade_logger=ExecutedTradesLogger(),
        metrics=TradingMetricsManager(),
    )

    # Act
    receipt = await recovery.reconstruct_buy_from_chain("TXSIG123", output_mint)

    # Assert
    assert receipt is not None
    assert receipt["tx_sig"] == "TXSIG123"
    assert receipt["fee_lamports"] == 5000
    assert receipt["input_mint"] == USDC_MINT_ADDRESS
    assert receipt["output_mint"] == output_mint
    assert receipt["qty_in"] == Decimal("8")
    assert receipt["qty_out"] == Decimal("123.45")
    # price = 8 / 123.45
    assert receipt["price_usd"] == Decimal("8") / Decimal("123.45")


@pytest.mark.asyncio
async def test_reconstruct_buy_from_chain_missing_data():
    """Test reconstruction handles missing transaction data gracefully."""
    wallet = "WALLET_PUBKEY_ABC"
    output_mint = "TOKENMINTXYZ"

    # Missing meta field
    tx_resp = {
        "value": {
            "slot": 123456,
            "blockTime": 1_700_000_000,
            # meta is missing
        }
    }

    from helios.trading.recovery.manager import RecoveryManager
    from helios.database.trading import TradingDataAccess
    from helios.trading.bankroll import BankrollManager
    from helios.trading.logger import ExecutedTradesLogger
    from helios.trading.metrics import TradingMetricsManager

    cfg = _Cfg()
    db_core = _Null()
    db = TradingDataAccess(db_core)
    executor = _FakeExecutor(wallet, tx_resp)
    recovery = RecoveryManager(
        config=cfg,
        db_core=db_core,
        db=db,
        bankroll=BankrollManager(),
        executor=executor,
        trade_logger=ExecutedTradesLogger(),
        metrics=TradingMetricsManager(),
    )

    # Act
    receipt = await recovery.reconstruct_buy_from_chain("TXSIG123", output_mint)

    # Assert - should return None on missing data
    assert receipt is None
