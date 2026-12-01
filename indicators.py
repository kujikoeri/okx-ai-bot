import requests
import pandas as pd
import numpy as np

OKX_BASE_URL = "https://okx.com"

def fetch_okx_data(inst_id: str, bar: str = "1H", limit: int = 120) -> pd.DataFrame:
    """Lấy dữ liệu nến từ OKX kèm giới hạn timeout=10s để không bao giờ treo mạng"""
    url = f"{OKX_BASE_URL}/api/v5/market/candles"
    params = {"instId": inst_id, "bar": bar, "limit": str(limit)}
    resp = requests.get(url, params=params, timeout=10)
    resp.raise_for_status()
    payload = resp.json()

    if payload.get("code") != "0" or not payload.get("data"):
        raise ValueError(f"Không có dữ liệu OKX cho {inst_id}: {payload.get('msg', '')}")

    rows = []
    for item in payload["data"]:
        ts, o, h, l, c, vol = item[:6]
        rows.append({
            "ts": int(ts),
            "open": float(o),
            "high": float(h),
            "low": float(l),
            "close": float(c),
            "vol": float(vol),
        })

    df = pd.DataFrame(rows).sort_values("ts").reset_index(drop=True)
    return df

def _calc_rci(series: pd.Series, period: int) -> float:
    """Tính chỉ số Rank Correlation Index (RCI) chuẩn Nhật Bản"""
    if len(series) < period:
        return 0.0
    sub = series.tail(period).values
    price_ranks = pd.Series(sub).rank(ascending=False, method="average").values
    time_ranks = np.arange(period, 0, -1)
    d2 = np.sum((time_ranks - price_ranks) ** 2)
    rci = (1.0 - (6.0 * d2) / (period * (period ** 2 - 1))) * 100.0
    return round(float(rci), 1)

def calculate_indicators(df: pd.DataFrame) -> dict:
    """Tính toán toàn bộ chỉ báo kỹ thuật phục vụ Bot Lưới"""
    high = df["high"]
    low = df["low"]
    close = df["close"]
    prev_close = close.shift(1)

    tr = pd.concat([
        high - low,
        (high - prev_close).abs(),
        (low - prev_close).abs()
    ], axis=1).max(axis=1)
    atr_14 = tr.ewm(alpha=1/14, adjust=False).mean()

    up_move = high.diff()
    down_move = -low.diff()
    plus_dm = np.where((up_move > down_move) & (up_move > 0), up_move, 0.0)
    minus_dm = np.where((down_move > up_move) & (down_move > 0), down_move, 0.0)

    plus_di = 100 * pd.Series(plus_dm).ewm(alpha=1/14, adjust=False).mean() / atr_14
    minus_di = 100 * pd.Series(minus_dm).ewm(alpha=1/14, adjust=False).mean() / atr_14
    dx = (100 * (plus_di - minus_di).abs() / (plus_di + minus_di).replace(0, np.nan)).fillna(0)
    adx_14 = dx.ewm(alpha=1/14, adjust=False).mean()

    ema_20 = close.ewm(span=20, adjust=False).mean()
    ema_50 = close.ewm(span=50, adjust=False).mean()

    rci_9 = _calc_rci(close, 9)
    rci_26 = _calc_rci(close, 26)
    rci_52 = _calc_rci(close, 52)

    recent_48 = df.tail(48)
    recent_high = float(recent_48["high"].max())
    recent_low = float(recent_48["low"].min())
    last_close = float(close.iloc[-1])
    last_atr = float(atr_14.iloc[-1])

    return {
        "close": round(last_close, 4),
        "atr": round(last_atr, 4),
        "atr_pct": round((last_atr / last_close) * 100, 2),
        "adx": round(float(adx_14.iloc[-1]), 1),
        "plus_di": round(float(plus_di.iloc[-1]), 1),
        "minus_di": round(float(minus_di.iloc[-1]), 1),
        "ema_20": round(float(ema_20.iloc[-1]), 4),
        "ema_50": round(float(ema_50.iloc[-1]), 4),
        "rci_9": rci_9,
        "rci_26": rci_26,
        "rci_52": rci_52,
        "recent_high": recent_high,
        "recent_low": recent_low,
    }

def evaluate_grid_signal(data: dict) -> tuple:
    """Chấm điểm AI (0-100), chọn chế độ lưới, biên độ và số lưới tối ưu"""
    score = 50
    reasons = []

    adx = data["adx"]
    rci_9 = data["rci_9"]
    rci_26 = data["rci_26"]
    rci_52 = data["rci_52"]
    close = data["close"]
    atr = data["atr"]
    atr_pct = data["atr_pct"]
    ema_20 = data["ema_20"]
    ema_50 = data["ema_50"]

    # 1. Đánh giá sức mạnh xu hướng bằng ADX
    if adx < 20:
        score += 22
        reasons.append(f"ADX thấp ({adx} < 20): Thị trường đi ngang lý tưởng cho Bot Lưới.")
    elif adx < 25:
        score += 12
        reasons.append(f"ADX trung bình ({adx}): Xu hướng yếu, phù hợp chạy lưới biên rộng.")
    elif adx > 32:
        score -= 18
        reasons.append(f"ADX cao ({adx} > 32): Đang có sóng một chiều mạnh, cần cẩn trọng.")

    # 2. Đánh giá độ biến động ATR%
    if 0.4 <= atr_pct <= 2.2:
        score += 12
        reasons.append(f"Biên độ ATR ({atr_pct}%): Nhịp dao động vừa đẹp để khớp lưới liên tục.")
    elif atr_pct < 0.25:
        score -= 10
        reasons.append(f"ATR quá thấp ({atr_pct}%): Giá đi hẹp, tốc độ khớp lệnh chậm.")
    elif atr_pct > 3.5:
        score -= 10
        reasons.append(f"ATR rất lớn ({atr_pct}%): Biến động mạnh, dễ quét thủng biên.")

    # 3. Xác định chế độ Lưới (Neutral / Long / Short) theo RCI & EMA
    if adx < 23 and abs(rci_26) < 60:
        mode = "Trung tính (Neutral)"
        score += 10
        min_px = min(data["recent_low"], close - 2.6 * atr)
        max_px = max(data["recent_high"], close + 2.6 * atr)
        reasons.append(f"RCI26 cân bằng ({rci_26}): Ưu tiên chạy Trung tính ăn 2 đầu.")
    elif close >= ema_50 and rci_52 > 15:
        mode = "Long Grid"
        if rci_9 < -20 and rci_26 > 0:
            score += 15
            reasons.append(f"Nhịp chỉnh đẹp trong xu hướng tăng (RCI9={rci_9}, RCI52={rci_52}).")
        elif rci_26 > 75:
            score -= 8
            reasons.append(f"RCI26 vùng cao ({rci_26}): Hạn chế đuổi giá đỉnh, đặt biên dưới rộng.")
        else:
            score += 6
            reasons.append(f"Giá nằm trên EMA50 ({ema_50}): Thiên hướng Long Grid.")
        min_px = min(data["recent_low"], close - 3.2 * atr)
        max_px = max(data["recent_high"], close + 2.0 * atr)
    else:
        mode = "Short Grid"
        if rci_9 > 20 and rci_26 < 0:
            score += 15
            reasons.append(f"Nhịp hồi kỹ thuật trong xu hướng giảm (RCI9={rci_9}, RCI52={rci_52}).")
        elif rci_26 < -75:
            score -= 8
            reasons.append(f"RCI26 quá bán sâu ({rci_26}): Cẩn trọng nhịp bật hồi mạnh.")
        else:
            score += 6
            reasons.append(f"Giá dưới EMA50 ({ema_50}): Thiên hướng Short Grid.")
        min_px = min(data["recent_low"], close - 2.0 * atr)
        max_px = max(data["recent_high"], close + 3.2 * atr)

    span_pct = ((max_px - min_px) / close) * 100
    grids = int(np.clip(round(span_pct / 0.22), 25, 55))
    score = int(np.clip(score, 0, 100))

    return score, mode, min_px, max_px, grids, reasons
