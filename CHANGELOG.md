# 版本变更记录（CHANGELOG）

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
