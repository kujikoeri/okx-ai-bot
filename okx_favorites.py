import os

DEFAULT_SYMBOLS = ["BTC-USDT-SWAP", "ETH-USDT-SWAP", "SOL-USDT-SWAP"]

def get_okx_favorites() -> list:
    if os.path.exists("favorites.txt"):
        with open("favorites.txt", "r", encoding="utf-8") as f:
            # Đọc từng dòng, bỏ khoảng trắng thừa và tự động viết hoa
            syms = [line.strip().upper() for line in f if line.strip() and not line.startswith("#")]
        if syms:
            print(f"⭐ Đã nạp {len(syms)} mã từ file favorites.txt: {syms}")
            return syms
            
    print("⚠️ Không tìm thấy hoặc file favorites.txt trống, dùng danh sách mặc định.")
    return DEFAULT_SYMBOLS
