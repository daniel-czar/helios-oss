# helios/trading/jito/constants.py
"""
Jito tip account constants.

These are the official Jito tip accounts - pick one randomly for each transaction.
Source: https://docs.jito.wtf/lowlatencytxnsend/#tip-accounts
"""

from typing import Final, List

# Official Jito tip accounts (stable, rarely change)
TIP_ACCOUNTS: Final[List[str]] = [
    "4ACfpUFoaSD9bfPdeu6DBt89gB6ENTeHBXCAi87NhDEE",
    "D2L6yPZ2FmmmTKPgzaMKdhu6EWZcTpLy1Vhx8uvZe7NZ",
    "9bnz4RShgq1hAnLnZbP8kbgBg1kEmcJBYQq3gQbmnSta",
    "5VY91ws6B2hMmBFRsXkoAAdsPHBJwRfBht4DXox3xkwn",
    "2nyhqdwKcJZR2vcqCyrYsaPVdAnFoJjiksCXJ7hfEYgD",
    "2q5pghRs6arqVjRvT5gfgWfWcHWmw1ZuCzphgd5KfWGJ",
    "wyvPkWjVZz1M8fHQnMMCDTQDbkManefNNhweYk5WkcF",
    "3KCKozbAaF75qEU33jtzozcJ29yJuaLJTy2jFdzUY8bT",
    "4vieeGHPYPG2MmyPRcYjdiDmmhN3ww7hsFNap8pVN3Ey",
    "4TQLFNWK8AovT1gFvda5jfw2oJeRMKEmw7aH6MGBJ3or",
]

# Jito tip floor API endpoint
JITO_TIP_FLOOR_URL: Final[str] = "https://bundles.jito.wtf/api/v1/bundles/tip_floor"

# ALT header size (for manual parsing)
ALT_HEADER_SIZE_BYTES: Final[int] = 56

# Pubkey size
PUBKEY_SIZE_BYTES: Final[int] = 32
