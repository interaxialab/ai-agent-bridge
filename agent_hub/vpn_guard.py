"""
vpn_guard.py — Проверка подключения к японскому VPN (выходные адреса — VPN_EXPECTED_IPS в bridge_local.json)
для защиты от региональных блокировок при работе с агентами.
"""

import json
import urllib.request
import urllib.error
import time
from typing import Optional

import sys as _bsys, os as _bos  # корень мостов — для bridge_config
_bsys.path.insert(0, _bos.path.dirname(_bos.path.dirname(_bos.path.abspath(__file__))))
import bridge_config as cfg  # noqa: E402

_cache = {
    "checked_at": 0,
    "result": None
}

CACHE_TTL = 15  # секунд кэширования для снижения нагрузки на ip-api

def _parse_geo_response(data: dict) -> Optional[dict]:
    """Разбирает ответ ip-api.com, ipwho.is или ipinfo.io в единый словарь статуса VPN."""
    if not isinstance(data, dict):
        return None
    cc = (data.get("countryCode") or data.get("country_code") or "").strip().upper()
    country = (data.get("country") or "").strip()
    if not cc and len(country) == 2 and country.isalpha():
        cc = country.upper()
    ip = (data.get("query") or data.get("ip") or "").strip()
    city = (data.get("city") or "").strip()
    if not (cc or ip):
        return None
    is_jp = (cc == "JP" or ip in cfg.VPN_EXPECTED_IPS or "japan" in country.lower())
    return {
        "is_japan": is_jp,
        "ip": ip or "unknown",
        "country": country or ("Japan" if cc == "JP" else cc or "unknown"),
        "country_code": cc,
        "city": city or "unknown",
        "status": "ok" if is_jp else "warning",
        "message": "Японский VPN подключен (Токио)" if is_jp else f"Внимание: VPN не японский (текущая локация: {country or cc}, {city})",
    }


def check_japan_vpn(force: bool = False) -> dict:
    if not cfg.VPN_REQUIRED:  # по умолчанию проверка выключена, запросов наружу нет
        return {"is_japan": True, "ip": "unknown", "country": "unknown", "city": "unknown", "status": "ok",
                "message": "проверка выключена"}
    now = time.time()
    if not force and _cache["result"] and (now - _cache["checked_at"] < CACHE_TTL):
        return _cache["result"]

    urls = [
        "http://ip-api.com/json/?fields=status,country,countryCode,city,query,org",
        "https://ipinfo.io/json",
        "https://ipwho.is/",
    ]

    info = {"is_japan": False, "ip": "unknown", "country": "unknown", "city": "unknown", "status": "error", "message": "Ошибка проверки VPN (таймаут сети)"}

    for url in urls:
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "curl/7.68.0"})
            with urllib.request.urlopen(req, timeout=4) as resp:
                data = json.loads(resp.read().decode("utf-8", errors="replace"))
            parsed = _parse_geo_response(data)
            if parsed:
                info = parsed
                break
        except Exception:
            continue

    _cache["checked_at"] = now
    _cache["result"] = info
    return info

if __name__ == "__main__":
    res = check_japan_vpn(force=True)
    print("Результат проверки VPN:")
    print(json.dumps(res, indent=2, ensure_ascii=False))
