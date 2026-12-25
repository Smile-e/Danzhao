from __future__ import annotations

import base64
import csv
import io
import json
import re
import sqlite3
import tempfile
import xml.etree.ElementTree as ET
import zipfile
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from . import db

SQLITE_HEADER_MAGIC = b"SQLite format 3\x00"
MAX_BACKUP_BYTES = 64 * 1024 * 1024  # 64 MB
MAX_BACKFILL_BYTES = 16 * 1024 * 1024  # 16 MB

CORE_BACKUP_TABLES: Tuple[str, ...] = (
    "leads",
    "evidences",
    "follow_logs",
    "lead_annotations",
    "tasks",
    "keywords",
    "settings",
    "scoring_rule_versions",
)

ALL_BACKUP_TABLES: Tuple[Tuple[str, str], ...] = (
    ("leads", "线索（含回收站）"),
    ("evidences", "评论证据"),
    ("follow_logs", "跟进历史日志"),
    ("lead_annotations", "人工标注"),
    ("tasks", "采集任务记录"),
    ("keywords", "关键词库"),
    ("watched_videos", "常盯视频/笔记"),
    ("scoring_rule_versions", "评分规则版本"),
    ("identity_batch_jobs", "抖音号补全批次"),
    ("settings", "系统配置"),
)


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _table_counts(conn: sqlite3.Connection) -> Dict[str, int]:
    existing = {
        str(r[0])
        for r in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'").fetchall()
    }
    counts: Dict[str, int] = {}
    for table, _label in ALL_BACKUP_TABLES:
        if table in existing:
            counts[table] = int(conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0])
        else:
            counts[table] = 0
    if "leads" in existing:
        counts["leads_active"] = int(
            conn.execute("SELECT COUNT(*) FROM leads WHERE deleted_at = ''").fetchone()[0]
        )
        counts["leads_trash"] = int(
            conn.execute("SELECT COUNT(*) FROM leads WHERE deleted_at != ''").fetchone()[0]
        )
    else:
        counts["leads_active"] = 0
        counts["leads_trash"] = 0
    return counts


# ============================================================
# 1. SQLite 在线全库备份与完整恢复
# ============================================================


def create_sqlite_backup_bytes(db_path: Path) -> Tuple[bytes, Dict[str, Any]]:
    """使用 SQLite 在线备份 API 生成完整一致的 .db 备份，并做 integrity_check。"""
    from .service import ServiceError

    if not db_path.exists():
        raise ServiceError("数据库文件不存在，无法备份")
    with tempfile.TemporaryDirectory(prefix="radar-sqlite-bak-") as tmpdir:
        out_path = Path(tmpdir) / "backup.db"
        src = sqlite3.connect(str(db_path), timeout=30)
        dst = sqlite3.connect(str(out_path))
        try:
            src.backup(dst)
            dst.execute("PRAGMA journal_mode = DELETE")
            dst.commit()
            integrity = str(dst.execute("PRAGMA integrity_check").fetchone()[0])
            if integrity.lower() != "ok":
                raise ServiceError(f"备份完整性校验失败：{integrity}")
            counts = _table_counts(dst)
        finally:
            dst.close()
            src.close()
        raw = out_path.read_bytes()
    return raw, {
        "integrity": "ok",
        "size_bytes": len(raw),
        "counts": counts,
        "tables": [
            {"table": t, "label": lbl, "count": counts.get(t, 0)}
            for t, lbl in ALL_BACKUP_TABLES
        ],
    }


def _validate_sqlite_backup_file(backup_path: Path) -> Tuple[str, Dict[str, int]]:
    from .service import ServiceError

    conn: Optional[sqlite3.Connection] = None
    try:
        conn = sqlite3.connect(str(backup_path), timeout=15)
        conn.execute("PRAGMA query_only = ON")
        integrity_row = conn.execute("PRAGMA integrity_check").fetchone()
        integrity = str(integrity_row[0]) if integrity_row else ""
        if integrity.lower() != "ok":
            raise ServiceError(f"备份文件完整性校验未通过：{integrity or '未知错误'}")
        existing_tables = {
            str(r[0])
            for r in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'").fetchall()
        }
        missing = [t for t in CORE_BACKUP_TABLES if t not in existing_tables]
        if missing:
            raise ServiceError(f"不是有效的单招线索雷达全库备份（缺少核心数据表：{', '.join(missing)}）")
        counts = _table_counts(conn)
        return integrity, counts
    except ServiceError:
        raise
    except sqlite3.DatabaseError as exc:
        raise ServiceError(f"备份文件无法作为 SQLite 数据库打开：{exc}")
    finally:
        if conn is not None:
            conn.close()


def inspect_sqlite_backup_bytes(raw_bytes: bytes, current_db_path: Path) -> Dict[str, Any]:
    """校验上传的 SQLite 备份文件并返回与当前库的逐表记录数对比（只读，不修改当前库）。"""
    from .service import ServiceError

    if not raw_bytes:
        raise ServiceError("上传的备份文件为空")
    if len(raw_bytes) > MAX_BACKUP_BYTES:
        raise ServiceError("备份文件过大（上限 64 MB）")
    if not raw_bytes.startswith(SQLITE_HEADER_MAGIC):
        raise ServiceError("文件格式无效：请上传从本系统导出的 SQLite (.db) 全库备份文件")

    with tempfile.TemporaryDirectory(prefix="radar-sqlite-inspect-") as tmpdir:
        tmp_path = Path(tmpdir) / "uploaded.db"
        tmp_path.write_bytes(raw_bytes)
        integrity, backup_counts = _validate_sqlite_backup_file(tmp_path)

    with db.session() as cur_conn:
        current_counts = _table_counts(cur_conn)

    tables = [
        {
            "table": t,
            "label": lbl,
            "backup_count": backup_counts.get(t, 0),
            "current_count": current_counts.get(t, 0),
        }
        for t, lbl in ALL_BACKUP_TABLES
    ]
    return {
        "ok": True,
        "integrity": integrity,
        "size_bytes": len(raw_bytes),
        "backup_counts": backup_counts,
        "current_counts": current_counts,
        "tables": tables,
    }


def restore_sqlite_backup_bytes(raw_bytes: bytes, current_db_path: Path) -> Dict[str, Any]:
    """校验并安全恢复 SQLite 全库备份：先自动为当前库保留安全回滚快照，再在线覆盖恢复并执行迁移与完整性检查。"""
    from .service import ServiceError

    preview = inspect_sqlite_backup_bytes(raw_bytes, current_db_path)

    ts = datetime.now().astimezone().strftime("%Y%m%d-%H%M%S")
    safety_backup_path = current_db_path.parent / f"{current_db_path.name}.pre-restore-{ts}.bak"

    # 1) 为当前库保留自动安全快照
    if current_db_path.exists():
        cur_src = sqlite3.connect(str(current_db_path), timeout=30)
        cur_bak = sqlite3.connect(str(safety_backup_path))
        try:
            cur_src.backup(cur_bak)
            cur_bak.commit()
        finally:
            cur_bak.close()
            cur_src.close()

    # 2) 使用 SQLite backup API 将校验通过的备份库完整写入目标库
    with tempfile.TemporaryDirectory(prefix="radar-sqlite-restore-") as tmpdir:
        src_path = Path(tmpdir) / "restore_src.db"
        src_path.write_bytes(raw_bytes)
        src_conn = sqlite3.connect(str(src_path), timeout=30)
        dst_conn = sqlite3.connect(str(current_db_path), timeout=30)
        try:
            dst_conn.execute("PRAGMA busy_timeout = 30000")
            src_conn.backup(dst_conn)
            dst_conn.commit()
        except Exception as exc:
            raise ServiceError(f"恢复数据库失败：{exc}")
        finally:
            dst_conn.close()
            src_conn.close()

    # 3) 兼容旧版备份的表结构迁移兜底 + WAL 落盘 + 完整性验证
    db.init_db()
    wal = db.checkpoint_wal(current_db_path)
    with db.session() as conn:
        integrity = str(conn.execute("PRAGMA integrity_check").fetchone()[0])
        if integrity.lower() != "ok":
            raise ServiceError(f"恢复后完整性校验异常：{integrity}")
        restored_counts = _table_counts(conn)

    return {
        "ok": True,
        "integrity": integrity,
        "wal_checkpoint": wal,
        "safety_backup_name": safety_backup_path.name,
        "restored_counts": restored_counts,
        "previous_counts": preview["current_counts"],
        "tables": [
            {
                "table": t,
                "label": lbl,
                "restored_count": restored_counts.get(t, 0),
                "previous_count": preview["current_counts"].get(t, 0),
            }
            for t, lbl in ALL_BACKUP_TABLES
        ],
    }


# ============================================================
# 2. Excel / CSV 跟进结果回填（按稳定线索 ID，预览冲突，保留原备注与历史）
# ============================================================

STATUS_TEXT_TO_KEY: Dict[str, str] = {
    "new": "new",
    "待跟进": "new",
    "未跟进": "new",
    "contacted": "contacted",
    "已联系": "contacted",
    "following": "following",
    "跟进中": "following",
    "持续跟进": "following",
    "converted": "converted",
    "已转化": "converted",
    "已报名": "converted",
    "报名成功": "converted",
    "invalid": "invalid",
    "无效": "invalid",
    "无效线索": "invalid",
}

STATUS_ORDER_RANK: Dict[str, int] = {
    "new": 0,
    "contacted": 1,
    "following": 2,
    "converted": 3,
    "invalid": -1,
}

DM_TEXT_TO_KEY: Dict[str, str] = {
    "open": "open",
    "可私信": "open",
    "确认可私信": "open",
    "restricted": "restricted",
    "关私信": "restricted",
    "关私信/受限": "restricted",
    "关私信/需互关": "restricted",
    "私信受限": "restricted",
    "unknown": "unknown",
    "未检测": "unknown",
}

BACKFILL_HEADER_ALIASES: Dict[str, Tuple[str, ...]] = {
    "lead_id": ("线索id", "lead_id", "id", "线索编号"),
    "nickname": ("昵称", "用户昵称", "nickname"),
    "status": ("跟进状态", "状态", "status"),
    "next_follow_at": ("下次回访", "下一次回访", "回访时间", "next_follow_at"),
    "dm_status": ("私信状态", "dm_status"),
    "valid_consult": ("有效咨询", "是否有效咨询", "咨询有效性"),
    "invalid_reason": ("无效原因", "未转化原因", "放弃原因"),
    "enroll_result": ("报名结果", "转化结果", "意向结果"),
    "note": ("跟进备注", "备注", "note", "回填备注", "新备注"),
    "phones": ("手机号", "电话", "手机", "phone", "phones"),
    "wechat": ("微信号", "微信", "wechat"),
    "qq": ("qq", "qq号"),
}


def _col_letters_to_index(ref: str) -> int:
    letters = "".join(ch for ch in ref if ch.isalpha()).upper()
    idx = 0
    for ch in letters:
        idx = idx * 26 + (ord(ch) - ord("A") + 1)
    return max(0, idx - 1)


def _read_xlsx_rows(raw_bytes: bytes) -> List[List[str]]:
    from .service import ServiceError

    try:
        with zipfile.ZipFile(io.BytesIO(raw_bytes)) as zf:
            names = set(zf.namelist())
            shared_strings: List[str] = []
            if "xl/sharedStrings.xml" in names:
                ss_root = ET.fromstring(zf.read("xl/sharedStrings.xml"))
                for si in ss_root.iter():
                    if si.tag.endswith("}si") or si.tag == "si":
                        shared_strings.append("".join(t.text or "" for t in si.iter() if t.tag.endswith("}t") or t.tag == "t"))

            # 优先读第一个工作表 sheet1.xml
            sheet_path = "xl/worksheets/sheet1.xml"
            if sheet_path not in names:
                candidates = sorted(n for n in names if n.startswith("xl/worksheets/sheet") and n.endswith(".xml"))
                if not candidates:
                    raise ServiceError("Excel 文件中未找到工作表")
                sheet_path = candidates[0]

            root = ET.fromstring(zf.read(sheet_path))
            rows: List[List[str]] = []
            for row_el in root.iter():
                if not (row_el.tag.endswith("}row") or row_el.tag == "row"):
                    continue
                cells: Dict[int, str] = {}
                next_col = 0
                for c_el in row_el:
                    if not (c_el.tag.endswith("}c") or c_el.tag == "c"):
                        continue
                    ref = c_el.attrib.get("r", "")
                    col_idx = _col_letters_to_index(ref) if ref else next_col
                    next_col = col_idx + 1
                    cell_type = c_el.attrib.get("t", "")
                    val = ""
                    if cell_type == "inlineStr":
                        val = "".join(t.text or "" for t in c_el.iter() if t.tag.endswith("}t") or t.tag == "t")
                    elif cell_type == "s":
                        v_el = next((el for el in c_el if el.tag.endswith("}v") or el.tag == "v"), None)
                        if v_el is not None and v_el.text is not None:
                            try:
                                val = shared_strings[int(v_el.text)]
                            except (ValueError, IndexError):
                                val = v_el.text
                    else:
                        v_el = next((el for el in c_el if el.tag.endswith("}v") or el.tag == "v"), None)
                        if v_el is not None and v_el.text is not None:
                            val = v_el.text
                    cells[col_idx] = str(val).strip()
                if cells:
                    max_idx = max(cells.keys())
                    row_vals = [cells.get(i, "") for i in range(max_idx + 1)]
                    if any(cell != "" for cell in row_vals):
                        rows.append(row_vals)
            return rows
    except ServiceError:
        raise
    except (zipfile.BadZipFile, ET.ParseError, KeyError) as exc:
        raise ServiceError(f"Excel (.xlsx) 解析失败，请确认文件未损坏且为标准 .xlsx 格式：{exc}")


def _read_csv_rows(raw_bytes: bytes) -> List[List[str]]:
    from .service import ServiceError

    text = ""
    for enc in ("utf-8-sig", "utf-8", "gb18030"):
        try:
            text = raw_bytes.decode(enc)
            break
        except UnicodeDecodeError:
            continue
    if not text:
        raise ServiceError("CSV 文件编码无法识别，请另存为 UTF-8 CSV 后重试")
    reader = csv.reader(io.StringIO(text))
    return [[str(c).strip() for c in row] for row in reader if any(str(c).strip() for c in row)]


def _parse_backfill_table(
    *,
    filename: str = "",
    raw_bytes: Optional[bytes] = None,
    csv_text: Optional[str] = None,
) -> Tuple[List[str], List[Dict[str, str]]]:
    from .service import ServiceError

    if raw_bytes is not None:
        if len(raw_bytes) > MAX_BACKFILL_BYTES:
            raise ServiceError("上传表格过大（上限 16 MB）")
        is_xlsx = filename.lower().endswith(".xlsx") or raw_bytes[:2] == b"PK"
        matrix = _read_xlsx_rows(raw_bytes) if is_xlsx else _read_csv_rows(raw_bytes)
    elif csv_text is not None:
        matrix = _read_csv_rows(csv_text.encode("utf-8"))
    else:
        raise ServiceError("请上传 Excel (.xlsx) 或 CSV 文件")

    if len(matrix) < 2:
        raise ServiceError("表格中至少需要包含表头行和 1 条数据行")

    headers = [str(h).strip() for h in matrix[0]]
    col_map: Dict[str, int] = {}
    for idx, hdr in enumerate(headers):
        norm = hdr.lower().replace(" ", "")
        for field, aliases in BACKFILL_HEADER_ALIASES.items():
            if field not in col_map and norm in aliases:
                col_map[field] = idx
                break

    if "lead_id" not in col_map:
        raise ServiceError("表头缺少必填列「线索ID」（建议直接从本系统导出 Excel/CSV 后编辑回传）")

    records: List[Dict[str, str]] = []
    for row_num, row in enumerate(matrix[1:], start=2):
        rec: Dict[str, str] = {"_row": str(row_num)}
        for field, col_idx in col_map.items():
            rec[field] = row[col_idx].strip() if col_idx < len(row) else ""
        if not any(v for k, v in rec.items() if k != "_row"):
            continue
        records.append(rec)
    return headers, records


def _parse_next_follow_value(raw: str) -> Tuple[str, Optional[str]]:
    val = str(raw or "").strip()
    if not val:
        return "", None
    # 兼容 YYYY/MM/DD 和 Excel 日期序列
    normalized = val.replace("/", "-")
    m = re.match(r"^(\d{4}-\d{1,2}-\d{1,2})(?:[ T](\d{1,2}:\d{2}))?", normalized)
    if m:
        date_part = m.group(1)
        time_part = m.group(2)
        parts = date_part.split("-")
        try:
            dt_str = f"{int(parts[0]):04d}-{int(parts[1]):02d}-{int(parts[2]):02d}"
            datetime.strptime(dt_str, "%Y-%m-%d")
            return (f"{dt_str} {time_part}" if time_part else dt_str), None
        except ValueError:
            return "", f"无效回访日期：{val}"
    return "", f"回访日期格式无效（应为 YYYY-MM-DD）：{val}"


def _split_contacts_cell(raw: str) -> List[str]:
    if not raw:
        return []
    return [tok.strip() for tok in re.split(r"[/,，;；|\s]+", raw) if tok.strip()]


def _compose_structured_backfill_note(rec: Dict[str, str], existing_note: str) -> Tuple[str, str, bool]:
    """返回 (incoming_addition, merged_note, has_note_conflict)。
    默认严格保留原有备注，追加本次结构化回填内容与新备注。
    """
    existing = str(existing_note or "").strip()
    incoming_raw_note = str(rec.get("note") or "").strip()

    structured_parts: List[str] = []
    if rec.get("valid_consult"):
        structured_parts.append(f"有效咨询:{rec['valid_consult']}")
    if rec.get("invalid_reason"):
        structured_parts.append(f"无效原因:{rec['invalid_reason']}")
    if rec.get("enroll_result"):
        structured_parts.append(f"报名结果:{rec['enroll_result']}")

    note_differs = False
    extra_note_text = ""
    if incoming_raw_note:
        if not existing:
            extra_note_text = incoming_raw_note
        elif incoming_raw_note == existing:
            # 表格里保留了导出时的原备注，无新增
            extra_note_text = ""
        elif incoming_raw_note.startswith(existing):
            extra_note_text = incoming_raw_note[len(existing):].lstrip(" ；;|\n·")
        else:
            note_differs = True
            extra_note_text = incoming_raw_note

    additions: List[str] = []
    if structured_parts:
        additions.append(" / ".join(structured_parts))
    if extra_note_text:
        additions.append(extra_note_text)

    if not additions:
        return "", existing, False

    stamp = datetime.now().astimezone().strftime("%m-%d")
    addition_str = "；".join(additions)
    if existing:
        merged = f"{existing}\n[回填 {stamp}] {addition_str}"
    else:
        merged = addition_str if not structured_parts else f"[回填 {stamp}] {addition_str}"
    return addition_str, merged[:1000], note_differs


def preview_backfill_leads(
    conn: sqlite3.Connection,
    *,
    filename: str = "",
    raw_bytes: Optional[bytes] = None,
    csv_text: Optional[str] = None,
    note_mode: str = "append",
    skip_nickname_mismatch: bool = True,
) -> Dict[str, Any]:
    """预览按线索 ID 回填跟进结果的变更与冲突，不写数据库。"""
    from .service import DM_STATUS_LABELS, STATUS_LABELS, _parse_json

    headers, records = _parse_backfill_table(filename=filename, raw_bytes=raw_bytes, csv_text=csv_text)
    seen_ids: Dict[int, int] = {}
    items: List[Dict[str, Any]] = []
    summary = {
        "total_rows": len(records),
        "updatable": 0,
        "unchanged": 0,
        "conflict_rows": 0,
        "skipped_errors": 0,
    }

    for rec in records:
        row_num = int(rec["_row"])
        raw_id = str(rec.get("lead_id") or "").strip()
        # 兼容 Excel 把整数写成 "12.0"
        if re.fullmatch(r"\d+\.0+", raw_id):
            raw_id = raw_id.split(".", 1)[0]
        if not raw_id.isdigit() or int(raw_id) <= 0:
            summary["skipped_errors"] += 1
            items.append({
                "row": row_num,
                "lead_id": None,
                "nickname": rec.get("nickname", ""),
                "action": "error",
                "conflicts": [{"type": "invalid_id", "level": "error", "message": f"线索ID无效：{raw_id or '空'}"}],
                "changes": [],
            })
            continue

        lead_id = int(raw_id)
        conflicts: List[Dict[str, str]] = []
        if lead_id in seen_ids:
            conflicts.append({
                "type": "duplicate_id",
                "level": "warning",
                "message": f"文件内重复出现线索ID #{lead_id}（前次在第 {seen_ids[lead_id]} 行）",
            })
        seen_ids[lead_id] = row_num

        lead = conn.execute("SELECT * FROM leads WHERE id = ?", (lead_id,)).fetchone()
        if lead is None:
            summary["skipped_errors"] += 1
            items.append({
                "row": row_num,
                "lead_id": lead_id,
                "nickname": rec.get("nickname", ""),
                "action": "error",
                "conflicts": [{"type": "not_found", "level": "error", "message": f"库中不存在线索 #{lead_id}"}],
                "changes": [],
            })
            continue

        db_nick = str(lead["nickname"] or "")
        if str(lead["deleted_at"] or "") != "":
            summary["skipped_errors"] += 1
            items.append({
                "row": row_num,
                "lead_id": lead_id,
                "nickname": db_nick,
                "action": "error",
                "conflicts": [{"type": "in_trash", "level": "error", "message": "该线索当前在回收站，请先恢复后再回填"}],
                "changes": [],
            })
            continue

        sheet_nick = str(rec.get("nickname") or "").strip()
        nick_mismatch = bool(sheet_nick and db_nick and sheet_nick != db_nick)
        if nick_mismatch:
            conflicts.append({
                "type": "nickname_mismatch",
                "level": "error" if skip_nickname_mismatch else "warning",
                "message": f"昵称不一致（表格「{sheet_nick}」≠ 库内「{db_nick}」）",
            })
            if skip_nickname_mismatch:
                summary["conflict_rows"] += 1
                summary["skipped_errors"] += 1
                items.append({
                    "row": row_num,
                    "lead_id": lead_id,
                    "nickname": db_nick,
                    "sheet_nickname": sheet_nick,
                    "action": "skip_conflict",
                    "conflicts": conflicts,
                    "changes": [],
                })
                continue

        changes: List[Dict[str, str]] = []
        updates: Dict[str, Any] = {}

        # 1) 跟进状态
        raw_status = str(rec.get("status") or "").strip()
        if raw_status:
            mapped_status = STATUS_TEXT_TO_KEY.get(raw_status.lower()) or STATUS_TEXT_TO_KEY.get(raw_status)
            if not mapped_status:
                conflicts.append({
                    "type": "invalid_status",
                    "level": "warning",
                    "message": f"未识别的跟进状态「{raw_status}」，已忽略该字段",
                })
            elif mapped_status != str(lead["status"] or "new"):
                old_st = str(lead["status"] or "new")
                old_rank = STATUS_ORDER_RANK.get(old_st, 0)
                new_rank = STATUS_ORDER_RANK.get(mapped_status, 0)
                if old_st == "converted" and mapped_status != "converted":
                    conflicts.append({
                        "type": "status_downgrade",
                        "level": "warning",
                        "message": f"状态从「{STATUS_LABELS.get(old_st, old_st)}」回退为「{STATUS_LABELS.get(mapped_status, mapped_status)}」",
                    })
                elif old_rank > 0 and new_rank == 0:
                    conflicts.append({
                        "type": "status_downgrade",
                        "level": "warning",
                        "message": f"状态从「{STATUS_LABELS.get(old_st, old_st)}」重置为「待跟进」",
                    })
                updates["status"] = mapped_status
                changes.append({
                    "field": "跟进状态",
                    "before": STATUS_LABELS.get(old_st, old_st),
                    "after": STATUS_LABELS.get(mapped_status, mapped_status),
                })

        # 2) 下次回访
        raw_next_follow = str(rec.get("next_follow_at") or "").strip()
        if raw_next_follow:
            parsed_nf, nf_err = _parse_next_follow_value(raw_next_follow)
            if nf_err:
                conflicts.append({"type": "invalid_date", "level": "warning", "message": nf_err})
            elif parsed_nf != str(lead["next_follow_at"] or ""):
                updates["next_follow_at"] = parsed_nf
                changes.append({
                    "field": "下次回访",
                    "before": str(lead["next_follow_at"] or "—"),
                    "after": parsed_nf,
                })

        # 3) 私信状态
        raw_dm = str(rec.get("dm_status") or "").strip()
        if raw_dm:
            mapped_dm = DM_TEXT_TO_KEY.get(raw_dm.lower()) or DM_TEXT_TO_KEY.get(raw_dm)
            if mapped_dm and mapped_dm != str(lead["dm_status"] or "unknown"):
                updates["dm_status"] = mapped_dm
                changes.append({
                    "field": "私信状态",
                    "before": DM_STATUS_LABELS.get(str(lead["dm_status"] or "unknown"), "未检测"),
                    "after": DM_STATUS_LABELS.get(mapped_dm, mapped_dm),
                })

        # 4) 备注与结构化字段（有效咨询/无效原因/报名结果），默认保留原备注并追加
        existing_note = str(lead["note"] or "")
        addition_str, merged_note, note_differs = _compose_structured_backfill_note(rec, existing_note)
        if note_differs:
            conflicts.append({
                "type": "note_conflict",
                "level": "warning",
                "message": "表格备注与库内原有备注不同，将保留原有备注并在末尾追加",
            })
        if addition_str:
            final_note = merged_note if note_mode != "overwrite" else str(rec.get("note") or addition_str)[:1000]
            if final_note != existing_note:
                updates["note"] = final_note
                updates["_note_addition"] = addition_str
                changes.append({
                    "field": "跟进备注",
                    "before": existing_note or "（空）",
                    "after": f"保留原备注并追加：{addition_str}" if (existing_note and note_mode != "overwrite") else final_note,
                })

        # 5) 联系方式补录（仅增量合并，不删原有联系方式）
        cur_manual = _parse_json(lead["manual_contact_json"], {"phones": [], "wechat": [], "qq": []})
        cur_auto = _parse_json(lead["contact_json"], {"phones": [], "wechat": [], "qq": []})
        merged_manual = {
            "phones": list(cur_manual.get("phones") or []),
            "wechat": list(cur_manual.get("wechat") or []),
            "qq": list(cur_manual.get("qq") or []),
        }
        contact_added: List[str] = []
        for ckey, clabel in (("phones", "手机"), ("wechat", "微信"), ("qq", "QQ")):
            existing_set = set(merged_manual[ckey]) | set(cur_auto.get(ckey) or [])
            for tok in _split_contacts_cell(rec.get(ckey, "")):
                if tok not in existing_set:
                    merged_manual[ckey].append(tok)
                    existing_set.add(tok)
                    contact_added.append(f"{clabel}:{tok}")
        if contact_added:
            updates["manual_contact"] = merged_manual
            changes.append({
                "field": "联系方式",
                "before": "保留原有",
                "after": "新增 " + " / ".join(contact_added),
            })

        if conflicts:
            summary["conflict_rows"] += 1
        if changes:
            summary["updatable"] += 1
            action = "update"
        else:
            summary["unchanged"] += 1
            action = "unchanged"

        items.append({
            "row": row_num,
            "lead_id": lead_id,
            "nickname": db_nick,
            "action": action,
            "conflicts": conflicts,
            "changes": changes,
            "_updates": updates,
        })

    return {
        "ok": True,
        "headers": headers,
        "note_mode": note_mode,
        "skip_nickname_mismatch": skip_nickname_mismatch,
        "summary": summary,
        "items": [
            {k: v for k, v in it.items() if k != "_updates"}
            for it in items
        ],
        "_internal_items": items,
    }


def apply_backfill_leads(
    conn: sqlite3.Connection,
    *,
    filename: str = "",
    raw_bytes: Optional[bytes] = None,
    csv_text: Optional[str] = None,
    note_mode: str = "append",
    skip_nickname_mismatch: bool = True,
) -> Dict[str, Any]:
    """执行按线索 ID 回填跟进结果：保留原有备注与全部历史 follow_logs，并写入本次回填审计记录。"""
    from .service import DM_STATUS_LABELS, STATUS_LABELS, _dumps, _parse_json

    preview = preview_backfill_leads(
        conn,
        filename=filename,
        raw_bytes=raw_bytes,
        csv_text=csv_text,
        note_mode=note_mode,
        skip_nickname_mismatch=skip_nickname_mismatch,
    )
    now_ts = _now_iso()
    updated = 0
    unchanged = 0
    skipped = 0
    applied_ids: List[int] = []

    for item in preview["_internal_items"]:
        action = item["action"]
        if action != "update":
            if action == "unchanged":
                unchanged += 1
            else:
                skipped += 1
            continue

        lead_id = int(item["lead_id"])
        ups: Dict[str, Any] = item.get("_updates") or {}
        lead = conn.execute("SELECT * FROM leads WHERE id = ? AND deleted_at = ''", (lead_id,)).fetchone()
        if not lead:
            skipped += 1
            continue

        sql_sets: List[str] = []
        sql_params: List[Any] = []
        log_parts: List[str] = []

        old_status = str(lead["status"] or "new")
        new_status = old_status
        if "status" in ups:
            new_status = str(ups["status"])
            sql_sets.append("status = ?")
            sql_params.append(new_status)
            log_parts.append(f"状态：{STATUS_LABELS.get(old_status, old_status)} → {STATUS_LABELS.get(new_status, new_status)}")

        if "next_follow_at" in ups:
            sql_sets.append("next_follow_at = ?")
            sql_params.append(ups["next_follow_at"])
            log_parts.append(f"下次回访：{ups['next_follow_at']}")

        if "dm_status" in ups:
            new_dm = str(ups["dm_status"])
            dm_src = "" if new_dm == "unknown" else "manual"
            dm_note = "表格回填标记" if new_dm != "unknown" else ""
            sql_sets.extend(["dm_status = ?", "dm_status_source = ?", "dm_status_note = ?"])
            sql_params.extend([new_dm, dm_src, dm_note])
            log_parts.append(f"私信：{DM_STATUS_LABELS.get(new_dm, new_dm)}")

        if "note" in ups:
            sql_sets.append("note = ?")
            sql_params.append(ups["note"])
            log_parts.append(f"备注：{ups.get('_note_addition') or ups['note']}")

        if "manual_contact" in ups:
            from .scoring import merge_contacts
            merged_manual = ups["manual_contact"]
            auto_c = _parse_json(lead["contact_json"], {"phones": [], "wechat": [], "qq": []})
            merged_all = merge_contacts([auto_c, merged_manual])
            has_any = any(bool(merged_all.get(k)) for k in ("phones", "wechat", "qq"))
            sql_sets.extend(["manual_contact_json = ?", "contact_json = ?", "has_contact = ?"])
            sql_params.extend([_dumps(merged_manual), _dumps(merged_all), 1 if has_any else 0])
            log_parts.append("补充联系方式")

        if not sql_sets:
            unchanged += 1
            continue

        sql_sets.append("updated_at = ?")
        sql_params.append(now_ts)
        sql_params.append(lead_id)
        conn.execute(f"UPDATE leads SET {', '.join(sql_sets)} WHERE id = ?", sql_params)

        conn.execute(
            "INSERT INTO follow_logs("
            "lead_id, action_type, status_from, status_to, source, content, created_at"
            ") VALUES (?, 'excel_backfill', ?, ?, 'backfill', ?, ?)",
            (
                lead_id,
                old_status,
                new_status,
                "表格回填：" + "；".join(log_parts),
                now_ts,
            ),
        )
        updated += 1
        applied_ids.append(lead_id)

    return {
        "ok": True,
        "updated": updated,
        "unchanged": unchanged,
        "skipped": skipped,
        "applied_ids": applied_ids,
        "summary": preview["summary"],
    }


# ============================================================
# 3. 转化排行与漏斗分析
# ============================================================


def _pct(num: int, den: int) -> Optional[float]:
    if den <= 0:
        return None
    return round((num / den) * 100.0, 1)


def compute_conversion_rankings(
    conn: sqlite3.Connection,
    scope_sql: str,
    scope_params: List[Any],
    settings: Dict[str, Any],
    *,
    blind: bool = False,
) -> Dict[str, Any]:
    """按当前在库范围统计转化漏斗及多维度转化排行（关键词、平台渠道、意向等级、专业群、14日趋势）。"""
    from .scoring import parse_school_profile
    from .service import PLATFORM_LABELS, VALID_PLATFORMS, _parse_json

    rows = conn.execute(
        "SELECT l.id, COALESCE(NULLIF(l.platform, ''), 'douyin') AS platform, "
        "l.grade, l.status, l.source_keyword, l.matched_majors_json, "
        "l.exported_at, l.first_seen, l.updated_at, l.is_noise, l.is_creator "
        f"FROM leads l WHERE {scope_sql}",
        scope_params,
    ).fetchall()

    total = len(rows)
    exported = 0
    followed = 0
    effective = 0
    converted = 0
    invalid = 0

    plat_agg: Dict[str, Dict[str, int]] = {
        p: {"total": 0, "high_intent": 0, "followed": 0, "effective": 0, "converted": 0, "invalid": 0}
        for p in VALID_PLATFORMS
    }
    kw_agg: Dict[str, Dict[str, int]] = {}
    grade_agg: Dict[str, Dict[str, int]] = {
        g: {"total": 0, "followed": 0, "effective": 0, "converted": 0, "invalid": 0}
        for g in ("S", "A", "B", "C")
    }
    school_profile = parse_school_profile(settings)
    major_agg: Dict[str, Dict[str, int]] = {
        m: {"total": 0, "followed": 0, "effective": 0, "converted": 0, "invalid": 0}
        for m in school_profile["major_names"]
    }

    local_now = datetime.now().astimezone()
    trend_days = [
        (local_now - timedelta(days=offset)).strftime("%Y-%m-%d")
        for offset in range(13, -1, -1)
    ]
    trend_map: Dict[str, Dict[str, int]] = {
        d: {"new_leads": 0, "converted": 0} for d in trend_days
    }

    for r in rows:
        st = str(r["status"] or "new")
        gr = str(r["grade"] or "C")
        plat = str(r["platform"] or "douyin")
        if plat not in plat_agg:
            plat_agg[plat] = {"total": 0, "high_intent": 0, "followed": 0, "effective": 0, "converted": 0, "invalid": 0}
        is_exp = bool(str(r["exported_at"] or ""))
        is_followed = st != "new"
        is_effective = st in ("contacted", "following", "converted")
        is_converted = st == "converted"
        is_invalid = st == "invalid"
        is_hi = gr in ("S", "A")

        if is_exp:
            exported += 1
        if is_followed:
            followed += 1
        if is_effective:
            effective += 1
        if is_converted:
            converted += 1
        if is_invalid:
            invalid += 1

        # 平台维度
        pa = plat_agg[plat]
        pa["total"] += 1
        if is_hi:
            pa["high_intent"] += 1
        if is_followed:
            pa["followed"] += 1
        if is_effective:
            pa["effective"] += 1
        if is_converted:
            pa["converted"] += 1
        if is_invalid:
            pa["invalid"] += 1

        # 关键词维度
        kw = str(r["source_keyword"] or "").strip()
        if kw:
            ka = kw_agg.setdefault(
                kw, {"total": 0, "high_intent": 0, "followed": 0, "effective": 0, "converted": 0, "invalid": 0}
            )
            ka["total"] += 1
            if is_hi:
                ka["high_intent"] += 1
            if is_followed:
                ka["followed"] += 1
            if is_effective:
                ka["effective"] += 1
            if is_converted:
                ka["converted"] += 1
            if is_invalid:
                ka["invalid"] += 1

        # 意向等级维度
        if gr in grade_agg:
            ga = grade_agg[gr]
            ga["total"] += 1
            if is_followed:
                ga["followed"] += 1
            if is_effective:
                ga["effective"] += 1
            if is_converted:
                ga["converted"] += 1
            if is_invalid:
                ga["invalid"] += 1

        # 专业群维度（排除水评/机构号）
        if not int(r["is_noise"] or 0) and not int(r["is_creator"] or 0):
            for mname in _parse_json(r["matched_majors_json"], []):
                if not mname:
                    continue
                ma = major_agg.setdefault(
                    str(mname), {"total": 0, "followed": 0, "effective": 0, "converted": 0, "invalid": 0}
                )
                ma["total"] += 1
                if is_followed:
                    ma["followed"] += 1
                if is_effective:
                    ma["effective"] += 1
                if is_converted:
                    ma["converted"] += 1
                if is_invalid:
                    ma["invalid"] += 1

        # 14日新增趋势
        fs = str(r["first_seen"] or "")
        if fs:
            try:
                dt = datetime.fromisoformat(fs.replace("Z", "+00:00"))
                if dt.tzinfo is None:
                    dt = dt.replace(tzinfo=timezone.utc)
                day_key = dt.astimezone().strftime("%Y-%m-%d")
                if day_key in trend_map:
                    trend_map[day_key]["new_leads"] += 1
            except ValueError:
                pass

    # 14日转化趋势：优先按 follow_logs 中 status_to='converted' 的日期统计
    conv_log_rows = conn.execute(
        "SELECT fl.lead_id, MIN(fl.created_at) AS conv_at "
        "FROM follow_logs fl JOIN leads l ON l.id = fl.lead_id "
        f"WHERE {scope_sql} AND l.status = 'converted' AND fl.status_to = 'converted' "
        "GROUP BY fl.lead_id",
        scope_params,
    ).fetchall()
    logged_conv_ids = set()
    for crow in conv_log_rows:
        logged_conv_ids.add(int(crow["lead_id"]))
        ts_val = str(crow["conv_at"] or "")
        try:
            dt = datetime.fromisoformat(ts_val.replace("Z", "+00:00"))
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=timezone.utc)
            day_key = dt.astimezone().strftime("%Y-%m-%d")
            if day_key in trend_map:
                trend_map[day_key]["converted"] += 1
        except ValueError:
            pass
    for r in rows:
        if str(r["status"] or "") == "converted" and int(r["id"]) not in logged_conv_ids:
            ts_val = str(r["updated_at"] or "")
            try:
                dt = datetime.fromisoformat(ts_val.replace("Z", "+00:00"))
                if dt.tzinfo is None:
                    dt = dt.replace(tzinfo=timezone.utc)
                day_key = dt.astimezone().strftime("%Y-%m-%d")
                if day_key in trend_map:
                    trend_map[day_key]["converted"] += 1
            except ValueError:
                pass

    by_platform = []
    for p, stat in plat_agg.items():
        row_obj: Dict[str, Any] = {
            "platform": p,
            "label": PLATFORM_LABELS.get(p, p),
            "total": stat["total"],
            "followed": stat["followed"],
            "effective": stat["effective"],
            "converted": stat["converted"],
            "invalid": stat["invalid"],
            "follow_rate": _pct(stat["followed"], stat["total"]),
            "conversion_rate": _pct(stat["converted"], stat["total"]),
            "follow_to_convert_rate": _pct(stat["converted"], stat["followed"]),
        }
        if not blind:
            row_obj["high_intent"] = stat["high_intent"]
            row_obj["high_intent_rate"] = _pct(stat["high_intent"], stat["total"])
        by_platform.append(row_obj)
    by_platform.sort(key=lambda x: (-x["converted"], -x["effective"], -x["followed"], -x["total"], x["platform"]))

    by_keyword = []
    for kw, stat in kw_agg.items():
        row_obj = {
            "keyword": kw,
            "total": stat["total"],
            "followed": stat["followed"],
            "effective": stat["effective"],
            "converted": stat["converted"],
            "invalid": stat["invalid"],
            "follow_rate": _pct(stat["followed"], stat["total"]),
            "conversion_rate": _pct(stat["converted"], stat["total"]),
            "follow_to_convert_rate": _pct(stat["converted"], stat["followed"]),
        }
        if not blind:
            row_obj["high_intent"] = stat["high_intent"]
            row_obj["high_intent_rate"] = _pct(stat["high_intent"], stat["total"])
        by_keyword.append(row_obj)
    by_keyword.sort(
        key=lambda x: (
            -x["converted"],
            -x["effective"],
            -x["followed"],
            -(x.get("high_intent", 0)),
            -x["total"],
            x["keyword"],
        )
    )

    by_grade = []
    if not blind:
        for g in ("S", "A", "B", "C"):
            stat = grade_agg[g]
            if g == "S" and stat["total"] == 0:
                continue
            by_grade.append({
                "grade": g,
                "total": stat["total"],
                "followed": stat["followed"],
                "effective": stat["effective"],
                "converted": stat["converted"],
                "invalid": stat["invalid"],
                "follow_rate": _pct(stat["followed"], stat["total"]),
                "conversion_rate": _pct(stat["converted"], stat["total"]),
                "follow_to_convert_rate": _pct(stat["converted"], stat["followed"]),
                "invalid_rate": _pct(stat["invalid"], stat["followed"]),
            })

    by_major = []
    if not blind:
        for major, stat in major_agg.items():
            if stat["total"] <= 0:
                continue
            by_major.append({
                "major": major,
                "total": stat["total"],
                "followed": stat["followed"],
                "effective": stat["effective"],
                "converted": stat["converted"],
                "invalid": stat["invalid"],
                "follow_rate": _pct(stat["followed"], stat["total"]),
                "conversion_rate": _pct(stat["converted"], stat["total"]),
                "follow_to_convert_rate": _pct(stat["converted"], stat["followed"]),
            })
        by_major.sort(key=lambda x: (-x["converted"], -x["effective"], -x["followed"], -x["total"], x["major"]))

    return {
        "funnel": {
            "total": total,
            "exported": exported,
            "followed": followed,
            "effective": effective,
            "converted": converted,
            "invalid": invalid,
            "followed_rate": _pct(followed, total),
            "effective_rate": _pct(effective, total),
            "conversion_rate": _pct(converted, total),
            "follow_to_convert_rate": _pct(converted, followed),
        },
        "by_platform": by_platform,
        "by_keyword": by_keyword[:15],
        "by_grade": by_grade,
        "by_major": by_major[:12],
        "daily_trend": [
            {"date": d, "new_leads": trend_map[d]["new_leads"], "converted": trend_map[d]["converted"]}
            for d in trend_days
        ],
    }
