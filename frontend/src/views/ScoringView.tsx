import React, { useEffect, useMemo, useState } from 'react';
import {
  Alert,
  Button,
  Checkbox,
  Input,
  InputNumber,
  Popconfirm,
  Progress,
  Select,
  Space,
  Spin,
  Switch,
  Table,
  Tag,
  message,
} from 'antd';
import type { EChartsCoreOption } from 'echarts/core';
import { Check, RefreshCw, RotateCcw, ShieldAlert, Sparkles } from 'lucide-react';
import { api, fmtDateTime, fmtPct } from '../api/client';
import { EChartBox } from '../components/EChartBox';
import type { DimensionMeta, ScoringVersion } from '../types/radar';

interface ScoringViewProps {
  blindMode: boolean;
  onScoringApplied: () => void;
}

export const ScoringView: React.FC<ScoringViewProps> = ({ blindMode, onScoringApplied }) => {
  const [loading, setLoading] = useState(false);
  const [versions, setVersions] = useState<ScoringVersion[]>([]);
  const [activeVersion, setActiveVersion] = useState<ScoringVersion | null>(null);
  const [leadVersion, setLeadVersion] = useState<ScoringVersion | null>(null);
  const [dimMeta, setDimMeta] = useState<DimensionMeta[]>([]);
  const [defaultConfig, setDefaultConfig] = useState<any>(null);

  // Config editor form
  const [weights, setWeights] = useState<Record<string, number>>({});
  const [gradeS, setGradeS] = useState(75);
  const [gradeA, setGradeA] = useState(50);
  const [gradeB, setGradeB] = useState(25);
  const [schoolMode, setSchoolMode] = useState(true);
  const [versionName, setVersionName] = useState('');
  const [versionNote, setVersionNote] = useState('');
  const [activateOnSave, setActivateOnSave] = useState(true);
  const [savingVersion, setSavingVersion] = useState(false);

  // Sandbox
  const [sbComments, setSbComments] = useState('');
  const [sbVideoTitle, setSbVideoTitle] = useState('');
  const [sbRegion, setSbRegion] = useState('湖南·株洲');
  const [sbCreator, setSbCreator] = useState(false);
  const [sbLoading, setSbLoading] = useState(false);
  const [sbResult, setSbResult] = useState<any>(null);

  // Compare
  const [cmpVersionId, setCmpVersionId] = useState<string>('');
  const [cmpDataMode, setCmpDataMode] = useState<string>('');
  const [cmpChangeType, setCmpChangeType] = useState<string>('');
  const [cmpLegacyGrade, setCmpLegacyGrade] = useState<string>('');
  const [cmpNewGrade, setCmpNewGrade] = useState<string>('');
  const [cmpQuery, setCmpQuery] = useState<string>('');
  const [cmpPage, setCmpPage] = useState(1);
  const [cmpLoading, setCmpLoading] = useState(false);
  const [cmpData, setCmpData] = useState<any>(null);

  const hydrateConfig = (cfg: any) => {
    if (!cfg) return;
    setWeights({ ...(cfg.weights || {}) });
    setGradeS(Number(cfg.thresholds?.grade_s ?? 75));
    setGradeA(Number(cfg.thresholds?.grade_a ?? 50));
    setGradeB(Number(cfg.thresholds?.grade_b ?? 25));
    setSchoolMode(Boolean(cfg.school_mode));
  };

  const loadVersions = async () => {
    setLoading(true);
    try {
      const res = await api<any>('/api/scoring/versions');
      setVersions(res.versions || []);
      setActiveVersion(res.active_version || null);
      setLeadVersion(res.lead_scoring_version || null);
      setDimMeta(res.dimension_meta || []);
      setDefaultConfig(res.default_v4_config || null);
      const targetV4 = res.active_v4_version || (res.versions || []).find((v: ScoringVersion) => v.engine === 'v4');
      if (targetV4) {
        hydrateConfig(targetV4.config);
        setCmpVersionId((prev) => prev || String(targetV4.id));
      } else if (res.default_v4_config) {
        hydrateConfig(res.default_v4_config);
      }
    } catch (err: any) {
      message.error(err?.message || '读取评分版本失败');
    } finally {
      setLoading(false);
    }
  };

  const loadCompare = async (targetPage = cmpPage, overrideVersionId?: string) => {
    if (blindMode) return;
    setCmpLoading(true);
    try {
      const params = new URLSearchParams({ page: String(targetPage), page_size: '15' });
      const vid = overrideVersionId !== undefined ? overrideVersionId : cmpVersionId;
      if (vid) params.set('version_id', vid);
      if (cmpDataMode) params.set('data_mode', cmpDataMode);
      if (cmpChangeType) params.set('change_type', cmpChangeType);
      if (cmpLegacyGrade) params.set('legacy_grade', cmpLegacyGrade);
      if (cmpNewGrade) params.set('new_grade', cmpNewGrade);
      if (cmpQuery.trim()) params.set('q', cmpQuery.trim());
      const res = await api(`/api/scoring/compare?${params}`);
      setCmpData(res);
      setCmpPage(targetPage);
    } catch (err: any) {
      message.error(err?.message || '读取评分对比失败');
    } finally {
      setCmpLoading(false);
    }
  };

  useEffect(() => {
    loadVersions();
  }, []);

  useEffect(() => {
    if (!blindMode && cmpVersionId) {
      loadCompare(1);
    }
  }, [blindMode, cmpVersionId, cmpDataMode, cmpChangeType, cmpLegacyGrade, cmpNewGrade]);

  const weightSum = useMemo(
    () => Object.values(weights).reduce((acc, v) => acc + Number(v || 0), 0),
    [weights],
  );

  const handleSaveVersion = async () => {
    if (weightSum !== 100) {
      message.error(`总权重必须等于 100（当前 ${weightSum}）`);
      return;
    }
    if (!(gradeS > gradeA && gradeA > gradeB && gradeB > 0)) {
      message.error('阈值必须严格满足 S > A > B > 0');
      return;
    }
    setSavingVersion(true);
    try {
      await api('/api/scoring/versions', {
        method: 'POST',
        body: JSON.stringify({
          name: versionName.trim() || `自定义方案 ${new Date().toLocaleDateString()}`,
          note: versionNote.trim(),
          activate: activateOnSave,
          config: {
            weights,
            thresholds: { grade_s: gradeS, grade_a: gradeA, grade_b: gradeB },
            school_mode: schoolMode,
          },
        }),
      });
      message.success('新评分规则版本已保存');
      setVersionName('');
      setVersionNote('');
      await loadVersions();
      await loadCompare(1);
    } catch (err: any) {
      message.error(err?.message || '保存版本失败');
    } finally {
      setSavingVersion(false);
    }
  };

  const handleApplyToLeads = async (target: number | string, label: string) => {
    try {
      const payload = typeof target === 'number' ? { version_id: target } : { version_code: target };
      const res = await api<{ rescored?: number }>('/api/scoring/apply', {
        method: 'POST',
        body: JSON.stringify(payload),
      });
      message.success(`已将「${label}」应用到主线索池，重算 ${res.rescored ?? 0} 条线索`);
      await loadVersions();
      onScoringApplied();
    } catch (err: any) {
      message.error(err?.message || '应用评分版本失败');
    }
  };

  const handleRollbackLegacy = async () => {
    try {
      await api('/api/scoring/rollback-legacy', {
        method: 'POST',
        body: JSON.stringify({ apply_to_leads: true }),
      });
      message.success('已回退到旧版 v3 评分引擎并重算主线索池');
      await loadVersions();
      onScoringApplied();
    } catch (err: any) {
      message.error(err?.message || '回退失败');
    }
  };

  const handleRunSandbox = async () => {
    const comments = sbComments
      .split(/\r?\n/)
      .map((s) => s.trim())
      .filter(Boolean);
    if (!comments.length) {
      message.warning('请输入至少一条评论文本进行试算');
      return;
    }
    setSbLoading(true);
    try {
      const res = await api('/api/scoring/evaluate-text', {
        method: 'POST',
        body: JSON.stringify({
          comments,
          video_title: sbVideoTitle.trim(),
          author_region: sbRegion.trim(),
          is_creator: sbCreator,
          version_id: cmpVersionId ? Number(cmpVersionId) : undefined,
        }),
      });
      setSbResult(res);
    } catch (err: any) {
      message.error(err?.message || '试算失败');
    } finally {
      setSbLoading(false);
    }
  };

  const compareChartOption = useMemo<EChartsCoreOption>(() => {
    const s = cmpData?.summary;
    if (!s) return {};
    return {
      tooltip: { trigger: 'axis', axisPointer: { type: 'shadow' } },
      legend: { top: 0, right: 0, textStyle: { fontSize: 12, color: '#475569' } },
      grid: { left: 32, right: 16, top: 32, bottom: 24 },
      xAxis: { type: 'category', data: ['S 级', 'A 级', 'B 级', 'C 级'] },
      yAxis: { type: 'value', splitLine: { lineStyle: { color: '#eef2f7' } } },
      series: [
        {
          name: '旧引擎 v3',
          type: 'bar',
          barMaxWidth: 24,
          itemStyle: { color: '#94a3b8', borderRadius: [4, 4, 0, 0] },
          data: [0, s.legacy_grades?.A || 0, s.legacy_grades?.B || 0, s.legacy_grades?.C || 0],
        },
        {
          name: '新引擎 v4',
          type: 'bar',
          barMaxWidth: 24,
          itemStyle: { color: '#1e4d8c', borderRadius: [4, 4, 0, 0] },
          data: [
            s.new_grades?.S || 0,
            s.new_grades?.A || 0,
            s.new_grades?.B || 0,
            s.new_grades?.C || 0,
          ],
        },
      ],
    };
  }, [cmpData?.summary]);

  if (blindMode) {
    return (
      <div id="view-scoring" className="space-y-4">
        <div id="scoringBlindBanner" className="blind-banner">
          <ShieldAlert className="w-4 h-4 shrink-0" />
          <span>盲标模式已开启：已隐藏新旧自动评分并行对比与沙盒试算，避免自动分级影响人工标注判断。</span>
        </div>
      </div>
    );
  }

  const summary = cmpData?.summary;

  return (
    <div id="view-scoring" className="space-y-5">
      {/* Header Banner */}
      <div className="bg-white rounded-xl border border-[#e4eaf3] shadow-sm p-4 flex flex-wrap items-center justify-between gap-3">
        <div>
          <h2 className="m-0 text-[16px] font-bold text-navy-900">意向评分体系 · 本校招生版与新旧对比</h2>
          <p className="m-0 mt-1 text-[12.5px] text-slate-500">
            100 分制 7 维评分（S/A/B/C 四级），支持「株洲科技职业学院」本校直询、五大专业群与低分保底加权，一键应用到主线索池。
          </p>
        </div>
        <div className="flex flex-wrap items-center gap-2">
          <Tag color="blue" className="!m-0 !py-0.5">
            主线索池生效：{leadVersion ? `${leadVersion.version_code} · ${leadVersion.name}` : '—'}
          </Tag>
          <Popconfirm
            title="应用「株洲科技职业学院 · 本校招生版 (v4.0-school)」到主线索池？"
            description="将立即重算全库线索分数与等级，人工标注与跟进记录不受影响。"
            onConfirm={() => handleApplyToLeads('v4.0-school', '本校招生评分版')}
          >
            <Button type="primary" icon={<Sparkles className="w-3.5 h-3.5" />}>
              应用本校招生版
            </Button>
          </Popconfirm>
          <Popconfirm
            title="回退主线索池到旧版 v3 评分引擎？"
            onConfirm={handleRollbackLegacy}
          >
            <Button id="btnRollbackLegacy" icon={<RotateCcw className="w-3.5 h-3.5" />}>
              回退旧版 v3
            </Button>
          </Popconfirm>
        </div>
      </div>

      {/* Top Two-Column Grid: Config Editor & Version List */}
      <div className="scoring-top-grid">
        {/* Left: Weight & Threshold Editor */}
        <div className="bg-white rounded-xl border border-[#e4eaf3] shadow-sm overflow-hidden">
          <div className="px-4 py-3 bg-[#fafcff] border-b border-[#eef2f7] flex items-center justify-between">
            <span className="text-[14px] font-bold text-navy-900">100 分制权重与四级阈值</span>
            <Tag color={weightSum === 100 ? 'success' : 'error'} className="!m-0 tabular-nums">
              总权重 {weightSum} / 100
            </Tag>
          </div>
          <div id="scoringConfigForm" className="p-4 space-y-4">
            <div className="grid grid-cols-1 sm:grid-cols-2 gap-3">
              {dimMeta.map((dim) => (
                <div key={dim.key} className="p-2.5 rounded-lg bg-[#f8fafd] border border-slate-100 flex items-center justify-between gap-2">
                  <div className="min-w-0">
                    <div className="text-[12.5px] font-semibold text-navy-900">{dim.label}</div>
                    <div className="text-[11px] text-slate-400 truncate" title={dim.desc}>{dim.desc}</div>
                  </div>
                  <InputNumber
                    min={0}
                    max={100}
                    size="small"
                    style={{ width: 68 }}
                    value={weights[dim.key] ?? dim.default_weight}
                    onChange={(v) => setWeights((prev) => ({ ...prev, [dim.key]: Number(v ?? 0) }))}
                  />
                </div>
              ))}
            </div>

            <div className="grid grid-cols-4 gap-2.5">
              <div>
                <div className="text-[11.5px] text-slate-500 mb-1">S 级阈值 (≥)</div>
                <InputNumber min={1} max={100} value={gradeS} onChange={(v) => setGradeS(Number(v || 75))} className="w-full" />
              </div>
              <div>
                <div className="text-[11.5px] text-slate-500 mb-1">A 级阈值 (≥)</div>
                <InputNumber min={1} max={100} value={gradeA} onChange={(v) => setGradeA(Number(v || 50))} className="w-full" />
              </div>
              <div>
                <div className="text-[11.5px] text-slate-500 mb-1">B 级阈值 (≥)</div>
                <InputNumber min={1} max={100} value={gradeB} onChange={(v) => setGradeB(Number(v || 25))} className="w-full" />
              </div>
              <div>
                <div className="text-[11.5px] text-slate-500 mb-1">C 级范围</div>
                <Input value={`< ${gradeB} 分`} readOnly />
              </div>
            </div>

            <div className="grid grid-cols-2 gap-2.5">
              <Input placeholder="新版本名称，如：株科春季加权版" value={versionName} onChange={(e) => setVersionName(e.target.value)} />
              <Input placeholder="版本说明（选填）" value={versionNote} onChange={(e) => setVersionNote(e.target.value)} />
            </div>

            <div className="p-3 rounded-lg bg-gray-50 border border-gray-200/80 flex items-center justify-between gap-2">
              <span className="text-[12.5px] text-gray-800">
                <strong>开启「株洲科技职业学院」本校招生加权</strong>（直询/对口专业/低分保底加分，排斥民办封顶 C 类）
              </span>
              <Switch checked={schoolMode} onChange={setSchoolMode} />
            </div>

            <div className="flex flex-wrap items-center justify-between gap-2 pt-1">
              <Checkbox checked={activateOnSave} onChange={(e) => setActivateOnSave(e.target.checked)}>
                保存后设为当前激活规则
              </Checkbox>
              <Space>
                <Button size="small" onClick={() => defaultConfig && hydrateConfig(defaultConfig)}>
                  恢复默认
                </Button>
                <Button
                  type="primary"
                  size="small"
                  icon={<Check className="w-3.5 h-3.5" />}
                  loading={savingVersion}
                  onClick={handleSaveVersion}
                >
                  保存为新版本
                </Button>
              </Space>
            </div>
          </div>
        </div>

        {/* Right: Version List */}
        <div className="bg-white rounded-xl border border-[#e4eaf3] shadow-sm overflow-hidden flex flex-col">
          <div className="px-4 py-3 bg-[#fafcff] border-b border-[#eef2f7] flex items-center justify-between">
            <span className="text-[14px] font-bold text-navy-900">规则版本管理</span>
            <span className="text-[12px] text-slate-500">{versions.length} 个版本</span>
          </div>
          <div id="scoringVersionList" className="p-4 space-y-2.5 flex-1 overflow-y-auto max-h-[420px]">
            <Spin spinning={loading}>
              {versions.map((v) => {
                const isLead = leadVersion?.id === v.id;
                const isSelectedCmp = String(v.id) === cmpVersionId;
                return (
                  <div
                    key={v.id}
                    className={`p-3 rounded-lg border mb-2.5 ${
                      isLead ? 'bg-[#eff5fd] border-navy-600/40' : 'bg-[#fafcff] border-slate-200/80'
                    }`}
                  >
                    <div className="flex items-start justify-between gap-2">
                      <div className="min-w-0">
                        <div className="flex items-center gap-1.5 flex-wrap">
                          <span className="font-semibold text-[13px] text-navy-900">{v.name}</span>
                          <Tag className="!m-0 !text-[11px] font-mono">{v.version_code}</Tag>
                          {isLead && <Tag color="blue" className="!m-0 !text-[11px]">主线索池生效</Tag>}
                          {v.config?.school_mode && <Tag color="gold" className="!m-0 !text-[11px]">本校加权</Tag>}
                        </div>
                        {v.note && <div className="text-[11.5px] text-slate-500 mt-1">{v.note}</div>}
                      </div>
                      <Space size={4} className="shrink-0">
                        {v.engine === 'v4' && (
                          <Button
                            size="small"
                            type={isSelectedCmp ? 'primary' : 'default'}
                            ghost={isSelectedCmp}
                            onClick={() => {
                              setCmpVersionId(String(v.id));
                              hydrateConfig(v.config);
                            }}
                          >
                            对比
                          </Button>
                        )}
                        {!isLead && (
                          <Popconfirm
                            title={`将「${v.name}」应用到主线索池并重算全部线索？`}
                            onConfirm={() => handleApplyToLeads(v.id, v.name)}
                          >
                            <Button size="small" type="primary">
                              应用到线索池
                            </Button>
                          </Popconfirm>
                        )}
                      </Space>
                    </div>
                  </div>
                );
              })}
            </Spin>
          </div>
        </div>
      </div>

      {/* Text Sandbox */}
      <div className="bg-white rounded-xl border border-[#e4eaf3] shadow-sm overflow-hidden">
        <div className="px-4 py-3 bg-[#fafcff] border-b border-[#eef2f7] flex items-center justify-between">
          <span className="text-[14px] font-bold text-navy-900">文本并行试算沙盒（无写入）</span>
          <span className="text-[12px] text-slate-500">对比旧版 v3 与当前选定 v4 规则</span>
        </div>
        <div className="p-4 space-y-3">
          <div className="grid grid-cols-1 md:grid-cols-4 gap-3">
            <div className="md:col-span-2">
              <Input.TextArea
                rows={3}
                value={sbComments}
                onChange={(e) => setSbComments(e.target.value)}
                placeholder="输入评论内容（多条评论换行输入），例如：我中专明年2027年单招，平时210分报株洲科技职业学院无人机稳不稳？"
              />
            </div>
            <div className="space-y-2">
              <Input
                placeholder="视频标题（选填）"
                value={sbVideoTitle}
                onChange={(e) => setSbVideoTitle(e.target.value)}
              />
              <Input
                placeholder="作者 IP 属地（如：湖南·株洲）"
                value={sbRegion}
                onChange={(e) => setSbRegion(e.target.value)}
              />
            </div>
            <div className="flex flex-col justify-between">
              <Checkbox checked={sbCreator} onChange={(e) => setSbCreator(e.target.checked)}>
                模拟创作者 / 机构号
              </Checkbox>
              <Space>
                <Button
                  onClick={() => {
                    setSbComments('我中专平时210分，2027想报株洲科技职业学院无人机专业，学费多少好考吗？');
                    setSbVideoTitle('2027湖南单招院校推荐');
                    setSbRegion('湖南·株洲');
                    setSbCreator(false);
                  }}
                >
                  填入示例
                </Button>
                <Button
                  id="btnRunSandbox"
                  type="primary"
                  icon={<Sparkles className="w-3.5 h-3.5" />}
                  loading={sbLoading}
                  onClick={handleRunSandbox}
                >
                  并行试算
                </Button>
              </Space>
            </div>
          </div>

          {sbResult && (
            <div className="grid grid-cols-1 md:grid-cols-2 gap-4 pt-2 border-t border-slate-100">
              <div className="p-3.5 rounded-lg bg-slate-50 border border-slate-200/80 space-y-2">
                <div className="flex items-center justify-between">
                  <span className="font-semibold text-slate-700">旧引擎 v3 结果</span>
                  <span className={`grade-badge grade-${sbResult.legacy?.grade || 'C'}`}>
                    {sbResult.legacy?.grade} 类 · {sbResult.legacy?.score ?? 0} 分
                  </span>
                </div>
                <div className="text-[12px] text-slate-600 space-y-1">
                  {(sbResult.legacy?.signals || []).map((s: any, idx: number) => (
                    <div key={idx} className="flex justify-between">
                      <span>{s.label}</span>
                      <span className="font-mono">{s.points > 0 ? `+${s.points}` : s.points}</span>
                    </div>
                  ))}
                </div>
              </div>
              <div className="p-3.5 rounded-lg bg-[#f4f8fe] border border-[#c7dbf5] space-y-2">
                <div className="flex items-center justify-between">
                  <span className="font-semibold text-navy-900">新引擎 v4 结果</span>
                  <span className={`grade-badge grade-${sbResult.v4?.grade || 'C'}`}>
                    {sbResult.v4?.grade} 类 · {sbResult.v4?.score ?? 0} 分
                  </span>
                </div>
                <div className="dim-bars">
                  {(sbResult.v4?.dimensions || []).map((d: any) => (
                    <div key={d.key} className="text-[12px]">
                      <div className="flex justify-between text-slate-700 mb-0.5">
                        <span>{d.label}</span>
                        <span className="tabular-nums font-semibold">
                          {d.points} / {d.weight}
                        </span>
                      </div>
                      <Progress
                        percent={d.weight > 0 ? Math.round((d.points / d.weight) * 100) : 0}
                        showInfo={false}
                        size="small"
                        strokeColor="#1e4d8c"
                      />
                    </div>
                  ))}
                </div>
                {sbResult.v4?.school_bonus ? (
                  <Tag color="gold">本校加权：{sbResult.v4.school_bonus > 0 ? `+${sbResult.v4.school_bonus}` : sbResult.v4.school_bonus} 分</Tag>
                ) : null}
              </div>
            </div>
          )}
        </div>
      </div>

      {/* Parallel Compare Section */}
      <div className="bg-white rounded-xl border border-[#e4eaf3] shadow-sm overflow-hidden">
        <div className="px-4 py-3 bg-[#fafcff] border-b border-[#eef2f7] flex flex-wrap items-center justify-between gap-2">
          <span className="text-[14px] font-bold text-navy-900">新旧评分并行对比与迁移矩阵</span>
          <Space size={8} wrap>
            <Select
              size="small"
              value={cmpVersionId || undefined}
              onChange={(v) => setCmpVersionId(v)}
              style={{ width: 190 }}
              options={versions
                .filter((v) => v.engine === 'v4')
                .map((v) => ({ value: String(v.id), label: `${v.version_code} · ${v.name}` }))}
            />
            <Select
              size="small"
              allowClear
              placeholder="数据范围"
              value={cmpDataMode || undefined}
              onChange={(v) => setCmpDataMode(v || '')}
              style={{ width: 110 }}
              options={[
                { value: 'real', label: '仅真实数据' },
                { value: 'demo', label: '仅演示数据' },
              ]}
            />
            <Select
              size="small"
              allowClear
              placeholder="等级变化"
              value={cmpChangeType || undefined}
              onChange={(v) => setCmpChangeType(v || '')}
              style={{ width: 110 }}
              options={[
                { value: 'upgraded', label: '升级 (新>旧)' },
                { value: 'downgraded', label: '降级 (新<旧)' },
                { value: 'unchanged', label: '等级不变' },
              ]}
            />
            <Input
              size="small"
              allowClear
              placeholder="搜索昵称/评论…"
              value={cmpQuery}
              onChange={(e) => setCmpQuery(e.target.value)}
              onPressEnter={() => loadCompare(1)}
              style={{ width: 150 }}
            />
            <Button size="small" icon={<RefreshCw className="w-3.5 h-3.5" />} loading={cmpLoading} onClick={() => loadCompare(1)}>
              刷新
            </Button>
          </Space>
        </div>

        <div className="p-4 space-y-4">
          {summary && (
            <div id="scoringSummary" className="grid grid-cols-1 lg:grid-cols-2 gap-4">
              <div className="border border-slate-100 rounded-lg p-3">
                <div className="text-[13px] font-semibold text-navy-900 mb-2">
                  新旧等级分布对比（共 {summary.total} 条 · 升级 {summary.upgraded} · 降级 {summary.downgraded}）
                </div>
                <EChartBox option={compareChartOption} height={180} />
              </div>
              <div className="border border-slate-100 rounded-lg p-3">
                <div className="text-[13px] font-semibold text-navy-900 mb-2">等级迁移矩阵（行：旧 v3 → 列：新 v4）</div>
                <table className="matrix-table">
                  <thead>
                    <tr>
                      <th>旧 \ 新</th>
                      <th>新 S</th>
                      <th>新 A</th>
                      <th>新 B</th>
                      <th>新 C</th>
                    </tr>
                  </thead>
                  <tbody>
                    {(['A', 'B', 'C'] as const).map((lg) => (
                      <tr key={lg}>
                        <th>旧 {lg} 类</th>
                        {(['S', 'A', 'B', 'C'] as const).map((ng) => (
                          <td key={ng}>{summary.transition_matrix?.[lg]?.[ng] ?? 0}</td>
                        ))}
                      </tr>
                    ))}
                  </tbody>
                </table>
                <div className="mt-2 text-[11.5px] text-slate-500 flex flex-wrap gap-3 tabular-nums">
                  <span>旧均分：{summary.avg_legacy_score}</span>
                  <span>新均分：{summary.avg_new_score}</span>
                  <span>触发封顶：{summary.capped_count}</span>
                  <span>忽略视频年份：{summary.video_year_ignored_count}</span>
                </div>
              </div>
            </div>
          )}

          <div id="scoringCompareList">
            <Table
              rowKey="id"
              size="small"
              loading={cmpLoading}
              dataSource={cmpData?.items || []}
              pagination={{
                current: cmpPage,
                pageSize: 15,
                total: cmpData?.total || 0,
                onChange: (p) => loadCompare(p),
              }}
              columns={[
                { title: '线索用户', dataIndex: 'nickname', width: 130, ellipsis: true },
                {
                  title: '评论内容',
                  dataIndex: 'latest_text',
                  ellipsis: true,
                },
                {
                  title: '旧 v3',
                  width: 96,
                  render: (_, r: any) => (
                    <span className={`grade-badge grade-${r.legacy?.grade || 'C'}`}>
                      {r.legacy?.grade} · {r.legacy?.score}
                    </span>
                  ),
                },
                {
                  title: '新 v4',
                  width: 96,
                  render: (_, r: any) => (
                    <span className={`grade-badge grade-${r.v4?.grade || 'C'}`}>
                      {r.v4?.grade} · {r.v4?.score}
                    </span>
                  ),
                },
                {
                  title: '分差',
                  dataIndex: 'score_delta',
                  width: 72,
                  render: (d: number) => (
                    <span className={`font-semibold tabular-nums ${d > 0 ? 'text-emerald-700' : d < 0 ? 'text-red-600' : 'text-slate-400'}`}>
                      {d > 0 ? `+${d}` : d}
                    </span>
                  ),
                },
                {
                  title: '本校适配',
                  width: 120,
                  render: (_, r: any) =>
                    r.v4?.school_adjustment?.school_fit_label ? (
                      <Tag color={r.v4.school_adjustment.school_fit === 'mismatch' ? 'red' : 'gold'} className="!m-0">
                        {r.v4.school_adjustment.school_fit_label}
                      </Tag>
                    ) : (
                      '—'
                    ),
                },
              ]}
            />
          </div>
        </div>
      </div>
    </div>
  );
};
