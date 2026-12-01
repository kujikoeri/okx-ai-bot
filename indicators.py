import os
import joblib
import requests
import numpy as np
import pandas as pd

BASE_URL = "https://okx.com"
MODEL_PATH = "grid_ai_model.pkl"
ai_model = joblib.load(MODEL_PATH) if os.path.exists(MODEL_PATH) else None

def fetch_okx_data(symbol: str, bar: str = "1H", limit: int = 120) -> pd.DataFrame:
    url_candles = f"{BASE_URL}/api/v5/market/candles"
    res = requests.get(url_candles, params={"instId": symbol, "bar": bar, "limit": str(limit)}, timeout=10).json()
    if res.get("code") != "0" or not res.get("data"):
        raise ValueError(f"Không lấy được dữ liệu nến cho {symbol}")

    cols = ["ts", "o", "h", "l", "c", "vol", "volCcy", "volCcyQuote", "confirm"]
    df = pd.DataFrame(res["data"], columns=cols)
    for col in ["o", "h", "l", "c", "vol"]:
        df[col] = df[col].astype(float)
    df = df.iloc[::-1].reset_index(drop=True)

    # Lấy dữ liệu Open Interest (OI)
    try:
        url_oi = f"{BASE_URL}/api/v5/rubik/stat/contracts/open-interest-volume"
        inst_family = symbol.replace("-SWAP", "")
        res_oi = requests.get(url_oi, params={"ccy": inst_family.split("-")[0], "period": bar}, timeout=5).json()
        if res_oi.get("code") == "0" and len(res_oi.get("data", [])) >= 2:
            oi_now = float(res_oi["data"][0][1])
            oi_prev = float(res_oi["data"][1][1])
            df["oi_change"] = ((oi_now - oi_prev) / oi_prev) * 100 if oi_prev > 0 else 0.0
        else:
            df["oi_change"] = 0.0
    except Exception:
        df["oi_change"] = 0.0

    return df

def _calc_rci(series: pd.Series, period: int) -> float:
    if len(series) < period:
        return 0.0
    y = series.tail(period).values
    rank_time = np.arange(1, period + 1)
    rank_price = pd.Series(y).rank(method="average").values
    d2 = np.sum((rank_time - rank_price) ** 2)
    rci = (1 - (6 * d2) / (period * (period ** 2 - 1))) * 100
    return round(float(rci), 2)

def calculate_indicators(df: pd.DataFrame) -> dict:
    close = df["c"]
    high = df["h"]
    low = df["l"]

    # 1. RCI (9, 26, 52)
    rci_9 = _calc_rci(close, 9)
    rci_26 = _calc_rci(close, 26)
    rci_52 = _calc_rci(close, 52)

    # 2. Bollinger Bands (20, 2)
    sma20 = close.rolling(20).mean()
    std20 = close.rolling(20).std()
    bb_upper = float((sma20 + 2 * std20).iloc[-1])
    bb_lower = float((sma20 - 2 * std20).iloc[-1])
    bb_width = round(((bb_upper - bb_lower) / float(sma20.iloc[-1])) * 100, 2)

    # 3. ADX (14) & ATR (14)
    tr1 = high - low
    tr2 = (high - close.shift(1)).abs()
    tr3 = (low - close.shift(1)).abs()
    tr = pd.concat([tr1, tr2, tr3], axis=1).max(axis=1)
    atr14 = float(tr.rolling(14).mean().iloc[-1])

    up_move = high - high.shift(1)
    down_move = low.shift(1) - low
    plus_dm = np.where((up_move > down_move) & (up_move > 0), up_move, 0.0)
    minus_dm = np.where((down_move > up_move) & (down_move > 0), down_move, 0.0)

    tr_smooth = tr.rolling(14).sum()
    plus_di = 100 * (pd.Series(plus_dm).rolling(14).sum() / tr_smooth)
    minus_di = 100 * (pd.Series(minus_dm).rolling(14).sum() / tr_smooth)
    dx = (abs(plus_di - minus_di) / (plus_di + minus_di).replace(0, np.nan)) * 100
    adx = round(float(dx.rolling(14).mean().fillna(20).iloc[-1]), 2)

    # 4. CVD (Cumulative Volume Delta ước tính từ nến)
    candle_range = (high - low).replace(0, np.nan)
    buy_vol = df["vol"] * ((close - low) / candle_range).fillna(0.5)
    sell_vol = df["vol"] * ((high - close) / candle_range).fillna(0.5)
    cvd_series = (buy_vol - sell_vol).cumsum()
    cvd_slope = round(float(cvd_series.iloc[-1] - cvd_series.iloc[-6]), 2)

    # 5. OI Change
    oi_change = round(float(df["oi_change"].iloc[-1]), 2)

    return {
        "close": float(close.iloc[-1]),
        "bb_upper": bb_upper,
        "bb_lower": bb_lower,
        "bb_width": bb_width,
        "adx": adx,
        "atr": atr14,
        "rci_9": rci_9,
        "rci_26": rci_26,
        "rci_52": rci_52,
        "cvd_slope": cvd_slope,
        "oi_change": oi_change
    }

def evaluate_grid_signal(data: dict) -> tuple:
    close = data["close"]
    adx = data["adx"]
    rci_9 = data["rci_9"]
    rci_26 = data["rci_26"]
    rci_52 = data["rci_52"]
    bb_width = data["bb_width"]
    cvd_slope = data["cvd_slope"]
    oi_change = data["oi_change"]

    reasons = []
    # 1. Điểm gốc từ mô hình AI XGBoost (đo độ ổn định của cấu trúc nến)
    if ai_model is not None:
        features = np.array([[adx, bb_width, rci_9, rci_26, rci_52, cvd_slope, oi_change]])
        prob = float(ai_model.predict_proba(features)[0][1])
        base_score = int(round(prob * 100))
    else:
        base_score = 50

    score = base_score
    mode = "Trung tính (Neutral)"

    # 2. PHÂN LOẠI CHIẾN LƯỢC: ĐI NGANG (NEUTRAL) HAY CÓ SÓNG (LONG / SHORT GRID)
    if adx < 22:
        # Kịch bản A: Thị trường đi ngang -> Ưu tiên Neutral Grid
        mode = "Trung tính (Neutral)"
        score = min(100, base_score + 12)
        reasons.append(f"AI gốc: {base_score}% | ADX thấp ({adx} < 22): Thị trường đi ngang lý tưởng cho lưới Trung tính.")
        if -45 <= rci_26 <= 45:
            score = min(100, score + 5)
            reasons.append(f"RCI26 cân bằng ({rci_26}): Giá dao động đều quanh trục giữa.")

    elif adx >= 24:
        # Kịch bản B: Thị trường có xu hướng rõ rệt -> Săn kèo Long Grid hoặc Short Grid
        if (rci_26 < -45 and rci_9 > rci_26) or (rci_52 > 20 and rci_9 > 0 and cvd_slope > 0):
            mode = "Long Grid"
            trend_bonus = 20 if adx <= 38 else 12
            if cvd_slope > 0:
                trend_bonus += 8
            score = min(100, max(base_score, 52) + trend_bonus)
            reasons.append(f"🔥 Tín hiệu SÓNG TĂNG (ADX {adx}): Phù hợp mở Long Grid.")
            reasons.append(f"RCI9 ({rci_9}) / RCI26 ({rci_26}) xác nhận lực mua, CVD dương ({cvd_slope}).")

        elif (rci_26 > 45 and rci_9 < rci_26) or (rci_52 < -20 and rci_9 < 0 and cvd_slope < 0):
            mode = "Short Grid"
            trend_bonus = 20 if adx <= 38 else 12
            if cvd_slope < 0:
                trend_bonus += 8
            score = min(100, max(base_score, 52) + trend_bonus)
            reasons.append(f"❄️ Tín hiệu SÓNG GIẢM (ADX {adx}): Phù hợp mở Short Grid.")
            reasons.append(f"RCI9 ({rci_9}) / RCI26 ({rci_26}) xác nhận lực bán, CVD âm ({cvd_slope}).")

        else:
            mode = "Trung tính (Neutral)"
            score = max(0, base_score - 15)
            reasons.append(f"ADX cao ({adx}) nhưng RCI & dòng tiền chưa đồng thuận điểm vào Long/Short.")
    else:
        reasons.append(f"AI gốc: {base_score}% | ADX trung bình ({adx}): Chờ xác nhận rõ hơn giữa đi ngang và có sóng.")

    # 3. CÂN BẰNG BIÊN ĐỘ THEO TỪNG CHẾ ĐỘ LƯỚI
    min_safe_gap = max(close * 0.035, data["atr"] * 2.5)
    if mode == "Long Grid":
        min_px = min(data["bb_lower"], close - min_safe_gap)
        max_px = max(data["bb_upper"], close + min_safe_gap * 1.4)
    elif mode == "Short Grid":
        min_px = min(data["bb_lower"], close - min_safe_gap * 1.4)
        max_px = max(data["bb_upper"], close + min_safe_gap)
    else:
        min_px = min(data["bb_lower"], close - min_safe_gap)
        max_px = max(data["bb_upper"], close + min_safe_gap)

    spread_pct = ((max_px - min_px) / close) * 100
    grids = int(np.clip(round(spread_pct * 5), 30, 80))

    return score, mode, min_px, max_px, grids, reasons
