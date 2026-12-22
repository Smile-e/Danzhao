# 版本变更记录（CHANGELOG）

## v1.2.0-p1-07（2026-12-22）— 第二阶段 P1-07 人工标注与评分评估归档

第二阶段 P1-07 新增独立人工标注、自动评分准确率评估、盲标模式与可复现分层随机抽样功能，完成第一轮专项返工及两项收尾修复，通过 **114 项**自动化回归测试与独立临时库浏览器并发验证。

### 核心变更

1. **独立人工标注存储与接口**
   - `app/db.py` 新增 `lead_annotations` 表（六类受约束标签 `high_intent / normal_consult / invalid / peer_org / non_target / unknown`、备注、标注人、创建时间、更新时间、递增 `revision`），线索彻底删除时级联清理，软删保留。
   - 新增 `GET/PUT/PATCH/DELETE /api/leads/<id>/annotation`；重新评分、重复采集、更新跟进状态/联系方式均不覆盖人工标注。
   - 过期低意向清理（预览与执行一致）默认保护存在人工标注的线索，返回 `annotated_protected_count`。
2. **评分准确率评估、盲标模式与分层随机抽样**
   - 新增 `GET /api/annotations/evaluation`：仅统计未删除真实线索（隔离演示数据与非目标省线索），区分已标注、有效标注（已标注 − 无法判断）、高意向精确率、自动 A 误判（“无法判断”单列，不计入误判与精确率分母）与自动 B/C 漏判。
   - 新增全链路盲标模式（`blind=1`）：列表、详情、评估、抽样与导出自动剥离自动评分/分级/画像字段，忽略自动分级筛选与评分排序，防止锚定偏差。
   - 新增 `GET/POST /api/annotations/sample`：支持按种子可复现的 B/C 分层抽样（`only_unannotated` 可选），盲标模式下自动混合 B/C 两层并隐藏分层元信息（含空样本）。
3. **前端控制台「标注评估」视图与并发保护收尾修复**
   - 线索列表新增人工标注列与按标注状态/六类标签筛选；线索详情抽屉新增独立人工标注编辑区；新增「标注评估」页面与盲标开关。
   - 修复评估页「优先复核 A 类未标注线索」与「查看全部未标注线索」跳转时强制锁定 `data_mode=real`，确保与评估口径一致（常规与盲标模式均排除演示数据）。
   - 为同一线索的连续保存与清除标注增加按线索 ID 管理的请求序号（`annotationSeqByLead` / `annotationCommittedSeqByLead`）与表单草稿变更保护（`annotationDraftSeqByLead`），丢弃乱序迟到响应且不覆盖用户在途编辑的新草稿。

### 测试与验证

- 自动化测试（独立临时库）：`./start.sh test` **114 / 114 全部通过**（原 111 项 + 新增 3 项专项回归测试）。
- 浏览器验证（独立临时库 + Playwright Headless Chrome）：验证评估页复核跳转（常规/盲标）强制 `data_mode=real`，以及同线索「在途改草稿」「连续保存乱序」「保存→清除乱序」「清除→保存乱序」全部 6 项场景通过，控制台与页面零报错。
- 实库非破坏性保持：`data/radar.db` 保留原有 **766 条线索 / 782 条评论证据 / 4 条任务记录**，未重启线上服务、未修改评分规则、未启动真实采集。

---

## v1.1.0-p0（2026-12-22）— 第一阶段 P0 优化与验收归档

第一阶段 P0 优化围绕数据准确性、防误删、操作留痕、采集可靠性与去重精度完成全面加固，并通过第三方三轮独立验收与 68 项自动化回归测试。

### 核心变更

1. **修复地域混用与口径一致**
   - `leads` 表独立存储真实 `ip_location`、`mentioned_region`、`college_region`，评分版本升级至 `v3`。
   - 湖南过滤统一严格基于真实 `ip_location`，确保线索列表、总览统计、关键词统计、CSV 与 Excel 导出口径 100% 一致。
2. **防止线索误删与回收站**
   - 过期清理严格保护包含跟进历史、回访计划（含未来回访）、备注或联系方式的线索。
   - 新增软删除回收站（`deleted_at` / `deleted_reason`）、清理预览（含受保护数与样例）、单条/批量恢复与仅限回收站的彻底删除。
   - 未知真实活跃时间线索默认禁止认定为长期未活跃；按采集时间清理作为独立选项 `include_unknown_active`（默认关闭），并在预览中明确区分依据。
3. **完善跟进操作日志**
   - `follow_logs` 新增 `action_type`、`note_from/to`、`next_follow_from/to`、`source`。
   - 完整记录单条与批量状态变更、备注新增/修改/清空、回访时间设置/修改/清除以及移入/恢复回收站。
4. **修复采集任务虚假成功与混合失败精准重试**
   - 精确区分 `completed`、`partial_success`、`no_results`、`all_filtered`、`login_expired`、`waiting_verification`、`failed`、`interrupted`、`stopped` 等终态，记录 `failure_reason`、`failed_items_json`、`parent_task_id` 及 `videos_attempted / videos_succeeded / videos_failed`。
   - 收紧零评论判定（严格数字边界、显式 `has_more` 校验与 API/页面证据冲突检测）；重构 `skipped_videos / queued_videos / processed_videos` 三态管理。
   - 新增 `POST /api/tasks/<id>/retry-failed`，支持混合失败任务分别重试失败关键词与指定失败视频，保留各视频原始关键词并排除原任务已成功视频。
5. **优化用户去重、新旧评论兼容与真实活跃时间**
   - 去重优先采用稳定平台用户 ID（`sec_uid > uid > platform_user_id > author_id > profile_url`），缺失稳定 ID 时禁止同名误合并。
   - 保存 `platform_comment_id` 与 `comment_published_at`，区分 `first_seen`、`last_collected_at`、`last_active_at`；禁止采集时间冒充真实活跃时间，缺失发布时间时保留为空并在界面/导出显示「未知」。
   - 支持历史无 ID 评论原位补全 `cid`/发布时间，增加时间逻辑校验与多候选/匿名歧义拦截；修复重复采集与重算回退 `last_collected_at` 问题并对照备份修复实库 65 条历史记录。

### 测试与数据验证

- 自动化测试（独立临时库）：`./start.sh test` **68 / 68 全部通过**。
- 实库非破坏性迁移：`data/radar.db` 保留全部 **766 条线索 / 782 条评论证据 / 4 条任务记录**，登录态完好。

---

## backup-pre-stage1-p0（`77c0783`）

- 第一阶段 P0 优化前备份基线（含前期 P0–P3 功能增强与简约风控制台 UI）。
