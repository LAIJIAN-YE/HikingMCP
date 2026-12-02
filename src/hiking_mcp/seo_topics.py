"""大家常搜尋的登山主題頁（/g/代號）：排雲山莊抽籤、入園入山申請、合歡山、百岳難度。

內容只用本站已查證、整理在程式裡的官方規定（schedule.py、guide.py、baiyue.py）與開放資料，
再加上本站獨有的即時資料（申請日期試算、天氣評分、山屋名額快取）。純 HTML、沒有程式，所有文字都跳脫。
"""

from __future__ import annotations

import datetime as dt
import json
import re
from collections import Counter
from functools import lru_cache
from importlib.resources import files
from urllib.parse import quote

from . import baiyue, effort, guide, schedule
from .seo_pages import (E, GA_NOTE, SITE, SITE_NAME, TOPICS, _STYLE, _ga_tag, _md, cabins_html, entries, weather_html)
from .timeutil import today_tw

HIKE = "https://hike.taiwan.gov.tw/"


def _a(href: str, text: str) -> str:
    return f'<a href="{E(href)}">{E(text)}</a>'


def _peak_link(name: str) -> str:
    return _a(f"/p/baiyue/{quote(name, safe='')}", name) if ("baiyue", name) in entries() else E(name)


@lru_cache(maxsize=1)
def _peaks() -> list[dict]:
    return json.loads(files("hiking_mcp").joinpath("data", "baiyue.json").read_text(encoding="utf-8"))


def _rule_rows() -> str:
    names = {"玉山": "玉山國家公園", "雪霸": "雪霸國家公園", "太魯閣": "太魯閣國家公園", "林業署": "林業署山屋（嘉明湖、向陽、天池）"}
    return "".join(
        f"<tr><td>{E(names.get(k, k))}</td><td>{E(r.summary)}</td><td>{E(r.after)}</td>"
        f"<td>{E(r.caveat)}{'<br>' + _a(r.source, '官方須知') if r.source else ''}</td></tr>"
        for k, r in schedule.RULES.items())


def _saturdays(n: int = 4) -> list[dt.date]:
    """接下來幾個不同階段的週六：2 週、4 週、6 週、8 週後。"""
    today = today_tw()
    out = []
    for weeks in range(2, 2 + 2 * n, 2):
        d = today + dt.timedelta(weeks=weeks)
        out.append(d + dt.timedelta(days=(5 - d.weekday()) % 7))
    return out


def paiyun(live: dict) -> tuple[str, str, str]:
    r = schedule.RULES["玉山"]
    rows = ""
    for d in _saturdays():
        k = schedule.key_dates("玉山", "排雲山莊", d)
        rows += (f"<tr><td>{E(_md(k['date']))}</td><td>{E(_md(k.get('opens', '')))}</td><td>{E(_md(k.get('lottery', '')))}</td>"
                 f"<td>{E(_md(k.get('closes', '')))}</td><td>{E(k.get('phase', ''))}</td></tr>")
    body = (
        "<p class=\"lead\">排雲山莊是爬玉山主峰最常住的山屋，床位要和入園許可一起，在「臺灣登山申請一站式服務網」申請，"
        "名額不夠時用抽籤決定。下面是申請時程，以及用今天日期算好的幾個例子。</p>"
        "<h2>什麼時候申請、什麼時候抽籤</h2><ul>"
        f"<li>開放申請：入園日前 {r.open_months} 個月。</li>"
        f"<li>抽籤：入園日前 {r.lottery_months} 個月公開抽籤；{E(r.caveat.split('；')[0])}。</li>"
        f"<li>截止：入園日前 {r.close_days} 天。</li>"
        f"<li>沒抽到：{E(r.after)}，有人取消就有機會遞補。</li></ul>"
        f"<p class=\"note\">規定整理自{_a(r.source, '玉山國家公園公告')}（2026 年 11 月查證），可能變動，申請前請以官網為準。</p>"
        "<h2>用今天算：幾個週六上山的關鍵日期</h2>"
        "<table><thead><tr><th>入園日</th><th>開放申請</th><th>抽籤</th><th>截止</th><th>目前</th></tr></thead>"
        f"<tbody>{rows}</tbody></table>"
        "<p class=\"note\">抽籤日遇例假日、國定假日會順延，表上是還沒順延的日期。</p>"
        + cabins_html([c for c in live.get("cabins") or [] if c.get("name") == "排雲山莊"])
        + weather_html(live.get("weather", {}).get("玉山群峰"), "玉山群峰未來 7 天登山天氣")
        + "<h2>申請步驟</h2><ol>"
        f"<li>到一站式服務網{_a(HIKE + 'apply_1.aspx', '線上申請')}，選玉山國家公園的玉山線，勾選排雲山莊床位。</li>"
        "<li>系統會依路線一併處理需要的入山證。</li>"
        f"<li>抽籤後到{_a(HIKE + 'apply_3.aspx', '申請進度查詢')}看結果，中籤要在期限內繳費。</li>"
        f"<li>沒中籤可以等遞補；{_a(HIKE + 'bed_6.aspx', '宿營地查詢')}看每天剩幾床。</li></ol>"
        "<h2>相關的山</h2><p>"
        + "、".join(_peak_link(p["name"]) for p in _peaks() if p.get("route") == "玉山群峰") + "</p>"
    )
    return (f"排雲山莊怎麼抽籤？玉山主峰申請時程與抽籤日試算｜{SITE_NAME}",
            "排雲山莊在入園日前 2 個月開放申請、前 1 個月抽籤、前 5 天截止。用今天日期算好的開放、抽籤、截止日，"
            "加上排雲山莊近期剩餘床位與玉山天氣。", body)


def permits(live: dict) -> tuple[str, str, str]:
    kinds = ""
    for p in guide.PERMIT_TYPES:
        links = "".join(f"<li>{_a(u, n)}</li>" for n, u in p["links"].items())
        kinds += (f"<h3>{E(p['permit'])}</h3><p>{E(p['when_needed'])}</p><p>怎麼申請：{E(p['how_to_apply'])}</p>"
                  f"<p class=\"note\">核發單位：{E(p['issuer'])}</p><ul>{links}</ul>")
    body = (
        "<p class=\"lead\">在台灣爬高山，常見要申請的有四種：國家公園的入園許可、警政署的入山許可、山屋或營地住宿、"
        "保護區進入許可。大多都在「臺灣登山申請一站式服務網」線上申請。</p>"
        "<h2>申請流程</h2><ol>"
        f"<li>先查路線：在{_a(HIKE + 'open.aspx', '登山路線開放狀態')}確認路線開放，以及要哪些許可。</li>"
        "<li>確認要申請哪幾種許可（見下方說明）。國家公園路線會在申請入園時一併處理入山證。</li>"
        "<li>留意開放申請的日期，各單位不同（見下表）；熱門山屋要抽籤。</li>"
        f"<li>到{_a(HIKE + 'apply_1.aspx', '線上申請')}填寫隊員資料並送出。</li>"
        f"<li>在{_a(HIKE + 'apply_3.aspx', '申請進度查詢')}追蹤審核，山屋要在期限內繳費。</li>"
        f"<li>出發前列印許可證；下山後到{_a(HIKE + 'apply_6.aspx', '出園回報')}回報。</li></ol>"
        "<h2>各單位的申請期間與分配方式</h2><div class=\"scroll\"><table><thead><tr><th>單位</th><th>申請期間</th>"
        f"<th>抽籤或額滿後</th><th>補充</th></tr></thead><tbody>{_rule_rows()}</tbody></table></div>"
        "<p class=\"note\">2026 年 11 月整理自各單位申辦須知，規定可能變動，申請前請以官網為準。</p>"
        f"<h2>四種許可</h2>{kinds}"
        f"<h2>其他官方連結</h2><ul>{''.join(f'<li>{_a(u, n)}</li>' for n, u in guide.USEFUL_LINKS.items())}</ul>"
    )
    return (f"入園入山申請流程：要申請哪些證、什麼時候申請、怎麼抽籤｜{SITE_NAME}",
            "台灣登山入園許可、入山許可、山屋住宿怎麼申請：步驟、各國家公園與林業署的開放申請日期、抽籤與候補方式，附官方連結。",
            body)


def hehuan(live: dict) -> tuple[str, str, str]:
    rows = ""
    for p in _peaks():
        if p.get("route") != "合歡群峰":
            continue
        e = entries().get(("baiyue", p["name"])) or {}
        t = next((m.group(1) for x in e.get("times") or [] if (m := re.search(r"來回(?:總步行時間)?約 ([^（]+)", x))), "")
        rows += (f"<tr><td>{_peak_link(p['name'])}</td><td>{E(p.get('height_m', ''))} 公尺</td>"
                 f"<td>{E('約 ' + t if t else '—')}</td></tr>")
    note = baiyue.GROUP_RULES["合歡群峰"].note
    body = (
        "<p class=\"lead\">合歡山有五座百岳，公路就到登山口附近，是很多人的第一座百岳。這裡整理五座山的高度與步行時間、"
        "要不要申請，以及山上的天氣。</p>"
        "<h2>五座百岳</h2><table><thead><tr><th>山</th><th>海拔</th><th>來回步行時間</th></tr></thead>"
        f"<tbody>{rows}</tbody></table>"
        "<p class=\"note\">步行時間由開放地圖資料的路線估算，從離山頂最近、可開車到的登山口起算，不含休息。</p>"
        f"<h2>要不要申請</h2><p>{E(note)}</p>"
        + weather_html(live.get("weather", {}).get("合歡群峰"), "合歡山未來 7 天登山天氣")
        + "<h2>住宿</h2><p>山上的住宿（松雪樓、滑雪山莊）在林業及自然保育署的合歡山住宿官方網站訂房，"
          "床位少，假日與雪季很快額滿。訂房開放時間、房價與退訂規定請以"
        + _a("https://hehuanline.forest.gov.tw/", "官方網站") + "最新公告為準。</p>"
        "<h2>高山提醒</h2><p>合歡山海拔超過 3,000 公尺，開車上山海拔變化快，容易有高山症；"
        "冬天可能結冰、下雪，車輛常需加掛雪鏈，出發前請查公路與天氣狀況。</p>"
    )
    return (f"合歡山登山與住宿：五座百岳步行時間、天氣、要不要申請｜{SITE_NAME}",
            "合歡山主峰、東峰、北峰、西峰、石門山五座百岳的海拔與來回步行時間，未來 7 天登山天氣，是否需要申請，以及山上住宿資訊。",
            body)


def grades(live: dict) -> tuple[str, str, str]:
    peaks = _peaks()
    by_grade: dict[str, list[str]] = {}
    for p in peaks:
        by_grade.setdefault(str(p.get("grade") or ""), []).append(p["name"])
    g_rows = "".join(
        f"<tr><td>第 {E(g)} 級</td><td>{len(ns)} 座</td><td>{'、'.join(_peak_link(n) for n in ns[:6])}{'…' if len(ns) > 6 else ''}</td></tr>"
        for g, ns in sorted(by_grade.items()) if g)
    abc = baiyue.load_abc()
    counts = Counter(abc["grades"].values())
    abc_rows = "".join(f"<tr><td>{E(k)}</td><td>{E(v)}</td><td>{counts.get(k, 0)} 座</td></tr>" for k, v in abc["levels"].items())
    if counts.get("C+"):
        abc_rows += f"<tr><td>C+</td><td>比 C 更難的高級縱走</td><td>{counts['C+']} 座</td></tr>"
    def span(lo: float, hi: float) -> str:
        if not lo:
            return f"{hi:g} 以下"
        return f"超過 {lo:g}" if hi == float("inf") else f"{lo:g}～{hi:g}"
    eff_rows = "".join(f"<tr><td>{lvl}</td><td>{E(zh)}</td><td>{span(lo, hi)}</td></tr>"
                       for (hi, lvl, zh, _), lo in zip(effort.EFFORT_SCALE, [0] + [s[0] for s in effort.EFFORT_SCALE[:-1]]))
    body = (
        "<p class=\"lead\">百岳的難度常見三種說法：本站資料中的 1～5 級難度、早年流傳的 A／B／C 分級，"
        "以及依距離和爬升算的體力等級。三種看的東西不一樣，可以一起參考。</p>"
        "<h2>1～5 級難度</h2><p>本站每座百岳介紹頁的「難度等級」，數字越大越難。各級的百岳數量與例子：</p>"
        f"<table><thead><tr><th>等級</th><th>數量</th><th>例子</th></tr></thead><tbody>{g_rows}</tbody></table>"
        "<h2>舊制 A／B／C 分級</h2>"
        f"<table><thead><tr><th>分級</th><th>意思</th><th>數量</th></tr></thead><tbody>{abc_rows}</tbody></table>"
        f"<p class=\"note\">來源：{E(abc['source'])}。{E(abc['note'])}</p>"
        "<h2>體力等級（本站估算）</h2><p>只看距離與爬升：體力公里＝距離（公里）＋爬升（公尺）÷ 100，"
        "也就是每爬升 100 公尺算多走 1 公里。不含海拔、路況與天候，所以 3,000 公尺以上的高山要另外留意高山症與天氣。</p>"
        f"<table><thead><tr><th>等級</th><th>說法</th><th>體力公里</th></tr></thead><tbody>{eff_rows}</tbody></table>"
        "<h2>怎麼挑第一座百岳</h2><p>先從難度低、當天來回、公路到得了的山開始，例如"
        + _a("/g/hehuan", "合歡山") + "幾座；熟悉高海拔與天氣變化後，再挑要住山屋的兩、三天行程。"
        "多天的縱走要有經驗的隊友，並且留意撤退時間。</p>"
    )
    return (f"百岳難度怎麼分？1～5 級、舊制 ABC 與體力等級｜{SITE_NAME}",
            "百岳難度分級說明：各等級有幾座、有哪些山，舊制 A／B／C 分級的意思與數量，以及依距離、爬升計算的體力等級，幫你挑第一座百岳。",
            body)


BUILDERS = {"paiyun-lottery": paiyun, "permits": permits, "hehuan": hehuan, "grades": grades}


def page(slug: str, live: dict | None = None, ga: str = "") -> str | None:
    build = BUILDERS.get(slug)
    if build is None:
        return None
    title, desc, body = build(live or {})
    link = f"{SITE}/g/{quote(slug)}"
    ld = {"@context": "https://schema.org", "@graph": [
        {"@type": "Article", "headline": TOPICS[slug], "description": desc, "url": link, "inLanguage": "zh-Hant-TW",
         "dateModified": today_tw().isoformat(), "publisher": {"@type": "Organization", "name": SITE_NAME, "url": SITE + "/"}},
        {"@type": "BreadcrumbList", "itemListElement": [
            {"@type": "ListItem", "position": 1, "name": SITE_NAME, "item": SITE + "/"},
            {"@type": "ListItem", "position": 2, "name": "登山常見問題", "item": f"{SITE}/p/#guides"},
            {"@type": "ListItem", "position": 3, "name": TOPICS[slug], "item": link}]}]}
    ld_text = json.dumps(ld, ensure_ascii=False).replace("<", "\\u003c")
    others = "".join(f'<li><a href="/g/{quote(s)}">{E(n)}</a></li>' for s, n in TOPICS.items() if s != slug)
    return (
        "<!doctype html><html lang=\"zh-Hant-TW\"><head><meta charset=\"utf-8\">"
        "<meta name=\"viewport\" content=\"width=device-width, initial-scale=1\">"
        f"<title>{E(title)}</title><meta name=\"description\" content=\"{E(desc)}\">"
        f"<link rel=\"canonical\" href=\"{E(link)}\">"
        f"<meta property=\"og:type\" content=\"article\"><meta property=\"og:site_name\" content=\"{SITE_NAME}\">"
        f"<meta property=\"og:title\" content=\"{E(title)}\"><meta property=\"og:description\" content=\"{E(desc)}\">"
        f"<meta property=\"og:url\" content=\"{E(link)}\">"
        f"<script type=\"application/ld+json\">{ld_text}</script>{_ga_tag(ga)}<style>{_STYLE}</style></head><body><main>"
        f"<nav class=\"crumb\"><a href=\"/\">{SITE_NAME}</a> › <a href=\"/p/#guides\">登山常見問題</a></nav>"
        f"<h1>{E(TOPICS[slug].split('：')[0])}</h1>{body}"
        f"<a class=\"cta\" href=\"/\">打開{SITE_NAME}：山屋名額、天氣、行程規劃</a>"
        f"<h2>其他常見問題</h2><ul class=\"near\">{others}</ul>"
        f"<footer><p><a href=\"/p/\">所有山與步道</a>・<a href=\"/\">{SITE_NAME}首頁</a></p>"
        "<p>本站整理官方與開放資料，申請、規定與路況請以各官方網站最新公告為準。</p>"
        + (f"<p>{E(GA_NOTE)}<a href=\"https://tools.google.com/dlpage/gaoptout\">停用外掛</a></p>" if ga else "")
        + "</footer></main></body></html>"
    )
