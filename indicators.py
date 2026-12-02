import time
import requests
import pandas as pd
import numpy as np

OKX_BASE_URL = "https://www.okx.com"

# ---- Tham số có thể tinh chỉnh / backtest ----
MIN_GRID_STEP_PCT = 0.22    # bước lưới mục tiêu (%)
WARN_GRID_STEP_PCT = 0.15   # dưới mức này coi như không đủ bù phí
MAX_RANGE_ATR = 5.5         # biên lưới tối đa mỗi phía (theo ATR)


def _px(x: float) -> float:
    """Làm tròn giá 8 chữ số (tránh mất thông tin với coin giá nhỏ)."""
    return round(float(x), 8)


def fetch_okx_data(inst_id: str, bar: str = "1H", limit: int = 120,
                   include_unconfirmed: bool = False) -> pd.DataFrame:
    """Lấy nến OKX. Mặc định loại bỏ nến đang chạy (confirm=0)."""
    url = f"{OKX_BASE_URL}/api/v5/market/candles"
    params = {"instId": inst_id, "bar": bar, "limit": str(limit)}

    last_err = None
    for attempt in range(3):
        try:
            resp = requests.get(url, params=params, timeout=10)
            resp.raise_for_status()
            payload = resp.json()
            break
        except requests.RequestException as e:
            last_err = e
            time.sleep(0.8 * (attempt + 1))
    else:
        raise ConnectionError(f"Không gọi được OKX cho {inst_id} ({bar}): {last_err}")

    if payload.get("code") != "0" or not payload.get("data"):
        raise ValueError(f"Không có dữ liệu OKX cho {inst_id} ({bar}): {payload.get('msg', '')}")

    rows = []
    for item in payload["data"]:
        ts, o, h, l, c, vol = item[:6]
        confirm = item[8] if len(item) >= 9 else "1"
        if confirm != "1" and not include_unconfirmed:
            continue
        rows.append({
            "ts": int(ts), "open": float(o), "high": float(h),
            "low": float(l), "close": float(c), "vol": float(vol),
        })

    if not rows:
        raise ValueError(f"Không có nến đã đóng cho {inst_id} ({bar})")
    return pd.DataFrame(rows).sort_values("ts").reset_index(drop=True)


def fetch_funding_rate(inst_id: str):
    """Funding rate hiện tại (dạng thập phân, 0.0001 = 0.01%/kỳ). Chỉ cho SWAP.
    Trả None nếu lỗi hoặc không phải SWAP: tín hiệu vẫn chạy bình thường."""
    if not inst_id.endswith("-SWAP"):
        return None
    try:
        resp = requests.get(f"{OKX_BASE_URL}/api/v5/public/funding-rate",
                            params={"instId": inst_id}, timeout=10)
        resp.raise_for_status()
        payload = resp.json()
        if payload.get("code") != "0" or not payload.get("data"):
            return None
        return float(payload["data"][0]["fundingRate"])
    except (requests.RequestException, KeyError, ValueError):
        return None


def _calc_rci(series: pd.Series, period: int) -> float:
    """Rank Correlation Index. Trả 0.0 nếu thiếu dữ liệu."""
    if len(series) < period:
        return 0.0
    sub = series.tail(period).values
    price_ranks = pd.Series(sub).rank(ascending=False, method="average").values
    time_ranks = np.arange(period, 0, -1)
    d2 = np.sum((time_ranks - price_ranks) ** 2)
    rci = (1.0 - (6.0 * d2) / (period * (period ** 2 - 1))) * 100.0
    return round(float(rci), 1)


def _calc_kdj(df: pd.DataFrame, n: int = 9) -> tuple:
    """KDJ(9,3,3), khởi tạo K=D=50 như TradingView."""
    low_min = df["low"].rolling(window=n, min_periods=1).min()
    high_max = df["high"].rolling(window=n, min_periods=1).max()
    rsv = ((df["close"] - low_min) / (high_max - low_min).replace(0, np.nan) * 100.0).fillna(50.0)
    # chèn điểm xuất phát 50 để K, D hội tụ đúng chuẩn
    rsv = pd.concat([pd.Series([50.0]), rsv.reset_index(drop=True)], ignore_index=True)
    k = rsv.ewm(com=2, adjust=False).mean()
    d = k.ewm(com=2, adjust=False).mean()
    j = 3 * k - 2 * d
    return round(float(k.iloc[-1]), 1), round(float(d.iloc[-1]), 1), round(float(j.iloc[-1]), 1)


def _calc_bbp(df: pd.DataFrame, period: int = 13) -> float:
    """Bull/Bear Power BBP(13), chuẩn hoá theo % giá đóng cửa
    (so sánh được giữa các coin, không bị làm tròn về 0 với coin giá nhỏ)."""
    ema_13 = df["close"].ewm(span=period, adjust=False).mean()
    bbp = (df["high"] - ema_13) + (df["low"] - ema_13)
    return round(float(bbp.iloc[-1] / df["close"].iloc[-1] * 100.0), 3)


def _calc_trend_4h(df_4h: pd.DataFrame) -> dict:
    """Xu hướng khung 4H: up / down / flat + ER 20 nến + độ dốc EMA50."""
    close = df_4h["close"]
    ema20 = close.ewm(span=20, adjust=False).mean()
    ema50 = close.ewm(span=50, adjust=False).mean()
    last, e20, e50 = float(close.iloc[-1]), float(ema20.iloc[-1]), float(ema50.iloc[-1])
    prev50 = float(ema50.iloc[-6])
    slope = (e50 - prev50) / prev50 * 100 if prev50 else 0.0

    path = float(close.diff().abs().tail(20).sum())
    er = abs(float(close.iloc[-1] - close.iloc[-21])) / path if path > 0 and len(close) >= 21 else 0.0

    if last >= e50 and e20 > e50 and slope > 0:
        trend = "up"
    elif last < e50 and e20 < e50 and slope < 0:
        trend = "down"
    else:
        trend = "flat"
    return {"trend_4h": trend, "er_4h": round(er, 2), "ema50_slope_4h": round(slope, 3)}


def calculate_indicators(df_1h: pd.DataFrame, df_15m: pd.DataFrame = None,
                         funding_rate: float = None, df_4h: pd.DataFrame = None) -> dict:
    """Bộ chỉ báo đa khung 1H + 15m."""
    idx = df_1h.index
    high, low, close = df_1h["high"], df_1h["low"], df_1h["close"]
    prev_close = close.shift(1)

    tr = pd.concat([high - low, (high - prev_close).abs(), (low - prev_close).abs()], axis=1).max(axis=1)
    atr_14 = tr.ewm(alpha=1 / 14, adjust=False).mean()

    up_move = high.diff()
    down_move = -low.diff()
    plus_dm = pd.Series(np.where((up_move > down_move) & (up_move > 0), up_move, 0.0), index=idx)
    minus_dm = pd.Series(np.where((down_move > up_move) & (down_move > 0), down_move, 0.0), index=idx)

    plus_di = 100 * plus_dm.ewm(alpha=1 / 14, adjust=False).mean() / atr_14
    minus_di = 100 * minus_dm.ewm(alpha=1 / 14, adjust=False).mean() / atr_14
    dx = (100 * (plus_di - minus_di).abs() / (plus_di + minus_di).replace(0, np.nan)).fillna(0)
    adx_14 = dx.ewm(alpha=1 / 14, adjust=False).mean()

    ema_20 = close.ewm(span=20, adjust=False).mean()
    ema_50 = close.ewm(span=50, adjust=False).mean()

    rci_9, rci_26, rci_52 = _calc_rci(close, 9), _calc_rci(close, 26), _calc_rci(close, 52)
    _, _, j_1h = _calc_kdj(df_1h, 9)
    bbp_1h = _calc_bbp(df_1h, 13)

    recent_48 = df_1h.tail(48)
    recent_high, recent_low = float(recent_48["high"].max()), float(recent_48["low"].min())
    last_close, last_atr = float(close.iloc[-1]), float(atr_14.iloc[-1])
    last_ema20, last_ema50 = float(ema_20.iloc[-1]), float(ema_50.iloc[-1])

    recent_3 = df_1h.tail(3)
    range3_abs = float(recent_3["high"].max()) - float(recent_3["low"].min())
    recent_3_range_pct = round(range3_abs / last_close * 100, 3)
    # biên 3 nến so với ATR: thang đo thích nghi theo từng coin
    range3_atr = round(range3_abs / last_atr, 2) if last_atr > 0 else 0.0

    # Relative Volume: nến cuối / trung bình 20 nến trước đó
    rvol = 1.0
    if len(df_1h) >= 21:
        base_vol = float(df_1h["vol"].iloc[-21:-1].mean())
        if base_vol > 0:
            rvol = round(float(df_1h["vol"].iloc[-1]) / base_vol, 2)

    # Efficiency Ratio (Kaufman) 20 nến: 0 = đi ngang/nhiễu, 1 = đi thẳng một chiều
    er = 0.5
    if len(close) >= 21:
        path = float(close.diff().abs().tail(20).sum())
        er = round(abs(float(close.iloc[-1] - close.iloc[-21])) / path, 2) if path > 0 else 0.0

    # Độ nở Bollinger: độ rộng hiện tại / trung vị 50 nến gần nhất
    bb_ratio = 1.0
    sma20, std20 = close.rolling(20).mean(), close.rolling(20).std()
    bb_width = (4 * std20 / sma20 * 100).dropna()
    if len(bb_width) >= 10:
        med = float(bb_width.tail(50).median())
        bb_ratio = round(float(bb_width.iloc[-1]) / med, 2) if med > 0 else 1.0

    has_4h = df_4h is not None and len(df_4h) >= 55
    t4 = _calc_trend_4h(df_4h) if has_4h else {"trend_4h": "unknown", "er_4h": 0.0, "ema50_slope_4h": 0.0}

    has_15m = df_15m is not None and len(df_15m) >= 30
    if has_15m:
        rci_9_15m, rci_26_15m = _calc_rci(df_15m["close"], 9), _calc_rci(df_15m["close"], 26)
        _, _, j_15m = _calc_kdj(df_15m, 9)
        bbp_15m = _calc_bbp(df_15m, 13)
    else:
        rci_9_15m, rci_26_15m, j_15m, bbp_15m = rci_9, rci_26, j_1h, bbp_1h

    return {
        "close": _px(last_close), "atr": _px(last_atr),
        "atr_pct": round(last_atr / last_close * 100, 2),
        "recent_3_range_pct": recent_3_range_pct, "range3_atr": range3_atr,
        "adx": round(float(adx_14.iloc[-1]), 1),
        "ema_20": _px(last_ema20), "ema_50": _px(last_ema50),
        "trend_up": last_close >= last_ema50 and last_ema20 > last_ema50,
        "trend_down": last_close < last_ema50 and last_ema20 < last_ema50,
        "rci_9": rci_9, "rci_26": rci_26, "rci_52": rci_52, "kdj_j": j_1h, "bbp": bbp_1h,
        "rci_9_15m": rci_9_15m, "rci_26_15m": rci_26_15m, "kdj_j_15m": j_15m, "bbp_15m": bbp_15m,
        "has_15m": has_15m,
        "has_4h": has_4h, **t4,
        "rvol": rvol, "er": er, "bb_ratio": bb_ratio, "funding_rate": funding_rate,
        "recent_high": recent_high, "recent_low": recent_low,
    }


def evaluate_grid_signal(data: dict) -> tuple:
    """Chấm điểm đa khung 1H + 15m. Trả (score, mode, min_px, max_px, grids, reasons)."""
    score = 45
    reasons = []

    adx, rci_9, rci_26, rci_52 = data["adx"], data["rci_9"], data["rci_26"], data["rci_52"]
    rci_9_15m, j_15m, bbp_15m = data["rci_9_15m"], data["kdj_j_15m"], data["bbp_15m"]
    close, atr, atr_pct = data["close"], data["atr"], data["atr_pct"]
    ema_50, range3_atr = data["ema_50"], data["range3_atr"]
    has_15m = data.get("has_15m", True)

    # ---------- 1. Xác định chế độ TRƯỚC khi chấm điểm ----------
    if adx < 22 and abs(rci_26) < 55:
        mode = "Trung tính (Neutral)"
    elif data["trend_up"] and rci_52 > 10:
        mode = "Long Grid"
    elif data["trend_down"] and rci_52 < -10:
        mode = "Short Grid"
    else:
        mode = "Trung tính (Neutral)"
        score -= 10
        reasons.append("Xu hướng chưa rõ (EMA20/EMA50, RCI52 mâu thuẫn): không mở Long/Short, hạ điểm.")
    unclear = reasons and reasons[0].startswith("Xu hướng chưa rõ")

    # ---------- 2. Thanh khoản (thích nghi theo ATR) ----------
    if range3_atr < 1.1:
        score -= 25
        reasons.append(f"Biên 3 nến 1H chỉ {range3_atr}×ATR ({data['recent_3_range_pct']}%): thị trường đứng im.")
    elif range3_atr >= 2.2:
        score += 6
        reasons.append(f"Thanh khoản sôi động (biên 3 nến {range3_atr}×ATR): khớp lưới nhanh.")

    # ---------- 3. ADX ----------
    if adx < 20:
        score += 16
        reasons.append(f"ADX thấp ({adx} < 20): đi ngang lý tưởng cho bot lưới.")
    elif adx < 25:
        score += 8
        reasons.append(f"ADX trung bình ({adx}): xu hướng vừa phải.")
    elif adx > 30:
        # Long/Short thuận xu hướng thì rủi ro thấp hơn Neutral bị cuốn
        penalty = 20 if mode.startswith("Trung") else 8
        score -= penalty
        reasons.append(f"ADX cao ({adx} > 30): sóng một chiều mạnh, rủi ro quét biên (-{penalty}).")

    # ---------- 4. ATR ----------
    if 0.45 <= atr_pct <= 2.2:
        score += 8
        reasons.append(f"ATR ({atr_pct}%): biên dao động đẹp để ăn vòng lưới.")
    elif atr_pct < 0.3:
        score -= 12
        reasons.append(f"ATR thấp ({atr_pct}%): biên hẹp, sinh lời chậm.")
    elif atr_pct > 3.5:
        score -= 8
        reasons.append(f"ATR quá cao ({atr_pct}%): biến động mạnh, dễ quét biên.")

    # ---------- 4b. Volume, hiệu suất xu hướng, độ nở BB ----------
    rvol, er, bb_ratio = data.get("rvol", 1.0), data.get("er", 0.5), data.get("bb_ratio", 1.0)
    is_neutral = mode.startswith("Trung")

    if er < 0.25:
        score += 8
        reasons.append(f"ER thấp ({er}): giá đi nhiễu/đi ngang, hợp bot lưới.")
    elif er > 0.5 and is_neutral:
        score -= 10
        reasons.append(f"ER cao ({er}): giá đang đi thẳng một chiều, Neutral dễ bị cuốn.")

    if rvol > 2.5 and is_neutral:
        score -= 12
        reasons.append(f"Volume đột biến ({rvol}×TB20): nguy cơ bứt phá khỏi biên.")
    elif rvol < 0.5:
        score -= 6
        reasons.append(f"Volume cạn ({rvol}×TB20): thanh khoản mỏng, khớp lưới chậm.")

    if bb_ratio > 1.6 and is_neutral:
        score -= 8
        reasons.append(f"Bollinger đang nở nhanh ({bb_ratio}× trung vị): biến động đang mở rộng.")

    fr = data.get("funding_rate")
    if fr is not None:
        if mode == "Long Grid" and fr >= 0.0005:
            score -= 8
            reasons.append(f"Funding {fr*100:.3f}%: Long phải trả phí cao, phe Long đông.")
        elif mode == "Short Grid" and fr <= -0.0005:
            score -= 8
            reasons.append(f"Funding {fr*100:.3f}%: Short phải trả phí cao, phe Short đông.")
        elif mode == "Long Grid" and fr < 0:
            score += 4
            reasons.append(f"Funding âm ({fr*100:.3f}%): Long được nhận phí.")
        elif mode == "Short Grid" and fr > 0:
            score += 4
            reasons.append(f"Funding dương ({fr*100:.3f}%): Short được nhận phí.")
        elif is_neutral and abs(fr) >= 0.001:
            score -= 5
            reasons.append(f"Funding cực đoan ({fr*100:.3f}%): thị trường lệch một phía.")

    # ---------- 4c. Bộ lọc xu hướng khung 4H ----------
    t4h = data.get("trend_4h", "unknown")
    er_4h = data.get("er_4h", 0.0)
    if t4h in ("up", "down"):
        label = "tăng" if t4h == "up" else "giảm"
        if mode == "Long Grid":
            if t4h == "down":
                score -= 15
                reasons.append(f"⛔ 4H đang xu hướng giảm (ER4H={er_4h}): Long Grid ngược sóng lớn.")
            else:
                score += 6
                reasons.append(f"4H xu hướng tăng (ER4H={er_4h}): Long Grid thuận sóng lớn.")
        elif mode == "Short Grid":
            if t4h == "up":
                score -= 15
                reasons.append(f"⛔ 4H đang xu hướng tăng (ER4H={er_4h}): Short Grid ngược sóng lớn.")
            else:
                score += 6
                reasons.append(f"4H xu hướng giảm (ER4H={er_4h}): Short Grid thuận sóng lớn.")
        elif is_neutral:
            # Neutral dưới xu hướng giảm nguy hiểm hơn; ER4H cao càng nặng
            penalty = 8 + (6 if er_4h > 0.4 else 0) + (4 if t4h == "down" else 0)
            score -= penalty
            reasons.append(f"4H xu hướng {label} (ER4H={er_4h}): Neutral dễ bị quét biên (-{penalty}).")

    # ---------- 5. Điểm vào theo chế độ ----------
    if mode.startswith("Trung"):
        if not unclear:
            at_top = rci_9_15m >= 65 and j_15m >= 85
            at_bottom = rci_9_15m <= -65 and j_15m <= 15
            if has_15m and (at_top or at_bottom):
                score += 18
                reasons.append(f"Kích hoạt sớm 15m (RCI9_15m={rci_9_15m}, KDJ_J={j_15m}): chạm biên đảo chiều Neutral.")
            elif abs(rci_9) >= 55:
                score += 10
                reasons.append(f"RCI9(1H) chạm biên ({rci_9}) trong vùng RCI26 cân bằng ({rci_26}).")
            else:
                score += 2
                reasons.append(f"RCI26 cân bằng ({rci_26}): chạy Neutral ăn 2 đầu.")
        min_px = min(data["recent_low"], close - 2.6 * atr)
        max_px = max(data["recent_high"], close + 2.6 * atr)

    elif mode == "Long Grid":
        if rci_9 > 35 or j_15m > 82:
            score -= 30
            reasons.append(f"⛔ Chặn đuổi đỉnh Long: RCI9(1H)={rci_9}, KDJ_J(15m)={j_15m} quá mua.")
        elif has_15m and (rci_9_15m <= -55 or j_15m <= 20) and bbp_15m < 0:
            score += 22
            reasons.append(f"🎯 Bắt đáy nhịp chỉnh sớm 15m (RCI9_15m={rci_9_15m}, KDJ_J={j_15m}, BBP={bbp_15m}%).")
        elif rci_9 <= -25:
            score += 14
            reasons.append(f"Nhịp chỉnh đẹp khung 1H (RCI9={rci_9}, RCI52={rci_52}).")
        else:
            score -= 5
            reasons.append(f"Giá lửng lơ trên EMA50 ({ema_50}), chờ nhịp chỉnh sâu để tối ưu Long.")
        min_px = min(data["recent_low"], close - 3.2 * atr)
        max_px = max(data["recent_high"], close + 2.0 * atr)

    else:  # Short Grid
        if rci_9 < -35 or j_15m < 18:
            score -= 30
            reasons.append(f"⛔ Chặn đuổi đáy Short: RCI9(1H)={rci_9}, KDJ_J(15m)={j_15m} quá bán.")
        elif has_15m and (rci_9_15m >= 55 or j_15m >= 80) and bbp_15m > 0:
            score += 22
            reasons.append(f"🎯 Bắt đỉnh nhịp hồi sớm 15m (RCI9_15m={rci_9_15m}, KDJ_J={j_15m}, BBP={bbp_15m}%).")
        elif rci_9 >= 25:
            score += 14
            reasons.append(f"Nhịp hồi kỹ thuật đẹp khung 1H (RCI9={rci_9}, RCI52={rci_52}).")
        else:
            score -= 5
            reasons.append(f"Giá lửng lơ dưới EMA50 ({ema_50}), chờ nhịp hồi lên mới tối ưu Short.")
        min_px = min(data["recent_low"], close - 2.0 * atr)
        max_px = max(data["recent_high"], close + 3.2 * atr)

    # ---------- 6. Giới hạn biên & số lưới ----------
    min_px = max(min_px, close - MAX_RANGE_ATR * atr)
    max_px = min(max_px, close + MAX_RANGE_ATR * atr)

    span_pct = (max_px - min_px) / close * 100
    grids = int(np.clip(round(span_pct / MIN_GRID_STEP_PCT), 15, 55))
    step_pct = span_pct / grids
    if step_pct < WARN_GRID_STEP_PCT:
        score -= 8
        reasons.append(f"Bước lưới chỉ {step_pct:.2f}% (< {WARN_GRID_STEP_PCT}%): khó bù phí giao dịch.")

    score = int(np.clip(score, 0, 100))
    return score, mode, _px(min_px), _px(max_px), grids, reasons
