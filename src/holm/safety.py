"""Centralized safety invariants. Holm has no order or transfer implementation."""

class ReadOnlyViolation(RuntimeError):
    pass


FORBIDDEN_CAPABILITIES = frozenset(
    {"place_order", "cancel_order", "modify_order", "close_position", "withdraw", "transfer"}
)


def assert_read_only(capability: str) -> None:
    if capability in FORBIDDEN_CAPABILITIES:
        raise ReadOnlyViolation(f"Capability is prohibited by Holm policy: {capability}")


def safety_status() -> dict[str, object]:
    return {
        "mode": "READ_ONLY",
        "order_execution": False,
        "order_modification": False,
        "position_closing": False,
        "withdrawals": False,
        "transfers": False,
        "binance_authentication": "PUBLIC_MARKET_DATA_ONLY",
    }
