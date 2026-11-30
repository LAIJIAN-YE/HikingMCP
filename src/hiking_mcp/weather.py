"""百岳山區的登山天氣評分：未來 7 天哪一天、哪一區比較適合爬山。

資料：Open-Meteo 逐時預報（免金鑰，CC BY 4.0），用每個山區最高點的座標與海拔查詢，
不會送出任何使用者資料，只有固定的山區座標。

備援：Open-Meteo 抓不到時（例如共用 IP 被限流），改用中央氣象署各鄉鎮一週逐 12 小時預報
（F-D0047-003 起每 4 號一個縣市，共 22 縣市），每個地點取最近的鄉鎮，溫度依海拔粗略修正。
第二備援：氣象署也抓不到（或沒有金鑰）時，改用挪威氣象局 MET Norway（免金鑰，可指定海拔，每個地點一次請求）。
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


# 中央氣象署鄉鎮一週預報（備援）
CWA_TOWN_API = "https://opendata.cwa.gov.tw/api/v1/rest/datastore/F-D0047-093"
CWA_WEEK_IDS = [f"F-D0047-{3 + 4 * i:03d}" for i in range(22)]  # 22 縣市，宜蘭縣 003、桃園市 007…
CWA_BATCH = 5  # 一次最多帶 5 個縣市
CWA_ELEMENTS = "12小時降雨機率,最低體感溫度,最高體感溫度,風速,天氣現象"
CWA_TTL = 3600  # 用備援時，1 小時後再試 Open-Meteo
TOWN_REF_ELE = 200  # 鄉鎮預報大約代表的海拔（m），用來推山頂溫度
LAPSE = 0.006  # 每升高 1 m 降溫 0.006°C
LIMITED_WAIT = 3600  # Open-Meteo 回 429（額度用完）時，1 小時內不再試
SOURCE_CWA = "天氣預報：中央氣象署鄉鎮一週預報（Open-Meteo 暫時無法使用，改用備援）；天氣警特報：中央氣象署開放資料"
# 天氣現象代碼 → 大約的雲量 %
CWA_CLOUD = {1: 10, 2: 30, 3: 50, 4: 70, 5: 80, 6: 85, 7: 95}

# 挪威氣象局 MET Norway Locationforecast（第二備援，免金鑰，CC BY 4.0）
# 使用規範：User-Agent 要能識別並附聯絡方式、座標最多 4 位小數、要快取、每秒不超過 20 次。
MET_API = "https://api.met.no/weatherapi/locationforecast/2.0/complete"
MET_UA = "hiking-mcp/1.0 https://hiking-web.onrender.com"
MET_CONCURRENCY = 6
MET_MIN_OK = 0.9  # 九成以上的地點要抓得到才採用
SOURCE_MET = ("天氣預報：挪威氣象局 MET Norway（CC BY 4.0，Open-Meteo 與中央氣象署暫時無法使用，改用備援）；"
              "天氣警特報：中央氣象署開放資料")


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
                    "find": names,  # 全部山名，給搜尋用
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


def parse_cwa_towns(payloads: list[dict]) -> list[dict]:
    """F-D0047-093 的回應 → [{name, county, lat, lon, blocks: {開始時間: {pop, fmin, fmax, wind, wx, code}}}]。"""
    keys = {"12小時降雨機率": ("pop", "ProbabilityOfPrecipitation"), "最低體感溫度": ("fmin", "MinApparentTemperature"),
            "最高體感溫度": ("fmax", "MaxApparentTemperature"), "風速": ("wind", "WindSpeed"), "天氣現象": ("wx", "Weather")}
    towns = []
    for payload in payloads:
        for county in ((payload or {}).get("records") or {}).get("Locations") or []:
            cname = str(county.get("LocationsName") or "").replace("台", "臺")
            for loc in county.get("Location") or []:
                try:
                    lat, lon = float(loc["Latitude"]), float(loc["Longitude"])
                except (KeyError, TypeError, ValueError):
                    continue
                blocks: dict[str, dict] = {}
                for el in loc.get("WeatherElement") or []:
                    k = keys.get(el.get("ElementName"))
                    if not k:
                        continue
                    for t in el.get("Time") or []:
                        v = (t.get("ElementValue") or [{}])[0]
                        b = blocks.setdefault(str(t.get("StartTime", ""))[:16], {})
                        if k[0] == "wx":
                            b["wx"] = str(v.get("Weather") or "")
                            try:
                                b["code"] = int(v.get("WeatherCode"))
                            except (TypeError, ValueError):
                                b["code"] = 0
                        else:
                            n = _num(_float(v.get(k[1])))
                            if n is not None:
                                b[k[0]] = n
                towns.append({"name": str(loc.get("LocationName") or ""), "county": cname, "lat": lat, "lon": lon,
                              "blocks": blocks})
    return towns


def _float(v):
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


def nearest_town(towns: list[dict], lat: float, lon: float) -> dict | None:
    return min(towns, key=lambda t: (t["lat"] - lat) ** 2 + (t["lon"] - lon) ** 2, default=None)


def cwa_days(town: dict, ele: int, first: dt.date, days: int = DAYS) -> list[tuple[dt.date, DayInput]]:
    """鄉鎮的白天時段（06–18，今天可能從 12 點開始）→ 粗估的山頂 DayInput。

    沒有逐時資料、雨量、陣風與雷暴指標，所以：雨量依天氣現象推估（有大雨、豪雨字樣視為大雨）、
    陣風用平均風速乘上隨海拔增加的倍數、有「雷」字樣視為午後雷雨、雲量依天氣現象代碼。
    """
    out = []
    adj = -max(0, ele - TOWN_REF_ELE) * LAPSE
    gust_factor = 1.6 + 0.2 * ele / 1000
    for k in range(days):
        day = first + dt.timedelta(days=k)
        b = next((v for st, v in sorted(town["blocks"].items())
                  if st[:10] == day.isoformat() and 6 <= int(st[11:13] or 0) <= 12 and v.get("wx")), None)
        if b is None:
            if out:
                break  # 預報範圍外
            continue
        wx, code = b.get("wx", ""), b.get("code", 0)
        pop = b["pop"] if "pop" in b else _pop_from_text(wx)  # 第 4 天以後氣象署不給降雨機率
        heavy = "大雨" in wx or "豪雨" in wx
        d = DayInput(
            pop=[pop],
            rain=[VETO_WALK_RAIN + 5 if heavy else (2.0 if pop >= 50 and "雨" in wx else 0.0)],
            gust=[b["wind"] * 3.6 * gust_factor] if "wind" in b else [],
            feel=[x + adj for x in (b.get("fmin"), b.get("fmax")) if x is not None],
            cloud=[CWA_CLOUD.get(code, 90 if code else 50)],
            cape=[1500.0 if "雷" in wx else 0.0],
        )
        out.append((day, d))
    return out


def _pop_from_text(wx: str) -> float:
    if "雷" in wx:
        return 70.0
    if "雨" in wx:
        return 40.0 if "短暫" in wx else 60.0
    return 10.0


async def _fetch_cwa_towns(key: str) -> list[dict]:
    payloads = []
    async with httpx.AsyncClient(timeout=60.0, headers={"User-Agent": "hiking-mcp", "Authorization": key}) as c:
        for i in range(0, len(CWA_WEEK_IDS), CWA_BATCH):
            r = await c.get(CWA_TOWN_API, params={"format": "JSON", "locationId": ",".join(CWA_WEEK_IDS[i:i + CWA_BATCH]),
                                                   "ElementName": CWA_ELEMENTS})
            r.raise_for_status()
            data = r.json()
            if not isinstance(data, dict) or str(data.get("success")).lower() != "true":
                raise ValueError("鄉鎮預報資料格式不符")
            payloads.append(data)
    towns = parse_cwa_towns(payloads)
    if len(towns) < 300:  # 全台約 368 個鄉鎮市區
        raise ValueError("鄉鎮預報資料不完整")
    return towns


def _met_pop(symbol: str, rain: float) -> float:
    """台灣範圍 MET Norway 不給降雨機率，依天氣符號與雨量推估。"""
    if "thunder" in symbol:
        return 70.0
    if "heavy" in symbol and any(w in symbol for w in ("rain", "sleet", "snow")):
        return 90.0
    if any(w in symbol for w in ("rain", "sleet", "snow")):
        return 40.0 if "light" in symbol else 60.0
    return 30.0 if rain >= 0.1 else 5.0


def met_hourly(payload: dict, ele: int) -> dict:
    """MET Norway 的 timeseries（UTC）→ 跟 Open-Meteo 一樣的逐時格式（台灣時間），可以直接給 days_from_hourly。

    前兩、三天是逐時，之後每 6 小時一筆：6 小時的雨量平均分到每小時，其餘數值沿用。
    台灣範圍沒有陣風、降雨機率與雷暴機率：陣風用平均風速乘上隨海拔增加的倍數，
    降雨機率依天氣符號推估，符號有 thunder 視為午後雷雨。也沒有過去的雨量，所以前三天累積雨量只算得到預報的部分。
    """
    gust_factor = 1.6 + 0.2 * ele / 1000
    rows: dict[str, tuple] = {}
    props = payload.get("properties") if isinstance(payload, dict) else None
    ts = (props.get("timeseries") if isinstance(props, dict) else None) or []
    for e in ts if isinstance(ts, list) else []:
        try:
            t = dt.datetime.strptime(str(e["time"]), "%Y-%m-%dT%H:%M:%SZ") + dt.timedelta(hours=8)
            data = e["data"]
            inst = data["instant"]["details"]
        except (KeyError, TypeError, ValueError):
            continue
        n1, n6 = data.get("next_1_hours"), data.get("next_6_hours")
        nxt, span = (n1, 1) if isinstance(n1, dict) else (n6, 6) if isinstance(n6, dict) else (None, 0)
        if nxt is None:
            continue
        rain = _num((nxt.get("details") or {}).get("precipitation_amount"))
        rain = (rain or 0.0) / span
        symbol = str((nxt.get("summary") or {}).get("symbol_code") or "")
        temp, wind = _num(inst.get("air_temperature")), _num(inst.get("wind_speed"))
        cloud = _num(inst.get("cloud_area_fraction"))
        kmh = wind * 3.6 if wind is not None else None
        feel = temp
        if temp is not None and kmh is not None and temp <= 10 and kmh > 4.8:  # 風寒
            feel = 13.12 + 0.6215 * temp - 11.37 * kmh ** 0.16 + 0.3965 * temp * kmh ** 0.16
        row = (_met_pop(symbol, rain), rain, kmh * gust_factor if kmh is not None else None,
               round(feel, 1) if feel is not None else None, cloud, 1500.0 if "thunder" in symbol else 0.0)
        for h in range(span):
            rows.setdefault((t + dt.timedelta(hours=h)).strftime("%Y-%m-%dT%H:00"), row)  # 逐時的優先
    times = sorted(rows)
    names = ("precipitation_probability", "precipitation", "wind_gusts_10m", "apparent_temperature", "cloud_cover", "cape")
    return {"time": times, **{n: [rows[t][i] for t in times] for i, n in enumerate(names)}}


async def _fetch_met(regs: list[dict]) -> list[dict]:
    """每個地點一次請求（MET Norway 不支援多點），同時最多 MET_CONCURRENCY 個。"""
    sem = asyncio.Semaphore(MET_CONCURRENCY)

    async def one(c: httpx.AsyncClient, reg: dict) -> dict:
        async with sem:
            try:
                r = await c.get(MET_API, params={"lat": f"{reg['lat']:.4f}", "lon": f"{reg['lon']:.4f}",
                                                 "altitude": int(reg["ele"])})
                r.raise_for_status()
                return {"hourly": met_hourly(r.json(), int(reg["ele"]))}
            except (httpx.HTTPError, ValueError) as e:
                return {"error": _reason(e)}

    async with httpx.AsyncClient(timeout=30.0, headers={"User-Agent": MET_UA}) as c:
        out = await asyncio.gather(*(one(c, reg) for reg in regs))
    bad = [x["error"] for x in out if "error" in x]
    if len(bad) > len(regs) * (1 - MET_MIN_OK):
        raise ValueError(f"MET Norway 有 {len(bad)} 個地點取不到（{bad[0]}）")
    return out


class _Cache:
    def __init__(self) -> None:
        self.data: dict | None = None
        self.fcs: list[dict] | None = None
        self.fc_at = 0.0
        self.fc_retry = 0.0
        self.fc_src = "open-meteo"  # 或 "cwa"（備援）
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
                  warnings: Warnings | None = None, warnings_ok: bool = False, warnings_enabled: bool = False,
                  source: str = "open-meteo") -> dict:
    """forecasts：Open-Meteo 與 MET Norway（source="met"，已轉成同樣格式）是每個地點一份逐時預報；
    source="cwa" 時是 parse_cwa_towns 的鄉鎮清單。"""
    warnings = warnings or {}
    out = []
    for i, reg in enumerate(regs):
        if source == "cwa":
            town = nearest_town(forecasts, reg["lat"], reg["lon"])
            day_inputs = cwa_days(town, reg["ele"], first) if town else []
        else:
            fc = forecasts[i] if i < len(forecasts) else None
            hourly = fc.get("hourly") if isinstance(fc, dict) else None
            day_inputs = days_from_hourly(hourly or {}, first)
        counties = reg.get("counties") or ([reg["county"]] if reg.get("county") else [])
        days = [{"date": day.isoformat(), **score_day(d, active_alerts(warnings, counties, day))} for day, d in day_inputs]
        out.append({**reg, "days": days})
    src_text = {"cwa": SOURCE_CWA, "met": SOURCE_MET}.get(source, SOURCE)
    return {"source": src_text, "note": NOTE, "updated": stamp(),
            "forecast_source": source, "warnings_enabled": warnings_enabled, "warnings_checked": warnings_ok,
            "regions": out}


async def outlook(refresh_before: float = 0) -> dict:
    """百岳山區、小百岳、中級山未來 7 天的評分。

    refresh_before：背景預先抓取用，還剩這麼多秒就到期的預報或警特報先重抓。
    正在重抓時，其他請求直接拿目前這份，不用等上游。

    預報快取 3 小時、警特報快取 30 分鐘，任一個更新就重算。預報抓不到時用 12 小時內的舊資料，
    再舊就丟出例外；警特報抓不到時沿用 2 小時內的上一份，再舊就不套用，並在 warnings_checked 標示。
    上游失敗後 5 分鐘內不重試。
    """
    if _cache.data is not None and _cache.lock.locked():
        return _cache.data
    async with _cache.lock:
        now = time.monotonic()
        key = _cwa_key()
        ttl = TTL if _cache.fc_src == "open-meteo" else CWA_TTL  # 用備援時 1 小時後再試 Open-Meteo
        fc_fresh = _cache.fcs is not None and (now - _cache.fc_at < ttl - refresh_before or now < _cache.fc_retry)
        warn_fresh = not key or now < _cache.warn_next - refresh_before
        if _cache.data is not None and fc_fresh and warn_fresh:
            return _cache.data
        if _cache.fcs is None and now < _cache.fc_fail_until:
            raise UpstreamDown(_cache.fc_error)
        regs = regions()
        if not fc_fresh:
            try:
                _cache.fcs, _cache.fc_src, _cache.fc_at = await _fetch(regs), "open-meteo", now
            except (httpx.HTTPError, ValueError) as e:
                reason = _reason(e)
                log.warning("Open-Meteo 預報取得失敗：%s", reason)
                limited = isinstance(e, httpx.HTTPStatusError) and e.response.status_code == 429
                wait = LIMITED_WAIT if limited else RETRY  # 額度用完就隔久一點再試
                towns = None
                if key:
                    try:
                        towns = await _fetch_cwa_towns(key)
                    except (httpx.HTTPError, ValueError) as e2:
                        reason += f"；氣象署備援：{_reason(e2)}"
                        log.warning("中央氣象署鄉鎮預報取得失敗：%s", _reason(e2))
                met = None
                if towns is None:
                    try:
                        met = await _fetch_met(regs)
                    except (httpx.HTTPError, ValueError) as e3:
                        reason += f"；MET Norway 備援：{_reason(e3)}"
                        log.warning("MET Norway 預報取得失敗：%s", _reason(e3))
                if towns is not None or met is not None:
                    _cache.fcs, _cache.fc_src, _cache.fc_at = (towns, "cwa", now) if towns is not None else (met, "met", now)
                    _cache.fc_retry = now + wait
                elif _cache.fcs is None or now - _cache.fc_at >= STALE_MAX:
                    _cache.fcs, _cache.data = None, None
                    _cache.fc_error, _cache.fc_fail_until = reason, now + FAIL_WAIT
                    raise UpstreamDown(reason) from e
                else:
                    _cache.fc_retry = now + wait  # 先用舊資料，過一陣子再試，不要每個請求都打上游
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
        _cache.data = build_outlook(regs, _cache.fcs, today_tw(), _cache.warn if checked else {}, checked, bool(key),
                                    _cache.fc_src)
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
        and (not q or q in _norm(r["name"]) or any(q in _norm(p) for p in r.get("find") or r["peaks"]))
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
            "forecast_source": data.get("forecast_source", "open-meteo"),
            "warnings_enabled": data.get("warnings_enabled", False),
            "warnings_checked": data.get("warnings_checked", False),
            "regions": [
                {
                    **{k: r[k] for k in ("kind", "name", "county", "ele", "lat", "lon") if k in r},
                    **({"band": r["band"], "count": r["count"]} if r.get("kind") == "mid" else {}),
                    "peaks": r["peaks"][:4],
                    # 搜尋用的全部山名：只有在顯示的 4 座以外還有別的山時才給
                    **({"find": names} if len(names := r.get("find") or r["peaks"]) > 4 else {}),
                    "days": [{k: v for k, v in d.items() if k != "reasons"} for d in r["days"]],
                }
                for r in data["regions"]
            ],
        }
        _web["body"] = json.dumps(slim, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        _web["src"] = data
    return _web["body"]
