import os
import sqlite3
import requests
from datetime import datetime, timedelta, timezone
from telegram import Update
from telegram.ext import ContextTypes
from okx_grid_trader import _sign_request, BASE_URL

VN_TZ = timezone(timedelta(hours=7))
DB_FILE = "grid_bot.db"
GROUP_CHAT_ID = -1005707735939
PNL_TOPIC_ID = 565  # Topic: THỐNG KÊ TUẦN-THÁNG-NĂM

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
    conn.commit()
    conn.close()

def sync_closed_bots_from_okx():
    """Tự động kéo lịch sử Bot Lưới đã dừng từ OKX thật để không bao giờ mất dữ liệu khi Render restart"""
    init_pnl_table()
    api_key = os.getenv("OKX_API_KEY", "").strip()
    if not api_key or os.getenv("OKX_DEMO_MODE", "0").strip() == "1":
        return

    path = "/api/v5/tradingBot/grid/orders-algo-history?algoOrdType=contract_grid&limit=100"
    try:
        res = requests.get(BASE_URL + path, headers=_sign_request("GET", path), timeout=10).json()
        items = res.get("data") or []
    except Exception:
        return

    conn = sqlite3.connect(DB_FILE)
    for it in items:
        algo_id = str(it.get("algoId", ""))
        inst_id = it.get("instId", "")
        if not algo_id or not inst_id:
            continue
        direction = it.get("direction", "neutral").upper()
        total_pnl = round(float(it.get("totalPnl") or 0.0), 2)
        u_time_ms = int(it.get("uTime") or it.get("cTime") or 0)
        closed_dt = datetime.fromtimestamp(u_time_ms / 1000.0, tz=VN_TZ).strftime("%Y-%m-%d %H:%M:%S")

        conn.execute(
            "INSERT OR REPLACE INTO trade_history (algo_id, symbol, side, pnl, closed_at) VALUES (?, ?, ?, ?, ?)",
            (algo_id, inst_id, direction, total_pnl, closed_dt)
        )
    conn.commit()
    conn.close()

def record_closed_trade(algo_id: str, symbol: str, side: str, pnl_usd: float):
    init_pnl_table()
    now_str = datetime.now(VN_TZ).strftime("%Y-%m-%d %H:%M:%S")
    conn = sqlite3.connect(DB_FILE)
    conn.execute(
        "INSERT OR REPLACE INTO trade_history (algo_id, symbol, side, pnl, closed_at) VALUES (?, ?, ?, ?, ?)",
        (str(algo_id), symbol, side.upper(), round(float(pnl_usd), 2), now_str)
    )
    conn.commit()
    conn.close()

def build_pnl_report() -> str:
    sync_closed_bots_from_okx()
    now = datetime.now(VN_TZ)
    week_start = (now - timedelta(days=now.weekday())).strftime("%Y-%m-%d")
    month_start = now.strftime("%Y-%m-01")
    year_start = now.strftime("%Y-01-01")

    conn = sqlite3.connect(DB_FILE)
    rows = conn.execute("SELECT symbol, pnl, closed_at FROM trade_history").fetchall()
    conn.close()

    if not rows:
        return "📭 **Chưa có Bot Lưới nào đóng trên OKX để thống kê Lãi/Lỗ.**"

    stats = {}
    for sym, pnl, closed_at in rows:
        d_str = closed_at[:10]
        clean_sym = sym.replace("-USDT-SWAP", "")
        s = stats.setdefault(clean_sym, {"w": 0.0, "m": 0.0, "y": 0.0, "cnt": 0})
        if d_str >= year_start:
            s["y"] += pnl
            s["cnt"] += 1
        if d_str >= month_start:
            s["m"] += pnl
        if d_str >= week_start:
            s["w"] += pnl

    lines = [f"📊 **THỐNG KÊ LÃI/LỖ THỰC TẾ THEO MÃ ({now.strftime('%d/%m/%Y')})**\n"]
    tot_w = tot_m = tot_y = 0.0
    for sym, s in sorted(stats.items(), key=lambda x: x[1]["y"], reverse=True):
        tot_w += s["w"]; tot_m += s["m"]; tot_y += s["y"]
        icon = "🟢" if s["y"] >= 0 else "🔴"
        lines.append(
            f"{icon} **{sym}** ({s['cnt']} bot): "
            f"Tuần `{s['w']:+.2f}$` | Tháng `{s['m']:+.2f}$` | Năm **`{s['y']:+.2f}$`**"
        )

    lines.append("\n" + "—" * 24)
    lines.append(f"💰 **TỔNG CỘNG:** Tuần `{tot_w:+.2f}$` | Tháng `{tot_m:+.2f}$` | Năm **`{tot_y:+.2f}$`**")
    return "\n".join(lines)

async def send_scheduled_pnl_report(context: ContextTypes.DEFAULT_TYPE = None):
    """Tự động gửi báo cáo vào Topic 565 (hoặc gọi từ APScheduler)"""
    report = build_pnl_report()
    if context and getattr(context, "bot", None):
        await context.bot.send_message(
            chat_id=GROUP_CHAT_ID, message_thread_id=PNL_TOPIC_ID, text=report, parse_mode="Markdown"
        )
    return report

async def pnl_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    report = build_pnl_report()
    await context.bot.send_message(
        chat_id=GROUP_CHAT_ID,
        message_thread_id=PNL_TOPIC_ID,
        text=report,
        parse_mode="Markdown"
    )
