"""每座山、每條步道的獨立介紹頁（/p/種類/編號）：給搜尋引擎收錄，也給沒裝 App 的人看。

網站主體是單頁程式，搜尋引擎只看得到一頁；這裡另外產生純 HTML 的介紹頁（沒有程式），
內容只用本站自己整理的資料（官方、開放資料）加上維基百科摘要與維基共享資源照片（開放授權，附出處）。
不收錄 OpenStreetMap 步道：數量多、內容少，容易被當成重複的薄內容。
"""

from __future__ import annotations

import html
import json
import math
from functools import lru_cache
from importlib.resources import files
from urllib.parse import quote

from . import extras

SITE = "https://hiking-web.onrender.com"
SITE_NAME = "台灣登山資訊"
KIND_LABEL = {"baiyue": "百岳", "small": "小百岳", "trail": "步道", "hot": "溫泉", "mid": "中級山"}
KIND_ORDER = ["baiyue", "small", "trail", "hot", "mid"]
HOT_KIND = {"wild": "野溪溫泉", "developed": "溫泉（有設施）"}
E = html.escape


def _num(v: object) -> str:
    try:
        f = float(v)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return str(v or "")
    return f"{f:,.0f}" if f >= 100 else f"{f:g}"


def _sentence(head: str, *parts: str) -> str:
    """「頭，甲，乙。」：缺資料的部分直接略過，不留「海拔  公尺」這種空洞。"""
    return "，".join([head, *[x for x in parts if x]]) + "。"


def _m(v: object, unit: str = " 公尺") -> str:
    return f"{_num(v)}{unit}" if v not in (None, "", 0) else ""


def _route_facts(tracks: list[dict]) -> list[str]:
    out = []
    for x in tracks[:4]:
        bits = [x.get("label") or x.get("trail_name") or "登頂路線"]
        if x.get("distance_km") is not None:
            bits.append(f"單程約 {_num(x['distance_km'])} 公里")
        if x.get("ascent_m") is not None:
            bits.append(f"爬升約 {_num(x['ascent_m'])} 公尺")
        if x.get("start_ele_m") is not None:
            bits.append(f"登山口海拔 {_num(x['start_ele_m'])} 公尺")
        out.append("，".join(bits))
    return out


@lru_cache(maxsize=1)
def entries() -> dict[tuple[str, str], dict]:
    """（種類, 編號）→ 介紹頁需要的資料。"""
    out: dict[tuple[str, str], dict] = {}

    def add(kind, key, name, lat, lon, region, facts, routes=(), lead=""):
        if not name or lat is None or lon is None:
            return
        out[(kind, str(key))] = {"kind": kind, "key": str(key), "name": str(name), "lat": float(lat), "lon": float(lon),
                                 "region": region or "", "facts": [f for f in facts if f[1]], "routes": list(routes),
                                 "lead": lead}

    try:
        baiyue = json.loads(files("hiking_mcp").joinpath("data", "baiyue.json").read_text(encoding="utf-8"))
        coords = json.loads(files("hiking_mcp").joinpath("data", "peak_coords.json").read_text(encoding="utf-8"))
    except (FileNotFoundError, OSError, ValueError):
        baiyue, coords = [], {}
    for p in baiyue:
        c = coords.get(p["name"]) or {}
        add("baiyue", p["name"], p["name"], c.get("lat"), c.get("lon"), p.get("district", ""), [
            ("百岳排名", f"第 {p.get('rank')} 名" if p.get("rank") else ""),
            ("海拔", f"{_num(p.get('height_m'))} 公尺" if p.get("height_m") else ""),
            ("所在縣市", p.get("district", "")), ("山脈", p.get("range", "")), ("山區", p.get("route", "")),
            ("國家公園", f"{p['national_park']}國家公園" if p.get("national_park") else ""),
            ("難度等級", f"第 {p['grade']} 級（共 5 級）" if p.get("grade") else ""),
            ("別名", p.get("aliases", "")),
        ], lead=_sentence(f"{p['name']}是台灣百岳之一", f"海拔 {_m(p.get('height_m'))}" if p.get("height_m") else "",
                          f"位於{p['district']}" if p.get("district") else ""))
    for p in extras.small100()["peaks"]:
        c = p.get("coords") or {}
        add("small", p.get("no"), p.get("name"), c.get("lat"), c.get("lon"), p.get("district", ""), [
            ("小百岳編號", f"第 {p.get('no')} 號"), ("海拔", f"{_num(p.get('height_m'))} 公尺" if p.get("height_m") else ""),
            ("所在縣市", p.get("district", "")), ("別名", p.get("alias", "")), ("備註", p.get("note", "")),
        ], _route_facts(p.get("tracks") or []),
            lead=_sentence(f"{p.get('name')}是台灣小百岳第 {p.get('no')} 號", f"海拔 {_m(p.get('height_m'))}" if p.get("height_m") else "",
                           f"位於{p['district']}" if p.get("district") else ""))
    for x in extras.forest_trails()["trails"]:
        e = (x.get("entrances") or [{}])[0]
        add("trail", x.get("id"), x.get("name"), e.get("lat"), e.get("lon"), x.get("county", ""), [
            ("位置", x.get("location", "")), ("長度", x.get("length_text", "")),
            ("海拔", f"{x['altitude_m']} 公尺" if x.get("altitude_m") else ""), ("路面", x.get("pavement", "")),
            ("難度", x.get("level_text", "")), ("建議行程", x.get("tour", "")), ("適合季節", x.get("season", "")),
            ("步道系統", x.get("system", "")), ("管理單位", x.get("admin", "")), ("特色", x.get("special", "")),
        ], lead=_sentence(f"{x.get('name')}" + (f"位於{x['location']}" if x.get("location") else "是台灣的步道"),
                          f"全長約 {x['length_text']}" if x.get("length_text") else "",
                          f"建議行程{x['tour']}" if x.get("tour") else "", f"{x['season']}" if x.get("season") else ""))
    for h in extras.hot_springs()["springs"]:
        add("hot", h.get("id"), h.get("name"), h.get("lat"), h.get("lon"), h.get("county", ""), [
            ("類型", HOT_KIND.get(h.get("kind"), "")), ("縣市", h.get("county", "")),
            ("水質", h.get("water", "")), ("收費", h.get("fee", "")),
        ], lead=_sentence(f"{h.get('name')}是" + (f"位於{h['county']}的" if h.get("county") else "")
                          + HOT_KIND.get(h.get("kind"), "溫泉")))
    for p in extras.mid_peaks()["peaks"]:
        if not p.get("tracks"):
            continue  # 沒有登頂路線的中級山資料太少，不另外做頁面
        add("mid", p.get("id"), p.get("name"), p.get("lat"), p.get("lon"), p.get("county", ""), [
            ("海拔", f"{_num(p.get('ele'))} 公尺" if p.get("ele") else ""), ("縣市", p.get("county", "")),
            ("別名", p.get("alias", "")),
        ], _route_facts(p.get("tracks") or []),
            lead=_sentence(f"{p.get('name')}是" + (f"{p['county']}的" if p.get("county") else "台灣的") + "中級山",
                           f"海拔 {_m(p.get('ele'))}" if p.get("ele") else ""))
    return out


def url(kind: str, key: str) -> str:
    return f"{SITE}/p/{quote(kind)}/{quote(key, safe='')}"


def _near(e: dict, n: int = 8) -> list[dict]:
    try:
        keys = _near_keys(e["kind"], e["key"], n)
    except KeyError:
        return []
    return [x for x in (entries().get(k) for k in keys) if x]


@lru_cache(maxsize=4096)
def _near_keys(kind: str, key: str, n: int) -> tuple:
    e = entries()[(kind, key)]
    cl = math.cos(math.radians(e["lat"]))
    others = [x for x in entries().values() if x is not e]
    others.sort(key=lambda x: (x["lat"] - e["lat"]) ** 2 + ((x["lon"] - e["lon"]) * cl) ** 2)
    return tuple((x["kind"], x["key"]) for x in others[:n])


def _title(e: dict) -> str:
    n, k = e["name"], e["kind"]
    if k == "baiyue":
        return f"{n}｜百岳登山路線、天氣、山屋與入山申請資訊｜{SITE_NAME}"
    if k == "small":
        return f"{n}｜小百岳登山步道、路線與天氣｜{SITE_NAME}"
    if k == "trail":
        return f"{n}｜步道介紹、路線長度、難度與交通｜{SITE_NAME}"
    if k == "hot":
        sort = next((v for f, v in e["facts"] if f == "類型"), "溫泉")
        return f"{n}｜{sort}位置、交通與注意事項｜{SITE_NAME}"
    return f"{n}｜中級山登山路線與天氣｜{SITE_NAME}"


# 每一類在本站實際查得到的內容（不寫該類沒有的功能）
FEATURES = {
    "baiyue": "登山口導航、官方路線與 GPX、未來 7 天登山天氣、山屋與營地剩餘名額、入山入園申請資訊、行程規劃與撤退時間、下山美食",
    "small": "登山口導航、登頂路線與 GPX、未來 7 天登山天氣、行走時間估算、下山美食",
    "mid": "登頂路線與 GPX、未來 7 天登山天氣、行走時間估算、登山口導航",
    "trail": "入口位置與導航、步道長度與難度、建議行程與季節、附近的山與步道",
    "hot": "位置與導航、附近的山與步道",
}
HOT_NOTE = ("野溪溫泉多在溪谷，雨後溪水暴漲、落石的風險高，部分位在管制區或私人土地；"
            "出發前請查詢最新的開放與安全公告，不要在溪水混濁或上漲時前往。")


def description(e: dict, intro: str = "") -> str:
    base = e["lead"] or f"{e['name']}（{KIND_LABEL[e['kind']]}）。"
    tail = f"查看{FEATURES[e['kind']]}。"
    return (base + (intro[:60] if intro and len(base) < 60 else "") + tail)[:155]


_STYLE = (
    "body{margin:0;font:16px/1.7 'Noto Sans TC',system-ui,sans-serif;color:#1C2A28;background:#EDF0EA}"
    "main{max-width:760px;margin:0 auto;padding:20px 16px 48px}a{color:#22608F}"
    "nav.crumb{font-size:13px;color:#5B6A64}h1{font:900 clamp(30px,6vw,44px)/1.15 'Noto Serif TC',serif;margin:10px 0 6px}"
    "h2{font:700 19px/1.4 'Noto Serif TC',serif;margin:26px 0 8px}.lead{font-size:17px}"
    "dl{display:grid;grid-template-columns:max-content 1fr;gap:4px 16px;margin:0}dt{color:#5B6A64}dd{margin:0}"
    ".cta{display:inline-block;background:#2E7A55;color:#fff;border-radius:22px;padding:10px 20px;text-decoration:none;font-weight:700;margin:14px 0}"
    ".photos{display:grid;grid-template-columns:repeat(auto-fill,minmax(150px,1fr));gap:8px}"
    ".photos img{width:100%;aspect-ratio:4/3;object-fit:cover;border-radius:8px;display:block}"
    ".photos figure{margin:0}.photos figcaption,.note{font-size:12px;color:#5B6A64}"
    "ul.near{padding-left:1.2em}footer{font-size:13px;color:#5B6A64;margin-top:32px}"
    "@media (prefers-color-scheme:dark){body{background:#141C1B;color:#E3EAE5}a{color:#7DB4DE}dt,.note,nav.crumb,footer{color:#9AA9A2}}"
)


GA_NOTE = ("本站使用 Google Analytics 統計瀏覽人次與熱門頁面（不含姓名、帳號等個人資料）；"
           "不想被統計可以安裝 Google 提供的 Google Analytics 停用外掛。")


def _ga_tag(ga: str) -> str:
    return f'<script src="/ga.js" data-ga="{E(ga)}" async></script>' if ga else ""


def page(e: dict, media: dict | None, ga: str = "") -> str:
    """一座山或一條步道的介紹頁（純 HTML、沒有程式，所有文字都跳脫）。"""
    intro = (media or {}).get("intro")
    photos = (media or {}).get("photos") or []
    title, link = _title(e), url(e["kind"], e["key"])
    desc = description(e, intro["text"] if intro else "")
    app = f"/#{quote(e['kind'])}={quote(e['key'], safe='')}"
    ld = {"@context": "https://schema.org", "@graph": [
        {"@type": "TouristAttraction", "name": e["name"], "description": desc, "url": link,
         "geo": {"@type": "GeoCoordinates", "latitude": round(e["lat"], 6), "longitude": round(e["lon"], 6)},
         **({"address": {"@type": "PostalAddress", "addressRegion": e["region"], "addressCountry": "TW"}} if e["region"] else {}),
         **({"image": photos[0]["thumb"]} if photos else {})},
        {"@type": "BreadcrumbList", "itemListElement": [
            {"@type": "ListItem", "position": 1, "name": SITE_NAME, "item": SITE + "/"},
            {"@type": "ListItem", "position": 2, "name": KIND_LABEL[e["kind"]], "item": f"{SITE}/p/#{e['kind']}"},
            {"@type": "ListItem", "position": 3, "name": e["name"], "item": link}]}]}
    # JSON-LD 放進 <script> 前把 < 換掉，避免名稱裡的 </script> 提早結束
    ld_text = json.dumps(ld, ensure_ascii=False).replace("<", "\\u003c")
    facts = "".join(f"<dt>{E(k)}</dt><dd>{E(str(v))}</dd>" for k, v in e["facts"])
    routes = "".join(f"<li>{E(r)}</li>" for r in e["routes"])
    near = "".join(f'<li><a href="/p/{quote(x["kind"])}/{quote(x["key"], safe="")}">{E(x["name"])}</a>'
                   f"（{E(KIND_LABEL[x['kind']])}{'・' + E(x['region']) if x['region'] else ''}）</li>" for x in _near(e))
    intro_html = ""
    if intro:
        intro_html = (f"<h2>介紹</h2><p>{E(intro['text'])}</p><p class=\"note\">{'節錄自' if intro.get('excerpt') else '出處：'}"
                      f"<a href=\"{E(intro['url'])}\" >維基百科「{E(intro['title'])}」</a>・"
                      f"<a href=\"{E(intro['license_url'])}\" >{E(intro['license'])}</a></p>")
    photo_html = ""
    if photos:
        photo_html = "<h2>附近的照片</h2><div class=\"photos\">" + "".join(
            f"<figure><a href=\"{E(p['page'])}\" ><img src=\"{E(p['thumb'])}\" alt=\"{E(p['title'] or e['name'])}\" loading=\"lazy\"></a>"
            f"<figcaption>{E(p['author'])}・"
            + (f"<a href=\"{E(p['license_url'])}\">{E(p['license'])}</a>" if p.get("license_url") else E(p["license"]))
            + "</figcaption></figure>" for p in photos[:4]) + \
            "</div><p class=\"note\">照片來自維基共享資源，拍攝地點在入口附近，不一定是步道本身。</p>"
    return (
        "<!doctype html><html lang=\"zh-Hant-TW\"><head><meta charset=\"utf-8\">"
        "<meta name=\"viewport\" content=\"width=device-width, initial-scale=1\">"
        f"<title>{E(title)}</title><meta name=\"description\" content=\"{E(desc)}\">"
        f"<link rel=\"canonical\" href=\"{E(link)}\">"
        f"<meta property=\"og:type\" content=\"article\"><meta property=\"og:site_name\" content=\"{SITE_NAME}\">"
        f"<meta property=\"og:title\" content=\"{E(title)}\"><meta property=\"og:description\" content=\"{E(desc)}\">"
        f"<meta property=\"og:url\" content=\"{E(link)}\">"
        + (f"<meta property=\"og:image\" content=\"{SITE}/og/{quote(e['kind'])}/{quote(e['key'], safe='')}.jpg\">" if photos else "")
        + f"<script type=\"application/ld+json\">{ld_text}</script>" + _ga_tag(ga)
        + f"<style>{_STYLE}</style></head><body><main>"
        f"<nav class=\"crumb\"><a href=\"/\">{SITE_NAME}</a> › <a href=\"/p/#{E(e['kind'])}\">{E(KIND_LABEL[e['kind']])}</a> › {E(e['name'])}</nav>"
        f"<h1>{E(e['name'])}</h1><p class=\"lead\">{E(e['lead'])}</p>"
        f"<a class=\"cta\" href=\"{E(app)}\">打開互動地圖：路線、天氣、交通與美食</a>"
        + (f"<h2>基本資料</h2><dl>{facts}</dl>" if facts else "")
        + (f"<h2>登頂路線</h2><ul>{routes}</ul><p class=\"note\">距離、爬升由 OpenStreetMap 軌跡與地形資料估算，"
           "實際路況請以官方公告為準。</p>" if routes else "")
        + intro_html + photo_html
        + f"<h2>在這裡可以查到</h2><p>{E(FEATURES[e['kind']])}。</p>"
        + (f"<h2>安全提醒</h2><p>{E(HOT_NOTE)}</p>" if e["kind"] == "hot" else "")
        + (f"<h2>附近的山與步道</h2><ul class=\"near\">{near}</ul>" if near else "")
        + f"<footer><p><a href=\"/p/\">所有山與步道</a>・<a href=\"/\">{SITE_NAME}首頁</a></p>"
          "<p>本站整理官方與開放資料（OpenStreetMap、林業署、國家公園、維基百科等），"
          "申請、規定與路況請以各官方網站最新公告為準。</p>"
        + (f"<p>{E(GA_NOTE)}<a href=\"https://tools.google.com/dlpage/gaoptout\">停用外掛</a></p>" if ga else "")
        + "</footer></main></body></html>"
    )


@lru_cache(maxsize=4)
def directory(ga: str = "") -> str:
    """所有介紹頁的總覽（依種類分組），讓搜尋引擎和使用者都找得到每一頁。"""
    groups = {k: [] for k in KIND_ORDER}
    for e in entries().values():
        groups[e["kind"]].append(e)
    body = ""
    for k in KIND_ORDER:
        items = groups[k]
        if not items:
            continue
        items.sort(key=lambda e: (e["region"], e["name"]))
        body += (f"<h2 id=\"{k}\">{E(KIND_LABEL[k])}（{len(items)}）</h2><ul class=\"near\">" + "".join(
            f'<li><a href="/p/{quote(k)}/{quote(e["key"], safe="")}">{E(e["name"])}</a>'
            f"{'（' + E(e['region']) + '）' if e['region'] else ''}</li>" for e in items) + "</ul>")
    title = f"台灣百岳、小百岳、中級山、步道與野溪溫泉總覽｜{SITE_NAME}"
    desc = "台灣百岳、小百岳、中級山、國家森林步道與野溪溫泉的完整清單，每一座山、每一條步道都有路線、天氣與交通資訊。"
    return (
        "<!doctype html><html lang=\"zh-Hant-TW\"><head><meta charset=\"utf-8\">"
        "<meta name=\"viewport\" content=\"width=device-width, initial-scale=1\">"
        f"<title>{E(title)}</title><meta name=\"description\" content=\"{E(desc)}\">"
        f"<link rel=\"canonical\" href=\"{SITE}/p/\">{_ga_tag(ga)}<style>{_STYLE}</style></head><body><main>"
        f"<nav class=\"crumb\"><a href=\"/\">{SITE_NAME}</a> › 總覽</nav><h1>山與步道總覽</h1><p class=\"lead\">{E(desc)}</p>"
        f"<a class=\"cta\" href=\"/\">打開{SITE_NAME}</a>{body}</main></body></html>"
    )


def sitemap_urls() -> list[str]:
    return [f"{SITE}/", f"{SITE}/p/"] + [url(e["kind"], e["key"]) for e in entries().values()]
