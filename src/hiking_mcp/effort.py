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


def din_hours(distance_km: float, ascent_m: float, descent_m: float) -> float:
    """DIN 33466 健行時間（德奧阿爾卑斯協會等採用的公開公式）：
    水平 4 公里／小時、上升 300 公尺／小時、下降 500 公尺／小時；
    總時間 = 較大者 ＋ 較小者的一半。不含休息。"""
    h = max(0.0, distance_km) / 4
    v = max(0.0, ascent_m) / 300 + max(0.0, descent_m) / 500
    return round(max(h, v) + min(h, v) / 2, 2)


def naismith_hours(distance_km: float, ascent_m: float, descent_m: float) -> float:
    """Naismith 法則（含 Langmuir 下坡修正的簡化版）：5 km/h，每上升 600 公尺加 1 小時，陡下坡每 300 公尺加 10 分鐘。"""
    return max(0.0, distance_km) / 5 + max(0.0, ascent_m) / 600 + max(0.0, descent_m) / 300 * (10 / 60)


def effort_km_hours(distance_km: float, ascent_m: float, descent_m: float) -> float:
    """瑞士「體力公里」：公里 + 上升/100 + 陡下坡/150，以每小時 4 體力公里計。"""
    return (max(0.0, distance_km) + max(0.0, ascent_m) / 100 + max(0.0, descent_m) / 150) / 4


def time_range(distance_km: float, ascent_m: float, descent_m: float) -> list[float]:
    """三個公開公式的最小～最大值，當作合理時間區間（小時）。"""
    vals = [din_hours(distance_km, ascent_m, descent_m), naismith_hours(distance_km, ascent_m, descent_m),
            effort_km_hours(distance_km, ascent_m, descent_m)]
    return [round(min(vals), 2), round(max(vals), 2)]


def times(distance_km: float | None, ascent_m: float | None, descent_m: float | None, out_and_back: bool = False) -> dict:
    """單程（與來回）預估時間，小時；另附三個公式的時間區間。"""
    if distance_km is None:
        return {}
    up, down = ascent_m or 0, descent_m or 0
    out = {"time_h": din_hours(distance_km, up, down), "time_range_h": time_range(distance_km, up, down)}
    if out_and_back:
        out["round_trip_h"] = din_hours(distance_km * 2, up + down, down + up)
        out["round_trip_range_h"] = time_range(distance_km * 2, up + down, down + up)
    return out


# 線性掃描：先找每個點的開頭標籤，內容只看到下一個點之前（最多 2000 字），避免惡意檔案造成 O(n²)
_START = re.compile(r"<(?:trkpt|rtept)(?=[\s/>])([^<>]{0,500})>")
MAX_POINTS = 500_000
_ATTR = re.compile(r'\b(lat|lon)\s*=\s*["\']([-\d.eE+]+)["\']')
_ELE = re.compile(r"<ele>\s*([-\d.eE+]+)\s*</ele>")
# 量詞不重疊、長度有上限（資安審查：原本的 \s*([^<]+?)\s* 在沒有結尾標籤時會 O(n³) 回溯）
_TIME = re.compile(r"<time>([^<]{1,64})</time>")
MAX_GPX_BYTES = 20 * 1024 * 1024


def analyze_gpx(text: str) -> dict:
    """解析 GPX（只用正規表示式讀點，不解析 XML 實體，避免 XXE／實體爆炸）並估算行程時間。
    有時間戳記時另外算出實際移動時間與速度係數（實際 ÷ DIN 預估）。"""
    import datetime as _dt
    from math import asin, cos, exp, radians, sin, sqrt

    if len(text) > MAX_GPX_BYTES:
        raise ValueError("GPX 檔案太大（上限 20 MB）")
    pts = []
    for k, m in enumerate(_START.finditer(text)):   # 逐一處理，不先把所有比對結果放進記憶體
        if k > MAX_POINTS:
            raise ValueError("GPX 軌跡點太多（上限 50 萬點）")
        attrs = m.group(1)
        if attrs.rstrip().endswith("/"):
            body = ""
        else:
            body = text[m.end(): m.end() + 2000]
            cut = min((i for i in (body.find("<trkpt"), body.find("<rtept")) if i >= 0), default=len(body))
            body = body[:cut]
        a = dict(_ATTR.findall(attrs))
        if "lat" not in a or "lon" not in a:
            continue
        e = _ELE.search(body or "")
        tm = _TIME.search(body or "")
        ts = None
        if tm:
            try:
                ts = _dt.datetime.fromisoformat(tm.group(1).strip().replace("Z", "+00:00")).timestamp()
            except ValueError:
                ts = None
        try:
            lat, lon = float(a["lat"]), float(a["lon"])
            ele = float(e.group(1)) if e else None
        except ValueError:
            continue
        if not (-90 <= lat <= 90 and -180 <= lon <= 180) or (ele is not None and not -500 < ele < 9000):
            continue
        pts.append((lat, lon, ele, ts))
        if len(pts) > MAX_POINTS:
            raise ValueError("GPX 軌跡點太多（上限 50 萬點）")
    if len(pts) < 2:
        raise ValueError("GPX 裡找不到軌跡點")

    def hav(p, q):
        la1, lo1, la2, lo2 = map(radians, (p[0], p[1], q[0], q[1]))
        return 2 * 6371000 * asin(sqrt(sin((la2 - la1) / 2) ** 2 + cos(la1) * cos(la2) * sin((lo2 - lo1) / 2) ** 2))

    dist = 0.0
    tobler_h = 0.0
    moving_s = 0.0
    for p, q in zip(pts, pts[1:]):
        d = hav(p, q)
        dist += d
        if p[2] is not None and q[2] is not None and d > 0:
            slope = (q[2] - p[2]) / d
            kmh = 6 * exp(-3.5 * abs(slope + 0.05))       # Tobler 健行函數
            tobler_h += d / 1000 / max(kmh, 0.3)
        else:
            tobler_h += d / 1000 / 5
        if p[3] is not None and q[3] is not None:
            dt = q[3] - p[3]
            if 0 < dt < 600 and d / dt >= 0.15:          # 每秒 0.15 公尺以上、間隔 10 分鐘內才算在移動
                moving_s += dt
    eles = [p[2] for p in pts if p[2] is not None]
    up = down = 0.0
    if len(eles) >= 2:
        sm = [sum(eles[max(0, i - 1): i + 2]) / len(eles[max(0, i - 1): i + 2]) for i in range(len(eles))]
        ref = sm[0]
        for v in sm[1:]:
            if v - ref >= 5:
                up += v - ref
                ref = v
            elif ref - v >= 5:
                down += ref - v
                ref = v
    km = round(dist / 1000, 2)
    din = din_hours(km, up, down)
    out = {
        "points": len(pts), "distance_km": km, "ascent_m": round(up), "descent_m": round(down),
        "max_ele_m": round(max(eles)) if eles else None, "min_ele_m": round(min(eles)) if eles else None,
        "has_elevation": bool(eles), "din_h": din, "tobler_h": round(tobler_h, 2),
        **(effort(km, up) or {}),
        "start": {"lat": pts[0][0], "lon": pts[0][1], "nav_url": nav_url(pts[0][0], pts[0][1])},
    }
    stamps = [p[3] for p in pts if p[3] is not None]
    if len(stamps) >= 2 and stamps[-1] > stamps[0]:
        out["elapsed_h"] = round((stamps[-1] - stamps[0]) / 3600, 2)
        out["moving_h"] = round(moving_s / 3600, 2)
        if din > 0 and moving_s > 0:
            out["pace_factor"] = round(moving_s / 3600 / din, 2)   # <1 比標準快，>1 比標準慢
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
