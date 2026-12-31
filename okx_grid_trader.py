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
_INST_CACHE = {}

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
        "OK-ACCESS-KEY": api_key, "OK-ACCESS-SIGN": sign,
        "OK-ACCESS-TIMESTAMP": ts, "OK-ACCESS-PASSPHRASE": passphrase,
        "Content-Type": "application/json", "User-Agent": "Mozilla/5.0",
    }
    if is_demo:
        headers["x-simulated-trading"] = "1"

    url = f"{OKX_BASE_URL}{request_path}"
    req = urllib.request.Request(url, data=(body_str.encode("utf-8") if body_str else None), headers=headers, method=method.upper())
    try:
        with urllib.request.urlopen(req, timeout=12) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        err_body = e.read().decode("utf-8", errors="ignore")
        try: return json.loads(err_body)
        except Exception: return {"code": str(e.code), "msg": err_body or str(e)}
    except Exception as e:
        return {"code": "-1", "msg": str(e)}

def _get_contract_specs(inst_id: str) -> tuple:
    if inst_id in _INST_CACHE:
        return _INST_CACHE[inst_id]
    res = _okx_request("GET", f"/api/v5/public/instruments?instType=SWAP&instId={inst_id}")
    if res.get("code") == "0" and res.get("data"):
        it = res["data"][0]
        specs = (float(it.get("ctVal", 1.0)), float(it.get("minSz", 0.01)))
        _INST_CACHE[inst_id] = specs
        return specs
    return 1.0, 0.01

def parse_lev_and_cap(cap_advice: str) -> tuple:
    m_cap = re.search(r"(\d+(?:\.\d+)?)\$", cap_advice or "")
    m_lev = re.search(r"(\d+(?:\.\d+)?)x", cap_advice or "")
    return (float(m_cap.group(1)) if m_cap else 214.0), (float(m_lev.group(1)) if m_lev else 3.0)

def start_okx_futures_grid(
    inst_id: str, mode: str, min_px: float, max_px: float, grids: int,
    total_cap: float, lever: float, tp_px: float = 0.0, sl_px: float = 0.0, use_trail: bool = False,
) -> tuple:
    api_key, _, _, is_demo = _get_okx_creds()
    if not api_key:
        return (True, f"DEMO_{int(time.time())}") if is_demo else (False, "Thiếu OKX_API_KEY trên Render")

    direction = "long" if "Long" in mode else ("short" if "Short" in mode else "neutral")
    grid_margin = round(float(total_cap) * (2.0 / 3.0), 2)
    ct_val, min_sz = _get_contract_specs(inst_id)
    mid_px = (float(min_px) + float(max_px)) / 2.0
    min_notional = ct_val * min_sz * mid_px

    max_possible = int((grid_margin * lever * 0.88) // min_notional) if min_notional > 0 else int(grids)
    if max_possible < 4:
        return False, f"[51340] Vốn lưới {grid_margin}$ chưa đủ mở tối thiểu 4 lưới cho {inst_id}"
    grid_num = max(4, min(40, int(grids), max_possible))

    _okx_request("POST", "/api/v5/account/set-leverage", {"instId": inst_id, "lever": str(lever), "mgnMode": "isolated"})

    payload = {
        "instId": inst_id, "algoOrdType": "contract_grid",
        "maxPx": str(round(float(max_px), 8)), "minPx": str(round(float(min_px), 8)),
        "gridNum": str(grid_num), "runType": "1", "direction": direction,
        "lever": str(lever), "sz": str(grid_margin),
        "basePos": True if direction in ("long", "short") else False,
    }
    # OKX bắt SL và TP nằm ngoài khung lưới (lỗi 51348)
    if direction == "long":
        if sl_px: sl_px = min(float(sl_px), float(min_px) * 0.998)
        if tp_px: tp_px = max(float(tp_px), float(max_px) * 1.002)
    elif direction == "short":
        if sl_px: sl_px = max(float(sl_px), float(max_px) * 1.002)
        if tp_px: tp_px = min(float(tp_px), float(min_px) * 0.998)
    if not use_trail and tp_px and float(tp_px) > 0:
        payload["tpTriggerPx"] = str(round(float(tp_px), 8))
    if sl_px and float(sl_px) > 0:
        payload["slTriggerPx"] = str(round(float(sl_px), 8))

    res = _okx_request("POST", "/api/v5/tradingBot/grid/order-algo", payload)
    if res.get("code") == "0" and res.get("data"):
        algo_id = res["data"][0].get("algoId", "")
        if algo_id:
            return True, str(algo_id)

    err_detail = res.get("msg", "Lỗi không xác định")
    s_code, s_msg = "", ""
    if res.get("data") and isinstance(res["data"], list):
        s_msg, s_code = res["data"][0].get("sMsg", ""), str(res["data"][0].get("sCode", ""))
        if s_msg:
            err_detail = f"[{s_code}] {s_msg}"

    if s_code == "51340":
        m_req = re.search(r"greater than\s+(\d+(?:\.\d+)?)", s_msg)
        if m_req:
            req_margin = round(float(m_req.group(1)) + 2.0, 2)
            # Nếu req_margin vượt quá total_cap (150$), tạm mở rồi rút phần ký quỹ dư để tổng vốn đúng 150$
            if req_margin > grid_margin and req_margin <= float(total_cap) * 1.35:
                payload["sz"] = str(req_margin)
                res2 = _okx_request("POST", "/api/v5/tradingBot/grid/order-algo", payload)
                if res2.get("code") == "0" and res2.get("data"):
                    algo_id2 = res2["data"][0].get("algoId", "")
                    if algo_id2:
                        excess = round(req_margin - float(total_cap), 2)
                        if excess > 0:
                            _okx_request("POST", "/api/v5/tradingBot/grid/margin-balance", {
                                "algoId": str(algo_id2),
                                "type": "reduce",
                                "amt": str(excess),
                            })
                        return True, str(algo_id2)
                if res2.get("data") and isinstance(res2["data"], list) and res2["data"][0].get("sMsg"):
                    err_detail = f"[{res2['data'][0].get('sCode', '')}] {res2['data'][0]['sMsg']}"

    return False, err_detail


def stop_okx_futures_grid(inst_id: str, algo_id: str) -> tuple:
    if not algo_id or str(algo_id).startswith("DEMO_"):
        return True, "Đã đóng chế độ mô phỏng"
    payload = [{"algoId": str(algo_id), "instId": inst_id, "algoOrdType": "contract_grid", "stopType": "1"}]
    res = _okx_request("POST", "/api/v5/tradingBot/grid/stop-order-algo", payload)
    if res.get("code") == "0":
        return True, "Đã đóng bot & tất toán vị thế thị trường"
    s_code, err_msg = "", res.get("msg", "")
    if res.get("data") and isinstance(res["data"], list):
        s_code = str(res["data"][0].get("sCode", ""))
        err_msg = res["data"][0].get("sMsg") or err_msg
    if s_code in ("51003", "51400"):
        return True, f"Bot đã kết thúc trên OKX ({s_code})"
    return False, (f"[{s_code}] {err_msg}" if s_code else (err_msg or "Không thể đóng bot trên OKX"))

def amend_okx_grid_sl(inst_id: str, algo_id: str, new_sl_px: float) -> tuple:
    if not algo_id or str(algo_id).startswith("DEMO_"):
        return True, f"SL mới `{new_sl_px}` (Demo)"
    info = _okx_request("GET", f"/api/v5/tradingBot/grid/orders-algo-details?algoOrdType=contract_grid&algoId={algo_id}")
    if info.get("code") == "0" and info.get("data"):
        it = info["data"][0]
        long_side = it.get("direction") == "long"
        inside = (float(new_sl_px) >= float(it["minPx"])) if long_side else (float(new_sl_px) <= float(it["maxPx"]))
        if inside:      # sàn không nhận SL trong khung: bot tự canh mức này (SL mềm)
            return True, f"SL mềm `{new_sl_px}` (bot tự canh, sàn giữ SL dự phòng)"
    payload = {"algoId": str(algo_id), "instId": inst_id, "slTriggerPx": str(round(float(new_sl_px), 8))}
    res = _okx_request("POST", "/api/v5/tradingBot/grid/amend-order-algo", payload)
    if res.get("code") == "0":
        return True, f"SL đã dời về `{new_sl_px}`"
    err_msg = res.get("msg", "")
    if res.get("data") and isinstance(res["data"], list):
        err_msg = res["data"][0].get("sMsg") or err_msg
    return False, err_msg or "Không thể sửa SL trên OKX"

def trail_okx_grid(inst_id: str, algo_id: str, mode: str, price: float) -> tuple:
    """(True, None): chưa cần dời. (True, (min, max)): đã dời. (False, lỗi): không dời được."""
    res = _okx_request("GET", f"/api/v5/tradingBot/grid/orders-algo-details?algoOrdType=contract_grid&algoId={algo_id}")
    if res.get("code") != "0" or not res.get("data") or price <= 0:
        return True, None
    it = res["data"][0]
    low, high, num = float(it["minPx"]), float(it["maxPx"]), int(it["gridNum"])
    step = (high - low) / num
    if mode == "Long Grid" and price > high:
        low, high = low + step, high + step
    elif mode == "Short Grid" and price < low:
        low, high = low - step, high - step
    else:
        return True, None
    low, high = float(f"{low:.8g}"), float(f"{high:.8g}")
    res = _okx_request("POST", "/api/v5/tradingBot/grid/amend-algo-basic-param",
                       {"algoId": str(algo_id), "minPx": str(low), "maxPx": str(high), "gridNum": str(num)})
    if res.get("code") == "0":
        return True, (low, high)
    data = res.get("data") or [{}]
    return False, data[0].get("sMsg") or res.get("msg", "Lỗi không xác định")


def get_okx_running_bots_pnl() -> tuple:
    res = _okx_request("GET", "/api/v5/tradingBot/grid/orders-algo-pending?algoOrdType=contract_grid")
    if res.get("code") != "0":
        return False, {}
    result = {}
    for item in (res.get("data") or []):
        aid = str(item.get("algoId", ""))
        if not aid:
            continue
        try:
            result[aid] = {
                "pnl": round(float(item.get("totalPnl") or 0.0), 2),
                "roi": round(float(item.get("pnlRatio") or 0.0) * 100.0, 2),
                "grid_pnl": round(float(item.get("gridProfit") or 0.0), 2),
                "float_pnl": round(float(item.get("floatProfit") or 0.0), 2),
                "lever": float(item.get("lever") or 3.0),
                "sz": round(float(item.get("sz") or 0.0), 2),
                "instId": item.get("instId", ""),
            }
        except Exception:
            continue
    return True, result
