"""百岳山區的登山天氣評分：未來 7 天哪一天、哪一區比較適合爬山。

資料：Open-Meteo 逐時預報（免金鑰，CC BY 4.0），用每個山區最高點的座標與海拔查詢，
不會送出任何使用者資料，只有固定的山區座標。

判斷分兩層：
1. 直接排除（不建議出發）：前三天累積雨量太多、稜線陣風太強、行走時段雨量太大。
2. 其餘從 100 分扣分：降雨、午後雷雨、風、溫度、展望（雲量）、路況（前幾天的雨）。
只看行走時段 05:00–14:00，因為台灣高山常有午後雷雨，一般建議中午前後下山。

這是參考用的粗略判斷，山區天氣變化快，出發前請以中央氣象署最新預報為準。
"""

from __future__ import annotations

import asyncio
import json
import datetime as dt
import time
from dataclasses import dataclass, field

import httpx

from . import extras
from .timeutil import stamp, today_tw

SOURCE = "天氣預報：Open-Meteo.com（CC BY 4.0）"
NOTE = (
    "以每個山區最高點的座標與海拔估算，只看 05:00–14:00 的行走時段。"
    "山區天氣變化快，這只是參考，出發前請以中央氣象署最新預報與警特報為準。"
)
API = "https://api.open-meteo.com/v1/forecast"
HOURLY = (
    "precipitation_probability,precipitation,wind_gusts_10m,"
    "apparent_temperature,cloud_cover,cape"
)
DAYS = 7
PAST_DAYS = 3
WALK_START, WALK_END = 5, 14  # 行走時段 [05:00, 14:00]
STORM_START = 11  # 午後對流從中午前後開始
TTL = 3 * 3600  # 預報每 3 小時更新一次就夠了
STALE_MAX = 12 * 3600  # 上游掛掉時，舊資料最多再用 12 小時

# 直接排除的門檻
VETO_RAIN_72H = 200.0  # mm：前三天累積雨量，坍方、溪水暴漲風險
VETO_GUST = 70.0  # km/h：稜線上很難站穩
VETO_WALK_RAIN = 20.0  # mm：行走時段的雨量

GOOD, FAIR = 80, 60


def _ramp(x: float, lo: float, hi: float) -> float:
    """x 在 lo 以下是 0，hi 以上是 1，中間線性。"""
    if x <= lo:
        return 0.0
    if x >= hi:
        return 1.0
    return (x - lo) / (hi - lo)


def _num(v) -> float | None:
    return float(v) if isinstance(v, (int, float)) and not isinstance(v, bool) else None


@dataclass
class DayInput:
    """一天行走時段的逐時預報，加上出發前 72 小時的累積雨量。"""

    pop: list[float] = field(default_factory=list)  # 降雨機率 %
    rain: list[float] = field(default_factory=list)  # 雨量 mm
    gust: list[float] = field(default_factory=list)  # 陣風 km/h
    feel: list[float] = field(default_factory=list)  # 體感溫度 °C
    cloud: list[float] = field(default_factory=list)  # 雲量 %
    cape: list[float] = field(default_factory=list)  # 對流可用位能 J/kg（只算午後）
    rain72: float = 0.0


def score_day(d: DayInput) -> dict:
    """回傳 {score, level, reasons, summary}。level：good／fair／poor。"""
    pop = max(d.pop, default=0.0)
    rain = sum(d.rain)
    gust = max(d.gust, default=0.0)
    cold = min(d.feel, default=10.0)
    hot = max(d.feel, default=10.0)
    cloud = sum(d.cloud) / len(d.cloud) if d.cloud else 0.0
    cape = max(d.cape, default=0.0)
    summary = {
        "pop": round(pop),
        "rain": round(rain, 1),
        "gust": round(gust),
        "feel_min": round(cold),
        "feel_max": round(hot),
        "cloud": round(cloud),
        "rain72": round(d.rain72),
    }

    # codes 給網頁依語言組字；reasons 是中文，給 MCP 工具直接用
    vetoes = []
    if d.rain72 >= VETO_RAIN_72H:
        vetoes.append(("v_rain72", f"前三天累積雨量約 {d.rain72:.0f} mm，可能坍方或溪水暴漲"))
    if gust >= VETO_GUST:
        vetoes.append(("v_gust", f"陣風可達 {gust:.0f} km/h，稜線上很危險"))
    if rain >= VETO_WALK_RAIN:
        vetoes.append(("v_rain", f"行走時段雨量約 {rain:.0f} mm"))
    if vetoes:
        return {"score": 0, "level": "poor", "veto": True, "codes": [c for c, _ in vetoes],
                "reasons": [r for _, r in vetoes], "summary": summary}

    # (扣分, 代碼, 原因)；權重加起來 100
    pens = [
        (25 * _ramp(pop, 10, 80), "pop", f"降雨機率 {pop:.0f}%"),
        (10 * _ramp(rain, 0.5, 10), "rain", f"雨量約 {rain:.1f} mm"),
        (15 * _ramp(cape, 300, 1500), "storm", "午後可能有雷雨"),
        (15 * _ramp(gust, 30, 70), "gust", f"陣風 {gust:.0f} km/h"),
        (10 * max(_ramp(-cold, 0, 10), _ramp(hot, 32, 38)),
         "cold" if cold < 0 else "hot", f"體感低溫 {cold:.0f}°C" if cold < 0 else f"體感高溫 {hot:.0f}°C"),
        (15 * _ramp(cloud, 30, 90), "cloud", f"雲量 {cloud:.0f}%，展望可能不好"),
        (10 * _ramp(d.rain72, 20, 150), "wet", f"前三天累積雨量約 {d.rain72:.0f} mm，路面濕滑"),
    ]
    score = round(100 - sum(p[0] for p in pens))
    top = [p for p in sorted(pens, key=lambda x: -x[0]) if p[0] >= 3][:3]
    level = "good" if score >= GOOD else "fair" if score >= FAIR else "poor"
    return {"score": score, "level": level, "veto": False, "codes": [c for _, c, _ in top],
            "reasons": [r for _, _, r in top], "summary": summary}


KINDS = ("baiyue", "small", "mid")


def _baiyue_regions() -> list[dict]:
    """百岳：行程規劃的山區，每區用最高點代表（山頂的天氣最嚴苛）。

    路網裡同一個山區可能分成好幾塊不相連的群組（例如合歡群峰），天氣上視為同一區。
    """
    p = extras.planner()
    nodes = {n["id"]: n for n in p["nodes"]}
    merged: dict[str, dict] = {}
    for g in p["groups"]:
        pts = [nodes[i] for i in g["nodes"] if i in nodes and nodes[i].get("ele") is not None]
        if not pts:
            continue
        top = max(pts, key=lambda n: n["ele"])
        r = merged.setdefault(g["name"], {"kind": "baiyue", "name": g["name"], "county": "", "peaks": [], "ele": -1})
        r["peaks"] += [x for x in g["peaks"] if x not in r["peaks"]]
        if top["ele"] > r["ele"]:
            r.update(lat=round(top["lat"], 4), lon=round(top["lon"], 4), ele=int(top["ele"]))
    return list(merged.values())


def _county(s: str) -> str:
    return (s or "").split("、")[0].replace("台", "臺").strip()


def _small_regions() -> list[dict]:
    """小百岳：每座山各自評分，用山頂座標與標高。"""
    out = []
    for x in extras.small100()["peaks"]:
        c = x.get("coords") or {}
        if c.get("lat") is None or c.get("lon") is None or not x.get("height_m"):
            continue
        out.append({"kind": "small", "name": x["name"], "county": _county(x.get("district", "")),
                    "peaks": [x["name"]], "lat": round(c["lat"], 4), "lon": round(c["lon"], 4),
                    "ele": int(x["height_m"])})
    return out


MID_PEAKS_SHOWN = 8


def _mid_regions() -> list[dict]:
    """中級山：一千多座逐座查會超過免費額度，依「縣市 × 500 m 海拔帶」分組，
    每組取最接近組中心的那座山代表（座標與標高都用它的）。"""
    groups: dict[tuple[str, int], list[dict]] = {}
    for x in extras.mid_peaks()["peaks"]:
        if x.get("county") and x.get("band") and x.get("lat") is not None and x.get("lon") is not None and x.get("ele"):
            groups.setdefault((x["county"], int(x["band"])), []).append(x)
    out = []
    for (county, band), pts in sorted(groups.items()):
        clat = sum(p["lat"] for p in pts) / len(pts)
        clon = sum(p["lon"] for p in pts) / len(pts)
        rep_ = min(pts, key=lambda p: (p["lat"] - clat) ** 2 + (p["lon"] - clon) ** 2)
        names = [p["name"] for p in sorted(pts, key=lambda p: -p["ele"])]
        out.append({"kind": "mid", "name": f"{county} {band:,}–{band + 499:,} m", "county": county,
                    "band": band, "count": len(pts), "rep": rep_["name"], "peaks": names[:MID_PEAKS_SHOWN],
                    "lat": round(rep_["lat"], 4), "lon": round(rep_["lon"], 4), "ele": int(rep_["ele"])})
    return out


def regions() -> list[dict]:
    """百岳山區、小百岳、中級山（依縣市與海拔帶分組）要評分的地點。"""
    return _baiyue_regions() + _small_regions() + _mid_regions()


def days_from_hourly(hourly: dict, first: dt.date, days: int = DAYS) -> list[tuple[dt.date, DayInput]]:
    """把 Open-Meteo 的逐時資料（台灣時間）切成每天的行走時段。"""
    times = hourly.get("time") or []
    idx = {t: i for i, t in enumerate(times)}

    def col(name: str) -> list:
        v = hourly.get(name) or []
        return v if len(v) == len(times) else [None] * len(times)

    pop, rain, gust, feel, cloud, cape = (col(k) for k in (
        "precipitation_probability", "precipitation", "wind_gusts_10m",
        "apparent_temperature", "cloud_cover", "cape"))
    out = []
    for k in range(days):
        day = first + dt.timedelta(days=k)
        start = dt.datetime.combine(day, dt.time(WALK_START))
        d = DayInput()
        for h in range(WALK_START, WALK_END + 1):
            i = idx.get(f"{day.isoformat()}T{h:02d}:00")
            if i is None:
                continue
            for arr, src in ((d.pop, pop), (d.rain, rain), (d.gust, gust), (d.feel, feel), (d.cloud, cloud)):
                v = _num(src[i])
                if v is not None:
                    arr.append(v)
            if h >= STORM_START and (v := _num(cape[i])) is not None:
                d.cape.append(v)
        if not d.pop and not d.rain:
            break  # 預報範圍外
        for h in range(72):
            t = (start - dt.timedelta(hours=72 - h)).strftime("%Y-%m-%dT%H:00")
            i = idx.get(t)
            if i is not None and (v := _num(rain[i])) is not None:
                d.rain72 += v
        out.append((day, d))
    return out


class _Cache:
    def __init__(self) -> None:
        self.data: dict | None = None
        self.at = 0.0
        self.lock = asyncio.Lock()


_cache = _Cache()


CHUNK = 100  # 一次請求最多帶幾個地點


async def _fetch(regs: list[dict]) -> list[dict]:
    out: list[dict] = []
    async with httpx.AsyncClient(timeout=30.0, headers={"User-Agent": "hiking-mcp"}) as c:
        for i in range(0, len(regs), CHUNK):
            out += await _fetch_chunk(c, regs[i:i + CHUNK])
    return out


async def _fetch_chunk(c: httpx.AsyncClient, regs: list[dict]) -> list[dict]:
    params = {
        "latitude": ",".join(str(r["lat"]) for r in regs),
        "longitude": ",".join(str(r["lon"]) for r in regs),
        "elevation": ",".join(str(r["ele"]) for r in regs),
        "hourly": HOURLY,
        "past_days": PAST_DAYS,
        "forecast_days": DAYS,
        "timezone": "Asia/Taipei",
    }
    r = await c.get(API, params=params)
    r.raise_for_status()
    data = r.json()
    if isinstance(data, dict):
        data = [data]
    if not isinstance(data, list) or len(data) != len(regs):
        raise ValueError("天氣資料格式不符")
    return data


def build_outlook(regs: list[dict], forecasts: list[dict], first: dt.date) -> dict:
    out = []
    for reg, fc in zip(regs, forecasts):
        hourly = fc.get("hourly") if isinstance(fc, dict) else None
        days = [
            {"date": day.isoformat(), **score_day(d)}
            for day, d in days_from_hourly(hourly or {}, first)
        ]
        out.append({**reg, "days": days})
    return {"source": SOURCE, "note": NOTE, "updated": stamp(), "regions": out}


async def outlook() -> dict:
    """百岳山區、小百岳、中級山未來 7 天的評分（伺服器端快取 3 小時）。上游失敗時會丟出例外。"""
    async with _cache.lock:
        age = time.monotonic() - _cache.at
        if _cache.data is not None and age < TTL:
            return _cache.data
        regs = regions()
        try:
            fcs = await _fetch(regs)
        except (httpx.HTTPError, ValueError):
            if _cache.data is not None and age < STALE_MAX:
                return _cache.data
            raise
        _cache.data = build_outlook(regs, fcs, today_tw())
        _cache.at = time.monotonic()
        return _cache.data


def _norm(s: str) -> str:
    return "".join(s.split()).lower()


def pick(data: dict, query: str = "", date: str = "", kind: str = "", county: str = "") -> dict:
    """依種類、縣市、山區名稱或山名篩選，並依分數排序；給 MCP 工具用。"""
    q = _norm(query)
    cty = _county(county)
    regs = [
        r for r in data["regions"]
        if (not kind or r.get("kind") == kind)
        and (not cty or cty in r.get("county", ""))
        and (not q or q in _norm(r["name"]) or any(q in _norm(p) for p in r["peaks"]))
    ]
    if date:
        ranked = []
        for r in regs:
            d = next((x for x in r["days"] if x["date"] == date), None)
            if d:
                ranked.append({"region": r["name"], "kind": r.get("kind"), "peaks": r["peaks"], **d})
        ranked.sort(key=lambda x: -x["score"])
        return {"date": date, "ranking": ranked}
    if len(regs) > 30:  # 太多就只給最佳日，避免回應太大
        return {"total": len(regs), "regions": [
            {"region": r["name"], "kind": r.get("kind"), "best": sorted(r["days"], key=lambda x: -x["score"])[:3]}
            for r in regs[:60]]}
    return {
        "regions": [
            {
                "region": r["name"],
                "kind": r.get("kind"),
                "peaks": r["peaks"],
                "best": sorted(r["days"], key=lambda x: -x["score"])[:3],
                "days": r["days"],
            }
            for r in regs
        ]
    }


__all__ = ["outlook", "pick", "regions", "web_body", "score_day", "DayInput", "days_from_hourly", "build_outlook"]


_web: dict = {"src": None, "body": b""}


def web_body(data: dict) -> bytes:
    """網頁用的精簡 JSON：拿掉中文原因（前端用 codes 依語言組字）、山名只留前 4 個；同一份預報只序列化一次。"""
    if _web["src"] is not data:
        slim = {
            "updated": data["updated"],
            "regions": [
                {
                    **{k: r[k] for k in ("kind", "name", "county", "ele", "lat", "lon") if k in r},
                    **({"band": r["band"], "count": r["count"]} if r.get("kind") == "mid" else {}),
                    "peaks": r["peaks"][:4],
                    "days": [{k: v for k, v in d.items() if k != "reasons"} for d in r["days"]],
                }
                for r in data["regions"]
            ],
        }
        _web["body"] = json.dumps(slim, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        _web["src"] = data
    return _web["body"]
