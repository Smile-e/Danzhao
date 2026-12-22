from __future__ import annotations

import sqlite3
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List

from . import db, service


# 全部为系统内置的合成演示数据；user_id 以 demo_ 开头，不代表任何真实抖音用户。
DEMO_COMMENTS: List[Dict[str, Any]] = [
    {"nickname": "小满不想早起", "author_id": "demo_hn_001", "author_region": "湖南", "text": "我中专明年毕业，想走明年的单招，湖南有哪些学校推荐？", "keyword": "湖南单招", "video_id": "demo_v001", "video_title": "湖南高职单招院校怎么选？一篇讲清楚"},
    {"nickname": "湘江边的风", "author_id": "demo_hn_002", "author_region": "湖南·长沙", "text": "27届，想了解长沙民政的单招，求学长学姐指点", "keyword": "2027湖南单招", "video_id": "demo_v002", "video_title": "2027湖南单招备考时间线"},
    {"nickname": "阿泽同学", "author_id": "demo_hn_003", "author_region": "湖南·株洲", "text": "职高生，湖南单招报名时间是什么时候啊？怕错过", "keyword": "湖南单招报名", "video_id": "demo_v003", "video_title": "湖南单招报名流程详解"},
    {"nickname": "一颗小橙子", "author_id": "demo_hn_004", "author_region": "湖南·衡阳", "text": "高三成绩不理想，想准备明年的单招，长沙有什么好的大专", "keyword": "长沙单招", "video_id": "demo_v004", "video_title": "长沙公办大专推荐"},
    {"nickname": "往届打工仔", "author_id": "demo_hn_005", "author_region": "湖南·邵阳", "text": "往届生可以参加湖南单招吗？需要什么条件", "keyword": "湖南单招", "video_id": "demo_v001", "video_title": "湖南高职单招院校怎么选？一篇讲清楚"},
    {"nickname": "想上岸的鹿", "author_id": "demo_hn_006", "author_region": "湖北", "text": "中专生想考湖南的大专，单招怎么报名呀", "keyword": "单招怎么报名", "video_id": "demo_v003", "video_title": "湖南单招报名流程详解"},
    {"nickname": "星星不熬夜", "author_id": "demo_hn_007", "author_region": "湖南·常德", "text": "求湖南单招资料，有没有上岸的学长学姐", "keyword": "湖南单招", "video_id": "demo_v002", "video_title": "2027湖南单招备考时间线"},
    {"nickname": "汽修小周", "author_id": "demo_hn_008", "author_region": "湖南·岳阳", "text": "我现在中专学汽修的，明年单招想换个专业，可以吗", "keyword": "中专升大专", "video_id": "demo_v005", "video_title": "中职生升学路径对比"},
    {"nickname": "芋泥波波", "author_id": "demo_hn_009", "author_region": "湖南·长沙", "text": "湖南单招考什么科目啊，明年想走单招，现在准备来得及吗", "keyword": "2027湖南单招", "video_id": "demo_v006", "video_title": "单招考试科目与分值"},
    {"nickname": "小刘要努力", "author_id": "demo_hn_010", "author_region": "湖南·娄底", "text": "27年单招，想报长沙的学校，求推荐公办大专", "keyword": "长沙单招", "video_id": "demo_v004", "video_title": "长沙公办大专推荐"},
    {"nickname": "宁乡小何", "author_id": "demo_hn_011", "author_region": "湖南", "text": "今年单招没考好，想准备明年的单招，还可以复读参加吗", "keyword": "湖南单招", "video_id": "demo_v007", "video_title": "单招落榜后怎么办"},
    {"nickname": "桃桃汽水", "author_id": "demo_hn_012", "author_region": "湖南·益阳", "text": "高二在读可以参加明年的单招吗？想提前了解一下", "keyword": "湖南单招", "video_id": "demo_v007", "video_title": "单招落榜后怎么办"},
    {"nickname": "阿凯学长", "author_id": "demo_hn_013", "author_region": "湖南·长沙", "text": "我是单招培训老师，27届备考资料可以私信我", "keyword": "湖南单招", "video_id": "demo_v006", "video_title": "单招考试科目与分值", "is_creator": True},
    {"nickname": "湖南升学指南", "author_id": "demo_hn_014", "author_region": "湖南", "text": "湖南单招院校排名整理，欢迎咨询，招代理", "keyword": "湖南单招", "video_id": "demo_v001", "video_title": "湖南高职单招院校怎么选？一篇讲清楚", "is_creator": True},
    {"nickname": "小陈同学", "author_id": "demo_hn_015", "author_region": "湖南·永州", "text": "请问单招报名入口在哪里呀，找半天找不到", "keyword": "单招怎么报名", "video_id": "demo_v008", "video_title": "单招报名入口在哪"},
    {"nickname": "不想上晚自习", "author_id": "demo_hn_016", "author_region": "湖南·郴州", "text": "中专二年级，明年想走单招，湖南有哪些公办学校", "keyword": "湖南单招学校", "video_id": "demo_v001", "video_title": "湖南高职单招院校怎么选？一篇讲清楚"},
    {"nickname": "芋圆", "author_id": "demo_hn_017", "author_region": "广东", "text": "广东中职生可以报湖南单招吗，想了解一下", "keyword": "湖南单招", "video_id": "demo_v009", "video_title": "外省考生能不能报湖南单招"},
    {"nickname": "小唐", "author_id": "demo_hn_018", "author_region": "湖南·怀化", "text": "湖南单招难不难啊，文化课不太好", "keyword": "湖南单招", "video_id": "demo_v006", "video_title": "单招考试科目与分值"},
    {"nickname": "浪浪", "author_id": "demo_hn_019", "author_region": "湖南·湘潭", "text": "想走单招，湖南城建职业技术学院怎么样", "keyword": "湖南高职单招", "video_id": "demo_v010", "video_title": "湖南公办高职院校盘点"},
    {"nickname": "阿伟", "author_id": "demo_hn_020", "author_region": "湖南·长沙", "text": "明年单招，想读计算机专业，有哪些学校推荐", "keyword": "2027湖南单招", "video_id": "demo_v010", "video_title": "湖南公办高职院校盘点"},
    {"nickname": "中职生小胡", "author_id": "demo_hn_021", "author_region": "湖南·张家界", "text": "我是职高的，想参加2027单招，求复习资料", "keyword": "职高升大专", "video_id": "demo_v002", "video_title": "2027湖南单招备考时间线"},
    {"nickname": "上岸小熊", "author_id": "demo_hn_022", "author_region": "湖南·长沙", "text": "26届单招已经上岸啦，大家加油", "keyword": "湖南单招", "video_id": "demo_v011", "video_title": "单招上岸经验分享"},
    {"nickname": "未来可期", "author_id": "demo_hn_023", "author_region": "湖南·衡阳", "text": "2028届，现在想了解单招会不会太早", "keyword": "单招", "video_id": "demo_v012", "video_title": "高一高二要不要提前规划单招"},
    {"nickname": "小蔡", "author_id": "demo_hn_024", "author_region": "湖南·邵阳", "text": "湖南单招可以跨专业吗？中专学的护理", "keyword": "湖南单招", "video_id": "demo_v013", "video_title": "单招专业怎么选"},
    {"nickname": "小郭", "author_id": "demo_hn_025", "author_region": "湖南·岳阳", "text": "明年想报湖南高职单招，需要多少钱学费", "keyword": "湖南高职单招", "video_id": "demo_v010", "video_title": "湖南公办高职院校盘点"},
    {"nickname": "七七", "author_id": "demo_hn_026", "author_region": "河南", "text": "河南考生能报湖南单招吗，需要什么条件", "keyword": "单招", "video_id": "demo_v009", "video_title": "外省考生能不能报湖南单招"},
    {"nickname": "小彭", "author_id": "demo_hn_027", "author_region": "湖南·长沙", "text": "湖南单招报名流程是什么，有没有详细一点的", "keyword": "湖南单招报名", "video_id": "demo_v003", "video_title": "湖南单招报名流程详解"},
    {"nickname": "不爱吃香菜", "author_id": "demo_hn_028", "author_region": "湖南·株洲", "text": "单招和高考哪个好，湖南的，成绩一般", "keyword": "湖南单招", "video_id": "demo_v005", "video_title": "中职生升学路径对比"},
    {"nickname": "刘同学", "author_id": "demo_hn_029", "author_region": "湖南·常德", "text": "求推荐靠谱的单招培训机构，长沙的，想报班", "keyword": "单招备考", "video_id": "demo_v014", "video_title": "单招要不要报培训班"},
    {"nickname": "小曾", "author_id": "demo_hn_030", "author_region": "湖南·益阳", "text": "中专毕业两年了还可以走单招吗，想提升学历", "keyword": "中专升大专", "video_id": "demo_v005", "video_title": "中职生升学路径对比"},
    {"nickname": "湘西小石", "author_id": "demo_hn_031", "author_region": "湖南·湘西", "text": "明年单招，想考护理专业，求推荐学校", "keyword": "湖南单招", "video_id": "demo_v013", "video_title": "单招专业怎么选"},
    {"nickname": "单招资料库", "author_id": "demo_hn_032", "author_region": "湖南", "text": "27届湖南单招备考资料，想进的滴滴我", "keyword": "2027湖南单招", "video_id": "demo_v002", "video_title": "2027湖南单招备考时间线", "is_creator": True},
    {"nickname": "小邓", "author_id": "demo_hn_033", "author_region": "湖南·永州", "text": "单招报名需要准备什么材料，我是往届生", "keyword": "湖南单招报名", "video_id": "demo_v003", "video_title": "湖南单招报名流程详解"},
    {"nickname": "阿龙", "author_id": "demo_hn_034", "author_region": "湖南·衡阳", "text": "明年单招想报湖南铁道职业技术学院，大概多少分能上", "keyword": "湖南高职单招", "video_id": "demo_v010", "video_title": "湖南公办高职院校盘点"},
    {"nickname": "橙子", "author_id": "demo_hn_035", "author_region": "湖南·长沙", "text": "单招考什么内容，有没有考试大纲", "keyword": "单招备考", "video_id": "demo_v006", "video_title": "单招考试科目与分值"},
    {"nickname": "小魏", "author_id": "demo_hn_036", "author_region": "湖南·郴州", "text": "2027年湖南单招什么时候报名，怕错过时间", "keyword": "2027湖南单招", "video_id": "demo_v002", "video_title": "2027湖南单招备考时间线"},
    {"nickname": "阿俊", "author_id": "demo_hn_037", "author_region": "湖南·岳阳", "text": "想参加明年的单招，中专学的计算机，能报哪些专业", "keyword": "中专升大专", "video_id": "demo_v005", "video_title": "中职生升学路径对比"},
    {"nickname": "营销王老师", "author_id": "demo_hn_038", "author_region": "湖南·长沙", "text": "湖南单招保过，内部名额有限，欢迎咨询", "keyword": "湖南单招", "video_id": "demo_v014", "video_title": "单招要不要报培训班", "is_creator": True},
    {"nickname": "小谢", "author_id": "demo_hn_039", "author_region": "湖南·长沙", "text": "明年想走单招，但是不知道选什么学校，微信 demo_hn_039 求指导", "keyword": "长沙单招", "video_id": "demo_v004", "video_title": "长沙公办大专推荐"},
    {"nickname": "小何", "author_id": "demo_hn_040", "author_region": "湖南·株洲", "text": "27届单招，想了解湖南汽车工程职业学院，求学长推荐", "keyword": "湖南单招学校", "video_id": "demo_v010", "video_title": "湖南公办高职院校盘点"},
    {"nickname": "小满不想早起", "author_id": "demo_hn_001", "author_region": "湖南", "text": "补充一下，我是学会计的，想报长沙的大专，求推荐学校", "keyword": "长沙单招", "video_id": "demo_v004", "video_title": "长沙公办大专推荐"},
    {"nickname": "一颗小橙子", "author_id": "demo_hn_004", "author_region": "湖南·衡阳", "text": "求推荐长沙的公办大专，学费低一点的", "keyword": "湖南单招学校", "video_id": "demo_v010", "video_title": "湖南公办高职院校盘点"},
    {"nickname": "阿泽同学", "author_id": "demo_hn_003", "author_region": "湖南·株洲", "text": "往届生报名要准备什么材料呀", "keyword": "湖南单招报名", "video_id": "demo_v003", "video_title": "湖南单招报名流程详解"},
]


def demo_records(now: datetime | None = None) -> List[Dict[str, Any]]:
    now = now or datetime.now(timezone.utc)
    records: List[Dict[str, Any]] = []
    total = len(DEMO_COMMENTS)
    for index, comment in enumerate(DEMO_COMMENTS):
        captured = now - timedelta(hours=(total - index) * 4 + (index % 5) * 3)
        record = dict(comment)
        record.update({
            "platform": "douyin",
            "data_mode": "demo",
            "like_count": (index * 7 + 3) % 56,
            "captured_at": captured.isoformat(timespec="seconds"),
            "source": "demo",
        })
        records.append(record)
    return records


def seed_demo(conn: sqlite3.Connection, create_task: bool = True) -> Dict[str, Any]:
    conn.execute("DELETE FROM leads WHERE data_mode = 'demo'")
    conn.execute("DELETE FROM tasks WHERE mode = 'demo'")
    records = demo_records()
    task_id = None
    if create_task:
        now = db.now_iso()
        cursor = conn.execute(
            "INSERT INTO tasks(name, mode, keywords_json, config_json, status, stats_json, created_at, started_at, finished_at) "
            "VALUES (?, 'demo', ?, ?, 'completed', ?, ?, ?, ?)",
            (
                "演示采集 · 湖南单招意向线索",
                service._dumps(["湖南单招", "2027湖南单招", "长沙单招", "湖南单招报名"]),
                service._dumps({"max_videos": 6, "max_comments": 40}),
                "{}",
                now,
                now,
                now,
            ),
        )
        task_id = int(cursor.lastrowid)
    stats = service.ingest_records(conn, records, task_id=task_id)
    if task_id:
        task_stats = {
            "progress": 100,
            "scanned_videos": 6,
            "comments_seen": len(records),
            "new_leads": stats["new_leads"],
            "updated_leads": stats["updated_leads"],
            "new_evidence": stats["new_evidence"],
            "skipped": stats["skipped"],
            "message": "演示采集完成",
            "current_keyword": "",
        }
        service.update_task(conn, task_id, status="completed", stats=task_stats, started=True, finished=True)
    return {"records": len(records), "stats": stats, "task_id": task_id}
