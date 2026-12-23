from __future__ import annotations

import copy
import re
from datetime import datetime
from typing import Any, Dict, List, Optional, Tuple

from .scoring import (
    A_CLASS_SCORE_RE,
    B_CLASS_RE,
    MARKETING_RE,
    contacts_count,
    detect_college_region,
    detect_mentioned_region,
    evaluate_school_fit,
    extract_contacts,
    extract_mentioned_colleges,
    is_noise_comment,
    looks_like_creator,
    merge_contacts,
    normalize_ip_location,
    parse_school_profile,
)

ENGINE_V3 = "v3"
ENGINE_V4 = "v4"
LEGACY_V3_VERSION_CODE = "v3-legacy"
DEFAULT_V4_VERSION_CODE = "v4.0-default"
SCHOOL_V4_VERSION_CODE = "v4.0-school"

# 100 分制 7 维默认权重（总和 100 分）
DEFAULT_V4_WEIGHTS: Dict[str, int] = {
    "personalized_need": 25,     # 个性化升学需求
    "clear_intent": 20,          # 明确报考意愿
    "target_year": 15,           # 目标届别
    "college_major": 15,         # 院校与专业需求
    "identity": 10,              # 学生或家长身份
    "action_stage": 10,          # 实际行动阶段
    "multi_valid_inquiry": 5,    # 多次有效咨询
}

DIMENSION_ORDER: Tuple[str, ...] = (
    "personalized_need",
    "clear_intent",
    "target_year",
    "college_major",
    "identity",
    "action_stage",
    "multi_valid_inquiry",
)

DIMENSION_META: Dict[str, Dict[str, Any]] = {
    "personalized_need": {
        "key": "personalized_need",
        "label": "个性化升学需求",
        "default_weight": 25,
        "desc": "分数择校、录取机会评估、报考资格核验、专业推荐、家长咨询等具体问题",
    },
    "clear_intent": {
        "key": "clear_intent",
        "label": "明确报考意愿",
        "default_weight": 20,
        "desc": "明确表达想走/打算/准备报考单招或升学（排除拒绝与已上岸）",
    },
    "target_year": {
        "key": "target_year",
        "label": "目标届别",
        "default_weight": 15,
        "desc": "明确届别优先于年级与相对时间推断；缺少真实发布时间时不强行推算，视频标题年份不直接认定",
    },
    "college_major": {
        "key": "college_major",
        "label": "院校与专业需求",
        "default_weight": 15,
        "desc": "提及具体目标院校、公办/民办选择、具体专业或专业推荐对比",
    },
    "identity": {
        "key": "identity",
        "label": "学生或家长身份",
        "default_weight": 10,
        "desc": "中职/职高/技校/普高/往届/社会考生本人，或家长替孩子咨询",
    },
    "action_stage": {
        "key": "action_stage",
        "label": "实际行动阶段",
        "default_weight": 10,
        "desc": "报名流程/入口/材料/志愿填报、备考复习、报班测评或留联系方式",
    },
    "multi_valid_inquiry": {
        "key": "multi_valid_inquiry",
        "label": "多次有效咨询",
        "default_weight": 5,
        "desc": "存在 2 条及以上去重后的实质有效咨询评论（水评与口令不计）",
    },
}

DEFAULT_V4_THRESHOLDS: Dict[str, int] = {
    "grade_s": 75,
    "grade_a": 50,
    "grade_b": 25,
}

V4_GRADES: Tuple[str, ...] = ("S", "A", "B", "C")
GRADE_RANK: Dict[str, int] = {"S": 4, "A": 3, "B": 2, "C": 1}

# ---- 自然语言与口语化规则（严格逐条评论匹配，禁止跨评论拼接制造虚假意向） ----

_EMOJI_RE = re.compile(r"\[[^\[\]\n]{1,16}\]")
_PUNCT_WS_RE = re.compile(r"[\s\W_]+", re.UNICODE)
_PURE_DIGITS_RE = re.compile(r"^\d{1,10}$")
_STRICT_INT_STR_RE = re.compile(r"^[+-]?\d+$")

# 互动口令（不含个性化升学需求）
_INTERACTION_COMMAND_RE = re.compile(
    r"^(?:"
    r"666+|111+|222+|333+|888+|999+|1|2|3|"
    r"蹲|蹲一个|蹲一下|蹲资料|插眼|码住|马住|收藏|收藏了|关注|关注了|已关注|已赞|点赞|点赞了|打卡|顶|顶一下|"
    r"滴滴|滴我|dd|DD|踢我|踢一下|踢踢|私我|私信我|私聊我|发我|发一下|发我一份|求发|想要|我想要|要一份|求一份|"
    r"谢谢|谢谢老师|感谢|感谢老师|老师好|辛苦了|收到|好的|好|ok|OK|可以|加油|冲|冲冲冲|"
    r"(?:求|要|领|领取|发我|发一下|发一份|想要|给一份|来一份)?(?:资料|规划|规划表|规则表|时间线|流程表|院校表|分数表|真题|题库|考纲|大纲|电子版)"
    r"(?:谢谢|感谢|老师|发我|私我|怎么领|在哪领|怎么拿|哪里领|可以吗|行吗|吗|呀|啊|呢|呗|吧)?"
    r")$"
)

# 单纯领取资料意图（整条评论只表达领资料/考纲/规划表/真题，即使含“可以吗/行吗”等礼貌用语）
_MATERIAL_CLAIM_RE = re.compile(
    r"(?:求|要|领|领取|发我|发一下|发一份|怎么领|在哪领|哪里领|怎么拿|有吗|有没有|给我|来一份|求一份|想要)"
    r".{0,10}(?:资料|规划表|规则表|时间线|流程表|院校表|分数表|真题|题库|试卷|考纲|大纲|电子版|复习资料|备考资料)"
    r"|(?:资料|规划表|规则表|时间线|院校表|分数表|真题|题库|考纲|大纲).{0,6}(?:怎么领|在哪领|哪里领|发我|私我|求发|给一份|怎么拿|有吗|可以吗|行吗)"
)

# 维度 1：个性化升学需求（禁止将孤立的“可以吗/行吗/行不行”或问号本身识别为录取咨询）
_SCORE_MENTION_RE = re.compile(
    r"(?:学考|语数英|文化分?|文化课|平时分?|平时成绩|模考|联考|三科|总分|考了|大概|只有|才|目前|现在|成绩)"
    r".{0,4}(?:\d{2,3}(?![\d来多]?[万千百元块岁年届月日号])\s*(?:分|多分|左右|上下)?)|"
    r"(?<!\d)(?:[1-5]\d{2}|[6-9]\d)\s*(?:分|多分)(?:左右|上下)?|"
    r"(?<![\dA-Za-z])(?:1\d{2}|2\d{2}|300)(?![\d来多]?[万千百元块岁年届月日号])(?![\d])\s*"
    r"(?:可以|能|能不能|可不可以|适合|考|报|去|上|进|稳|冲|专业|院校|学校|大专|公办|民办|有戏|有机会|有风险|怎么样|咋报|选|挑)|"
    r"(?:偏科|成绩(?:不太好|不好|一般|差|很差|中等|倒数)|基础(?:差|弱|一般|不好)|语数英(?:很差|不好|一般)|数学(?:不好|差|零基础)|英语(?:不好|差|零基础))"
)
_BARE_HUNAN_SCORE_RE = re.compile(r"(?<![\dA-Za-z])(?:1\d{2}|2\d{2}|300)(?![\d来多]?[万千百元块岁年届月日号])(?![\d])")
_SCORE_COLLEGE_ASK_RE = re.compile(
    r"(?:多少分|几分|分数线|录取分|最低分|控线|够不够|够分|差几分|分能上|分能报|分能进|分能考|分可以报|分能去|"
    r"能报(?:什么|哪|哪些|哪个|啥)|能上(?:什么|哪|哪些|哪个|啥)|能考(?:什么|哪|哪些|哪个|啥)|"
    r"适合(?:报|上|考|读|去|选)(?:什么|哪|哪些|哪个|啥)|"
    r"(?:考|填|报|选)(?:哪个|哪所|哪家)(?:学校|院校|大专|专业)?|"
    r"(?:稳一点|稳妥点|稳一些|求稳)|"
    r"冲(?:一下|一冲|哪个|哪所)|"
    r"(?<!绝对不是)(?<!绝不是)(?<!并不是)(?<!不是)(?<!并非)(?<!不算)保底|"
    r"稳妥|梯队|性价比|挑学校|选学校|择校|推荐.{0,6}(?:学校|院校|大专|公办))"
)
_ADMISSION_CHANCE_RE = re.compile(
    r"(?:稳不稳|稳吗|稳不|稳一点|稳妥点|有希望吗|希望大吗|机会大吗|有机会吗|有机会.{0,4}(?:吗|不|没)|"
    r"概率(?:多大|大吗|高吗)|录取(?:概率|机会)|被录取(?:概率|机会)|"
    r"有风险吗|风险大吗|风险高吗|悬吗|悬不悬|容易吗|容易不|好过吗|好过不|"
    r"好考吗|好考不|好进吗|好进不|难考吗|难不难|难进吗|"
    r"能上岸吗|好上岸吗|能被?录取?(?:吗|不)?|能不能被?录取?|会不会被?录取?|录得上吗|"
    r"(?:可以|能|能不能|可不可以)(?:上|去|进|考上|考进|录进)[\u4e00-\u9fff]{2,16}(?:吗|嘛|不)|"
    r"能上吗|能上不|能进吗|能进不|考得上吗|有戏吗|戏大吗|靠不靠谱)"
)
_ELIGIBILITY_RE = re.compile(
    r"(?:报考(?:条件|资格|要求)|报名(?:条件|资格|要求)|什么条件|资格审查|审核|"
    r"(?:能|可以|能不能|可不可以|允不允许|行不行)(?:直接|一起|跨省|异地)?(?:报|报考|参加|走单招|跨报|跨专业|跨大类|转专业)|"
    r"(?:往届生?|社会考生|复读生?|中专生?|中职生?|职高生?|技校生?|三校生|退役军人|外省|跨省|外地户籍|非湖南户籍|没学籍|退学|辍学).{0,10}(?:能报|可以报|能参加|可以参加|怎么报|如何报|咋报|行不行|符合)|"
    r"(?:没有|没参加|没考|缺考|没过|挂科|不合格).{0,6}(?:学考|会考|毕业证|语数英)|"
    r"(?:跨大类|跨专业|转专业|单招和高考|单招还是高考|普高走B类|中专走A类))"
)
_MAJOR_RECOMMEND_RE = re.compile(
    r"(?:什么专业|啥专业|哪个专业|哪些专业|专业推荐|推荐.{0,4}专业|专业怎么选|选什么专业|学什么专业|"
    r"好就业|就业(?:怎么样|如何|前景|率|好不好)|有前途|吃香|热门专业|冷门专业|适合(?:男生|女生|女孩子|男孩子)|"
    r"(?:薪资|待遇|工资|前景|出路).{0,4}(?:怎么样|如何|高不高|好不好)|"
    r"(?:分析检验|技术|专业|方向).{0,6}(?:对比|选哪个|哪个好|怎么样|如何|行不行|好不好|坑不坑))"
)
_PARENT_IDENTITY_RE = re.compile(
    r"(?:我家(?:孩子|娃|儿子|女儿|闺女|丫头|崽|小孩|男孩|女孩)|"
    r"(?:帮|替|给)(?:孩子|娃|儿子|女儿|闺女|小孩|我家).{0,4}(?:问|了解|咨询|看看|选|报|找)|"
    r"(?:我|家里)(?:儿子|女儿|闺女|丫头|娃|孩子|小孩)|作为家长|家长.{0,4}(?:咨询|请教|问|不懂|操心)|"
    r"(?:孩子|儿子|女儿|娃|闺女)(?:今年|明年|现在|目前|读|在读|成绩|学考|中专|职高|高二|高三|想走|打算))"
)
_PERSONAL_CONSTRAINT_RE = re.compile(
    r"(?:学费(?:贵不贵|多少|太贵|高不高)|预算|只想(?:上|报|读)公办|不想(?:上|去)民办|公办还是民办|"
    r"离家近|在长沙|省内|住宿条件|管理严不严|专升本率|升本)"
)

# 维度 2：明确报考意愿（逐条评论判断，先排除明确拒绝单招）
_NEGATED_INTENT_PREFIX_RE = re.compile(
    r"(?:(?<![走报去考参])(?:不走|不报|不报考|不参加|不考)(?:高职)?单招|"
    r"(?:不想|不打算|不准备|不会|不考虑|没打算|没准备|别|不要|千万别|放弃|拒绝)(?:去|走|报|报考|参加|考)?(?:高职)?单招)"
)
_EXPLICIT_WILL_RE = re.compile(
    r"(?:(?<![不别没勿莫悔])(?:想走|打算走|准备走|决定走|要走|想报|打算报|准备报|决定报|要报|"
    r"想考|打算考|准备考|想参加|打算参加|准备参加|想通过|打算通过|准备冲|打算冲).{0,6}(?:单招|高职单招|公办单招|大专|高职|对口升学)|"
    r"(?<![不别没勿莫悔])(?:想|打算|准备|决定|我要|想要)单招|"
    r"(?:中专|中职|职高|技校)升大专|"
    r"(?:给|帮|让)(?:孩子|儿子|女儿|娃|闺女).{0,4}(?:走单招|报单招|考单招))"
)
_ACTIVE_CONSIDER_RE = re.compile(
    r"(?:考虑.{0,4}(?:单招|大专|高职)|在了解.{0,4}(?:单招|学校|院校)|想了解.{0,6}(?:单招|报名|学校|专业|院校)|"
    r"纠结.{0,6}(?:单招|高考|学校|专业)|(?:单招|高考).{0,4}(?:选哪个|怎么选|哪个好)|"
    r"(?:请问|问一下|问下|请教|咨询一下|求推荐|帮看看|帮忙看看).{0,10}(?:单招|学校|院校|公办|大专|专业|分数|录取|报名)|"
    r"(?:老师|学长|学姐).{0,8}(?:填哪个|报哪个|考哪个|选哪个|推荐|能上|稳吗|容易吗|好一点))"
)
_TOPIC_CORE_RE = re.compile(r"(?:单招|高职|大专|专科|对口升学|公办院校|职业学院|职业技术学院)")

# 维度 4：院校与专业需求
_GENERAL_COLLEGE_QUERY_RE = re.compile(
    r"(?:公办(?:学校|院校|大专|高职)?|公立(?:学校|院校|大专)?|民办(?:学校|院校|大专)?|双高院校|"
    r"哪些(?:学校|院校|大专)|什么(?:学校|院校|大专)|哪所(?:学校|院校|大专)|哪个(?:学校|院校|大专)|"
    r"(?:考|填|报|选)(?:哪个|哪所|哪家)|专业院校|"
    r"(?:学校|院校|大专)推荐|推荐.{0,5}(?:学校|院校|大专)|择校|校考)"
)
_SPECIFIC_MAJOR_RE = re.compile(
    r"(?:护理|助产|口腔医学|口腔|临床医学|临床|医学检验|医学影像|药学|中药|康复治疗|康复|中医|针灸|"
    r"机电一体化|机电|数控|模具|机械制造|机械|电气自动化|自动化|电气|电力|供用电|"
    r"铁道|轨道交通|高铁|动车|机车|城轨|"
    r"汽修|汽车检测|新能源汽车|汽车工程|汽车|"
    r"计算机|软件技术|软件工程|大数据|人工智能|网络技术|网络安全|物联网|云计算|动漫|数字媒体|平面设计|室内设计|"
    r"会计|财务|审计|电子商务|电商|跨境电商|市场营销|物流管理|现代物流|金融|工商管理|"
    r"学前教育|幼师|小学教育|师范|体育教育|空乘|航空服务|飞机维修|无人机|机器人|新能源|光伏|"
    r"土木工程|建筑工程|工程造价|消防|司法|警校|烹调|烹饪|西点|酒店管理|旅游管理|宠物医疗|畜牧兽医)"
)
_GENERAL_MAJOR_QUERY_RE = re.compile(
    r"(?:什么专业|啥专业|哪个专业|哪些专业|专业推荐|选专业|挑专业|跨专业|专业组|专业院校|好就业|就业前景|热门专业)"
)

# 维度 5：学生身份（家长由 _PARENT_IDENTITY_RE 识别）
_EXPLICIT_STUDENT_RE = re.compile(
    r"(?:中专|中职|职高|技校|技师学院|职专|职业高中|卫校|三校生|"
    r"普高|普通高中|高中生|高中在读|高二|高三|高一|应届生?|往届生?|社会考生|复读生?|"
    r"职高生|中专生|中职生|技校生|中专[一二三]年级|职高[一二三]年级|"
    r"(?<![A-Za-z])[AaBb]类(?:考生|学生|生)?|"
    r"普高学考|学考(?:成绩|分数|总分|三科)?\s*\d{2,3}|语数英\s*\d{2,3}|学考三科)"
)
_SELF_IMPLIED_STUDENT_RE = re.compile(
    r"(?:我(?:现在|目前|平时|今年|明年|成绩|基础|考了|文化|学考|想报|打算|准备|能报|可以报))"
)

# 维度 6：实际行动阶段
_ACTION_TRAINING_RE = re.compile(
    r"(?:报班|集训|培训班|辅导班|单招班|冲刺班|培训机构|找机构|培训哪家|靠谱.{0,4}(?:培训|机构)|"
    r"一对一|辅导老师|网课|去培训|想补课|测评|试听)"
)
_ACTION_REGISTRATION_RE = re.compile(
    r"(?:怎么报名|如何报名|咋报名|报名时间|什么时候报名|几月报名|报名入口|报名流程|在哪报名|哪里报名|"
    r"怎么报考|如何报考|报考时间|什么时候报考|报考流程|报考入口|信息港|高考报名|网上报名|现场确认|"
    r"志愿填报|怎么填志愿|填报志愿|准考证|体检|准备什么材料|报名材料|学籍证明|毕业证|什么时候考试|考试时间|几月考试)"
)
_ACTION_PREP_RE = re.compile(
    r"(?:开始复习|怎么复习|如何复习|怎么备考|如何备考|备考计划|复习计划|刷题|考什么科目|考试科目|考试内容|"
    r"面试考什么|职业技能测试|机试|笔试|综合素质测试|语数英怎么学)"
)
_ACTION_DIRECT_CONTACT_RE = re.compile(
    r"(?:怎么联系|方便联系|加个微信|留个微信|加您微信|加老师微信|方便私聊|麻烦私信|私信聊聊|急求指导|在线等|挺急的)"
)

# 负向规则：营销/机构、已上岸/已毕业（带疑问/否定/假设隔离）、明确拒绝单招
_V4_MARKETING_RE = re.compile(
    MARKETING_RE.pattern
    + r"|(?:本校(?:单招|招生)|我们学校(?:单招|招生)|单招集训营(?:招生|报名)|免试入学|全日制保录|名额有限速报|私信我领|评论区扣1发你)"
)
_ALREADY_STATIC_RE = re.compile(
    r"(?:(?:已经|现在)在读大专|大专在读|现在大[一二三]了?|我大[一二三]了?|"
    r"(?<!没)(?<!未)(?<!快)(?<!将)(?<!要)(?:大专|专科|高职|职院|职业学院|技术学院|大学)毕业(?!证)|"
    r"大专早毕业|早(?:就)?大专毕业|大学早毕业|毕业好几年|已经工作|"
    r"过来人(?:说一句|劝一句|告诉你|表示|经验)|学长告诉你|学姐告诉你|201\d年上岸)"
)
# 纯吃瓜/反驳/晒校/泛评价（不含分数与实质咨询提问时，不触发择校或本校加分）
_NON_INQUIRY_REBUTTAL_RE = re.compile(
    r"(?:绝对不是|绝不是|根本不是|肯定不是|不接受反驳|最佳归属|天花板|"
    r"我觉得是.{0,12}最好(?:的|了)|"
    r"没看到我(?:老婆|老公|对象|女朋友|男朋友|媳妇)|我(?:老婆|老公|媳妇)的)"
)
_ALREADY_ADMITTED_CANDIDATE_RE = re.compile(
    r"(?:已经上岸|已上岸|上岸了|去年上岸|今年已上岸|成功上岸|早就上岸|"
    r"已经被?录取了?|已(?:被)?录取了?|去年被?录取了?|今年被?录取了?|被录取了|"
    r"今年已经考上|去年已经考上|考上大专了)"
)
_ADMITTED_LEFT_GUARD = (
    "能否", "能不能", "会不会", "可以", "希望", "没有", "不会", "如果", "要是", "假如", "万一", "怎么", "如何", "多少分", "几分",
    "能", "会", "好", "难", "想", "盼", "祝", "没", "未", "不", "若",
)
_ADMITTED_RIGHT_GUARD = ("吗", "嘛", "呢", "不", "?", "？", "的话", "怎么办", "咋办", "概率", "机会", "率")

_EXPLICIT_REJECTION_RE = re.compile(
    r"(?:(?<![走报去考参])(?:不走|不报|不报考|不参加|不考)(?:高职)?单招|"
    r"(?:不想|不打算|不准备|不会|不考虑|没打算|没准备|别|不要|千万别|放弃|拒绝)(?:去|走|报|报考|参加|考)?(?:高职)?单招|"
    r"后悔.{0,4}单招|劝退|"
    r"不去大专|不想读大专|不读大专|不上大专|"
    r"(?:决定|打算|准备|直接|老老实实|只走|坚持|安心准备)(?:去|走|参加|冲|考)?(?:统招|普通)?高考(?!好|哪个|选|呢|吗|[?？])|"
    r"还是(?:去|走|参加|冲|考|安心准备)(?:统招|普通)?高考(?!好|哪个|选|呢|吗|[?？])|"
    r"决定复读(?:高考)?)"
)

# 年份与年级识别（明确届别 > 有真实发布时间的相对时间/年级）
_EXPLICIT_4DIGIT_YEAR_RE = re.compile(
    r"(?<!\d)(20[2-3]\d)\s*(?:届|年\s*(?:单招|大专|高职|升学|报考|毕业|高考|参加|考)?|单招|大专|高职|升学|报考|毕业)"
)
_EXPLICIT_2DIGIT_YEAR_RE = re.compile(
    r"(?<!\d)(2[0-9]|3[0-5])\s*(?:届|年\s*(?:单招|大专|高职|升学|报考|毕业))"
)
_RELATIVE_NEXT_RE = re.compile(r"明年.{0,6}(?:单招|大专|高职|升学|毕业|报考|参加|考|想走|打算|准备)")
_RELATIVE_THIS_RE = re.compile(r"今年.{0,6}(?:单招|大专|高职|升学|毕业|报考|参加|考)")
_RELATIVE_AFTER_NEXT_RE = re.compile(r"后年.{0,6}(?:单招|大专|高职|升学|毕业|报考|参加|考)")
_GRADE_3_RE = re.compile(r"(?:(?:现在|目前|今年).{0,3})?(?:高三(?:学生|生|在读)?|中专三年级|职高三年级|技校三年级)")
_GRADE_2_RE = re.compile(r"(?:(?:现在|目前|今年).{0,3})?(?:高二(?:学生|生|在读|上学期|下学期)?|中专二年级|职高二年级|技校二年级|准高三)")
_GRADE_1_RE = re.compile(r"(?:(?:现在|目前|今年).{0,3})?(?:高一(?:学生|生|在读)?|中专一年级|职高一年级|技校一年级)")


def default_v4_config() -> Dict[str, Any]:
    return {
        "weights": dict(DEFAULT_V4_WEIGHTS),
        "thresholds": dict(DEFAULT_V4_THRESHOLDS),
    }


def school_v4_config() -> Dict[str, Any]:
    return {
        "weights": dict(DEFAULT_V4_WEIGHTS),
        "thresholds": dict(DEFAULT_V4_THRESHOLDS),
        "school_mode": True,
    }


def _require_strict_int(value: Any, field_label: str) -> int:
    """严格整数校验：禁止 bool、float 及小数字符串静默截断。"""
    if isinstance(value, bool):
        raise ValueError(f"{field_label} 必须是整数，不支持布尔值")
    if isinstance(value, float):
        raise ValueError(f"{field_label} 必须是整数，不允许小数（收到 {value}）")
    if isinstance(value, int):
        return value
    if isinstance(value, str):
        stripped = value.strip()
        if _STRICT_INT_STR_RE.fullmatch(stripped):
            return int(stripped)
        raise ValueError(f"{field_label} 必须是整数，不允许小数或非法字符（收到 {value!r}）")
    raise ValueError(f"{field_label} 必须是整数")


def validate_v4_config(config: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    """校验并规整 100 分制权重与 S/A/B/C 阈值配置（严格整数校验，禁止小数静默截断）。"""
    if config is None:
        return default_v4_config()
    if not isinstance(config, dict):
        raise ValueError("评分配置必须是对象")

    raw_weights = config.get("weights") if isinstance(config.get("weights"), dict) else {}
    weights: Dict[str, int] = {}
    for key in DIMENSION_ORDER:
        label = f"权重「{DIMENSION_META[key]['label']}」"
        val = raw_weights.get(key, DEFAULT_V4_WEIGHTS[key])
        iv = _require_strict_int(val, label)
        if iv < 0 or iv > 100:
            raise ValueError(f"{label} 必须在 0–100 之间")
        weights[key] = iv

    total_weight = sum(weights.values())
    if total_weight != 100:
        raise ValueError(f"七项权重之和必须等于 100 分（当前为 {total_weight} 分）")

    raw_thresholds = config.get("thresholds") if isinstance(config.get("thresholds"), dict) else {}
    thresholds: Dict[str, int] = {}
    th_labels = {"grade_s": "S 类阈值", "grade_a": "A 类阈值", "grade_b": "B 类阈值"}
    for key in ("grade_s", "grade_a", "grade_b"):
        val = raw_thresholds.get(key, DEFAULT_V4_THRESHOLDS[key])
        iv = _require_strict_int(val, th_labels[key])
        if iv < 1 or iv > 100:
            raise ValueError(f"{th_labels[key]} 必须在 1–100 之间")
        thresholds[key] = iv

    if not (100 >= thresholds["grade_s"] > thresholds["grade_a"] > thresholds["grade_b"] >= 1):
        raise ValueError("等级阈值必须满足 100 >= S > A > B >= 1")

    result: Dict[str, Any] = {"weights": weights, "thresholds": thresholds}
    if bool(config.get("school_mode")):
        result["school_mode"] = True
    return result


def _normalize_for_dedup(text: str) -> str:
    without_emoji = _EMOJI_RE.sub("", str(text or ""))
    return _PUNCT_WS_RE.sub("", without_emoji).lower()


def _parse_publish_dt(value: Any) -> Optional[datetime]:
    raw = str(value or "").strip()
    if not raw:
        return None
    try:
        return datetime.fromisoformat(raw.replace("Z", "+00:00"))
    except ValueError:
        m = re.match(r"^(\d{4})-(\d{1,2})-(\d{1,2})", raw)
        if m:
            try:
                return datetime(int(m.group(1)), int(m.group(2)), int(m.group(3)))
            except ValueError:
                return None
    return None


def _is_already_enrolled_comment(compact: str) -> bool:
    """判断单条评论是否明确表达已录取/已上岸/已毕业，严格排除疑问、否定与假设语境。"""
    if not compact:
        return False
    if _ALREADY_STATIC_RE.search(compact):
        return True
    for match in _ALREADY_ADMITTED_CANDIDATE_RE.finditer(compact):
        start, end = match.span()
        left = compact[max(0, start - 6):start]
        right = compact[end:min(len(compact), end + 5)]
        if any(g in left for g in _ADMITTED_LEFT_GUARD):
            continue
        if any(g in right for g in _ADMITTED_RIGHT_GUARD):
            continue
        return True
    return False


def is_interaction_command(text: str) -> bool:
    """判断单条评论是否为纯数字、纯水评或互动口令（不含个性化升学问题）。"""
    raw = str(text or "").strip()
    if not raw:
        return True
    if is_noise_comment(raw):
        return True
    norm = _normalize_for_dedup(raw)
    if not norm:
        return True
    if _PURE_DIGITS_RE.match(norm):
        return True
    if _INTERACTION_COMMAND_RE.match(norm):
        return True
    return False


def _has_score_in_comment(compact: str) -> bool:
    if not compact:
        return False
    if _SCORE_MENTION_RE.search(compact) or A_CLASS_SCORE_RE.search(compact):
        return True
    if _BARE_HUNAN_SCORE_RE.search(compact) and (
        bool(extract_mentioned_colleges(compact)) or bool(_SPECIFIC_MAJOR_RE.search(compact))
    ):
        return True
    return False


def _is_non_inquiry_chatter(compact: str) -> bool:
    """判断单条评论是否为纯反驳/晒校/吃瓜评论（无分数、无实质报考咨询）。"""
    if not compact or not _NON_INQUIRY_REBUTTAL_RE.search(compact):
        return False
    if _has_score_in_comment(compact):
        return False
    if (
        _EXPLICIT_WILL_RE.search(compact)
        or _ADMISSION_CHANCE_RE.search(compact)
        or _ELIGIBILITY_RE.search(compact)
        or _ACTION_TRAINING_RE.search(compact)
        or _ACTION_REGISTRATION_RE.search(compact)
    ):
        return False
    return True


def _has_substantive_personalized_need_in_comment(compact: str) -> bool:
    """判断单条评论是否包含实质性个性化升学问题（不含孤立“可以吗”礼貌用语、不含单纯家长自报身份）。"""
    if not compact or _is_non_inquiry_chatter(compact):
        return False
    has_score = _has_score_in_comment(compact)
    has_score_ask = bool(_SCORE_COLLEGE_ASK_RE.search(compact))
    has_chance = bool(_ADMISSION_CHANCE_RE.search(compact))
    has_elig = bool(_ELIGIBILITY_RE.search(compact))
    has_major = bool(_MAJOR_RECOMMEND_RE.search(compact))
    has_constraint = bool(_PERSONAL_CONSTRAINT_RE.search(compact))
    colleges = extract_mentioned_colleges(compact)

    if has_score_ask or has_chance or has_elig or has_major or has_constraint:
        return True
    if has_score and (colleges or _TOPIC_CORE_RE.search(compact)):
        return True
    if _ACTION_TRAINING_RE.search(compact) or _ACTION_REGISTRATION_RE.search(compact):
        return True
    return False


def is_pure_material_claim(text: str) -> bool:
    """判断是否单纯领取资料/考纲/规划表/真题，没有任何实质性个性化升学问题。"""
    raw = str(text or "").strip()
    if not raw:
        return False
    compact = re.sub(r"\s+", "", raw)
    if not _MATERIAL_CLAIM_RE.search(compact):
        return False
    if _has_substantive_personalized_need_in_comment(compact):
        return False
    return True


def _detect_personal_year_from_evidences(
    ev_items: List[Tuple[str, Any]], target_year: int
) -> Tuple[str, float, str, List[str]]:
    """逐条评论识别个人届别：
    1. 明确届别（如 2027届 / 2028届）绝对优先于年级（高二）与相对时间（明年）；
    2. 无明确届别时，仅在存在真实 comment_published_at 时才依据相对时间或年级推算届别；
    3. 缺少真实发布时间时，不凭“明年/目前高二”强行确定届别（返回 0 分并说明原因）。
    """
    notes: List[str] = []
    explicit_years: List[int] = []
    has_relative_or_grade = False

    for compact, _pub in ev_items:
        for m in _EXPLICIT_4DIGIT_YEAR_RE.finditer(compact):
            y = int(m.group(1))
            if 2018 <= y <= 2035 and y not in explicit_years:
                explicit_years.append(y)
        for m in _EXPLICIT_2DIGIT_YEAR_RE.finditer(compact):
            y = 2000 + int(m.group(1))
            if 2018 <= y <= 2035 and y not in explicit_years:
                explicit_years.append(y)
        if (
            _RELATIVE_NEXT_RE.search(compact)
            or _RELATIVE_THIS_RE.search(compact)
            or _RELATIVE_AFTER_NEXT_RE.search(compact)
            or _GRADE_3_RE.search(compact)
            or _GRADE_2_RE.search(compact)
            or _GRADE_1_RE.search(compact)
        ):
            has_relative_or_grade = True

    # 优先级 1：评论明确提及届别（绝对优先于年级和相对时间）
    if explicit_years:
        if target_year in explicit_years:
            return f"{target_year}届", 1.0, f"评论明确提及目标届别（{target_year}届）", notes
        future_years = sorted(y for y in explicit_years if y > target_year)
        chosen = future_years[0] if future_years else max(explicit_years)
        if has_relative_or_grade:
            notes.append(f"评论已明确 {chosen}届，优先于年级/相对时间推断，不计 {target_year} 目标届别分")
        else:
            notes.append(f"评论明确为 {chosen}届（非目标 {target_year}届），不计目标届别分")
        return f"{chosen}届", 0.0, "", notes

    # 优先级 2：仅当存在真实发布时间（comment_published_at）时，才允许相对时间或年级推算
    inferred_years: List[Tuple[int, str]] = []
    missing_pub_relative = False
    for compact, pub in ev_items:
        inferred: Optional[int] = None
        basis = ""
        has_rel = False
        dt = _parse_publish_dt(pub)

        if _RELATIVE_NEXT_RE.search(compact):
            has_rel = True
            if dt is not None:
                inferred = dt.year + 1
                basis = f"结合发布时间（{dt.year}年）由“明年”推算为 {inferred} 届"
        elif _RELATIVE_THIS_RE.search(compact):
            has_rel = True
            if dt is not None:
                inferred = dt.year
                basis = f"结合发布时间（{dt.year}年）由“今年”推算为 {inferred} 届"
        elif _RELATIVE_AFTER_NEXT_RE.search(compact):
            has_rel = True
            if dt is not None:
                inferred = dt.year + 2
                basis = f"结合发布时间（{dt.year}年）由“后年”推算为 {inferred} 届"
        elif _GRADE_3_RE.search(compact):
            has_rel = True
            if dt is not None:
                inferred = dt.year + 1 if dt.month >= 9 else dt.year
                basis = f"结合发布时间（{dt.year}-{dt.month:02d}）由高三/三年级推算为 {inferred} 届"
        elif _GRADE_2_RE.search(compact):
            has_rel = True
            if dt is not None:
                inferred = dt.year + 2 if dt.month >= 9 else dt.year + 1
                basis = f"结合发布时间（{dt.year}-{dt.month:02d}）由高二/二年级推算为 {inferred} 届"
        elif _GRADE_1_RE.search(compact):
            has_rel = True
            if dt is not None:
                inferred = dt.year + 3 if dt.month >= 9 else dt.year + 2
                basis = f"结合发布时间（{dt.year}-{dt.month:02d}）由高一/一年级推算为 {inferred} 届"

        if inferred is not None:
            inferred_years.append((inferred, basis))
        elif has_rel and dt is None:
            missing_pub_relative = True

    if inferred_years:
        for y, basis in inferred_years:
            if y == target_year:
                return f"{target_year}届", 1.0, basis, notes
        y0, _b0 = inferred_years[0]
        notes.append(f"结合发布时间推算为 {y0}届（非目标 {target_year}届），不计目标届别分")
        return f"{y0}届", 0.0, "", notes

    if missing_pub_relative:
        notes.append("评论含相对时间/年级但缺少真实发布时间，不强行确定届别（0分）")
        return "待确认", 0.0, "", notes

    return "未提及", 0.0, "", notes


def _video_title_has_year(evidences: List[Dict[str, Any]], target_year: int) -> bool:
    year_short = str(target_year)[-2:]
    titles = re.sub(r"\s+", "", "\n".join(str(item.get("video_title") or "") for item in evidences))
    if not titles:
        return False
    return bool(re.search(rf"(?:{target_year}|(?<!\d){year_short}\s*(?:届|年))", titles))


def _is_valid_inquiry_evidence(text: str) -> bool:
    raw = str(text or "").strip()
    if not raw or is_interaction_command(raw) or is_pure_material_claim(raw):
        return False
    compact = re.sub(r"\s+", "", raw)
    if _V4_MARKETING_RE.search(compact) or _is_already_enrolled_comment(compact) or _EXPLICIT_REJECTION_RE.search(compact):
        return False
    if _has_substantive_personalized_need_in_comment(compact):
        return True
    if _EXPLICIT_WILL_RE.search(compact) and not _NEGATED_INTENT_PREFIX_RE.search(compact):
        return True
    if _ACTIVE_CONSIDER_RE.search(compact):
        return True
    if _ACTION_TRAINING_RE.search(compact) or _ACTION_REGISTRATION_RE.search(compact) or _ACTION_PREP_RE.search(compact):
        return True
    if contacts_count(extract_contacts(raw)) > 0 and len(compact) >= 6:
        return True
    return False


def score_lead_v4(
    evidences: List[Dict[str, Any]],
    settings: Dict[str, Any],
    v4_config: Optional[Dict[str, Any]] = None,
    is_creator: Optional[bool] = None,
    version_code: str = DEFAULT_V4_VERSION_CODE,
) -> Dict[str, Any]:
    """独立的 100 分制意向评分引擎（P1-08）。

    核心原则：
    - 7 维加权总分 100 分（25/20/15/15/10/10/5 可配置），S/A/B/C 四级（75/50/25 可配置）；
    - 严格逐条评论评估：禁止将不同评论直接拼接形成原本不存在的意向；
    - 严禁重复语义加分：同语义槽在整条线索只触发一次，每维最高不超过配置权重；
    - 问号有无不影响同等语义分值；
    - 地域仅独立提取用于筛选，不参与任何意向加分；
    - 明确届别优先于年级与相对时间；无真实发布时间不凭相对时间强行确定届别；视频标题年份绝不直接认定为个人届别；
    - 纯数字、互动口令、单纯领取资料（含“可以吗”礼貌用语）硬上限拦截，不得进入 S/A 类；
    - 营销机构、创作者号、已上岸/已毕业（排除疑问/否定/假设）、明确拒绝单招执行负向扣分与上限保护。
    """
    cfg = validate_v4_config(v4_config)
    weights = cfg["weights"]
    thresholds = cfg["thresholds"]

    target_year = int(settings.get("target_year", 2027))
    target_province = str(settings.get("province", "湖南"))

    # 逐条评论清洗与保边界（绝不把多条评论拼接成一个无边界字符串）
    ev_pairs: List[Tuple[str, str, Any]] = []
    for item in evidences:
        raw_t = str(item.get("text") or "").strip()
        if raw_t:
            ev_pairs.append((raw_t, re.sub(r"\s+", "", raw_t), item.get("comment_published_at")))
    texts = [p[0] for p in ev_pairs]
    compact_comments = [p[1] for p in ev_pairs]

    mentioned_colleges: List[str] = []
    for c in compact_comments:
        for col in extract_mentioned_colleges(c):
            if col not in mentioned_colleges:
                mentioned_colleges.append(col)

    # 地域仅独立提取，不参与意向加分
    author_regions = [
        normalize_ip_location(str(item.get("author_region") or ""))
        for item in evidences
        if normalize_ip_location(str(item.get("author_region") or ""))
    ]
    ip_location = author_regions[-1] if author_regions else ""
    mentioned_region = ""
    for c in compact_comments:
        r = detect_mentioned_region(c, target_province)
        if r:
            mentioned_region = r
            break
    college_region = detect_college_region(mentioned_colleges, target_province)

    contacts = merge_contacts([extract_contacts(t) for t in texts])
    has_contact = contacts_count(contacts) > 0

    if is_creator is None:
        effective_creator = bool(looks_like_creator(evidences[0].get("nickname", "") if evidences else ""))
    else:
        effective_creator = bool(is_creator)

    # 逐条判断负向与低质模式
    is_marketing = any(bool(_V4_MARKETING_RE.search(c)) for c in compact_comments)
    is_already_enrolled = any(_is_already_enrolled_comment(c) for c in compact_comments)
    is_explicit_rejection = any(bool(_EXPLICIT_REJECTION_RE.search(c)) for c in compact_comments)

    all_pure_digits_or_noise = bool(texts) and all(
        is_noise_comment(t) or bool(_PURE_DIGITS_RE.match(_normalize_for_dedup(t))) for t in texts
    )
    all_interaction_commands = bool(texts) and not has_contact and all(is_interaction_command(t) for t in texts)
    all_pure_material_claim = (
        bool(texts)
        and not has_contact
        and any(is_pure_material_claim(t) for t in texts)
        and all(is_pure_material_claim(t) or is_interaction_command(t) for t in texts)
    )

    # 仅在非水评/非口令/非纯领资料/非纯吃瓜反驳的评论集合中识别实质需求（保护正常评论，过滤纯领资料与吃瓜反驳）
    non_material_comments = [
        c for raw_t, c, _pub in ev_pairs
        if not is_interaction_command(raw_t)
        and not is_pure_material_claim(raw_t)
        and not _is_non_inquiry_chatter(c)
    ]

    signals: List[Dict[str, Any]] = []
    matched_intents: List[str] = []
    ignored_signals: List[str] = []

    if ip_location or mentioned_region or college_region:
        ignored_signals.append("地域字段仅用于独立筛选，不参与意向评分加分")

    # ---- 维度 1：个性化升学需求 (默认 25 分；严禁问号有无影响得分) ----
    need_hits: List[Tuple[str, float]] = []
    has_score_mention = any(_has_score_in_comment(c) for c in non_material_comments)
    has_score_college_ask = any(bool(_SCORE_COLLEGE_ASK_RE.search(c)) for c in non_material_comments)
    has_admission_chance = any(bool(_ADMISSION_CHANCE_RE.search(c)) for c in non_material_comments)
    has_eligibility = any(bool(_ELIGIBILITY_RE.search(c)) for c in non_material_comments)
    has_major_rec = any(bool(_MAJOR_RECOMMEND_RE.search(c)) for c in non_material_comments)
    has_personal_constraint = any(bool(_PERSONAL_CONSTRAINT_RE.search(c)) for c in non_material_comments)
    is_parent = any(bool(_PARENT_IDENTITY_RE.search(c)) for c in compact_comments)

    if has_score_college_ask or (has_score_mention and (mentioned_colleges or has_admission_chance or has_eligibility or has_major_rec)):
        need_hits.append(("分数择校", 0.65))
    if has_admission_chance:
        need_hits.append(("录取机会评估", 0.50))
    if has_eligibility:
        need_hits.append(("报考资格核验", 0.55))
    if has_major_rec:
        need_hits.append(("专业推荐/就业咨询", 0.45))
    if has_personal_constraint:
        need_hits.append(("个性化择校条件", 0.40))

    # 家长咨询升学方案：必须同时伴随实质性升学问题/报考意愿/实操行动，单纯替孩子领资料不触发
    has_parent_substantive_context = bool(
        need_hits
        or any(_EXPLICIT_WILL_RE.search(c) and not _NEGATED_INTENT_PREFIX_RE.search(c) for c in non_material_comments)
        or any(_ACTION_TRAINING_RE.search(c) or _ACTION_REGISTRATION_RE.search(c) for c in non_material_comments)
    )
    if is_parent and has_parent_substantive_context:
        need_hits.append(("家长咨询升学方案", 0.45))

    if all_pure_digits_or_noise or all_interaction_commands or all_pure_material_claim:
        need_hits = []

    need_ratio = min(1.0, sum(share for _, share in need_hits))
    need_points = round(weights["personalized_need"] * need_ratio)
    for label, _ in need_hits:
        matched_intents.append(label)

    # ---- 维度 2：明确报考意愿 (默认 20 分；逐条匹配，绝不跨评论拼接) ----
    intent_hits: List[str] = []
    intent_ratio = 0.0
    if not is_explicit_rejection and not is_already_enrolled and not all_pure_digits_or_noise and not all_interaction_commands:
        if any(_EXPLICIT_WILL_RE.search(c) and not _NEGATED_INTENT_PREFIX_RE.search(c) for c in non_material_comments):
            intent_ratio = 1.0
            intent_hits.append("明确打算走单招/升学")
        elif any(_ACTIVE_CONSIDER_RE.search(c) for c in non_material_comments):
            intent_ratio = 0.65
            intent_hits.append("积极咨询与规划单招")
        elif need_hits and (
            any(_TOPIC_CORE_RE.search(c) for c in non_material_comments)
            or has_score_mention
            or bool(mentioned_colleges)
        ):
            intent_ratio = 0.45
            intent_hits.append("围绕单招升学实质发问")
    intent_points = round(weights["clear_intent"] * intent_ratio)

    # ---- 维度 3：目标届别 (默认 15 分；明确届别优先；相对时间需真实发布时间；禁视频标题) ----
    year_tag, year_ratio, year_detail, year_notes = _detect_personal_year_from_evidences(
        [(c, pub) for _raw, c, pub in ev_pairs],
        target_year,
    )
    ignored_signals.extend(year_notes)
    if all_pure_digits_or_noise or all_interaction_commands or is_already_enrolled or is_explicit_rejection:
        year_ratio = 0.0
        year_detail = ""
    year_points = round(weights["target_year"] * year_ratio)
    year_hits = [year_detail] if year_points > 0 and year_detail else []
    if year_points == 0 and year_tag == "未提及" and _video_title_has_year(evidences, target_year):
        ignored_signals.append(f"视频标题含 {target_year} 年份，按规则不直接认定为个人届别（0分）")

    # ---- 维度 4：院校与专业需求 (默认 15 分；逐条匹配) ----
    cm_hits: List[str] = []
    college_share = 0.0
    major_share = 0.0
    if non_material_comments and not all_pure_digits_or_noise and not all_interaction_commands and not all_pure_material_claim:
        active_colleges: List[str] = []
        for c in non_material_comments:
            for col in extract_mentioned_colleges(c):
                if col not in active_colleges:
                    active_colleges.append(col)
        if active_colleges:
            college_share = 0.65
            cm_hits.append(f"具体意向院校（{active_colleges[0][:10]}）")
        elif any(_GENERAL_COLLEGE_QUERY_RE.search(c) for c in non_material_comments):
            college_share = 0.45
            cm_hits.append("公办/民办院校选择需求")
        matched_major = ""
        for c in non_material_comments:
            mm = _SPECIFIC_MAJOR_RE.search(c)
            if mm:
                matched_major = mm.group(0)
                break
        if matched_major:
            major_share = 0.55
            cm_hits.append(f"具体意向专业（{matched_major}）")
        elif any(_GENERAL_MAJOR_QUERY_RE.search(c) for c in non_material_comments):
            major_share = 0.35
            cm_hits.append("专业方向与就业咨询")
    cm_ratio = min(1.0, college_share + major_share)
    cm_points = round(weights["college_major"] * cm_ratio)

    # ---- 维度 5：学生或家长身份 (默认 10 分；互斥单次计分，逐条匹配) ----
    identity_hits: List[str] = []
    identity_ratio = 0.0
    persona_v4 = "未识别"
    if not effective_creator and not is_marketing and not all_pure_digits_or_noise and not all_interaction_commands:
        if is_parent:
            identity_ratio = 1.0
            persona_v4 = "家长"
            identity_hits.append("家长替孩子咨询")
        elif any(_EXPLICIT_STUDENT_RE.search(c) or B_CLASS_RE.search(c) for c in compact_comments):
            identity_ratio = 1.0
            if any(re.search(r"(?:往届|社会考生|复读)", c) for c in compact_comments):
                persona_v4 = "中职往届/社会考生"
                identity_hits.append("往届/社会考生身份")
            elif any(re.search(r"(?:中专|中职|职高|技校|技师学院|职专|卫校|三校生|[Bb]类)", c) for c in compact_comments):
                persona_v4 = "中职在校/应届"
                identity_hits.append("中职/职高学生身份")
            else:
                persona_v4 = "普高生"
                identity_hits.append("普高学生身份")
        elif (
            any(_SELF_IMPLIED_STUDENT_RE.search(c) for c in non_material_comments) or has_score_mention
        ) and (need_hits or intent_hits):
            identity_ratio = 0.50
            persona_v4 = "疑似考生本人"
            identity_hits.append("报分/第一人称升学咨询")
    identity_points = round(weights["identity"] * identity_ratio)

    # ---- 维度 6：实际行动阶段 (默认 10 分；逐条匹配) ----
    action_hits: List[Tuple[str, float]] = []
    if not all_pure_digits_or_noise and not all_interaction_commands and not all_pure_material_claim and not is_explicit_rejection:
        if any(_ACTION_TRAINING_RE.search(c) for c in non_material_comments):
            action_hits.append(("报班/集训/辅导评估", 0.80))
        if any(_ACTION_REGISTRATION_RE.search(c) for c in non_material_comments):
            action_hits.append(("报名/志愿/材料实操阶段", 0.70))
        if any(_ACTION_PREP_RE.search(c) for c in non_material_comments):
            action_hits.append(("备考复习/科目准备", 0.50))
        if has_contact:
            action_hits.append(("主动留有联系方式", 0.65))
        elif any(_ACTION_DIRECT_CONTACT_RE.search(c) for c in non_material_comments) and (need_hits or intent_hits):
            action_hits.append(("主动寻求进一步沟通", 0.40))
    action_ratio = min(1.0, sum(share for _, share in action_hits))
    action_points = round(weights["action_stage"] * action_ratio)

    # ---- 维度 7：多次有效咨询 (默认 5 分；去重后有效咨询 >= 2 条) ----
    valid_unique_norm: List[str] = []
    for text_item in texts:
        if not _is_valid_inquiry_evidence(text_item):
            continue
        norm = _normalize_for_dedup(text_item)
        if norm and norm not in valid_unique_norm:
            valid_unique_norm.append(norm)
    multi_valid_count = len(valid_unique_norm)
    multi_ratio = 1.0 if multi_valid_count >= 2 else 0.0
    multi_points = round(weights["multi_valid_inquiry"] * multi_ratio)
    multi_hits = [f"去重后 {multi_valid_count} 条实质有效咨询"] if multi_points > 0 else []

    # 汇总 7 维明细
    dimensions: List[Dict[str, Any]] = [
        {
            "key": "personalized_need",
            "label": DIMENSION_META["personalized_need"]["label"],
            "weight": weights["personalized_need"],
            "points": need_points,
            "matched": [label for label, _ in need_hits],
        },
        {
            "key": "clear_intent",
            "label": DIMENSION_META["clear_intent"]["label"],
            "weight": weights["clear_intent"],
            "points": intent_points,
            "matched": intent_hits,
        },
        {
            "key": "target_year",
            "label": DIMENSION_META["target_year"]["label"],
            "weight": weights["target_year"],
            "points": year_points,
            "matched": year_hits,
        },
        {
            "key": "college_major",
            "label": DIMENSION_META["college_major"]["label"],
            "weight": weights["college_major"],
            "points": cm_points,
            "matched": cm_hits,
        },
        {
            "key": "identity",
            "label": DIMENSION_META["identity"]["label"],
            "weight": weights["identity"],
            "points": identity_points,
            "matched": identity_hits,
        },
        {
            "key": "action_stage",
            "label": DIMENSION_META["action_stage"]["label"],
            "weight": weights["action_stage"],
            "points": action_points,
            "matched": [label for label, _ in action_hits],
        },
        {
            "key": "multi_valid_inquiry",
            "label": DIMENSION_META["multi_valid_inquiry"]["label"],
            "weight": weights["multi_valid_inquiry"],
            "points": multi_points,
            "matched": multi_hits,
        },
    ]

    for dim in dimensions:
        if dim["points"] > 0:
            signals.append({
                "label": f"{dim['label']}：{'、'.join(dim['matched'][:2])}",
                "dimension": dim["key"],
                "points": dim["points"],
                "kind": "positive",
            })

    # ---- 负向规则与硬上限拦截 ----
    penalties: List[Dict[str, Any]] = []
    caps: List[Dict[str, Any]] = []

    if is_marketing:
        penalties.append({"code": "marketing_org", "label": "疑似营销/招生推广话术", "points": -45})
        caps.append({
            "code": "marketing_org",
            "label": "营销机构封顶 C 类",
            "max_grade": "C",
            "max_score": max(0, thresholds["grade_b"] - 1),
            "reason": "命中营销/招生广告话术，限制在 C 类以下",
        })
    if effective_creator:
        penalties.append({"code": "creator_account", "label": "创作者/机构号", "points": -30})
        caps.append({
            "code": "creator_account",
            "label": "机构号封顶 C 类",
            "max_grade": "C",
            "max_score": max(0, thresholds["grade_b"] - 1),
            "reason": "账号识别为创作者/机构号，限制在 C 类以下",
        })
    if is_already_enrolled:
        penalties.append({"code": "already_enrolled", "label": "已上岸/已毕业/在读过来人", "points": -40})
        caps.append({
            "code": "already_enrolled",
            "label": "已上岸封顶 C 类",
            "max_grade": "C",
            "max_score": max(0, thresholds["grade_b"] - 1),
            "reason": "已录取/在读或毕业过来人，不属于待转化单招意向生",
        })
    if is_explicit_rejection:
        penalties.append({"code": "explicit_rejection", "label": "明确拒绝/放弃单招", "points": -40})
        caps.append({
            "code": "explicit_rejection",
            "label": "明确拒绝单招封顶 C 类",
            "max_grade": "C",
            "max_score": max(0, thresholds["grade_b"] - 1),
            "reason": "明确表示不走单招或改走统招高考，限制在 C 类以下",
        })

    if all_pure_digits_or_noise:
        caps.append({
            "code": "pure_digits_or_noise",
            "label": "纯数字/纯水评拦截",
            "max_grade": "C",
            "max_score": max(0, thresholds["grade_b"] - 1),
            "reason": "仅为纯数字、表情或无实质内容水评，禁止进入 S/A/B 类",
        })
    elif all_interaction_commands:
        caps.append({
            "code": "interaction_command",
            "label": "互动口令拦截",
            "max_grade": "C",
            "max_score": max(0, thresholds["grade_b"] - 1),
            "reason": "仅为“蹲/滴滴/私我/求资料”等互动口令，禁止进入 S/A 类",
        })
    elif all_pure_material_claim:
        caps.append({
            "code": "pure_material_claim",
            "label": "单纯领取资料拦截",
            "max_grade": "B",
            "max_score": max(0, thresholds["grade_a"] - 1),
            "reason": "仅表达领取资料/考纲/规划表且无实质性个性化升学问题，最高仅可评为 B 类（禁止进入 S/A 类）",
        })

    # ---- 本校招生适配修正（仅在 school_mode=True 时生效，如 v4.0-school 株洲科技职业学院招生版） ----
    school_mode = bool(cfg.get("school_mode"))
    school_bonus = 0
    school_adjustment: Optional[Dict[str, Any]] = None
    if school_mode:
        school_profile = parse_school_profile(settings)
        school_name = school_profile["name"]
        fit_res = evaluate_school_fit(
            evidences,
            settings,
            mentioned_colleges=mentioned_colleges,
            is_noise=all_pure_digits_or_noise or all_interaction_commands,
            is_creator=effective_creator or is_marketing,
        )
        fit_key = str(fit_res.get("school_fit") or "general")
        fit_reasons = list(fit_res.get("school_fit_reasons") or [])
        fit_majors = list(fit_res.get("matched_majors") or [])
        fit_rejects_private = bool(fit_res.get("rejects_private"))
        has_substantive_inquiry = bool(need_points > 0 or intent_points > 0 or action_points > 0 or has_contact)
        eligible_for_bonus = (
            not is_marketing
            and not effective_creator
            and not is_already_enrolled
            and not is_explicit_rejection
            and not all_pure_digits_or_noise
            and not all_interaction_commands
            and not all_pure_material_claim
            and bool(non_material_comments)
        )
        adj_reasons: List[str] = []
        if fit_key == "direct" and eligible_for_bonus and not fit_rejects_private:
            school_bonus = 25
            adj_reasons = fit_reasons[:2] or [f"直询{school_name}"]
            signals.append({
                "label": f"本校直询加成（{school_name}）",
                "dimension": "school_fit",
                "points": school_bonus,
                "kind": "positive",
            })
        elif fit_key == "high" and eligible_for_bonus and has_substantive_inquiry and not fit_rejects_private:
            pts = 0
            if len(fit_majors) >= 2:
                pts += 15
            elif len(fit_majors) == 1:
                pts += 12
            if any("民办" in r or "保底" in r or "低分" in r for r in fit_reasons):
                pts += 12
            if any("本地" in r or "核心招生圈" in r for r in fit_reasons):
                pts += 6
            school_bonus = min(24, max(10, pts))
            adj_reasons = fit_reasons[:2]
            signals.append({
                "label": f"本校高匹配：{'、'.join(adj_reasons) if adj_reasons else school_name}",
                "dimension": "school_fit",
                "points": school_bonus,
                "kind": "positive",
            })
        elif fit_key == "overflow" and eligible_for_bonus and has_substantive_inquiry and not fit_rejects_private:
            school_bonus = 12 if has_score_mention else 8
            adj_reasons = fit_reasons[:2]
            signals.append({
                "label": f"同城竞品溢出：{'、'.join(adj_reasons) if adj_reasons else '公办求稳可保底'}",
                "dimension": "school_fit",
                "points": school_bonus,
                "kind": "positive",
            })
        elif fit_key == "mismatch":
            adj_reasons = fit_reasons[:2]
            if fit_rejects_private:
                penalties.append({
                    "code": "school_reject_private",
                    "label": f"明确排斥民办（不利于{school_name}转化）",
                    "points": -35,
                })
                caps.append({
                    "code": "school_reject_private",
                    "label": "排斥民办封顶 C 类",
                    "max_grade": "C",
                    "max_score": max(0, thresholds["grade_b"] - 1),
                    "reason": f"考生明确排斥民办或仅考虑公办，不适合作为{school_name}高意向优先跟进，封顶 C 类",
                })
            else:
                penalties.append({
                    "code": "school_excluded_major",
                    "label": f"仅问{school_name}未设专业（慎跟）",
                    "points": -20,
                })
                caps.append({
                    "code": "school_excluded_major",
                    "label": "非本校开设专业封顶 B 类",
                    "max_grade": "B",
                    "max_score": max(0, thresholds["grade_a"] - 1),
                    "reason": f"考生意向专业不在{school_name}开设范围内，最高仅评 B 类",
                })
        school_adjustment = {
            "enabled": True,
            "school_name": school_name,
            "school_fit": fit_key,
            "school_fit_label": fit_res.get("school_fit_label") or "",
            "bonus": school_bonus,
            "matched_majors": fit_majors,
            "rejects_private": fit_rejects_private,
            "reasons": adj_reasons,
        }

    for pen in penalties:
        signals.append({
            "label": pen["label"],
            "code": pen["code"],
            "points": pen["points"],
            "kind": "negative",
        })

    raw_positive = sum(int(d["points"]) for d in dimensions) + school_bonus
    total_penalty = sum(int(p["points"]) for p in penalties)
    score_before_cap = max(0, min(100, raw_positive + total_penalty))
    final_score = score_before_cap
    if caps:
        cap_limit = min(int(c["max_score"]) for c in caps)
        final_score = min(final_score, cap_limit)
    final_score = max(0, min(100, final_score))

    if final_score >= thresholds["grade_s"]:
        grade = "S"
    elif final_score >= thresholds["grade_a"]:
        grade = "A"
    elif final_score >= thresholds["grade_b"]:
        grade = "B"
    else:
        grade = "C"

    pos_parts = [f"{d['label']}+{d['points']}" for d in dimensions if d["points"] > 0]
    if school_bonus > 0 and school_adjustment:
        pos_parts.append(f"{school_adjustment['school_fit_label']}+{school_bonus}")
    neg_parts = [f"{p['label']}{p['points']}" for p in penalties]
    cap_parts = [c["label"] for c in caps]
    explain_chunks: List[str] = [f"新引擎 {final_score} 分（{grade} 类）"]
    if pos_parts:
        explain_chunks.append("正向：" + "、".join(pos_parts))
    else:
        explain_chunks.append("正向：未命中实质意向维度")
    if neg_parts:
        explain_chunks.append("负向：" + "、".join(neg_parts))
    if cap_parts:
        explain_chunks.append("拦截：" + "、".join(cap_parts))
    explanation = "；".join(explain_chunks)

    return {
        "engine": ENGINE_V4,
        "version_code": version_code,
        "score": final_score,
        "raw_positive": raw_positive,
        "school_bonus": school_bonus,
        "school_adjustment": school_adjustment,
        "total_penalty": total_penalty,
        "score_before_cap": score_before_cap,
        "grade": grade,
        "dimensions": dimensions,
        "signals": signals,
        "penalties": penalties,
        "caps": caps,
        "matched_intents": matched_intents,
        "ignored_signals": ignored_signals,
        "valid_inquiry_count": multi_valid_count,
        "year_tag": year_tag,
        "persona": persona_v4,
        "ip_location": ip_location,
        "mentioned_region": mentioned_region,
        "college_region": college_region,
        "mentioned_colleges": mentioned_colleges,
        "explanation": explanation,
        "config": copy.deepcopy(cfg),
    }


def classify_grade_change(legacy_grade: str, new_grade: str) -> str:
    """对比旧引擎（A/B/C）与新引擎（S/A/B/C）的等级变化方向。"""
    old_rank = GRADE_RANK.get(str(legacy_grade or "C").upper(), 1)
    new_rank = GRADE_RANK.get(str(new_grade or "C").upper(), 1)
    if new_rank > old_rank:
        return "upgraded"
    if new_rank < old_rank:
        return "downgraded"
    return "unchanged"
