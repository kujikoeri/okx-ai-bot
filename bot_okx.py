import os
import json
import base64
import sqlite3
import asyncio
from datetime import datetime
from zoneinfo import ZoneInfo
from threading import Thread
from http.server import HTTPServer, BaseHTTPRequestHandler
from telegram import InlineKeyboardButton, InlineKeyboardMarkup, Update
from telegram.ext import Application, CallbackQueryHandler, CommandHandler, ContextTypes
from apscheduler.schedulers.asyncio import AsyncIOScheduler
from indicators import fetch_okx_data, calculate_indicators, evaluate_grid_signal
from okx_favorites import get_okx_favorites, add_favorites, remove_favorites

TELEGRAM_TOKEN = os.environ.get("TELEGRAM_TOKEN", "9234814913:AAF5_vnBsTTi6MzlyYBy-MBWGwIpjaZzrTA")
CHAT_ID = os.environ.get("CHAT_ID", "575685140")
DB_FILE = "okx_ai_grid.db"
TIMEFRAME = "1D"
VN_TZ = ZoneInfo("Asia/Ho_Chi_Minh")

SECTOR_MAP = {
    "BTC": ("🪙 Crypto", "50–60$ | Đòn bẩy 2.5x–3x"), "ETH": ("🪙 Crypto", "50–60$ | Đòn bẩy 2.5x–3x"),
    "SOL": ("🪙 Crypto", "50–60$ | Đòn bẩy 2.5x–3x"), "XRP": ("🪙 Crypto", "50$ | Đòn bẩy 2.5x–3x"),
    "BNB": ("🪙 Crypto", "50$ | Đòn bẩy 2.5x–3x"), "DOGE": ("🪙 Crypto", "50$ | Đòn bẩy 2x–3x"),
    "ADA": ("🪙 Crypto", "50$ | Đòn bẩy 2.5x–3x"), "AVAX": ("🪙 Crypto", "50$ | Đòn bẩy 2.5x–3x"),
    "LINK": ("🪙 Crypto", "50$ | Đòn bẩy 2.5x–3x"), "DOT": ("🪙 Crypto", "50$ | Đòn bẩy 2.5x–3x"),
    "TON": ("🪙 Crypto", "50$ | Đòn bẩy 2.5x–3x"), "SUI": ("🪙 Crypto", "50$ | Đòn bẩy 2x–3x"),
    "LTC": ("🪙 Crypto", "50$ | Đòn bẩy 2.5x–3x"), "BCH": ("🪙 Crypto", "50$ | Đòn bẩy 2.5x–3x"),
    "UNI": ("🪙 Crypto", "50$ | Đòn bẩy 2.5x–3x"), "AAVE": ("🪙 Crypto", "50$ | Đòn bẩy 2.5x–3x"),
    "XAU": ("🥇 Vàng / Chỉ số", "50–60$ | Đòn bẩy 3x"), "XAG": ("🥇 Vàng / Chỉ số", "50$ | Đòn bẩy 3x"),
    "CL": ("🥇 Vàng / Hàng hóa", "50$ | Đòn bẩy 2x–3x"), "US500": ("🥇 Vàng / Chỉ số", "50–60$ | Đòn bẩy 3x"),
    "USTEC": ("🥇 Vàng / Chỉ số", "50–60$ | Đòn bẩy 3x"), "NVDA": ("💻 Công nghệ / Bán dẫn", "50$ | Đòn bẩy 2x"),
    "AAPL": ("💻 Công nghệ / Bán dẫn", "50$ | Đòn bẩy 2x"), "MSFT": ("💻 Công nghệ / Bán dẫn", "50$ | Đòn bẩy 2x"),
    "GOOGL": ("💻 Công nghệ / Bán dẫn", "50$ | Đòn bẩy 2x"), "AMZN": ("💻 Công nghệ / Bán dẫn", "50$ | Đòn bẩy 2x"),
    "META": ("💻 Công nghệ / Bán dẫn", "50$ | Đòn bẩy 2x"), "TSLA": ("💻 Công nghệ / Bán dẫn", "50$ | Đòn bẩy 2x"),
    "AMD": ("💻 Công nghệ / Bán dẫn", "50$ | Đòn bẩy 2x"), "NFLX": ("💻 Công nghệ / Bán dẫn", "50$ | Đòn bẩy 2x"),
    "PLTR": ("💻 Công nghệ / Bán dẫn", "50$ | Đòn bẩy 2x"), "COIN": ("🏦 Tài chính", "50$ | Đòn bẩy 2x"),
    "JPM": ("🏦 Tài chính", "50$ | Đòn bẩy 2x"), "GS": ("🏦 Tài chính", "50$ | Đòn bẩy 2x"),
    "HOOD": ("🏦 Tài chính", "50$ | Đòn bẩy 2x"), "V": ("🏦 Tài chính", "50$ | Đòn bẩy 2x"),
    "GE": ("🏭 Công nghiệp & Bán lẻ", "50$ | Đòn bẩy 2x"), "BA": ("🏭 Công nghiệp & Bán lẻ", "50$ | Đòn bẩy 2x"),
    "WMT": ("🏭 Công nghiệp & Bán lẻ", "50$ | Đòn bẩy 2x"), "COST": ("🏭 Công nghiệp & Bán lẻ", "50$ | Đòn bẩy 2x"),
    "NKE": ("🏭 Công nghiệp & Bán lẻ", "50$ | Đòn bẩy 2x"), "LLY": ("💊 Y tế & Dược phẩm", "50$ | Đòn bẩy 2x"),
    "UNH": ("💊 Y tế & Dược phẩm", "50$ | Đòn bẩy 2x"), "JNJ": ("💊 Y tế & Dược phẩm", "50$ | Đòn bẩy 2x"),
    "PFE": ("💊 Y tế & Dược phẩm", "50$ | Đòn bẩy 2x"), "MRK": ("💊 Y tế & Dược phẩm", "50$ | Đòn bẩy 2x"),
    "ISRG": ("💊 Y tế & Dược phẩm", "50$ | Đòn bẩy 2x"),
}

def _fmt_px(x: float) -> float:
    return round(float(x), 8)

def get_sector_info(symbol: str) -> tuple:
    base = symbol.replace("-USDT-SWAP", "").upper()
    return SECTOR_MAP.get(base, ("🌐 Tài sản khác", "50$ | Đòn bẩy 2x"))

def get_tp_sl_text(mode: str, min_px: float, max_px: float) -> str:
    sl_low, sl_high = _fmt_px(min_px * 0.978), _fmt_px(max_px * 1.022)
    if mode == "Long Grid":
        return f"TP Trên `{_fmt_px(max_px)}` (hoặc Trailing Up) | SL Dưới `{sl_low}`"
    elif mode == "Short Grid":
        return f"TP Dưới `{_fmt_px(min_px)}` | SL Trên `{sl_high}`"
    return f"TP lời biên độ | SL Dưới `{sl_low}` / SL Trên `{sl_high}`"

tg_app = Application.builder().token(TELEGRAM_TOKEN).build()
scheduler = AsyncIOScheduler(timezone="Asia/Ho_Chi_Minh")

async def sync_to_pinned_message():
    try:
        conn = sqlite3.connect(DB_FILE)
        bots = conn.execute("SELECT id, symbol, mode, min_px, max_px, grids, created_at FROM active_grids WHERE status = 'RUNNING'").fetchall()
        conn.close()

        bot_info = await tg_app.bot.get_me()
        lines = ["📌 <b>BẢNG THEO DÕI BOT LƯỚI OKX (ĐA KHUNG)</b>\n"]
        raw_data = []
        if not bots:
            lines.append("📭 <i>Hiện chưa có bot nào đang mở.</i>")
        else:
            for gid, sym, mode, min_px, max_px, grids, created_at in bots:
                sec, _ = get_sector_info(sym)
                short_sym = sym.replace("-USDT-SWAP", "")
                deep_link = f"https://t.me/{bot_info.username}?start=bot_{gid}"
                lines.append(
                    f'🔹 <a href="{deep_link}"><b>#{gid} • {short_sym}</b></a> ({sec})\n'
                    f"   └ {mode} | Biên: <code>{min_px}</code> ➔ <code>{max_px}</code> ({grids} lưới)"
                )
                raw_data.append({"id": gid, "s": sym, "m": mode, "mn": min_px, "mx": max_px, "g": grids, "t": created_at})

        encoded = base64.urlsafe_b64encode(json.dumps(raw_data, ensure_ascii=False).encode("utf-8")).decode("ascii")
        lines.append(f'<a href="https://okx.sync#{encoded}">&#8203;</a>')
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
        if pinned and pinned.entities:
            for ent in pinned.entities:
                if ent.url and ent.url.startswith("https://okx.sync#"):
                    _, encoded = ent.url.split("#", 1)
                    items = json.loads(base64.urlsafe_b64decode(encoded.encode("ascii")).decode("utf-8"))
                    if items:
                        conn = sqlite3.connect(DB_FILE)
                        conn.execute("DELETE FROM active_grids")
                        for it in items:
                            conn.execute("INSERT INTO active_grids (id, symbol, mode, min_px, max_px, grids, created_at, status) VALUES (?,?,?,?,?,?,?,'RUNNING')",
                                         (it["id"], it["s"], it["m"], it["mn"], it["mx"], it["g"], it["t"]))
                        conn.commit(); conn.close()
                        print(f"✅ Đã khôi phục {len(items)} bot đang chạy từ Tin nhắn Ghim!")
                    return
    except Exception as e:
        print(f"Không có dữ liệu khôi phục từ tin nhắn ghim: {e}")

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
    conn.execute('''CREATE TABLE IF NOT EXISTS active_grids (
                    id INTEGER PRIMARY KEY AUTOINCREMENT, symbol TEXT, mode TEXT,
                    min_px REAL, max_px REAL, grids INTEGER, created_at TEXT, status TEXT)''')
    conn.commit(); conn.close()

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
                return await update.message.reply_text(f"⚠️ Không tìm thấy thông tin Bot #{gid}.")
            gid, sym, mode, min_px, max_px, grids, created_at, status = row
            data = calculate_indicators(await asyncio.to_thread(fetch_okx_data, sym, TIMEFRAME))
            pos_pct = round((data["close"] - min_px) / (max_px - min_px) * 100, 1)
            info = (f"🔹 **CHI TIẾT BOT #{gid} — `{sym}`** ({get_sector_info(sym)[0]})\n• Trạng thái: **{status}** | {mode} ({grids} lưới)\n"
                    f"• Biên độ: `{min_px}` ➔ `{max_px}` (Giá: `{data['close']}` | Vị trí: **{pos_pct}%**)\n"
                    f"• 1D EMA12/25: `{data['ema12']}`/`{data['ema25']}` | PDI/MDI: `{data['pdi']}`/`{data['mdi']}` | ADX: `{data['adx']}`")
            kb = [[InlineKeyboardButton(f"🛑 Đánh dấu đã đóng Bot #{gid}", callback_data=f"C|{gid}")]] if status == "RUNNING" else []
            return await update.message.reply_text(info, parse_mode="Markdown", reply_markup=InlineKeyboardMarkup(kb) if kb else None)
        except Exception as e:
            return await update.message.reply_text(f"⚠️ Lỗi tải chi tiết Bot: {e}")
    await help_command(update, context)

async def help_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    txt = ("📖 **TRỢ LÝ BOT LƯỚI ĐA KHUNG (`1W - 3D - 1D`)**\n\n"
           "• `/status` — Xem bot đang chạy & Quét Top 5 Đa khung.\n"
           "• `/grid <MÃ>` — Phân tích `1W - 3D - 1D` cho 1 mã (VD: `/grid BTC`).\n"
           "• `/add <MÃ1> <MÃ2>...` — Thêm nhiều mã (VD: `/add NVDA META XAU`).\n"
           "• `/remove <MÃ1> <MÃ2>...` — Xóa bớt mã (VD: `/remove SOL`).\n"
           "• `/list` — Xem toàn bộ danh sách mã đang tự động quét.")
    await update.message.reply_text(txt, parse_mode="Markdown")

async def status_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    conn = sqlite3.connect(DB_FILE)
    bots = conn.execute("SELECT id, symbol, mode, min_px, max_px, grids, created_at FROM active_grids WHERE status = 'RUNNING'").fetchall()
    conn.close()
    if not bots:
        kb = [[InlineKeyboardButton("⚡ Quét Đa khung (1W-3D-1D) ngay", callback_data="SCAN_NOW")]]
        return await update.message.reply_text("📭 **CHƯA CÓ BOT NÀO ĐANG THEO DÕI.**", parse_mode="Markdown", reply_markup=InlineKeyboardMarkup(kb))

    await update.message.reply_text(f"📋 **DANH SÁCH {len(bots)} BOT ĐANG THEO DÕI:**", parse_mode="Markdown")
    for gid, sym, mode, min_px, max_px, grids, created_at in bots:
        try:
            data = calculate_indicators(await asyncio.to_thread(fetch_okx_data, sym, TIMEFRAME))
            pos_pct = round((data["close"] - min_px) / (max_px - min_px) * 100, 1)
            info = (f"🔹 **Bot #{gid} — `{sym}`** ({get_sector_info(sym)[0]})\n• {mode} ({grids} lưới): `{min_px}` ➔ `{max_px}`\n"
                    f"• Giá: `{data['close']}` (Vị trí: **{pos_pct}%**) | EMA12/25: `{data['ema12']}`/`{data['ema25']}` | ADX 1D: `{data['adx']}`")
            kb = [[InlineKeyboardButton(f"🛑 Đánh dấu đã đóng Bot #{gid}", callback_data=f"C|{gid}")]]
            await update.message.reply_text(info, parse_mode="Markdown", reply_markup=InlineKeyboardMarkup(kb))
        except Exception as e:
            await update.message.reply_text(f"⚠️ Lỗi tải Bot #{gid} ({sym}): {e}")
    await update.message.reply_text("Quét tìm cơ hội mới?", reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("⚡ Quét Đa khung ngay", callback_data="SCAN_NOW")]]))

async def grid_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    first_arg = next(iter(context.args or []), "")
    if not first_arg:
        return await update.message.reply_text("⚠️ Nhập tên mã. Ví dụ: `/grid BTC`", parse_mode="Markdown")
    raw_sym = first_arg.upper().strip()
    sym = raw_sym if raw_sym.endswith("-USDT-SWAP") else f"{raw_sym}-USDT-SWAP"
    sector_name, cap_advice = get_sector_info(sym)

    wait_msg = await update.message.reply_text(f"⏳ Đang phân tích Đa khung `1W - 3D - 1D` cho `{sym}`...", parse_mode="Markdown")
    try:
        raw_1d, raw_3d, raw_1w = await asyncio.gather(
            asyncio.to_thread(fetch_okx_data, sym, "1D", 120),
            asyncio.to_thread(fetch_okx_data, sym, "3D", 100),
            asyncio.to_thread(fetch_okx_data, sym, "1W", 100),
        )
        data = calculate_indicators(raw_1d, raw_3d, raw_1w)
        score, mode, min_px, max_px, grids, reasons = evaluate_grid_signal(data)
        step_pct = round(((max_px - min_px) / data["close"] * 100) / grids, 2)
        r_txt = "\n".join([f"  - {r}" for r in reasons])

        msg = (f"🎯 **PHÂN TÍCH ĐA KHUNG (`1W - 3D - 1D`)**\n• Cặp: `{sym}` | Điểm: **{score}/100** ({sector_name})\n"
               f"• Chế độ: **{mode}** | Giá: `{data['close']}`\n• Biên độ: `{min_px}` ➔ `{max_px}` ({grids} lưới | bước `{step_pct}%`)\n"
               f"• 1D EMA12/25: `{data['ema12']}`/`{data['ema25']}` | PDI/MDI: `{data['pdi']}`/`{data['mdi']}` | ADX: `{data['adx']}`\n"
               f"• Gợi ý TP/SL: {get_tp_sl_text(mode, min_px, max_px)}\n• Vốn gợi ý: `{cap_advice}`\n\nPhân tích:\n{r_txt}")
        cb = f"O|{sym.replace('-USDT-SWAP', '')}|{next(iter(mode), 'T')}|{min_px}|{max_px}|{grids}"
        await wait_msg.edit_text(text=msg, parse_mode="Markdown", reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("✅ Đã mở bot này trên OKX (Lưu theo dõi)", callback_data=cb)]]))
    except Exception as e:
        await wait_msg.edit_text(text=f"❌ Lỗi dữ liệu `{sym}`: {e}", parse_mode="Markdown")

async def add_symbol_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not context.args:
        return await update.message.reply_text("⚠️ Cú pháp: `/add NVDA META XAU`", parse_mode="Markdown")
    added, existed = add_favorites(context.args)
    lines = []
    if added:
        lines.append(f"✅ **Đã thêm:** {', '.join(f'`{s}` ({get_sector_info(s)[0]})' for s in added)}")
    if existed:
        lines.append(f"ℹ️ **Đã có sẵn:** {', '.join(f'`{s}`' for s in existed)}")
    await update.message.reply_text("\n".join(lines), parse_mode="Markdown")

async def remove_symbol_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not context.args:
        return await update.message.reply_text("⚠️ Cú pháp: `/remove SOL ETH`", parse_mode="Markdown")
    removed, not_found = remove_favorites(context.args)
    lines = []
    if removed:
        lines.append(f"🗑️ **Đã xóa khỏi danh sách:** {', '.join(f'`{s}`' for s in removed)}")
    if not_found:
        lines.append(f"⚠️ **Không tìm thấy:** {', '.join(f'`{s}`' for s in not_found)}")
    await update.message.reply_text("\n".join(lines), parse_mode="Markdown")

async def list_symbols_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    symbols = get_okx_favorites()
    lines = [f"• `{s}` — {get_sector_info(s)[0]}" for s in symbols]
    await update.message.reply_text(f"📋 **DANH SÁCH {len(symbols)} MÃ ĐANG QUÉT:**\n\n" + "\n".join(lines), parse_mode="Markdown")

def get_running_symbols() -> set:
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
            raw_1d, raw_3d, raw_1w = await asyncio.gather(
                asyncio.to_thread(fetch_okx_data, sym, "1D", 120),
                asyncio.to_thread(fetch_okx_data, sym, "3D", 100),
                asyncio.to_thread(fetch_okx_data, sym, "1W", 100),
            )
            data = calculate_indicators(raw_1d, raw_3d, raw_1w)
            score, mode, min_px, max_px, grids, reasons = evaluate_grid_signal(data)
            step_pct = round(((max_px - min_px) / data["close"] * 100) / grids, 2)
            return {"ok": True, "score": score, "sym": sym, "sector": sector_name, "cap_advice": cap_advice,
                    "mode": mode, "close": data["close"], "min_px": min_px, "max_px": max_px,
                    "grids": grids, "step_pct": step_pct, "reasons": reasons, "data": data}
        except Exception as e:
            print(f"Lỗi {sym}: {e}")
            return {"ok": False}

async def scan_market_job(manual_chat_id=None):
    print(f"[{datetime.now().strftime('%H:%M:%S')}] Đang quét Đa khung (1W-3D-1D) từ OKX...")
    symbols = get_okx_favorites()
    running_syms = get_running_symbols()
    results = await asyncio.gather(*[analyze_one_symbol(sym, asyncio.Semaphore(5)) for sym in symbols])

    ranking = []
    for res in results:
        if not res.get("ok"):
            continue
        score, sym, mode, d = res["score"], res["sym"], res["mode"], res["data"]
        ranking.append((score, sym, res["sector"], mode, res["close"], res["min_px"], res["max_px"], res["grids"]))

        if score >= 85 and sym not in running_syms:
            r_txt = "\n".join([f"  - {r}" for r in res["reasons"]])
            msg = (f"🟢 **TÍN HIỆU MỞ BOT ĐA KHUNG (`1W-3D-1D`)**\n• Cặp: `{sym}` | Điểm: **{score}/100** ({res['sector']})\n"
                   f"• Chế độ: **{mode}** | Giá: `{res['close']}`\n• Biên độ: `{res['min_px']}` -> `{res['max_px']}` ({res['grids']} lưới)\n"
                   f"• 1D EMA12/25: `{d['ema12']}`/`{d['ema25']}` | PDI/MDI: `{d['pdi']}`/`{d['mdi']}` | ADX: `{d['adx']}`\n"
                   f"• Vốn gợi ý: `{res['cap_advice']}`\n\nPhân tích:\n{r_txt}")
            cb = f"O|{sym.replace('-USDT-SWAP', '')}|{next(iter(mode), 'T')}|{res['min_px']}|{res['max_px']}|{res['grids']}"
            await tg_app.bot.send_message(chat_id=CHAT_ID, text=msg, parse_mode="Markdown", reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("✅ Đã mở bot này trên OKX (Lưu theo dõi)", callback_data=cb)]]))

    if manual_chat_id and ranking:
        ranking.sort(reverse=True)
        top_lines = ["🏆 **TOP 5 ĐIỂM ĐA KHUNG (`1W - 3D - 1D`):**\n"]
        for sc, sy, sec, md, px, mn, mx, gr in ranking[:5]:
            icon = "🟢" if sc >= 80 else "🟡"
            run_tag = " 📌*(Đang chạy)*" if sy in running_syms else ""
            top_lines.append(f"{icon} `{sy}` ({sec}): **{sc}/100** ({md}){run_tag}\n   └ Giá: `{px}` | Biên: `{mn}` - `{mx}` ({gr} lưới)")
        await tg_app.bot.send_message(chat_id=manual_chat_id, text="\n".join(top_lines), parse_mode="Markdown")

async def button_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query; await query.answer()
    data_str = query.data or ""
    conn = sqlite3.connect(DB_FILE); c = conn.cursor()
    try:
        if data_str.startswith("O|"):
            _, short_sym, short_mode, min_px, max_px, grids = data_str.split("|")
            full_mode = {"T": "Trung tính (Neutral)", "L": "Long Grid", "S": "Short Grid"}.get(short_mode, "Trung tính (Neutral)")
            c.execute("INSERT INTO active_grids (symbol, mode, min_px, max_px, grids, created_at, status) VALUES (?,?,?,?,?,?,'RUNNING')",
                      (f"{short_sym}-USDT-SWAP", full_mode, float(min_px), float(max_px), int(grids), datetime.now().strftime("%Y-%m-%d %H:%M")))
            gid = c.lastrowid; conn.commit()
            await query.edit_message_text(text=query.message.text + f"\n\n📌 ĐÃ LƯU THEO DÕI (ID #{gid}) — Đã ghim lưu trữ.")
            await sync_to_pinned_message()
        elif data_str.startswith("C|"):
            gid = int(data_str.split("|")[1])
            c.execute("UPDATE active_grids SET status = 'CLOSED' WHERE id = ?", (gid,)); conn.commit()
            await query.edit_message_text(text=f"🛑 Đã đánh dấu ĐÓNG Bot lưới #{gid}. Đã cập nhật Tin nhắn Ghim.")
            await sync_to_pinned_message()
        elif data_str == "SCAN_NOW":
            await query.edit_message_text(text="⚡ Đang quét Đa khung (1W - 3D - 1D) toàn bộ danh sách...")
            await scan_market_job(manual_chat_id=query.message.chat_id)
    finally:
        conn.close()

async def daily_health_check():
    conn = sqlite3.connect(DB_FILE)
    bots = conn.execute("SELECT id, symbol, mode, min_px, max_px FROM active_grids WHERE status = 'RUNNING'").fetchall()
    conn.close()
    for gid, sym, mode, min_px, max_px in bots:
        try:
            data = calculate_indicators(await asyncio.to_thread(fetch_okx_data, sym, TIMEFRAME))
            pos_pct = round((data["close"] - min_px) / (max_px - min_px) * 100, 1)
            warns = []
            if mode == "Long Grid" and data["close"] < data["ema25"] and data["mdi"] > data["pdi"] and data["hist"] < 0:
                warns.append(f"🚨 EARLY EXIT LONG: Giá thủng EMA25 ({data['ema25']}) + MDI cắt lên PDI!")
            elif mode == "Short Grid" and data["close"] > data["ema25"] and data["pdi"] > data["mdi"] and data["hist"] > 0:
                warns.append(f"🚨 EARLY EXIT SHORT: Giá vượt EMA25 ({data['ema25']}) + PDI cắt lên MDI!")
            elif mode.startswith("Trung") and data["adx"] > 25:
                warns.append(f"⚠️ SÓNG MẠNH (ADX 1D = {data['adx']}): Cân nhắc đóng Bot Neutral!")
            if data["d1"]["adx"] > 40 and data["d1"]["adx"] < data["d1"]["prev_adx"]:
                warns.append(f"💰 CHỐT LỜI LƯỚI: ADX đạt đỉnh ({data['adx']}) và đang quay đầu giảm!")

            status = "🔴 NÊN ĐÓNG BOT" if warns else "🟢 TIẾP TỤC GIỮ BOT"
            detail = "\n".join([f"  {w}" for w in warns]) if warns else "  ✅ Cấu trúc EMA12/25 & DMI khung 1D vẫn an toàn."
            rep = (f"📊 **BÁO CÁO THOÁT LỆNH SỚM (ID #{gid})**\n• Cặp: `{sym}` | {mode} | **{status}**\n"
                   f"• Giá: `{data['close']}` (Vị trí: {pos_pct}%) | EMA25: `{data['ema25']}` | ADX: `{data['adx']}`\n\nĐánh giá:\n{detail}")
            await tg_app.bot.send_message(chat_id=CHAT_ID, text=rep, parse_mode="Markdown", reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("🛑 Đã đóng bot này trên OKX", callback_data=f"C|{gid}")]]))
        except Exception as e:
            print(f"Lỗi kiểm tra #{gid}: {e}")

async def main():
    keep_alive()
    cmds = [
        ("start", start_command), ("help", help_command), ("status", status_command),
        ("grid", grid_command), ("list", list_symbols_command),
        ("add", add_symbol_command), ("remove", remove_symbol_command)
    ]
    for cmd, fn in cmds:
        tg_app.add_handler(CommandHandler(cmd, fn))
    tg_app.add_handler(CallbackQueryHandler(button_callback))

    await tg_app.initialize(); await restore_from_pinned_message(); await sync_to_pinned_message()
    try:
        await tg_app.bot.set_my_commands([
            ("status", "Kiểm tra bot đang chạy & Quét Top 5"),
            ("grid", "Phân tích Đa khung 1 mã (VD: /grid BTC)"),
            ("add", "Thêm nhiều mã (VD: /add NVDA META XAU)"),
            ("remove", "Xóa bớt mã (VD: /remove SOL)"),
            ("list", "Xem danh sách mã đang theo dõi"),
            ("help", "Xem hướng dẫn sử dụng")
        ])
    except Exception:
        pass

    await tg_app.start(); await tg_app.updater.start_polling()
    scheduler.add_job(scan_market_job, 'cron', hour=7, minute=3)
    scheduler.add_job(daily_health_check, 'cron', hour=7, minute=5)
    scheduler.start()
    print("🚀 AI Bot Lưới Đa Khung (1W - 3D - 1D) đã sẵn sàng!")
    await scan_market_job()
    while True:
        await asyncio.sleep(3600)

if __name__ == "__main__":
    asyncio.run(main())
