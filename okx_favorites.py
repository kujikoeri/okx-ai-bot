import os
import json

FAV_FILE = "okx_favorites.json"

DEFAULT_SYMBOLS = [
    # 1. Crypto & DeFi Trailing Dời biên (7 mã)
    "BTC-USDT-SWAP",
    "ETH-USDT-SWAP",
    "SOL-USDT-SWAP",
    "DOGE-USDT-SWAP",
    "XLM-USDT-SWAP",
    "UNI-USDT-SWAP",
    "AAVE-USDT-SWAP",

    # 2. Crypto & Layer-1 Chốt cứng tại biên (10 mã)
    "AVAX-USDT-SWAP",
    "BNB-USDT-SWAP",
    "ADA-USDT-SWAP",
    "LINK-USDT-SWAP",
    "TRX-USDT-SWAP",
    "DOT-USDT-SWAP",
    "SUI-USDT-SWAP",
    "NEAR-USDT-SWAP",
    "SEI-USDT-SWAP",
    "XRP-USDT-SWAP",

    # 3. Kim loại quý & Cổ phiếu Mỹ tinh chọn (3 mã)
    "XAU-USDT-SWAP",
    "XAG-USDT-SWAP",
    "NVDA-USDT-SWAP",
]

def _normalize_sym(raw: str) -> str:
    s = raw.upper().strip().replace("/", "-")
    if not s:
        return ""
    if s.endswith("-USDT-SWAP"):
        return s
    if s.endswith("-USDT"):
        return f"{s}-SWAP"
    return f"{s}-USDT-SWAP"

def get_okx_favorites() -> list:
    if not os.path.exists(FAV_FILE):
        save_okx_favorites(DEFAULT_SYMBOLS)
        return list(DEFAULT_SYMBOLS)
    try:
        with open(FAV_FILE, "r", encoding="utf-8") as f:
            data = json.load(f)
        if isinstance(data, list) and data:
            return data
    except Exception:
        pass
    return list(DEFAULT_SYMBOLS)

def save_okx_favorites(symbols: list):
    with open(FAV_FILE, "w", encoding="utf-8") as f:
        json.dump(symbols, f, ensure_ascii=False, indent=2)

def add_favorites(raw_list) -> tuple:
    cur = get_okx_favorites()
    added, existed = [], []
    for item in raw_list:
        sym = _normalize_sym(item)
        if not sym:
            continue
        if sym in cur:
            existed.append(sym)
        else:
            cur.append(sym)
            added.append(sym)
    if added:
        save_okx_favorites(cur)
    return added, existed

def remove_favorites(raw_list) -> tuple:
    cur = get_okx_favorites()
    removed, not_found = [], []
    for item in raw_list:
        sym = _normalize_sym(item)
        if not sym:
            continue
        if sym in cur:
            cur.remove(sym)
            removed.append(sym)
        else:
            not_found.append(sym)
    if removed:
        save_okx_favorites(cur)
    return removed, not_found
