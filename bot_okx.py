

import os
import re
import json
import base64
import sqlite3
import asyncio
import urllib.request
from datetime import datetime
from zoneinfo import ZoneInfo
from threading import Thread
from http.server import HTTPServer, BaseHTTPRequestHandler
from telegram import InlineKeyboardButton, InlineKeyboardMarkup, Update
from telegram.ext import Application, CallbackQueryHandler, CommandHandler, ContextTypes
from apscheduler.schedulers.asyncio import AsyncIOScheduler
from okx_favorites import get_okx_favorites, add_favorites, remove_favorites
try:
    from backtest_engine import run_telegram_backtest
except ImportError:      # repo không có file này thì chỉ tắt lệnh /backtest, bot vẫn chạy
    def run_telegram_backtest(sym, cap_info):
        return "Chưa có file backtest_engine.py nên lệnh /backtest tạm tắt."
from pnl_tracker import init_pnl_table, pnl_command, build_pnl_report, sync_closed_bots_from_okx, get_dynamic_bot_capital, PNL_TOPIC_ID
from okx_grid_trader import start_okx_futures_grid, stop_okx_futures_grid, parse_lev_and_cap, get_okx_running_bots_pnl, amend_okx_grid_sl, trail_okx_grid
from indicators import fetch_okx_data, calculate_indicators, evaluate_grid_signal, get_asset_profile

TELEGRAM_TOKEN = os.environ.get("TELEGRAM_TOKEN", "")
CHAT_ID = os.environ.get("CHAT_ID", "")
THREAD_SIGNAL = int(os.environ.get("THREAD_SIGNAL", 0)) or None
THREAD_REPORT = int(os.environ.get("THREAD_REPORT", 0)) or None
THREAD_ALERT = int(os.environ.get("THREAD_ALERT", 0)) or None

DB_FILE = "okx_ai_grid.db"
TRAIL_COUNT = {}      # số lần đã dời khung của từng bot
MAX_TRAILS = 12
TIMEFRAME = "1Dutc"
VN_TZ = ZoneInfo("Asia/Ho_Chi_Minh")

TRAILING_ASSETS = {"BTC", "ETH", "SOL", "DOGE", "UNI", "AAVE"}
ADMIN_IDS = {575685140}

def is_authorized(update: Update) -> bool:
    user = update.effective_user
    return bool(user and user.id in ADMIN_IDS)

MAX_ACTIVE_BOTS = 7
MANUAL_ONLY_SYMBOLS = {"BTC-USDT-SWAP", "ETH-USDT-SWAP", "SOL-USDT-SWAP"}   # chỉ báo tín hiệu

GROUP_LIMITS = {
    "CRYPTO_CORE": (5, {"BTC", "ETH", "SOL", "XRP", "BNB", "AVAX", "DOT", "NEAR"}),
    "DEFI_MEME":   (2, {"UNI", "AAVE", "DOGE", "SEI", "SUI"}),
}

GROUP_NAMES = {
    "CRYPTO_CORE": "Crypto Nền tảng & Layer-1",
    "DEFI_MEME":   "DeFi & Meme Biến động cao",
}

def _check_group_quota(new_sym: str, running_syms: set) -> tuple:
    base = new_sym.split("-")[0].upper()
    for g_key, (limit, members) in GROUP_LIMITS.items():
        if base in members:
            cur_cnt = sum(1 for s in running_syms if s.split("-")[0].upper() in members)
            if cur_cnt >= limit:
                return False, f"Nhóm **{GROUP_NAMES[g_key]}** đã đạt trần `{cur_cnt}/{limit}` bot"
    return True, ""

SECTOR_MAP = {
    "BTC":  ("₿ Crypto Chủ lực", "150$ | Đòn bẩy 3.0x | 🚀 Trailing"),
    "ETH":  ("💎 Crypto Chủ lực", "150$ | Đòn bẩy 3.0x | 🚀 Trailing"),
    "SOL":  ("⚡ Crypto Biên độ cao", "150$ | Đòn bẩy 3.0x | 🚀 Trailing"),
    "DOGE": ("🐕 Crypto Biên độ cao", "150$ | Đòn bẩy 3.0x | 🚀 Trailing"),
    "UNI":  ("🦄 DeFi Đầu ngành", "150$ | Đòn bẩy 3.0x | 🚀 Trailing"),
    "AAVE": ("👻 DeFi Lending", "150$ | Đòn bẩy 3.0x | 🚀 Trailing"),
    "AVAX": ("🔺 Crypto Layer-1", "150$ | Đòn bẩy 3.0x | 🛡️ Chốt biên"),
    "BNB":  ("🟡 Crypto Hệ sinh thái", "150$ | Đòn bẩy 3.0x | 🛡️ Chốt biên"),
    "DOT":  ("🟣 Crypto Đa chuỗi", "150$ | Đòn bẩy 3.0x | 🛡️ Chốt biên"),
    "SUI":  ("💧 Crypto Thế hệ mới", "150$ | Đòn bẩy 3.0x | 🛡️ Chốt biên"),
    "NEAR": ("🌐 Crypto AI/Layer-1", "150$ | Đòn bẩy 3.0x | 🛡️ Chốt biên"),
    "SEI":  ("🌊 Crypto Tốc độ cao", "150$ | Đòn bẩy 3.0x | 🛡️ Chốt biên"),
    "XRP":  ("🌊 Crypto Thanh khoản lớn", "150$ | Đòn bẩy 3.0x | 🛡️ Chốt biên"),
}

def _fmt_px(x: float) -> float:
    return round(float(x), 8)

def get_live_price(inst_id: str, fallback_px: float = 0.0) -> float:
    headers = {
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36",
        "Accept": "application/json",
    }
    try:
        url = f"https://www.okx.com/api/v5/market/ticker?instId={inst_id}"
        req = urllib.request.Request(url, headers=headers)
        with urllib.request.urlopen(req, timeout=5) as resp:
            res = json.loads(resp.read().decode("utf-8"))
        data = res.get("data") or []
        if data and data[0].get("last"):
            return float(data[0]["last"])
    except Exception as e:
        print(f"Lỗi get_live_price {inst_id}: {e}", flush=True)
    return fallback_px


def get_sector_info(symbol: str) -> tuple:
    base = symbol.replace("-USDT-SWAP", "").upper()
    return SECTOR_MAP.get(base, ("🌐 Tài sản khác", "150$ | Đòn bẩy 3.0x"))

def get_tp_sl_text(mode: str, close: float, atr: float, min_px: float, max_px: float, use_trail: bool = False) -> str:
    dec = 2 if close >= 100 else (4 if close >= 1 else (6 if close >= 0.01 else 9))
    if mode == "Long Grid":
        tp_s = "Dời biên tự động (Trailing)" if use_trail else f"`{round(max_px, dec)}`"
        return f"TP (Chốt lời): {tp_s} | SL (2.2x ATR): `{round(close - 2.2 * atr, dec)}`"
    elif mode == "Short Grid":
        tp_s = "Dời biên tự động (Trailing)" if use_trail else f"`{round(min_px, dec)}`"
        return f"TP (Chốt lời): {tp_s} | SL (2.2x ATR): `{round(close + 2.2 * atr, dec)}`"
    return f"TP lời biên độ | SL Dưới `{round(min_px * 0.985, dec)}` / Trên `{round(max_px * 1.015, dec)}`"

tg_app = Application.builder().token(TELEGRAM_TOKEN).build()
scheduler = AsyncIOScheduler(timezone="Asia/Ho_Chi_Minh")
AUTO_TRADE_ENABLED = False

async def send_to_topic(text: str, topic_id=None, reply_markup=None):
    tid = None if topic_id in (None, 0, 1) else int(topic_id)
    try:
        return await tg_app.bot.send_message(chat_id=CHAT_ID, text=text, parse_mode="Markdown", message_thread_id=tid, reply_markup=reply_markup)
    except Exception as e:
        return await tg_app.bot.send_message(chat_id=CHAT_ID, text=f"⚠️ *(Lỗi Topic `{tid}`: {e})*\n\n" + text, parse_mode="Markdown", reply_markup=reply_markup)

async def sync_to_pinned_message():
    try:
        conn = sqlite3.connect(DB_FILE)
        bots = conn.execute("SELECT id, symbol, mode, min_px, max_px, grids, created_at, entry_px, algo_id FROM active_grids WHERE status = 'RUNNING'").fetchall()
        sl_rows = conn.execute("SELECT algo_id, best_sl FROM bot_sl_state").fetchall()
        g_row = conn.execute("SELECT peak_equity, dd_guard_active FROM equity_guard_state WHERE id = 1").fetchone()
        conn.close()

        sl_map = {str(r[0]): float(r[1]) for r in sl_rows if r[0]}
        lines = ["📌 <b>BẢNG THEO DÕI BOT LƯỚI OKX (V3 + TSI)</b>\n"]
        raw_data = []
        if not bots:
            lines.append("📭 <i>Hiện chưa có bot nào đang mở.</i>")
        else:
            for gid, sym, mode, min_px, max_px, grids, created_at, entry_px, algo_id in bots:
                sec, _ = get_sector_info(sym)
                short_sym = sym.replace("-USDT-SWAP", "")
                entry_str = f" | Giá vào: <code>{entry_px}</code>" if entry_px else ""
                aid_str = f" | OKX: <code>{algo_id}</code>" if algo_id else ""
                lines.append(f"🔹 <b>#{gid} • {short_sym}</b> ({sec})\n   └ {mode} | Biên: <code>{min_px}</code> ➔ <code>{max_px}</code> ({grids} lưới){entry_str}{aid_str}")
                raw_data.append({"id": gid, "s": sym, "m": mode, "mn": min_px, "mx": max_px, "g": grids, "t": created_at, "e": entry_px, "aid": algo_id or "", "bsl": sl_map.get(str(algo_id or "")), "tc": TRAIL_COUNT.get(str(algo_id or ""), 0)})

        import pnl_tracker
        payload_sync = {
            "bots": raw_data, "auto": AUTO_TRADE_ENABLED, "reinv": pnl_tracker.REINVEST_RATIO,
            "peak": float(g_row[0]) if g_row else pnl_tracker.INITIAL_PORTFOLIO_CAPITAL,
            "ddg": int(g_row[1]) if g_row else 0,
        }
        encoded = base64.urlsafe_b64encode(json.dumps(payload_sync, ensure_ascii=False).encode("utf-8")).decode("ascii")
        lines.append(f"\n⚙️ Auto-Trade: <b>{'🟢 BẬT' if AUTO_TRADE_ENABLED else '🔴 TẮT'}</b> | Lãi kép: <b>{int(pnl_tracker.REINVEST_RATIO * 100)}%</b>\n<code>SYNC:{encoded}</code>")
        full_text = "\n".join(lines)

        chat = await tg_app.bot.get_chat(CHAT_ID)
        pinned = chat.pinned_message
        if pinned and pinned.from_user and pinned.from_user.is_bot and pinned.text and "BẢNG THEO DÕI BOT LƯỚI OKX" in pinned.text:
            await tg_app.bot.edit_message_text(chat_id=CHAT_ID, message_id=pinned.message_id, text=full_text, parse_mode="HTML")
        else:
            sent = await tg_app.bot.send_message(chat_id=CHAT_ID, text=full_text, parse_mode="HTML")
            await tg_app.bot.pin_chat_message(chat_id=CHAT_ID, message_id=sent.message_id, disable_notification=True)
    except Exception as e:
        print(f"Lỗi đồng bộ tin nhắn ghim: {e}", flush=True)

async def restore_from_pinned_message():
    try:
        chat = await tg_app.bot.get_chat(CHAT_ID)
        pinned = chat.pinned_message
        if pinned and pinned.text and "SYNC:" in pinned.text:
            global AUTO_TRADE_ENABLED
            import pnl_tracker
            pnl_tracker.init_pnl_table()
            encoded = pinned.text.split("SYNC:", 1)[1].strip().splitlines()[0].strip()
            decoded = json.loads(base64.urlsafe_b64decode(encoded.encode("ascii")).decode("utf-8"))
            conn = sqlite3.connect(DB_FILE)
            if isinstance(decoded, dict):
                items = decoded.get("bots") or []
                AUTO_TRADE_ENABLED = bool(decoded.get("auto", False))
                pnl_tracker.REINVEST_RATIO = float(decoded.get("reinv", 0.70))
                if "peak" in decoded:
                    conn.execute("INSERT OR REPLACE INTO equity_guard_state (id, peak_equity, dd_guard_active) VALUES (1, ?, ?)",
                                 (float(decoded["peak"]), int(decoded.get("ddg", 0))))
            else:
                items = decoded
            if items:
                conn.execute("DELETE FROM active_grids")
                for it in items:
                    conn.execute("INSERT INTO active_grids (id, symbol, mode, min_px, max_px, grids, created_at, entry_px, status, algo_id) VALUES (?,?,?,?,?,?,?,?,'RUNNING',?)",
                                 (it["id"], it["s"], it["m"], it["mn"], it["mx"], it["g"], it["t"], it.get("e", 0.0), it.get("aid", "")))
                    if it.get("aid") and it.get("tc"):
                        TRAIL_COUNT[str(it["aid"])] = int(it["tc"])
                    if it.get("aid") and it.get("bsl") is not None:
                        conn.execute("INSERT OR REPLACE INTO bot_sl_state (algo_id, best_sl) VALUES (?, ?)", (str(it["aid"]), float(it["bsl"])))
            conn.commit(); conn.close()
    except Exception as e:
        print(f"Lỗi khôi phục từ tin nhắn ghim: {e}", flush=True)

class HealthHandler(BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200); self.end_headers(); self.wfile.write(b"OKX MTF Grid Bot is running 24/7!")
    def do_HEAD(self):
        self.send_response(200); self.end_headers()
    def log_message(self, format, *args):
        pass

def keep_alive():
    port = int(os.environ.get("PORT", 10000))
    Thread(target=HTTPServer(("0.0.0.0", port), HealthHandler).serve_forever, daemon=True).start()

def init_db():
    conn = sqlite3.connect(DB_FILE)
    conn.execute("""CREATE TABLE IF NOT EXISTS active_grids (
                    id INTEGER PRIMARY KEY AUTOINCREMENT, symbol TEXT, mode TEXT,
                    min_px REAL, max_px REAL, grids INTEGER, created_at TEXT, entry_px REAL, status TEXT, algo_id TEXT DEFAULT '')""")
    try: conn.execute("ALTER TABLE active_grids ADD COLUMN algo_id TEXT DEFAULT ''")
    except Exception: pass
    conn.execute("CREATE TABLE IF NOT EXISTS bot_sl_state (algo_id TEXT PRIMARY KEY, best_sl REAL)")
    conn.commit(); conn.close()

init_db()
init_pnl_table()

async def start_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    first_arg = next(iter(context.args or []), "")
    if first_arg.startswith("bot_"):
        try:
            gid = int(first_arg.replace("bot_", ""))
            conn = sqlite3.connect(DB_FILE)
            row = conn.execute("SELECT id, symbol, mode, min_px, max_px, grids, created_at, entry_px, status FROM active_grids WHERE id = ?", (gid,)).fetchone()
            conn.close()
            if not row:
                return await update.message.reply_text(f"⚠️ Không tìm thấy thông tin Bot #{gid}.")
            gid, sym, mode, min_px, max_px, grids, created_at, entry_px, status = row
            data = calculate_indicators(await asyncio.to_thread(fetch_okx_data, sym, TIMEFRAME))
            pos_pct = round((data["close"] - min_px) / (max_px - min_px) * 100, 1)
            entry_info = f" | Giá vào: `{entry_px}`" if entry_px else ""
            info = (f"🔹 **CHI TIẾT BOT #{gid} — `{sym}`** ({get_sector_info(sym)[0]})\n• Trạng thái: **{status}** | {mode} ({grids} lưới){entry_info}\n"
                    f"• Biên độ: `{min_px}` ➔ `{max_px}` (Giá: `{data['close']}` | Vị trí: **{pos_pct}%**)\n"
                    f"• EMA12/25: `{data['ema12']}`/`{data['ema25']}` | TSI: `{data['tsi']}`/`{data['tsi_sig']}` | ADX: `{data['adx']}`")
            kb = [[InlineKeyboardButton(f"🛑 Đánh dấu đã đóng Bot #{gid}", callback_data=f"C|{gid}")]] if status == "RUNNING" else []
            return await update.message.reply_text(info, parse_mode="Markdown", reply_markup=InlineKeyboardMarkup(kb) if kb else None)
        except Exception as e:
            return await update.message.reply_text(f"⚠️ Lỗi tải chi tiết Bot: {e}")
    await help_command(update, context)

async def help_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_authorized(update): return
    txt = (
        "📖 **TRỢ LÝ BOT LƯỚI ĐA KHUNG**\n\n"
        "• `/scan` — Quét tìm kèo mới & Top 5 Đa khung ➔ *Topic Tín hiệu*.\n"
        "• `/report` — Kiểm tra sức khỏe & lãi/lỗ bot đang chạy ➔ *Topic Báo cáo*.\n"
        "• `/grid <MÃ>` — Phân tích `1W - 3D - 1D` & mở bot 1 chạm ➔ *Topic Tín hiệu*.\n"
        "• `/backtest <MÃ>` — Kiểm chứng lịch sử 2021–2026 trên OKX ➔ *Topic Tín hiệu*.\n"
        "• `/pnl` (`w` | `m` | `y`) — Thống kê lãi/lỗ Tuần/Tháng/Năm ➔ *Topic Thống kê*.\n"
        "• `/capital [0|25|50|70]` — Xem/đổi vốn lãi kép tự động ➔ *Topic Báo cáo*.\n"
        "• `/autotrade [on|off]` — Bật/tắt tự động vào lệnh ➔ *Topic Báo cáo*.\n"
        "• `/add <MÃ1> <MÃ2>...` | `/remove <MÃ1>...` | `/list` — Quản lý danh sách mã."
    )
    await update.message.reply_text(txt, parse_mode="Markdown")

async def id_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    cid = update.effective_chat.id
    tid = getattr(update.effective_message, "message_thread_id", None)
    await update.message.reply_text(f"📌 CHAT_ID: `{cid}`\n🧵 THREAD_ID: `{tid}`", parse_mode="Markdown")

async def scan_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_authorized(update): return
    try: await update.message.delete()
    except Exception: pass
    await send_to_topic("⚡ Đang quét Đa khung toàn bộ danh sách (chế độ xem & mở tay)...", topic_id=THREAD_SIGNAL)
    asyncio.create_task(scan_market_job(manual_chat_id=CHAT_ID, manual_thread_id=THREAD_SIGNAL))
async def grid_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_authorized(update): return
    first_arg = next(iter(context.args or []), "")
    if not first_arg:
        return await update.message.reply_text("⚠️ Nhập tên mã. Ví dụ: `/grid BTC`", parse_mode="Markdown")
    try: await update.message.delete()
    except Exception: pass

    raw_sym = first_arg.upper().strip()
    sym = raw_sym if raw_sym.endswith("-USDT-SWAP") else f"{raw_sym}-USDT-SWAP"
    sector_name, cap_advice = get_sector_info(sym)
    use_trail = sym.split("-")[0].upper() in TRAILING_ASSETS

    wait_msg = await send_to_topic(f"⏳ Đang phân tích Đa khung cho `{sym}`...", topic_id=THREAD_SIGNAL)
    try:
        raw_1d, raw_3d, raw_1w = await asyncio.gather(
            asyncio.to_thread(fetch_okx_data, sym, "1Dutc", 120),
            asyncio.to_thread(fetch_okx_data, sym, "3Dutc", 100),
            asyncio.to_thread(fetch_okx_data, sym, "1Wutc", 100),
        )
        data = calculate_indicators(raw_1d, raw_3d, raw_1w)
        data["close"] = await asyncio.to_thread(get_live_price, sym, data["close"])
        score, mode, min_px, max_px, grids, reasons = evaluate_grid_signal(data)
        step_pct = round(((max_px - min_px) / data["close"] * 100) / grids, 2)
        r_txt = "\n".join([f"  - {r}" for r in reasons])
        tp_sl = get_tp_sl_text(mode, data["close"], data["atr"], min_px, max_px, use_trail)

        msg = (f"🎯 **PHÂN TÍCH ĐA KHUNG**\n• Cặp: `{sym}` | Điểm: **{score}/100** ({sector_name})\n"
               f"• Chế độ: **{mode}** | Giá: `{data['close']}`\n• Biên độ: `{min_px}` ➔ `{max_px}` ({grids} lưới | bước `{step_pct}%`)\n"
               f"• 1D EMA12/25: `{data['ema12']}`/`{data['ema25']}` | TSI: `{data['tsi']}`/`{data['tsi_sig']}` | ADX: `{data['adx']}`\n"
               f"• Gợi ý TP/SL: {tp_sl}\n• Vốn gợi ý: `{cap_advice}`\n\nPhân tích:\n{r_txt}")
        cb = f"O|{sym.replace('-USDT-SWAP', '')}|{next(iter(mode), 'T')}|{min_px}|{max_px}|{grids}|{data['close']}"
        await wait_msg.edit_text(text=msg, parse_mode="Markdown", reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("✅ Đã mở bot này trên OKX (Lưu theo dõi)", callback_data=cb)]]))
    except Exception as e:
        await wait_msg.edit_text(text=f"❌ Lỗi dữ liệu `{sym}`: {e}", parse_mode="Markdown")

async def backtest_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_authorized(update): return
    first_arg = next(iter(context.args or []), "")
    if not first_arg:
        return await update.message.reply_text("⚠️ Nhập tên mã cần kiểm tra. Ví dụ: `/backtest BTC`", parse_mode="Markdown")
    try: await update.message.delete()
    except Exception: pass

    sym = first_arg.upper().strip()
    _, cap_info = get_sector_info(sym.replace("-USDT-SWAP", ""))
    wait_msg = await send_to_topic(f"⏳ Đang tải nến lịch sử OKX (2021–2026) và chạy backtest cho **{sym}**...", topic_id=THREAD_SIGNAL)
    try:
        report = await asyncio.to_thread(run_telegram_backtest, sym, cap_info)
        await wait_msg.edit_text(text=report, parse_mode="Markdown")
    except Exception as e:
        await wait_msg.edit_text(text=f"❌ Lỗi chạy backtest `{sym}`: {e}", parse_mode="Markdown")

async def add_symbol_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_authorized(update): return
    if not context.args:
        return await update.message.reply_text("⚠️ Cú pháp: `/add BTC SOL`", parse_mode="Markdown")
    added, existed = add_favorites(context.args)
    lines = []
    if added: lines.append(f"✅ **Đã thêm:** {', '.join(f'`{s}` ({get_sector_info(s)[0]})' for s in added)}")
    if existed: lines.append(f"ℹ️ **Đã có sẵn:** {', '.join(f'`{s}`' for s in existed)}")
    await update.message.reply_text("\n".join(lines), parse_mode="Markdown")

async def remove_symbol_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_authorized(update): return
    if not context.args:
        return await update.message.reply_text("⚠️ Cú pháp: `/remove PEPE MSTR COIN`", parse_mode="Markdown")
    removed, not_found = remove_favorites(context.args)
    lines = []
    if removed: lines.append(f"🗑️ **Đã xóa khỏi danh sách:** {', '.join(f'`{s}`' for s in removed)}")
    if not_found: lines.append(f"⚠️ **Không tìm thấy:** {', '.join(f'`{s}`' for s in not_found)}")
    await update.message.reply_text("\n".join(lines), parse_mode="Markdown")

async def list_symbols_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_authorized(update): return
    symbols = get_okx_favorites()
    lines = [f"• `{s}` — {get_sector_info(s)[0]}" for s in symbols]
    await update.message.reply_text(f"📋 **DANH SÁCH {len(symbols)} MÃ ĐANG QUÉT:**\n\n" + "\n".join(lines), parse_mode="Markdown")

def get_running_symbols() -> set:
    conn = sqlite3.connect(DB_FILE)
    rows = conn.execute("SELECT symbol FROM active_grids WHERE status = 'RUNNING'").fetchall()
    conn.close()
    return {r[0] for r in rows}

async def analyze_one_symbol(sym: str, sem: asyncio.Semaphore):
    async with sem:
        try:
            sector_name, cap_advice = get_sector_info(sym)
            raw_1d, raw_3d, raw_1w = await asyncio.gather(
                asyncio.to_thread(fetch_okx_data, sym, "1Dutc", 120),
                asyncio.to_thread(fetch_okx_data, sym, "3Dutc", 100),
                asyncio.to_thread(fetch_okx_data, sym, "1Wutc", 100),
            )
            data = calculate_indicators(raw_1d, raw_3d, raw_1w)
            data["close"] = await asyncio.to_thread(get_live_price, sym, data["close"])
            score, mode, min_px, max_px, grids, reasons = evaluate_grid_signal(data)
            step_pct = round(((max_px - min_px) / data["close"] * 100) / grids, 2)
            return {"ok": True, "score": score, "sym": sym, "sector": sector_name, "cap_advice": cap_advice,
                    "mode": mode, "close": data["close"], "atr": data["atr"], "min_px": min_px, "max_px": max_px,
                    "grids": grids, "step_pct": step_pct, "reasons": reasons, "data": data}
        except Exception as e:
            print(f"Lỗi {sym}: {e}", flush=True)
            return {"ok": False}

async def _auto_open_grid_bot(full_sym: str, full_mode: str, min_px: float, max_px: float, grids: int, entry_px: float) -> tuple:
    running_now = await asyncio.to_thread(get_running_symbols)
    if full_sym in running_now:
        return False, "Đã có bot đang chạy"
    dyn_total, sz_usdt, _, _, allowed_bots, dd_guard = await asyncio.to_thread(get_dynamic_bot_capital, MAX_ACTIVE_BOTS)
    if len(running_now) >= allowed_bots:
        return False, f"Đạt trần {len(running_now)}/{allowed_bots} bot" + (" (Cầu chì DD 15%)" if dd_guard else "")
    ok_grp, grp_msg = _check_group_quota(full_sym, running_now)
    if not ok_grp:
        return False, grp_msg.replace("**", "")

    _, cap_info = get_sector_info(full_sym)
    _, lev = parse_lev_and_cap(cap_info)
    use_trail = full_sym.split("-")[0].upper() in TRAILING_ASSETS

    tp_px, sl_px = 0.0, 0.0
    try:
        raw_1d = await asyncio.to_thread(fetch_okx_data, full_sym, "1Dutc", 120)
        ind = calculate_indicators(raw_1d)
        cur_px = await asyncio.to_thread(get_live_price, full_sym, ind["close"])
        atr_val = ind["atr"]
        if full_mode == "Long Grid":
            tp_px = 0.0 if use_trail else float(max_px)
            sl_px = cur_px - 2.2 * atr_val
        elif full_mode == "Short Grid":
            tp_px = 0.0 if use_trail else float(min_px)
            sl_px = cur_px + 2.2 * atr_val
    except Exception:
        pass

    ok, algo_res = await asyncio.to_thread(
        start_okx_futures_grid, full_sym, full_mode, float(min_px), float(max_px), int(grids), dyn_total, lev, tp_px, sl_px, use_trail
    )
    if not ok:
        return False, f"OKX từ chối: {algo_res}"

    conn = sqlite3.connect(DB_FILE); c = conn.cursor()
    c.execute(
        "INSERT INTO active_grids (symbol, mode, min_px, max_px, grids, created_at, entry_px, status, algo_id) VALUES (?,?,?,?,?,?,?,'RUNNING',?)",
        (full_sym, full_mode, float(min_px), float(max_px), int(grids), datetime.now().strftime("%Y-%m-%d %H:%M"), entry_px, algo_res)
    )
    gid = c.lastrowid; conn.commit(); conn.close()
    await sync_to_pinned_message()
    return True, f"ID `#{gid}` | algoId: `{algo_res}` | Tổng nạp: `{dyn_total}$` (Lưới `{sz_usdt}$` `{lev}x`)"

SENT_SIGNALS_DATE = {}

async def scan_market_job(manual_chat_id=None, manual_thread_id=None):
    is_manual_scan = bool(manual_chat_id)
    print(f"[{datetime.now().strftime('%H:%M:%S')}] Đang quét Đa khung từ OKX (Thủ công={is_manual_scan})...", flush=True)
    try:
        symbols = get_okx_favorites()
        running_syms = get_running_symbols()
        sem = asyncio.Semaphore(4)
        results = await asyncio.gather(*[analyze_one_symbol(sym, sem) for sym in symbols])

        valid_res = [r for r in results if r.get("ok")]
        valid_res.sort(key=lambda r: (get_asset_profile(r["sym"])["tier"], -r["score"]))

        ranking = []
        tier_labels = {1: "🥇 Cấp 1 (Chủ lực)", 2: "🥈 Cấp 2 (Bổ trợ)", 3: "🥉 Cấp 3 (Dự phòng)"}

        for res in valid_res:
            score, sym, mode, d = res["score"], res["sym"], res["mode"], res["data"]
            prof = get_asset_profile(sym)
            t_label = tier_labels[prof["tier"]]
            use_trail = sym.split("-")[0].upper() in TRAILING_ASSETS
            ranking.append((prof["tier"], -score, score, sym, res["sector"], mode, res["close"], res["min_px"], res["max_px"], res["grids"], t_label))

            if score >= 85 and sym not in running_syms:
                today_str = datetime.now(VN_TZ).strftime("%Y-%m-%d")
                if not is_manual_scan and SENT_SIGNALS_DATE.get(sym) == today_str:
                    continue
                if not is_manual_scan:
                    SENT_SIGNALS_DATE[sym] = today_str
                r_txt = "\n".join([f"  - {r}" for r in res["reasons"]])
                tp_sl = get_tp_sl_text(mode, res["close"], res["atr"], res["min_px"], res["max_px"], use_trail)
                msg = (f"🟢 **TÍN HIỆU MỞ BOT ĐA KHUNG**\n• Cặp: `{sym}` | Điểm: **{score}/100** ({res['sector']})\n"
                       f"• Phân hạng: **{t_label}** | ⚙️ Chuẩn: **{prof['mode']}**\n"
                       f"• Chế độ: **{mode}** | Giá: `{res['close']}`\n• Biên độ: `{res['min_px']}` ➔ `{res['max_px']}` ({res['grids']} lưới)\n"
                       f"• 1D EMA12/25: `{d['ema12']}`/`{d['ema25']}` | TSI: `{d['tsi']}`/`{d['tsi_sig']}` | ADX: `{d['adx']}`\n"
                       f"• Gợi ý TP/SL: {tp_sl}\n• Vốn gợi ý: `{res['cap_advice']}`\n\nPhân tích:\n{r_txt}")
                cb = f"O|{sym.replace('-USDT-SWAP', '')}|{next(iter(mode), 'T')}|{res['min_px']}|{res['max_px']}|{res['grids']}|{res['close']}"
                if AUTO_TRADE_ENABLED and not is_manual_scan:
                    if sym in MANUAL_ONLY_SYMBOLS:
                        await send_to_topic(msg + "\n\n🔒 **Mã quản lý thủ công** — Không tự vào lệnh", topic_id=THREAD_SIGNAL, reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("🤖 Mở thủ công bot này", callback_data=cb)]]))
                        continue
                    ok_auto, auto_note = await _auto_open_grid_bot(sym, mode, res["min_px"], res["max_px"], res["grids"], res["close"])
                    if ok_auto:
                        running_syms.add(sym)
                        gid_str = auto_note.split("`")[1].replace("#", "")
                        kb_auto = InlineKeyboardMarkup([[InlineKeyboardButton(f"🛑 Đóng Bot #{gid_str} trên OKX", callback_data=f"C|{gid_str}")]])
                        await send_to_topic(msg + f"\n\n🤖 **TỰ ĐỘNG VÀO LỆNH OKX THÀNH CÔNG:**\n• {auto_note}", topic_id=THREAD_SIGNAL, reply_markup=kb_auto)
                    else:
                        await send_to_topic(msg + f"\n\n⚠️ *Bỏ qua tự động vào lệnh ({auto_note})*", topic_id=THREAD_SIGNAL, reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("✅ Mở thủ công bot này", callback_data=cb)]]))
                else:
                    tag_manual = "\n\n👀 *Chế độ quét xem tay (`/scan`) — Bấm nút dưới nếu muốn mở bot*" if (AUTO_TRADE_ENABLED and is_manual_scan) else ""
                    await send_to_topic(msg + tag_manual, topic_id=THREAD_SIGNAL, reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("✅ Mở bot này trên OKX (1 chạm)", callback_data=cb)]]))

        if manual_chat_id:
            if not ranking:
                return await tg_app.bot.send_message(chat_id=manual_chat_id, message_thread_id=manual_thread_id, text="⚠️ Không tải được dữ liệu từ OKX (Kiểm tra lại danh sách /list).")
            ranking.sort()
            top_lines = ["🏆 **TOP 5 ƯU TIÊN ĐA KHUNG (CẤP 1 ➔ 2):**\n"]
            for _, _, sc, sy, sec, md, px, mn, mx, gr, t_lbl in ranking[:5]:
                icon = "🟢" if sc >= 85 else "🟡"
                run_tag = " 📌*(Đang chạy)*" if sy in running_syms else ""
                top_lines.append(f"{icon} `{sy}` — {t_lbl}: **{sc}/100** ({md}){run_tag}\n   └ Giá: `{px}` | Biên: `{mn}` - `{mx}` ({gr} lưới)")
            await tg_app.bot.send_message(chat_id=manual_chat_id, message_thread_id=manual_thread_id, text="\n".join(top_lines), parse_mode="Markdown")
    except Exception as e:
        print(f"❌ Lỗi scan_market_job: {e}", flush=True)
        if manual_chat_id:
            await tg_app.bot.send_message(chat_id=manual_chat_id, message_thread_id=manual_thread_id, text=f"❌ Lỗi khi quét thị trường: `{e}`", parse_mode="Markdown")

async def button_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_authorized(update):
        return await update.callback_query.answer("⛔ Bạn không có quyền điều khiển bot này!", show_alert=True)
    query = update.callback_query
    await query.answer()
    data_str = query.data or ""
    conn = sqlite3.connect(DB_FILE); c = conn.cursor()
    try:
        if data_str.startswith("O|"):
            parts = data_str.split("|")
            short_sym, short_mode, min_px, max_px, grids = parts[1], parts[2], parts[3], parts[4], parts[5]
            entry_px = float(parts[6]) if len(parts) > 6 else 0.0
            full_sym = f"{short_sym}-USDT-SWAP"
            full_mode = {"T": "Trung tính (Neutral)", "L": "Long Grid", "S": "Short Grid"}.get(short_mode, "Trung tính (Neutral)")

            existing = c.execute("SELECT id FROM active_grids WHERE symbol = ? AND status = 'RUNNING'", (full_sym,)).fetchone()
            if existing:
                return await query.message.reply_text(f"⚠️ Cặp `{full_sym}` đã có Bot `#{existing[0]}` đang chạy rồi!", parse_mode="Markdown")
            running_now = await asyncio.to_thread(get_running_symbols)
            dyn_total, sz_usdt, _, _, allowed_bots, dd_guard = await asyncio.to_thread(get_dynamic_bot_capital, MAX_ACTIVE_BOTS)
            if len(running_now) >= allowed_bots:
                return await query.message.reply_text(f"🛑 **ĐÃ ĐẠT GIỚI HẠN TỐI ĐA {allowed_bots} BOT** (`{len(running_now)}/{allowed_bots}`)" + (" — Cầu chì DD 15% đang bật." if dd_guard else "."), parse_mode="Markdown")
            ok_grp, grp_msg = _check_group_quota(full_sym, running_now)
            if not ok_grp:
                return await query.message.reply_text(f"⚖️ **CHẶN DỒN TRỨNG VÀO MỘT GIỎ:**\n{grp_msg}", parse_mode="Markdown")

            _, cap_info = get_sector_info(full_sym)
            _, lev = parse_lev_and_cap(cap_info)
            use_trail = full_sym.split("-")[0].upper() in TRAILING_ASSETS
            tp_px, sl_px = 0.0, 0.0
            try:
                raw_1d = await asyncio.to_thread(fetch_okx_data, full_sym, "1Dutc", 120)
                ind = calculate_indicators(raw_1d)
                cur_px = await asyncio.to_thread(get_live_price, full_sym, ind["close"])
                atr_val = ind["atr"]
                if full_mode == "Long Grid":
                    tp_px, sl_px = (0.0 if use_trail else float(max_px)), cur_px - 2.2 * atr_val
                elif full_mode == "Short Grid":
                    tp_px, sl_px = (0.0 if use_trail else float(min_px)), cur_px + 2.2 * atr_val
            except Exception:
                pass

            mode_tag = "🚀 Trailing Dời biên" if use_trail else "🛡️ Chốt cứng tại biên"
            ok, algo_res = await asyncio.to_thread(
                start_okx_futures_grid, full_sym, full_mode, float(min_px), float(max_px), int(grids), dyn_total, lev, tp_px, sl_px, use_trail
            )
            if not ok:
                return await query.message.reply_text(f"❌ **OKX từ chối mở Bot `{full_sym}`:**\n`{algo_res}`", parse_mode="Markdown")

            c.execute(
                "INSERT INTO active_grids (symbol, mode, min_px, max_px, grids, created_at, entry_px, status, algo_id) VALUES (?,?,?,?,?,?,?,'RUNNING',?)",
                (full_sym, full_mode, float(min_px), float(max_px), int(grids), datetime.now().strftime("%Y-%m-%d %H:%M"), entry_px, algo_res)
            )
            gid = c.lastrowid; conn.commit()
            kb_close = InlineKeyboardMarkup([[InlineKeyboardButton(f"🛑 Đóng Bot #{gid} trên OKX", callback_data=f"C|{gid}")]])
            orig_text = query.message.text or ""
            if "ĐÃ MỞ BOT OKX" not in orig_text:
                await query.edit_message_text(
                    text=orig_text + f"\n\n✅ **ĐÃ MỞ BOT OKX** (ID `#{gid}` | algoId: `{algo_res}` | Tổng nạp: `{dyn_total}$` | Lưới: `{sz_usdt}$` `{lev}x` | {mode_tag})",
                    reply_markup=kb_close
                )
            try: await tg_app.bot.pin_chat_message(chat_id=CHAT_ID, message_id=query.message.message_id, disable_notification=True)
            except Exception: pass
            await sync_to_pinned_message()

        elif data_str.startswith("C|"):
            gid = int(data_str.split("|")[1])
            row = c.execute("SELECT symbol, algo_id FROM active_grids WHERE id = ?", (gid,)).fetchone()
            if row and row[1]:
                ok, stop_msg = await asyncio.to_thread(stop_okx_futures_grid, row[0], row[1])
                if not ok:
                    return await query.message.reply_text(f"⚠️ Lỗi khi đóng bot trên OKX (giữ nguyên trạng thái RUNNING): `{stop_msg}`", parse_mode="Markdown")
            c.execute("UPDATE active_grids SET status = 'CLOSED' WHERE id = ?", (gid,)); conn.commit()
            orig_text = query.message.text or ""
            if "🛑 ĐÃ ĐÓNG BOT" not in orig_text:
                await query.edit_message_text(text=orig_text + f"\n\n🛑 ĐÃ ĐÓNG BOT #{gid} TRÊN OKX — Đã gỡ ghim.")
            try: await tg_app.bot.unpin_chat_message(chat_id=CHAT_ID, message_id=query.message.message_id)
            except Exception: pass
            await sync_to_pinned_message()
    except Exception as e:
        print(f"❌ Lỗi button_callback: {e}", flush=True)
    finally:
        conn.close()

def calc_pnl_numbers(sym: str, mode: str, entry_px: float, cur_px: float, atr: float, created_at: str) -> tuple:
    if not entry_px or entry_px <= 0:
        return 0.0, 0.0, 3.0, 0.0, 0.0
    _, cap_info = get_sector_info(sym)
    cap_val, lev = parse_lev_and_cap(cap_info)
    capital = round(cap_val * (2.0 / 3.0), 2)
    raw_pct = ((cur_px - entry_px) / entry_px * 100) if mode == "Long Grid" else (((entry_px - cur_px) / entry_px * 100) if mode == "Short Grid" else (-abs(cur_px - entry_px) / entry_px * 50))
    try: days_open = max(0.0, (datetime.now() - datetime.strptime(created_at, "%Y-%m-%d %H:%M")).total_seconds() / 86400.0)
    except Exception: days_open = 0.0
    grid_profit_pct = round(days_open * (atr / entry_px * 100) * 0.12 * (lev / 2.0), 2)
    pos_pnl_pct = round(raw_pct * lev * 0.55, 2)
    total_pnl_pct = round(pos_pnl_pct + grid_profit_pct, 2)
    return round(capital * total_pnl_pct / 100, 2), total_pnl_pct, lev, pos_pnl_pct, grid_profit_pct

def estimate_grid_pnl(sym: str, mode: str, entry_px: float, cur_px: float, atr: float, created_at: str) -> str:
    if not entry_px or entry_px <= 0: return "Chưa có dữ liệu giá vào"
    usd, pct, lev, pos_pct, grid_pct = calc_pnl_numbers(sym, mode, entry_px, cur_px, atr, created_at)
    sign = "+" if usd >= 0 else ""; icon = "🟢" if usd >= 0 else "🔴"
    return f"{icon} **{sign}{usd}$ ({sign}{pct}%)** *(Ước tính khi API lag — {lev}x)*"

async def setentry_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_authorized(update): return
    if not context.args or len(context.args) < 2:
        return await update.message.reply_text("⚠️ Cú pháp: `/setentry <ID> <GIÁ_VÀO>`", parse_mode="Markdown")
    try:
        gid = int(context.args[0].replace("#", ""))
        new_px = float(context.args[1].replace(",", "."))
        conn = sqlite3.connect(DB_FILE)
        row = conn.execute("SELECT symbol FROM active_grids WHERE id = ?", (gid,)).fetchone()
        if not row: conn.close(); return await update.message.reply_text(f"⚠️ Không tìm thấy Bot `#{gid}`.", parse_mode="Markdown")
        conn.execute("UPDATE active_grids SET entry_px = ? WHERE id = ?", (new_px, gid))
        conn.commit(); conn.close()
        await sync_to_pinned_message()
        await update.message.reply_text(f"✅ Đã cập nhật giá vào Bot **#{gid} (`{row[0]}`)** thành **`{new_px}`**!", parse_mode="Markdown")
    except ValueError:
        await update.message.reply_text("⚠️ ID phải là số nguyên và Giá vào phải là số.", parse_mode="Markdown")

async def report_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_authorized(update): return
    try: await update.message.delete()
    except Exception: pass
    conn = sqlite3.connect(DB_FILE)
    count = conn.execute("SELECT COUNT(*) FROM active_grids WHERE status = 'RUNNING'").fetchone()[0]
    conn.close()
    if count == 0:
        return await send_to_topic("📭 Hiện chưa có bot nào đang mở để báo cáo.", topic_id=THREAD_REPORT)
    await send_to_topic(f"⏳ Đang tổng hợp tình hình & lãi/lỗ cho **{count} bot**...", topic_id=THREAD_REPORT)
    asyncio.create_task(daily_health_check(summary_chat_id=CHAT_ID, summary_thread_id=THREAD_REPORT))

async def daily_health_check(summary_chat_id=None, summary_thread_id=None, silent_ok=False):
    conn = sqlite3.connect(DB_FILE)
    bots = conn.execute("SELECT id, symbol, mode, min_px, max_px, entry_px, created_at, algo_id FROM active_grids WHERE status = 'RUNNING'").fetchall()
    conn.close()
    if not bots: return

    ok_api, live_okx_pnl = await asyncio.to_thread(get_okx_running_bots_pnl)
    if ok_api and os.getenv("OKX_API_KEY", "").strip() and os.getenv("OKX_DEMO_MODE", "0").strip() != "1":
        still_running, closed_any = [], False
        for row in bots:
            gid, sym, mode, min_px, max_px, entry_px, created_at, algo_id = row
            aid = str(algo_id or "")
            if aid and not aid.startswith("DEMO_") and aid not in live_okx_pnl:
                c_sync = sqlite3.connect(DB_FILE)
                c_sync.execute("UPDATE active_grids SET status = 'CLOSED' WHERE id = ?", (gid,))
                c_sync.commit(); c_sync.close(); closed_any = True
            else:
                still_running.append(row)
        if closed_any:
            bots = still_running
            await sync_to_pinned_message()
            newly = await asyncio.to_thread(sync_closed_bots_from_okx)
            for c_sym, c_dir, c_pnl in newly:
                icon = "🎉" if c_pnl >= 0 else "🛑"
                await send_to_topic(
                    f"{icon} **BOT ĐÃ TỰ ĐỘNG ĐÓNG TRÊN OKX (TP/SL)**\n• Cặp: `{c_sym}-USDT-SWAP` ({c_dir}) | PnL thật: **`{c_pnl:+.2f}$`**\n• Đã tự động giải phóng suất mở bot mới & cập nhật Tin nhắn Ghim!",
                    topic_id=PNL_TOPIC_ID
                )
        if not bots: return

    dyn_total, _, _, _, _, _ = await asyncio.to_thread(get_dynamic_bot_capital, MAX_ACTIVE_BOTS)
    total_cap, total_pnl_usd, summary_rows, need_pin_sync = 0.0, 0.0, [], False
    for gid, sym, mode, min_px, max_px, entry_px, created_at, algo_id in bots:
        try:
            raw_1d = await asyncio.to_thread(fetch_okx_data, sym, TIMEFRAME)
            data = calculate_indicators(raw_1d)
            live_px = await asyncio.to_thread(get_live_price, sym, data["close"])
            pos_pct = round((live_px - min_px) / (max_px - min_px) * 100, 1)
            is_trail_sym = sym.split("-")[0].upper() in TRAILING_ASSETS

            real_info = live_okx_pnl.get(str(algo_id or "")) if ok_api else None
            bot_cap = real_info["sz"] if (real_info and real_info.get("sz", 0) > 0) else dyn_total
            total_cap += bot_cap
            if real_info:
                usd, pct = real_info["pnl"], real_info["roi"]
                sign = "+" if usd >= 0 else ""; icon = "🟢" if usd >= 0 else "🔴"
                pnl_text = f"{icon} **{sign}{usd:.2f}$ ({sign}{pct:.2f}%)** *(OKX Thật {real_info['lever']}x | Lưới: +{real_info['grid_pnl']:.2f}$ | Vị thế: {real_info['float_pnl']:+.2f}$)*"
            else:
                usd, pct, _, _, _ = calc_pnl_numbers(sym, mode, entry_px, live_px, data["atr"], created_at)
                pnl_text = estimate_grid_pnl(sym, mode, entry_px, live_px, data["atr"], created_at)
            total_pnl_usd += usd
            warns, is_danger, is_tp = [], False, False
            if mode == "Long Grid" and data["close"] < data["ema25"] and data["mdi"] > data["pdi"]:
                warns.append(f"🚨 EARLY EXIT LONG: Giá thủng EMA25 ({data['ema25']}) + MDI cắt lên PDI!"); is_danger = True
            elif mode == "Short Grid" and data["close"] > data["ema25"] and data["pdi"] > data["mdi"]:
                warns.append(f"🚨 EARLY EXIT SHORT: Giá vượt EMA25 ({data['ema25']}) + PDI cắt lên MDI!"); is_danger = True
            elif mode.startswith("Trung") and data["adx"] > 25:
                warns.append(f"⚠️ SÓNG MẠNH (ADX 1D = {data['adx']}): Cân nhắc đóng Bot Neutral!"); is_danger = True

            if not is_trail_sym and mode == "Long Grid" and live_px >= max_px:
                warns.append(f"🎯 CHẠM ĐỈNH BIÊN CHỐT LỜI (`{max_px}`)!"); is_tp = True
            elif not is_trail_sym and mode == "Short Grid" and live_px <= min_px:
                warns.append(f"🎯 CHẠM ĐÁY BIÊN CHỐT LỜI (`{min_px}`)!"); is_tp = True

            if entry_px and entry_px > 0 and algo_id:
                aid_str = str(algo_id)
                c_sl = sqlite3.connect(DB_FILE)
                prev_row = c_sl.execute("SELECT best_sl FROM bot_sl_state WHERE algo_id = ?", (aid_str,)).fetchone()
                prev_best_sl = float(prev_row[0]) if prev_row else None

                if mode == "Long Grid" and data["close"] >= entry_px + 2.0 * data["atr"]:
                    target_sl = max(entry_px, data["close"] - 2.0 * data["atr"]) if (is_trail_sym and data["close"] >= entry_px + 3.0 * data["atr"]) else entry_px
                    if prev_best_sl is not None: target_sl = max(target_sl, prev_best_sl)
                    if prev_best_sl is None or round(target_sl, 8) > round(prev_best_sl, 8):
                        ok_be, be_msg = await asyncio.to_thread(amend_okx_grid_sl, sym, algo_id, _fmt_px(target_sl))
                        if ok_be:
                            c_sl.execute("INSERT OR REPLACE INTO bot_sl_state (algo_id, best_sl) VALUES (?, ?)", (aid_str, float(target_sl)))
                            c_sl.commit(); need_pin_sync = True
                            warns.append(f"🛡️ **TỰ ĐỘNG {'TRAILING KHÓA LÃI' if target_sl > entry_px else 'KHÓA HÒA VỐN (+2xATR)'} LONG:** {be_msg}!")
                elif mode == "Short Grid" and data["close"] <= entry_px - 2.0 * data["atr"]:
                    target_sl = min(entry_px, data["close"] + 2.0 * data["atr"]) if (is_trail_sym and data["close"] <= entry_px - 3.0 * data["atr"]) else entry_px
                    if prev_best_sl is not None: target_sl = min(target_sl, prev_best_sl)
                    if prev_best_sl is None or round(target_sl, 8) < round(prev_best_sl, 8):
                        ok_be, be_msg = await asyncio.to_thread(amend_okx_grid_sl, sym, algo_id, _fmt_px(target_sl))
                        if ok_be:
                            c_sl.execute("INSERT OR REPLACE INTO bot_sl_state (algo_id, best_sl) VALUES (?, ?)", (aid_str, float(target_sl)))
                            c_sl.commit(); need_pin_sync = True
                            warns.append(f"🛡️ **TỰ ĐỘNG {'TRAILING KHÓA LÃI' if target_sl < entry_px else 'KHÓA HÒA VỐN (+2xATR)'} SHORT:** {be_msg}!")
                c_sl.close()

            if (is_danger or is_tp) and algo_id:
                ok_stop, stop_note = await asyncio.to_thread(stop_okx_futures_grid, sym, algo_id)
                if ok_stop:
                    c_upd = sqlite3.connect(DB_FILE)
                    c_upd.execute("UPDATE active_grids SET status = 'CLOSED' WHERE id = ?", (gid,))
                    c_upd.commit(); c_upd.close(); need_pin_sync = True
                    warns.append(f"🤖 TỰ ĐỘNG ĐÓNG BOT TRÊN OKX (`{algo_id}`): {stop_note}")

            target_topic = THREAD_ALERT if is_danger else THREAD_REPORT
            header = "‼️ **CẢNH BÁO RỦI RO / ĐÓNG BOT KHẨN**" if is_danger else "📊 **BÁO CÁO QUẢN LÝ BOT LƯỚI**"
            status = "🔴 NÊN ĐÓNG BOT NGAY" if is_danger else ("🟡 KHÓA LÃI / THEO DÕI" if warns else "🟢 TIẾP TỤC GIỮ BOT")
            detail = "\n".join([f"  {w}" for w in warns]) if warns else "  ✅ Cấu trúc EMA12/25, TSI & DMI khung 1D vẫn an toàn."
            rep = (f"{header} (ID #{gid})\n• Cặp: `{sym}` | {mode} | **{status}**\n"
                   f"• Mở lúc: `{created_at}` | Giá vào: `{entry_px}` ➔ Hiện tại: `{live_px}` ({pos_pct}%)\n"
                   f"• Tạm tính (Vốn {bot_cap:.0f}$): {pnl_text}\n• Chỉ báo 1D: EMA25 `{data['ema25']}` | TSI `{data['tsi']}`/`{data['tsi_sig']}`\n\nĐánh giá:\n{detail}")
            if not silent_ok or any(k in rep for k in ("ĐÃ ĐÓNG", "CẢNH BÁO", "CHẠM", "CHỐT LỜI", "KHÓA", "LỖI", "🛑", "⚠️")):
                await send_to_topic(rep, topic_id=target_topic, reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton(f"🛑 Đóng Bot #{gid} trên OKX", callback_data=f"C|{gid}")]]))

            short_sym = sym.replace("-USDT-SWAP", "")
            s_icon = "🔴" if is_danger else ("🟢" if usd >= 0 else "🟠"); sign = "+" if usd >= 0 else ""
            summary_rows.append(f"{s_icon} `#{gid} {short_sym}` ({mode.replace(' Grid', '')}): **{sign}{usd:.2f}$** (`{sign}{pct}%`)")
        except Exception as e:
            print(f"Lỗi kiểm tra #{gid}: {e}", flush=True)

    if need_pin_sync:
        await sync_to_pinned_message()

    total_pnl_usd = round(total_pnl_usd, 2)
    total_roi = round((total_pnl_usd / total_cap) * 100, 2) if total_cap > 0 else 0.0
    t_sign = "+" if total_pnl_usd >= 0 else ""
    avg_cap = round(total_cap / len(bots), 0) if bots else dyn_total
    summary_text = (f"📋 **BẢNG TỔNG HỢP DANH MỤC BOT ({len(bots)} BOT)**\n• Tổng vốn đang chạy: **`{total_cap:,.0f}$`** *(TB {avg_cap:.0f}$/bot)*\n"
                    f"• Tổng Lãi/Lỗ tạm tính: {'💰' if total_pnl_usd >= 0 else '📉'} **`{t_sign}{total_pnl_usd:,.2f}$` (`{t_sign}{total_roi}%`)**\n\n" + "\n".join(summary_rows))
    if summary_chat_id:
        await tg_app.bot.send_message(chat_id=summary_chat_id, message_thread_id=summary_thread_id, text=summary_text, parse_mode="Markdown")
    elif not silent_ok and str(summary_thread_id) != str(THREAD_REPORT):
        await send_to_topic(summary_text, topic_id=THREAD_REPORT)
async def trailing_job():
    """Dời khung lưới như backtest: giá vượt biên phía có lãi thì dời 1 bước, SL cách biên mới 4%."""
    conn = sqlite3.connect(DB_FILE)
    bots = conn.execute("SELECT id, symbol, mode, algo_id FROM active_grids WHERE status = 'RUNNING'").fetchall()
    conn.close()
    changed = False
    for gid, sym, mode, algo_id in bots:
        aid = str(algo_id or "")
        if not aid or aid.startswith("DEMO_"):
            continue
        # SL mềm: mức SL nằm trong khung lưới do bot tự canh
        try:
            conn = sqlite3.connect(DB_FILE)
            row = conn.execute("SELECT best_sl FROM bot_sl_state WHERE algo_id = ?", (aid,)).fetchone()
            conn.close()
            if row:
                px = await asyncio.to_thread(get_live_price, sym, 0.0)
                if px > 0 and (px <= float(row[0]) if mode == "Long Grid" else px >= float(row[0])):
                    ok_stop, note = await asyncio.to_thread(stop_okx_futures_grid, sym, aid)
                    if ok_stop:
                        conn = sqlite3.connect(DB_FILE)
                        conn.execute("UPDATE active_grids SET status = 'CLOSED' WHERE id = ?", (gid,))
                        conn.commit(); conn.close()
                        changed = True
                        await send_to_topic(f"🛑 `{sym}` chạm SL `{row[0]}`: {note}", topic_id=THREAD_ALERT)
                    else:
                        await send_to_topic(f"🚨 `{sym}` chạm SL nhưng CHƯA đóng được: {note}. Hãy đóng tay!", topic_id=THREAD_ALERT)
                    continue
        except Exception as e:
            print(f"Lỗi SL mềm {sym}: {e}", flush=True)
        if sym.split("-")[0] not in TRAILING_ASSETS:
            continue
        if TRAIL_COUNT.get(aid, 0) >= MAX_TRAILS:
            continue
        try:
            price = await asyncio.to_thread(get_live_price, sym, 0.0)
            ok, res = await asyncio.to_thread(trail_okx_grid, sym, aid, mode, price)
            if res is None:
                continue
            if not ok:
                print(f"Lỗi trailing {sym}: {res}", flush=True)
                if TRAIL_COUNT.get("err" + aid) != res:
                    TRAIL_COUNT["err" + aid] = res
                    await send_to_topic(f"⚠️ Không dời được khung `{sym}`: {res}", topic_id=THREAD_ALERT)
                continue
            new_min, new_max = res
            long_side = mode == "Long Grid"
            target = _fmt_px(new_min * 0.96 if long_side else new_max * 1.04)
            conn = sqlite3.connect(DB_FILE)
            conn.execute("UPDATE active_grids SET min_px = ?, max_px = ? WHERE id = ?", (new_min, new_max, gid))
            row = conn.execute("SELECT best_sl FROM bot_sl_state WHERE algo_id = ?", (aid,)).fetchone()
            best = float(row[0]) if row else None
            note = ""
            if best is None or (target > best if long_side else target < best):
                ok_sl, sl_msg = await asyncio.to_thread(amend_okx_grid_sl, sym, aid, target)
                if ok_sl:
                    conn.execute("INSERT OR REPLACE INTO bot_sl_state (algo_id, best_sl) VALUES (?, ?)", (aid, target))
                note = f" | {sl_msg}"
            conn.commit(); conn.close()
            TRAIL_COUNT[aid] = TRAIL_COUNT.get(aid, 0) + 1
            changed = True
            await send_to_topic(f"↗️ Trailing `{sym}`: khung mới `{new_min}` – `{new_max}`{note}", topic_id=THREAD_REPORT)
        except Exception as e:
            print(f"Lỗi trailing {sym}: {e}", flush=True)
    if changed:
        await sync_to_pinned_message()

async def capital_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_authorized(update): return
    try: await update.message.delete()
    except Exception: pass
    import pnl_tracker
    if context.args:
        try:
            pct = float(context.args[0].replace("%", ""))
            if pct not in (0, 25, 50, 70):
                return await send_to_topic("⚠️ Chỉ hỗ trợ mức `0%`, `25%`, `50%` hoặc `70%`.", topic_id=THREAD_REPORT)
            pnl_tracker.REINVEST_RATIO = pct / 100.0
            await sync_to_pinned_message()
        except ValueError:
            return await send_to_topic("⚠️ Cú pháp: `/capital 70`.", topic_id=THREAD_REPORT)
    tot_cap, grid_cap, real_pnl, ratio, allowed_bots, dd_guard = get_dynamic_bot_capital(MAX_ACTIVE_BOTS)
    await sync_to_pinned_message()
    guard_txt = " | 🚨 **Cầu chì DD 15% đang bật (tối đa 3 bot)**" if dd_guard else ""
    msg = (f"💰 **QUẢN LÝ VỐN LÃI KÉP TỰ ĐỘNG**\n• Lãi ròng đã chốt: **`{real_pnl:+.2f}$`** | Tái đầu tư: **`{int(ratio * 100)}%`**{guard_txt}\n"
           f"• Vốn mỗi bot mới: **`{tot_cap:.2f}$`** (Lưới `{grid_cap:.2f}$` | Đệm `{round(tot_cap - grid_cap, 2):.2f}$`)")
    await send_to_topic(msg, topic_id=THREAD_REPORT)

async def autotrade_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_authorized(update): return
    try: await update.message.delete()
    except Exception: pass
    global AUTO_TRADE_ENABLED
    arg = context.args[0].lower() if context.args else ""
    if arg in ("on", "1", "bat"): AUTO_TRADE_ENABLED = True
    elif arg in ("off", "0", "tat"): AUTO_TRADE_ENABLED = False
    await sync_to_pinned_message()
    await send_to_topic(f"🤖 **AUTO-TRADE:** **{'🟢 ĐANG BẬT' if AUTO_TRADE_ENABLED else '🔴 ĐANG TẮT'}**", topic_id=THREAD_REPORT)

async def routed_pnl_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_authorized(update): return
    try: await update.message.delete()
    except Exception: pass
    report = await asyncio.to_thread(build_pnl_report, context.args[0] if context.args else "all")
    await send_to_topic(report, topic_id=PNL_TOPIC_ID)

async def weekly_pnl_report_job():
    report = await asyncio.to_thread(build_pnl_report)
    await tg_app.bot.send_message(chat_id=CHAT_ID, message_thread_id=PNL_TOPIC_ID, text=report, parse_mode="Markdown")

async def main():
    keep_alive()
    cmds = [
        ("start", start_command), ("help", help_command), ("scan", scan_command),
        ("report", report_command), ("setentry", setentry_command), ("grid", grid_command),
        ("backtest", backtest_command), ("list", list_symbols_command),
        ("add", add_symbol_command), ("remove", remove_symbol_command), ("id", id_command),
        ("capital", capital_command), ("autotrade", autotrade_command),
    ]
    for cmd, fn in cmds:
        tg_app.add_handler(CommandHandler(cmd, fn))
    tg_app.add_handler(CommandHandler("pnl", routed_pnl_command))
    tg_app.add_handler(CallbackQueryHandler(button_callback))

    await tg_app.initialize(); await restore_from_pinned_message(); await sync_to_pinned_message()
    try:
        await tg_app.bot.set_my_commands([
            ("report", "Báo cáo lãi/lỗ & sức khỏe toàn bộ bot ngay"),
            ("scan", "Quét tìm kèo mới & Top 5 Đa khung (Xem & mở tay)"),
            ("pnl", "Thống kê lãi/lỗ Tuần-Tháng-Năm theo mã"),
            ("grid", "Phân tích Đa khung + TSI 1 mã (VD: /grid BTC)"),
            ("backtest", "Kiểm chứng lịch sử 2021-2026 trên OKX"),
            ("capital", "Quản lý vốn lãi kép tự động"),
            ("autotrade", "Bật/Tắt Tự Động Vào Lệnh 100%"),
            ("add", "Thêm mã"), ("remove", "Xóa bớt mã"), ("list", "Xem danh sách mã"),
            ("setentry", "Cập nhật giá vào thật"), ("help", "Xem hướng dẫn"),
        ])
    except Exception:
        pass

    await tg_app.start(); await tg_app.updater.start_polling()
    scheduler.add_job(scan_market_job, 'cron', hour=7, minute=3)
    scheduler.add_job(daily_health_check, 'cron', hour=7, minute=5)
    scheduler.add_job(daily_health_check, 'cron', minute='1,16,31,46', kwargs={"silent_ok": True})
    scheduler.add_job(trailing_job, 'cron', minute='*', max_instances=1)
    scheduler.add_job(weekly_pnl_report_job, 'cron', day_of_week='sun', hour=21, minute=0)
    scheduler.start()
    print("🚀 AI Bot Lưới Đa Khung (13 mã chuẩn LEAN + Vá an toàn tiền thật) đã sẵn sàng!", flush=True)
    while True:
        await asyncio.sleep(3600)

if __name__ == "__main__":
    asyncio.run(main())
