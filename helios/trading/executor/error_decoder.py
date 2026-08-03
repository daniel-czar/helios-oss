# helios/trading/executor/error_decoder.py
"""Program error decoder for Anchor-style custom program errors."""

import logging
import re
from typing import TYPE_CHECKING, Any, Optional, Tuple

if TYPE_CHECKING:
    from solana.rpc.async_api import AsyncClient


def _log_best_effort(
    log_method: Any,
    message: str,
    *args: Any,
) -> None:
    """Emit decode fallback logs without changing the return contract on failure."""
    try:
        log_method(message, *args)
    except Exception:
        pass


class ProgramErrorDecoder:
    """Decoder for Anchor-style custom program errors."""

    KNOWN_CODES = {6001, 6004, 6008, 6014, 6017}

    def __init__(self) -> None:
        self._logger = logging.getLogger(self.__class__.__name__)

    async def decode(
        self, tx_sig: str, status_err: Any, rpc_client: "AsyncClient"
    ) -> Tuple[Optional[int], str]:
        """Decode a program error to extract error code and message."""
        text = str(status_err)

        code = self._try_extract_code(text)
        if code is not None:
            return code, text

        return await self._decode_from_logs(tx_sig, text, rpc_client)

    def _try_extract_code(self, text: str) -> Optional[int]:
        """Try to extract an error code from text."""
        # Pattern 0: InstructionErrorCustom format
        m = re.search(r"InstructionErrorCustom\((\d+)\)", text)
        if m:
            return int(m.group(1))

        # Pattern 1: Hex format
        m = re.search(r"0x([0-9a-fA-F]+)", text)
        if m:
            code = int(m.group(1), 16)
            if code in self.KNOWN_CODES:
                return code

        # Pattern 2: "error:" prefix
        m = re.search(r"error[:\s]+(\d{4})", text, re.IGNORECASE)
        if m:
            return int(m.group(1))

        # Pattern 3: Standalone known codes
        m = re.search(r"\b(6001|6004|6008|6014|6017)\b", text)
        if m:
            return int(m.group(1))

        # Pattern 4: Custom() format
        m = re.search(r"Custom\((\d+)\)", text)
        if m:
            return int(m.group(1))

        return None

    async def _decode_from_logs(
        self, tx_sig: str, original_text: str, rpc_client: "AsyncClient"
    ) -> Tuple[Optional[int], str]:
        """Fallback: decode error from transaction logs."""
        from solana.rpc.commitment import Finalized

        try:
            tx_response = await rpc_client.get_transaction(
                tx_sig,
                encoding="json",
                commitment=Finalized,
                max_supported_transaction_version=0,
            )
            meta = getattr(tx_response, "value", None)
            if meta and getattr(meta, "meta", None):
                logs = getattr(meta.meta, "log_messages", None) or getattr(
                    meta.meta, "logMessages", None
                )
                if logs:
                    joined = " | ".join(logs)
                    if "SlippageToleranceExceeded" in joined:
                        return 6001, "SlippageToleranceExceeded"
                    if "ExceededSlippage" in joined:
                        return 6004, "ExceededSlippage"
                    if "ExactOutAmountNotMatched" in joined:
                        return 6017, "ExactOutAmountNotMatched"
                    m2 = re.search(r"0x([0-9a-fA-F]+)", joined)
                    if m2:
                        code = int(m2.group(1), 16)
                        if code in self.KNOWN_CODES:
                            return code, joined
                    m3 = re.search(r"\b(6001|6004|6008|6014|6017)\b", joined)
                    if m3:
                        return int(m3.group(1)), joined
        except Exception as e:
            _log_best_effort(
                self._logger.debug,
                f"_decode_from_logs failed for {tx_sig}: {e}",
            )

        return None, original_text
