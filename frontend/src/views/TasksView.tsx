import React, { useEffect, useMemo, useRef, useState } from 'react';
import {
  Alert,
  Button,
  Checkbox,
  Input,
  InputNumber,
  Modal,
  Popconfirm,
  Progress,
  Segmented,
  Select,
  Space,
  Switch,
  Tag,
  Tooltip,
  message,
} from 'antd';
import {
  Activity,
  BookmarkPlus,
  Download,
  ExternalLink,
  Eye,
  Play,
  PlayCircle,
  Radar,
  RefreshCw,
  RotateCcw,
  Square,
  Terminal,
  Trash2,
  Video,
} from 'lucide-react';
import {
  adaptXhsUrl,
  api,
  downloadExportFile,
  fmtDateTime,
  fmtDuration,
  parseTargetVideosPreview,
  parseXhsNoteTargetsPreview,
} from '../api/client';
import type {
  KeywordItem,
  OverviewData,
  SystemInfo,
  TaskItem,
  WatchedVideoItem,
} from '../types/radar';

interface TasksViewProps {
  overview: OverviewData | null;
  system: SystemInfo | null;
  keywords: KeywordItem[];
  tasks: TaskItem[];
  onReloadTasks: () => void;
  onReloadAll: () => void;
  onViewTaskLeads: (
    taskId: number,
    scope: 'new' | 'all',
    opts: { clean: boolean; hideMismatch: boolean; hideDmRestricted?: boolean },
  ) => void;
}

const ACTIVE_STATUSES = new Set(['queued', 'running', 'stopping', 'waiting_verification']);

export const TasksView: React.FC<TasksViewProps> = ({
  overview,
  system,
  keywords,
  tasks,
  onReloadTasks,
  onReloadAll,
  onViewTaskLeads,
}) => {
  const settings = overview?.settings;
  const province = settings?.province || '湖南';

  const [platform, setPlatform] = useState<'douyin' | 'xiaohongshu'>('douyin');
  const [xhsEdition, setXhsEdition] = useState<'cn' | 'global'>('cn');
  const [taskName, setTaskName] = useState('');
  const [selectedKeywords, setSelectedKeywords] = useState<string[]>([]);
  const [extraInput, setExtraInput] = useState('');
  const [extraKeywords, setExtraKeywords] = useState<string[]>([]);
  const [targetVideosText, setTargetVideosText] = useState('');
  const [targetVideoLabel, setTargetVideoLabel] = useState('');
  const [ipFilter, setIpFilter] = useState(true);
  const [maxVideos, setMaxVideos] = useState<number>(12);
  const [maxComments, setMaxComments] = useState<number>(80);
  const [publishTime, setPublishTime] = useState<string>('180');
  const [commentMaxAgeDays, setCommentMaxAgeDays] = useState<string>('30');
  const [sortType, setSortType] = useState<string>('0');
  const [skipHours, setSkipHours] = useState<number>(24);
  const [includeReplies, setIncludeReplies] = useState<boolean>(true);
  const [submitting, setSubmitting] = useState(false);
  const [launchingXhsLogin, setLaunchingXhsLogin] = useState(false);

  // Watchlist
  const [watchedVideos, setWatchedVideos] = useState<WatchedVideoItem[]>([]);
  const [watchLoading, setWatchLoading] = useState(false);

  // Batch export toggles
  const [cleanExport, setCleanExport] = useState(true);
  const [hideMismatch, setHideMismatch] = useState(true);
  const [hideDmRestricted, setHideDmRestricted] = useState(true);

  // Log modal
  const [logModalOpen, setLogModalOpen] = useState(false);
  const [logTitle, setLogTitle] = useState('');
  const [logContent, setLogContent] = useState('');
  const [logTaskId, setLogTaskId] = useState<number | null>(null);

  const enabledKeywords = useMemo(() => keywords.filter((k) => k.enabled), [keywords]);
  const parsedTargetVideos = useMemo(
    () => (platform === 'xiaohongshu' ? parseXhsNoteTargetsPreview(targetVideosText) : parseTargetVideosPreview(targetVideosText)),
    [platform, targetVideosText],
  );

  const globalOnlyProvince = Boolean(Number(settings?.only_target_province ?? 1));
  const effectiveIpFilter = globalOnlyProvince ? true : ipFilter;

  // Sync initial defaults from settings once (avoid clobbering user edits during polling)
  const settingsHydratedRef = useRef(false);
  useEffect(() => {
    if (settings && !settingsHydratedRef.current) {
      settingsHydratedRef.current = true;
      setMaxVideos(Number(settings.max_videos_per_keyword || 12));
      setMaxComments(Number(settings.max_comments_per_video || 80));
      setIpFilter(Boolean(Number(settings.only_target_province ?? 1)));
      const ed = String(settings.xhs_site_edition || 'cn').toLowerCase();
      if (ed === 'global' || ed === 'cn') setXhsEdition(ed);
    }
  }, [settings]);

  useEffect(() => {
    if (globalOnlyProvince) {
      setIpFilter(true);
    }
  }, [globalOnlyProvince]);

  // Initialize default selection once keywords load
  useEffect(() => {
    if (selectedKeywords.length === 0 && enabledKeywords.length > 0) {
      const anchored = enabledKeywords.filter((k) => k.province_anchored).slice(0, 6);
      const initial = (anchored.length ? anchored : enabledKeywords.slice(0, 6)).map((k) => k.keyword);
      setSelectedKeywords(initial);
    }
  }, [enabledKeywords.length]);

  const loadWatchedVideos = async () => {
    setWatchLoading(true);
    try {
      const res = await api<{ items: WatchedVideoItem[] }>('/api/watched-videos');
      setWatchedVideos(res.items || []);
    } catch {
      /* ignore */
    } finally {
      setWatchLoading(false);
    }
  };

  useEffect(() => {
    loadWatchedVideos();
  }, []);

  const schoolGroups = useMemo(() => {
    const map = new Map<string, string[]>();
    enabledKeywords.forEach((k) => {
      if (k.is_school_pack && k.school_pack_group) {
        const list = map.get(k.school_pack_group) || [];
        list.push(k.keyword);
        map.set(k.school_pack_group, list);
      }
    });
    return Array.from(map.entries());
  }, [enabledKeywords]);

  const broadSelected = useMemo(() => {
    const map = new Map(keywords.map((k) => [k.keyword, k]));
    return selectedKeywords.filter((kw) => {
      const item = map.get(kw);
      return item && !item.province_anchored;
    });
  }, [selectedKeywords, keywords]);

  const toggleKeyword = (kw: string) => {
    setSelectedKeywords((prev) => (prev.includes(kw) ? prev.filter((x) => x !== kw) : [...prev, kw]));
  };

  const handleAddExtra = () => {
    const parts = extraInput
      .split(/[,，\n]/)
      .map((s) => s.trim())
      .filter(Boolean);
    if (!parts.length) return;
    setExtraKeywords((prev) => Array.from(new Set([...prev, ...parts])));
    setExtraInput('');
  };

  const handleSaveWatchedVideos = async () => {
    const isXhs = platform === 'xiaohongshu';
    if (!parsedTargetVideos.length) {
      message.warning(isXhs ? '请先在输入框中粘贴至少一条有效小红书笔记链接' : '请先在输入框中粘贴至少一条有效抖音视频链接');
      return;
    }
    try {
      const res = await api<{ added?: number; re_enabled?: number; existed?: number }>('/api/watched-videos', {
        method: 'POST',
        body: JSON.stringify({
          platform,
          urls: parsedTargetVideos.map((v) => v.normalized),
          label: targetVideoLabel.trim() || (isXhs ? '常盯笔记' : '常盯视频'),
        }),
      });
      message.success(`已保存至常盯清单（新增 ${res.added ?? 0}，重新启用 ${res.re_enabled ?? 0}）`);
      loadWatchedVideos();
    } catch (err: any) {
      message.error(err?.message || '保存常盯清单失败');
    }
  };

  const handleScanWatchedNow = async () => {
    const isXhs = platform === 'xiaohongshu';
    try {
      const res = await api<{ task: TaskItem }>('/api/watched-videos/scan', {
        method: 'POST',
        body: JSON.stringify({
          platform,
          ...(isXhs ? { xhs_site_edition: xhsEdition } : {}),
          auto_start: true,
          max_comments_per_video: maxComments,
          comment_max_age_days: Number(commentMaxAgeDays || 30),
          include_replies: includeReplies,
          only_target_province: effectiveIpFilter,
        }),
      });
      message.success(`${isXhs ? '小红书常盯笔记' : '常盯视频'}回扫任务 #${res.task?.id} 已启动`);
      onReloadTasks();
    } catch (err: any) {
      message.error(err?.message || '启动回扫失败');
    }
  };

  const handleToggleWatched = async (item: WatchedVideoItem, enabled: boolean) => {
    try {
      await api(`/api/watched-videos/${item.id}`, {
        method: 'PATCH',
        body: JSON.stringify({ enabled }),
      });
      loadWatchedVideos();
    } catch (err: any) {
      message.error(err?.message || '更新失败');
    }
  };

  const handleDeleteWatched = async (id: number) => {
    try {
      await api(`/api/watched-videos/${id}`, { method: 'DELETE' });
      loadWatchedVideos();
    } catch (err: any) {
      message.error(err?.message || '删除失败');
    }
  };

  const handlePlatformChange = (next: 'douyin' | 'xiaohongshu') => {
    setPlatform(next);
    setTargetVideosText('');
    if (next === 'xiaohongshu') {
      setSortType('2');
      setPublishTime('180');
      if (maxVideos > 8) setMaxVideos(5);
    } else {
      setSortType('0');
      setMaxVideos(Number(settings?.max_videos_per_keyword || 12));
    }
  };

  const handleXhsEditionChange = async (ed: 'cn' | 'global') => {
    setXhsEdition(ed);
    try {
      await api('/api/settings', { method: 'PATCH', body: JSON.stringify({ xhs_site_edition: ed }) });
      message.success(`小红书已切换为${ed === 'global' ? '海外版 (rednote.com)' : '大陆版 (xiaohongshu.com)'}`);
      onReloadAll();
    } catch (err: any) {
      message.error(err?.message || '切换版本失败');
    }
  };

  const handleLaunchXhsLogin = async () => {
    setLaunchingXhsLogin(true);
    try {
      const res = await api<{ message?: string }>('/api/system/login', {
        method: 'POST',
        body: JSON.stringify({ platform: 'xiaohongshu', edition: xhsEdition }),
      });
      message.success(res.message || '已打开小红书 Chrome 登录窗口');
      onReloadAll();
    } catch (err: any) {
      message.error(err?.message || '无法打开小红书登录窗口');
    } finally {
      setLaunchingXhsLogin(false);
    }
  };

  const handleSubmitTask = async () => {
    const allKeywords = Array.from(new Set([...selectedKeywords, ...extraKeywords]));
    const targetUrls = parsedTargetVideos.map((v) => v.normalized);
    if (!allKeywords.length && !targetUrls.length) {
      message.warning(
        platform === 'xiaohongshu'
          ? '请至少选择一个关键词，或粘贴指定小红书笔记链接'
          : '请至少选择一个关键词，或粘贴指定抖音视频链接',
      );
      return;
    }
    setSubmitting(true);
    try {
      const payload: Record<string, any> = {
        name: taskName.trim() || undefined,
        mode: 'real',
        platform,
        ...(platform === 'xiaohongshu' ? { xhs_site_edition: xhsEdition } : {}),
        keywords: allKeywords,
        target_videos: targetUrls,
        target_video_label: targetVideoLabel.trim() || (platform === 'xiaohongshu' ? '定向笔记' : '定向视频'),
        only_target_province: effectiveIpFilter,
        max_videos_per_keyword: maxVideos,
        max_comments_per_video: maxComments,
        publish_time: Number(publishTime),
        comment_max_age_days: Number(commentMaxAgeDays),
        sort_type: Number(sortType),
        skip_scanned_hours: skipHours,
        include_replies: includeReplies,
      };
      const res = await api<{ task: TaskItem }>('/api/tasks', {
        method: 'POST',
        body: JSON.stringify(payload),
      });
      message.success(`采集任务 #${res.task?.id} 已启动`);
      setTaskName('');
      onReloadTasks();
    } catch (err: any) {
      message.error(err?.message || '启动采集任务失败');
    } finally {
      setSubmitting(false);
    }
  };

  const handleTaskAction = async (taskId: number, action: 'stop' | 'restart' | 'retry-failed' | 'delete') => {
    try {
      if (action === 'delete') {
        await api(`/api/tasks/${taskId}`, { method: 'DELETE' });
        message.success(`任务 #${taskId} 已删除`);
      } else {
        await api(`/api/tasks/${taskId}/${action}`, { method: 'POST', body: JSON.stringify({}) });
        message.success(
          action === 'stop'
            ? `已停止任务 #${taskId}`
            : action === 'restart'
              ? `任务 #${taskId} 已重新启动`
              : `已发起失败项重试任务`,
        );
      }
      onReloadAll();
    } catch (err: any) {
      message.error(err?.message || '操作失败');
    }
  };

  const handleExportTaskBatch = async (taskId: number, scope: 'new' | 'all', fmt: 'xlsx' | 'csv') => {
    const params = new URLSearchParams({ task_id: String(taskId), task_scope: scope });
    if (cleanExport) {
      params.set('hide_noise', '1');
      params.set('hide_creator', '1');
    }
    if (hideMismatch) {
      params.set('hide_mismatch', '1');
    }
    if (hideDmRestricted) {
      params.set('hide_dm_restricted', '1');
    }
    const url = fmt === 'xlsx' ? `/api/leads/export.xlsx?${params}` : `/api/leads/export?${params}`;
    try {
      const { filename } = await downloadExportFile(url, `单招线索_任务${taskId}.${fmt}`);
      message.success(`已导出：${filename}`);
      onReloadAll();
    } catch (err: any) {
      message.error(err?.message || '导出失败');
    }
  };

  const openLogModal = async (taskId: number) => {
    setLogTaskId(taskId);
    setLogModalOpen(true);
    setLogTitle(`任务 #${taskId} 运行日志`);
    setLogContent('正在读取日志…');
    try {
      const res = await api<{ log: string; task: TaskItem }>(`/api/tasks/${taskId}/log`);
      setLogTitle(`任务 #${taskId} · ${res.task?.name || ''} 运行日志`);
      setLogContent(res.log || '暂无日志输出');
    } catch (err: any) {
      setLogContent(`日志读取失败：${err?.message || ''}`);
    }
  };

  const platformWatchedVideos = useMemo(
    () => watchedVideos.filter((v) => (v.platform || 'douyin') === platform),
    [watchedVideos, platform],
  );
  const enabledWatchedCount = platformWatchedVideos.filter((v) => v.enabled).length;

  return (
    <div id="view-tasks" className="space-y-5">
      {/* Task Builder Card */}
      <div className="bg-white rounded-xl border border-[#e4eaf3] shadow-sm overflow-hidden">
        <div className="px-5 py-4 bg-[#fbfbfd] border-b border-black/[0.06] space-y-3">
          <div className="flex flex-wrap items-center justify-between gap-3">
            <div>
              <h2 className="m-0 text-[15.5px] font-semibold tracking-[-0.015em] text-[#1d1d1f]">
                {platform === 'xiaohongshu' ? '发起小红书单招评论采集' : '发起抖音单招线索采集'}
              </h2>
              <p className="m-0 mt-0.5 text-[12.5px] text-[#6e6e73]">
                {platform === 'xiaohongshu'
                  ? '搜索本省关键词或定向小红书笔记 → 仅提取评论区学生（排除笔记作者） → 自动本校评分入库'
                  : '搜索本省关键词或定向视频链接 → 提取公开评论与 IP 属地 → 自动本校评分入库'}
              </p>
            </div>
            <Segmented
              value={platform}
              onChange={(v) => handlePlatformChange(v as 'douyin' | 'xiaohongshu')}
              options={[
                { label: '抖音渠道', value: 'douyin' },
                { label: '小红书渠道', value: 'xiaohongshu' },
              ]}
            />
          </div>

          <div className="flex flex-wrap items-center justify-between gap-2 pt-2.5 border-t border-black/[0.05]">
            {platform === 'xiaohongshu' ? (
              <>
                <div className="flex items-center gap-2.5 flex-wrap">
                  <span className="text-[12px] font-medium text-[#6e6e73]">站点版本</span>
                  <Segmented
                    size="small"
                    value={xhsEdition}
                    onChange={(v) => handleXhsEditionChange(v as 'cn' | 'global')}
                    options={[
                      { label: '大陆版 xiaohongshu.com', value: 'cn' },
                      { label: '海外版 rednote.com', value: 'global' },
                    ]}
                  />
                </div>
                <div className="flex items-center gap-2">
                  {system && (
                    system.xhs_login_window_open ? (
                      <Tag color="processing" className="!m-0 !rounded-full">
                        等待扫码登录中（完成后请关闭窗口）
                      </Tag>
                    ) : (
                      <Tag color={system.xhs_cookies_exists ? 'success' : 'warning'} className="!m-0 !rounded-full">
                        {system.xhs_cookies_exists ? '小红书登录态已就绪' : '尚未登录小红书'}
                      </Tag>
                    )
                  )}
                  <Button
                    size="small"
                    loading={launchingXhsLogin}
                    disabled={Boolean(system?.xhs_login_window_open)}
                    onClick={handleLaunchXhsLogin}
                  >
                    {system?.xhs_login_window_open ? '登录窗口已打开' : '扫码登录小红书'}
                  </Button>
                </div>
              </>
            ) : (
              <div className="flex items-center justify-between w-full gap-2">
                <span className="text-[12px] text-[#86868b]">使用本机独立 Chrome 会话采集公开评论，不影响日常浏览器</span>
                {system && (
                  system.login_window_open ? (
                    <Tag color="processing" className="!m-0 !rounded-full">
                      抖音登录窗口打开中（扫码后请关闭窗口）
                    </Tag>
                  ) : (
                    <Tag color={system.chrome_cookies_exists ? 'success' : 'warning'} className="!m-0 !rounded-full">
                      {system.chrome_cookies_exists ? '抖音登录态已就绪' : '尚未登录抖音（请先在系统设置中扫码）'}
                    </Tag>
                  )
                )}
              </div>
            )}
          </div>
        </div>

        <div className="p-5 space-y-5">
          {/* Row 1: Task Name */}
          <div>
            <div className="text-[12.5px] font-medium text-gray-700 mb-1.5">
              任务名称 <span className="text-gray-400 font-normal">（选填，留空自动按时间生成）</span>
            </div>
            <Input
              value={taskName}
              onChange={(e) => setTaskName(e.target.value)}
              maxLength={80}
              placeholder="例如：12 月湖南单招精准线索扫描…"
            />
          </div>

          {/* Row 2: Keyword Picker */}
          <div className="space-y-2.5">
            <div className="flex flex-wrap items-center justify-between gap-2">
              <div className="text-[12.5px] font-medium text-slate-700">
                选择采集关键词 <span className="text-navy-600 font-semibold tabular-nums">（已选 {selectedKeywords.length} 个）</span>
              </div>
              <Space size={6} wrap>
                <Button
                  size="small"
                  type="primary"
                  ghost
                  onClick={() =>
                    setSelectedKeywords(enabledKeywords.filter((k) => k.is_school_pack).map((k) => k.keyword))
                  }
                >
                  全部本校词
                </Button>
                <Button
                  size="small"
                  onClick={() =>
                    setSelectedKeywords(enabledKeywords.filter((k) => k.province_anchored).map((k) => k.keyword))
                  }
                >
                  只选本省精准词
                </Button>
                <Button size="small" onClick={() => setSelectedKeywords(enabledKeywords.map((k) => k.keyword))}>
                  全选启用词
                </Button>
                <Button size="small" type="text" onClick={() => setSelectedKeywords([])}>
                  清空
                </Button>
              </Space>
            </div>

            {schoolGroups.length > 0 && (
              <div className="flex flex-wrap items-center gap-1.5 text-[12px]">
                <span className="text-[#86868b]">快捷词包：</span>
                {schoolGroups.map(([grp, kws]) => (
                  <button
                    key={grp}
                    type="button"
                    onClick={() => setSelectedKeywords((prev) => Array.from(new Set([...prev, ...kws])))}
                    className="px-2.5 py-0.5 rounded-full bg-black/[0.045] hover:bg-black/[0.08] text-[#1d1d1f] border-0 text-[12px] cursor-pointer transition"
                  >
                    + {grp} ({kws.length})
                  </button>
                ))}
              </div>
            )}

            <div className="p-3 liquid-well flex flex-wrap gap-1.5 max-h-[148px] overflow-y-auto">
              {enabledKeywords.length === 0 ? (
                <span className="text-[12.5px] text-[#86868b]">暂无已启用的关键词，请先前往「关键词库」启用或配置本校词库。</span>
              ) : (
                enabledKeywords.map((item) => {
                  const checked = selectedKeywords.includes(item.keyword);
                  return (
                    <button
                      key={item.id}
                      type="button"
                      onClick={() => toggleKeyword(item.keyword)}
                      className={`px-3 py-1 rounded-full text-[12px] transition cursor-pointer ${
                        checked
                          ? 'bg-[#007aff] text-white border border-[#007aff] font-medium'
                          : 'bg-white hover:bg-[#fafafa] text-[#1d1d1f] border border-black/[0.07]'
                      }`}
                    >
                      {item.keyword}
                    </button>
                  );
                })
              )}
            </div>

            {broadSelected.length > 0 && (
              <Alert
                type="warning"
                showIcon
                message={`已选中 ${broadSelected.length} 个未带「${province}」地域/院校锚点的泛全国词（${broadSelected.slice(0, 4).join('、')}），外省视频占比会偏高。`}
              />
            )}

            <div className="flex items-center gap-2">
              <Input
                size="small"
                value={extraInput}
                onChange={(e) => setExtraInput(e.target.value)}
                onPressEnter={handleAddExtra}
                placeholder="临时补充关键词，多个用逗号分隔…"
              />
              <Button size="small" onClick={handleAddExtra}>
                加入本次
              </Button>
            </div>
            {extraKeywords.length > 0 && (
              <div className="flex flex-wrap gap-1.5">
                {extraKeywords.map((kw) => (
                  <Tag
                    key={kw}
                    closable
                    color="blue"
                    onClose={() => setExtraKeywords((prev) => prev.filter((x) => x !== kw))}
                  >
                    临时：{kw}
                  </Tag>
                ))}
              </div>
            )}
          </div>

          {/* Row 3: Targeted Videos & Watchlist */}
          <div className="rounded-xl border border-black/[0.06] bg-[#f5f5f7] p-4 space-y-3">
            <div className="flex flex-wrap items-center justify-between gap-2">
              <div className="flex items-center gap-2 text-[13px] font-semibold text-navy-900">
                <Video className="w-4 h-4 text-navy-600" />
                <span>
                  {platform === 'xiaohongshu'
                    ? '指定小红书笔记链接（定向挖评 · 选填）'
                    : '指定抖音视频链接（定向挖评 · 选填）'}
                </span>
                <Tag color="blue" className="!m-0 tabular-nums">{parsedTargetVideos.length} 条有效</Tag>
              </div>
              <div className="flex items-center gap-2 flex-wrap">
                <Input
                  size="small"
                  value={targetVideoLabel}
                  onChange={(e) => setTargetVideoLabel(e.target.value)}
                  placeholder="来源标签（如：宿舍实拍）"
                  style={{ width: 170 }}
                />
                <Button size="small" icon={<BookmarkPlus className="w-3.5 h-3.5" />} onClick={handleSaveWatchedVideos}>
                  加入常盯清单
                </Button>
                <Button size="small" type="text" onClick={() => setTargetVideosText('')}>
                  清空
                </Button>
              </div>
            </div>
            <Input.TextArea
              rows={2}
              value={targetVideosText}
              onChange={(e) => setTargetVideosText(e.target.value)}
              placeholder={
                platform === 'xiaohongshu'
                  ? '每行粘贴一条小红书/Rednote 笔记链接（/explore/...、/discovery/item/... 或 xhslink.com 短链）。粘贴后可不选关键词，直接定向挖评论区（排除作者本人）。'
                  : '每行粘贴一条抖音视频/图文链接（/video/ 或 /note/）、v.douyin.com 短链、19位视频ID，或直接粘贴抖音分享口令。粘贴后可不选关键词，直接定向挖评论区。'
              }
            />

            {/* Watchlist Section (Douyin & Xiaohongshu) */}
            <div className="bg-white rounded-lg border border-slate-200/80 p-3 space-y-2">
              <div className="flex flex-wrap items-center justify-between gap-2">
                <span className="text-[12.5px] font-semibold text-navy-900">
                  {platform === 'xiaohongshu' ? '常盯笔记清单' : '常盯视频清单'}{' '}
                  <span className="text-slate-400 font-normal">
                    （共 {platformWatchedVideos.length} 条 · 启用 {enabledWatchedCount} 条）
                  </span>
                </span>
                <Space size={6}>
                  <Button
                    size="small"
                    disabled={enabledWatchedCount === 0}
                    onClick={() => {
                      const urls = platformWatchedVideos
                        .filter((v) => v.enabled)
                        .map((v) => (platform === 'xiaohongshu' ? adaptXhsUrl(v.url, xhsEdition) : v.url));
                      setTargetVideosText((prev) => (prev.trim() ? `${prev.trim()}\n${urls.join('\n')}` : urls.join('\n')));
                    }}
                  >
                    填入输入框
                  </Button>
                  <Button
                    size="small"
                    type="primary"
                    disabled={enabledWatchedCount === 0}
                    loading={watchLoading}
                    icon={<RefreshCw className="w-3 h-3" />}
                    onClick={handleScanWatchedNow}
                  >
                    一键回扫新评论
                  </Button>
                </Space>
              </div>
              {platformWatchedVideos.length === 0 ? (
                <div className="text-[12px] text-slate-400">
                  {platform === 'xiaohongshu'
                    ? '暂无常盯小红书笔记；可粘贴高热湖南单招问答帖或竞品贴后点击“加入常盯清单”，后续一键回扫最新评论。'
                    : '暂无常盯视频；可粘贴本校官号/宿舍实拍/竞品爆款视频后点击“加入常盯清单”。'}
                </div>
              ) : (
                <div className="space-y-1.5 max-h-[140px] overflow-y-auto">
                  {platformWatchedVideos.map((v) => {
                    const href = platform === 'xiaohongshu' ? adaptXhsUrl(v.url, xhsEdition) : v.url;
                    return (
                      <div key={v.id} className="flex items-center justify-between gap-2 text-[12px] px-2.5 py-1.5 rounded bg-slate-50 border border-slate-100">
                        <div className="flex items-center gap-2 min-w-0">
                          <Switch size="small" checked={v.enabled} onChange={(val) => handleToggleWatched(v, val)} />
                          <Tag className="!m-0">{v.label || (platform === 'xiaohongshu' ? '常盯笔记' : '定向视频')}</Tag>
                          <a href={href} target="_blank" rel="noreferrer" className="text-navy-700 truncate hover:underline">
                            {href}
                          </a>
                        </div>
                        <div className="flex items-center gap-2 shrink-0 text-slate-400">
                          <span>回扫 {v.scan_count || 0} 次</span>
                          <Popconfirm
                            title={`移除这条常盯${platform === 'xiaohongshu' ? '笔记' : '视频'}？`}
                            onConfirm={() => handleDeleteWatched(v.id)}
                          >
                            <Button type="text" size="small" danger icon={<Trash2 className="w-3 h-3" />} />
                          </Popconfirm>
                        </div>
                      </div>
                    );
                  })}
                </div>
              )}
            </div>
          </div>

          {/* Row 4: Collection Parameters */}
          <div className="grid grid-cols-2 md:grid-cols-3 xl:grid-cols-6 gap-3">
            <div>
              <div className="text-[12px] text-slate-600 mb-1">
                {platform === 'xiaohongshu' ? '每词最多笔记数' : '每词最多视频数'}
              </div>
              <InputNumber min={1} max={200} value={maxVideos} onChange={(v) => setMaxVideos(Number(v || 12))} className="w-full" />
            </div>
            <div>
              <div className="text-[12px] text-slate-600 mb-1">
                {platform === 'xiaohongshu' ? '每笔记评论上限' : '每视频评论上限'}
              </div>
              <InputNumber min={1} max={500} value={maxComments} onChange={(v) => setMaxComments(Number(v || 80))} className="w-full" />
            </div>
            <div>
              <div className="text-[12px] text-slate-600 mb-1">
                {platform === 'xiaohongshu' ? '笔记发布时间' : '视频发布时间'}
              </div>
              <Select
                className="w-full"
                value={publishTime}
                onChange={setPublishTime}
                options={[
                  { value: '0', label: '不限时间' },
                  { value: '1', label: '最近 1 天' },
                  { value: '7', label: '最近 7 天' },
                  { value: '180', label: '最近半年（推荐）' },
                ]}
              />
            </div>
            <div>
              <div className="text-[12px] text-slate-600 mb-1">评论新鲜度过滤</div>
              <Select
                className="w-full"
                value={commentMaxAgeDays}
                onChange={setCommentMaxAgeDays}
                options={[
                  { value: '7', label: '近 7 天评论' },
                  { value: '14', label: '近 14 天评论' },
                  { value: '30', label: '近 30 天（推荐）' },
                  { value: '60', label: '近 60 天评论' },
                  { value: '90', label: '近 90 天评论' },
                  { value: '0', label: '不限评论时间' },
                ]}
              />
            </div>
            <div>
              <div className="text-[12px] text-slate-600 mb-1">搜索排序方式</div>
              <Select
                className="w-full"
                value={sortType}
                onChange={setSortType}
                options={[
                  { value: '0', label: '综合排序' },
                  { value: '2', label: '最新发布' },
                  { value: '1', label: '最多点赞' },
                ]}
              />
            </div>
            <div>
              <div className="text-[12px] text-[#6e6e73] mb-1">
                {platform === 'xiaohongshu' ? '笔记冷却（小时）' : '视频冷却（小时）'}
              </div>
              <InputNumber min={0} max={720} value={skipHours} onChange={(v) => setSkipHours(Number(v ?? 24))} className="w-full" />
            </div>
          </div>

          <div className="flex flex-wrap items-center justify-between gap-3 pt-2 border-t border-black/[0.055]">
            <div className="flex flex-wrap items-center gap-5 text-[12.5px]">
              <Checkbox
                checked={effectiveIpFilter}
                disabled={globalOnlyProvince}
                onChange={(e) => setIpFilter(e.target.checked)}
              >
                只保留 IP 属地为 <strong>{province}</strong> 的真实评论
                <span className="ml-1.5 text-[11.5px] text-[#86868b]">
                  {globalOnlyProvince
                    ? '（系统设置已强制开启，不做跨省）'
                    : '（全局跨省已放开；勾选后仅限制本任务采集与入库）'}
                </span>
              </Checkbox>
              <Checkbox checked={includeReplies} onChange={(e) => setIncludeReplies(e.target.checked)}>
                自动展开楼中楼二级回复（{platform === 'xiaohongshu' ? '每笔记' : '每视频'}最多 5 处）
              </Checkbox>
            </div>
            <Button
              type="primary"
              size="large"
              icon={<Play className="w-4 h-4" />}
              loading={submitting}
              onClick={handleSubmitTask}
            >
              开始采集
            </Button>
          </div>
        </div>
      </div>

      {/* Task History Header */}
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div className="flex items-center gap-2">
          <Activity className="w-4 h-4 text-navy-600" />
          <h2 className="m-0 text-[15px] font-bold text-navy-900">
            采集任务记录 <span className="text-[12.5px] text-slate-500 font-normal ml-1">({tasks.length} 个任务)</span>
          </h2>
        </div>
        <div className="flex flex-wrap items-center gap-4 text-[12.5px]">
          <Checkbox checked={cleanExport} onChange={(e) => setCleanExport(e.target.checked)}>
            本批导出过滤人机与机构
          </Checkbox>
          <Checkbox checked={hideMismatch} onChange={(e) => setHideMismatch(e.target.checked)}>
            排除排斥民办/慎跟
          </Checkbox>
          <Checkbox checked={hideDmRestricted} onChange={(e) => setHideDmRestricted(e.target.checked)}>
            排除关私信
          </Checkbox>
          <Button size="small" icon={<RefreshCw className="w-3.5 h-3.5" />} onClick={onReloadTasks}>
            刷新
          </Button>
        </div>
      </div>

      {/* Task Cards */}
      <div className="space-y-3">
        {tasks.length === 0 ? (
          <div className="bg-white rounded-xl border border-[#e4eaf3] p-10 text-center text-slate-400 text-[13px]">
            暂无采集任务记录，点击上方「开始采集」发起第一次扫描。
          </div>
        ) : (
          tasks.map((task) => {
            const active = ACTIVE_STATUSES.has(task.status);
            const isXhsTask = String(task.config?.platform || 'douyin').toLowerCase() === 'xiaohongshu';
            const st = task.stats || {};
            const bc = task.batch_counts || {};
            const newLeads = bc.new_leads ?? st.new_leads ?? 0;
            const allLeads = bc.all_leads ?? newLeads + (st.updated_leads || 0);
            const staleCount = st.filtered_stale_comments || st.filtered_old || st.skipped_old || 0;
            const pct = active ? Math.min(99, Number(st.progress || 10)) : 100;
            const statusColor =
              task.status === 'completed'
                ? 'success'
                : task.status === 'partial_success'
                  ? 'warning'
                  : active
                    ? 'processing'
                    : task.status === 'failed'
                      ? 'error'
                      : 'default';

            return (
              <div key={task.id} className="bg-white rounded-xl border border-[#e4eaf3] shadow-sm p-4 space-y-3">
                <div className="flex flex-wrap items-start justify-between gap-2">
                  <div>
                    <div className="flex items-center gap-2 flex-wrap">
                      <span className="text-[14.5px] font-bold text-navy-900">{task.name}</span>
                      <Tag color={isXhsTask ? 'red' : 'default'} className="!m-0">
                        {isXhsTask ? '小红书' : '抖音'}
                      </Tag>
                      <Tag color={statusColor} className="!m-0">
                        {task.status_label || task.status}
                      </Tag>
                      {task.mode === 'demo' && (
                        <Tag className="!m-0">历史演示</Tag>
                      )}
                    </div>
                    <div className="mt-1 text-[12px] text-slate-500 tabular-nums">
                      #{task.id} · 创建 {fmtDateTime(task.created_at)}
                      {task.keywords?.length ? ` · ${task.keywords.length} 个关键词` : ''}
                      {task.started_at && task.finished_at ? ` · 耗时 ${fmtDuration(task.started_at, task.finished_at)}` : ''}
                    </div>
                  </div>
                  <div className="flex items-center gap-1.5 flex-wrap">
                    <Button size="small" icon={<Terminal className="w-3.5 h-3.5" />} onClick={() => openLogModal(task.id)}>
                      日志
                    </Button>
                    {active ? (
                      <Button size="small" danger icon={<Square className="w-3 h-3" />} onClick={() => handleTaskAction(task.id, 'stop')}>
                        停止
                      </Button>
                    ) : (
                      <>
                        {(task.failed_items?.length || 0) > 0 && (
                          <Button size="small" onClick={() => handleTaskAction(task.id, 'retry-failed')}>
                            重试失败项 ({task.failed_items?.length})
                          </Button>
                        )}
                        <Button size="small" icon={<RotateCcw className="w-3 h-3" />} onClick={() => handleTaskAction(task.id, 'restart')}>
                          重跑
                        </Button>
                        <Popconfirm title={`确认删除任务 #${task.id} 的记录？（不会删除已入库线索）`} onConfirm={() => handleTaskAction(task.id, 'delete')}>
                          <Button size="small" type="text" danger icon={<Trash2 className="w-3.5 h-3.5" />} />
                        </Popconfirm>
                      </>
                    )}
                  </div>
                </div>

                <Progress
                  percent={pct}
                  size="small"
                  status={task.status === 'failed' ? 'exception' : active ? 'active' : 'normal'}
                  strokeColor={task.status === 'failed' ? '#dc2626' : '#007aff'}
                />

                <div className="flex flex-wrap gap-1.5 text-[12px] tabular-nums">
                  <Tag className="!m-0">{isXhsTask ? '笔记成功' : '视频成功'} {st.videos_succeeded ?? 0}/{st.videos_attempted ?? st.scanned_videos ?? 0}</Tag>
                  <Tag className="!m-0">评论 {st.comments_seen ?? 0}</Tag>
                  <Tag color="blue" className="!m-0">本次新增 {newLeads}</Tag>
                  <Tag className="!m-0">更新线索 {st.updated_leads ?? 0}</Tag>
                  <Tag className="!m-0">新证据 {st.new_evidence ?? 0}</Tag>
                  {(st.skipped_author || 0) > 0 && <Tag className="!m-0">排除作者 {st.skipped_author}</Tag>}
                  {(st.filtered_region || 0) > 0 && <Tag color="orange" className="!m-0">滤外省评论 {st.filtered_region}</Tag>}
                  {(st.skipped_videos_region || 0) > 0 && <Tag className="!m-0">跳外省内容 {st.skipped_videos_region}</Tag>}
                  {(st.skipped_videos_dup || 0) > 0 && <Tag className="!m-0">跳冷却{isXhsTask ? '笔记' : '视频'} {st.skipped_videos_dup}</Tag>}
                  {staleCount > 0 && <Tag className="!m-0">滤陈旧评论 {staleCount}</Tag>}
                </div>

                {(task.error || task.failure_reason || st.message) && (
                  <div
                    className={`text-[12px] px-3 py-1.5 rounded-lg ${
                      task.error || task.failure_reason
                        ? 'bg-red-50 text-red-700 border border-red-200/70'
                        : 'bg-slate-50 text-slate-600'
                    }`}
                  >
                    {task.error || task.failure_reason || st.message}
                  </div>
                )}

                {task.keywords?.length > 0 && (
                  <div className="flex flex-wrap gap-1">
                    {task.keywords.map((kw) => (
                      <span key={kw} className="px-2 py-0.5 rounded bg-slate-100 text-slate-600 text-[11.5px]">
                        {kw}
                      </span>
                    ))}
                  </div>
                )}

                {/* Per-task batch viewing & exporting bar */}
                {!active && (newLeads > 0 || allLeads > 0) && (
                  <div className="pt-2.5 border-t border-slate-100 flex flex-wrap items-center justify-between gap-2">
                    <div className="text-[12px] text-slate-500">
                      按批次隔离查看或导出（避免与历史批次重复导出）
                    </div>
                    <Space size={6} wrap>
                      <Button
                        size="small"
                        icon={<Eye className="w-3.5 h-3.5" />}
                        onClick={() => onViewTaskLeads(task.id, 'new', { clean: cleanExport, hideMismatch, hideDmRestricted })}
                      >
                        查看本批新增 ({newLeads})
                      </Button>
                      <Button
                        size="small"
                        type="primary"
                        icon={<Download className="w-3.5 h-3.5" />}
                        onClick={() => handleExportTaskBatch(task.id, 'new', 'xlsx')}
                      >
                        导出本批新增 Excel
                      </Button>
                      <Button size="small" onClick={() => handleExportTaskBatch(task.id, 'new', 'csv')}>
                        CSV
                      </Button>
                      {allLeads > newLeads && (
                        <Tooltip title="包含本次任务为老线索补充的新评论">
                          <Button
                            size="small"
                            type="dashed"
                            onClick={() => handleExportTaskBatch(task.id, 'all', 'xlsx')}
                          >
                            导出全部命中 ({allLeads})
                          </Button>
                        </Tooltip>
                      )}
                    </Space>
                  </div>
                )}
              </div>
            );
          })
        )}
      </div>

      {/* Task Log Modal */}
      <Modal
        open={logModalOpen}
        onCancel={() => setLogModalOpen(false)}
        title={logTitle}
        width={780}
        footer={[
          <Button key="refresh" icon={<RefreshCw className="w-3.5 h-3.5" />} onClick={() => logTaskId && openLogModal(logTaskId)}>
            刷新日志
          </Button>,
          <Button key="close" type="primary" onClick={() => setLogModalOpen(false)}>
            关闭
          </Button>,
        ]}
      >
        <pre className="bg-[#0b1f3a] text-[#e2ecf8] p-4 rounded-lg text-[12px] leading-relaxed max-h-[460px] overflow-auto font-mono whitespace-pre-wrap break-all m-0">
          {logContent}
        </pre>
      </Modal>
    </div>
  );
};
