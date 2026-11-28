"""Transparent setup-quality scoring used only to prioritise alerts."""


def score_signal(*, direction, rsi_value, distance_pct, volume_ratio,
                 quote_volume, trend_aligned, price_aligned,
                 ema_slope_aligned, candle_confirmed):
    score, reasons = 0.0, []
    checks = (
        (trend_aligned, 2.0, "higher-timeframe trend aligned"),
        (price_aligned, 1.0, "price aligned with short-term trend"),
        (ema_slope_aligned, 1.0, "moving-average slope confirmed"),
        (candle_confirmed, 1.0, "candle direction confirmed"),
    )
    for passed, points, label in checks:
        if passed:
            score += points
            reasons.append(label)

    preferred = (42, 68) if direction == "LONG" else (32, 58)
    if preferred[0] <= rsi_value <= preferred[1]:
        score += 1.0
        reasons.append("RSI in preferred momentum zone")
    elif 25 <= rsi_value <= 78:
        score += 0.5
        reasons.append("RSI acceptable, not ideal")

    if volume_ratio >= 1.5:
        score += 1.0
        reasons.append("strong relative volume")
    elif volume_ratio >= 1.0:
        score += 0.5
        reasons.append("volume at or above recent average")

    if quote_volume >= 2_000_000:
        score += 1.0
        reasons.append("strong market liquidity")
    elif quote_volume >= 750_000:
        score += 0.5
        reasons.append("minimum liquidity filter passed")

    extension = abs(distance_pct)
    if extension <= 2.0:
        score += 1.0
        reasons.append("entry not excessively extended")
    elif extension <= 4.5:
        score += 0.5
        reasons.append("entry extension acceptable")

    score = round(score, 1)
    # A high indicator score alone is not enough: strong alerts also need
    # participation and liquidity confirmation. This is a label, not a win rate.
    strong = score >= 7.0 and volume_ratio >= 1.0 and quote_volume >= 2_000_000
    if score >= 7.0 and not strong:
        reasons.append("strong label withheld: volume/liquidity confirmation missing")
    return {"score": score, "strength": "STRONG" if strong else "VALID",
            "reasons": reasons}
