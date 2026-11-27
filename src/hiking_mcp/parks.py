"""臺灣所有國家公園（含國家自然公園）的登山/生態保護區申請管道。

玉山、雪霸、太魯閣由一站式服務網受理，本 MCP 可即時查詢；
陽明山、墾丁等由各管理處自己的系統受理，這裡提供規定摘要與官方連結。
規定整理於 2026-11，可能變動，請以各管理處公告為準。
"""

from __future__ import annotations

HIKE = "https://hike.taiwan.gov.tw/"

NATIONAL_PARKS: list[dict] = [
    {
        "park": "玉山國家公園",
        "manager": "玉山國家公園管理處（玉管處）",
        "hiking_permit": "需要：進入生態保護區的登山路線須申請入園許可，部分路線另需入山證。",
        "channel": "臺灣登山申請一站式服務網",
        "live_query": "支援：search_routes(agency='玉管處')、list_cabins/get_cabin_availability(park='玉山')、list_day_trip_quotas",
        "popular": ["玉山主峰（排雲山莊）", "玉山前峰單日", "八通關越嶺", "南二段", "馬博橫斷", "瓦拉米步道"],
        "links": {
            "線上申請": HIKE + "apply_1.aspx",
            "宿營地查詢": HIKE + "bed_6.aspx",
            "登山須知": HIKE + "notice_a1.aspx",
            "申辦規定與須知（含費用）": HIKE + "notice_a2.aspx",
            "緊急聯絡資訊": HIKE + "notice_a3.aspx",
            "官網": "https://www.ysnp.gov.tw/",
        },
        "fees": "排雲山莊使用規費每人每宿新臺幣 480 元；其他依申辦規定。",
    },
    {
        "park": "雪霸國家公園",
        "manager": "雪霸國家公園管理處（雪管處）",
        "hiking_permit": "需要：進入生態保護區須申請入園許可，部分路線另需入山證。",
        "channel": "臺灣登山申請一站式服務網",
        "live_query": "支援：search_routes(agency='雪管處')、list_cabins/get_cabin_availability(park='雪霸')",
        "popular": ["雪山主峰", "武陵四秀", "大霸尖山", "聖稜線", "志佳陽大山"],
        "links": {
            "線上申請": HIKE + "apply_1.aspx",
            "宿營地查詢": HIKE + "bed_1.aspx",
            "登山須知": HIKE + "notice_a7.aspx",
            "申辦規定與須知（含費用）": HIKE + "notice_a8.aspx",
            "緊急聯絡資訊": HIKE + "notice_a9.aspx",
            "官網": "https://www.spnp.gov.tw/",
        },
    },
    {
        "park": "太魯閣國家公園",
        "manager": "太魯閣國家公園管理處（太管處）",
        "hiking_permit": "需要：進入生態保護區須申請入園許可，部分路線另需入山證。2027-02-01 起高山協作員也須一併申請。",
        "channel": "臺灣登山申請一站式服務網",
        "live_query": "支援：search_routes(agency='太管處')、list_cabins/get_cabin_availability(park='太魯閣')",
        "popular": ["奇萊主北", "南湖大山", "北一段", "屏風山", "畢祿山"],
        "links": {
            "線上申請": HIKE + "apply_1.aspx",
            "宿營地查詢": HIKE + "bed_4.aspx",
            "登山須知": HIKE + "notice_a4.aspx",
            "申辦規定與須知（含費用）": HIKE + "notice_a5.aspx",
            "緊急聯絡資訊": HIKE + "notice_a6.aspx",
            "官網": "https://www.taroko.gov.tw/",
        },
    },
    {
        "park": "陽明山國家公園",
        "manager": "陽明山國家公園管理處（陽管處）",
        "hiking_permit": (
            "一般步道（七星山、大屯山、擎天崗等）免申請；進入「磺嘴山生態保護區」須事先線上申請。"
            "依陽管處說明：入園日前 3 日（不含假日）至 30 日內申請；擎天崗端、鹿崛坪端兩個出入口，"
            "每日各開放 8 隊次、每隊 3~10 人；開放 09:30-16:00，須於 11:00 前進入。"
        ),
        "channel": "陽明山國家公園管理處「生態保護區進入申請」網路單一視窗（不在一站式服務網）",
        "live_query": "不支援即時查詢（管理處網站需 JavaScript，且 2026-11-27 查詢時顯示系統維護中）。",
        "popular": ["磺嘴山（擎天崗端 / 鹿崛坪端）", "翠翠谷"],
        "links": {
            "磺嘴山生態保護區說明": "https://www.ymsnp.gov.tw/main_ch/docDetail.aspx?uid=2096&pid=2093&docid=11267&rn=10038",
            "官網": "https://www.ymsnp.gov.tw/",
        },
        "verify": "舊申請網址 eip.ymsnp.gov.tw 目前無法連線，請由官網找現行申請入口。",
    },
    {
        "park": "墾丁國家公園",
        "manager": "墾丁國家公園管理處（墾管處）",
        "hiking_permit": (
            "一般遊憩區免申請；南仁山、龍坑生態保護區（以及溪仔口、鼻頭草原）須線上預約，"
            "並由墾管處認證的環境教育解說員帶領（每位解說員最多 15 人）。"
            "南仁山每日上限 1000 人、龍坑上下午各 150 人；每週關閉一天、每年關閉一個月；"
            "南仁山 08:00-15:00 進入，17:30 前離開。"
        ),
        "channel": "墾丁國家公園生態保護區預約申請系統（不在一站式服務網）",
        "live_query": "不支援即時查詢。",
        "popular": ["南仁山（南仁湖）", "龍坑", "溪仔口", "鼻頭草原"],
        "links": {
            "生態保護區預約申請": "https://reservapions.ktnp.gov.tw/",
            "陸域生態保護區說明": "https://www.ktnp.gov.tw/cp.aspx?n=46FC5BBFDC3C7585&s=3D7C9BFC4F86BF4A",
            "申請許可作業須知": "https://glrs.moi.gov.tw/LawContent.aspx?id=GL000885",
        },
    },
    {
        "park": "壽山國家自然公園",
        "manager": "壽山國家自然公園管理處",
        "hiking_permit": "未查到登山入園申請制度，一般步道可自由進入；特殊管制區域請以管理處公告為準。",
        "channel": "—",
        "live_query": "不適用",
        "popular": [],
        "links": {"官網": "https://snnp.nps.gov.tw/"},
    },
    {
        "park": "金門、台江、澎湖南方四島、東沙環礁國家公園",
        "manager": "各國家公園管理處",
        "hiking_permit": "非高山登山型國家公園，沒有登山入園申請；東沙環礁目前不對一般民眾開放。",
        "channel": "—",
        "live_query": "不適用",
        "popular": [],
        "links": {"國家公園署": "https://www.nps.gov.tw/"},
    },
]

OTHER_COMMON = [
    {
        "item": "林業及自然保育署山屋/營地（天池、嘉明湖、向陽、檜谷）",
        "channel": "臺灣登山申請一站式服務網",
        "live_query": "支援：list_cabins(park='林業署')、get_cabin_availability(park='林業署', cabin='嘉明湖')",
    },
    {
        "item": "自然保護(留)區 / 野生動物保護區（插天山、鴛鴦湖、九九峰、丹大等）",
        "channel": "臺灣登山申請一站式服務網",
        "live_query": "支援：search_routes(agency='自然保留區' / '自然保護區' / '野生動物保護區')",
    },
    {
        "item": "警政署入山證（山地管制區，例如能高越嶺、南三段、丹大橫斷）",
        "channel": "臺灣登山申請一站式服務網",
        "live_query": "支援：search_routes(agency='警政署入山')",
    },
]


def national_parks() -> dict:
    return {
        "national_parks": NATIONAL_PARKS,
        "other_common_permits": OTHER_COMMON,
        "as_of": "2026-11",
        "disclaimer": "規定會變動，申請前請以各管理處與一站式服務網公告為準。",
    }
