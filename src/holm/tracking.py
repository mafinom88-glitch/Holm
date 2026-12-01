from __future__ import annotations


FINAL_STATES = {"TARGET_REACHED", "STOP_TOUCHED", "INVALIDATED", "WITHDRAWN"}


def plan_key(symbol: str, plan: dict) -> str:
    return "|".join((
        symbol,
        str(plan["direction"]),
        f"{float(plan['entry_low']):.8g}",
        f"{float(plan['entry_high']):.8g}",
    ))


def evaluate_plan(
    plan: dict,
    candles: list[dict],
    previous_status: str | None = None,
) -> tuple[str, float]:
    if not candles:
        return previous_status or "WAITING_FOR_ENTRY", 0.0
    last = candles[-1]
    price = float(last["close"])
    lower = float(plan["entry_low"])
    upper = float(plan["entry_high"])
    stop = float(plan["stop_loss"])
    target = float(plan["take_profit"])
    midpoint = (lower + upper) / 2

    if plan["direction"] == "BUY":
        if price <= stop:
            return "STOP_TOUCHED", price
        if price >= target:
            return "TARGET_REACHED", price
        if price < lower:
            return "INVALIDATED", price
        if lower <= price <= upper:
            if float(last["close"]) > float(last["open"]) and price >= midpoint:
                return "ENTRY_CONFIRMED", price
            return "ENTRY_ZONE_TOUCHED", price
    else:
        if price >= stop:
            return "STOP_TOUCHED", price
        if price <= target:
            return "TARGET_REACHED", price
        if price > upper:
            return "INVALIDATED", price
        if lower <= price <= upper:
            if float(last["close"]) < float(last["open"]) and price <= midpoint:
                return "ENTRY_CONFIRMED", price
            return "ENTRY_ZONE_TOUCHED", price

    if previous_status == "ENTRY_CONFIRMED":
        return "ENTRY_CONFIRMED", price
    return "WAITING_FOR_ENTRY", price


def followup_message(symbol: str, status: str, price: float) -> str:
    messages = {
        "WAITING_FOR_ENTRY": (
            "The setup remains conditional; price has not revisited the entry zone."
        ),
        "ENTRY_ZONE_TOUCHED": (
            "Price entered the conditional entry zone. "
            "Wait for the specified candle-close confirmation."
        ),
        "ENTRY_CONFIRMED": (
            "The analytical entry condition was confirmed. "
            "This is a signal only; no order was placed."
        ),
        "TARGET_REACHED": (
            "The analytical target level was reached. "
            "Holm ended tracking this setup; no position was opened."
        ),
        "STOP_TOUCHED": (
            "The invalidation/stop reference was reached. "
            "Holm cancelled tracking this setup; no position was opened."
        ),
        "INVALIDATED": (
            "Price closed beyond the FVG invalidation boundary. "
            "The setup is no longer valid."
        ),
        "WITHDRAWN": (
            "The setup no longer meets the multi-timeframe quality conditions "
            "and has been withdrawn."
        ),
    }
    message = messages.get(status, "Setup status updated.")
    return (
        f"Holm setup update — {symbol}\n"
        f"Status: {status}\nLatest 1h close: {price:g}\n"
        f"{message}\nNo trading action was taken."
    )
