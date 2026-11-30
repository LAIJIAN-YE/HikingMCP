"""百岳山區的登山天氣評分：未來 7 天哪一天、哪一區比較適合爬山。

資料：Open-Meteo 逐時預報（免金鑰，CC BY 4.0），用每個山區最高點的座標與海拔查詢，
不會送出任何使用者資料，只有固定的山區座標。

天氣警特報：中央氣象署開放資料（W-C0033-001，各縣市目前生效的警特報）。需要環境變數
CWA_API_KEY（本機可放在 .env）；沒有金鑰時只用 Open-Meteo。金鑰放在 HTTP header，不放網址。

判斷分兩層：
1. 直接排除（不建議出發）：前三天累積雨量太多、稜線陣風太強、行走時段雨量太大，
   或該縣市行走時段有大雨、豪雨、颱風特報。
2. 其餘從 100 分扣分：降雨、午後雷雨、風、溫度、展望（雲量）、路況（前幾天的雨）。
只看行走時段 05:00–14:00，因為台灣高山常有午後雷雨，一般建議中午前後下山。

這是參考用的粗略判斷，山區天氣變化快，出發前請以中央氣象署最新預報為準。
"""

from __future__ import annotations

import asyncio
import json
import datetime as dt
import logging
import os
import time
from pathlib import Path
from dataclasses import dataclass, field
from functools import lru_cache

import httpx

from . import extras
from .timeutil import stamp, today_tw

SOURCE = "天氣預報：Open-Meteo.com（CC BY 4.0）；天氣警特報：中央氣象署開放資料"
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

# 中央氣象署警特報
CWA_WARN_API = "https://opendata.cwa.gov.tw/api/v1/rest/datastore/W-C0033-001"
WARN_TTL = 30 * 60  # 警特報更新得比預報快
RETRY = 5 * 60  # 上游抓失敗時，5 分鐘後再試
WARN_STALE = 2 * 3600  # 警特報超過 2 小時沒更新成功，就不再當作已套用
WARN_PENALTY = 10  # 強風、低溫、濃霧等特報：扣分並顯示，不直接排除
log = logging.getLogger(__name__)


def warn_vetoes(phenomena: str) -> bool:
    """大雨、豪雨、大豪雨、超大豪雨、颱風：直接排除。"""
    return "雨" in phenomena or "颱風" in phenomena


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


def score_day(d: DayInput, alerts: list[str] | tuple = ()) -> dict:
    """回傳 {score, level, reasons, summary}。level：good／fair／poor。

    alerts：該地點所在縣市、這天行走時段生效的警特報現象，例如 ["豪雨", "陸上強風"]。
    """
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
    if alerts:
        summary["warn"] = list(alerts)
    severe = [a for a in alerts if warn_vetoes(a)]
    mild = [a for a in alerts if not warn_vetoes(a)]

    # codes 給網頁依語言組字；reasons 是中文，給 MCP 工具直接用
    vetoes = []
    if d.rain72 >= VETO_RAIN_72H:
        vetoes.append(("v_rain72", f"前三天累積雨量約 {d.rain72:.0f} mm，可能坍方或溪水暴漲"))
    if gust >= VETO_GUST:
        vetoes.append(("v_gust", f"陣風可達 {gust:.0f} km/h，稜線上很危險"))
    if rain >= VETO_WALK_RAIN:
        vetoes.append(("v_rain", f"行走時段雨量約 {rain:.0f} mm"))
    if severe:
        vetoes.insert(0, ("v_warn", f"中央氣象署發布{'、'.join(severe)}特報"))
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
        (WARN_PENALTY if mild else 0, "warn", f"中央氣象署發布{'、'.join(mild)}特報"),
    ]
    score = round(100 - sum(p[0] for p in pens))
    top = [p for p in sorted(pens, key=lambda x: (x[1] != "warn", -x[0])) if p[0] >= 3][:3]  # 特報一定列出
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
        r = merged.setdefault(g["name"], {"kind": "baiyue", "name": g["name"], "county": "", "counties": [],
                                          "peaks": [], "ele": -1})
        r["peaks"] += [x for x in g["peaks"] if x not in r["peaks"]]
        r["counties"] += [c for c in _counties_near(pts) if c not in r["counties"]]
        if top["ele"] > r["ele"]:
            r.update(lat=round(top["lat"], 4), lon=round(top["lon"], 4), ele=int(top["ele"]))
    return list(merged.values())


def _county(s: str) -> str:
    return (s or "").split("、")[0].replace("台", "臺").strip()


def _counties_near(pts: list[dict]) -> list[str]:
    """百岳山區跨好幾個縣市：每個路網點取最近的中級山所在縣市（用來對應縣市警特報）。"""
    mids = [(m["lat"], m["lon"], m["county"]) for m in extras.mid_peaks()["peaks"] if m.get("county")]
    out: list[str] = []
    for n in pts[:: max(1, len(pts) // 25)]:  # 抽樣就夠了
        c = min(mids, key=lambda m: (m[0] - n["lat"]) ** 2 + (m[1] - n["lon"]) ** 2)[2]
        if c not in out:
            out.append(c)
    return out


def _small_regions() -> list[dict]:
    """小百岳：每座山各自評分，用山頂座標與標高。"""
    out = []
    for x in extras.small100()["peaks"]:
        c = x.get("coords") or {}
        if c.get("lat") is None or c.get("lon") is None or not x.get("height_m"):
            continue
        out.append({"kind": "small", "name": x["name"], "county": _county(x.get("district", "")),
                    "counties": [c.replace("台", "臺").strip() for c in x.get("district", "").split("、") if c.strip()],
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
        out.append({"kind": "mid", "name": f"{county} {band:,}–{band + 499:,} m", "county": county, "counties": [county],
                    "band": band, "count": len(pts), "rep": rep_["name"], "peaks": names[:MID_PEAKS_SHOWN],
                    "lat": round(rep_["lat"], 4), "lon": round(rep_["lon"], 4), "ele": int(rep_["ele"])})
    return out


@lru_cache(maxsize=1)
def _regions() -> tuple[dict, ...]:
    return tuple(_baiyue_regions() + _small_regions() + _mid_regions())


def regions() -> list[dict]:
    """百岳山區、小百岳、中級山（依縣市與海拔帶分組）要評分的地點。"""
    return list(_regions())  # 靜態資料算一次就好（約 0.4 秒）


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


Warnings = dict[str, list[tuple[str, dt.datetime, dt.datetime]]]


def parse_warnings(payload: dict) -> Warnings:
    """W-C0033-001 → {縣市: [(現象, 開始, 結束)]}，時間是台灣時間（不含時區）。"""
    out: Warnings = {}
    locs = ((payload or {}).get("records") or {}).get("location") or []
    for loc in locs:
        name = str(loc.get("locationName") or "").replace("台", "臺")
        hz = ((loc.get("hazardConditions") or {}).get("hazards")) or []
        for h in hz if isinstance(hz, list) else []:
            info, vt = h.get("info") or {}, h.get("validTime") or {}
            try:
                start = dt.datetime.strptime(vt["startTime"], "%Y-%m-%d %H:%M:%S")
                end = dt.datetime.strptime(vt["endTime"], "%Y-%m-%d %H:%M:%S")
            except (KeyError, TypeError, ValueError):
                continue
            phen = str(info.get("phenomena") or "").strip()
            if name and phen:
                out.setdefault(name, []).append((phen, start, end))
    return out


def active_alerts(warnings: Warnings, counties: list[str], day: dt.date) -> list[str]:
    """這些縣市在 day 的行走時段（05:00–14:00）有效的特報現象。"""
    w0 = dt.datetime.combine(day, dt.time(WALK_START))
    w1 = dt.datetime.combine(day, dt.time(WALK_END))
    out: list[str] = []
    for c in counties:
        for phen, start, end in warnings.get(c, []):
            if start < w1 and end > w0 and phen not in out:
                out.append(phen)
    return out


def _cwa_key() -> str:
    """環境變數 CWA_API_KEY；本機開發時也讀目前目錄或專案根目錄（src 的上一層）的 .env。"""
    key = os.environ.get("CWA_API_KEY", "").strip()
    for env in (Path.cwd() / ".env", Path(__file__).resolve().parents[2] / ".env"):
        if key:
            break
        if env.is_file():
            for line in env.read_text(encoding="utf-8").splitlines():
                if line.startswith("CWA_API_KEY="):
                    key = line.split("=", 1)[1].strip()
    return key


async def _fetch_warnings(key: str) -> Warnings:
    async with httpx.AsyncClient(timeout=20.0, headers={"User-Agent": "hiking-mcp", "Authorization": key}) as c:
        r = await c.get(CWA_WARN_API, params={"format": "JSON"})
        r.raise_for_status()
        data = r.json()
    if not isinstance(data, dict) or str(data.get("success")).lower() != "true":
        raise ValueError("警特報資料格式不符")
    return parse_warnings(data)


FAIL_WAIT = 60  # 完全沒有資料時，失敗後 60 秒內直接回錯誤，不再打上游


class UpstreamDown(Exception):
    """Open-Meteo 抓不到而且沒有可用的舊資料；reason 只含錯誤類型、狀態碼與上游的簡短說明，不含網址。"""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


def _reason(e: Exception) -> str:
    if isinstance(e, httpx.HTTPStatusError):
        why = ""
        try:
            body = e.response.json()
            why = str(body.get("reason", ""))[:120] if isinstance(body, dict) else ""
        except ValueError:
            pass
        return f"HTTP {e.response.status_code}" + (f"：{why}" if why else "")
    return type(e).__name__


class _Cache:
    def __init__(self) -> None:
        self.data: dict | None = None
        self.fcs: list[dict] | None = None
        self.fc_at = 0.0
        self.fc_retry = 0.0
        self.fc_fail_until = 0.0
        self.fc_error = ""
        self.warn: Warnings = {}
        self.warn_got: float | None = None  # 上次成功取得警特報的時間
        self.warn_next = 0.0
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


def build_outlook(regs: list[dict], forecasts: list[dict], first: dt.date,
                  warnings: Warnings | None = None, warnings_ok: bool = False, warnings_enabled: bool = False) -> dict:
    warnings = warnings or {}
    out = []
    for reg, fc in zip(regs, forecasts):
        hourly = fc.get("hourly") if isinstance(fc, dict) else None
        counties = reg.get("counties") or ([reg["county"]] if reg.get("county") else [])
        days = [
            {"date": day.isoformat(), **score_day(d, active_alerts(warnings, counties, day))}
            for day, d in days_from_hourly(hourly or {}, first)
        ]
        out.append({**reg, "days": days})
    return {"source": SOURCE, "note": NOTE, "updated": stamp(), "warnings_enabled": warnings_enabled,
            "warnings_checked": warnings_ok, "regions": out}


async def outlook() -> dict:
    """百岳山區、小百岳、中級山未來 7 天的評分。

    預報快取 3 小時、警特報快取 30 分鐘，任一個更新就重算。預報抓不到時用 12 小時內的舊資料，
    再舊就丟出例外；警特報抓不到時沿用 2 小時內的上一份，再舊就不套用，並在 warnings_checked 標示。
    上游失敗後 5 分鐘內不重試。
    """
    async with _cache.lock:
        now = time.monotonic()
        key = _cwa_key()
        fc_fresh = _cache.fcs is not None and (now - _cache.fc_at < TTL or now < _cache.fc_retry)
        warn_fresh = not key or now < _cache.warn_next
        if _cache.data is not None and fc_fresh and warn_fresh:
            return _cache.data
        if _cache.fcs is None and now < _cache.fc_fail_until:
            raise UpstreamDown(_cache.fc_error)
        regs = regions()
        if not fc_fresh:
            try:
                _cache.fcs = await _fetch(regs)
                _cache.fc_at = now
            except (httpx.HTTPError, ValueError) as e:
                if _cache.fcs is None or now - _cache.fc_at >= STALE_MAX:
                    _cache.fcs, _cache.data = None, None
                    _cache.fc_error, _cache.fc_fail_until = _reason(e), now + FAIL_WAIT
                    log.warning("Open-Meteo 預報取得失敗：%s", _cache.fc_error)
                    raise UpstreamDown(_cache.fc_error) from e
                _cache.fc_retry = now + RETRY  # 先用舊資料，過一陣子再試，不要每個請求都打上游
        if key and not warn_fresh:
            try:
                _cache.warn = await _fetch_warnings(key)
                _cache.warn_got = now
                _cache.warn_next = now + WARN_TTL
            except (httpx.HTTPError, ValueError) as e:
                # 只記錯誤類型：例外訊息可能帶有請求內容，不寫進記錄
                log.warning("中央氣象署警特報取得失敗：%s", type(e).__name__)
                _cache.warn_next = now + RETRY
        checked = bool(key) and _cache.warn_got is not None and now - _cache.warn_got < WARN_STALE
        _cache.data = build_outlook(regs, _cache.fcs, today_tw(), _cache.warn if checked else {}, checked, bool(key))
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
            "warnings_enabled": data.get("warnings_enabled", False),
            "warnings_checked": data.get("warnings_checked", False),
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
