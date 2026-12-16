import os
import re
import hmac
import json
import math
import base64
import hashlib
import requests
from datetime import datetime, timezone

OKX_API_KEY = os.getenv("OKX_API_KEY", "5698f181-2d74-4e6e-997a-c227e18e5423").strip()
OKX_SECRET_KEY = os.getenv("OKX_SECRET_KEY", "F53542B44C7F1F81E1B797E88E35E3C8").strip()
OKX_PASSPHRASE = os.getenv("OKX_PASSPHRASE", "Giang_boy3317@#$").strip()
OKX_DEMO_MODE = os.getenv("OKX_DEMO_MODE", "1").strip()
BASE_URL = "https://okx.com"

def _sign_request(method: str, request_path: str, body_str: str = "") -> dict:
    api_key = os.getenv("OKX_API_KEY", "5698f181-2d74-4e6e-997a-c227e18e5423").strip()
    secret_key = os.getenv("OKX_SECRET_KEY", "F53542B44C7F1F81E1B797E88E35E3C8").strip()
    passphrase = os.getenv("OKX_PASSPHRASE", "Giang_boy3317@#$").strip()
    demo_mode = os.getenv("OKX_DEMO_MODE", "1").strip()

    ts = datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")
    msg = f"{ts}{method.upper()}{request_path}{body_str}"
    mac = hmac.new(secret_key.encode("utf-8"), msg.encode("utf-8"), hashlib.sha256)
    sign = base64.b64encode(mac.digest()).decode("utf-8")
    headers = {
        "OK-ACCESS-KEY": api_key,
        "OK-ACCESS-SIGN": sign,
        "OK-ACCESS-TIMESTAMP": ts,
        "OK-ACCESS-PASSPHRASE": passphrase,
        "Content-Type": "application/json",
    }
    if demo_mode == "1":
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

def _calc_contract_sz(inst_id: str, sz_usdt: float, lev: str, ref_px: float) -> str:
    # Lấy thông số quy đổi hợp đồng (ctVal & lotSz) từ OKX Public API
    try:
        info = requests.get(f"{BASE_URL}/api/v5/public/instruments?instType=SWAP&instId={inst_id}", timeout=8).json()
        item = (info.get("data") or [{}])[0]
        ct_val = float(item.get("ctVal", 1.0))
        lot_sz = float(item.get("lotSz", 1.0))
        min_sz = float(item.get("minSz", 1.0))
        notional = sz_usdt * float(lev)
        raw_contracts = notional / (ref_px * ct_val)
        steps = max(1, math.floor(raw_contracts / lot_sz))
        contracts = max(min_sz, round(steps * lot_sz, 6))
        return str(int(contracts)) if contracts.is_integer() else str(contracts)
    except Exception:
        return "1"

def start_okx_futures_grid(inst_id: str, mode: str, min_px: float, max_px: float, grids: int, sz_usdt: float = 100.0, lev: str = "2") -> tuple:
    if not OKX_API_KEY:
        return False, "Chưa cấu hình OKX_API_KEY trên Render"

    direction = "long" if "Long" in mode else ("short" if "Short" in mode else "neutral")

    # 1. Cài đặt đòn bẩy Isolated trước khi vào lệnh
    lev_path = "/api/v5/account/set-leverage"
    lev_body = json.dumps({"instId": inst_id, "lever": str(lev), "mgnMode": "isolated"})
    try:
        requests.post(BASE_URL + lev_path, headers=_sign_request("POST", lev_path, lev_body), data=lev_body, timeout=8)
    except Exception:
        pass

    # 2A. CHẾ ĐỘ DEMO TRADING: Mở vị thế Futures chuẩn (/api/v5/trade/order) bằng tiền ảo
    if OKX_DEMO_MODE == "1":
        side = "sell" if direction == "short" else "buy"
        mid_px = (float(min_px) + float(max_px)) / 2.0
        sz_contracts = _calc_contract_sz(inst_id, sz_usdt, lev, mid_px)
        path = "/api/v5/trade/order"
        payload = {
            "instId": inst_id,
            "tdMode": "isolated",
            "side": side,
            "ordType": "market",
            "sz": sz_contracts
        }
        body_str = json.dumps(payload)
        try:
            res = requests.post(BASE_URL + path, headers=_sign_request("POST", path, body_str), data=body_str, timeout=10).json()
            data_list = res.get("data") or []
            if res.get("code") == "0" and len(data_list) > 0 and data_list[0].get("ordId"):
                # Lưu kèm chiều lệnh vào mã algo_id để khi đóng biết chính xác vị thế cần đóng
                return True, f"DEMO_{side.upper()}_{data_list[0]['ordId']}"
            return False, _extract_okx_error(res)
        except Exception as e:
            return False, str(e)

    # 2B. CHẾ ĐỘ TIỀN THẬT (OKX_DEMO_MODE=0): Mở Bot Lưới Futures nguyên bản trên OKX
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

    # 1. ĐÓNG VỊ THẾ DEMO TRADING (/api/v5/trade/close-position)
    if str(algo_id).startswith("DEMO_") or OKX_DEMO_MODE == "1":
        path = "/api/v5/trade/close-position"
        payload = {"instId": inst_id, "mgnMode": "isolated"}
        body_str = json.dumps(payload)
        try:
            res = requests.post(BASE_URL + path, headers=_sign_request("POST", path, body_str), data=body_str, timeout=10).json()
            if res.get("code") == "0":
                return True, "Đã đóng toàn bộ vị thế Demo trên OKX"
            return False, _extract_okx_error(res)
        except Exception as e:
            return False, str(e)

    # 2. DỪNG BOT LƯỚI TRÊN TÀI KHOẢN THẬT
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
