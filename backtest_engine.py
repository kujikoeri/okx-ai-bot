import re
import time
import requests
import pandas as pd
from datetime import datetime
from indicators import calculate_indicators, evaluate_grid_signal

OKX_BASE_URL = "https://okx.com"
COLS = ["ts", "date", "open", "high", "low", "close", "vol"]
INITIAL_CAPITAL = 150.0        # Tổng vốn nạp vào mỗi bot trên OKX
OKX_GRID_RATIO = 2.0 / 3.0     # OKX dùng 2/3 (100$) chạy lưới, giữ 1/3 (50$) dự trữ
MAX_CAPITAL_CAP = 2000.0
_CONTRACT_CACHE = {}

def _get_okx_contract_specs(inst_id: str) -> tuple:
    if inst_id in _CONTRACT_CACHE:
        return _CONTRACT_CACHE[inst_id]
    try:
        url = f"{OKX_BASE_URL}/api/v5/public/instruments"
        res = requests.get(url, params={"instType": "SWAP", "instId": inst_id}, timeout=8).json()
        data = res.get("data", [])
        if data:
            ct_val = float(data[0].get("ctVal", 1.0))
            min_sz = float(data[0].get("minSz", 1.0))
            _CONTRACT_CACHE[inst_id] = (ct_val, min_sz)
            return ct_val, min_sz
    except Exception:
        pass
    return 1.0, 0.01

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
    agg = tmp.set_index("dt").resample(rule).agg({
        "ts": "last", "date": "last", "open": "first",
        "high": "max", "low": "min", "close": "last", "vol": "sum"
    }).dropna().reset_index(drop=True)
    return agg[COLS]

def _simulate_compound(roi_list: list, ratio: float, cap_limit: float = MAX_CAPITAL_CAP) -> dict:
    bot_cap, withdrawn, eq = INITIAL_CAPITAL, 0.0, []
    for pct in roi_list:
        pnl = bot_cap * (pct / 100.0)
        if pnl > 0:
            reinv, safe = pnl * ratio, pnl * (1.0 - ratio)
            if bot_cap + reinv > cap_limit:
                withdrawn += safe + (bot_cap + reinv - cap_limit)
                bot_cap = cap_limit
            else:
                bot_cap += reinv
                withdrawn += safe
        else:
            bot_cap = max(10.0, bot_cap + pnl)
        eq.append(bot_cap + withdrawn)
    s_eq = pd.Series(eq)
    mdd = round(((s_eq - s_eq.cummax()) / s_eq.cummax() * 100).min(), 1) if not s_eq.empty else 0.0
    return {"net": round((bot_cap - INITIAL_CAPITAL) + withdrawn, 2), "withdrawn": round(withdrawn, 2), "mdd": mdd}
def _run_strategy_pass(df_1d: pd.DataFrame, df_3d: pd.DataFrame, df_1w: pd.DataFrame, lev: float, use_trailing: bool, inst_id: str = "") -> tuple:
    trades, in_pos, pos = [], False, {}
    valid_df = df_1d[df_1d["date"] >= "2021-01-01"]
    start_idx = max(35, int(valid_df.index[0])) if not valid_df.empty else 35
    active_grid_cap = INITIAL_CAPITAL * OKX_GRID_RATIO
    ct_val, min_sz = _get_okx_contract_specs(inst_id) if inst_id else (1.0, 0.01)
    rejected_min_usd = 0.0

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
            score, mode, min_px, max_px, sig_grids, _ = evaluate_grid_signal(data)
            if score >= 85 and mode in ("Long Grid", "Short Grid"):
                desired_grids = int(sig_grids) if sig_grids and int(sig_grids) > 0 else 20
                min_notional = cur_close * ct_val * min_sz
                max_okx_grids = int((active_grid_cap * lev * 0.85) // min_notional) if min_notional > 0 else desired_grids

                if max_okx_grids < 3:
                    req_usd = round((max(desired_grids, 5) * min_notional) / (lev * 0.85), 2)
                    rejected_min_usd = max(rejected_min_usd, req_usd)
                    continue

                real_grids = min(desired_grids, max_okx_grids)
                in_pos = True
                sl_px = cur_close - 2.0 * data["atr"] if mode == "Long Grid" else cur_close + 2.0 * data["atr"]
                pos = {
                    "entry_date": cur_date, "mode": mode, "entry_px": cur_close,
                    "sl_px": sl_px, "min_px": min_px, "max_px": max_px,
                    "grid_bonus": 0.0, "days": 0, "trails": 0,
                    "grid_eff": min(1.0, real_grids / float(desired_grids))
                }
        else:
            pos["days"] += 1
            exit_reason, exit_px = None, cur_close
            if pos["mode"] == "Long Grid":
                if row["high"] >= pos["entry_px"] + 2.0 * data["atr"]:
                    pos["sl_px"] = max(pos["sl_px"], pos["entry_px"] + 0.15 * data["atr"])
                if row["low"] <= pos["sl_px"]:
                    exit_reason, exit_px = "SL Cứng", pos["sl_px"]
                elif row["high"] >= pos["max_px"]:
                    if use_trailing:
                        shift = row["high"] - pos["max_px"]
                        pos["max_px"], pos["min_px"] = row["high"], pos["min_px"] + shift
                        pos["sl_px"] = max(pos["sl_px"], row["high"] - 2.0 * data["atr"])
                        pos["trails"] += 1
                    else:
                        exit_reason, exit_px = "Chạm đỉnh biên", pos["max_px"]
                if not exit_reason and cur_close < data["ema25"] and data["mdi"] > data["pdi"]:
                    exit_reason = "Early Exit"
            else:
                if row["low"] <= pos["entry_px"] - 2.0 * data["atr"]:
                    pos["sl_px"] = min(pos["sl_px"], pos["entry_px"] - 0.15 * data["atr"])
                if row["high"] >= pos["sl_px"]:
                    exit_reason, exit_px = "SL Cứng", pos["sl_px"]
                elif row["low"] <= pos["min_px"]:
                    if use_trailing:
                        shift = pos["min_px"] - row["low"]
                        pos["min_px"], pos["max_px"] = row["low"], pos["max_px"] - shift
                        pos["sl_px"] = min(pos["sl_px"], row["low"] + 2.0 * data["atr"])
                        pos["trails"] += 1
                    else:
                        exit_reason, exit_px = "Chạm đáy biên", pos["min_px"]
                if not exit_reason and cur_close > data["ema25"] and data["pdi"] > data["mdi"]:
                    exit_reason = "Early Exit"

            if exit_reason != "SL Cứng":
                eff_high, eff_low = min(row["high"], pos["max_px"]), max(row["low"], pos["min_px"])
                if eff_high > eff_low:
                    pos["grid_bonus"] += ((eff_high - eff_low) / cur_close * 100) * 0.22 * (lev / 2.0) * pos.get("grid_eff", 1.0)

            if exit_reason:
                raw_pct = ((exit_px - pos["entry_px"]) / pos["entry_px"] * 100) if pos["mode"] == "Long Grid" else ((pos["entry_px"] - exit_px) / pos["entry_px"] * 100)
                total_fee_pct = (0.15 + pos["days"] * 0.07 + pos["trails"] * 0.05) * lev
                fixed_usd = round(active_grid_cap * (raw_pct * lev * 0.65 + pos["grid_bonus"] - total_fee_pct) / 100.0, 2)
                trades.append({
                    "yr": cur_date[:4], "open": pos["entry_date"][5:], "close": cur_date[5:],
                    "days": pos["days"], "trails": pos["trails"],
                    "side": "LONG" if pos["mode"] == "Long Grid" else "SHORT",
                    "roi": round((fixed_usd / INITIAL_CAPITAL) * 100.0, 2), "pnl": fixed_usd
                })
                in_pos = False
    return trades, rejected_min_usd

def run_telegram_backtest(raw_sym: str, cap_info: str = "150$ | Đòn bẩy 2.5x") -> str:
    sym = raw_sym.upper().strip()
    if not sym.endswith("-USDT-SWAP"):
        sym = f"{sym}-USDT-SWAP"
    m = re.search(r"(\d+(?:\.\d+)?)x", cap_info)
    lev = float(m.group(1)) if m else 2.5

    df_1d = _fetch_hist_1d(sym, 2020)
    if len(df_1d) < 40:
        return f"⚠️ Không đủ dữ liệu lịch sử trên OKX cho mã `{sym}`."
    df_3d, df_1w = _build_higher_tf(df_1d, "3D"), _build_higher_tf(df_1d, "W-MON")

    trades_fixed, req_f = _run_strategy_pass(df_1d, df_3d, df_1w, lev, False, inst_id=sym)
    trades_trail, req_t = _run_strategy_pass(df_1d, df_3d, df_1w, lev, True, inst_id=sym)
    req_usd = max(req_f, req_t)

    if not trades_trail:
        if req_usd > 0:
            return f"🚫 Mã `{sym}` không đủ vốn chạy lưới `100$` trên thực tế OKX (Sàn yêu cầu tối thiểu ~`{req_usd}$` — Lỗi 51340)."
        return f"📭 Không có lệnh nào khớp chuẩn Song kiếm TSI + MACD cho `{sym}`."

    df_f, df_t = pd.DataFrame(trades_fixed), pd.DataFrame(trades_trail)
    net_f, wr_f = round(df_f["pnl"].sum(), 2), round((df_f["roi"] > 0).mean() * 100, 1)
    net_t, wr_t = round(df_t["pnl"].sum(), 2), round((df_t["roi"] > 0).mean() * 100, 1)
    c25, c50 = _simulate_compound(df_t["roi"].tolist(), 0.25), _simulate_compound(df_t["roi"].tolist(), 0.50)

    winner_tag = "🚀 **Trailing Dời biên thắng**" if net_t > net_f else "🛡️ **Chốt cứng tại biên thắng**"
    lines = [
        f"📊 **BACKTEST CHUẨN VỐN OKX: {sym}**",
        f"• Tổng nạp: `150$` (`100$` lưới + `50$` dự trữ) | `{lev}x` | {winner_tag}\n",
        "⚖️ **1. Chốt biên vs. Dời biên (Vốn cố định 150$):**",
        f"  ▪ Chốt cứng tại biên: **{net_f:+,.2f}$** ({len(df_f)} lệnh | Win `{wr_f}%`)",
        f"  ▪ Trailing Dời biên: **{net_t:+,.2f}$** ({len(df_t)} lệnh | Win `{wr_t}%` | Dời `{int(df_t['trails'].sum())}` lần)\n",
        "💰 **2. Lãi kép cho chế độ Trailing (Trần 2,000$/bot):**",
        f"  ▪ Tái đầu tư `25%`: **{c25['net']:+,.2f}$** *(Rút ví `{c25['withdrawn']:,.0f}$` | DD `{c25['mdd']}%`)*",
        f"  ▪ Tái đầu tư `50%`: **{c50['net']:+,.2f}$** *(Rút ví `{c50['withdrawn']:,.0f}$` | DD `{c50['mdd']}%`)*\n",
        "📅 **Hiệu suất từng năm (Trailing):**"
    ]
    for yr, grp in df_t.groupby("yr"):
        lines.append(f"  - `{yr}`: **{grp['pnl'].sum():+.2f}$** ({len(grp)} lệnh)")
    return "\n".join(lines)
