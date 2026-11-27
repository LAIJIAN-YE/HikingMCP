"""臺灣百岳 → 一站式服務網的申請路線與山屋。

百岳清單（data/baiyue.json）整理自維基百科「台灣百岳」條目（CC BY-SA 4.0）。
路線分區 → 官方路線關鍵字、山屋的對照是人工整理（2026-11），官方路線名稱以 open.aspx 為準。
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from importlib.resources import files

from .effort import effort, gpx_endpoints, times
from .parsers import Route

FORESTRY = "林業署"


@dataclass(frozen=True)
class Rule:
    """一組百岳的申請對照：用關鍵字在官方路線名稱（含主路線）中搜尋，並限定機關。"""

    routes: tuple[tuple[str, tuple[str, ...]], ...] = ()  # (機關關鍵字, (路線關鍵字, ...))
    cabins: tuple[tuple[str, tuple[str, ...]], ...] = ()  # (園區, (山屋名稱, ...))
    note: str = ""
    no_permit: bool = False


YS, SP, TR = "玉管處", "雪管處", "太管處"
POLICE = "警政署入山"

GROUP_RULES: dict[str, Rule] = {
    "玉山群峰": Rule(
        routes=((YS, ("玉山線", "八通關玉山線")),),
        cabins=(("玉山", ("排雲山莊", "圓峰山屋/營地")),),
    ),
    "南二段": Rule(
        routes=((YS, ("南二段", "秀姑巒", "八通關")), (POLICE, ("向陽山", "三叉山", "三叉向陽嘉明湖"))),
        cabins=(
            ("玉山", ("樂樂山屋", "觀高山屋", "巴奈伊克營地", "中央金礦山屋", "白洋金礦山屋/營地", "杜鵑營地",
                      "南營地", "大水窟山屋", "塔芬谷山屋", "轆轆谷山屋", "雲峰下三叉營地", "拉庫音溪山屋")),
            (FORESTRY, ("向陽山屋", "嘉明湖山屋/營地")),
        ),
    ),
    "馬博拉斯橫斷": Rule(
        routes=((YS, ("馬博拉斯橫斷",)), (POLICE, ("中平林道",))),
        cabins=(("玉山", ("樂樂山屋", "觀高山屋", "中央金礦山屋", "白洋金礦山屋/營地", "馬博山屋",
                          "馬利加南山屋", "馬布谷山屋")),),
    ),
    "南一段": Rule(
        routes=((YS, ("南一段",)), (POLICE, ("南一段", "卑南主山", "小關山", "海諾南山"))),
        cabins=(("玉山", ("庫哈諾辛山屋/營地",)),),
        note="南一段跨玉山國家公園與山地管制區，通常需要入園證與入山證。",
    ),
    "南橫三星": Rule(
        routes=((YS, ("庫哈諾辛山/關山",)), (POLICE, ("塔關山", "關山嶺山"))),
        cabins=(("玉山", ("庫哈諾辛山屋/營地",)),),
    ),
    "新康山列": Rule(
        routes=((YS, ("新康",)), (POLICE, ("新康橫斷", "布拉克桑山"))),
        cabins=(("玉山", ("瓦拉米山屋/營地", "抱崖山屋/營地")), (FORESTRY, ("向陽山屋", "嘉明湖山屋/營地"))),
    ),
    "郡大山列": Rule(routes=((POLICE, ("郡大山", "西巒大山")),)),
    "雪東線": Rule(
        routes=((SP, ("雪山主峰", "七卡、雪山東峰")),),
        cabins=(("雪霸", ("七卡山莊", "七卡營地", "三六九山莊", "三六九臨時營地", "雪山圈谷營地")),),
    ),
    "聖稜線": Rule(
        routes=((SP, ("雪山北峰", "聖稜線")),),
        cabins=(("雪霸", ("七卡山莊", "三六九山莊", "三六九臨時營地", "雪北山屋", "素密達山屋", "翠池山屋", "翠池營地")),),
    ),
    "大劍山稜脈": Rule(
        routes=((SP, ("大劍線", "大小劍線", "雪劍線")),),
        cabins=(("雪霸", ("七卡山莊", "三六九山莊", "翠池山屋", "油婆蘭山屋", "油婆蘭營地")),),
    ),
    "大雪山稜脈": Rule(
        routes=((SP, ("中雪山、大雪山", "雪山西稜線")),),
        cabins=(("雪霸", ("火石山下營地", "翠池山屋")),),
    ),
    "武陵四秀": Rule(
        routes=((SP, ("武陵", "品田山", "喀拉業山")),),
        cabins=(("雪霸", ("新達山屋", "新達營地", "桃山山屋", "桃山營地")),),
    ),
    "大霸群峰": Rule(
        routes=((SP, ("大霸",)),),
        cabins=(("雪霸", ("馬達拉溪登山口宿營地", "九九山莊", "中霸山屋", "霸南山屋")),),
    ),
    "志佳陽稜脈": Rule(routes=((SP, ("志佳陽",)),)),
    "北一段": Rule(
        routes=((TR, ("南湖", "北一段")), (POLICE, ("南湖", "北一段", "中央尖山", "審馬陣山"))),
        cabins=(("太魯閣", ("雲稜山屋", "雲稜營地", "審馬陣山屋", "南湖山屋", "南湖營地")),),
        note="南湖大山線同時需要太管處入園證與警政署入山證。",
    ),
    "奇萊連峰": Rule(
        routes=((TR, ("奇萊", "屏風山")),),
        cabins=(("太魯閣", ("黑水塘山屋", "成功山屋", "成功二號堡", "奇萊山屋", "屏風避難山屋")),),
    ),
    "北二段": Rule(
        routes=((TR, ("北二段", "畢祿", "閂山", "羊頭")),),
        note="無明山、甘薯峰通常以北二段縱走攀登，申請「北二段」或「北一段縱走北二段」。",
    ),
    "合歡群峰": Rule(
        no_permit=True,
        note="合歡群峰的一般登山步道位於太魯閣國家公園一般管制區，通常不必申請入園證；走非一般步道或特殊路線前請向太管處確認。",
    ),
    "太魯閣山列": Rule(
        routes=((TR, ("其他（非傳統路線但進入區域屬生態保護區）",)),),
        cabins=(("太魯閣", ("磐石中峰避難小屋",)),),
        note="一站式服務網沒有以這幾座山命名的路線，屬太魯閣生態保護區的非傳統路線，申請「其他（非傳統路線…）」。",
    ),
    "東郡山彙": Rule(routes=((POLICE, ("東郡", "東巒大山", "無雙山")),)),
    "干卓萬群峰": Rule(
        routes=((POLICE, ("卓社大山", "牧山")),),
        note="干卓萬山、萬東山西峰常與卓社大山、牧山同行程，申請同一區（南投縣信義鄉）的入山證。",
    ),
    "能高安東軍": Rule(
        routes=((POLICE, ("能高安東軍", "能高越嶺", "白石山", "安東軍山")),),
        cabins=((FORESTRY, ("天池山莊/營地",)),),
    ),
    "白姑山群": Rule(
        note="一站式服務網找不到白姑大山的入山證路線；出發前請向轄區（臺中市和平區／南投縣仁愛鄉）警察機關確認是否需要申請。",
    ),
    "丹大山列": Rule(
        routes=((POLICE, ("丹大", "內嶺爾山", "義西請馬至山", "六順山")), ("野生動物保護區", ("丹大",))),
        note="丹大地區部分路段屬丹大野生動物保護區，需另外申請保護區進入許可。",
    ),
    "大武地壘": Rule(
        routes=((POLICE, ("北大武山", "檜谷山莊")),),
        cabins=((FORESTRY, ("檜谷山莊/營地",)),),
    ),
}

# 個別山頭和所屬分區不同的地方
PEAK_RULES: dict[str, Rule] = {
    "玉山前峰": Rule(routes=((YS, ("玉山前峰",)),)),
    "南玉山": Rule(
        routes=((YS, ("1~15天(其他路線)",)),),
        cabins=(("玉山", ("排雲山莊", "圓峰山屋/營地")),),
        note="南玉山、東小南山、鹿山屬玉山群峰的非傳統路線，申請玉管處「1~15天(其他路線)」。",
    ),
    "東小南山": Rule(
        routes=((YS, ("1~15天(其他路線)",)),),
        cabins=(("玉山", ("排雲山莊", "圓峰山屋/營地")),),
        note="屬玉山群峰的非傳統路線，申請玉管處「1~15天(其他路線)」。",
    ),
    "鹿山": Rule(
        routes=((YS, ("1~15天(其他路線)",)),),
        cabins=(("玉山", ("排雲山莊",)),),
        note="屬玉山群峰的非傳統路線，申請玉管處「1~15天(其他路線)」。",
    ),
    "奇萊南峰": Rule(
        routes=((TR, ("奇萊南峰",)), (POLICE, ("能高越嶺",))),
        cabins=((FORESTRY, ("天池山莊/營地",)),),
        note="常見走法是從能高越嶺道經天池山莊上奇萊南峰。",
    ),
    "南華山": Rule(
        routes=((POLICE, ("能高越嶺",)),),
        cabins=((FORESTRY, ("天池山莊/營地",)),),
        note="從能高越嶺道經天池山莊上南華山（能高山北峰）。",
    ),
    "八通關山": Rule(
        routes=((YS, ("八通關",)),),
        cabins=(("玉山", ("樂樂山屋", "觀高山屋", "中央金礦山屋")),),
    ),
    "向陽山": Rule(
        routes=((POLICE, ("向陽山", "三叉向陽嘉明湖")), ("國家步道", ("向陽山屋", "嘉明湖"))),
        cabins=((FORESTRY, ("向陽山屋", "嘉明湖山屋/營地")),),
        note="經嘉明湖國家步道，需要警政署入山證與林業署山屋（抽籤）。",
    ),
    "三叉山": Rule(
        routes=((POLICE, ("三叉山", "三叉向陽嘉明湖")), ("國家步道", ("向陽山屋", "嘉明湖"))),
        cabins=((FORESTRY, ("向陽山屋", "嘉明湖山屋/營地")),),
        note="經嘉明湖國家步道，需要警政署入山證與林業署山屋（抽籤）。",
    ),
    "關山": Rule(
        routes=((YS, ("庫哈諾辛山/關山",)),),
        cabins=(("玉山", ("庫哈諾辛山屋/營地",)),),
    ),
}


@dataclass
class PeakPlan:
    rank: int
    name: str
    height_m: str
    district: str
    range: str
    area: str
    national_park: str
    grade: str
    routes: list[dict] = field(default_factory=list)
    required_permits: list[str] = field(default_factory=list)
    cabins: list[dict] = field(default_factory=list)
    note: str = ""
    no_permit: bool = False
    coverage: str = ""  # 已對到路線 / 不需申請 / 未找到
    abc: str = ""       # 舊制 A / B / C / C+ 難度分級
    abc_note: str = ""
    coords: dict | None = None                          # 山頂座標（OSM）
    tracks: list[dict] = field(default_factory=list)    # 經過這座山的路線：距離、爬升、GPX

    def to_dict(self) -> dict:
        return self.__dict__.copy()


def load_peaks() -> list[dict]:
    return json.loads(files("hiking_mcp").joinpath("data/baiyue.json").read_text(encoding="utf-8"))


def load_abc() -> dict:
    """舊制 A/B/C/C+ 分級（含來源與說明）。"""
    return json.loads(files("hiking_mcp").joinpath("data/abc_grades.json").read_text(encoding="utf-8"))


ABC_ORDER = {"A": 1, "B": 2, "C": 3, "C+": 4}


def _load_json(name: str, default):
    p = files("hiking_mcp").joinpath(f"data/{name}")
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except (FileNotFoundError, OSError, ValueError):
        return default


def load_tracks() -> dict:
    """scripts/build_tracks.py 產生的路線統計（還沒建置時回傳空的）。"""
    return _load_json("tracks.json", {"tracks": {}, "source": "", "note": ""})


def peak_tracks(name: str, tracks: dict | None = None) -> list[dict]:
    t = (tracks or load_tracks())["tracks"]
    hits = [
        {"slug": slug, **{k: v[k] for k in ("name", "osm_id", "distance_km", "ascent_m", "descent_m", "max_ele_m", "file")},
         # 路線方向不一定（依 OSM 繪製方向），體力等級取上升與下降較大者，保守估計
         **(effort(v["distance_km"], max(v["ascent_m"], v["descent_m"])) or {}),
         "high_altitude": (v.get("max_ele_m") or 0) >= 3000,
         **times(v["distance_km"], v["ascent_m"], v["descent_m"]),
         "trailheads": gpx_endpoints(v["file"])}
        for slug, v in t.items() if name in v.get("peaks", [])
    ]
    return sorted(hits, key=lambda x: x["distance_km"])


def _match(routes: list[Route], rule: Rule) -> list[Route]:
    out: list[Route] = []
    for agency_kw, kws in rule.routes:
        for r in routes:
            if agency_kw not in r.agency and agency_kw not in r.main_route:
                continue
            # 只比對路線名稱：主路線名稱太廣（例如「八通關線」底下也有乙女瀑布單日往返）
            if any(kw in r.name for kw in kws) and r not in out:
                out.append(r)
    # 可申請、本日開放的排前面
    return sorted(out, key=lambda r: (r.can_apply != "可申請", r.today_status != "本日開放"))


def plan_peaks(routes: list[Route], cabin_names: dict[str, list[str]]) -> list[PeakPlan]:
    """把每座百岳對到官方路線與山屋。cabin_names：{園區: [官網上的山屋名稱]}，用來確認山屋還存在。"""
    plans: list[PeakPlan] = []
    abc = load_abc()
    tracks = load_tracks()
    coords = _load_json("peak_coords.json", {})
    for pk in load_peaks():
        rule = PEAK_RULES.get(pk["name"]) or GROUP_RULES.get(pk["route"], Rule())
        matched = _match(routes, rule)
        permits: list[str] = []
        for r in matched:
            for perm in r.required_permits:
                if perm not in permits:
                    permits.append(perm)
        cabins = [
            {"park": park, "name": n}
            for park, names in rule.cabins
            for n in names
            if n in cabin_names.get(park, [])
        ]
        if rule.no_permit:
            coverage = "不需申請"
        elif matched:
            coverage = "已對到路線"
        else:
            coverage = "未找到"
        plans.append(
            PeakPlan(
                rank=pk["rank"], name=pk["name"], height_m=pk["height_m"], district=pk["district"],
                range=pk["range"], area=pk["route"], national_park=pk["national_park"], grade=pk["grade"],
                routes=[
                    {"route_id": r.route_id, "agency": r.agency, "name": r.name, "can_apply": r.can_apply,
                     "today_status": r.today_status, "required_permits": r.required_permits, "apply_url": r.apply_url}
                    for r in matched
                ],
                required_permits=permits, cabins=cabins, note=rule.note, no_permit=rule.no_permit, coverage=coverage,
                abc=abc["grades"].get(pk["name"], ""), abc_note=abc["conflicts"].get(pk["name"], ""),
                coords=coords.get(pk["name"]), tracks=peak_tracks(pk["name"], tracks),
            )
        )
    return plans
