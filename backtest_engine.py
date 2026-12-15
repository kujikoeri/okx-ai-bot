import re
import time
import requests
import pandas as pd
from datetime import datetime
from indicators import calculate_indicators, evaluate_grid_signal

OKX_BASE_URL = "https://okx.com"
COLS = ["ts", "date", "open", "high", "low", "close", "vol"]

def _fetch_hist_1d(inst_id: str, start_year: int = 2020) -> pd.DataFrame:
    url = f"{OKX_BASE_URL}/api/v5/market/history-candles"
    rows, after_ts = [], ""
    start_ms = int(datetime(start_year, 1, 1).timestamp() * 1000)

    for _ in range(15):  # Tối đa 15 lần gọi (15 x 300 = 4,500 ngày > 12 năm)
        params = {"instId": inst_id, "bar": "1D", "limit": "300"}
        if after_ts:
            params["after"] = after_ts
        try:
            resp = requests.get(url, params=params, timeout=8).json()
            data = resp.get("data", [])
        except Exception:
            break
        if not data:
            break
        for i in data:
            ts = int(i[0])
            if ts < start_ms:
                return pd.DataFrame(rows, columns=COLS).sort_values("ts").reset_index(drop=True)
            rows.append({
                "ts": ts, "date": datetime.fromtimestamp(ts / 1000).strftime("%Y-%m-%d"),
                "open": float(i[1]), "high": float(i[2]), "low": float(i[3]),
                "close": float(i[4]), "vol": float(i[5]),
            })
        after_ts = data[-1][0]
        time.sleep(0.05)

    return pd.DataFrame(rows, columns=COLS).sort_values("ts").reset_index(drop=True)

def _build_higher_tf(df_1d: pd.DataFrame, rule: str) -> pd.DataFrame:
    if df_1d.empty:
        return pd.DataFrame(columns=COLS)
    tmp = df_1d.copy()
    tmp["dt"] = pd.to_datetime(tmp["ts"], unit="ms")
    tmp = tmp.set_index("dt")
    agg = tmp.resample(rule).agg({
        "ts": "last", "date": "last", "open": "first",
        "high": "max", "low": "min", "close": "last", "vol": "sum"
    }).dropna().reset_index(drop=True)
    return agg[COLS]

def run_telegram_backtest(raw_sym: str, cap_info: str = "100$ | Đòn bẩy 2.5x") -> str:
    sym = raw_sym.upper().strip()
    if not sym.endswith("-USDT-SWAP"):
        sym = f"{sym}-USDT-SWAP"

    m = re.search(r"(\d+(?:\.\d+)?)x", cap_info)
    lev = float(m.group(1)) if m else 2.5
    capital = 100.0

    df_1d = _fetch_hist_1d(sym, 2020)
    if len(df_1d) < 40:
        return f"⚠️ Không đủ dữ liệu lịch sử trên OKX cho mã `{sym}`."

    df_3d = _build_higher_tf(df_1d, "3D")
    df_1w = _build_higher_tf(df_1d, "W-MON")

    trades, in_pos, pos = [], False, {}
    valid_df = df_1d[df_1d["date"] >= "2021-01-01"]
    start_idx = max(35, int(valid_df.index[0])) if not valid_df.empty else 35

    for i in range(start_idx, len(df_1d)):
        row = df_1d.iloc[i]
        cur_ts, cur_date, cur_close = row["ts"], row["date"], row["close"]
        sub_1d = df_1d.iloc[max(0, i - 100):i + 1]
        sub_3d = df_3d[df_3d["ts"] <= cur_ts].tail(80)
        sub_1w = df_1w[df_1w["ts"] <= cur_ts].tail(80)
        try:
            data = calculate_indicators(sub_1d, sub_3d, sub_1w)
        except Exception:
            continue

        if not in_pos:
            score, mode, min_px, max_px, _, _ = evaluate_grid_signal(data)
            if score >= 85 and mode in ("Long Grid", "Short Grid"):
                in_pos = True
                sl_px = cur_close - 2.0 * data["atr"] if mode == "Long Grid" else cur_close + 2.0 * data["atr"]
                pos = {"entry_date": cur_date, "mode": mode, "entry_px": cur_close, "sl_px": sl_px, "min_px": min_px, "max_px": max_px, "grid_bonus": 0.0}
        else:
            pos["grid_bonus"] += ((row["high"] - row["low"]) / cur_close * 100) * 0.22 * (lev / 2.0)
            exit_reason, exit_px = None, cur_close
            if pos["mode"] == "Long Grid":
                if row["low"] <= pos["sl_px"]:
                    exit_reason, exit_px = "SL Cứng", pos["sl_px"]
                elif cur_close < data["ema25"] and data["mdi"] > data["pdi"]:
                    exit_reason = "Early Exit"
                elif data["d1"]["adx"] > 40 and data["d1"]["adx"] < data["d1"]["prev_adx"]:
                    exit_reason = "Chốt lời ADX"
                elif cur_close >= pos["max_px"]:
                    exit_reason = "Chạm đỉnh biên"
            else:
                if row["high"] >= pos["sl_px"]:
                    exit_reason, exit_px = "SL Cứng", pos["sl_px"]
                elif cur_close > data["ema25"] and data["pdi"] > data["mdi"]:
                    exit_reason = "Early Exit"
                elif data["d1"]["adx"] > 40 and data["d1"]["adx"] < data["d1"]["prev_adx"]:
                    exit_reason = "Chốt lời ADX"
                elif cur_close <= pos["min_px"]:
                    exit_reason = "Chạm đáy biên"

            if exit_reason:
                raw_pct = ((exit_px - pos["entry_px"]) / pos["entry_px"] * 100) if pos["mode"] == "Long Grid" else ((pos["entry_px"] - exit_px) / pos["entry_px"] * 100)
                net_usd = round(capital * (raw_pct * lev * 0.65 + pos["grid_bonus"] - 0.15 * lev) / 100, 2)
                trades.append({"yr": cur_date[:4], "open": pos["entry_date"][5:], "close": cur_date[5:], "side": "LONG" if pos["mode"] == "Long Grid" else "SHORT", "pnl": net_usd})
                in_pos = False

    if not trades:
        return f"📭 Không có lệnh nào khớp chuẩn >=85đ cho `{sym}`."

    df = pd.DataFrame(trades)
    tot, wr = round(df["pnl"].sum(), 2), round((df["pnl"] > 0).mean() * 100, 1)
    cum = df["pnl"].cumsum()
    mdd = round((cum - cum.cummax()).min(), 2)

    lines = [
        f"📊 **BACKTEST LỊCH SỬ: {sym}**",
        f"• Vốn: `100$` | Đòn bẩy: `{lev}x` | Tổng: **{len(df)} lệnh**",
        f"• Tỷ lệ thắng: **{wr}%** | Max DD: `{mdd}$`",
        f"• **Lãi ròng tổng: {tot:+.2f}$ ({tot:+.1f}%)**\n",
        "📅 **Hiệu suất từng năm:**"
    ]
    for yr, grp in df.groupby("yr"):
        lines.append(f"  - `{yr}`: **{grp['pnl'].sum():+.2f}$** ({len(grp)} lệnh)")

    lines.append("\n🕒 **5 lệnh gần nhất:**")
    for _, r in df.tail(5).iterrows():
        icon = "🟢" if r["pnl"] >= 0 else "🔴"
        lines.append(f"  {icon} `{r['open']}→{r['close']}` | {r['side']} | **{r['pnl']:+.2f}$**")
    return "\n".join(lines)
