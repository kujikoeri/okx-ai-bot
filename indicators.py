import time
import requests
import pandas as pd
import numpy as np

OKX_BASE_URL = "https://okx.com"
MIN_GRID_STEP_PCT = 0.45

def _fmt_px(x: float) -> float:
    return round(float(x), 8)

def _calc_grids(close: float, min_px: float, max_px: float) -> int:
    span_pct = (max_px - min_px) / close * 100
    return max(10, min(60, int(span_pct / MIN_GRID_STEP_PCT)))

def fetch_okx_data(inst_id: str, bar: str = "1D", limit: int = 120) -> pd.DataFrame:
    url = f"{OKX_BASE_URL}/api/v5/market/candles"
    params = {"instId": inst_id, "bar": bar, "limit": str(limit)}
    for attempt in range(3):
        try:
            resp = requests.get(url, params=params, timeout=10).json()
            if resp.get("code") == "0" and resp.get("data"):
                rows = [
                    {"ts": int(i[0]), "open": float(i[1]), "high": float(i[2]),
                     "low": float(i[3]), "close": float(i[4]), "vol": float(i[5])}
                    for i in resp["data"] if (i[8] if len(i) >= 9 else "1") == "1"
                ]
                return pd.DataFrame(rows).sort_values("ts").reset_index(drop=True)
        except Exception:
            time.sleep(0.5 * (attempt + 1))
    raise ValueError(f"Không lấy được dữ liệu OKX cho {inst_id} ({bar})")

def _calc_tf_stats(df: pd.DataFrame) -> dict:
    o, c, h, l = df["open"], df["close"], df["high"], df["low"]
    ema12 = c.ewm(span=12, adjust=False).mean()
    ema25 = c.ewm(span=25, adjust=False).mean()
    dif = ema12 - c.ewm(span=26, adjust=False).mean()
    dea = dif.ewm(span=9, adjust=False).mean()
    hist = dif - dea

    # TSI (25, 13, 13) chuẩn OKX
    pc = c.diff()
    double_pc = pc.ewm(span=25, adjust=False).mean().ewm(span=13, adjust=False).mean()
    double_abs = pc.abs().ewm(span=25, adjust=False).mean().ewm(span=13, adjust=False).mean()
    tsi = 100 * (double_pc / double_abs.replace(0, np.nan)).fillna(0)
    tsi_sig = tsi.ewm(span=13, adjust=False).mean()

    tr = pd.concat([h - l, (h - c.shift()).abs(), (l - c.shift()).abs()], axis=1).max(axis=1)
    atr14 = tr.ewm(alpha=1/14, adjust=False).mean()
    up, dn = h.diff(), -l.diff()
    pdm = pd.Series(np.where((up > dn) & (up > 0), up, 0.0), index=df.index)
    mdm = pd.Series(np.where((dn > up) & (dn > 0), dn, 0.0), index=df.index)

    pdi = 100 * pdm.ewm(alpha=1/14, adjust=False).mean() / atr14
    mdi = 100 * mdm.ewm(alpha=1/14, adjust=False).mean() / atr14
    dx = (100 * (pdi - mdi).abs() / (pdi + mdi).replace(0, np.nan)).fillna(0)
    adx = dx.ewm(alpha=1/14, adjust=False).mean()

    high_60, low_60 = float(h.tail(60).max()), float(l.tail(60).min())
    high_120, low_120 = float(h.tail(120).max()), float(l.tail(120).min())

    return {
        "open": float(o.iloc[-1]), "close": float(c.iloc[-1]), "atr": float(atr14.iloc[-1]),
        "high_60": high_60, "low_60": low_60,
        "high_120": high_120, "low_120": low_120,
        "ema12": float(ema12.iloc[-1]), "ema25": float(ema25.iloc[-1]),
        "dif": float(dif.iloc[-1]), "dea": float(dea.iloc[-1]),
        "hist": float(hist.iloc[-1]), "prev_hist": float(hist.iloc[-2]),
        "tsi": float(tsi.iloc[-1]), "tsi_sig": float(tsi_sig.iloc[-1]),
        "prev_tsi": float(tsi.iloc[-2]),
        "pdi": float(pdi.iloc[-1]), "mdi": float(mdi.iloc[-1]),
        "adx": float(adx.iloc[-1]), "prev_adx": float(adx.iloc[-2]),
    }

def calculate_indicators(df_1d: pd.DataFrame, df_3d: pd.DataFrame = None, df_1w: pd.DataFrame = None) -> dict:
    d1 = _calc_tf_stats(df_1d)
    d3 = _calc_tf_stats(df_3d) if df_3d is not None and len(df_3d) >= 35 else d1
    w1 = _calc_tf_stats(df_1w) if df_1w is not None and len(df_1w) >= 35 else d3

    return {
        "close": _fmt_px(d1["close"]), "atr": _fmt_px(d1["atr"]),
        "adx": round(d1["adx"], 1), "rci_26": round(d1["tsi"], 2),
        "ema12": _fmt_px(d1["ema12"]), "ema25": _fmt_px(d1["ema25"]),
        "pdi": round(d1["pdi"], 1), "mdi": round(d1["mdi"], 1),
        "hist": round(d1["hist"], 4), "prev_hist": round(d1["prev_hist"], 4),
        "tsi": round(d1["tsi"], 2), "tsi_sig": round(d1["tsi_sig"], 2),
        "d1": d1, "d3": d3, "w1": w1
    }

def evaluate_grid_signal(data: dict) -> tuple:
    d1, d3, w1 = data["d1"], data.get("d3"), data.get("w1")
    open_px, close, atr = d1.get("open", d1["close"]), d1["close"], d1["atr"]
    ema12, ema25 = d1["ema12"], d1["ema25"]
    adx, prev_adx, pdi, mdi = d1["adx"], d1["prev_adx"], d1["pdi"], d1["mdi"]
    tsi, tsi_sig = d1["tsi"], d1["tsi_sig"]
    hist, prev_hist = d1["hist"], d1["prev_hist"]

    # Khiên chống nến "cột điện" & chống đuổi xa EMA12
    body_size = abs(close - open_px)
    dist_ema12 = abs(close - ema12)
    is_shock_candle = (body_size > 2.2 * atr) or (dist_ema12 > 2.5 * atr)

    # 1. BẮT CHÂN SÓNG SỚM (86đ - Biên 6.0x ATR, Song kiếm TSI + MACD)
    if not is_shock_candle and 14.0 <= adx <= 18.5 and adx > prev_adx:
        if close > max(ema12, ema25) and pdi > mdi and tsi > tsi_sig and hist > 0 and hist > prev_hist:
            min_px = _fmt_px(min(close - 2.2 * atr, close * 0.965))
            max_px = _fmt_px(max(close + 6.0 * atr, close * 1.045))
            return 86, "Long Grid", min_px, max_px, _calc_grids(close, min_px, max_px), [
                f"🚀 CHÂN SÓNG SỚM LONG (86đ): ADX ngóc lên ({round(adx,2)}) + Giá vượt EMA12/25",
                f"🔥 Song kiếm động lượng: TSI ({round(tsi,2)}) > Signal ({round(tsi_sig,2)}) & MACD Hist xanh ({round(hist,4)})"
            ]

        if close < min(ema12, ema25) and mdi > pdi and tsi < tsi_sig and hist < 0 and hist < prev_hist:
            min_px = _fmt_px(min(close - 6.0 * atr, close * 0.955))
            max_px = _fmt_px(max(close + 2.2 * atr, close * 1.035))
            return 86, "Short Grid", min_px, max_px, _calc_grids(close, min_px, max_px), [
                f"🚀 CHÂN SÓNG SỚM SHORT (86đ): ADX ngóc lên ({round(adx,2)}) + Giá thủng EMA12/25",
                f"🔥 Song kiếm động lượng: TSI ({round(tsi,2)}) < Signal ({round(tsi_sig,2)}) & MACD Hist đỏ ({round(hist,4)})"
            ]

    # 2. ĐA KHUNG CHUẨN (85 - 95đ) — ADX khỏe (25 - 42), sóng chưa đi quá xa (<=6.5x ATR) & cách cản mạnh (>=1.8x ATR)
    wave_up_atr = (close - d1.get("low_60", close)) / atr if atr > 0 else 0.0
    wave_dn_atr = (d1.get("high_60", close) - close) / atr if atr > 0 else 0.0
    dist_res_strong = min(d1.get("high_60", close + 9 * atr), d1.get("high_120", close + 9 * atr)) - close
    dist_sup_strong = close - max(d1.get("low_60", close - 9 * atr), d1.get("low_120", close - 9 * atr))
    adx_ok = (25.0 < adx <= 42.0)

    is_bull_1d = (
        close > ema12 and ema12 > ema25 and pdi > mdi
        and tsi > tsi_sig and tsi > 0 and hist > 0 and hist > prev_hist
        and wave_up_atr <= 6.5 and dist_res_strong >= 1.8 * atr
    )
    is_bear_1d = (
        close < ema12 and ema12 < ema25 and mdi > pdi
        and tsi < tsi_sig and tsi < 0 and hist < 0 and hist < prev_hist
        and wave_dn_atr <= 6.5 and dist_sup_strong >= 1.8 * atr
    )

    if not is_shock_candle and adx_ok and is_bull_1d:
        score = 85
        reasons = [
            f"📈 1D Tăng chuẩn: Giá ({_fmt_px(close)}) > EMA12/25 | ADX: {round(adx,1)} | Sóng tăng: {round(wave_up_atr,1)}x ATR",
            f"⚡ Song kiếm tăng tốc: TSI ({round(tsi,2)}) > Sig & MACD Hist mở rộng ({round(prev_hist,4)} ➔ {round(hist,4)})"
        ]
        if d3 and d3["close"] > d3["ema25"] and d3["pdi"] > d3["mdi"]:
            score += 5; reasons.append("✅ 3D Đồng thuận tăng")
        if w1 and w1["close"] > w1["ema25"] and w1["pdi"] > w1["mdi"]:
            score += 5; reasons.append("✅ 1W Đồng thuận tăng dài hạn")
        min_px = _fmt_px(min(close - 2.0 * atr, close * 0.97))
        max_px = _fmt_px(max(close + 4.5 * atr, close * 1.04))
        return score, "Long Grid", min_px, max_px, _calc_grids(close, min_px, max_px), reasons

    if not is_shock_candle and adx_ok and is_bear_1d:
        score = 85
        reasons = [
            f"📉 1D Giảm chuẩn: Giá ({_fmt_px(close)}) < EMA12/25 | ADX: {round(adx,1)} | Sóng giảm: {round(wave_dn_atr,1)}x ATR",
            f"⚡ Song kiếm giảm tốc: TSI ({round(tsi,2)}) < Sig & MACD Hist mở rộng ({round(prev_hist,4)} ➔ {round(hist,4)})"
        ]
        if d3 and d3["close"] < d3["ema25"] and d3["mdi"] > d3["pdi"]:
            score += 5; reasons.append("✅ 3D Đồng thuận giảm")
        if w1 and w1["close"] < w1["ema25"] and w1["mdi"] > w1["pdi"]:
            score += 5; reasons.append("✅ 1W Đồng thuận giảm dài hạn")
        min_px = _fmt_px(min(close - 4.5 * atr, close * 0.96))
        max_px = _fmt_px(max(close + 2.0 * atr, close * 1.03))
        return score, "Short Grid", min_px, max_px, _calc_grids(close, min_px, max_px), reasons

    # 3. TRUNG TÍNH / BỊ CHẶN RỦI RO CUỐI SÓNG & VÙNG CẢN MẠNH
    reasons = [f"⏸️ Chưa đạt chuẩn mở bot (ADX 1D: {round(adx,1)} | TSI: {round(tsi,2)} | MACD Hist: {round(hist,4)})"]
    if is_shock_candle:
        reasons.append("🛡️ Chặn nến cột điện / đuổi giá xa EMA12.")
    elif adx > 42.0:
        reasons.append(f"🛡️ Chặn quá nhiệt cuối chu kỳ: ADX ({round(adx,1)}) > 42.0.")
    elif wave_up_atr > 6.5 or wave_dn_atr > 6.5:
        reasons.append(f"🛡️ Chặn sóng đã đi quá xa từ đỉnh/đáy ({round(max(wave_up_atr, wave_dn_atr), 1)}x ATR > 6.5x ATR).")
    elif dist_sup_strong < 1.8 * atr or dist_res_strong < 1.8 * atr:
        reasons.append("🛡️ Chặn sát vùng Hỗ trợ / Kháng cự mạnh (60–120 phiên).")
    elif (close > ema25 and hist <= prev_hist) or (close < ema25 and hist >= prev_hist):
        reasons.append(f"🛡️ Chặn MACD quay đầu: Histogram đang co ngắn ({round(prev_hist,4)} ➔ {round(hist,4)}).")
    min_px, max_px = _fmt_px(close - 2.5 * atr), _fmt_px(close + 2.5 * atr)
    return 50, "Trung tính (Neutral)", min_px, max_px, _calc_grids(close, min_px, max_px), reasons
