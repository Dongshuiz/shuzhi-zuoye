"""天气：Open-Meteo 免费接口 + 本地缓存兜底。

课堂演示往往断网，因此这里的契约是：
* 能联网 → 拉真实预报，写入缓存；
* 断网 / 超时 → 用缓存（`data/weather_cache.json`），并在结果里标注来源；
* 两者都没有 → 返回空预报，排程器按“无天气信息”处理，绝不因为天气挂掉。
"""

from __future__ import annotations

import json
import urllib.request
from dataclasses import dataclass
from datetime import date, timedelta
from pathlib import Path

# WMO 天气代码 → 中文
WMO = {
    0: "晴", 1: "少云", 2: "多云", 3: "阴",
    45: "雾", 48: "雾凇",
    51: "毛毛雨", 53: "毛毛雨", 55: "毛毛雨",
    61: "小雨", 63: "中雨", 65: "大雨",
    66: "冻雨", 67: "冻雨",
    71: "小雪", 73: "中雪", 75: "大雪", 77: "雪粒",
    80: "阵雨", 81: "阵雨", 82: "强阵雨",
    85: "阵雪", 86: "强阵雪",
    95: "雷雨", 96: "雷雨伴冰雹", 99: "雷雨伴冰雹",
}


@dataclass
class Weather:
    day: date
    code: int
    rain_prob: int
    temp_max: float | None
    source: str = "live"   # live | cache | none

    @property
    def text(self) -> str:
        return WMO.get(self.code, f"代码{self.code}")

    @property
    def is_bad(self) -> bool:
        return self.rain_prob >= 60 or self.code in (65, 82, 95, 96, 99, 71, 73, 75)

    def brief(self) -> str:
        temp = f"{self.temp_max:.0f}°C" if self.temp_max is not None else "—"
        return f"{self.text}，降水概率 {self.rain_prob}%，最高 {temp}"


def _fetch_open_meteo(lat: float, lon: float, start: date, end: date, timeout: float) -> dict[str, Weather]:
    url = (
        "https://api.open-meteo.com/v1/forecast"
        f"?latitude={lat}&longitude={lon}"
        "&daily=weather_code,precipitation_probability_max,temperature_2m_max"
        f"&timezone=Asia%2FShanghai&start_date={start.isoformat()}&end_date={end.isoformat()}"
    )
    with urllib.request.urlopen(url, timeout=timeout) as resp:
        payload = json.loads(resp.read().decode("utf-8"))
    daily = payload.get("daily", {})
    out: dict[str, Weather] = {}
    for i, day in enumerate(daily.get("time", [])):
        out[day] = Weather(
            day=date.fromisoformat(day),
            code=int(daily["weather_code"][i] or 0),
            rain_prob=int(daily.get("precipitation_probability_max", [0] * 99)[i] or 0),
            temp_max=daily.get("temperature_2m_max", [None] * 99)[i],
            source="live",
        )
    return out


def load_weather(
    lat: float,
    lon: float,
    start: date,
    end: date,
    cache_path: str | Path,
    timeout: float = 3.0,
    offline: bool = False,
) -> dict[str, Weather]:
    cache = Path(cache_path)
    if not offline:
        try:
            if lat and lon:
                return _fetch_open_meteo(lat, lon, start, end, timeout)
        except Exception:  # 网络、超时、限流、无坐标……都退回缓存
            pass

    if cache.exists():
        try:
            raw = json.loads(cache.read_text(encoding="utf-8"))
            out = {}
            for day, w in raw.items():
                out[day] = Weather(
                    day=date.fromisoformat(day),
                    code=int(w["code"]),
                    rain_prob=int(w["rain_prob"]),
                    temp_max=w.get("temp_max"),
                    source="cache",
                )
            return out
        except Exception:
            return {}
    return {}


def days_of(start: date, n: int) -> list[date]:
    return [start + timedelta(days=i) for i in range(n)]


def detect_location(timeout: float = 4.0) -> tuple[str, float, float] | None:
    """Approximate the computer's location from its public IP.

    This is intentionally best-effort: privacy-safe fallback is the project
    location, and manual coordinates in config always override this.
    """
    urls = (
        ("https://ipwho.is/?lang=zh-CN", "ipwho"),
        ("https://ipinfo.io/json", "ipinfo"),
    )
    for url, kind in urls:
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "ShotCall/1.0"})
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                data = json.loads(resp.read().decode("utf-8"))
            if kind == "ipwho":
                if data.get("success") is False:
                    continue
                lat, lon = data.get("latitude"), data.get("longitude")
                city = data.get("city") or data.get("region") or ""
            else:
                loc = str(data.get("loc") or "")
                if "," not in loc:
                    continue
                lat_s, lon_s = loc.split(",", 1)
                lat, lon = float(lat_s), float(lon_s)
                city = data.get("city") or data.get("region") or ""
            if lat is None or lon is None:
                continue
            lat, lon = float(lat), float(lon)
            if -90 <= lat <= 90 and -180 <= lon <= 180:
                return str(city).strip(), lat, lon
        except Exception:
            continue
    return None


def save_weather_cache(cache_path: str | Path, weathers: dict[str, Weather], merge: bool = True) -> None:
    """Write fetched weather into the local cache; keep older dates when merging."""
    cache = Path(cache_path)
    raw: dict[str, dict] = {}
    if merge and cache.exists():
        try:
            raw = json.loads(cache.read_text(encoding="utf-8"))
        except Exception:
            raw = {}
    for day, w in weathers.items():
        raw[day] = {"code": w.code, "rain_prob": w.rain_prob, "temp_max": w.temp_max}
    cache.parent.mkdir(parents=True, exist_ok=True)
    cache.write_text(json.dumps(raw, ensure_ascii=False, indent=2), encoding="utf-8")
