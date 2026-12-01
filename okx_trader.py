import os
import json
import hmac
import base64
import hashlib
import datetime
import requests
from decimal import Decimal, ROUND_DOWN

OKX_API_KEY = os.environ.get("OKX_API_KEY", "bef22178-6375-402e-b0f7-8df81d9bcfc9")
OKX_SECRET_KEY = os.environ.get("OKX_SECRET_KEY", "56A463F8596BCD115EE430C77DE5591F")
OKX_PASSPHRASE = os.environ.get("OKX_PASSPHRASE", "Giang_boy3317@#$")
OKX_DEMO_MODE = os.environ.get("OKX_DEMO_MODE", "1")  # "1" = Demo Trading (Tiền ảo), "0" = Tiền thật
BASE_URL = "https://okx.com"

def _format_price_by_tick(symbol: str, price: float) -> str:
    """Tự động lấy bước giá (tickSz) chuẩn từ OKX để làm tròn chính xác từng số thập phân"""
    try:
        res = requests.get(f"{BASE_URL}/api/v5/public/instruments",
                           params={"instType": "SWAP", "instId": symbol}, timeout=5).json()
        if res.get("code") == "0" and res.get("data"):
            tick_sz = Decimal(res["data"][0]["tickSz"])
            formatted = (Decimal(str(price)) / tick_sz).quantize(Decimal("1"), rounding=ROUND_DOWN) * tick_sz
            return f"{formatted:f}"
    except Exception:
        pass
    return str(round(price, 2))

def _send_signed_request(method: str, request_path: str, body: dict | list = None) -> dict:
    if not OKX_API_KEY or not OKX_SECRET_KEY:
        return {"code": "-1", "msg": "Chưa cấu hình OKX API Key trên Render!"}

    timestamp = datetime.datetime.now(datetime.timezone.utc).isoformat(timespec='milliseconds').replace('+00:00', 'Z')
    body_str = json.dumps(body) if body else ""
    message = f"{timestamp}{method.upper()}{request_path}{body_str}"
    
    mac = hmac.new(bytes(OKX_SECRET_KEY, encoding='utf8'), bytes(message, encoding='utf-8'), digestmod=hashlib.sha256)
    signature = base64.b64encode(mac.digest()).decode('utf-8')

    headers = {
        "OK-ACCESS-KEY": OKX_API_KEY,
        "OK-ACCESS-SIGN": signature,
        "OK-ACCESS-TIMESTAMP": timestamp,
        "OK-ACCESS-PASSPHRASE": OKX_PASSPHRASE,
        "Content-Type": "application/json"
    }
    if OKX_DEMO_MODE == "1":
        headers["x-simulated-trading"] = "1"
    
    url = f"{BASE_URL}{request_path}"
    res = requests.post(url, headers=headers, data=body_str, timeout=10).json() if method == "POST" else requests.get(url, headers=headers, timeout=10).json()
    return res

def create_contract_grid(symbol: str, direction: str, min_px: float, max_px: float, grids: int, margin_usdt: float = 30.0, lever: int = 2) -> tuple:
    """Gửi lệnh mở Bot Lưới Hợp đồng trực tiếp lên OKX với bước giá đã chuẩn hóa"""
    dir_map = {"Trung tính (Neutral)": "neutral", "Long Grid": "long", "Short Grid": "short"}
    clean_min_px = _format_price_by_tick(symbol, min_px)
    clean_max_px = _format_price_by_tick(symbol, max_px)

    payload = {
        "instId": symbol,
        "algoOrdType": "contract_grid",
        "maxPx": clean_max_px,
        "minPx": clean_min_px,
        "gridNum": str(grids),
        "runType": "1",
        "direction": dir_map.get(direction, "neutral"),
        "lever": str(lever),
        "sz": str(margin_usdt),
        "basePos": False
    }
    res = _send_signed_request("POST", "/api/v5/tradingBot/grid/order-algo", payload)
    if res.get("code") == "0" and res.get("data"):
        return True, res["data"][0]["algoId"]
    err_msg = res["data"][0].get("sMsg", res.get("msg")) if res.get("data") else res.get("msg")
    return False, err_msg

def stop_contract_grid(symbol: str, algo_id: str) -> tuple:
    """Dừng và chốt toàn bộ vị thế của Bot Lưới trên OKX"""
    payload = [{
        "algoId": str(algo_id),
        "instId": symbol,
        "algoOrdType": "contract_grid",
        "stopType": "1"
    }]
    res = _send_signed_request("POST", "/api/v5/tradingBot/grid/order-algo", payload)
    if res.get("code") == "0" and res.get("data"):
        return True, res["data"]["algoId"]
    # In chi tiết toàn bộ mã lỗi của OKX để chẩn đoán chính xác
    return False, f"Code: {res.get('code')} | Data: {res.get('data')} | Msg: {res.get('msg')}"
