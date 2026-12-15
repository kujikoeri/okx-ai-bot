import time
import requests
import pandas as pd
import numpy as np

OKX_BASE_URL = "https://okx.com"
MIN_GRID_STEP_PCT = 0.45

def _px(x: float) -> float:
    return round(float(x), 8)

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
    c, h, l = df["close"], df["high"], df["low"]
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

    return {
        "close": float(c.iloc[-1]), "atr": float(atr14.iloc[-1]),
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
        "close": _px(d1["close"]), "atr": _px(d1["atr"]),
        "adx": round(d1["adx"], 1), "rci_26": round(d1["tsi"], 2),
        "ema12": _px(d1["ema12"]), "ema25": _px(d1["ema25"]),
        "pdi": round(d1["pdi"], 1), "mdi": round(d1["mdi"], 1),
        "hist": round(d1["hist"], 4), "prev_hist": round(d1["prev_hist"], 4),
        "tsi": round(d1["tsi"], 2), "tsi_sig": round(d1["tsi_sig"], 2),
        "d1": d1, "d3": d3, "w1": w1
    }

def evaluate_grid_signal(data: dict) -> tuple:
    d1, d3, w1 = data["d1"], data["d3"], data["w1"]
    close, atr = data["close"], data["atr"]
    reasons = []

    w_ok_long = close > w1["ema25"]
    w_ok_short = close < w1["ema25"]
    near_ema = abs(close - d1["ema12"]) <= 1.5 * atr
    adx_zone = 18 < d1["adx"] < 35 and d1["adx"] > d1["prev_adx"]

    tsi_l = d1["tsi"] > d1["tsi_sig"] and d1["tsi"] >= d1["prev_tsi"] and d1["tsi"] > -15
    tsi_s = d1["tsi"] < d1["tsi_sig"] and d1["tsi"] <= d1["prev_tsi"] and d1["tsi"] < 15

    macd_l = d1["dif"] > d1["dea"] and d1["hist"] >= d1["prev_hist"] * 0.85
    macd_s = d1["dif"] < d1["dea"] and d1["hist"] <= d1["prev_hist"] * 0.85

    d1_long = close > d1["ema12"] > d1["ema25"] and d1["pdi"] > d1["mdi"] and adx_zone and macd_l and tsi_l and near_ema
    d3_long = d3["close"] > d3["ema12"] > d3["ema25"] and d3["pdi"] > d3["mdi"] and d3["dif"] > d3["dea"]

    d1_short = close < d1["ema12"] < d1["ema25"] and d1["mdi"] > d1["pdi"] and adx_zone and macd_s and tsi_s and near_ema
    d3_short = d3["close"] < d3["ema12"] < d3["ema25"] and d3["mdi"] > d3["pdi"] and d3["dif"] < d3["dea"]

    if w_ok_long and d1_long and d3_long:
        score, mode = 95, "Long Grid"
        reasons.append("🚀 ĐỒNG THUẬN 3 KHUNG + TSI (1W+3D+1D): Vào 100% vốn + Bật Trailing Up!")
    elif w_ok_long and d1_long:
        score, mode = 85, "Long Grid"
        reasons.append("🟢 LONG NHỊP 1 + TSI (1W Tăng + 1D Chân sóng): Vào 50% vốn, chờ 3D nhồi nốt 50%.")
    elif w_ok_short and d1_short and d3_short:
        score, mode = 95, "Short Grid"
        reasons.append("🩸 ĐỒNG THUẬN GIẢM 3 KHUNG + TSI (1W+3D+1D): Vào 100% vốn Short Grid!")
    elif w_ok_short and d1_short:
        score, mode = 85, "Short Grid"
        reasons.append("🔴 SHORT NHỊP 1 + TSI (1W Giảm + 1D Gãy trend): Vào 50% vốn, chờ 3D nhồi nốt 50%.")
    else:
        score, mode = 50, "Trung tính (Neutral)"
        reasons.append(f"⏳ CHỜ ĐIỂM ĐẸP: ADX={d1['adx']:.1f} (Chuẩn 18-35) | TSI={d1['tsi']:.1f}/{d1['tsi_sig']:.1f} | Cách EMA12={round(abs(close-d1['ema12'])/atr, 2)}xATR.")

    reasons.append(f"1D EMA12/25: {round(d1['ema12'],2)} / {round(d1['ema25'],2)} | TSI: {round(d1['tsi'],1)} / {round(d1['tsi_sig'],1)}")

    if mode == "Long Grid":
        min_px, max_px = close - 2.2 * atr, close + 4.5 * atr
    elif mode == "Short Grid":
        min_px, max_px = close - 4.5 * atr, close + 2.2 * atr
    else:
        min_px, max_px = close - 3.2 * atr, close + 3.2 * atr

    # --- BỔ SUNG BỘ LỌC BẮT CHÂN SÓNG SỚM (REVERSAL ENTRY) ---
    if score < 85 or mode not in ("Long Grid", "Short Grid"):
        if close > 0 and atr > 0 and (14.0 <= d1["adx"] <= 18.5) and (d1["adx"] > d1["prev_adx"]):
            if close > max(d1["ema12"], d1["ema25"]) and d1["pdi"] > d1["mdi"] and d1["hist"] > 0 and d1["hist"] > d1["prev_hist"]:
                score, mode = 86, "Long Grid"
                min_px = min(close - 2.2 * atr, close * 0.965)
                max_px = max(close + 6.0 * atr, close * 1.045)
                reasons.insert(0, f"⚡ CHÂN SÓNG SỚM LONG (ADX {d1['adx']:.1f} ngóc lên + Vượt EMA25 + MACD mở rộng)")
            elif close < min(d1["ema12"], d1["ema25"]) and d1["mdi"] > d1["pdi"] and d1["hist"] < 0 and d1["hist"] < d1["prev_hist"]:
                score, mode = 86, "Short Grid"
                min_px = min(close - 6.0 * atr, close * 0.955)
                max_px = max(close + 2.2 * atr, close * 1.035)
                reasons.insert(0, f"⚡ CHÂN SÓNG SỚM SHORT (ADX {d1['adx']:.1f} ngóc lên + Thủng EMA25 + MACD mở rộng)")

    span_pct = (max_px - min_px) / close * 100
    grids = int(np.clip(round(span_pct / MIN_GRID_STEP_PCT), 20, 60))
    return score, mode, _px(min_px), _px(max_px), grids, reasons
