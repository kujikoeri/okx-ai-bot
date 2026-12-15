import re
import time
import requests
import pandas as pd
from datetime import datetime
from indicators import calculate_indicators, evaluate_grid_signal

OKX_BASE_URL = "https://okx.com"
COLS = ["ts", "date", "open", "high", "low", "close", "vol"]
INITIAL_CAPITAL = 100.0
MAX_CAPITAL_CAP = 2000.0

def _fetch_hist_1d(inst_id: str, start_year: int = 2020) -> pd.DataFrame:
    url = f"{OKX_BASE_URL}/api/v5/market/history-candles"
    rows, after_ts = [], ""
    start_ms = int(datetime(start_year, 1, 1).timestamp() * 1000)

    for _ in range(15):
        params = {"instId": inst_id, "bar": "1D", "limit": "300"}
        if after_ts:
            params["after"] = after_ts
        try:
            data = requests.get(url, params=params, timeout=8).json().get("data", [])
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

def _simulate_compound(roi_list: list, ratio: float, cap_limit: float = MAX_CAPITAL_CAP) -> dict:
    bot_cap, withdrawn, eq = INITIAL_CAPITAL, 0.0, []
    for pct in roi_list:
        pnl = bot_cap * (pct / 100.0)
        if pnl > 0:
            reinv = pnl * ratio
            safe = pnl - reinv
            if bot_cap + reinv > cap_limit:
                overflow = (bot_cap + reinv) - cap_limit
                bot_cap = cap_limit
                withdrawn += safe + overflow
            else:
                bot_cap += reinv
                withdrawn += safe
        else:
            bot_cap = max(10.0, bot_cap + pnl)
        eq.append(bot_cap + withdrawn)

    s_eq = pd.Series(eq)
    mdd = round(((s_eq - s_eq.cummax()) / s_eq.cummax() * 100).min(), 1) if not s_eq.empty else 0.0
    return {"net": round((bot_cap - INITIAL_CAPITAL) + withdrawn, 2), "withdrawn": round(withdrawn, 2), "mdd": mdd}

def run_telegram_backtest(raw_sym: str, cap_info: str = "100$ | Đòn bẩy 2.5x") -> str:
    sym = raw_sym.upper().strip()
    if not sym.endswith("-USDT-SWAP"):
        sym = f"{sym}-USDT-SWAP"

    m = re.search(r"(\d+(?:\.\d+)?)x", cap_info)
    lev = float(m.group(1)) if m else 2.5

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
        sub_1d = df_1d.iloc[max(0, i - 120):i + 1]
        sub_3d = df_3d[df_3d["ts"] <= cur_ts].tail(100)
        sub_1w = df_1w[df_1w["ts"] <= cur_ts].tail(100)
        try:
            data = calculate_indicators(sub_1d, sub_3d, sub_1w)
        except Exception:
            continue

        if not in_pos:
            score, mode, min_px, max_px, _, _ = evaluate_grid_signal(data)
            if score >= 85 and mode in ("Long Grid", "Short Grid"):
                in_pos = True
                sl_px = cur_close - 2.0 * data["atr"] if mode == "Long Grid" else cur_close + 2.0 * data["atr"]
                pos = {
                    "entry_date": cur_date, "mode": mode, "entry_px": cur_close,
                    "sl_px": sl_px, "min_px": min_px, "max_px": max_px,
                    "grid_bonus": 0.0, "days": 0
                }
        else:
            pos["days"] += 1
            exit_reason, exit_px = None, cur_close

            if pos["mode"] == "Long Grid":
                if row["low"] <= pos["sl_px"]:
                    exit_reason, exit_px = "SL Cứng", pos["sl_px"]
                elif row["high"] >= pos["max_px"]:
                    exit_reason, exit_px = "Chạm đỉnh biên", pos["max_px"]
                elif cur_close < data["ema25"] and data["mdi"] > data["pdi"]:
                    exit_reason = "Early Exit"
            else:
                if row["high"] >= pos["sl_px"]:
                    exit_reason, exit_px = "SL Cứng", pos["sl_px"]
                elif row["low"] <= pos["min_px"]:
                    exit_reason, exit_px = "Chạm đáy biên", pos["min_px"]
                elif cur_close > data["ema25"] and data["pdi"] > data["mdi"]:
                    exit_reason = "Early Exit"

            # Chỉ cộng lãi lưới nếu ngày đó không dính SL cứng (dao động thực trong biên)
            if exit_reason != "SL Cứng":
                eff_high = min(row["high"], pos["max_px"])
                eff_low = max(row["low"], pos["min_px"])
                if eff_high > eff_low:
                    pos["grid_bonus"] += ((eff_high - eff_low) / cur_close * 100) * 0.22 * (lev / 2.0)

            if exit_reason:
                raw_pct = ((exit_px - pos["entry_px"]) / pos["entry_px"] * 100) if pos["mode"] == "Long Grid" else ((pos["entry_px"] - exit_px) / pos["entry_px"] * 100)
                total_fee_pct = (0.15 + pos["days"] * 0.07) * lev
                roi_pct = round(raw_pct * lev * 0.65 + pos["grid_bonus"] - total_fee_pct, 2)
                fixed_usd = round(INITIAL_CAPITAL * roi_pct / 100.0, 2)
                trades.append({
                    "yr": cur_date[:4], "open": pos["entry_date"][5:], "close": cur_date[5:],
                    "days": pos["days"], "side": "LONG" if pos["mode"] == "Long Grid" else "SHORT",
                    "roi": roi_pct, "pnl": fixed_usd
                })
                in_pos = False

    if not trades:
        return f"📭 Không có lệnh nào khớp chuẩn Song kiếm TSI + MACD cho `{sym}`."

    df = pd.DataFrame(trades)
    tot_fixed = round(df["pnl"].sum(), 2)
    wr = round((df["roi"] > 0).mean() * 100, 1)
    roi_list = df["roi"].tolist()
    c25 = _simulate_compound(roi_list, 0.25)
    c50 = _simulate_compound(roi_list, 0.50)

    lines = [
        f"📊 **BACKTEST SONG KIẾM (Đã trừ phí & Funding): {sym}**",
        f"• Vốn gốc: `100$` | Đòn bẩy: `{lev}x` | Tổng: **{len(df)} lệnh** (Win: **{wr}%**)\n",
        "💰 **So sánh Quản lý vốn (Trần 2,000$/bot):**",
        f"  1️⃣ Cố định `100$` (Rút 100%): **{tot_fixed:+,.2f}$**",
        f"  2️⃣ Lãi kép `25%` (Rút 75%): **{c25['net']:+,.2f}$** *(Rút ví `{c25['withdrawn']:,.0f}$` | DD `{c25['mdd']}%`)*",
        f"  3️⃣ Lãi kép `50%` (Rút 50%): **{c50['net']:+,.2f}$** *(Rút ví `{c50['withdrawn']:,.0f}$` | DD `{c50['mdd']}%`)*\n",
        "📅 **Hiệu suất từng năm (Vốn cố định 100$):**"
    ]
    for yr, grp in df.groupby("yr"):
        lines.append(f"  - `{yr}`: **{grp['pnl'].sum():+.2f}$** ({len(grp)} lệnh)")

    lines.append("\n🕒 **5 lệnh gần nhất (Vốn 100$):**")
    for _, r in df.tail(5).iterrows():
        icon = "🟢" if r["pnl"] >= 0 else "🔴"
        lines.append(f"  {icon} `{r['open']}→{r['close']}` ({r['days']}d) | {r['side']} | **{r['pnl']:+.2f}$**")
    return "\n".join(lines)
