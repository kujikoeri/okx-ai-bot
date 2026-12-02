import os
import json
import base64
import sqlite3
import asyncio
from datetime import datetime
from threading import Thread
from http.server import HTTPServer, BaseHTTPRequestHandler
from telegram import InlineKeyboardButton, InlineKeyboardMarkup, Update
from telegram.ext import Application, CallbackQueryHandler, CommandHandler, ContextTypes
from apscheduler.schedulers.asyncio import AsyncIOScheduler
from indicators import fetch_okx_data, calculate_indicators, evaluate_grid_signal
from okx_favorites import get_okx_favorites

TELEGRAM_TOKEN = os.environ.get("TELEGRAM_TOKEN", "9234814913:AAF5_vnBsTTi6MzlyYBy-MBWGwIpjaZzrTA")
CHAT_ID = os.environ.get("CHAT_ID", "575685140")
DB_FILE = "okx_ai_grid.db"
TIMEFRAME = "1H"

SECTOR_MAP = {
    "BTC": ("🪙 Crypto", "50–60$ | Đòn bẩy 3x"),
    "ETH": ("🪙 Crypto", "50–60$ | Đòn bẩy 3x"),
    "SOL": ("🪙 Crypto", "50–60$ | Đòn bẩy 3x"),
    "XRP": ("🪙 Crypto", "50$ | Đòn bẩy 3x"),
    "BNB": ("🪙 Crypto", "50$ | Đòn bẩy 3x"),
    "DOGE": ("🪙 Crypto", "50$ | Đòn bẩy 2x–3x"),
    "ADA": ("🪙 Crypto", "50$ | Đòn bẩy 3x"),
    "AVAX": ("🪙 Crypto", "50$ | Đòn bẩy 3x"),
    "LINK": ("🪙 Crypto", "50$ | Đòn bẩy 3x"),
    "DOT": ("🪙 Crypto", "50$ | Đòn bẩy 3x"),
    "TON": ("🪙 Crypto", "50$ | Đòn bẩy 3x"),
    "SUI": ("🪙 Crypto", "50$ | Đòn bẩy 2x–3x"),
    "LTC": ("🪙 Crypto", "50$ | Đòn bẩy 3x"),
    "BCH": ("🪙 Crypto", "50$ | Đòn bẩy 3x"),
    "UNI": ("🪙 Crypto", "50$ | Đòn bẩy 3x"),
    "AAVE": ("🪙 Crypto", "50$ | Đòn bẩy 3x"),
    "XAU": ("🥇 Vàng / Chỉ số", "50–60$ | Đòn bẩy 3x–4x"),
    "XAG": ("🥇 Vàng / Chỉ số", "50$ | Đòn bẩy 3x"),
    "CL": ("🥇 Vàng / Hàng hóa", "50$ | Đòn bẩy 2x–3x"),
    "US500": ("🥇 Vàng / Chỉ số", "50–60$ | Đòn bẩy 3x–4x"),
    "USTEC": ("🥇 Vàng / Chỉ số", "50–60$ | Đòn bẩy 3x"),
    "NVDA": ("💻 Công nghệ / Bán dẫn", "50$ | Đòn bẩy 2x"),
    "AAPL": ("💻 Công nghệ / Bán dẫn", "50$ | Đòn bẩy 2x"),
    "MSFT": ("💻 Công nghệ / Bán dẫn", "50$ | Đòn bẩy 2x"),
    "GOOGL": ("💻 Công nghệ / Bán dẫn", "50$ | Đòn bẩy 2x"),
    "AMZN": ("💻 Công nghệ / Bán dẫn", "50$ | Đòn bẩy 2x"),
    "META": ("💻 Công nghệ / Bán dẫn", "50$ | Đòn bẩy 2x"),
    "TSLA": ("💻 Công nghệ / Bán dẫn", "50$ | Đòn bẩy 2x"),
    "AMD": ("💻 Công nghệ / Bán dẫn", "50$ | Đòn bẩy 2x"),
    "NFLX": ("💻 Công nghệ / Bán dẫn", "50$ | Đòn bẩy 2x"),
    "PLTR": ("💻 Công nghệ / Bán dẫn", "50$ | Đòn bẩy 2x"),
    "COIN": ("🏦 Tài chính", "50$ | Đòn bẩy 2x"),
    "JPM": ("🏦 Tài chính", "50$ | Đòn bẩy 2x"),
    "GS": ("🏦 Tài chính", "50$ | Đòn bẩy 2x"),
    "HOOD": ("🏦 Tài chính", "50$ | Đòn bẩy 2x"),
    "GE": ("🏭 Công nghiệp & Bán lẻ", "50$ | Đòn bẩy 2x"),
    "BA": ("🏭 Công nghiệp & Bán lẻ", "50$ | Đòn bẩy 2x"),
    "WMT": ("🏭 Công nghiệp & Bán lẻ", "50$ | Đòn bẩy 2x"),
    "COST": ("🏭 Công nghiệp & Bán lẻ", "50$ | Đòn bẩy 2x"),
    "NKE": ("🏭 Công nghiệp & Bán lẻ", "50$ | Đòn bẩy 2x"),
    "LLY": ("💊 Y tế & Dược phẩm", "50$ | Đòn bẩy 2x"),
    "UNH": ("💊 Y tế & Dược phẩm", "50$ | Đòn bẩy 2x"),
    "JNJ": ("💊 Y tế & Dược phẩm", "50$ | Đòn bẩy 2x"),
    "PFE": ("💊 Y tế & Dược phẩm", "50$ | Đòn bẩy 2x"),
    "MRK": ("💊 Y tế & Dược phẩm", "50$ | Đòn bẩy 2x"),
}

def get_sector_info(symbol: str) -> tuple:
    base = symbol.replace("-USDT-SWAP", "").upper()
    return SECTOR_MAP.get(base, ("🌐 Tài sản khác", "50$ | Đòn bẩy 2x"))

def get_tp_sl_text(mode: str, min_px: float, max_px: float) -> str:
    sl_low = round(min_px * 0.978, 4)
    sl_high = round(max_px * 1.022, 4)
    if mode == "Long Grid":
        return f"TP Trên `{round(max_px, 4)}` (hoặc lời +2.5$) | SL Dưới `{sl_low}`"
    elif mode == "Short Grid":
        return f"TP Dưới `{round(min_px, 4)}` (hoặc lời +2.5$) | SL Trên `{sl_high}`"
    else:
        return f"TP lời `+2.0$ ~ +3.0$` | SL Dưới `{sl_low}` / SL Trên `{sl_high}`"

tg_app = Application.builder().token(TELEGRAM_TOKEN).build()
scheduler = AsyncIOScheduler(timezone="Asia/Ho_Chi_Minh")

async def sync_to_pinned_message():
    try:
        conn = sqlite3.connect(DB_FILE)
        bots = conn.execute("SELECT id, symbol, mode, min_px, max_px, grids, created_at FROM active_grids WHERE status = 'RUNNING'").fetchall()
        conn.close()

        bot_info = await tg_app.bot.get_me()
        bot_username = bot_info.username

        lines = ["📌 <b>BẢNG THEO DÕI BOT LƯỚI OKX</b>\n"]
        raw_data = []
        if not bots:
            lines.append("📭 <i>Hiện chưa có bot nào đang mở.</i>")
        else:
            for gid, sym, mode, min_px, max_px, grids, created_at in bots:
                sec, _ = get_sector_info(sym)
                short_sym = sym.replace("-USDT-SWAP", "")
                deep_link = f"https://t.me{bot_username}?start=bot_{gid}"
                lines.append(
                    f'🔹 <a href="{deep_link}"><b>#{gid} • {short_sym}</b></a> ({sec})\n'
                    f"   └ {mode} | Biên: <code>{min_px}</code> ➔ <code>{max_px}</code> ({grids} lưới)"
                )
                raw_data.append({"id": gid, "s": sym, "m": mode, "mn": min_px, "mx": max_px, "g": grids, "t": created_at})

        encoded = base64.urlsafe_b64encode(json.dumps(raw_data, ensure_ascii=False).encode("utf-8")).decode("ascii")
        lines.append(f'<a href="https://okx.sync{encoded}">&#8203;</a>')
        full_text = "\n".join(lines)

        chat = await tg_app.bot.get_chat(CHAT_ID)
        pinned = chat.pinned_message
        if pinned and pinned.from_user and pinned.from_user.is_bot:
            await tg_app.bot.edit_message_text(chat_id=CHAT_ID, message_id=pinned.message_id, text=full_text, parse_mode="HTML", disable_web_page_preview=True)
        else:
            sent = await tg_app.bot.send_message(chat_id=CHAT_ID, text=full_text, parse_mode="HTML", disable_web_page_preview=True)
            await tg_app.bot.pin_chat_message(chat_id=CHAT_ID, message_id=sent.message_id, disable_notification=True)
    except Exception as e:
        print(f"Lỗi đồng bộ tin nhắn ghim: {e}")

async def restore_from_pinned_message():
    try:
        chat = await tg_app.bot.get_chat(CHAT_ID)
        pinned = chat.pinned_message
        if not pinned:
            return
        if pinned.entities:
            for ent in pinned.entities:
                if ent.url and ent.url.startswith("https://okx.sync"):
                    _, encoded = ent.url.split("#", 1)
                    items = json.loads(base64.urlsafe_b64decode(encoded.encode("ascii")).decode("utf-8"))
                    if items:
                        conn = sqlite3.connect(DB_FILE)
                        conn.execute("DELETE FROM active_grids")
                        for it in items:
                            conn.execute("INSERT INTO active_grids (id, symbol, mode, min_px, max_px, grids, created_at, status) VALUES (?,?,?,?,?,?,?,'RUNNING')",
                                         (it["id"], it["s"], it["m"], it["mn"], it["mx"], it["g"], it["t"]))
                        conn.commit()
                        conn.close()
                        print(f"✅ Đã khôi phục {len(items)} bot đang chạy từ Tin nhắn Ghim!")
                    return
        if pinned.text and "SYNC_DB:" in pinned.text:
            _, after_tag = pinned.text.split("SYNC_DB:", 1)
            items = json.loads(after_tag.strip())
            if items:
                conn = sqlite3.connect(DB_FILE)
                conn.execute("DELETE FROM active_grids")
                for it in items:
                    conn.execute("INSERT INTO active_grids (id, symbol, mode, min_px, max_px, grids, created_at, status) VALUES (?,?,?,?,?,?,?,'RUNNING')",
                                 (it["id"], it["s"], it["m"], it["mn"], it["mx"], it["g"], it["t"]))
                conn.commit()
                conn.close()
                print(f"✅ Đã chuyển đổi & khôi phục {len(items)} bot từ Tin nhắn Ghim cũ!")
    except Exception as e:
        print(f"Không có dữ liệu khôi phục từ tin nhắn ghim: {e}")

class HealthHandler(BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200)
        self.end_headers()
        self.wfile.write(b"OKX AI Grid Advisor is running 24/7!")
    def do_HEAD(self):
        self.send_response(200)
        self.end_headers()
    def log_message(self, format, *args):
        pass

def keep_alive():
    port = int(os.environ.get("PORT", 10000))
    server = HTTPServer(("0.0.0.0", port), HealthHandler)
    Thread(target=server.serve_forever, daemon=True).start()

def init_db():
    conn = sqlite3.connect(DB_FILE)
    conn.execute('''CREATE TABLE IF NOT EXISTS active_grids (
                    id INTEGER PRIMARY KEY AUTOINCREMENT, symbol TEXT, mode TEXT,
                    min_px REAL, max_px REAL, grids INTEGER, created_at TEXT, status TEXT)''')
    conn.commit()
    conn.close()

init_db()

async def start_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    first_arg = next(iter(context.args or []), "")
    if first_arg.startswith("bot_"):
        try:
            gid = int(first_arg.replace("bot_", ""))
            conn = sqlite3.connect(DB_FILE)
            row = conn.execute("SELECT id, symbol, mode, min_px, max_px, grids, created_at, status FROM active_grids WHERE id = ?", (gid,)).fetchone()
            conn.close()
            if not row:
                await update.message.reply_text(f"⚠️ Không tìm thấy thông tin Bot #{gid}.")
                return
            gid, sym, mode, min_px, max_px, grids, created_at, status = row
            sector_name, _ = get_sector_info(sym)
            tp_sl = get_tp_sl_text(mode, min_px, max_px)
            raw_df = await asyncio.to_thread(fetch_okx_data, sym, TIMEFRAME)
            data = calculate_indicators(raw_df)
            pos_pct = round((data["close"] - min_px) / (max_px - min_px) * 100, 1)
            info = (f"🔹 **CHI TIẾT BOT #{gid} — `{sym}`** ({sector_name})\n"
                    f"• Trạng thái: **{status}**\n"
                    f"• Chế độ: {mode} ({grids} lưới)\n"
                    f"• Biên độ: `{min_px}` ➔ `{max_px}`\n"
                    f"• TP / SL: {tp_sl}\n"
                    f"• Giá hiện tại: `{data['close']}` (Vị trí trong lưới: **{pos_pct}%**)\n"
                    f"• Chỉ số: ADX `{data['adx']}` | RCI26 `{data['rci_26']}`\n"
                    f"• Mở lúc: {created_at}")
            kb = [[InlineKeyboardButton(f"🛑 Đánh dấu đã đóng Bot #{gid}", callback_data=f"C|{gid}")]] if status == "RUNNING" else []
            await update.message.reply_text(info, parse_mode="Markdown", reply_markup=InlineKeyboardMarkup(kb) if kb else None)
            return
        except Exception as e:
            await update.message.reply_text(f"⚠️ Lỗi tải chi tiết Bot: {e}")
            return
    await help_command(update, context)

async def help_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    help_text = (
        "📖 **HƯỚNG DẪN SỬ DỤNG TRỢ LÝ AI BOT LƯỚI OKX**\n\n"
        "1️⃣ **Các lệnh điều khiển nhanh:**\n"
        "• `/status` — Xem danh sách bot đang theo dõi & bấm nút quét nhanh Top 5 thị trường.\n"
        "• `/grid <MÃ>` — Phân tích & lấy thông số biên độ + TP/SL cho 1 mã bất kỳ (Ví dụ: `/grid GE`, `/grid XAU`).\n"
        "• `/list` — Xem toàn bộ danh sách các mã AI đang tự động quét.\n"
        "• `/add <MÃ>` — Thêm nhanh một mã mới vào danh sách quét (Ví dụ: `/add LLY`).\n"
        "• `/help` — Hiển thị lại bảng hướng dẫn này.\n\n"
        "2️⃣ **Bảng Theo Dõi Ghim thông minh:**\n"
        "• Bấm trực tiếp vào **`#1 • MRK`** trên tin nhắn ghim đầu khung chat để xem ngay tình trạng thực tế & nút đóng bot."
    )
    await update.message.reply_text(help_text, parse_mode="Markdown")

async def status_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    conn = sqlite3.connect(DB_FILE)
    bots = conn.execute("SELECT id, symbol, mode, min_px, max_px, grids, created_at FROM active_grids WHERE status = 'RUNNING'").fetchall()
    conn.close()

    if not bots:
        msg = "📭 **HIỆN KHÔNG CÓ BOT LƯỚI NÀO ĐANG THEO DÕI.**\n\nBấm nút bên dưới để AI quét tìm kèo mới ngay:"
        kb = [[InlineKeyboardButton("⚡ Quét nhanh thị trường ngay", callback_data="SCAN_NOW")]]
        await update.message.reply_text(msg, parse_mode="Markdown", reply_markup=InlineKeyboardMarkup(kb))
        return

    await update.message.reply_text(f"📋 **DANH SÁCH {len(bots)} BOT LƯỚI ĐANG THEO DÕI:**", parse_mode="Markdown")
    for gid, sym, mode, min_px, max_px, grids, created_at in bots:
        try:
            sector_name, _ = get_sector_info(sym)
            tp_sl = get_tp_sl_text(mode, min_px, max_px)
            raw_df = await asyncio.to_thread(fetch_okx_data, sym, TIMEFRAME)
            data = calculate_indicators(raw_df)
            pos_pct = round((data["close"] - min_px) / (max_px - min_px) * 100, 1)
            info = (f"🔹 **Bot #{gid} — `{sym}`** ({sector_name})\n"
                    f"• Chế độ: {mode} ({grids} lưới)\n"
                    f"• Biên độ: `{min_px}` ➔ `{max_px}`\n"
                    f"• TP / SL: {tp_sl}\n"
                    f"• Giá hiện tại: `{data['close']}` (Vị trí: **{pos_pct}%**)\n"
                    f"• Chỉ số: ADX `{data['adx']}` | RCI26 `{data['rci_26']}`\n"
                    f"• Mở lúc: {created_at}")
            kb = [[InlineKeyboardButton(f"🛑 Đánh dấu đã đóng Bot #{gid}", callback_data=f"C|{gid}")]]
            await update.message.reply_text(info, parse_mode="Markdown", reply_markup=InlineKeyboardMarkup(kb))
        except Exception as e:
            await update.message.reply_text(f"⚠️ Lỗi tải dữ liệu Bot #{gid} ({sym}): {e}")

    kb_scan = [[InlineKeyboardButton("⚡ Quét nhanh thị trường ngay", callback_data="SCAN_NOW")]]
    await update.message.reply_text("Kiểm tra cơ hội mới ngay lúc này?", reply_markup=InlineKeyboardMarkup(kb_scan))

async def grid_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    first_arg = next(iter(context.args or []), "")
    if not first_arg:
        await update.message.reply_text("⚠️ Vui lòng nhập tên mã. Ví dụ: `/grid GE` hoặc `/grid XAU`", parse_mode="Markdown")
        return

    raw_sym = first_arg.upper().strip()
    sym = raw_sym if raw_sym.endswith("-USDT-SWAP") else f"{raw_sym}-USDT-SWAP"
    sector_name, cap_advice = get_sector_info(sym)

    wait_msg = await update.message.reply_text(f"⏳ Đang phân tích thông số lưới cho `{sym}`...", parse_mode="Markdown")
    try:
        raw_df = await asyncio.to_thread(fetch_okx_data, sym, TIMEFRAME)
        data = calculate_indicators(raw_df)
        score, mode, min_px, max_px, grids, reasons = evaluate_grid_signal(data)
        tp_sl = get_tp_sl_text(mode, min_px, max_px)
        r_txt = "\n".join([f"  - {r}" for r in reasons])

        msg = (f"🎯 **THÔNG SỐ LƯỚI GỢI Ý**\n"
               f"• Cặp: `{sym}` ({TIMEFRAME}) | Điểm AI: **{score}/100**\n"
               f"• Nhóm ngành: **{sector_name}**\n"
               f"• Chế độ: **{mode}** | Giá: `{data['close']}`\n"
               f"• Giá thấp nhất: `{round(min_px, 4)}`\n"
               f"• Giá cao nhất: `{round(max_px, 4)}`\n"
               f"• Số lưới: `{grids}` (hoặc `35–45` với vốn 50$)\n"
               f"• Gợi ý TP / SL: {tp_sl}\n"
               f"• Gợi ý vốn (500$): `{cap_advice}`\n\nPhân tích:\n{r_txt}")

        short_sym = sym.replace("-USDT-SWAP", "")
        short_mode = next(iter(mode), "T")
        cb = f"O|{short_sym}|{short_mode}|{round(min_px, 4)}|{round(max_px, 4)}|{grids}"
        kb = [[InlineKeyboardButton("✅ Đã mở bot này trên OKX (Lưu theo dõi)", callback_data=cb)]]

        await wait_msg.edit_text(text=msg, parse_mode="Markdown", reply_markup=InlineKeyboardMarkup(kb))
    except Exception as e:
        await wait_msg.edit_text(text=f"❌ Không tìm thấy mã `{sym}` hoặc lỗi dữ liệu OKX: {e}", parse_mode="Markdown")

async def add_symbol_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    first_arg = next(iter(context.args or []), "")
    if not first_arg:
        await update.message.reply_text("⚠️ Nhập tên mã cần thêm. Ví dụ: `/add LLY`", parse_mode="Markdown")
        return
    raw_sym = first_arg.upper().strip()
    sym = raw_sym if raw_sym.endswith("-USDT-SWAP") else f"{raw_sym}-USDT-SWAP"
    sector_name, _ = get_sector_info(sym)
    
    current = get_okx_favorites()
    if sym in current:
        await update.message.reply_text(f"ℹ️ Mã `{sym}` ({sector_name}) đã có sẵn trong danh sách theo dõi.", parse_mode="Markdown")
        return
        
    with open("favorites.txt", "a", encoding="utf-8") as f:
        f.write(f"\n{sym}")
    await update.message.reply_text(f"✅ Đã thêm `{sym}` ({sector_name}) vào danh sách quét tự động!", parse_mode="Markdown")

async def list_symbols_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    symbols = get_okx_favorites()
    lines = []
    for s in symbols:
        sec_name, _ = get_sector_info(s)
        lines.append(f"• `{s}` — {sec_name}")
    await update.message.reply_text(f"📋 **DANH SÁCH {len(symbols)} MÃ ĐANG QUÉT TỰ ĐỘNG:**\n\n" + "\n".join(lines), parse_mode="Markdown")

from zoneinfo import ZoneInfo

VN_TZ = ZoneInfo("Asia/Ho_Chi_Minh")

ALWAYS_247_BASES = {
    "BTC", "ETH", "SOL", "XRP", "BNB", "DOGE", "ADA", "AVAX",
    "LINK", "DOT", "TON", "SUI", "LTC", "BCH", "UNI", "AAVE",
    "XAU", "XAG", "CL"
}

def is_symbol_tradable_now(sym: str) -> bool:
    """Crypto & Vàng/Dầu chạy 24/7; Cổ phiếu & Chỉ số Mỹ chỉ báo kèo vào phiên Mỹ (20:30 - 03:30 giờ VN, T2-T6)"""
    base = sym.replace("-USDT-SWAP", "").upper()
    if base in ALWAYS_247_BASES:
        return True
    now_vn = datetime.now(VN_TZ)
    wd = now_vn.weekday()  # 0=Thứ 2 ... 4=Thứ 6, 5=Thứ 7, 6=CN
    hm = now_vn.hour * 60 + now_vn.minute
    # Phiên tối từ 20:30 -> 23:59 (Thứ 2 đến Thứ 6)
    if wd in (0, 1, 2, 3, 4) and hm >= 20 * 60 + 30:
        return True
    # Phiên rạng sáng từ 00:00 -> 03:30 (Thứ 3 đến Thứ 7 - tức đêm T2 đến đêm T6)
    if wd in (1, 2, 3, 4, 5) and hm <= 3 * 60 + 30:
        return True
    return False

def get_running_symbols() -> set:
    """Lấy danh sách các mã đang có bot chạy để không báo trùng"""
    try:
        conn = sqlite3.connect(DB_FILE)
        rows = conn.execute("SELECT DISTINCT symbol FROM active_grids WHERE status = 'RUNNING'").fetchall()
        conn.close()
        return {r[0] for r in rows}
    except Exception:
        return set()

async def analyze_one_symbol(sym: str, sem: asyncio.Semaphore):
    async with sem:
        try:
            sector_name, cap_advice = get_sector_info(sym)
            raw_df = await asyncio.to_thread(fetch_okx_data, sym, TIMEFRAME)
            data = calculate_indicators(raw_df)
            score, mode, min_px, max_px, grids, reasons = evaluate_grid_signal(data)
            return {
                "ok": True,
                "score": score,
                "sym": sym,
                "sector": sector_name,
                "cap_advice": cap_advice,
                "mode": mode,
                "close": data["close"],
                "min_px": round(min_px, 4),
                "max_px": round(max_px, 4),
                "grids": grids,
                "reasons": reasons,
            }
        except Exception as e:
            print(f"Lỗi {sym}: {e}")
            return {"ok": False}

async def scan_market_job(manual_chat_id=None):
    print(f"[{datetime.now().strftime('%H:%M:%S')}] Đang quét song song dữ liệu từ OKX (có bộ lọc phiên & chống trùng)...")
    all_symbols = get_okx_favorites()
    running_syms = get_running_symbols()

    # Khi quét tự động: chỉ quét các mã đang mở phiên giao dịch thực tế
    symbols = all_symbols if manual_chat_id else [s for s in all_symbols if is_symbol_tradable_now(s)]
    sem = asyncio.Semaphore(10)

    tasks = [analyze_one_symbol(sym, sem) for sym in symbols]
    results = await asyncio.gather(*tasks)

    ranking = []
    for res in results:
        if not res.get("ok"):
            continue
        score = res["score"]
        sym = res["sym"]
        sector_name = res["sector"]
        mode = res["mode"]
        close_px = res["close"]
        min_px = res["min_px"]
        max_px = res["max_px"]
        grids = res["grids"]

        ranking.append((score, sym, sector_name, mode, close_px, min_px, max_px, grids))

        # Chỉ báo tự động khi: Điểm >= 80, mã chưa mở bot trùng, và đang trong giờ giao dịch thực
        if score >= 80 and sym not in running_syms and is_symbol_tradable_now(sym):
            tp_sl = get_tp_sl_text(mode, min_px, max_px)
            r_txt = "\n".join([f"  - {r}" for r in res["reasons"]])
            msg = (f"🟢 **TÍN HIỆU MỞ BOT LƯỚI OKX**\n"
                   f"• Cặp: `{sym}` ({TIMEFRAME}) | Điểm AI: **{score}/100**\n"
                   f"• Nhóm ngành: **{sector_name}**\n"
                   f"• Chế độ: **{mode}** | Giá: `{close_px}`\n"
                   f"• Biên độ: `{min_px}` -> `{max_px}` ({grids} lưới)\n"
                   f"• Gợi ý TP / SL: {tp_sl}\n"
                   f"• Gợi ý vốn (500$): `{res['cap_advice']}`\n\nPhân tích:\n{r_txt}")
            short_sym = sym.replace("-USDT-SWAP", "")
            short_mode = next(iter(mode), "T")
            cb = f"O|{short_sym}|{short_mode}|{min_px}|{max_px}|{grids}"
            kb = [[InlineKeyboardButton("✅ Đã mở bot này trên OKX (Lưu theo dõi)", callback_data=cb)]]
            await tg_app.bot.send_message(chat_id=CHAT_ID, text=msg, parse_mode="Markdown", reply_markup=InlineKeyboardMarkup(kb))

    if manual_chat_id and ranking:
        ranking.sort(reverse=True)
        top_lines = ["🏆 **TOP 5 ĐIỂM AI CAO NHẤT HIỆN TẠI:**\n"]
        for sc, sy, sec, md, px, mn, mx, gr in ranking[:5]:
            icon = "🟢" if sc >= 80 else "🟡"
            session_tag = "" if is_symbol_tradable_now(sy) else " 💤*(Ngoài phiên)*"
            run_tag = " 📌*(Đang chạy)*" if sy in running_syms else ""
            top_lines.append(f"{icon} `{sy}` ({sec}): **{sc}/100** ({md}){session_tag}{run_tag}\n   └ Giá: `{px}` | Biên: `{mn}` - `{mx}` ({gr} lưới)")
        await tg_app.bot.send_message(chat_id=manual_chat_id, text="\n".join(top_lines), parse_mode="Markdown")

    print("✅ Hoàn tất lượt quét song song!\n")

async def button_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()
    data_str = query.data or ""
    conn = sqlite3.connect(DB_FILE)
    c = conn.cursor()

    try:
        if data_str.startswith("O|"):
            _, short_sym, short_mode, min_px, max_px, grids = data_str.split("|")
            full_sym = f"{short_sym}-USDT-SWAP"
            mode_map = {"T": "Trung tính (Neutral)", "L": "Long Grid", "S": "Short Grid"}
            full_mode = mode_map.get(short_mode, "Trung tính (Neutral)")

            c.execute("INSERT INTO active_grids (symbol, mode, min_px, max_px, grids, created_at, status) VALUES (?,?,?,?,?,?,'RUNNING')",
                      (full_sym, full_mode, float(min_px), float(max_px), int(grids), datetime.now().strftime("%Y-%m-%d %H:%M")))
            gid = c.lastrowid
            conn.commit()
            await query.edit_message_text(text=query.message.text + f"\n\n📌 ĐÃ LƯU THEO DÕI (ID #{gid}) — Đã ghim lưu trữ vĩnh viễn.")
            await sync_to_pinned_message()

        elif data_str.startswith("C|"):
            _, gid_str = data_str.split("|")
            gid = int(gid_str)
            c.execute("UPDATE active_grids SET status = 'CLOSED' WHERE id = ?", (gid,))
            conn.commit()
            await query.edit_message_text(text=f"🛑 Đã đánh dấu ĐÓNG Bot lưới #{gid}. Đã cập nhật Tin nhắn Ghim.")
            await sync_to_pinned_message()

        elif data_str == "SCAN_NOW":
            await query.edit_message_text(text="⚡ Đang quét song song 45 mã trên OKX, chỉ mất 2–3 giây...")
            await scan_market_job(manual_chat_id=query.message.chat_id)
    except Exception as e:
        print(f"Lỗi nút bấm: {e}")
    finally:
        conn.close()

async def daily_health_check():
    conn = sqlite3.connect(DB_FILE)
    bots = conn.execute("SELECT id, symbol, mode, min_px, max_px FROM active_grids WHERE status = 'RUNNING'").fetchall()
    conn.close()
    for gid, sym, mode, min_px, max_px in bots:
        try:
            sector_name, _ = get_sector_info(sym)
            raw_df = await asyncio.to_thread(fetch_okx_data, sym, TIMEFRAME)
            data = calculate_indicators(raw_df)
            pos_pct = round((data["close"] - min_px) / (max_px - min_px) * 100, 1)
            warns = []
            if pos_pct <= 10 or pos_pct >= 90: warns.append(f"Giá sát biên lưới ({pos_pct}%)")
            if data["adx"] > 28: warns.append(f"ADX tăng mạnh ({data['adx']})")
            if abs(data["rci_26"]) > 75: warns.append(f"RCI26 căng cực độ ({data['rci_26']})")

            status = "🔴 NÊN ĐÓNG BOT" if warns else "🟢 TIẾP TỤC GIỮ BOT"
            detail = "\n".join([f"  ⚠️ {w}" for w in warns]) if warns else "  ✅ Các chỉ số vẫn an toàn."
            rep = (f"📊 **BÁO CÁO HÀNG NGÀY (ID #{gid})**\n• Cặp: `{sym}` ({sector_name}) | {mode}\n"
                   f"• Khuyến nghị: **{status}**\n• Giá: `{data['close']}` (Vị trí: {pos_pct}%)\n"
                   f"• Chỉ số: ADX `{data['adx']}` | RCI26 `{data['rci_26']}`\n\nĐánh giá:\n{detail}")
            kb = [[InlineKeyboardButton("🛑 Đã đóng bot này trên OKX", callback_data=f"C|{gid}")]]
            await tg_app.bot.send_message(chat_id=CHAT_ID, text=rep, parse_mode="Markdown", reply_markup=InlineKeyboardMarkup(kb))
        except Exception as e:
            print(f"Lỗi kiểm tra #{gid}: {e}")

async def main():
    keep_alive()
    tg_app.add_handler(CommandHandler("start", start_command))
    tg_app.add_handler(CommandHandler("help", help_command))
    tg_app.add_handler(CommandHandler("status", status_command))
    tg_app.add_handler(CommandHandler("grid", grid_command))
    tg_app.add_handler(CommandHandler("list", list_symbols_command))
    tg_app.add_handler(CommandHandler("add", add_symbol_command))
    tg_app.add_handler(CallbackQueryHandler(button_callback))

    await tg_app.initialize()
    await restore_from_pinned_message()
    await sync_to_pinned_message()
    try:
        await tg_app.bot.set_my_commands([
            ("status", "Kiểm tra bot đang chạy & Quét Top 5"),
            ("grid", "Phân tích thông số 1 mã (VD: /grid GE)"),
            ("list", "Xem danh sách mã đang theo dõi"),
            ("add", "Thêm mã mới (VD: /add LLY)"),
            ("help", "Xem hướng dẫn sử dụng chi tiết")
        ])
    except Exception as e:
        print(f"Bỏ qua lỗi set menu tạm thời: {e}")

    await tg_app.start()
    await tg_app.updater.start_polling()
    scheduler.add_job(scan_market_job, 'cron', minute=1)
    scheduler.add_job(daily_health_check, 'cron', hour=8, minute=0)
    scheduler.start()
    print("🚀 AI Săn Kèo & Quản Lý Bot 24/7 (Đã kích hoạt Bộ Lọc Tinh Chọn) sẵn sàng!")
    await scan_market_job()
    while True:
        await asyncio.sleep(3600)

if __name__ == "__main__":
    asyncio.run(main())
