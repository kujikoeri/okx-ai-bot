import os
import joblib
import requests
import numpy as np
import pandas as pd

HEADERS = {"User-Agent": "Mozilla/5.0"}
BASE_URL = "https://okx.com"
AI_MODEL = joblib.load("grid_ai_model.pkl") if os.path.exists("grid_ai_model.pkl") else None

def fetch_okx_data(symbol: str, bar: str = "1H", limit: int = 100) -> pd.DataFrame:
    candle_url = f"{BASE_URL}/api/v5/market/candles"
    response = requests.get(candle_url, params={"instId": symbol, "bar": bar, "limit": limit}, headers=HEADERS, timeout=10)
    res = response.json()
    if res["code"] != "0":
        raise Exception(f"Lỗi API OKX ({symbol}): {res['msg']}")
    
    cols = ["ts", "open", "high", "low", "close", "vol", "volCcy", "volCcyQuote", "confirm"]
    df = pd.DataFrame(res["data"][::-1], columns=cols)
    for col in ["open", "high", "low", "close", "vol"]:
        df[col] = df[col].astype(float)
    df = df[df["confirm"] == "1"].reset_index(drop=True)

    # Lấy dữ liệu OI hiện tại và 24h trước (bọc try/except để an toàn với cả cổ phiếu Mỹ)
    oi_val, oi_change = 0.0, 0.0
    try:
        ccy = symbol.split("-")[0]
        oi_hist = requests.get(f"{BASE_URL}/api/v5/rubik/stat/contracts/open-interest-history",
                               params={"ccy": ccy, "period": bar}, headers=HEADERS, timeout=5).json()
        
        if oi_hist.get("code") == "0" and len(oi_hist.get("data", [])) >= 25:
            oi_val = float(oi_hist["data"][0][1])
            oi_24h_ago = float(oi_hist["data"][24][1])
            if oi_24h_ago > 0:
                oi_change = ((oi_val - oi_24h_ago) / oi_24h_ago) * 100
        else:
            oi_res = requests.get(f"{BASE_URL}/api/v5/public/open-interest",
                                  params={"instType": "SWAP", "instId": symbol}, headers=HEADERS, timeout=5).json()
            if oi_res.get("code") == "0" and len(oi_res.get("data", [])) > 0:
                oi_val = float(oi_res["data"][0]["oiCcy"])
    except Exception:
        pass

    df["oi"] = oi_val
    df["oi_change"] = oi_change
    return df

def calculate_indicators(df: pd.DataFrame) -> dict:
    candle_range = df["high"] - df["low"]
    buy_vol = np.where(candle_range > 0, df["vol"] * ((df["close"] - df["low"]) / candle_range), df["vol"] * 0.5)
    sell_vol = np.where(candle_range > 0, df["vol"] * ((df["high"] - df["close"]) / candle_range), df["vol"] * 0.5)
    cvd = (buy_vol - sell_vol).cumsum()
    df["cvd_slope"] = cvd - pd.Series(cvd).rolling(20).mean()

    def calc_rci(series: pd.Series, period: int):
        def rci_win(w):
            n = len(w)
            p_ranks = pd.Series(w).rank(ascending=False, method='min').values
            t_ranks = np.arange(n, 0, -1)
            return (1.0 - (6.0 * np.sum((t_ranks - p_ranks) ** 2)) / (n * (n**2 - 1.0))) * 100.0
        return series.rolling(period).apply(rci_win, raw=True)

    df["rci_9"] = calc_rci(df["close"], 9)
    df["rci_26"] = calc_rci(df["close"], 26)
    df["rci_52"] = calc_rci(df["close"], 52)

    high, low, close = df["high"], df["low"], df["close"]
    plus_dm = np.where((high.diff() > -low.diff()) & (high.diff() > 0), high.diff(), 0.0)
    minus_dm = np.where((-low.diff() > high.diff()) & (-low.diff() > 0), -low.diff(), 0.0)
    tr = pd.concat([high - low, (high - close.shift()).abs(), (low - close.shift()).abs()], axis=1).max(axis=1)
    atr14 = tr.ewm(alpha=1/14, adjust=False).mean()
    plus_di = 100 * (pd.Series(plus_dm).ewm(alpha=1/14, adjust=False).mean() / atr14)
    minus_di = 100 * (pd.Series(minus_dm).ewm(alpha=1/14, adjust=False).mean() / atr14)
    dx = 100 * (plus_di - minus_di).abs() / (plus_di + minus_di)
    df["adx"] = dx.ewm(alpha=1/14, adjust=False).mean()

    boll_mid = close.rolling(20).mean()
    boll_std = close.rolling(20).std()
    df["boll_upper"] = boll_mid + 2 * boll_std
    df["boll_lower"] = boll_mid - 2 * boll_std
    df["boll_width"] = (df["boll_upper"] - df["boll_lower"]) / boll_mid * 100

    latest = df.iloc[-1]
    return {
        "close": round(latest["close"], 4), "cvd_slope": round(latest["cvd_slope"], 2),
        "rci_9": round(latest["rci_9"], 2), "rci_26": round(latest["rci_26"], 2),
        "rci_52": round(latest["rci_52"], 2), "adx": round(latest["adx"], 2),
        "boll_upper": round(latest["boll_upper"], 4), "boll_lower": round(latest["boll_lower"], 4),
        "boll_width": round(latest["boll_width"], 2), "oi_val": latest["oi"],
        "oi_change": round(latest["oi_change"], 2)
    }

def evaluate_grid_signal(data: dict):
    reasons = []
    mode = "Trung tính (Neutral)"

    if data["rci_52"] > 40 and data["rci_9"] < -50 and data["cvd_slope"] > 0:
        mode = "Long Grid"
        reasons.append("Xu hướng tăng (RCI52 > 40), hồi ngắn hạn (RCI9 < -50) + CVD dương")
    elif data["rci_52"] < -40 and data["rci_9"] > 50 and data["cvd_slope"] < 0:
        mode = "Short Grid"
        reasons.append("Xu hướng giảm (RCI52 < -40), hồi ngắn hạn (RCI9 > 50) + CVD âm")
    else:
        reasons.append("Dải RCI đi ngang cân bằng")

    if AI_MODEL is not None:
        features = [[data["cvd_slope"], data["rci_9"], data["rci_26"], data["rci_52"], data["adx"], data["boll_width"], data["oi_change"]]]
        prob = AI_MODEL.predict_proba(features)[0][1] * 100
        score = int(round(prob))
        reasons.insert(0, f"AI (5/5 chỉ báo) dự đoán {score}% giữ vững biên 24h (OI 24h: {data['oi_change']:+.1f}%)")
    else:
        score = 50
        if data["adx"] < 22: score += 20
        if 1.8 <= data["boll_width"] <= 6.5: score += 15

    min_px, max_px = data["boll_lower"], data["boll_upper"]
    range_pct = (max_px - min_px) / data["close"] * 100
    grids = max(10, min(int(range_pct / 0.15) if range_pct > 0 else 20, 120))
    return score, mode, min_px, max_px, grids, reasons
