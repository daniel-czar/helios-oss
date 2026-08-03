"""
t2_model_inference.py — self-contained inference for the
pumpswap_t2min_bin4x_v1.0.0 production-candidate model.

Provides five public callables:
    - resolve_price_direction(pool_metadata) -> str
    - compute_features(windows_df, cutoff_minutes=2) -> pd.Series
    - apply_entry_gate(features, min_liq_usd=5000) -> dict
    - score_pool(features, model) -> float
    - decide(score, threshold=0.9) -> dict

Design:
    - Pure-pandas/numpy/xgboost. No project-internal imports.
    - Caller assembles a windows_df for one pool covering [created_time, T_c],
      with `price_memecoin_in_sol` already resolved (or use
      resolve_price_direction() on a multi-pool DataFrame upstream).
    - This module is the single source of truth for feature computation that
      matches the frozen model. Do NOT diverge from the notebook's features()
      and trajectory K=4 logic — they are intentionally identical here.

The feature and trajectory implementation was frozen from the private research
notebook. Input/output schemas and validation metrics are recorded in the
private research archive and are not distributed.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

import numpy as np
import pandas as pd

if TYPE_CHECKING:
    import xgboost as xgb

# --------------------------------------------------------------------------- #
# Constants — locked to model artifact pumpswap_t2min_bin4x_v1.0.0.json
# --------------------------------------------------------------------------- #

WSOL_MINT = "So11111111111111111111111111111111111111112"

CUTOFF_MINUTES_DEFAULT = 2
ENTRY_LIQ_GATE_USD_DEFAULT = 5000
CONFIDENCE_THRESHOLD_DEFAULT = 0.9
SELL_THRESHOLD_X = 2.0
TRAINING_THRESHOLD_X = 4.0

PHASE_1_5_FEATURE_COLS = [
    "liq_at_cutoff",
    "log_liq_at_cutoff",
    "liq_growth_since_inception",
    "vol_at_cutoff_15s",
    "vol_since_inception",
    "buy_pressure_15s",
    "unique_traders_15s",
    "unique_traders_24h",
    "tx_count_15s",
    "return_since_inception",
    "n_snapshots_pre_cutoff",
    "n_tx_since_inception",
    "traders_per_volume_usd",
    "traders_per_tx",
]

TRAJECTORY_CHANNELS = [
    "price_memecoin_in_sol",
    "liquidity_usd",
    "volume_15s_usd",
    "tx_count_15s",
    "unique_traders_15s",
]
TRAJECTORY_K = 4

TRAJECTORY_FEATURE_COLS = [
    f"{ch}_step_{i}" for ch in TRAJECTORY_CHANNELS for i in range(TRAJECTORY_K)
]

FEATURE_COLS_V3_K4 = PHASE_1_5_FEATURE_COLS + TRAJECTORY_FEATURE_COLS
N_FEATURES = len(FEATURE_COLS_V3_K4)
assert N_FEATURES == 34, f"Expected 34 features, got {N_FEATURES}"

REQUIRED_WINDOW_COLS = [
    "timestamp",
    "seconds_since_creation",
    "price_memecoin_in_sol",
    "liquidity_usd",
    "volume_15s_usd",
    "buy_volume_15s_usd",
    "sell_volume_15s_usd",
    "tx_count_15s",
    "unique_traders_15s",
    "unique_traders_24h",
]


# --------------------------------------------------------------------------- #
# Price direction resolution (OBS #02)
# --------------------------------------------------------------------------- #


def resolve_price_direction(pool_metadata: dict) -> str:
    """Return the canonical price-column name to read for "memecoin in SOL".

    Per OBS #02, raw `token1_price_vs_token2` and `token2_price_vs_token1`
    are NOT consistently aligned with "memecoin in SOL" across cohorts. ~12%
    of historical pools have flipped side assignment. The deployable rule:

      1. Trust `pool_metadata["main_token_side"]` if present
         (canonical pools.main_token_side from helios.domain.pool_roles).
         "token1" -> use token1_price_vs_token2 (memecoin = token1).
         "token2" -> use token2_price_vs_token1 (memecoin = token2).
      2. Fallback: match `pool_metadata["token1_address"]` / "token2_address"
         against WSOL mint. Whichever side is NOT WSOL is the memecoin.
      3. If neither side is WSOL, raise — non-SOL quote tokens (USDC, USD1,
         etc.) are out of scope for this model.

    Args:
        pool_metadata: dict with keys {main_token_side, token1_address,
            token2_address}. main_token_side may be None.

    Returns:
        One of "token1_price_vs_token2" or "token2_price_vs_token1".

    Raises:
        ValueError: if neither token1 nor token2 is WSOL and main_token_side
            is not specified.
    """
    side = pool_metadata.get("main_token_side")
    if side == "token1":
        return "token1_price_vs_token2"
    if side == "token2":
        return "token2_price_vs_token1"

    t1 = pool_metadata.get("token1_address")
    t2 = pool_metadata.get("token2_address")
    if t2 == WSOL_MINT:
        return "token1_price_vs_token2"  # memecoin = token1
    if t1 == WSOL_MINT:
        return "token2_price_vs_token1"  # memecoin = token2
    raise ValueError(
        "Cannot resolve price direction: no main_token_side and neither "
        f"token1 ({t1!r}) nor token2 ({t2!r}) is WSOL. Non-SOL-quote pools "
        "are out of scope for this model."
    )


# --------------------------------------------------------------------------- #
# Feature computation (matches notebook cells TqIu + TNlc)
# --------------------------------------------------------------------------- #


def _phase_1_5_scalars(pre: pd.DataFrame) -> dict:
    """Compute the 14 Phase-1.5 scalar features from pre-cutoff windows."""
    if pre.empty:
        return {col: np.nan for col in PHASE_1_5_FEATURE_COLS}

    pre_sorted = pre.sort_values("seconds_since_creation")
    last = pre_sorted.iloc[-1]
    first = pre_sorted.iloc[0]

    liq_at_cutoff = float(last["liquidity_usd"])
    first_snap_liq = float(first["liquidity_usd"]) if first["liquidity_usd"] else np.nan
    first_snap_price = (
        float(first["price_memecoin_in_sol"])
        if pd.notna(first["price_memecoin_in_sol"])
        and first["price_memecoin_in_sol"] != 0
        else np.nan
    )
    cutoff_price = (
        float(last["price_memecoin_in_sol"])
        if pd.notna(last["price_memecoin_in_sol"])
        else np.nan
    )

    vol_since_inception = float(pre_sorted["volume_15s_usd"].sum())
    n_snapshots_pre_cutoff = int(len(pre_sorted))
    n_tx_since_inception = float(pre_sorted["tx_count_15s"].sum())
    unique_traders_24h = (
        float(last["unique_traders_24h"])
        if pd.notna(last["unique_traders_24h"])
        else np.nan
    )

    bv = (
        float(last["buy_volume_15s_usd"])
        if pd.notna(last["buy_volume_15s_usd"])
        else 0.0
    )
    sv = (
        float(last["sell_volume_15s_usd"])
        if pd.notna(last["sell_volume_15s_usd"])
        else 0.0
    )
    total = bv + sv
    buy_pressure_15s = (bv / total) if total > 0 else np.nan

    if pd.notna(first_snap_liq) and first_snap_liq > 0:
        liq_growth = liq_at_cutoff / first_snap_liq
        liq_growth = min(liq_growth, 1000.0)
    else:
        liq_growth = np.nan

    if pd.notna(first_snap_price) and first_snap_price > 0 and pd.notna(cutoff_price):
        ret = cutoff_price / first_snap_price - 1.0
        ret = max(min(ret, 999.0), -1.0)
    else:
        ret = np.nan

    return {
        "liq_at_cutoff": liq_at_cutoff,
        "log_liq_at_cutoff": float(np.log1p(max(liq_at_cutoff, 0))),
        "liq_growth_since_inception": liq_growth,
        "vol_at_cutoff_15s": float(last["volume_15s_usd"]),
        "vol_since_inception": vol_since_inception,
        "buy_pressure_15s": buy_pressure_15s,
        "unique_traders_15s": float(last["unique_traders_15s"]),
        "unique_traders_24h": unique_traders_24h,
        "tx_count_15s": float(last["tx_count_15s"]),
        "return_since_inception": ret,
        "n_snapshots_pre_cutoff": n_snapshots_pre_cutoff,
        "n_tx_since_inception": n_tx_since_inception,
        "traders_per_volume_usd": (
            unique_traders_24h / max(vol_since_inception, 1.0)
            if pd.notna(unique_traders_24h)
            else np.nan
        ),
        "traders_per_tx": (
            unique_traders_24h / max(n_tx_since_inception, 1.0)
            if pd.notna(unique_traders_24h)
            else np.nan
        ),
    }


def _trajectory_K4(pre: pd.DataFrame) -> dict:
    """Compute the 20 trajectory K=4 features (5 channels x 4 steps).

    Convention: step_0 = oldest of K, step_3 = most recent (closest to T_c).
    Pools with fewer than K=4 pre-cutoff windows get NaN for missing oldest
    steps. Trees handle NaN natively.
    """
    out: dict[str, float] = {col: np.nan for col in TRAJECTORY_FEATURE_COLS}
    if pre.empty:
        return out

    pre_sorted = pre.sort_values("seconds_since_creation")
    last_k = pre_sorted.tail(TRAJECTORY_K).reset_index(drop=True)
    n_have = len(last_k)
    for i, (_, row) in enumerate(last_k.iterrows()):
        step = (
            TRAJECTORY_K - n_have + i
        )  # left-pad: step_(K-n_have) is the oldest available
        for ch in TRAJECTORY_CHANNELS:
            val = row[ch]
            out[f"{ch}_step_{step}"] = float(val) if pd.notna(val) else np.nan
    return out


def compute_features(
    windows_df: pd.DataFrame,
    cutoff_minutes: int = CUTOFF_MINUTES_DEFAULT,
) -> pd.Series:
    """Compute the 34-feature row for one pool at the given cutoff.

    Args:
        windows_df: per-window observations for ONE pool covering at minimum
            the interval [created_time, created_time + cutoff_minutes].
            Must include the columns in REQUIRED_WINDOW_COLS, with
            `price_memecoin_in_sol` already resolved per OBS #02 (use
            resolve_price_direction() upstream if needed).
        cutoff_minutes: entry cutoff in minutes (default 2). The model is
            trained at t=2min — using a different cutoff invalidates the
            calibration.

    Returns:
        A pandas Series of length 34 indexed by FEATURE_COLS_V3_K4. NaNs
        are valid; XGBoost handles them natively.

    Raises:
        ValueError: missing required columns.
    """
    missing = [c for c in REQUIRED_WINDOW_COLS if c not in windows_df.columns]
    if missing:
        raise ValueError(
            f"windows_df is missing required columns: {missing}. "
            f"Required: {REQUIRED_WINDOW_COLS}"
        )

    cutoff_s = cutoff_minutes * 60
    pre = windows_df[windows_df["seconds_since_creation"] <= cutoff_s].copy()
    scalars = _phase_1_5_scalars(pre)
    traj = _trajectory_K4(pre)
    out = {**scalars, **traj}
    return pd.Series([out[col] for col in FEATURE_COLS_V3_K4], index=FEATURE_COLS_V3_K4)


# --------------------------------------------------------------------------- #
# Entry gate (OBS #04)
# --------------------------------------------------------------------------- #


def apply_entry_gate(
    features: pd.Series,
    min_liq_usd: float = ENTRY_LIQ_GATE_USD_DEFAULT,
) -> dict:
    """Production entry-liquidity gate. Pools below the gate must be skipped
    regardless of model score (per OBS #04 — model and gate are paired).

    Args:
        features: feature Series produced by compute_features().
        min_liq_usd: gate threshold in USD (default $5,000).

    Returns:
        dict with keys:
            - decision: "proceed" or "skip"
            - reason: short reason string
            - liq_at_cutoff: the value checked
    """
    liq = features.get("liq_at_cutoff")
    if pd.isna(liq):
        return {"decision": "skip", "reason": "liq_at_cutoff_nan", "liq_at_cutoff": liq}
    if liq < min_liq_usd:
        return {
            "decision": "skip",
            "reason": f"liq_below_gate_{int(min_liq_usd)}",
            "liq_at_cutoff": float(liq),
        }
    return {"decision": "proceed", "reason": "gate_passed", "liq_at_cutoff": float(liq)}


# --------------------------------------------------------------------------- #
# Model inference + decision rule
# --------------------------------------------------------------------------- #


def score_pool(features: pd.Series, model: "xgb.XGBClassifier") -> float:
    """Run model inference on a single pool's features.

    Args:
        features: 34-element feature Series produced by compute_features().
        model: loaded XGBClassifier (use load_model_from_path() helper).

    Returns:
        P(r > 4×) probability in [0, 1] from the bin4× cross-target model.

    Raises:
        ValueError: if features length doesn't match the trained schema.
    """
    if len(features) != N_FEATURES:
        raise ValueError(
            f"Expected {N_FEATURES} features, got {len(features)}. "
            f"Run compute_features() to build the row correctly."
        )
    X = features.values.reshape(1, -1)
    return float(model.predict_proba(X)[0, 1])


def decide(score: float, threshold: float = CONFIDENCE_THRESHOLD_DEFAULT) -> dict:
    """Apply the high-confidence threshold rule.

    Production rule per OBS #13.4 final-state block: trade only when score
    >= 0.9. Threshold selected on a temporal-holdout validation recorded in
    the private research archive (not distributed).

    Args:
        score: probability from score_pool().
        threshold: confidence cutoff (default 0.9).

    Returns:
        dict with keys:
            - decision: "trade" or "no_trade"
            - score: the input score (float)
            - threshold: the cutoff used (float)
            - sell_threshold_x: 2.0 (the production sell rule)
    """
    return {
        "decision": "trade" if score >= threshold else "no_trade",
        "score": float(score),
        "threshold": float(threshold),
        "sell_threshold_x": SELL_THRESHOLD_X,
    }


# --------------------------------------------------------------------------- #
# Helper: load the frozen model
# --------------------------------------------------------------------------- #


def load_model_from_path(model_path: str) -> "xgb.XGBClassifier":
    """Convenience loader for the frozen model JSON.

    Args:
        model_path: path to pumpswap_t2min_bin4x_v1.0.0.json.

    Returns:
        XGBClassifier with weights loaded.
    """
    import xgboost as xgb

    m = xgb.XGBClassifier()
    m.load_model(model_path)
    return m
