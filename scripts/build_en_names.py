"""產生英文介面用的名稱對照（data/en_names.json）：山名、步道名、縣市鄉鎮、分區等。

山名、步道名用漢語拼音音譯（臺灣官方的路名、地名英譯也採漢語拼音），後綴意譯：
  山 → shan（連寫，如 Hehuanshan）、北峰 → North Peak、步道 → Trail、古道 → Historic Trail。
只在建置時需要 pypinyin（pip install pypinyin）；網站執行時只讀產生好的 JSON。

執行：.venv\\Scripts\\python.exe scripts\\build_en_names.py
"""

from __future__ import annotations

import json
import re
import sys
from pathlib import Path

from pypinyin import Style, lazy_pinyin

sys.stdout.reconfigure(encoding="utf-8")
DATA = Path(__file__).resolve().parents[1] / "src" / "hiking_mcp" / "data"

COUNTIES = {
    "基隆市": "Keelung City", "臺北市": "Taipei City", "新北市": "New Taipei City", "桃園市": "Taoyuan City",
    "新竹市": "Hsinchu City", "新竹縣": "Hsinchu County", "苗栗縣": "Miaoli County", "臺中市": "Taichung City",
    "彰化縣": "Changhua County", "南投縣": "Nantou County", "雲林縣": "Yunlin County", "嘉義市": "Chiayi City",
    "嘉義縣": "Chiayi County", "臺南市": "Tainan City", "高雄市": "Kaohsiung City", "屏東縣": "Pingtung County",
    "宜蘭縣": "Yilan County", "花蓮縣": "Hualien County", "臺東縣": "Taitung County", "澎湖縣": "Penghu County",
    "金門縣": "Kinmen County", "連江縣": "Lienchiang County (Matsu)",
}
AREAS = {
    "丹大山列": "Danda Range", "北一段": "North Section 1", "北二段": "North Section 2", "南一段": "South Section 1",
    "南二段": "South Section 2", "南橫三星": "Southern Cross-Island Three Stars", "合歡群峰": "Hehuan Group",
    "大劍山稜脈": "Dajian Ridge", "大武地壘": "Dawu Horst", "大雪山稜脈": "Daxue Ridge", "大霸群峰": "Dabajian Group",
    "太魯閣山列": "Taroko Range", "奇萊連峰": "Qilai Peaks", "干卓萬群峰": "Ganzhuowan Group", "志佳陽稜脈": "Zhijiayang Ridge",
    "新康山列": "Xinkang Range", "東郡山彙": "Dongjun Massif", "武陵四秀": "Wuling Four Beauties", "玉山群峰": "Yushan Group",
    "白姑山群": "Baigu Group", "聖稜線": "Holy Ridge", "能高安東軍": "Nenggao–Andongjun Traverse", "郡大山列": "Junda Range",
    "雪東線": "Xueshan East Route", "馬博拉斯橫斷": "Mabolasi Traverse",
}
# 名稱後綴 → 英文（長的先比對）
PEAK_SUFFIX = [("主峰", "Main Peak"), ("北峰", "North Peak"), ("南峰", "South Peak"), ("東峰", "East Peak"),
               ("西峰", "West Peak"), ("前峰", "Front Peak"), ("東南峰", "Southeast Peak"), ("東北峰", "Northeast Peak"),
               ("西北峰", "Northwest Peak"), ("西南峰", "Southwest Peak"), ("北北峰", "North-North Peak")]
TRAIL_SUFFIX = [("國家步道", "National Trail"), ("自然步道", "Nature Trail"), ("森林步道", "Forest Trail"),
                ("登山步道", "Trail"), ("景觀步道", "Scenic Trail"), ("生態步道", "Eco Trail"), ("步道群", "Trails"),
                ("歩道", "Trail"), ("步道", "Trail"), ("古道", "Historic Trail"), ("越嶺道", "Pass Trail"),
                ("林道", "Forest Road"), ("山徑", "Trail"), ("登山口", "Trailhead"), ("線", "Route")]
TOWN_SUFFIX = {"鄉": "Township", "鎮": "Township", "市": "City", "區": "District", "里": "Village", "村": "Village"}
TOUR = {"半天": "Half a day", "一天": "1 day", "一天以上": "More than 1 day", "3~4小時": "3–4 hours", "2~3小時": "2–3 hours",
        "2~2.5小時": "2–2.5 hours", "1~1.5小時": "1–1.5 hours"}
SEASON = {"四季皆宜": "All year", "全年": "All year", "全年皆宜": "All year", "全年適宜": "All year", "春": "Spring",
          "秋季": "Autumn", "五、六月": "May–June", "5、6月": "May–June", "冬季及春季較佳": "Winter and spring", "秋冬季": "Autumn and winter"}


def pinyin(s: str) -> str:
    """連寫的拼音，第一個字母大寫；a/o/e 開頭的音節前加隔音符號（如 Nan'ao）。"""
    syl = [x for x in lazy_pinyin(s, style=Style.NORMAL, errors="ignore") if x]
    out = ""
    for i, x in enumerate(syl):
        x = x.replace("ü", "u").replace("v", "u")
        if i and x[0] in "aoe":
            out += "'"
        out += x
    return out[:1].upper() + out[1:]


def peak_en(name: str) -> str:
    for zh, en in PEAK_SUFFIX:
        if name.endswith(zh) and len(name) > len(zh):
            return f"{peak_en(name[: -len(zh)])} {en}"
    if name.endswith("大山") and len(name) > 2:
        return f"{pinyin(name[:-2])} Dashan"
    if name.endswith("山") and len(name) > 1:
        return f"{pinyin(name)}"          # 例：合歡山 → Hehuanshan
    return pinyin(name)


def trail_en(name: str) -> str:
    name = name.strip()
    m = re.match(r"(.+?)[（(](.+)[)）]$", name)
    if m:
        return f"{trail_en(m.group(1))} ({trail_en(m.group(2))})"
    sec = re.match(r"(.+?)[-—－]?([東西南北上中下])段$", name)
    if sec:
        d = {"東": "East", "西": "West", "南": "South", "北": "North", "上": "Upper", "中": "Middle", "下": "Lower"}[sec.group(2)]
        return f"{trail_en(sec.group(1))}, {d} Section"
    for zh, en in TRAIL_SUFFIX:
        if name.endswith(zh) and len(name) > len(zh):
            base = name[: -len(zh)]
            base = base[:-1] if base.endswith(("—", "-", "・")) else base
            return f"{trail_en(base) if any(base.endswith(z) for z, _ in TRAIL_SUFFIX) else words(base)} {en}"
    return words(name)


def words(s: str) -> str:
    """一般地名：遇到「—」「-」「、」切開，各段拼音。"""
    parts = [p for p in re.split(r"[—\-－~～、・/]", s) if p]

    def one(p: str) -> str:
        for zh, en in (("瀑布", "Waterfall"), ("森林浴", "Forest Bathing"), ("溫泉", "Hot Spring")):
            if p.endswith(zh) and len(p) > len(zh):
                return f"{one(p[: -len(zh)])} {en}"
        return peak_en(p) if p.endswith("山") else pinyin(p)
    return "–".join(one(p) for p in parts) if parts else s


def spring_en(name: str, osm_en: str = "") -> str:
    """溫泉名：OSM 有英文名就用（去掉怪翻譯），否則拼音＋意譯後綴。"""
    if osm_en and re.fullmatch(r"[A-Za-z0-9' ().,-]+", osm_en) and "Soup" not in osm_en:
        return osm_en
    for zh, en in (("野溪溫泉露頭", "Wild Hot Spring Outcrop"), ("野溪溫泉", "Wild Hot Spring"), ("溫泉露頭", "Hot Spring Outcrop"),
                   ("洞窟溫泉", "Cave Hot Spring"), ("洞穴溫泉", "Cave Hot Spring"), ("溫泉", "Hot Spring"), ("露頭", "Outcrop"),
                   ("地熱", "Geothermal Area"), ("湧泉", "Spring"), ("冷泉", "Cold Spring")):
        if name.endswith(zh):
            base = name[: -len(zh)]
            return f"{pinyin(base)} {en}".strip() if base else en
        m = re.match(rf"(.*){zh}(.+)$", name)
        if m and len(m.group(2)) <= 3:   # 例：芃芃溫泉A區、南屏公共溫泉浴室
            tail = {"浴室": "Bathhouse", "瀑布": "Waterfall", "頭": "Source", "湯": "Bath", "示範區": "Demonstration Area"}.get(m.group(2))
            if tail is None:
                tail = re.sub(r"[一-鿿]+", lambda x: pinyin(x.group()), m.group(2).replace("區", " Area"))
            base = m.group(1)
            pub = base.endswith("公共")
            base = base[:-2] if pub else base
            return " ".join(x for x in (pinyin(base), "Public" if pub else "", en, tail) if x).strip()
    return words(name)


def county_en(s: str) -> str:
    s = s.replace("台", "臺")
    return COUNTIES.get(s, s)


def place_en(s: str) -> str:
    """「新北市坪林區；宜蘭縣礁溪鄉、頭城鎮」→ 英文。"""
    out = []
    for chunk in re.split(r"[；;]", s.replace("台", "臺")):
        chunk = chunk.strip()
        if not chunk:
            continue
        county = next((c for c in COUNTIES if chunk.startswith(c)), "")
        rest = chunk[len(county):]
        towns = []
        for t in re.split(r"[、.,，]", rest):
            t = t.strip()
            if not t:
                continue
            m = re.match(r"(.+?)([鄉鎮市區])(.*)$", t)
            if m:
                town = f"{pinyin(m.group(1))} {TOWN_SUFFIX[m.group(2)]}"
                if m.group(3):
                    v = re.match(r"(.+?)([里村])$", m.group(3))
                    town += f", {pinyin(v.group(1))} {TOWN_SUFFIX[v.group(2)]}" if v else f", {pinyin(m.group(3))}"
                towns.append(town)
            else:
                towns.append(pinyin(t))
        out.append(", ".join([*towns, COUNTIES[county]] if county else towns))
    return "; ".join(out) or s


def main() -> None:
    names: dict[str, str] = {}
    baiyue = json.loads((DATA / "baiyue.json").read_text(encoding="utf-8"))
    small = json.loads((DATA / "small100.json").read_text(encoding="utf-8"))["peaks"]
    trails = json.loads((DATA / "forest_trails.json").read_text(encoding="utf-8"))["trails"]
    for p in baiyue:
        names[p["name"]] = peak_en(p["name"])
        names[p["district"]] = ", ".join(county_en(d) for d in p["district"].split("、"))
    for p in small:
        names.setdefault(p["name"], peak_en(p["name"]))
        for a in filter(None, p["alias"].split("、")):
            names.setdefault(a, peak_en(a))
        names[p["district"]] = ", ".join(county_en(d) for d in p["district"].split("、"))
    for t in trails:
        names[t["name"]] = trail_en(t["name"])
        names[t["location"]] = place_en(t["location"])
        if t["system"]:
            names.setdefault(t["system"], t["system"])
    ot_file = DATA / "osm_trails.json"
    if ot_file.exists():
        for t in json.loads(ot_file.read_text(encoding="utf-8"))["trails"]:
            names.setdefault(t["name"], trail_en(t["name"]))
    hs_file = DATA / "hotsprings.json"
    if hs_file.exists():
        for s in json.loads(hs_file.read_text(encoding="utf-8"))["springs"]:
            names.setdefault(s["name"], spring_en(s["name"], s.get("name_en", "")))
    names.update({k: v for k, v in COUNTIES.items()})
    names.update({k.replace("臺", "台"): v for k, v in COUNTIES.items()})
    names.update(AREAS)
    names.update(TOUR)
    names.update(SEASON)
    names.update({
        "中央山脈脊樑國家步道系統": "Central Range National Trail System", "雲嘉-大阿里山區域步道系統": "Yunlin–Chiayi Greater Alishan Trail System",
        "東部區域步道系統": "Eastern Regional Trail System", "海岸山脈國家步道系統": "Coastal Range National Trail System",
        "中彰山域區域步道系統": "Taichung–Changhua Regional Trail System", "其他": "Other", "高雄區域步道系統": "Kaohsiung Regional Trail System",
        "屏東區域步道系統": "Pingtung Regional Trail System", "玉山橫斷國家步道系統": "Yushan Traverse National Trail System",
    })
    meta = {
        "note": "Peak and trail names are Hanyu Pinyin romanizations generated with pypinyin; official English names may differ.",
        "names": dict(sorted(names.items())),
    }
    (DATA / "en_names.json").write_text(json.dumps(meta, ensure_ascii=False, indent=0), encoding="utf-8")
    for k in ["玉山", "玉山北峰", "南湖大山", "北大武山", "大屯山", "七星山", "南澳古道", "加里山登山步道", "宜蘭縣南澳鄉",
              "新北市坪林區；宜蘭縣礁溪鄉、頭城鎮", "新北市烏來區；桃園市復興區華陵里", trails[5]["name"], trails[40]["name"]]:
        print(k, "→", names.get(k))
    print(len(names), "筆")


if __name__ == "__main__":
    main()
