"""路線體力等級與登山口導航（百岳、小百岳、林業署步道共用）。

體力等級用「體力公里」= 距離（公里）＋ 上升（公尺）÷ 100，也就是每爬升 100 公尺算多走 1 公里
（歐洲健行常用的 Leistungskilometer 概念）。只看距離與爬升，不含海拔、路況、天候；
高海拔另外用 high_altitude 標示。官方分級（例如林業署 1–6 級）會把高海拔、路況一併算進去，兩者用途不同。
"""

from __future__ import annotations

import re
from functools import lru_cache
from importlib.resources import files

# (體力公里上限, 等級, 中文, 英文)
EFFORT_SCALE = [
    (2, 1, "輕鬆", "Easy"),
    (4, 2, "簡單", "Light"),
    (7, 3, "中等", "Moderate"),
    (11, 4, "稍難", "Challenging"),
    (16, 5, "困難", "Hard"),
    (float("inf"), 6, "很困難", "Very hard"),
]
HIGH_ALTITUDE_M = 3000

NAV = "https://www.google.com/maps/dir/?api=1&destination="


def nav_url(lat: float, lon: float) -> str:
    """Google 地圖導航連結（官方 Maps URLs 格式），手機會直接開導航。"""
    return f"{NAV}{lat:.6f},{lon:.6f}"


def effort(distance_km: float | None, ascent_m: float | None) -> dict | None:
    if distance_km is None:
        return None
    km = round(float(distance_km) + max(0.0, float(ascent_m or 0)) / 100, 1)
    for limit, level, zh, en in EFFORT_SCALE:
        if km < limit:
            return {"effort_km": km, "effort_level": level, "effort_label": zh, "effort_label_en": en}
    return None  # 不會到這裡


def scale() -> list[dict]:
    prev = 0
    out = []
    for limit, level, zh, en in EFFORT_SCALE:
        out.append({"level": level, "label": zh, "label_en": en, "from_km": prev, "to_km": None if limit == float("inf") else limit})
        prev = limit
    return out


_TRKPT = re.compile(r'<trkpt lat="([-\d.]+)" lon="([-\d.]+)">(?:<ele>([-\d.]+)</ele>)?')


@lru_cache(maxsize=512)
def gpx_endpoints(file: str) -> list[dict]:
    """GPX 軌跡的起點與終點（終點離起點超過 300 公尺才算另一個登山口）。"""
    try:
        text = files("hiking_mcp").joinpath("data", "tracks", file).read_text(encoding="utf-8")
    except (FileNotFoundError, OSError):
        return []
    pts = _TRKPT.findall(text)
    if not pts:
        return []
    def mk(p, role):
        lat, lon = float(p[0]), float(p[1])
        return {"role": role, "lat": lat, "lon": lon, "ele": round(float(p[2])) if p[2] else None, "nav_url": nav_url(lat, lon)}
    first, last = mk(pts[0], "start"), mk(pts[-1], "end")
    from math import asin, cos, radians, sin, sqrt
    la1, lo1, la2, lo2 = map(radians, (first["lat"], first["lon"], last["lat"], last["lon"]))
    d = 2 * 6371000 * asin(sqrt(sin((la2 - la1) / 2) ** 2 + cos(la1) * cos(la2) * sin((lo2 - lo1) / 2) ** 2))
    return [first, last] if d > 300 else [first]
