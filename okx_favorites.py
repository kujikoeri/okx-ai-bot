import os

FAV_FILE = "favorites.txt"
DEFAULT_SYMBOLS = [
    "BTC-USDT-SWAP", "ETH-USDT-SWAP", "SOL-USDT-SWAP",
    "XAU-USDT-SWAP", "US500-USDT-SWAP", "NVDA-USDT-SWAP", "META-USDT-SWAP"
]

def format_sym(raw: str) -> str:
    s = raw.strip().upper().replace("USDT", "")
    return s if s.endswith("-USDT-SWAP") else f"{s}-USDT-SWAP"

def get_okx_favorites() -> list:
    if not os.path.exists(FAV_FILE):
        save_okx_favorites(DEFAULT_SYMBOLS)
        return list(DEFAULT_SYMBOLS)
    with open(FAV_FILE, "r", encoding="utf-8") as f:
        syms = [line.strip().upper() for line in f if line.strip() and not line.startswith("#")]
    return syms if syms else list(DEFAULT_SYMBOLS)

def save_okx_favorites(symbols: list):
    unique_syms = list(dict.fromkeys(symbols))
    with open(FAV_FILE, "w", encoding="utf-8") as f:
        f.write("\n".join(unique_syms) + "\n")

def add_favorites(raw_args: list) -> tuple:
    current = get_okx_favorites()
    added, existed = [], []
    for raw in raw_args:
        sym = format_sym(raw)
        if sym not in current:
            current.append(sym)
            added.append(sym)
        else:
            existed.append(sym)
    if added:
        save_okx_favorites(current)
    return added, existed

def remove_favorites(raw_args: list) -> tuple:
    current = get_okx_favorites()
    targets = {format_sym(raw) for raw in raw_args}
    removed = [s for s in current if s in targets]
    not_found = [t for t in targets if t not in current]
    if removed:
        save_okx_favorites([s for s in current if s not in targets])
    return removed, not_found
s