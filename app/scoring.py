from __future__ import annotations

import re
from typing import Any, Dict, List, Optional, Tuple


PROVINCES = [
    "湖南", "广东", "广西", "湖北", "江西", "福建", "浙江", "江苏", "安徽", "河南",
    "河北", "山东", "山西", "陕西", "四川", "重庆", "贵州", "云南", "甘肃", "青海",
    "辽宁", "吉林", "黑龙江", "内蒙古", "宁夏", "新疆", "西藏", "海南", "北京",
    "天津", "上海",
]

CITY_TO_PROVINCE = {
    "长沙": "湖南", "株洲": "湖南", "湘潭": "湖南", "衡阳": "湖南", "邵阳": "湖南",
    "岳阳": "湖南", "常德": "湖南", "张家界": "湖南", "益阳": "湖南", "郴州": "湖南",
    "永州": "湖南", "怀化": "湖南", "娄底": "湖南", "湘西": "湖南",
}

HUNAN_CITIES = [city for city, province in CITY_TO_PROVINCE.items() if province == "湖南"]

PHONE_RE = re.compile(r"(?<!\d)(?:\+?86[-\s]?)?(1[3-9]\d)[-\s]?(\d{4})[-\s]?(\d{4})(?!\d)")
WECHAT_RE = re.compile(
    r"(?:微信|薇信|徽信|威信|v信|V信|vx|VX|wx|WX|weixin)\s*(?:号|同号)?\s*[:：]?\s*"
    r"([A-Za-z][A-Za-z0-9_-]{5,19})"
)
QQ_RE = re.compile(r"(?:QQ|qq|Qq|扣扣)\s*(?:号)?\s*[:：]?\s*([1-9]\d{4,11})")

CREATOR_NAME_RE = re.compile(
    r"(单招|升学|招生|教育|老师|培训|学院|学校|职教|指导|规划|咨询|学长|学姐|助手|百科|政策|情报|服务中心|工作室)"
)

MARKETING_RE = re.compile(
    r"(招代理|招合作|寻找代理|代理加盟|渠道合作|招商加盟|招生老师|招生办|招生中|正在招生|"
    r"欢迎报考|欢迎咨询|欢迎私信|报名咨询|专业办理|包过|保过|内部名额|协议班|学历提升|"
    r"自考本科|成人高考|专升本|资料出售|出售资料|卖资料|有偿分享|低价出|免费领资料|"
    r"领取资料|教你怎么报|内部资料|备考资料|想进的)"
)

PERSONAS = ["中职在校/应届", "中职往届/社会考生", "普高生", "家长", "未识别"]

# 需求分类按“可执行优先级”排列：命中多个时，第一个作为核心需求，其余进入详细标签。
NEED_PATTERNS: List[Tuple[str, str]] = [
    ("培训报班", r"(报班|培训班|培训机构|辅导班|补课|一对一|网课|培训哪家|靠谱的?机构|想报.{0,2}班|想去.{0,2}培训)"),
    (
        "备考资料",
        r"(考纲|考试大纲|复习资料|备考资料|资料|真题|试卷|题库|复习|备考方法|怎么备考|教材|"
        r"考什么|考试科目|考试内容)",
    ),
    (
        "报名政策",
        r"(怎么报名|如何报名|报名时间|什么时候报名|几月报名|报名条件|报名流程|在哪报名|哪里报名|"
        r"报名入口|报名材料|准备什么材料|怎么报考|如何报考|什么时候报考|报考时间|报考条件|报考流程|"
        r"报考入口|报名资格|可以报吗|能报吗|可以参加吗|能参加吗|什么条件|需要准备什么|"
        r"还可以.{0,6}吗|可以.{0,6}(?:单招|大专|高职)吗|能报.{0,6}吗|往届生可以|社会考生可以)",
    ),
    ("考试时间", r"(什么时候考试|考试时间|几月考试|多久考试|考试安排)"),
    ("费用/分数", r"(学费|多少钱|费用|分数线|多少分|录取分|难不难|难考吗|好考吗|能上吗|多少分能上)"),
    (
        "院校选择",
        r"(学校|院校|公办|民办|哪所|能上什么|大专推荐|推荐.{0,4}(?:大专|学校|院校)|"
        r"有哪些.{0,4}(?:学校|大专|院校)|(?:什么|哪|哪些|哪个|好的).{0,5}(?:大专|学校|院校))",
    ),
    ("专业选择", r"(专业|跨专业|选什么专业|能报哪些专业|哪些专业|就业)"),
]

NEED_ADVICE = {
    "培训报班": "报班决策信号最强：尽快私信了解学生基础、目标院校和预算，再邀约试听或测评。",
    "备考资料": "先用考纲、真题或复习清单建立信任，再了解分数基础，推荐资料或备考方案。",
    "报名政策": "先发报名时间线、报名条件和材料清单，确认应届/往届及学籍情况。",
    "考试时间": "发送考试时间与报名节点提醒，顺势确认是否已经开始备考。",
    "费用/分数": "发往年参考分数、学费区间和院校对比，先回答可行性，再谈规划。",
    "院校选择": "发湖南公办/民办院校及专业对比表，先问分数与意向城市，再做择校建议。",
    "专业选择": "发专业目录、课程与就业方向，结合中职原专业判断是否可以跨报。",
    "意向表达": "先通过评论或私信确认身份、目标年份和具体问题，再引导到择校或资料。",
    "其他": "先人工查看评论原文与主页，判断是否为目标考生，再决定是否跟进。",
}

INTENT_PATTERNS: List[Tuple[str, str, int]] = [
    (
        "明年/目标年份",
        r"(明年.{0,6}(?:单招|大专|高职|升学|对口)|{year_short}\s*届|"
        r"{year_short}\s*年?\s*(?:单招|大专|高职|升学)|"
        r"{year}\s*年?\s*(?:单招|大专|高职|升学|高考))",
        16,
    ),
    (
        "明确报考意向",
        r"((?:想走|打算走|准备走|想参加|打算参加|准备参加|想报|打算报|准备报|想读|打算读|准备读).{0,5}(?:单招|高职|大专|对口升学)|想单招|打算单招|准备单招)",
        14,
    ),
    (
        "报名/择校提问",
        r"(怎么报名|如何报名|报名时间|什么时候报名|几月报名|报名条件|报名流程|在哪报名|哪里报名|报名入口|"
        r"怎么考|考什么|考试科目|考试内容|多少分|分数线|难考吗|难不难|能上什么|有哪些学校|什么学校|"
        r"院校推荐|专业推荐|怎么选|求推荐|求指导|求建议|求资料|求考纲|求真题|求试卷|求复习资料|"
        r"考试大纲|考纲|想了解|想咨询|有没有.{0,8}(?:推荐|学校)|"
        r"可以报吗|能报吗|可以参加吗|能参加吗|什么条件|需要准备什么|还可以.{0,5}吗|"
        r"可以.{0,5}(?:单招|大专|高职)吗|能报.{0,5}吗|来得及吗|"
        r"什么时候报考|报考时间|报考条件|怎么报考|如何报考|报考流程|报考入口|什么时候考试|考试时间)",
        12,
    ),
    ("单招/高职核心词", r"(单招|高职|大专|专科|对口升学|报考)", 4),
    (
        "中职/往届身份",
        r"(中专|中职|职高|技校|职业高中|职专|三校生|往届|社会考生|复读生|复读|辍学|高二|高三)",
        6,
    ),
    ("备考/培训需求", r"(报班|培训哪家|培训机构推荐|靠谱的?培训|求.{0,4}培训|需要.{0,5}辅导|求辅导|想补课|买资料|求题库|要资料)", 8),
    ("紧迫/行动信号", r"(在线等|急求|挺急|求回复|求私信|怎么联系|私我|滴滴我)", 4),
]


def _contains_any(text: str, terms: List[str]) -> bool:
    return any(term in text for term in terms)


def detect_region(text: str, author_region: str, target_province: str = "湖南") -> Tuple[str, str, int]:
    """返回 (展示地域, 匹配来源, 地域加分)。"""
    text = text or ""
    author_region = (author_region or "").replace("IP属地：", "").replace("IP属地:", "").strip()
    for province in PROVINCES:
        if province in text:
            if province == target_province:
                bonus = 8
                for city in HUNAN_CITIES:
                    if city in text:
                        return f"{province}·{city}", "text", min(bonus + 4, 12)
                return province, "text", bonus
            return province, "text", 0
    for city, province in CITY_TO_PROVINCE.items():
        if city in text:
            display = f"{province}·{city}"
            return display, "text", 12 if province == target_province else 0
    if author_region:
        for city, province in CITY_TO_PROVINCE.items():
            if city in author_region:
                return f"{province}·{city}", "author_region", 6 if province == target_province else 0
        for province in PROVINCES:
            if province in author_region:
                return province, "author_region", 6 if province == target_province else 0
        return author_region[:20], "author_region", 0
    return "", "", 0


def region_matches_province(region: str, target_province: str) -> bool:
    """判断抖音 IP 属地是否属于重点省份；空属地视为不匹配。"""
    if not region or not target_province:
        return False
    cleaned = (
        str(region)
        .replace("IP属地：", "")
        .replace("IP属地:", "")
        .replace("IP：", "")
        .replace("IP:", "")
        .strip()
    )
    if cleaned.startswith(target_province):
        return True
    for city, province in CITY_TO_PROVINCE.items():
        if province == target_province and city in cleaned:
            return True
    return False


def extract_contacts(text: str) -> Dict[str, List[str]]:
    text = text or ""
    phones: List[str] = []
    for match in PHONE_RE.finditer(text):
        value = "".join(match.groups())
        if value not in phones:
            phones.append(value)
    wechat: List[str] = []
    for match in WECHAT_RE.finditer(text):
        value = match.group(1)
        if value.lower() not in {"weixin", "wechat"} and value not in wechat:
            wechat.append(value)
    qq: List[str] = []
    for match in QQ_RE.finditer(text):
        value = match.group(1)
        if value not in qq:
            qq.append(value)
    return {"phones": phones, "wechat": wechat, "qq": qq}


def merge_contacts(items: List[Dict[str, List[str]]]) -> Dict[str, List[str]]:
    merged: Dict[str, List[str]] = {"phones": [], "wechat": [], "qq": []}
    for item in items:
        for key in merged:
            for value in item.get(key, []):
                if value not in merged[key]:
                    merged[key].append(value)
    return merged


def contacts_count(contacts: Dict[str, List[str]]) -> int:
    return sum(len(contacts.get(key, [])) for key in ("phones", "wechat", "qq"))


def looks_like_creator(nickname: str) -> bool:
    return bool(CREATOR_NAME_RE.search(nickname or ""))


def classify_lead(
    evidences: List[Dict[str, Any]],
    settings: Dict[str, Any],
    contacts: Optional[Dict[str, List[str]]] = None,
    is_creator: bool = False,
) -> Dict[str, Any]:
    """在 A/B/C 意向外，再给出人群、核心需求、目标年份、详细标签与跟进建议。"""
    target_year = int(settings.get("target_year", 2027))
    year_short = str(target_year)[-2:]
    text = "\n".join(str(item.get("text") or "") for item in evidences)
    compact = re.sub(r"\s+", "", text)

    # 目标年份：2027 / 27届 / 27单招 / 27年单招 / 明年
    target_year_re = re.compile(
        rf"(?:{target_year}|{year_short}\s*届|{year_short}\s*年?\s*(?:单招|大专|高职|升学|报考|高考)|明年)"
    )
    explicit_years = {int(y) for y in re.findall(r"(20(?:2\d))", compact)}
    explicit_years.update(2000 + int(y) for y in re.findall(r"(?<!\d)(2[4-9]|3[0-1])\s*届", compact))
    other_years = sorted(year for year in explicit_years if 2020 <= year <= 2035 and year != target_year)
    if target_year_re.search(compact):
        year_tag = f"{target_year}届"
    elif other_years:
        year_tag = "其他年份"
    else:
        year_tag = "未提及"

    # 人群身份
    if re.search(r"(家长|我妈|我爸|父母|孩子|儿子|女儿)", compact):
        persona = "家长"
    elif re.search(
        r"(中专|中职|职高|技校|职专|三校生|卫校|职业高中).{0,16}"
        r"(往届|毕业(?:了|有)?(?:一|两|二|三|四|五|六|七|八|九|十|几|多|[0-9]+)年|已经毕业|毕业了|毕业有)|"
        r"(往届|社会考生|复读生)",
        compact,
    ):
        persona = "中职往届/社会考生"
    elif re.search(r"(中专|中职|职高|技校|职专|三校生|卫校|职业高中)", compact):
        persona = "中职在校/应届"
    elif re.search(r"(普高|普通高中|高中在读|高二|高三|高中生|高二生|高三生|高考生|高考成绩|高中毕业)", compact):
        persona = "普高生"
    else:
        persona = "未识别"

    matched_needs = [label for label, pattern in NEED_PATTERNS if re.search(pattern, compact)]
    if matched_needs:
        need_type = matched_needs[0]
    elif re.search(r"(单招|高职|大专|专科|对口升学|升学)", compact):
        need_type = "意向表达"
    else:
        need_type = "其他"

    tags: List[str] = []
    if year_tag != "未提及":
        tags.append(year_tag)
    if persona != "未识别":
        tags.append(persona)
    for label in matched_needs:
        if label not in tags:
            tags.append(label)
    if need_type not in ("其他",) and need_type not in tags:
        tags.append(need_type)
    if contacts and contacts_count(contacts):
        tags.append("留联系方式")
    if MARKETING_RE.search(compact):
        tags.append("疑似营销")
    if is_creator:
        tags.append("创作者/机构号")

    return {
        "persona": persona,
        "need_type": need_type,
        "year_tag": year_tag,
        "tags": tags,
        "advice": NEED_ADVICE.get(need_type, NEED_ADVICE["其他"]),
    }


def score_lead(
    evidences: List[Dict[str, Any]],
    settings: Dict[str, Any],
    is_creator: bool = False,
) -> Dict[str, Any]:
    """根据全部公开评论证据计算意向分。相同规则只加一次，避免重复评论刷分。"""
    target_year = int(settings.get("target_year", 2027))
    year_short = str(target_year)[-2:]
    target_province = str(settings.get("province", "湖南"))
    text = "\n".join(str(item.get("text") or "") for item in evidences).strip()
    compact = re.sub(r"\s+", "", text)

    score = 0
    signals: List[Dict[str, Any]] = []

    for label, pattern, points in INTENT_PATTERNS:
        regex = re.compile(
            pattern.replace("{year_short}", year_short).replace("{year}", str(target_year))
        )
        if regex.search(compact):
            score += points
            signals.append({"label": label, "points": points, "kind": "positive"})

    if re.search(r"[?？]", compact) and any(s["label"] == "报名/择校提问" for s in signals):
        score += 2
        signals.append({"label": "直接提问", "points": 2, "kind": "positive"})

    author_regions = [str(item.get("author_region") or "") for item in evidences if item.get("author_region")]
    region, region_source, region_bonus = detect_region(
        compact, author_regions[0] if author_regions else "", target_province
    )
    if region_bonus:
        label = f"地域匹配（{target_province}）" if region_source == "text" else f"属地匹配（{target_province}）"
        score += region_bonus
        signals.append({"label": label, "points": region_bonus, "kind": "positive"})

    contacts = merge_contacts([extract_contacts(item.get("text") or "") for item in evidences])
    if contacts_count(contacts):
        score += 10
        signals.append({"label": "留有联系方式", "points": 10, "kind": "positive"})

    if MARKETING_RE.search(compact):
        score -= 28
        signals.append({"label": "疑似招生/营销号话术", "points": -28, "kind": "negative"})

    past_years = [str(year)[-2:] for year in range(2020, target_year)]
    past_pattern = (
        r"(?:" + "|".join(past_years) + r")\s*届|(?:20(?:" + "|".join(past_years) + r"))\s*年?.{0,4}(?:单招|升学|高考)"
    )
    if re.search(past_pattern, compact) or _contains_any(compact, ["已经上岸", "去年单招", "今年已经考上"]):
        score -= 12
        signals.append({"label": "非目标年份/已上岸", "points": -12, "kind": "negative"})

    future_years = [str(year)[-2:] for year in range(target_year + 1, target_year + 4)]
    future_pattern = r"(?:" + "|".join(future_years) + r")\s*届"
    if re.search(future_pattern, compact):
        score -= 8
        signals.append({"label": "目标年份之后", "points": -8, "kind": "negative"})

    if is_creator or looks_like_creator(evidences[0].get("nickname", "") if evidences else ""):
        score -= 15
        signals.append({"label": "内容创作者/机构号", "points": -15, "kind": "negative"})

    score = max(0, min(100, score))
    grade_a = int(settings.get("grade_a", 32))
    grade_b = int(settings.get("grade_b", 16))
    grade = "A" if score >= grade_a else ("B" if score >= grade_b else "C")
    signals.sort(key=lambda item: -abs(int(item["points"])))
    classification = classify_lead(evidences, settings, contacts, is_creator)
    return {
        "score": score,
        "grade": grade,
        "signals": signals,
        "contacts": contacts,
        "region": region,
        **classification,
    }
