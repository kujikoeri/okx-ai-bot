import os
import asyncio
import sqlite3
import requests
from datetime import datetime, timedelta, timezone
from telegram import Update
from telegram.ext import ContextTypes
from okx_grid_trader import _sign_request, BASE_URL

VN_TZ = timezone(timedelta(hours=7))
DB_FILE = "okx_ai_grid.db"
GROUP_CHAT_ID = -1005707735939
PNL_TOPIC_ID = 565  # Topic: THỐNG KÊ TUẦN-THÁNG-NĂM
START_TRACK_DATE = "2026-12-16 00:00:00"  # Chỉ tính các bot mở mới từ 16/12/2026 trở đi

def init_pnl_table():
    conn = sqlite3.connect(DB_FILE)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS trade_history (
            algo_id TEXT PRIMARY KEY,
            symbol TEXT,
            side TEXT,
            pnl REAL,
            closed_at TEXT
        )
    """)
    conn.execute("DELETE FROM trade_history WHERE closed_at < ?", (START_TRACK_DATE,))
    conn.commit()
    conn.close()

def sync_closed_bots_from_okx() -> list:
    """Kéo lịch sử Bot Lưới thật từ OKX (mở từ 16/12/2026 trở đi) & trả về các bot mới chốt."""
    init_pnl_table()
    api_key = os.getenv("OKX_API_KEY", "").strip()
    if not api_key or os.getenv("OKX_DEMO_MODE", "0").strip() == "1":
        return []

    path = "/api/v5/tradingBot/grid/orders-algo-history?algoOrdType=contract_grid&limit=100"
    try:
        res = requests.get(BASE_URL + path, headers=_sign_request("GET", path), timeout=10).json()
        items = res.get("data") or []
    except Exception:
        return []

    conn = sqlite3.connect(DB_FILE)
    newly_closed = []

    for it in items:
        algo_id = str(it.get("algoId", ""))
        inst_id = it.get("instId", "")
        if not algo_id or not inst_id:
            continue

        c_time_ms = int(it.get("cTime") or 0)
        created_dt = datetime.fromtimestamp(c_time_ms / 1000.0, tz=VN_TZ).strftime("%Y-%m-%d %H:%M:%S")
        if created_dt < START_TRACK_DATE:
            continue

        direction = it.get("direction", "neutral").upper()
        total_pnl = round(float(it.get("totalPnl") or 0.0), 2)
        u_time_ms = int(it.get("uTime") or c_time_ms)
        closed_dt = datetime.fromtimestamp(u_time_ms / 1000.0, tz=VN_TZ).strftime("%Y-%m-%d %H:%M:%S")

        existed = conn.execute("SELECT 1 FROM trade_history WHERE algo_id = ?", (algo_id,)).fetchone()
        conn.execute(
            "INSERT OR REPLACE INTO trade_history (algo_id, symbol, side, pnl, closed_at) VALUES (?, ?, ?, ?, ?)",
            (algo_id, inst_id, direction, total_pnl, closed_dt)
        )
        if not existed:
            newly_closed.append((inst_id.replace("-USDT-SWAP", ""), direction, total_pnl))
    conn.commit()
    conn.close()
    return newly_closed


def build_pnl_report(period: str = "all") -> str:
    """period: 'w' (Tuần), 'm' (Tháng), 'y' (Năm), 'all' (Từ 16/12/2026)"""
    sync_closed_bots_from_okx()
    now = datetime.now(VN_TZ)
    week_start = (now - timedelta(days=now.weekday())).strftime("%Y-%m-%d")
    month_start = now.strftime("%Y-%m-01")
    year_start = now.strftime("%Y-01-01")

    p = (period or "all").lower().strip()
    title_map = {
        "w": f"📅 **THỐNG KÊ LÃI/LỖ TUẦN NÀY (Từ {week_start[5:]})**",
        "m": f"🗓️ **THỐNG KÊ LÃI/LỖ THÁNG {now.strftime('%m/%Y')}**",
        "y": f"🏆 **THỐNG KÊ LÃI/LỖ NĂM {now.strftime('%Y')}**",
        "all": f"📊 **TỔNG HỢP LÃI/LỖ TỪ 16/12/2026 ĐẾN {now.strftime('%d/%m/%Y')}**"
    }
    header = title_map.get(p, title_map["all"])

    conn = sqlite3.connect(DB_FILE)
    rows = conn.execute("SELECT symbol, pnl, closed_at FROM trade_history").fetchall()
    conn.close()

    if not rows:
        return f"{header}\n\n📭 **Chưa có bot mới nào đóng kể từ 16/12/2026 (Tổng: `0.00$`).**"

    stats = {}
    for sym, pnl, closed_at in rows:
        d_str = closed_at[:10]
        clean_sym = sym.replace("-USDT-SWAP", "")
        s = stats.setdefault(clean_sym, {"w": 0.0, "m": 0.0, "y": 0.0, "all": 0.0, "cnt_w": 0, "cnt_m": 0, "cnt_y": 0, "cnt_all": 0})
        s["all"] += pnl; s["cnt_all"] += 1
        if d_str >= year_start:
            s["y"] += pnl; s["cnt_y"] += 1
        if d_str >= month_start:
            s["m"] += pnl; s["cnt_m"] += 1
        if d_str >= week_start:
            s["w"] += pnl; s["cnt_w"] += 1

    lines = [header + "\n"]
    tot_w = tot_m = tot_y = tot_all = 0.0
    sort_key = p if p in ("w", "m", "y") else "all"

    for sym, s in sorted(stats.items(), key=lambda x: x[1][sort_key], reverse=True):
        if p in ("w", "m", "y") and s[f"cnt_{p}"] == 0:
            continue
        tot_w += s["w"]; tot_m += s["m"]; tot_y += s["y"]; tot_all += s["all"]
        val = s[sort_key]
        icon = "🟢" if val >= 0 else "🔴"

        if p == "w":
            lines.append(f"{icon} **{sym}** ({s['cnt_w']} bot): **`{s['w']:+.2f}$`**")
        elif p == "m":
            lines.append(f"{icon} **{sym}** ({s['cnt_m']} bot): **`{s['m']:+.2f}$`**")
        elif p == "y":
            lines.append(f"{icon} **{sym}** ({s['cnt_y']} bot): **`{s['y']:+.2f}$`**")
        else:
            lines.append(f"{icon} **{sym}** ({s['cnt_all']} bot): T `{s['w']:+.2f}$` | M `{s['m']:+.2f}$` | Y `{s['y']:+.2f}$` | Tổng **`{s['all']:+.2f}$`**")

    if len(lines) == 1:
        return f"{header}\n\n📭 **Chưa có lệnh đóng nào trong kỳ này (Tổng: `0.00$`).**"

    lines.append("\n" + "—" * 24)
    if p == "w":
        lines.append(f"💰 **TỔNG TUẦN:** **`{tot_w:+.2f}$`**")
    elif p == "m":
        lines.append(f"💰 **TỔNG THÁNG:** **`{tot_m:+.2f}$`**")
    elif p == "y":
        lines.append(f"💰 **TỔNG NĂM:** **`{tot_y:+.2f}$`**")
    else:
        lines.append(f"💰 **TỔNG CỘNG:** T `{tot_w:+.2f}$` | M `{tot_m:+.2f}$` | Y `{tot_y:+.2f}$` | **Từ 16/12: `{tot_all:+.2f}$`**")
    return "\n".join(lines)


async def pnl_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    from bot_okx import ADMIN_IDS
    user = update.effective_user
    if not user or user.id not in ADMIN_IDS:
        return

    arg = context.args[0].lower() if context.args else "all"
    if arg not in ("w", "m", "y", "all"):
        arg = "all"
    report = await asyncio.to_thread(build_pnl_report, arg)
    await context.bot.send_message(
        chat_id=GROUP_CHAT_ID,
        message_thread_id=PNL_TOPIC_ID,
        text=report,
        parse_mode="Markdown"
    )

REINVEST_RATIO = 0.25  # Mặc định tái đầu tư 25% lãi ròng (giữ 75% an toàn trong ví)
BASE_BOT_CAPITAL = 150.0
MAX_BOT_CAPITAL = 2000.0

def get_dynamic_bot_capital(max_bots: int = 6) -> tuple:
    """Tính vốn động & tự động khóa lãi kép về 0% nếu dính chuỗi 3 lệnh thua liên tiếp."""
    sync_closed_bots_from_okx()
    conn = sqlite3.connect(DB_FILE)
    row = conn.execute("SELECT COALESCE(SUM(pnl), 0.0) FROM trade_history").fetchone()
    last3 = conn.execute("SELECT pnl FROM trade_history ORDER BY closed_at DESC LIMIT 3").fetchall()
    conn.close()

    realized_pnl = round(float(row[0] or 0.0), 2)
    loss_streak_3 = (len(last3) == 3 and all(float(r[0]) < 0 for r in last3))
    effective_ratio = 0.0 if loss_streak_3 else REINVEST_RATIO

    if realized_pnl > 0 and effective_ratio > 0:
        bonus_per_bot = (realized_pnl * effective_ratio) / max(1, max_bots)
        total_cap = min(MAX_BOT_CAPITAL, round(BASE_BOT_CAPITAL + bonus_per_bot, 2))
    else:
        total_cap = BASE_BOT_CAPITAL

    grid_cap = round(total_cap * (2.0 / 3.0), 2)
    return total_cap, grid_cap, realized_pnl, effective_ratio
