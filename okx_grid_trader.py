import os
import re
import hmac
import json
import base64
import hashlib
import requests
from datetime import datetime, timezone

OKX_API_KEY = os.getenv("OKX_API_KEY", "").strip()
OKX_SECRET_KEY = os.getenv("OKX_SECRET_KEY", "").strip()
OKX_PASSPHRASE = os.getenv("OKX_PASSPHRASE", "").strip()
OKX_DEMO_MODE = os.getenv("OKX_DEMO_MODE", "1").strip()
BASE_URL = "https://okx.com"

def _sign_request(method: str, request_path: str, body_str: str = "") -> dict:
    ts = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"
    msg = f"{ts}{method.upper()}{request_path}{body_str}"
    mac = hmac.new(OKX_SECRET_KEY.encode("utf-8"), msg.encode("utf-8"), hashlib.sha256)
    sign = base64.b64encode(mac.digest()).decode("utf-8")
    headers = {
        "OK-ACCESS-KEY": OKX_API_KEY,
        "OK-ACCESS-SIGN": sign,
        "OK-ACCESS-TIMESTAMP": ts,
        "OK-ACCESS-PASSPHRASE": OKX_PASSPHRASE,
        "Content-Type": "application/json",
    }
    if OKX_DEMO_MODE == "1":
        headers["x-simulated-trading"] = "1"
    return headers

def _extract_okx_error(res: dict) -> str:
    code = res.get("code", "")
    msg = res.get("msg", "")
    data_list = res.get("data") or []
    if isinstance(data_list, list) and len(data_list) > 0 and isinstance(data_list[0], dict):
        s_code = data_list[0].get("sCode", "")
        s_msg = data_list[0].get("sMsg", "")
        if s_msg:
            return f"[{s_code or code}] {s_msg}"
    return f"[{code}] {msg or 'OKX không trả về chi tiết lỗi'}"

def parse_lev_and_cap(cap_info: str) -> tuple:
    m_cap = re.search(r"(\d+(?:\.\d+)?)\$", cap_info)
    m_lev = re.search(r"(\d+(?:\.\d+)?)x", cap_info)
    cap = float(m_cap.group(1)) if m_cap else 100.0
    lev = str(int(float(m_lev.group(1)))) if m_lev else "2"
    return cap, lev

def start_okx_futures_grid(inst_id: str, mode: str, min_px: float, max_px: float, grids: int, sz_usdt: float = 100.0, lev: str = "2") -> tuple:
    if not OKX_API_KEY:
        return False, "Chưa cấu hình OKX_API_KEY trên Render"

    direction = "long" if "Long" in mode else ("short" if "Short" in mode else "neutral")

    # 1. Cài đặt đòn bẩy Isolated trước khi tạo bot
    lev_path = "/api/v5/account/set-leverage"
    lev_body = json.dumps({"instId": inst_id, "lever": str(lev), "mgnMode": "isolated"})
    try:
        requests.post(BASE_URL + lev_path, headers=_sign_request("POST", lev_path, lev_body), data=lev_body, timeout=8)
    except Exception:
        pass

    # 2. Gửi lệnh khởi tạo Bot Lưới Futures
    path = "/api/v5/tradingBot/grid/order-algo"
    payload = {
        "instId": inst_id,
        "algoOrdType": "contract_grid",
        "maxPx": str(max_px),
        "minPx": str(min_px),
        "gridNum": str(grids),
        "runType": "1",
        "direction": direction,
        "lever": str(lev),
        "basePos": True,
        "sz": str(sz_usdt),
        "stopType": "1"
    }
    body_str = json.dumps(payload)
    try:
        res = requests.post(BASE_URL + path, headers=_sign_request("POST", path, body_str), data=body_str, timeout=10).json()
        data_list = res.get("data") or []
        if res.get("code") == "0" and len(data_list) > 0 and data_list[0].get("algoId"):
            return True, str(data_list[0]["algoId"])
        return False, _extract_okx_error(res)
    except Exception as e:
        return False, str(e)

def stop_okx_futures_grid(inst_id: str, algo_id: str) -> tuple:
    if not OKX_API_KEY or not algo_id:
        return False, "Thiếu API Key hoặc algo_id"
    path = "/api/v5/tradingBot/grid/stop-order-algo"
    payload = [{"algoId": str(algo_id), "instId": inst_id, "algoOrdType": "contract_grid", "stopType": "1"}]
    body_str = json.dumps(payload)
    try:
        res = requests.post(BASE_URL + path, headers=_sign_request("POST", path, body_str), data=body_str, timeout=10).json()
        if res.get("code") == "0":
            return True, "Đã dừng bot & đóng toàn bộ vị thế trên OKX"
        return False, _extract_okx_error(res)
    except Exception as e:
        return False, str(e)
