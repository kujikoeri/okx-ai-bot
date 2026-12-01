import os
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

TELEGRAM_TOKEN = os.environ.get("TELEGRAM_TOKEN", "")
CHAT_ID = os.environ.get("CHAT_ID", "")
DB_FILE = "okx_ai_grid.db"
TIMEFRAME = "1H"

tg_app = Application.builder().token(TELEGRAM_TOKEN).build()
scheduler = AsyncIOScheduler(timezone="Asia/Ho_Chi_Minh")

class HealthHandler(BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200)
        self.end_headers()
        self.wfile.write(b"OKX AI Grid Advisor is running 24/7!")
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

async def help_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    help_text = (
        "📖 **HƯỚNG DẪN SỬ DỤNG TRỢ LÝ AI BOT LƯỚI OKX**\n\n"
        "1️⃣ **Các lệnh điều khiển nhanh:**\n"
        "• `/status` — Xem danh sách bot đang theo dõi & bấm nút quét nhanh Top 5 thị trường.\n"
        "• `/grid <MÃ>` — Phân tích & lấy thông số biên độ cho 1 mã bất kỳ ngay lập tức (Ví dụ: `/grid GE`, `/grid XAU`, `/grid ETH`).\n"
        "• `/list` — Xem toàn bộ danh sách các mã AI đang tự động quét.\n"
        "• `/add <MÃ>` — Thêm nhanh một mã mới vào danh sách quét (Ví dụ: `/add NVDA`).\n"
        "• `/help` — Hiển thị lại bảng hướng dẫn này.\n\n"
        "2️⃣ **Lịch trình tự động 24/7:**\n"
        "• **Mỗi đầu giờ (phút thứ 01):** AI tự quét toàn bộ danh mục. Nếu có kèo đạt **≥ 75 điểm (🟢)**, bot sẽ tự gửi thông số kèm nút lưu theo dõi.\n"
        "• **08:00 sáng hàng ngày:** Tự động kiểm tra sức khỏe các bot bạn đã lưu theo dõi và khuyến nghị nên giữ hay đóng bot.\n\n"
        "3️⃣ **Quy tắc quản lý rủi ro khuyên dùng:**\n"
        "• Ưu tiên đòn bẩy thấp **2x – 3x** để đảm bảo an toàn biên độ.\n"
        "• Khi mở bot trên app OKX, hãy bấm nút **✅ Đã mở bot này trên OKX** trong tin nhắn Telegram để AI bắt đầu giám sát hàng ngày."
    )
    await update.message.reply_text(help_text, parse_mode="Markdown")

async def status_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    conn = sqlite3.connect(DB_FILE)
    bots = conn.execute("SELECT id, symbol, mode, min_px, max_px, grids, created_at FROM active_grids WHERE status = 'RUNNING'").fetchall()
    conn.close()

    if not bots:
        msg = "📭 **HIỆN KHÔNG CÓ BOT LƯỚI NÀO ĐANG THEO DÕI.**\n\nBấm nút bên dưới để AI quét tìm kèo mới ngay:"
        kb = [[InlineKeyboardButton("🔍 Quét nhanh thị trường ngay", callback_data="SCAN_NOW")]]
        await update.message.reply_text(msg, parse_mode="Markdown", reply_markup=InlineKeyboardMarkup(kb))
        return

    await update.message.reply_text(f"📋 **DANH SÁCH {len(bots)} BOT LƯỚI ĐANG THEO DÕI:**", parse_mode="Markdown")
    for gid, sym, mode, min_px, max_px, grids, created_at in bots:
        try:
            data = calculate_indicators(fetch_okx_data(sym, bar=TIMEFRAME))
            pos_pct = round((data["close"] - min_px) / (max_px - min_px) * 100, 1)
            info = (f"🔹 **Bot #{gid} — `{sym}`**\n"
                    f"• Chế độ: {mode} ({grids} lưới)\n"
                    f"• Biên độ: `{min_px}` ➔ `{max_px}`\n"
                    f"• Giá hiện tại: `{data['close']}` (Vị trí: **{pos_pct}%**)\n"
                    f"• Chỉ số: ADX `{data['adx']}` | RCI26 `{data['rci_26']}`\n"
                    f"• Mở lúc: {created_at}")
            kb = [[InlineKeyboardButton(f"🛑 Đánh dấu đã đóng Bot #{gid}", callback_data=f"C|{gid}")]]
            await update.message.reply_text(info, parse_mode="Markdown", reply_markup=InlineKeyboardMarkup(kb))
        except Exception as e:
            await update.message.reply_text(f"⚠️ Lỗi tải dữ liệu Bot #{gid} ({sym}): {e}")

    kb_scan = [[InlineKeyboardButton("🔍 Quét nhanh thị trường ngay", callback_data="SCAN_NOW")]]
    await update.message.reply_text("Kiểm tra cơ hội mới ngay lúc này?", reply_markup=InlineKeyboardMarkup(kb_scan))

async def grid_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not context.args:
        await update.message.reply_text("⚠️ Vui lòng nhập tên mã. Ví dụ: `/grid GE` hoặc `/grid XAU`", parse_mode="Markdown")
        return

    raw_sym = context.args[0].upper().strip()
    sym = raw_sym if raw_sym.endswith("-USDT-SWAP") else f"{raw_sym}-USDT-SWAP"

    wait_msg = await update.message.reply_text(f"⏳ Đang phân tích thông số lưới cho `{sym}`...", parse_mode="Markdown")
    try:
        data = calculate_indicators(fetch_okx_data(sym, bar=TIMEFRAME))
        score, mode, min_px, max_px, grids, reasons = evaluate_grid_signal(data)
        r_txt = "\n".join([f"  - {r}" for r in reasons])

        msg = (f"🎯 **THÔNG SỐ LƯỚI GỢI Ý**\n"
               f"• Cặp: `{sym}` ({TIMEFRAME}) | Điểm AI: **{score}/100**\n"
               f"• Chế độ: **{mode}** | Giá: `{data['close']}`\n"
               f"• Giá thấp nhất: `{round(min_px, 4)}`\n"
               f"• Giá cao nhất: `{round(max_px, 4)}`\n"
               f"• Số lưới: `{grids}` | Khuyên dùng: Đòn bẩy `2x–3x`\n\nPhân tích:\n{r_txt}")

        short_sym = sym.replace("-USDT-SWAP", "")
        short_mode = mode[0]
        cb = f"O|{short_sym}|{short_mode}|{round(min_px, 4)}|{round(max_px, 4)}|{grids}"
        kb = [[InlineKeyboardButton("✅ Đã mở bot này trên OKX (Lưu theo dõi)", callback_data=cb)]]

        await wait_msg.edit_text(text=msg, parse_mode="Markdown", reply_markup=InlineKeyboardMarkup(kb))
    except Exception as e:
        await wait_msg.edit_text(text=f"❌ Không tìm thấy mã `{sym}` hoặc lỗi dữ liệu OKX: {e}", parse_mode="Markdown")

async def add_symbol_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not context.args:
        await update.message.reply_text("⚠️ Nhập tên mã cần thêm. Ví dụ: `/add NVDA`", parse_mode="Markdown")
        return
    raw_sym = context.args[0].upper().strip()
    sym = raw_sym if raw_sym.endswith("-USDT-SWAP") else f"{raw_sym}-USDT-SWAP"
    
    current = get_okx_favorites()
    if sym in current:
        await update.message.reply_text(f"ℹ️ Mã `{sym}` đã có sẵn trong danh sách theo dõi.", parse_mode="Markdown")
        return
        
    with open("favorites.txt", "a", encoding="utf-8") as f:
        f.write(f"\n{sym}")
    await update.message.reply_text(f"✅ Đã thêm `{sym}` vào danh sách quét tự động!\n*(Lưu ý: Để lưu vĩnh viễn qua các lần Render khởi động lại, hãy cập nhật thêm vào `favorites.txt` trên GitHub)*.", parse_mode="Markdown")

async def list_symbols_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    symbols = get_okx_favorites()
    formatted = "\n".join([f"• `{s}`" for s in symbols])
    await update.message.reply_text(f"📋 **DANH SÁCH {len(symbols)} MÃ ĐANG QUÉT TỰ ĐỘNG:**\n\n{formatted}", parse_mode="Markdown")
async def scan_market_job(manual_chat_id=None):
    print(f"[{datetime.now().strftime('%H:%M:%S')}] Đang quét dữ liệu từ OKX...")
    symbols = get_okx_favorites()
    ranking = []

    for sym in symbols:
        try:
            data = calculate_indicators(fetch_okx_data(sym, bar=TIMEFRAME))
            score, mode, min_px, max_px, grids, reasons = evaluate_grid_signal(data)
            ranking.append((score, sym, mode, data["close"], round(min_px, 4), round(max_px, 4), grids))

            if score >= 75:
                r_txt = "\n".join([f"  - {r}" for r in reasons])
                msg = (f"🟢 **TÍN HIỆU MỞ BOT LƯỚI OKX**\n"
                       f"• Cặp: `{sym}` ({TIMEFRAME}) | Điểm AI: **{score}/100**\n"
                       f"• Chế độ: **{mode}** | Giá: `{data['close']}`\n"
                       f"• Biên độ: `{round(min_px, 4)}` -> `{round(max_px, 4)}` ({grids} lưới)\n"
                       f"• Đòn bẩy khuyên dùng: `2x–3x`\n\nPhân tích:\n{r_txt}")
                short_sym = sym.replace("-USDT-SWAP", "")
                short_mode = mode[0]
                cb = f"O|{short_sym}|{short_mode}|{round(min_px, 4)}|{round(max_px, 4)}|{grids}"
                kb = [[InlineKeyboardButton("✅ Đã mở bot này trên OKX (Lưu theo dõi)", callback_data=cb)]]
                await tg_app.bot.send_message(chat_id=CHAT_ID, text=msg, parse_mode="Markdown", reply_markup=InlineKeyboardMarkup(kb))
            await asyncio.sleep(0.1)
        except Exception as e:
            print(f"Lỗi {sym}: {e}")

    if manual_chat_id and ranking:
        ranking.sort(key=lambda x: x[0], reverse=True)
        top_lines = ["🏆 **TOP 5 ĐIỂM AI CAO NHẤT HIỆN TẠI:**\n"]
        for sc, sy, md, px, mn, mx, gr in ranking[:5]:
            icon = "🟢" if sc >= 75 else "🟡"
            top_lines.append(f"{icon} `{sy}`: **{sc}/100** ({md})\n   └ Giá: `{px}` | Biên: `{mn}` - `{mx}` ({gr} lưới)")
        await tg_app.bot.send_message(chat_id=manual_chat_id, text="\n".join(top_lines), parse_mode="Markdown")

    print("✅ Hoàn tất lượt quét!\n")

async def button_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()
    parts = query.data.split("|")
    conn = sqlite3.connect(DB_FILE)
    c = conn.cursor()

    try:
        if parts[0] == "O":
            _, short_sym, short_mode, min_px, max_px, grids = parts
            full_sym = f"{short_sym}-USDT-SWAP"
            mode_map = {"T": "Trung tính (Neutral)", "L": "Long Grid", "S": "Short Grid"}
            full_mode = mode_map.get(short_mode, "Trung tính (Neutral)")

            c.execute("INSERT INTO active_grids (symbol, mode, min_px, max_px, grids, created_at, status) VALUES (?,?,?,?,?,?,'RUNNING')",
                      (full_sym, full_mode, float(min_px), float(max_px), int(grids), datetime.now().strftime("%Y-%m-%d %H:%M")))
            gid = c.lastrowid
            conn.commit()
            await query.edit_message_text(text=query.message.text + f"\n\n📌 ĐÃ LƯU THEO DÕI (ID #{gid}) — Sẽ báo cáo sức khỏe lúc 08:00 sáng hàng ngày.")

        elif parts[0] == "C":
            gid = int(parts[1])
            c.execute("UPDATE active_grids SET status = 'CLOSED' WHERE id = ?", (gid,))
            conn.commit()
            await query.edit_message_text(text=f"🛑 Đã đánh dấu ĐÓNG Bot lưới #{gid}. Ngừng theo dõi.")

        elif parts[0] == "SCAN_NOW":
            await query.edit_message_text(text="⏳ Đang quét dữ liệu trực tiếp từ OKX, vui lòng chờ khoảng 5 giây...")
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
            data = calculate_indicators(fetch_okx_data(sym, bar=TIMEFRAME))
            pos_pct = round((data["close"] - min_px) / (max_px - min_px) * 100, 1)
            warns = []
            if pos_pct <= 10 or pos_pct >= 90: warns.append(f"Giá sát biên lưới ({pos_pct}%)")
            if data["adx"] > 28: warns.append(f"ADX tăng mạnh ({data['adx']})")
            if abs(data["rci_26"]) > 75: warns.append(f"RCI26 căng cực độ ({data['rci_26']})")

            status = "🔴 NÊN ĐÓNG BOT" if warns else "🟢 TIẾP TỤC GIỮ BOT"
            detail = "\n".join([f"  ⚠️ {w}" for w in warns]) if warns else "  ✅ Các chỉ số vẫn an toàn."
            rep = (f"📊 **BÁO CÁO HÀNG NGÀY (ID #{gid})**\n• Cặp: `{sym}` ({mode})\n"
                   f"• Khuyến nghị: **{status}**\n• Giá: `{data['close']}` (Vị trí: {pos_pct}%)\n"
                   f"• Chỉ số: ADX `{data['adx']}` | RCI26 `{data['rci_26']}`\n\nĐánh giá:\n{detail}")
            kb = [[InlineKeyboardButton("🛑 Đã đóng bot này trên OKX", callback_data=f"C|{gid}")]]
            await tg_app.bot.send_message(chat_id=CHAT_ID, text=rep, parse_mode="Markdown", reply_markup=InlineKeyboardMarkup(kb))
        except Exception as e:
            print(f"Lỗi kiểm tra #{gid}: {e}")

async def main():
    keep_alive()
    tg_app.add_handler(CommandHandler("start", help_command))
    tg_app.add_handler(CommandHandler("help", help_command))
    tg_app.add_handler(CommandHandler("status", status_command))
    tg_app.add_handler(CommandHandler("grid", grid_command))
    tg_app.add_handler(CommandHandler("list", list_symbols_command))
    tg_app.add_handler(CommandHandler("add", add_symbol_command))
    tg_app.add_handler(CallbackQueryHandler(button_callback))

    await tg_app.initialize()
    await tg_app.bot.set_my_commands([
        ("status", "Kiểm tra bot đang chạy & Quét Top 5"),
        ("grid", "Phân tích thông số 1 mã (VD: /grid GE)"),
        ("list", "Xem danh sách mã đang theo dõi"),
        ("add", "Thêm mã mới (VD: /add NVDA)"),
        ("help", "Xem hướng dẫn sử dụng chi tiết")
    ])
    await tg_app.start()
    await tg_app.updater.start_polling()
    scheduler.add_job(scan_market_job, 'cron', minute=1)
    scheduler.add_job(daily_health_check, 'cron', hour=8, minute=0)
    scheduler.start()
    print("🚀 AI Săn Kèo & Quản Lý Bot 24/7 đã khởi động thành công!")
    await scan_market_job()
    while True:
        await asyncio.sleep(3600)

if __name__ == "__main__":
    asyncio.run(main())
