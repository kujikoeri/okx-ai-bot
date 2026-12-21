import os
import re
import hmac
import json
import math
import base64
import hashlib
import requests
from datetime import datetime, timezone

OKX_API_KEY = os.getenv("OKX_API_KEY", "").strip()
OKX_SECRET_KEY = os.getenv("OKX_SECRET_KEY", "").strip()
OKX_PASSPHRASE = os.getenv("OKX_PASSPHRASE", "").strip()
OKX_DEMO_MODE = os.getenv("OKX_DEMO_MODE", "0").strip()
BASE_URL = "https://www.okx.com"

def _sign_request(method: str, request_path: str, body_str: str = "") -> dict:
    api_key = os.getenv("OKX_API_KEY", "").strip()
    secret_key = os.getenv("OKX_SECRET_KEY", "").strip()
    passphrase = os.getenv("OKX_PASSPHRASE", "").strip()
    demo_mode = os.getenv("OKX_DEMO_MODE", "0").strip()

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
    total_cap = float(m_cap.group(1)) if m_cap else 150.0
    # Chuẩn vốn OKX: 2/3 (100$) chạy lưới, giữ lại 1/3 (50$) làm ký quỹ dự trữ chống thanh lý
    grid_cap = round(total_cap * (2.0 / 3.0), 2) if total_cap >= 150.0 else total_cap
    lev_val = float(m_lev.group(1)) if m_lev else 2.0
    lev = str(int(lev_val)) if lev_val.is_integer() else str(lev_val)
    return grid_cap, lev


def _get_instrument_meta(inst_id: str) -> dict:
    try:
        info = requests.get(f"{BASE_URL}/api/v5/public/instruments?instType=SWAP&instId={inst_id}", timeout=8).json()
        return (info.get("data") or [{}])[0]
    except Exception:
        return {}

def _round_tick(px: float, tick_sz: str) -> str:
    try:
        decimals = len(tick_sz.split(".")[1]) if "." in tick_sz else 0
        step = float(tick_sz)
        rounded = round(round(px / step) * step, decimals)
        return f"{rounded:.{decimals}f}"
    except Exception:
        return str(round(px, 4))

def _calc_contract_sz(meta: dict, sz_usdt: float, lev: str, ref_px: float) -> str:
    try:
        ct_val = float(meta.get("ctVal", 1.0))
        lot_sz = float(meta.get("lotSz", 1.0))
        min_sz = float(meta.get("minSz", 1.0))
        notional = sz_usdt * float(lev)
        raw_contracts = notional / (ref_px * ct_val)
        steps = max(1, math.floor(raw_contracts / lot_sz))
        contracts = max(min_sz, round(steps * lot_sz, 6))
        return str(int(contracts)) if contracts.is_integer() else str(contracts)
    except Exception:
        return "1"

def start_okx_futures_grid(
    inst_id: str, mode: str, min_px: float, max_px: float, grids: int,
    sz_usdt: float = 100.0, lev: str = "2", tp_px: float = 0.0, sl_px: float = 0.0,
    use_trailing: bool = False
) -> tuple:
    api_key = os.getenv("OKX_API_KEY", "").strip()
    demo_mode = os.getenv("OKX_DEMO_MODE", "0").strip()
    if not api_key:
        return False, "Chưa cấu hình OKX_API_KEY trên Render"

    direction = "long" if "Long" in mode else ("short" if "Short" in mode else "neutral")
    meta = _get_instrument_meta(inst_id)
    tick_sz = str(meta.get("tickSz", "0.0001"))

    # 1. Cài đặt đòn bẩy Isolated trước khi tạo bot
    lev_path = "/api/v5/account/set-leverage"
    lev_body = json.dumps({"instId": inst_id, "lever": str(lev), "mgnMode": "isolated"})
    try:
        requests.post(BASE_URL + lev_path, headers=_sign_request("POST", lev_path, lev_body), data=lev_body, timeout=8)
    except Exception:
        pass

    # 2A. CHẾ ĐỘ DEMO TRADING (OKX_DEMO_MODE=1)
    if demo_mode == "1":
        side = "sell" if direction == "short" else "buy"
        mid_px = (float(min_px) + float(max_px)) / 2.0
        sz_contracts = _calc_contract_sz(meta, sz_usdt, lev, mid_px)
        path = "/api/v5/trade/order"
        payload = {"instId": inst_id, "tdMode": "isolated", "side": side, "ordType": "market", "sz": sz_contracts}
        body_str = json.dumps(payload)
        try:
            res = requests.post(BASE_URL + path, headers=_sign_request("POST", path, body_str), data=body_str, timeout=10).json()
            data_list = res.get("data") or []
            if res.get("code") == "0" and len(data_list) > 0 and data_list[0].get("ordId"):
                return True, f"DEMO_{side.upper()}_{data_list[0]['ordId']}"
            return False, _extract_okx_error(res)
        except Exception as e:
            return False, str(e)

    # 2B. CHẾ ĐỘ TÀI KHOẢN THẬT (OKX_DEMO_MODE=0): Mở Bot Lưới + gắn sẵn TP/SL cứng lên sàn OKX

    # Danh sách 13 mã tối ưu chế độ Trailing Dời biên (đồng bộ 24 mã chuẩn)
    TRAILING_SYMBOLS = {
        "BTC-USDT-SWAP", "ETH-USDT-SWAP", "SOL-USDT-SWAP", "DOGE-USDT-SWAP",
        "XLM-USDT-SWAP", "UNI-USDT-SWAP", "AAVE-USDT-SWAP", "PEPE-USDT-SWAP", "COIN-USDT-SWAP"
    }

    use_trailing = inst_id.upper() in TRAILING_SYMBOLS

    # Tự động điều chỉnh số lưới (grids) theo minSz thực tế của sàn OKX (tránh lỗi 51340)
    mid_px = (float(min_px) + float(max_px)) / 2.0
    ct_val = float(meta.get("ctVal", 1.0))
    min_sz = float(meta.get("minSz", 1.0))
    min_notional = mid_px * ct_val * min_sz
    if min_notional > 0:
        max_okx_grids = int((float(sz_usdt) * float(lev) * 0.60) // min_notional)
        if max_okx_grids < 3:
            req_usd = round((5 * min_notional) / (float(lev) * 0.60), 2)
            return False, f"[51340] Vốn chạy lưới {sz_usdt}$ không đủ mở tối thiểu 3 lưới (Sàn yêu cầu ~{req_usd}$)"
        grids = min(int(grids), max_okx_grids)

    path = "/api/v5/tradingBot/grid/order-algo"
    payload = {
        "instId": inst_id,
        "algoOrdType": "contract_grid",
        "maxPx": _round_tick(float(max_px), tick_sz),
        "minPx": _round_tick(float(min_px), tick_sz),
        "gridNum": str(int(grids)),
        "runType": "1",
        "direction": direction,
        "lever": str(lev),
        "basePos": True,
        "sz": str(round(float(sz_usdt), 2)),
        "stopType": "1"
    }

    step = float(tick_sz) if float(tick_sz) > 0 else 1e-8
    if use_trailing:
        if direction == "long":
            payload["moveUp"] = True
        elif direction == "short":
            payload["moveDown"] = True
    else:
        if tp_px and float(tp_px) > 0:
            if direction == "long" and float(tp_px) <= float(max_px):
                tp_px = float(max_px) + 2 * step
            elif direction == "short" and float(tp_px) >= float(min_px):
                tp_px = float(min_px) - 2 * step
            payload["tpTriggerPx"] = _round_tick(float(tp_px), tick_sz)

    if sl_px and float(sl_px) > 0:
        if direction == "long" and float(sl_px) >= float(min_px):
            sl_px = float(min_px) - 2 * step
        elif direction == "short" and float(sl_px) <= float(max_px):
            sl_px = float(max_px) + 2 * step
        payload["slTriggerPx"] = _round_tick(float(sl_px), tick_sz)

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
    api_key = os.getenv("OKX_API_KEY", "").strip()
    demo_mode = os.getenv("OKX_DEMO_MODE", "0").strip()
    if not api_key or not algo_id:
        return False, "Thiếu API Key hoặc algo_id"

    if str(algo_id).startswith("DEMO_") or demo_mode == "1":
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

    path = "/api/v5/tradingBot/grid/stop-order-algo"
    payload = [{"algoId": str(algo_id), "instId": inst_id, "algoOrdType": "contract_grid", "stopType": "1"}]
    body_str = json.dumps(payload)
    try:
        res = requests.post(BASE_URL + path, headers=_sign_request("POST", path, body_str), data=body_str, timeout=10).json()
        if res.get("code") == "0":
            return True, "Đã dừng Bot Lưới & đóng toàn bộ vị thế trên OKX"
        return False, _extract_okx_error(res)
    except Exception as e:
        return False, str(e)

def get_active_okx_grid_symbols() -> set:
    api_key = os.getenv("OKX_API_KEY", "").strip()
    if not api_key or os.getenv("OKX_DEMO_MODE", "0").strip() == "1":
        return set()
    path = "/api/v5/tradingBot/grid/orders-algo-pending?algoOrdType=contract_grid"
    try:
        res = requests.get(BASE_URL + path, headers=_sign_request("GET", path), timeout=8).json()
        return {item.get("instId") for item in (res.get("data") or []) if item.get("instId")}
    except Exception:
        return set()

def get_okx_running_bots_pnl() -> dict:
    """Lấy trực tiếp PnL thật, lợi nhuận lưới và đòn bẩy từ OKX theo algoId."""
    api_key = os.getenv("OKX_API_KEY", "").strip()
    if not api_key or os.getenv("OKX_DEMO_MODE", "0").strip() == "1":
        return {}
    path = "/api/v5/tradingBot/grid/orders-algo-pending?algoOrdType=contract_grid"
    try:
        res = requests.get(BASE_URL + path, headers=_sign_request("GET", path), timeout=8).json()
        out = {}
        for item in (res.get("data") or []):
            aid = str(item.get("algoId", ""))
            if not aid:
                continue
            out[aid] = {
                "pnl": round(float(item.get("totalPnl") or 0.0), 2),
                "roi": round(float(item.get("pnlRatio") or 0.0) * 100.0, 2),
                "grid_pnl": round(float(item.get("gridProfit") or 0.0), 2),
                "float_pnl": round(float(item.get("floatPnl") or 0.0), 2),
                "lever": str(item.get("lever") or ""),
            }
        return out
    except Exception as e:
        print(f"Lỗi get_okx_running_bots_pnl: {e}", flush=True)
        return {}

def amend_okx_grid_sl(inst_id: str, algo_id: str, new_sl_px: float) -> tuple:
    """Dời mức Stop-Loss cứng của Bot Lưới đang chạy trên OKX (VD: dời về hòa vốn)."""
    api_key = os.getenv("OKX_API_KEY", "").strip()
    if not api_key or not algo_id or str(algo_id).startswith("DEMO_") or os.getenv("OKX_DEMO_MODE", "0").strip() == "1":
        return False, "Chế độ Demo hoặc thiếu algoId"
    meta = _get_instrument_meta(inst_id)
    tick_sz = str(meta.get("tickSz", "0.0001"))
    path = "/api/v5/tradingBot/grid/amend-order-algo"
    payload = {
        "algoId": str(algo_id),
        "instId": inst_id,
        "slTriggerPx": _round_tick(float(new_sl_px), tick_sz)
    }
    body_str = json.dumps(payload)
    try:
        res = requests.post(BASE_URL + path, headers=_sign_request("POST", path, body_str), data=body_str, timeout=10).json()
        if res.get("code") == "0":
            return True, f"Đã dời SL trên OKX về `{payload['slTriggerPx']}`"
        return False, _extract_okx_error(res)
    except Exception as e:
        return False, str(e)
