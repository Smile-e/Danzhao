from __future__ import annotations

import re
from typing import Any, Dict, List, Optional, Tuple


CURRENT_SCORING_VERSION = 3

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

# 湖南主流单招高职院校全称与高频简称（按长度倒序排列，优先匹配全称）
HUNAN_COLLEGES: List[str] = sorted(
    [
        "长沙民政职业技术学院", "长沙民政",
        "湖南铁道职业技术学院", "湖南铁道职院", "湖南铁道",
        "湖南铁路科技职业技术学院", "湖南铁路科技",
        "湖南工业职业技术学院", "湖南工业职院", "湖南工职",
        "湖南石油化工职业技术学院", "湖南石油化工", "湖南石化",
        "湖南化工职业技术学院", "湖南化工职院", "湖南化工职业",
        "湖南交通职业技术学院", "湖南交通职院", "湖南交通职业",
        "湖南商务职业技术学院", "湖南商务职院", "湖南商务职业",
        "湖南科技职业学院", "湖南科技职院", "湖南科技职业", "湖南科职", "科职",
        "湖南劳动人事职业学院", "劳动人事职业学院", "湖南劳动人事", "劳动人事职院",
        "湖南机电职业技术学院", "湖南机电职院", "湖南机电职业", "湖南机电", "机电职院",
        "湖南电气职业技术学院", "湖南电气职院", "湖南电气职业",
        "湖南安全技术职业学院", "湖南安全职院", "湖南安全技术",
        "湖南邮电职业技术学院", "湖南邮电",
        "湖南大众传媒职业技术学院", "湖南大众传媒", "大众传媒",
        "湖南汽车工程职业大学", "湖南汽车工程职业学院", "湖南汽车工程",
        "湖南高速铁路职业技术学院", "湖南高速铁路", "湖南高铁职院",
        "张家界航空工业职业技术学院", "张家界航空", "张家界航校",
        "湘潭医卫职业技术学院", "湘潭医卫",
        "常德职业技术学院", "常德职院", "常德职业",
        "长沙环境保护职业技术学院", "长沙环境保护", "长沙环保",
        "长沙商贸旅游职业技术学院", "长沙商贸旅游",
        "长沙航空职业技术学院", "长沙航空",
        "长沙职业技术学院", "长沙职院",
        "长沙卫生职业学院", "长沙卫职",
        "长沙电力职业技术学院", "长沙电力",
        "长沙南方职业学院",
        "湖南食品药品职业学院", "湖南食品药品",
        "湖南网络工程职业学院", "湖南网络工程",
        "湖南体育职业学院", "湖南体育职院",
        "湖南司法警官职业学院", "湖南司法警官",
        "湖南工程职业技术学院", "湖南工程职院", "湖南工程职业",
        "湖南生物机电职业技术学院", "湖南生物机电",
        "湖南环境生物职业技术学院", "湖南环境生物",
        "湖南信息职业技术学院", "湖南信息职院", "湖南信息职业",
        "湖南外贸职业学院", "湖南外贸旅游职业技术学院", "湖南外贸",
        "湖南现代物流职业技术学院", "湖南现代物流",
        "湖南财经工业职业技术学院", "湖南财经工业",
        "湖南工艺美术职业学院", "湖南工艺美术",
        "湖南城建职业技术学院", "湖南城建",
        "湖南水利水电职业技术学院", "湖南水利水电",
        "湖南中医药高等专科学校", "湖南中医药高专",
        "湖南幼儿师范高等专科学校", "湖南幼专",
        "湘中幼儿师范高等专科学校", "湘中幼专",
        "湖南民族职业学院", "湖南民族职院",
        "湖南艺术职业学院", "湖南艺术职院",
        "永州职业技术学院", "永州职院",
        "岳阳职业技术学院", "岳阳职院",
        "株洲师范高等专科学校",
        "株洲科技职业学院", "株洲科技职院", "株洲科技学院", "株科职院", "株洲科职",
        "娄底职业技术学院", "娄底职院",
        "益阳职业技术学院", "益阳职院",
        "益阳医学高等专科学校", "益阳医专",
        "郴州职业技术学院", "郴州职院",
        "怀化职业技术学院", "怀化职院",
        "邵阳职业技术学院", "邵阳职院",
        "衡阳财经工业职业技术学院", "衡阳财经",
        "湘西民族职业技术学院", "湘西职院",
        "潇湘职业学院",
        "三一工业职业技术学院", "三一职院",
        "湖南吉利汽车职业技术学院",
        "湖南国防工业职业技术学院", "湖南国防工业",
        "湖南有色金属职业技术学院", "湖南有色金属",
        "湖南理工职业技术学院", "湖南理工职院",
        "湖南都市职业学院",
        "湖南电子科技职业学院",
        "湖南软件职业技术大学", "湖南软件职业学院",
        "湖南九嶷职业技术学院",
        "湖南工商职业学院",
        "保险职业学院",
    ],
    key=len,
    reverse=True,
)

HUNAN_COLLEGES_SET = set(HUNAN_COLLEGES)
HUNAN_COLLEGES_RE = re.compile("|".join(re.escape(name) for name in HUNAN_COLLEGES))
GENERIC_COLLEGE_RE = re.compile(
    r"([\u4e00-\u9fff]{2,12})(?:职业技术学院|职业技术大学|职业学院|职业大学|技师学院|高等专科学校)"
)
_GENERIC_COLLEGE_STOP_PREFIXES = (
    "什么", "哪些", "哪个", "哪所", "哪几所", "公办", "民办", "公立", "私立",
    "好的", "最好", "普通", "高职", "单招", "大专", "专科", "本科", "所有",
    "全部", "其他", "这些", "那些", "某某", "这种", "那种", "一所", "一个",
    "湖南", "省内", "本地", "外地", "推荐", "报考",
)

A_CLASS_SCORE_RE = re.compile(
    r"(?<![A-Za-z])[Aa]类(?:考生|学生|生)?|普高学考|"
    r"学考(?:成绩|分数|总分|三科)?\s*\d{2,3}|语数英\s*\d{2,3}|学考三科"
)
B_CLASS_RE = re.compile(r"(?<![A-Za-z])[Bb]类(?:考生|学生|生)?")

PHONE_RE = re.compile(r"(?<!\d)(?:\+?86[-\s]?)?(1[3-9]\d)[-\s]?(\d{4})[-\s]?(\d{4})(?!\d)")
WECHAT_RE = re.compile(
    r"(?:微信|薇信|徽信|威信|v信|V信|vx|VX|wx|WX|weixin)\s*(?:号|同号)?\s*[:：]?\s*"
    r"([A-Za-z][A-Za-z0-9_-]{5,19})"
)
QQ_RE = re.compile(r"(?:QQ|qq|Qq|扣扣)\s*(?:号)?\s*[:：]?\s*([1-9]\d{4,11})")

CREATOR_NAME_RE = re.compile(
    r"(单招|升学|招生|招办|教育|老师|培训|集训|学院|学校|职教|指导|规划|咨询|"
    r"学长|学姐|助手|百科|政策|情报|服务中心|工作室|"
    r"学历提升|证书报考|专升本|成人高考|自考|助学|择校|教务|宣讲|校园大使|招生官|官方号|🅥)"
)

MARKETING_RE = re.compile(
    r"(招代理|招合作|寻找代理|代理加盟|渠道合作|招商加盟|招生老师|招生办|招生中|正在招生|"
    r"欢迎报考|欢迎咨询|欢迎私信|欢迎大家来|欢迎交流|学弟学妹们|报名咨询|专业办理|包过|保过|内部名额|协议班|学历提升|"
    r"自考本科|成人高考|专升本|资料出售|出售资料|卖资料|有偿分享|低价出|免费领资料|"
    r"领取资料|教你怎么报|内部资料|想进的|"
    r"\[群聊\]|资料分享|👗|进群|拉群|加群|免费送资料|主页领|主页看|看我主页|点我头像|点击主页|"
    r"私聊发你|私我发你|私信我领|评论区扣|有需要的扣|"
    r"(?:电子档|电子版)(?:的)?(?:可以|能|可)打印|"
    r"(?:免费|无偿|低价|便宜)(?:发|送|给|分享).{0,6}(?:资料|真题|题库|考纲|网课)|"
    r"(?:要|需要|想领|想要).{0,8}(?:资料|真题|题库|考纲).{0,6}(?:私|滴|找我|联系我|扣\d|点我|主页)|"
    r"(?:资料|真题|题库|考纲).{0,6}(?:找我拿|找我领|私我拿|私我领|私信领|私信发|免费发|免费送|可以发你|发给你|打包发)|"
    r"(?<![没哪求问])(?:我有|这边有|这里有|手上有|手里有|整理了|汇总了)(?:单招|历年|最新|全套|电子版?|备考|复习)?(?:资料|真题|题库|考纲|院校表)(?![吗呢嘛？?])|"
    r"^有(?:单招|备考|复习|历年|全套|电子版?)?(?:资料|真题|题库)(?:[，,。！!、\s]|$)|"
    r"(?:私信|私聊|滴滴|找我).{0,4}(?:发资料|领资料|拿资料|送资料|发真题|领真题)|"
    r"四人间上床下桌|上床下桌四人间|无校园跑|不停水不断电|独立卫浴|学校欢迎你|欢迎你来)"
)

# 人机水军托 / 假学生软广话术（如“不用去学校上课拿全日制+学信网可查”或假好评上岸托）
BOT_SHILL_RE = re.compile(
    r"(?:(?:不需要|不用|无需)去学校(?:上课)?|不到校.{0,12}(?:全日制|毕业证|大专|学历)|"
    r"(?:找的|朋友.{0,6}推荐的?)机构.{0,16}(?:全日制|不到校|毕业证|学信网)|"
    r"(?:全日制|毕业证|学历).{0,16}学信网(?:自己)?能查到|"
    r"没想到真可以.{0,12}学信网|挂读省事|"
    r"(?:感谢|谢谢)(?:学长|学姐|老师).{0,8}(?:去年|今年|之前)?.{0,6}(?:听了|跟了|报了).{0,8}(?:成功上岸|上岸了|考上了))"
)

NEGATIVE_RE = re.compile(
    r"(后悔.{0,6}单招|别走单招|不要走单招|千万别单招|劝退|早(?:就)?大专毕业|大专早毕业|"
    r"大学早毕业|201\d年上岸|单招上岸好几年)"
)

LEAD_MAGNET_RE = re.compile(
    r"(规划表|规则表|时间线|流程表|院校表|分数表|66求资料|求规划|求时间线|要规划表|要规则表)"
)

COLLEGE_INQUIRY_HINT_RE = re.compile(
    r"(?:呢|吗|嘛|嘞|勒|怎么样|好不好|如何|怎么说|好考|难考|多少分|分数线|能上|稳吗|"
    r"概率|行吗|可吗|值得|好进|推荐|排第几|难不难|[?？])"
)

_EMOJI_TAG_RE = re.compile(r"\[[^\[\]\n]{1,16}\]")
_AT_MENTION_RE = re.compile(r"@[^\s@，。！？,!?]+")
_UNICODE_EMOJI_RE = re.compile(
    r"[\U0001F300-\U0001FAFF\u2600-\u27BF\uFE0F\u200D]+"
)
_NOISE_PUNCT_RE = re.compile(r"[\s\W_]+", re.UNICODE)
_PURE_FILLER_RE = re.compile(
    r"^(?:"
    r"\d{1,8}|"
    r"哈哈+|呵呵+|嘿嘿+|嗯+|哦+|啊+|哇+|"
    r"好|好的|收到|打卡|顶|顶一下|赞|赞一个|厉害|厉害了|牛|牛逼|支持|支持一下|不错|真好|学到了|有用|"
    r"感谢|谢谢|谢谢老师|感谢老师|谢谢学姐|谢谢学长|老师好|辛苦了|"
    r"关注了|已关注|收藏了|已收藏|已点赞|点赞了|码住|马住|插眼|蹲|蹲一个|蹲一下|冲|冲冲冲|"
    r"加油|棒|可以|确实|真的吗|哦哦|好家伙|笑死|离谱|太难了|完蛋|寄了|废了|"
    r"来啦|来了|前排|沙发|路过|看看|了解一下|我是天才|单招|大专|高职|"
    r"\d{1,6}(?:谢谢老师|感谢老师|谢谢学姐|谢谢学长|老师好|老师我想要|我想要|想要|要一份|发我|私我|滴我|滴滴|求发|收到|好的|感谢|谢谢)|"
    r"(?:谢谢老师|感谢老师|老师我想要|我想要|想要|收到|好的)\d{1,6}|"
    r"[\u4e00-\u9fff]{0,2}(?:老师|学长|学姐)(?:你?好呀?|你?好萌呀?|讲的真?的?好|讲得真?的?好|说得真?对|说得对|说的真好|辛苦了|加油)|"
    r"(?:学姐学姐|学长学长|老师老师)[\u4e00-\u9fff]{0,6}"
    r")$"
)

PERSONAS = ["中职在校/应届", "中职往届/社会考生", "普高生", "家长", "未识别"]

# 需求分类按“可执行优先级”排列：命中多个时，第一个作为核心需求，其余进入详细标签。
NEED_PATTERNS: List[Tuple[str, str]] = [
    ("培训报班", r"(报班|培训班|培训机构|辅导班|补课|一对一|网课|培训哪家|靠谱的?机构|想报.{0,2}班|想去.{0,2}培训)"),
    (
        "备考资料",
        r"(考纲|考试大纲|复习资料|备考资料|资料|真题|试卷|题库|复习|备考方法|怎么备考|教材|"
        r"考什么|考试科目|考试内容|规划表|规则表|时间线|流程表|院校表|分数表|求规划)",
    ),
    (
        "报名政策",
        r"(怎么报名|如何报名|报名时间|什么时候报名|几月报名|报名条件|报名流程|在哪报名|哪里报名|"
        r"报名入口|报名材料|准备什么材料|怎么报考|如何报考|什么时候报考|报考时间|报考条件|报考流程|"
        r"报考入口|报名资格|可以报吗|能报吗|可以参加吗|能参加吗|什么条件|需要准备什么|"
        r"还可以.{0,6}吗|可以.{0,6}(?:单招|大专|高职)吗|能报.{0,6}吗|往届生可以|社会考生可以|"
        r"怎么单招|怎么走单招|怎么办|怎么考(?:全日制)?(?:大专|高职|单招)|如何考(?:全日制)?(?:大专|高职|单招)|"
        r"信息港|还能改吗|跨大类|志愿填报)",
    ),
    ("考试时间", r"(什么时候考试|考试时间|几月考试|多久考试|考试安排)"),
    (
        "费用/分数",
        r"(学费|多少钱|费用|分数线|多少分|录取分|难不难|难考吗|好考吗|能上吗|多少分能上|"
        r"概率多大|稳吗|机会大吗|有希望吗|有机会.{0,4}单招吗|多少分能进)",
    ),
    (
        "院校选择",
        r"(学校|院校|公办|公立|民办|哪所|能上什么|大专推荐|推荐.{0,4}(?:大专|学校|院校)|"
        r"有哪些.{0,4}(?:学校|大专|院校)|(?:什么|哪|哪些|哪个|好的).{0,5}(?:大专|学校|院校))",
    ),
    ("专业选择", r"(专业|跨专业|选什么专业|能报哪些专业|哪些专业|就业)"),
]

NEED_ADVICE = {
    "培训报班": "报班决策信号最强：尽快私信了解学生基础、目标院校和预算，再邀约试听或测评。",
    "备考资料": "先用考纲、规划表或真题清单建立信任，再了解分数基础，推荐资料或备考方案。",
    "报名政策": "先发报名时间线、A/B类报名条件和材料清单，确认应届/往届及学籍情况。",
    "考试时间": "发送考试时间与报名节点提醒，顺势确认是否已经开始备考。",
    "费用/分数": "发往年参考分数、学费区间和院校对比，先回答可行性，再谈规划。",
    "院校选择": "发湖南公办/民办院校及专业对比表，先问学考/文化基础与意向城市，再做择校建议。",
    "专业选择": "发专业目录、课程与就业方向，结合原专业判断是否可以跨报。",
    "意向表达": "先通过评论或私信确认考生身份（A类/B类）、目标年份和具体问题，再引导到择校或资料。",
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
        r"((?:想走|打算走|准备走|决定走|我要走|想参加|打算参加|准备参加|想报|打算报|准备报|"
        r"想读|打算读|准备读).{0,5}(?:单招|高职|大专|对口升学)|"
        r"(?:想|打算|准备|我要|决定|想要)单招|单招班|(?<![别不莫勿悔])走单招)",
        14,
    ),
    (
        "报名/择校提问",
        r"(怎么报名|如何报名|报名时间|什么时候报名|几月报名|报名条件|报名流程|在哪报名|哪里报名|报名入口|"
        r"怎么考|考什么|考试科目|考试内容|多少分|分数线|难考吗|难不难|能上什么|有哪些学校|什么学校|"
        r"院校推荐|专业推荐|怎么选|求推荐|求指导|指导我一下|求建议|求资料|求考纲|求真题|求试卷|求复习资料|"
        r"考试大纲|考纲|想了解|想咨询|有没有.{0,8}(?:推荐|学校)|"
        r"可以报吗|能报吗|可以参加吗|能参加吗|什么条件|需要准备什么|还可以.{0,5}吗|"
        r"可以.{0,5}(?:单招|大专|高职)吗|能报.{0,5}吗|来得及吗|"
        r"什么时候报考|报考时间|报考条件|怎么报考|如何报考|报考流程|报考入口|什么时候考试|考试时间|"
        r"怎么单招|怎么办|能上吗|概率多大|稳吗|机会大吗|有希望吗|有机会.{0,4}单招吗|"
        r"还能改吗|跨大类|跨专业|信息港|公办的吗|公立学校推荐|学校推荐吗|多少分能进)",
        12,
    ),
    ("单招/高职核心词", r"(单招|高职|大专|专科|对口升学|报考)", 4),
    (
        "中职/往届身份",
        r"(中专|中职|职高|技校|技师学院|职业高中|职专|三校生|往届|社会考生|复读生|复读|辍学|高二|高三|(?<![A-Za-z])[Bb]类(?:考生|学生|生)?)",
        6,
    ),
    ("备考/培训需求", r"(报班|培训哪家|培训机构推荐|靠谱的?培训|求.{0,4}培训|需要.{0,5}辅导|求辅导|想补课|买资料|求题库|要资料)", 8),
    ("紧迫/行动信号", r"(在线等|急求|挺急|求回复|求私信|怎么联系|私我|滴滴我)", 4),
]

SCHOOL_FIT_ORDER = ("direct", "high", "overflow", "general", "mismatch")
SCHOOL_FIT_LABELS: Dict[str, str] = {
    "direct": "本校直询",
    "high": "本校高匹配",
    "overflow": "竞品溢出",
    "general": "普通单招",
    "mismatch": "排斥民办/慎跟",
}
VALID_SCHOOL_FITS = set(SCHOOL_FIT_ORDER)

# 株洲科技职业学院五大特色专业群及其口语/高频检索词映射
DEFAULT_SCHOOL_MAJOR_GROUPS: Dict[str, List[str]] = {
    "轨道交通": ["轨道交通", "铁道", "高铁", "城轨", "动车", "机车", "铁路", "乘务"],
    "人工智能与数字技术": ["人工智能", "AI", "ai", "大数据", "数字媒体", "数媒", "智能互联", "直播电商", "网络营销", "计算机", "软件"],
    "低空经济与无人机": ["无人机", "低空经济", "飞行器", "航空"],
    "汽车与新能源": ["新能源汽车", "新能源车", "智能网联汽车", "汽修", "汽车检测", "汽车维修", "汽车工程"],
    "卫生健康与中医康复": ["护理", "军护", "中医康复", "康复技术", "中医", "康养", "养老服务"],
}

DEFAULT_TARGET_SCHOOL_NAME = "株洲科技职业学院"
DEFAULT_TARGET_SCHOOL_ALIASES = "株洲科技职业学院, 株洲科技职院, 株洲科技学院, 株科职院, 株科, 株洲渌口"
DEFAULT_TARGET_SCHOOL_CITY = "株洲"
DEFAULT_TARGET_SCHOOL_CORE_CITIES = "株洲, 长沙, 湘潭"
DEFAULT_TARGET_SCHOOL_MAJORS = ", ".join(DEFAULT_SCHOOL_MAJOR_GROUPS.keys())
DEFAULT_TARGET_SCHOOL_COMPETITORS = (
    "湖南铁道, 湖南铁路科技, 湖南汽车工程, 湖南化工, 湖南中医药高专, "
    "长沙卫生, 湘潭医卫, 长沙航空, 长沙民政, 湖南机电, 湖南交通, "
    "湖南大众传媒, 大众传媒, 湖南劳动人事, 劳动人事职业学院, 湖南科技职业, 科职"
)
DEFAULT_TARGET_SCHOOL_EXCLUDED_MAJORS = "临床医学, 口腔医学, 警校, 司法警官, 学前教育, 幼师"

PRIVATE_REJECT_RE = re.compile(
    r"(?:(?:绝对|坚决|肯定|死都)?(?:不(?:想|要|去|读|报|考虑|打算|会去|会读)|没打算|别推|拒绝|排斥)"
    r"(?:去|读|报|上|选)?(?:民办|私立)|"
    r"只(?:考|读|报|去|选|看|要|考虑)(?:公办|公立)|"
    r"(?:公办|公立)之外不考虑|民办太贵|读不起民办|不想去私立|不去私立)"
)

PRIVATE_OR_BACKUP_RE = re.compile(
    r"(?:民办(?:大专|高职|学校|院校|单招|推荐|哪家|哪个|有哪)?|"
    r"(?<!绝对不是)(?<!绝不是)(?<!并不是)(?<!不是)(?<!并非)(?<!不算)保底|"
    r"兜底|滑档|落榜|补录|二志愿|第二志愿|征集志愿|"
    r"分数(?:太)?低|低分|成绩(?:差|不好|一般)|"
    r"学考.{0,4}(?:1[0-9]{2}|2[0-4][0-9])|"
    r"(?<![\dA-Za-z])(?:1[0-9]{2}|2[0-4][0-9])\s*(?:分|多分)?\s*"
    r"(?:可以|能|能不能|可不可以|适合|考|报|去|上|进|稳|冲|专业|院校|学校|大专|单招|推荐|有啥|什么|哪个))"
)

_CITY_EDU_CONTEXT_RE = re.compile(
    r"(?:单招|大专|高职|专科|院校|学校|学院|职院|专业|报考|报名|分数|学考|录取|升学|"
    r"中专|职高|技校|公办|民办|宿舍|学费|就业|读书|能上|哪所|推荐)"
)

_SCHOOL_FIT_NON_INQUIRY_RE = re.compile(
    r"(?:(?<!没)(?<!未)(?<!快)(?<!将)(?<!要)(?:大专|专科|高职|职院|职业学院|技术学院|大学)毕业(?!证)|"
    r"绝对不是|绝不是|根本不是|肯定不是|不接受反驳|最佳归属|天花板|"
    r"我觉得是.{0,12}最好(?:的|了)|"
    r"没看到我(?:老婆|老公|对象|女朋友|男朋友|媳妇)|我(?:老婆|老公|媳妇)的)"
)

_SCHOOL_FIT_INQUIRY_GUARD_RE = re.compile(
    r"(?:学考.{0,4}\d{2,3}|(?<![\dA-Za-z])(?:1\d{2}|2\d{2}|300)(?![\d万千百元块岁年届月日号])\s*(?:分|可以|能|适合|考|报|去|上|进|稳|冲|专业|院校|学校)|"
    r"怎么报|如何报|能报|可以报|能上吗|稳不稳|稳吗|好考吗|有风险吗|多少分|分数线|想走|打算走|准备走|求推荐|学费|宿舍)"
)


def _split_profile_terms(raw: Any) -> List[str]:
    if isinstance(raw, (list, tuple)):
        parts = [str(item or "").strip() for item in raw]
    else:
        parts = re.split(r"[,，、;\n]+", str(raw or ""))
    seen: set[str] = set()
    result: List[str] = []
    for part in parts:
        clean = part.strip()
        if clean and clean not in seen:
            seen.add(clean)
            result.append(clean)
    return result


def parse_school_profile(settings: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    cfg = settings or {}
    name = str(cfg.get("target_school_name") or DEFAULT_TARGET_SCHOOL_NAME).strip() or DEFAULT_TARGET_SCHOOL_NAME
    aliases = _split_profile_terms(
        cfg.get("target_school_aliases") if cfg.get("target_school_aliases") is not None else DEFAULT_TARGET_SCHOOL_ALIASES
    )
    if name not in aliases:
        aliases.insert(0, name)
    city = str(cfg.get("target_school_city") or DEFAULT_TARGET_SCHOOL_CITY).strip()
    core_cities = _split_profile_terms(
        cfg.get("target_school_core_cities") if cfg.get("target_school_core_cities") is not None else DEFAULT_TARGET_SCHOOL_CORE_CITIES
    )
    if city and city not in core_cities:
        core_cities.insert(0, city)
    raw_majors = _split_profile_terms(
        cfg.get("target_school_majors") if cfg.get("target_school_majors") is not None else DEFAULT_TARGET_SCHOOL_MAJORS
    )
    major_groups: Dict[str, List[str]] = {}
    for entry in raw_majors:
        if entry in DEFAULT_SCHOOL_MAJOR_GROUPS:
            major_groups[entry] = list(DEFAULT_SCHOOL_MAJOR_GROUPS[entry])
        else:
            major_groups[entry] = [entry]
    competitors = _split_profile_terms(
        cfg.get("target_school_competitors") if cfg.get("target_school_competitors") is not None else DEFAULT_TARGET_SCHOOL_COMPETITORS
    )
    excluded_majors = _split_profile_terms(
        cfg.get("target_school_excluded_majors")
        if cfg.get("target_school_excluded_majors") is not None
        else DEFAULT_TARGET_SCHOOL_EXCLUDED_MAJORS
    )
    return {
        "name": name,
        "aliases": aliases,
        "city": city,
        "core_cities": core_cities,
        "major_groups": major_groups,
        "major_names": list(major_groups.keys()),
        "competitors": competitors,
        "excluded_majors": excluded_majors,
    }


def evaluate_school_fit(
    evidences: List[Dict[str, Any]],
    settings: Optional[Dict[str, Any]] = None,
    *,
    mentioned_colleges: Optional[List[str]] = None,
    is_noise: bool = False,
    is_creator: bool = False,
) -> Dict[str, Any]:
    """评估线索与目标招生院校（默认：株洲科技职业学院）的业务匹配分层。
    独立于通用意向评分，不改动原 score / grade。人机/水评与同行机构号统一归为 general，不误推高匹配。
    """
    if is_noise or is_creator or not evidences:
        return {
            "school_fit": "general",
            "school_fit_label": SCHOOL_FIT_LABELS["general"],
            "school_fit_reasons": [],
            "matched_majors": [],
            "rejects_private": False,
        }

    profile = parse_school_profile(settings)
    school_name = profile["name"]
    aliases = profile["aliases"]
    city = profile["city"]
    core_cities = profile["core_cities"]
    major_groups = profile["major_groups"]
    competitors = profile["competitors"]
    excluded_majors = profile["excluded_majors"]

    comment_text = "\n".join(str(item.get("text") or "") for item in evidences)
    comment_compact = re.sub(r"\s+", "", comment_text)
    if _SCHOOL_FIT_NON_INQUIRY_RE.search(comment_compact) and not _SCHOOL_FIT_INQUIRY_GUARD_RE.search(comment_compact):
        return {
            "school_fit": "general",
            "school_fit_label": SCHOOL_FIT_LABELS["general"],
            "school_fit_reasons": [],
            "matched_majors": [],
            "rejects_private": False,
        }
    title_text = "\n".join(str(item.get("video_title") or "") for item in evidences)
    title_compact = re.sub(r"\s+", "", title_text)
    regions_text = " ".join(str(item.get("author_region") or "") for item in evidences)

    direct_in_comment = any(alias in comment_compact for alias in aliases)
    direct_in_title = any(alias in title_compact for alias in aliases)
    direct_hit = direct_in_comment or direct_in_title

    rejects_private = bool(PRIVATE_REJECT_RE.search(comment_compact))
    backup_friendly = (not rejects_private) and bool(PRIVATE_OR_BACKUP_RE.search(comment_compact))

    # 识别同城/同专业竞品校，并在检测专业群与意向城市时先剥离其他院校名，
    # 避免“湖南铁道/湖南汽车工程/长沙民政”校名本身误触发“铁道/汽车工程/长沙”直接归入 high。
    colleges_pool = list(mentioned_colleges or [])
    competitor_hits: List[str] = []
    for comp in competitors:
        if not comp or comp in aliases:
            continue
        if comp in comment_compact or any(comp in c for c in colleges_pool):
            if comp not in competitor_hits:
                competitor_hits.append(comp)

    other_college_terms = sorted(
        {
            name for name in (*colleges_pool, *competitor_hits)
            if name and not any(alias in name or name in alias for alias in aliases)
        },
        key=len,
        reverse=True,
    )
    comment_clean_text = comment_text
    comment_clean_compact = comment_compact
    for cname in other_college_terms:
        comment_clean_text = comment_clean_text.replace(cname, " ")
        comment_clean_compact = comment_clean_compact.replace(cname, "")

    matched_majors: List[str] = []
    for group_name, terms in major_groups.items():
        for term in terms:
            if not term:
                continue
            if term.isascii():
                if re.search(rf"(?<![A-Za-z]){re.escape(term)}(?![A-Za-z])", comment_clean_text, re.IGNORECASE):
                    matched_majors.append(group_name)
                    break
            elif term in comment_clean_compact:
                matched_majors.append(group_name)
                break

    excluded_hits = [term for term in excluded_majors if term and term in comment_clean_compact]

    city_hits: List[str] = []
    if _CITY_EDU_CONTEXT_RE.search(comment_clean_compact):
        if city and (city in comment_clean_compact or city in regions_text):
            city_hits.append(city)
        if "长株潭" in comment_clean_compact and "长株潭" not in city_hits:
            city_hits.append("长株潭")
        for core_city in core_cities:
            if core_city and core_city not in city_hits and core_city in comment_clean_compact:
                city_hits.append(core_city)

    reasons: List[str] = []
    if rejects_private:
        if direct_hit:
            reasons.append(f"提及{school_name}但明确排斥民办/只考公办")
        else:
            reasons.append("明确排斥民办/只考公办")
        if matched_majors:
            reasons.append(f"对口专业：{'、'.join(matched_majors[:2])}")
        school_fit = "mismatch"
    elif direct_hit:
        reasons.append(f"评论直接咨询{school_name}" if direct_in_comment else f"{school_name}相关视频下咨询")
        if matched_majors:
            reasons.append(f"对口专业：{'、'.join(matched_majors[:2])}")
        if backup_friendly:
            reasons.append("有民办/低分保底意向")
        school_fit = "direct"
    elif excluded_hits and not matched_majors and not city_hits and not (
        "民办" in comment_compact or "保底" in comment_compact
    ):
        reasons.append(f"意向为本校未设专业（{'、'.join(excluded_hits[:2])}）")
        school_fit = "mismatch"
    elif matched_majors or backup_friendly or city_hits:
        if matched_majors:
            reasons.append(f"对口专业：{'、'.join(matched_majors[:2])}")
        if backup_friendly:
            reasons.append("有民办/低分保底意向")
        if city_hits:
            reasons.append(f"关注{'/'.join(city_hits[:2])}区域")
        if competitor_hits:
            reasons.append(f"同时关注{'、'.join(competitor_hits[:2])}")
        school_fit = "high"
    elif competitor_hits:
        reasons.append(f"关注同城/同专业公办校（{'、'.join(competitor_hits[:2])}），可作保底承接")
        school_fit = "overflow"
    else:
        school_fit = "general"

    return {
        "school_fit": school_fit,
        "school_fit_label": SCHOOL_FIT_LABELS[school_fit],
        "school_fit_reasons": reasons[:3],
        "matched_majors": matched_majors,
        "rejects_private": rejects_private,
    }


def _contains_any(text: str, terms: List[str]) -> bool:
    return any(term in text for term in terms)


def extract_mentioned_colleges(text: str) -> List[str]:
    """提取评论中提及的具体湖南单招高职院校或明确校名。"""
    source = re.sub(r"\s+", "", text or "")
    if not source:
        return []
    found: List[str] = []
    for match in HUNAN_COLLEGES_RE.finditer(source):
        name = match.group(0)
        if not any(name in existing for existing in found):
            found.append(name)
    for match in GENERIC_COLLEGE_RE.finditer(source):
        full = match.group(0)
        prefix = match.group(1)
        suffix = full[len(prefix):]
        clean_prefix = re.sub(r"^[报考上去读进填问想选看查了解咨询推荐冲稳的在]+", "", prefix)
        if len(clean_prefix) < 2:
            continue
        if any(clean_prefix == stop or clean_prefix.startswith(stop) for stop in _GENERIC_COLLEGE_STOP_PREFIXES):
            continue
        clean_full = clean_prefix + suffix
        if not any(clean_full in existing or existing in clean_full for existing in found):
            found.append(clean_full)
    return found


def looks_like_bot_shill(text: str) -> bool:
    """判断评论是否命中人机水军托/假学生软广话术。"""
    compact = re.sub(r"\s+", "", text or "")
    return bool(compact and BOT_SHILL_RE.search(compact))


def is_noise_comment(text: str) -> bool:
    """判断单条评论是否为纯表情、纯艾特、纯数字、重复刷屏、人机托或无实质意向的纯水评。"""
    raw = (text or "").strip()
    if not raw:
        return True
    if looks_like_bot_shill(raw):
        return True
    if contacts_count(extract_contacts(raw)):
        return False
    without_meta = _UNICODE_EMOJI_RE.sub("", _AT_MENTION_RE.sub("", _EMOJI_TAG_RE.sub("", raw)))
    cleaned = _NOISE_PUNCT_RE.sub("", without_meta)
    if not cleaned:
        return True
    if len(cleaned) <= 1 or len(set(cleaned)) == 1:
        return True
    if _PURE_FILLER_RE.match(cleaned):
        return True
    return False


def normalize_ip_location(author_region: str) -> str:
    """规范化抖音真实 IP 属地，不读取评论正文，避免地域混用。"""
    cleaned = (
        str(author_region or "")
        .replace("IP属地：", "")
        .replace("IP属地:", "")
        .replace("IP：", "")
        .replace("IP:", "")
        .strip()
    )
    if not cleaned:
        return ""
    for city, province in CITY_TO_PROVINCE.items():
        if city in cleaned:
            return f"{province}·{city}"
    for province in PROVINCES:
        if province in cleaned:
            return province
    return cleaned[:20]


def detect_mentioned_region(text: str, target_province: str = "湖南") -> str:
    """仅从评论正文中提取用户提及的省市地域。"""
    source = text or ""
    for province in PROVINCES:
        if province in source:
            if province == target_province:
                for city in HUNAN_CITIES:
                    if city in source:
                        return f"{province}·{city}"
            return province
    for city, province in CITY_TO_PROVINCE.items():
        if city in source:
            return f"{province}·{city}"
    return ""


def detect_college_region(colleges: List[str], target_province: str = "湖南") -> str:
    """根据评论中提及的意向院校推断院校所在省份。"""
    for college in colleges:
        if college in HUNAN_COLLEGES_SET:
            return "湖南"
        for city, province in CITY_TO_PROVINCE.items():
            if city in college:
                return province
        for province in PROVINCES:
            if province in college:
                return province
    return ""


def detect_region(text: str, author_region: str, target_province: str = "湖南") -> Tuple[str, str, int]:
    """返回 (展示地域, 匹配来源, 地域加分)。仅用于评分与兼容调用；落库过滤必须使用真实 ip_location。"""
    text = text or ""
    author_region = normalize_ip_location(author_region)
    mentioned = detect_mentioned_region(text, target_province)
    if mentioned:
        if mentioned.startswith(target_province):
            bonus = 12 if "·" in mentioned else 8
            return mentioned, "text", bonus
        return mentioned, "text", 0
    if author_region:
        bonus = 6 if region_matches_province(author_region, target_province) else 0
        return author_region, "author_region", bonus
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
        if not isinstance(item, dict):
            continue
        for key in merged:
            for value in item.get(key, []) or []:
                clean = str(value).strip()
                if clean and clean not in merged[key]:
                    merged[key].append(clean)
    return merged


def contacts_count(contacts: Dict[str, List[str]]) -> int:
    return sum(len(contacts.get(key, [])) for key in ("phones", "wechat", "qq"))


def looks_like_creator(nickname: str) -> bool:
    return bool(CREATOR_NAME_RE.search(nickname or ""))


def _video_title_matches_target_year(
    evidences: List[Dict[str, Any]], target_year: int, target_province: str
) -> bool:
    year_short = str(target_year)[-2:]
    titles = re.sub(r"\s+", "", "\n".join(str(item.get("video_title") or "") for item in evidences))
    if not titles:
        return False
    pattern = re.compile(
        rf"(?:{target_year}|{year_short}\s*届|{year_short}\s*年?\s*(?:{re.escape(target_province)})?\s*(?:高职)?(?:单招|升学|对口))"
    )
    return bool(pattern.search(titles))


def classify_lead(
    evidences: List[Dict[str, Any]],
    settings: Dict[str, Any],
    contacts: Optional[Dict[str, List[str]]] = None,
    is_creator: bool = False,
    video_context_year: bool = False,
    lead_is_noise: bool = False,
) -> Dict[str, Any]:
    """在 A/B/C 意向外，再给出人群、核心需求、目标年份、详细标签与跟进建议。"""
    target_year = int(settings.get("target_year", 2027))
    year_short = str(target_year)[-2:]
    text = "\n".join(str(item.get("text") or "") for item in evidences)
    compact = re.sub(r"\s+", "", text)
    mentioned_colleges = extract_mentioned_colleges(compact)

    # 目标年份：2027 / 27届 / 27单招 / 27年单招 / 明年
    target_year_re = re.compile(
        rf"(?:{target_year}|{year_short}\s*届|{year_short}\s*年?\s*(?:单招|大专|高职|升学|报考|高考)|明年)"
    )
    explicit_years = {int(y) for y in re.findall(r"(20(?:2\d))", compact)}
    explicit_years.update(2000 + int(y) for y in re.findall(r"(?<!\d)(2[4-9]|3[0-1])\s*届", compact))
    other_years = sorted(year for year in explicit_years if 2020 <= year <= 2035 and year != target_year)
    if target_year_re.search(compact):
        year_tag = f"{target_year}届"
        year_from_video = False
    elif other_years:
        year_tag = "其他年份"
        year_from_video = False
    elif video_context_year:
        year_tag = f"{target_year}届"
        year_from_video = True
    else:
        year_tag = "未提及"
        year_from_video = False

    # 人群身份（家长 > 中职往届/社会考生 > 中职在校/应届 > 普高生 > 未识别）
    if re.search(r"(家长|我妈|我爸|父母|孩子|儿子|女儿|女孩|男孩|闺女|我家娃|小孩|娃读|给孩子|帮孩子)", compact):
        persona = "家长"
    elif re.search(
        r"(?:中专|中职|职高|技校|技师学院|职专|三校生|卫校|职业高中).{0,20}"
        r"(?:往届|毕业生|毕业(?:了|有)?(?:一|两|二|三|四|五|六|七|八|九|十|几|多|[0-9]+)年|已经毕业|毕业了|毕业有|没考上|落榜|退学|辍学)|"
        r"(?:往届生?|社会考生|复读生?)",
        compact,
    ):
        persona = "中职往届/社会考生"
    elif re.search(
        r"(?:中专|中职|职高|技校|技师学院|职专|三校生|卫校|职业高中|(?<![A-Za-z])[Bb]类(?:考生|学生|生)?)",
        compact,
    ):
        persona = "中职在校/应届"
    elif re.search(
        r"(?:普高|普通高中|高中在读|高二|高三|高中生|高二生|高三生|高考生|高考成绩|高中毕业|"
        r"(?<![A-Za-z])[Aa]类(?:考生|学生|生)?|普高学考|学考(?:成绩|分数|总分|三科)?\s*\d{2,3}|语数英\s*\d{2,3}|学考三科)",
        compact,
    ):
        persona = "普高生"
    else:
        persona = "未识别"

    matched_needs: List[str] = []
    for label, pattern in NEED_PATTERNS:
        if re.search(pattern, compact) or (label == "院校选择" and mentioned_colleges):
            matched_needs.append(label)

    if matched_needs:
        need_type = matched_needs[0]
    elif re.search(r"(单招|高职|大专|专科|对口升学|升学)", compact):
        need_type = "意向表达"
    else:
        need_type = "其他"

    tags: List[str] = []
    if year_tag != "未提及":
        tags.append(year_tag)
        if year_from_video:
            tags.append(f"视频语境·{year_tag}")
    if persona != "未识别":
        tags.append(persona)
    for label in matched_needs:
        if label not in tags:
            tags.append(label)
    if need_type not in ("其他",) and need_type not in tags:
        tags.append(need_type)
    for college in mentioned_colleges[:2]:
        if college not in tags:
            tags.append(college)
    if contacts and contacts_count(contacts):
        tags.append("留联系方式")
    if MARKETING_RE.search(compact):
        tags.append("疑似营销")
    if BOT_SHILL_RE.search(compact):
        tags.append("疑似人机/水军托")
    if is_creator:
        tags.append("创作者/机构号")
    if lead_is_noise:
        tags.append("纯互动/水评")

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
    is_creator: Optional[bool] = None,
) -> Dict[str, Any]:
    """根据全部公开评论证据计算意向分。相同规则只加一次，避免重复评论刷分。"""
    target_year = int(settings.get("target_year", 2027))
    year_short = str(target_year)[-2:]
    target_province = str(settings.get("province", "湖南"))
    text = "\n".join(str(item.get("text") or "") for item in evidences).strip()
    compact = re.sub(r"\s+", "", text)
    mentioned_colleges = extract_mentioned_colleges(compact)

    score = 0
    signals: List[Dict[str, Any]] = []

    for label, pattern, points in INTENT_PATTERNS:
        regex = re.compile(
            pattern.replace("{year_short}", year_short).replace("{year}", str(target_year))
        )
        if regex.search(compact):
            score += points
            signals.append({"label": label, "points": points, "kind": "positive"})

    if A_CLASS_SCORE_RE.search(compact):
        score += 10
        signals.append({"label": "学考分数/考生类别", "points": 10, "kind": "positive"})

    if mentioned_colleges:
        score += 6
        signals.append({"label": f"提及目标院校（{mentioned_colleges[0][:8]}）", "points": 6, "kind": "positive"})
        if COLLEGE_INQUIRY_HINT_RE.search(compact) and not any(s["label"] == "报名/择校提问" for s in signals):
            score += 12
            signals.append({"label": "报名/择校提问", "points": 12, "kind": "positive"})

    if LEAD_MAGNET_RE.search(compact) and not any(s["label"] == "报名/择校提问" for s in signals):
        score += 8
        signals.append({"label": "资料/规划口令", "points": 8, "kind": "positive"})

    if re.search(r"[?？]", compact) and any(s["label"] == "报名/择校提问" for s in signals):
        score += 2
        signals.append({"label": "直接提问", "points": 2, "kind": "positive"})

    author_regions = [
        normalize_ip_location(str(item.get("author_region") or ""))
        for item in evidences
        if normalize_ip_location(str(item.get("author_region") or ""))
    ]
    ip_location = author_regions[-1] if author_regions else ""
    mentioned_region = detect_mentioned_region(compact, target_province)
    college_region = detect_college_region(mentioned_colleges, target_province)
    _region, region_source, region_bonus = detect_region(
        compact, ip_location, target_province
    )
    if region_bonus:
        label = f"地域匹配（{target_province}）" if region_source == "text" else f"属地匹配（{target_province}）"
        score += region_bonus
        signals.append({"label": label, "points": region_bonus, "kind": "positive"})

    contacts = merge_contacts([extract_contacts(item.get("text") or "") for item in evidences])
    if contacts_count(contacts):
        score += 10
        signals.append({"label": "留有联系方式", "points": 10, "kind": "positive"})

    is_marketing = bool(MARKETING_RE.search(compact))
    if is_marketing:
        score -= 28
        signals.append({"label": "疑似招生/营销号话术", "points": -28, "kind": "negative"})

    is_bot_shill = bool(BOT_SHILL_RE.search(compact))
    if is_bot_shill:
        score -= 28
        signals.append({"label": "疑似人机/水军托话术", "points": -28, "kind": "negative"})

    if NEGATIVE_RE.search(compact):
        score -= 14
        signals.append({"label": "负向劝退/已毕业", "points": -14, "kind": "negative"})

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

    if is_creator is None:
        effective_creator = bool(
            looks_like_creator(evidences[0].get("nickname", "") if evidences else "") or is_marketing
        )
    else:
        effective_creator = bool(is_creator)
    if effective_creator:
        score -= 15
        signals.append({"label": "内容创作者/机构号", "points": -15, "kind": "negative"})

    # 判定整条线索是否为纯水评或人机水军托（人机托直接判为噪音；其余需所有评论均为水评且无实质意向/联系方式）
    has_substantive_signal = any(
        s["kind"] == "positive" and not s["label"].startswith(("地域匹配", "属地匹配"))
        for s in signals
    )
    has_strong_signal = any(
        s["kind"] == "positive"
        and not s["label"].startswith(("地域匹配", "属地匹配", "单招/高职核心词"))
        for s in signals
    )
    lead_is_noise = bool(
        evidences
        and (
            is_bot_shill
            or (
                not has_strong_signal
                and not contacts_count(contacts)
                and all(is_noise_comment(str(item.get("text") or "")) for item in evidences)
            )
        )
    )
    if is_bot_shill:
        score = min(score, 10)

    # 视频标题上下文弱增强：仅对非水评、非营销、已有实质意向/需求且评论未直提年份的线索生效
    target_year_re = re.compile(
        rf"(?:{target_year}|{year_short}\s*届|{year_short}\s*年?\s*(?:单招|大专|高职|升学|报考|高考)|明年)"
    )
    explicit_years = {int(y) for y in re.findall(r"(20(?:2\d))", compact)}
    explicit_years.update(2000 + int(y) for y in re.findall(r"(?<!\d)(2[4-9]|3[0-1])\s*届", compact))
    other_years = [y for y in explicit_years if 2020 <= y <= 2035 and y != target_year]
    video_context_year = False
    if (
        not lead_is_noise
        and not is_marketing
        and has_substantive_signal
        and not target_year_re.search(compact)
        and not other_years
        and _video_title_matches_target_year(evidences, target_year, target_province)
    ):
        video_context_year = True
        score += 4
        signals.append({"label": f"视频语境（{target_year}届）", "points": 4, "kind": "positive"})

    score = max(0, min(100, score))
    grade_a = int(settings.get("grade_a", 32))
    grade_b = int(settings.get("grade_b", 16))
    grade = "A" if score >= grade_a else ("B" if score >= grade_b else "C")
    signals.sort(key=lambda item: -abs(int(item["points"])))
    classification = classify_lead(
        evidences,
        settings,
        contacts,
        effective_creator,
        video_context_year=video_context_year,
        lead_is_noise=lead_is_noise,
    )
    school_fit_info = evaluate_school_fit(
        evidences,
        settings,
        mentioned_colleges=mentioned_colleges,
        is_noise=lead_is_noise,
        is_creator=effective_creator,
    )
    return {
        "score": score,
        "grade": grade,
        "signals": signals,
        "contacts": contacts,
        "region": ip_location,
        "ip_location": ip_location,
        "mentioned_region": mentioned_region,
        "college_region": college_region,
        "is_noise": lead_is_noise,
        "is_creator": effective_creator,
        "is_marketing": is_marketing,
        "is_bot_shill": is_bot_shill,
        "mentioned_colleges": mentioned_colleges,
        **classification,
        **school_fit_info,
    }


def pick_best_evidence(evidences: List[Dict[str, Any]], settings: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """当线索有多条评论时，优先选出信息量/分值最高的非水评作为摘要评论。"""
    if not evidences:
        return None
    if len(evidences) == 1:
        return evidences[0]
    best: Optional[Dict[str, Any]] = None
    best_key: Optional[Tuple[int, int, int, str]] = None
    for item in evidences:
        text = str(item.get("text") or "").strip()
        non_noise = 0 if is_noise_comment(text) else 1
        single_score = score_lead([item], settings, is_creator=False)["score"]
        captured = str(item.get("captured_at") or "")
        key = (non_noise, single_score, min(len(text), 120), captured)
        if best_key is None or key > best_key:
            best_key = key
            best = item
    return best


def generate_scripts(
    lead: Dict[str, Any],
    evidences: List[Dict[str, Any]],
    settings: Optional[Dict[str, Any]] = None,
) -> List[Dict[str, str]]:
    """根据考生画像、核心需求与评论细节，生成可直接复制的评论回复与私信开场话术。"""
    cfg = settings or {}
    province = str(cfg.get("province") or "湖南")
    target_year = int(cfg.get("target_year", 2027))
    persona = str(lead.get("persona") or "未识别")
    need = str(lead.get("need_type") or "其他")
    year_tag = str(lead.get("year_tag") or "未提及")
    year_phrase = year_tag if year_tag not in ("未提及", "其他年份") else f"{target_year}届"

    combined_text = "\n".join(str(e.get("text") or "") for e in evidences)
    colleges = extract_mentioned_colleges(combined_text)
    college = colleges[0] if colleges else ""
    score_match = re.search(r"(?:学考|语数英)\s*(\d{2,3})", combined_text)
    score_hint = f"学考{score_match.group(1)}分" if score_match else ""

    if persona == "家长":
        salute = "家长您好"
        identity_hint = "孩子目前是中职还是普高、大概多少分"
    elif persona == "普高生":
        salute = "同学你好"
        identity_hint = "你是普高A类，目前学考三科大概多少分"
    elif persona == "中职往届/社会考生":
        salute = "同学你好"
        identity_hint = "往届/社会考生走B类需要先确认报名资格和毕业证材料"
    elif persona == "中职在校/应届":
        salute = "同学你好"
        identity_hint = "你是中职B类，目前是什么专业、文化基础大概怎么样"
    else:
        salute = "同学你好"
        identity_hint = "你是普高(A类)还是中职/往届(B类)、大概基础怎么样"

    if need == "院校选择":
        if college:
            comment_reply = (
                f"{salute}，{college}近两年{province}单招不同专业组分数差得挺大的"
                f"{'，' + score_hint + '要看报哪个专业组' if score_hint else ''}。"
                f"需要的话我可以发你一份{year_phrase}{college}及同档公办院校的参考分对比表。"
            )
            dm_reply = (
                f"{salute}！看到你关注{college}，{identity_hint}？"
                f"我这边整理了{year_phrase}{province}单招公办院校分数与专业组对比表，发你参考一下，顺便帮你看看{college}稳不稳。"
            )
        else:
            comment_reply = (
                f"{salute}，{province}公办单招院校按专业大类和A/B类分数线差别很大。"
                f"方便说下你的考生类别和意向城市吗？我可以给你列几所稳妥的公办学校对比。"
            )
            dm_reply = (
                f"{salute}！看到你在了解{province}单招择校，{identity_hint}？"
                f"我发你一份{year_phrase}{province}高职单招公办院校梯队与参考分表，可以按你的情况挑3-5所重点关注。"
            )
    elif need == "备考资料":
        comment_reply = (
            f"{salute}，{year_phrase}{province}单招规划表和语数英/职业技能考纲已经整理好了，按A类/B类分了版本，可以发你参考。"
        )
        dm_reply = (
            f"{salute}！看到你在找{province}单招资料/规划表，请问{identity_hint}？"
            f"不同类别考试内容和复习重点不一样，确认一下我把对应版本的考纲和规划表发你。"
        )
    elif need == "报名政策":
        comment_reply = (
            f"{salute}，{province}单招需要先走高考统一报名（信息港），再在春季填报单招志愿。"
            f"{'往届/社会考生记得提前备好毕业证与户籍材料，' if persona == '中职往届/社会考生' else ''}有具体卡点可以问我。"
        )
        dm_reply = (
            f"{salute}！看到你在问{province}单招报名政策，{identity_hint}？"
            f"我整理了一张{year_phrase}{province}单招报名时间线与材料清单，发你对照着准备，避免错过高考报名节点。"
        )
    elif need == "培训报班":
        comment_reply = (
            f"{salute}，单招培训主要看针对A类/B类的刷题和面试真题拆解，建议先做一次基础测评再决定要不要报班，避免花冤枉钱。"
        )
        dm_reply = (
            f"{salute}！看到你在考虑{province}单招辅导，{identity_hint}？"
            f"可以先给你发一套往年真题自测一下基础，再看是自学刷题划算还是系统集训更合适。"
        )
    elif need == "费用/分数":
        comment_reply = (
            f"{salute}，{province}单招公办学费一般在3500-7800/年，录取分看A/B类与专业热度。"
            f"{score_hint + '的话' if score_hint else ''}发我你的意向专业，我帮你对照往年录取线看机会。"
        )
        dm_reply = (
            f"{salute}！看到你在问{province}单招分数/费用，{identity_hint}？"
            f"我把{year_phrase}{province}公办单招各专业组参考分数与学费区间发你，对照看最清楚。"
        )
    elif need == "考试时间":
        comment_reply = (
            f"{salute}，{province}单招一般头年10-11月先做高考报名，次年2-3月填志愿并参加校考，建议现在先把节点记下来。"
        )
        dm_reply = (
            f"{salute}！我整理了{year_phrase}{province}单招完整时间轴（高考报名→志愿填报→校考→录取），"
            f"发你一份留着提醒，请问{identity_hint}？"
        )
    elif need == "专业选择":
        comment_reply = (
            f"{salute}，{province}单招选专业既要看就业也要看是否允许跨大类，方便说下原专业和意向方向吗？可以给你参考建议。"
        )
        dm_reply = (
            f"{salute}！看到你在纠结单招专业选择，{identity_hint}？"
            f"我手上有{province}单招热门专业就业与对应公办院校清单，发你看看对比。"
        )
    else:
        comment_reply = (
            f"{salute}，看你在关注{year_phrase}{province}单招，整理了一份新手必看的报名流程+公办院校参考分清单，有需要可以发你。"
        )
        dm_reply = (
            f"{salute}！看到你在关注{year_phrase}{province}单招，请问{identity_hint}？"
            f"我可以发你一份{province}单招政策和公办院校参考表，帮你先理清择校和备考思路。"
        )

    return [
        {"kind": "comment", "title": "评论区公开回复", "text": comment_reply},
        {"kind": "dm", "title": "抖音私信开场白", "text": dm_reply},
    ]
