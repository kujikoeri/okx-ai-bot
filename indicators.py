import requests
import pandas as pd
import numpy as np

OKX_BASE_URL = "https://okx.com"

def fetch_okx_data(inst_id: str, bar: str = "1H", limit: int = 120) -> pd.DataFrame:
    """Lấy dữ liệu nến từ OKX kèm timeout=10s"""
    url = f"{OKX_BASE_URL}/api/v5/market/candles"
    params = {"instId": inst_id, "bar": bar, "limit": str(limit)}
    resp = requests.get(url, params=params, timeout=10)
    resp.raise_for_status()
    payload = resp.json()

    if payload.get("code") != "0" or not payload.get("data"):
        raise ValueError(f"Không có dữ liệu OKX cho {inst_id} ({bar}): {payload.get('msg', '')}")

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

    return pd.DataFrame(rows).sort_values("ts").reset_index(drop=True)

def _calc_rci(series: pd.Series, period: int) -> float:
    """Tính chỉ số Rank Correlation Index (RCI)"""
    if len(series) < period:
        return 0.0
    sub = series.tail(period).values
    price_ranks = pd.Series(sub).rank(ascending=False, method="average").values
    time_ranks = np.arange(period, 0, -1)
    d2 = np.sum((time_ranks - price_ranks) ** 2)
    rci = (1.0 - (6.0 * d2) / (period * (period ** 2 - 1))) * 100.0
    return round(float(rci), 1)

def _calc_kdj(df: pd.DataFrame, n: int = 9) -> tuple:
    """Tính KDJ(9, 3, 3) chuẩn biểu đồ TradingView/OKX"""
    low_min = df["low"].rolling(window=n, min_periods=1).min()
    high_max = df["high"].rolling(window=n, min_periods=1).max()
    rsv = ((df["close"] - low_min) / (high_max - low_min).replace(0, np.nan) * 100.0).fillna(50.0)
    k = rsv.ewm(com=2, adjust=False).mean()
    d = k.ewm(com=2, adjust=False).mean()
    j = 3 * k - 2 * d
    return round(float(k.iloc[-1]), 1), round(float(d.iloc[-1]), 1), round(float(j.iloc[-1]), 1)

def _calc_bbp(df: pd.DataFrame, period: int = 13) -> float:
    """Tính Bull/Bear Power BBP(13)"""
    ema_13 = df["close"].ewm(span=period, adjust=False).mean()
    bbp = (df["high"] - ema_13) + (df["low"] - ema_13)
    return round(float(bbp.iloc[-1]), 4)

def calculate_indicators(df_1h: pd.DataFrame, df_15m: pd.DataFrame = None) -> dict:
    """Tính toán bộ chỉ báo đa khung 1H + 15m"""
    high = df_1h["high"]
    low = df_1h["low"]
    close = df_1h["close"]
    prev_close = close.shift(1)

    tr = pd.concat([high - low, (high - prev_close).abs(), (low - prev_close).abs()], axis=1).max(axis=1)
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

    rci_9, rci_26, rci_52 = _calc_rci(close, 9), _calc_rci(close, 26), _calc_rci(close, 52)
    _, _, j_1h = _calc_kdj(df_1h, 9)
    bbp_1h = _calc_bbp(df_1h, 13)

    recent_48 = df_1h.tail(48)
    recent_high, recent_low = float(recent_48["high"].max()), float(recent_48["low"].min())
    last_close, last_atr = float(close.iloc[-1]), float(atr_14.iloc[-1])

    recent_3 = df_1h.tail(3)
    recent_3_range_pct = round(((float(recent_3["high"].max()) - float(recent_3["low"].min())) / last_close) * 100, 3)

    if df_15m is not None and len(df_15m) >= 30:
        rci_9_15m, rci_26_15m = _calc_rci(df_15m["close"], 9), _calc_rci(df_15m["close"], 26)
        _, _, j_15m = _calc_kdj(df_15m, 9)
        bbp_15m = _calc_bbp(df_15m, 13)
    else:
        rci_9_15m, rci_26_15m, j_15m, bbp_15m = rci_9, rci_26, j_1h, bbp_1h

    return {
        "close": round(last_close, 4), "atr": round(last_atr, 4),
        "atr_pct": round((last_atr / last_close) * 100, 2),
        "recent_3_range_pct": recent_3_range_pct, "adx": round(float(adx_14.iloc[-1]), 1),
        "ema_20": round(float(ema_20.iloc[-1]), 4), "ema_50": round(float(ema_50.iloc[-1]), 4),
        "rci_9": rci_9, "rci_26": rci_26, "rci_52": rci_52, "kdj_j": j_1h, "bbp": bbp_1h,
        "rci_9_15m": rci_9_15m, "rci_26_15m": rci_26_15m, "kdj_j_15m": j_15m, "bbp_15m": bbp_15m,
        "recent_high": recent_high, "recent_low": recent_low,
    }
def evaluate_grid_signal(data: dict) -> tuple:
    """Chấm điểm AI đa khung 1H + 15m, chống đuổi đáy/đỉnh tuyệt đối"""
    score = 45
    reasons = []

    adx, rci_9, rci_26, rci_52 = data["adx"], data["rci_9"], data["rci_26"], data["rci_52"]
    rci_9_15m, j_15m, bbp_15m = data["rci_9_15m"], data["kdj_j_15m"], data["bbp_15m"]
    close, atr, atr_pct = data["close"], data["atr"], data["atr_pct"]
    recent_3_range_pct, ema_50 = data["recent_3_range_pct"], data["ema_50"]

    if recent_3_range_pct < 0.15:
        score -= 35
        reasons.append(f"Biên độ 3 nến 1H quá hẹp ({recent_3_range_pct}%): Thị trường đứng im.")
    elif recent_3_range_pct >= 0.35:
        score += 6
        reasons.append(f"Thanh khoản sôi động (biên 3 nến {recent_3_range_pct}%): Khớp lưới nhanh.")

    if adx < 20:
        score += 16
        reasons.append(f"ADX thấp ({adx} < 20): Đi ngang lý tưởng cho Bot Lưới.")
    elif adx < 25:
        score += 8
        reasons.append(f"ADX trung bình ({adx}): Xu hướng vừa phải, chạy lưới biên rộng.")
    elif adx > 30:
        score -= 20
        reasons.append(f"ADX cao ({adx} > 30): Sóng một chiều mạnh, rủi ro quét biên.")

    if 0.45 <= atr_pct <= 2.2:
        score += 8
        reasons.append(f"ATR ({atr_pct}%): Biên dao động đẹp để ăn vòng lưới.")
    elif atr_pct < 0.3:
        score -= 12
        reasons.append(f"ATR thấp ({atr_pct}%): Biên hẹp, tốc độ sinh lời chậm.")

    if adx < 22 and abs(rci_26) < 55:
        mode = "Trung tính (Neutral)"
        if abs(rci_9_15m) >= 65 and (j_15m <= 15 or j_15m >= 85):
            score += 18
            reasons.append(f"Kích hoạt sớm 15m (RCI9_15m={rci_9_15m}, KDJ_J={j_15m}): Chạm biên đảo chiều Neutral.")
        elif abs(rci_9) >= 55:
            score += 10
            reasons.append(f"RCI9(1H) chạm biên ({rci_9}) trong vùng RCI26 cân bằng ({rci_26}).")
        else:
            score += 2
            reasons.append(f"RCI26 cân bằng ({rci_26}): Chạy Neutral ăn 2 đầu.")
        min_px = min(data["recent_low"], close - 2.6 * atr)
        max_px = max(data["recent_high"], close + 2.6 * atr)

    elif close >= ema_50 and rci_52 > 10:
        mode = "Long Grid"
        if rci_9 > 35 or j_15m > 82:
            score -= 30
            reasons.append(f"⛔ Chặn đuổi đỉnh Long: RCI9(1H)={rci_9}, KDJ_J(15m)={j_15m} đang quá mua.")
        elif (rci_9_15m <= -55 or j_15m <= 20) and bbp_15m < 0:
            score += 22
            reasons.append(f"🎯 Bắt đáy nhịp chỉnh sớm 15m (RCI9_15m={rci_9_15m}, KDJ_J={j_15m}, BBP={bbp_15m}).")
        elif rci_9 <= -25:
            score += 14
            reasons.append(f"Nhịp chỉnh đẹp khung 1H (RCI9={rci_9}, RCI52={rci_52}).")
        else:
            score -= 5
            reasons.append(f"Giá đang lửng lơ trên EMA50 ({ema_50}), chờ nhịp chỉnh sâu để tối ưu Long.")
        min_px = min(data["recent_low"], close - 3.2 * atr)
        max_px = max(data["recent_high"], close + 2.0 * atr)

    else:
        mode = "Short Grid"
        if rci_9 < -30 or j_15m < 18:
            score -= 35
            reasons.append(f"⛔ Chặn đuổi đáy Short: RCI9(1H)={rci_9}, KDJ_J(15m)={j_15m} đã quá bán sâu.")
        elif (rci_9_15m >= 55 or j_15m >= 80) and bbp_15m > 0:
            score += 22
            reasons.append(f"🎯 Bắt đỉnh nhịp hồi sớm 15m (RCI9_15m={rci_9_15m}, KDJ_J={j_15m}, BBP={bbp_15m}).")
        elif rci_9 >= 25:
            score += 14
            reasons.append(f"Nhịp hồi kỹ thuật đẹp khung 1H (RCI9={rci_9}, RCI52={rci_52}).")
        else:
            score -= 5
            reasons.append(f"Giá đang lửng lơ dưới EMA50 ({ema_50}), chờ nhịp hồi lên mới tối ưu Short.")
        min_px = min(data["recent_low"], close - 2.0 * atr)
        max_px = max(data["recent_high"], close + 3.2 * atr)

    span_pct = ((max_px - min_px) / close) * 100
    grids = int(np.clip(round(span_pct / 0.22), 25, 55))
    score = int(np.clip(score, 0, 100))

    return score, mode, min_px, max_px, grids, reasons
