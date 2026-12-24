import os
import re
import hmac
import json
import time
import base64
import hashlib
import urllib.request
import urllib.error
from datetime import datetime, timezone

OKX_BASE_URL = "https://www.okx.com"


def _get_okx_creds() -> tuple:
    api_key = os.getenv("OKX_API_KEY", "").strip()
    secret_key = os.getenv("OKX_SECRET_KEY", "").strip()
    passphrase = os.getenv("OKX_PASSPHRASE", "").strip()
    is_demo = os.getenv("OKX_DEMO_MODE", "0").strip() == "1"
    return api_key, secret_key, passphrase, is_demo


def _okx_request(method: str, request_path: str, body_dict: dict = None) -> dict:
    api_key, secret_key, passphrase, is_demo = _get_okx_creds()
    if not api_key or not secret_key or not passphrase:
        return {"code": "-1", "msg": "Chưa cấu hình OKX_API_KEY / OKX_SECRET_KEY / OKX_PASSPHRASE trên Render"}

    ts = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"
    body_str = json.dumps(body_dict, separators=(",", ":")) if body_dict else ""
    prehash = f"{ts}{method.upper()}{request_path}{body_str}"
    sign = base64.b64encode(
        hmac.new(secret_key.encode("utf-8"), prehash.encode("utf-8"), hashlib.sha256).digest()
    ).decode("utf-8")

    headers = {
        "OK-ACCESS-KEY": api_key,
        "OK-ACCESS-SIGN": sign,
        "OK-ACCESS-TIMESTAMP": ts,
        "OK-ACCESS-PASSPHRASE": passphrase,
        "Content-Type": "application/json",
        "User-Agent": "Mozilla/5.0",
    }
    if is_demo:
        headers["x-simulated-trading"] = "1"

    url = f"{OKX_BASE_URL}{request_path}"
    data_bytes = body_str.encode("utf-8") if body_str else None
    req = urllib.request.Request(url, data=data_bytes, headers=headers, method=method.upper())

    try:
        with urllib.request.urlopen(req, timeout=12) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        err_body = e.read().decode("utf-8", errors="ignore")
        try:
            return json.loads(err_body)
        except Exception:
            return {"code": str(e.code), "msg": err_body or str(e)}
    except Exception as e:
        return {"code": "-1", "msg": str(e)}


def parse_lev_and_cap(cap_advice: str) -> tuple:
    m_cap = re.search(r"(\d+(?:\.\d+)?)\$", cap_advice or "")
    m_lev = re.search(r"(\d+(?:\.\d+)?)x", cap_advice or "")
    cap = float(m_cap.group(1)) if m_cap else 150.0
    lev = float(m_lev.group(1)) if m_lev else 2.5
    return cap, lev

def start_okx_futures_grid(
    inst_id: str,
    mode: str,
    min_px: float,
    max_px: float,
    grids: int,
    total_cap: float,
    lever: float,
    tp_px: float = 0.0,
    sl_px: float = 0.0,
    use_trail: bool = False,
) -> tuple:
    api_key, _, _, is_demo = _get_okx_creds()
    if not api_key:
        if is_demo:
            return True, f"DEMO_{int(time.time())}"
        return False, "Thiếu OKX_API_KEY trên biến môi trường Render"

    direction = "neutral"
    if "Long" in mode:
        direction = "long"
    elif "Short" in mode:
        direction = "short"

    # Phân bổ 80% vốn chạy lưới, 20% dự phòng đệm ký quỹ tránh thanh lý
    grid_margin = round(float(total_cap) * 0.80, 2)
    grid_num = max(5, min(60, int(grids)))

    # Đặt đòn bẩy Isolated cho cặp giao dịch
    _okx_request(
        "POST",
        "/api/v5/account/set-leverage",
        {"instId": inst_id, "lever": str(lever), "mgnMode": "isolated"},
    )

    payload = {
        "instId": inst_id,
        "algoOrdType": "contract_grid",
        "maxPx": str(round(float(max_px), 8)),
        "minPx": str(round(float(min_px), 8)),
        "gridNum": str(grid_num),
        "runType": "1",  # 1: Arithmetic (lưới đều)
        "direction": direction,
        "lever": str(lever),
        "sz": str(grid_margin),
        "basePos": True if direction in ("long", "short") else False,
    }

    if tp_px and float(tp_px) > 0:
        payload["tpTriggerPx"] = str(round(float(tp_px), 8))
    if sl_px and float(sl_px) > 0:
        payload["slTriggerPx"] = str(round(float(sl_px), 8))

    # Bật/tắt Trailing Dời biên trên OKX theo phân loại tài sản
    if use_trail:
        payload["moveUp"] = "1"
        payload["moveDn"] = "1"

    res = _okx_request("POST", "/api/v5/tradingBot/grid/order-algo", payload)
    if res.get("code") == "0" and res.get("data"):
        algo_id = res["data"][0].get("algoId", "")
        if algo_id:
            return True, str(algo_id)

    err_detail = res.get("msg", "Lỗi không xác định")
    if res.get("data") and isinstance(res["data"], list):
        s_msg = res["data"][0].get("sMsg", "")
        s_code = res["data"][0].get("sCode", "")
        if s_msg:
            err_detail = f"[{s_code}] {s_msg}"
    return False, err_detail


def stop_okx_futures_grid(inst_id: str, algo_id: str) -> tuple:
    if not algo_id or str(algo_id).startswith("DEMO_"):
        return True, "Đã đóng chế độ mô phỏng"

    payload = [
        {
            "algoId": str(algo_id),
            "instId": inst_id,
            "algoOrdType": "contract_grid",
            "stopType": "1",  # 1: Đóng toàn bộ vị thế theo giá thị trường ngay lập tức
        }
    ]
    res = _okx_request("POST", "/api/v5/tradingBot/grid/stop-order-algo", payload)
    if res.get("code") == "0":
        return True, "Đã đóng bot & tất toán vị thế thị trường"

    err_msg = res.get("msg", "")
    if res.get("data") and isinstance(res["data"], list):
        err_msg = res["data"][0].get("sMsg") or err_msg
    return False, err_msg or "Không thể đóng bot trên OKX"

def amend_okx_grid_sl(inst_id: str, algo_id: str, new_sl_px: float) -> tuple:
    if not algo_id or str(algo_id).startswith("DEMO_"):
        return True, f"SL mới `{new_sl_px}` (Demo)"

    payload = {
        "algoId": str(algo_id),
        "instId": inst_id,
        "slTriggerPx": str(round(float(new_sl_px), 8)),
    }
    res = _okx_request("POST", "/api/v5/tradingBot/grid/amend-order-algo", payload)
    if res.get("code") == "0":
        return True, f"SL đã dời về `{new_sl_px}`"

    err_msg = res.get("msg", "")
    if res.get("data") and isinstance(res["data"], list):
        err_msg = res["data"][0].get("sMsg") or err_msg
    return False, err_msg or "Không thể sửa SL trên OKX"


def get_okx_running_bots_pnl() -> dict:
    result = {}
    res = _okx_request("GET", "/api/v5/tradingBot/grid/orders-algo-pending?algoOrdType=contract_grid")
    if res.get("code") != "0" or not res.get("data"):
        return result

    for item in res["data"]:
        aid = str(item.get("algoId", ""))
        if not aid:
            continue
        try:
            total_pnl = float(item.get("totalPnl") or 0.0)
            pnl_ratio = float(item.get("pnlRatio") or 0.0) * 100.0
            grid_profit = float(item.get("gridProfit") or 0.0)
            float_profit = float(item.get("floatProfit") or 0.0)
            lever = float(item.get("lever") or 2.0)
            result[aid] = {
                "pnl": round(total_pnl, 2),
                "roi": round(pnl_ratio, 2),
                "grid_pnl": round(grid_profit, 2),
                "float_pnl": round(float_profit, 2),
                "lever": lever,
                "instId": item.get("instId", ""),
            }
        except Exception:
            continue
    return result
