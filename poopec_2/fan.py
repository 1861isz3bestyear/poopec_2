"""Entry confirmation from backtest_web hand-marked fan exports."""

import json
import math
import os
import time
from pathlib import Path


def same_sector(fans, current, target, now_ms):
    if not isinstance(fans, list) or not fans:
        raise ValueError("Expected a nonempty backtest_web fan array")
    lower, upper = sorted((float(current), float(target)))
    allowed = True
    for fan in fans:
        anchor, confirmed = fan["anchorTimeMs"], fan["confirmedAtMs"]
        price, slopes = fan["anchorPrice"], fan["slopesLogPerMinute"]
        if (type(anchor) is not int or type(confirmed) is not int or confirmed <= anchor
                or type(price) not in (int, float) or not math.isfinite(price) or price <= 0
                or not isinstance(slopes, list) or not slopes):
            raise ValueError("Invalid hand-marked fan geometry")
        for slope in slopes:
            if type(slope) not in (int, float) or not math.isfinite(slope):
                raise ValueError("Invalid fan ray slope")
            if now_ms < confirmed:
                continue
            try:
                level = price * math.exp(slope * ((now_ms - anchor) / 60000))
            except OverflowError:
                level = math.inf
            if lower < level < upper:
                allowed = False
    return allowed


def fan_confirmation(symbol, current, target):
    path = os.getenv(f"POOPEC_FAN_JSON_{symbol}")
    if path is None:
        return None
    fans = json.loads(Path(path).read_text(encoding="utf-8"))
    return same_sector(fans, current, target, time.time_ns() // 1_000_000)
