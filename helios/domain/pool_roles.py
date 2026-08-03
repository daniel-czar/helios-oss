"""Canonical runtime pool-role derivation and validation helpers."""

from __future__ import annotations

from collections.abc import Collection
from dataclasses import dataclass
from typing import Final, Literal, cast


PoolRoleSide = Literal["token1", "token2"]
PoolRoleResolutionSource = Literal["derived_raw", "stored_canonical"]

PAIR_ROLE_VERSION_LEGACY: Final[int] = 0
PAIR_ROLE_VERSION_V1: Final[int] = 1
POOL_ROLE_SIDES: Final[frozenset[str]] = frozenset(("token1", "token2"))


@dataclass(frozen=True)
class PoolRoleView:
    """Derived runtime/business orientation for one raw AMM pair."""

    main_token_mint: str | None
    settlement_mint: str | None
    main_token_side: PoolRoleSide | None
    settlement_side: PoolRoleSide | None
    pair_role_version: int
    is_reference_or_ambiguous: bool

    @property
    def base_mint(self) -> str | None:
        """Return the compatibility alias for the main token mint."""

        return self.main_token_mint

    @property
    def quote_mint(self) -> str | None:
        """Return the compatibility alias for the settlement mint."""

        return self.settlement_mint

    @property
    def is_tradable(self) -> bool:
        """Return whether the derived view identifies one quote-like side."""

        return not self.is_reference_or_ambiguous

    def as_db_fields(self) -> dict[str, str | int | None]:
        """Return the additive `pools` columns matching this view."""

        return {
            "main_token_mint": self.main_token_mint,
            "settlement_mint": self.settlement_mint,
            "main_token_side": self.main_token_side,
            "settlement_side": self.settlement_side,
            "pair_role_version": self.pair_role_version,
            "base_mint": self.base_mint,
            "quote_mint": self.quote_mint,
        }


def _build_ambiguous_pool_role_view() -> PoolRoleView:
    """Return the explicit phase-0 representation for reference/ambiguous rows."""

    return PoolRoleView(
        main_token_mint=None,
        settlement_mint=None,
        main_token_side=None,
        settlement_side=None,
        pair_role_version=PAIR_ROLE_VERSION_V1,
        is_reference_or_ambiguous=True,
    )


def derive_pool_role_view(
    token1_mint: str,
    token2_mint: str,
    *,
    quote_mints: Collection[str],
    is_reference_pool: bool,
) -> PoolRoleView:
    """Derive the canonical runtime orientation for one raw AMM pair."""

    if is_reference_pool:
        return _build_ambiguous_pool_role_view()

    quote_mint_set = frozenset(str(mint) for mint in quote_mints if mint)
    token1_is_quote = token1_mint in quote_mint_set
    token2_is_quote = token2_mint in quote_mint_set

    if token1_is_quote == token2_is_quote:
        return _build_ambiguous_pool_role_view()

    if token1_is_quote:
        return PoolRoleView(
            main_token_mint=token2_mint,
            settlement_mint=token1_mint,
            main_token_side="token2",
            settlement_side="token1",
            pair_role_version=PAIR_ROLE_VERSION_V1,
            is_reference_or_ambiguous=False,
        )

    return PoolRoleView(
        main_token_mint=token1_mint,
        settlement_mint=token2_mint,
        main_token_side="token1",
        settlement_side="token2",
        pair_role_version=PAIR_ROLE_VERSION_V1,
        is_reference_or_ambiguous=False,
    )


def pool_role_issues_for_row(
    *,
    token1_address: str,
    token2_address: str,
    pair_role_version: int | None,
    main_token_mint: str | None,
    settlement_mint: str | None,
    main_token_side: str | None,
    settlement_side: str | None,
    base_mint: str | None,
    quote_mint: str | None,
    expected_view: PoolRoleView,
) -> tuple[str, ...]:
    """Return any contract violations for a stored pool-role row."""

    issues: list[str] = []
    normalized_version = (
        PAIR_ROLE_VERSION_LEGACY if pair_role_version is None else pair_role_version
    )
    if normalized_version not in (PAIR_ROLE_VERSION_LEGACY, PAIR_ROLE_VERSION_V1):
        issues.append(f"pair_role_version must be 0 or 1, got {normalized_version!r}.")
        return tuple(issues)

    if normalized_version == PAIR_ROLE_VERSION_LEGACY:
        populated_legacy_fields = {
            "main_token_mint": main_token_mint,
            "settlement_mint": settlement_mint,
            "main_token_side": main_token_side,
            "settlement_side": settlement_side,
            "base_mint": base_mint,
            "quote_mint": quote_mint,
        }
        for field_name, field_value in populated_legacy_fields.items():
            if field_value is not None:
                issues.append(f"{field_name} must be NULL when pair_role_version = 0.")
        return tuple(issues)

    if expected_view.is_reference_or_ambiguous:
        expected_null_fields = {
            "main_token_mint": main_token_mint,
            "settlement_mint": settlement_mint,
            "main_token_side": main_token_side,
            "settlement_side": settlement_side,
            "base_mint": base_mint,
            "quote_mint": quote_mint,
        }
        for field_name, field_value in expected_null_fields.items():
            if field_value is not None:
                issues.append(
                    f"{field_name} must be NULL for version-1 reference or ambiguous rows."
                )
        return tuple(issues)

    if main_token_mint != expected_view.main_token_mint:
        issues.append(
            f"main_token_mint mismatch: expected {expected_view.main_token_mint!r}, got {main_token_mint!r}."
        )
    if settlement_mint != expected_view.settlement_mint:
        issues.append(
            "settlement_mint mismatch: "
            f"expected {expected_view.settlement_mint!r}, got {settlement_mint!r}."
        )
    if main_token_side != expected_view.main_token_side:
        issues.append(
            f"main_token_side mismatch: expected {expected_view.main_token_side!r}, got {main_token_side!r}."
        )
    if settlement_side != expected_view.settlement_side:
        issues.append(
            "settlement_side mismatch: "
            f"expected {expected_view.settlement_side!r}, got {settlement_side!r}."
        )
    if base_mint != expected_view.base_mint:
        issues.append(
            f"base_mint mismatch: expected {expected_view.base_mint!r}, got {base_mint!r}."
        )
    if quote_mint != expected_view.quote_mint:
        issues.append(
            f"quote_mint mismatch: expected {expected_view.quote_mint!r}, got {quote_mint!r}."
        )

    if main_token_side not in POOL_ROLE_SIDES:
        issues.append(
            f"main_token_side must be one of {sorted(POOL_ROLE_SIDES)}, got {main_token_side!r}."
        )
    if settlement_side not in POOL_ROLE_SIDES:
        issues.append(
            "settlement_side must be one of "
            f"{sorted(POOL_ROLE_SIDES)}, got {settlement_side!r}."
        )
    if main_token_side == settlement_side:
        issues.append(
            "main_token_side and settlement_side must point to opposite legs."
        )
    if main_token_side == "token1" and main_token_mint != token1_address:
        issues.append(
            "main_token_side=token1 requires main_token_mint = token1_address."
        )
    if main_token_side == "token2" and main_token_mint != token2_address:
        issues.append(
            "main_token_side=token2 requires main_token_mint = token2_address."
        )
    if settlement_side == "token1" and settlement_mint != token1_address:
        issues.append(
            "settlement_side=token1 requires settlement_mint = token1_address."
        )
    if settlement_side == "token2" and settlement_mint != token2_address:
        issues.append(
            "settlement_side=token2 requires settlement_mint = token2_address."
        )
    return tuple(issues)


class PoolRoleResolutionError(ValueError):
    """Raised when a row cannot be treated as a resolved tradable pool."""


@dataclass(frozen=True)
class ResolvedTradablePoolRole:
    """Resolved tradable pool role used by runtime readers."""

    main_token_mint: str
    settlement_mint: str
    main_token_side: PoolRoleSide
    settlement_side: PoolRoleSide
    source: PoolRoleResolutionSource
    parser_base_mint: str | None = None
    parser_quote_mint: str | None = None

    @property
    def differs_from_parser_base(self) -> bool:
        """Return whether resolved risky-token semantics differ from parser base."""

        return (
            self.parser_base_mint is not None
            and self.main_token_mint != self.parser_base_mint
        )


def _coerce_pool_role_side(raw_value: str | None, *, field_name: str) -> PoolRoleSide:
    """Validate and coerce a raw pool-role side string."""

    if raw_value not in POOL_ROLE_SIDES:
        raise PoolRoleResolutionError(
            f"{field_name} must be one of {sorted(POOL_ROLE_SIDES)}, got {raw_value!r}."
        )
    return cast(PoolRoleSide, raw_value)


def resolve_tradable_pool_role(
    token1_mint: str,
    token2_mint: str,
    *,
    quote_mints: Collection[str],
    is_reference_pool: bool,
    pair_role_version: int | None = None,
    main_token_mint: str | None = None,
    settlement_mint: str | None = None,
    main_token_side: str | None = None,
    settlement_side: str | None = None,
    parser_base_mint: str | None = None,
    parser_quote_mint: str | None = None,
) -> ResolvedTradablePoolRole:
    """Resolve one pool into tradable risky-token semantics or fail closed.

    This helper is for runtime readers that need a risky token and settlement leg.
    It never guesses a tradable orientation for ambiguous/reference rows.
    """

    normalized_version = (
        PAIR_ROLE_VERSION_LEGACY if pair_role_version is None else pair_role_version
    )
    if normalized_version not in (PAIR_ROLE_VERSION_LEGACY, PAIR_ROLE_VERSION_V1):
        raise PoolRoleResolutionError(
            f"pair_role_version must be 0 or 1, got {normalized_version!r}."
        )

    expected_view = derive_pool_role_view(
        token1_mint,
        token2_mint,
        quote_mints=quote_mints,
        is_reference_pool=is_reference_pool,
    )
    if expected_view.is_reference_or_ambiguous:
        raise PoolRoleResolutionError(
            "Resolved pool role is ambiguous or reference-like; tradable risky-token semantics are unavailable."
        )

    effective_parser_base = parser_base_mint or token1_mint
    effective_parser_quote = parser_quote_mint or token2_mint
    expected_main_token_mint = expected_view.main_token_mint
    expected_settlement_mint = expected_view.settlement_mint
    expected_main_token_side = expected_view.main_token_side
    expected_settlement_side = expected_view.settlement_side
    if (
        expected_main_token_mint is None
        or expected_settlement_mint is None
        or expected_main_token_side is None
        or expected_settlement_side is None
    ):
        raise PoolRoleResolutionError(
            "Resolved tradable pool role is missing canonical mint or side data."
        )

    if normalized_version == PAIR_ROLE_VERSION_LEGACY:
        return ResolvedTradablePoolRole(
            main_token_mint=expected_main_token_mint,
            settlement_mint=expected_settlement_mint,
            main_token_side=expected_main_token_side,
            settlement_side=expected_settlement_side,
            source="derived_raw",
            parser_base_mint=effective_parser_base,
            parser_quote_mint=effective_parser_quote,
        )

    if main_token_mint is None or settlement_mint is None:
        raise PoolRoleResolutionError(
            "pair_role_version=1 row is missing main_token_mint or settlement_mint."
        )

    stored_main_side = _coerce_pool_role_side(
        main_token_side,
        field_name="main_token_side",
    )
    stored_settlement_side = _coerce_pool_role_side(
        settlement_side,
        field_name="settlement_side",
    )

    if stored_main_side == stored_settlement_side:
        raise PoolRoleResolutionError(
            "main_token_side and settlement_side must point to opposite legs."
        )
    if stored_main_side == "token1" and main_token_mint != token1_mint:
        raise PoolRoleResolutionError(
            "main_token_side=token1 requires main_token_mint = token1_mint."
        )
    if stored_main_side == "token2" and main_token_mint != token2_mint:
        raise PoolRoleResolutionError(
            "main_token_side=token2 requires main_token_mint = token2_mint."
        )
    if stored_settlement_side == "token1" and settlement_mint != token1_mint:
        raise PoolRoleResolutionError(
            "settlement_side=token1 requires settlement_mint = token1_mint."
        )
    if stored_settlement_side == "token2" and settlement_mint != token2_mint:
        raise PoolRoleResolutionError(
            "settlement_side=token2 requires settlement_mint = token2_mint."
        )

    if (
        main_token_mint != expected_main_token_mint
        or settlement_mint != expected_settlement_mint
        or stored_main_side != expected_main_token_side
        or stored_settlement_side != expected_settlement_side
    ):
        raise PoolRoleResolutionError(
            "pair_role_version=1 row disagrees with canonical tradable pool-role derivation."
        )

    return ResolvedTradablePoolRole(
        main_token_mint=main_token_mint,
        settlement_mint=settlement_mint,
        main_token_side=stored_main_side,
        settlement_side=stored_settlement_side,
        source="stored_canonical",
        parser_base_mint=effective_parser_base,
        parser_quote_mint=effective_parser_quote,
    )
