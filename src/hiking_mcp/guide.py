"""常用登山申請的說明與官方連結（整理自一站式服務網的「各機關登山申辦須知」與首頁說明）。"""

from __future__ import annotations

PORTAL = "https://hike.taiwan.gov.tw/"

PERMIT_TYPES = [
    {
        "permit": "入園許可證（國家公園）",
        "issuer": "內政部國家公園署：玉山（玉管處）、雪霸（雪管處）、太魯閣（太管處）國家公園管理處",
        "when_needed": "進入國家公園生態保護區的登山路線。",
        "how_to_apply": "在一站式服務網「線上申請」選擇國家公園路線；系統會依路線自動判斷是否需要一併申請入山證。",
        "links": {
            "線上申請": PORTAL + "apply_1.aspx",
            "雪霸申辦規定與須知": PORTAL + "notice_a8.aspx",
            "雪霸登山須知": PORTAL + "notice_a7.aspx",
        },
    },
    {
        "permit": "入山許可證（警政署）",
        "issuer": "內政部警政署（依《國家安全法》第6條，進入山地管制區須申請）",
        "when_needed": "路線經過山地管制區時。open.aspx 路線表「警政署入山證」欄打 V 者需要。",
        "how_to_apply": "國家公園路線會在申請入園時一併處理；非國家公園的管制區路線在一站式服務網選「入山證申請」。",
        "links": {
            "線上申請": PORTAL + "apply_1.aspx",
            "國家安全法": "https://law.moj.gov.tw/LawClass/LawAll.aspx?PCode=A0030028",
        },
    },
    {
        "permit": "山屋/營地住宿（林業及自然保育署）",
        "issuer": "農業部林業及自然保育署",
        "when_needed": "住宿天池山莊、嘉明湖山屋/營地、向陽山屋、檜谷山莊/營地等林業署山屋。",
        "how_to_apply": "在一站式服務網「線上申請」選擇對應山屋；名額可在「宿營地及山屋可申請數量」查詢。",
        "links": {
            "宿營地及山屋可申請數量": PORTAL + "bed_0.aspx",
            "嘉明湖/向陽申請須知": PORTAL + "notice_b3.aspx",
            "嘉明湖/向陽收費基準": PORTAL + "notice_b6.aspx",
            "檜谷山莊申請須知": PORTAL + "notice_b1.aspx",
            "檜谷山莊收費基準": PORTAL + "notice_b4.aspx",
            "天池山莊住宿申請須知": "https://tconline.forest.gov.tw/ifa/?parent_id=253",
            "天池山莊收費及退費基準": "https://tconline.forest.gov.tw/ifa/?parent_id=192",
            "九九山莊申請須知": PORTAL + "notice_b7.aspx",
        },
    },
    {
        "permit": "自然保護(留)區 / 野生動物保護區進入許可（林業及自然保育署）",
        "issuer": "農業部林業及自然保育署",
        "when_needed": "進入自然保留區、自然保護區或野生動物保護區（例如插天山、鴛鴦湖、九九峰）。",
        "how_to_apply": "在一站式服務網「線上申請」選擇對應保護區。",
        "links": {
            "線上申請": PORTAL + "apply_1.aspx",
            "申請進入自然保留區許可辦法": "https://law.moj.gov.tw/LawClass/LawAll.aspx?pcode=M0040036",
        },
    },
]

STEPS = [
    "1. 用 search_routes 確認路線在一站式服務網受理範圍，且「可否申請」為可申請、「本日狀態」為開放。",
    "2. 看路線需要哪些許可（入園證 / 入山證 / 林業署住宿 / 保護區），用 get_route_detail 讀備註。",
    "3. 需要住山屋時，用 get_cabin_availability 查床位；國家公園山屋多採抽籤或排隊遞補。",
    "4. 到首頁的「可申請日期試算」確認開放申請期間（各路線不同）。",
    "5. 在一站式服務網「線上申請」填寫隊員資料並送出（本工具不會代為送出）。",
    "6. 用「申請進度查詢」追蹤審核；國家公園山屋需在期限內繳費。",
    "7. 入園日前列印許可證；下山後於「出園回報」回報。",
]

USEFUL_LINKS = {
    "一站式服務網首頁（含可申請日期試算）": PORTAL + "web_index.aspx",
    "如何申請入山/入園許可證": PORTAL + "web_illustrate.aspx",
    "線上申請": PORTAL + "apply_1.aspx",
    "草稿編輯": PORTAL + "apply_2_1.aspx",
    "申請進度查詢": PORTAL + "apply_3.aspx",
    "申請資料異動/取消": PORTAL + "apply_2.aspx",
    "繳費/退費查詢": PORTAL + "apply_4.aspx",
    "出園回報": PORTAL + "apply_6.aspx",
    "登山路線開放狀態": PORTAL + "open.aspx",
    "各機關登山申辦須知": PORTAL + "notice.aspx",
    "天候狀況查詢": PORTAL + "information_3.aspx",
    "常見問答": PORTAL + "news_7.aspx",
    "林業署山區手機可通訊點": "https://www.forest.gov.tw/0004548/0073591",
    "登山活動注意事項（運動部）": "https://law.sports.gov.tw/NewsContent.aspx?id=83&KW=%E7%99%BB%E5%B1%B1%E6%B4%BB%E5%8B%95",
}


def permit_guide() -> dict:
    return {
        "summary": (
            "臺灣登山申請一站式服務網整合了國家公園署（玉山、雪霸、太魯閣）入園申請、"
            "林業及自然保育署山屋/營地與自然保護(留)區、警政署入山申請，提供統一入口，再由各機關個別審核。"
        ),
        "permit_types": PERMIT_TYPES,
        "steps": STEPS,
        "links": USEFUL_LINKS,
        "disclaimer": "規定會變動，申請前請以一站式服務網與各機關公告為準。",
    }
