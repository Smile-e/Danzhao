import React, { useEffect, useMemo, useState } from 'react';
import {
  Button,
  Checkbox,
  Input,
  InputNumber,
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
import { Filter, ShieldAlert, Users } from 'lucide-react';
import { ANNOTATION_LABELS, api, fmtPct } from '../api/client';
import { EChartBox } from '../components/EChartBox';

interface EvaluationViewProps {
  blindMode: boolean;
  onToggleBlindMode: (on: boolean) => void;
  onGoReviewLeads: (grade: string, annotation: string) => void;
  refreshToken: number;
}

export const EvaluationView: React.FC<EvaluationViewProps> = ({
  blindMode,
  onToggleBlindMode,
  onGoReviewLeads,
  refreshToken,
}) => {
  const [loading, setLoading] = useState(false);
  const [evalData, setEvalData] = useState<any>(null);

  // Sampling state
  const [sampleGrade, setSampleGrade] = useState('B,C');
  const [sampleLimit, setSampleLimit] = useState(10);
  const [sampleSeed, setSampleSeed] = useState('');
  const [sampleOnlyUnannotated, setSampleOnlyUnannotated] = useState(true);
  const [sampling, setSampling] = useState(false);
  const [sampleResult, setSampleResult] = useState<any>(null);

  const loadEvaluation = async () => {
    setLoading(true);
    try {
      const qs = blindMode ? '?blind=1' : '';
      const res = await api(`/api/annotations/evaluation${qs}`);
      setEvalData(res);
    } catch (err: any) {
      message.error(err?.message || '读取评估指标失败');
    } finally {
      setLoading(false);
    }
  };

  useEffect(() => {
    loadEvaluation();
  }, [blindMode, refreshToken]);

  const handleRunSample = async () => {
    setSampling(true);
    try {
      const res = await api('/api/annotations/sample', {
        method: 'POST',
        body: JSON.stringify({
          grade: blindMode ? 'B,C' : sampleGrade,
          limit: sampleLimit,
          seed: sampleSeed.trim() || undefined,
          only_unannotated: sampleOnlyUnannotated,
          blind: blindMode,
        }),
      });
      setSampleResult(res);
      if (res.seed && !sampleSeed.trim()) setSampleSeed(String(res.seed));
    } catch (err: any) {
      message.error(err?.message || '抽取样本失败');
    } finally {
      setSampling(false);
    }
  };

  const labelChartOption = useMemo<EChartsCoreOption>(() => {
    const labels = evalData?.labels || {};
    const names = ANNOTATION_LABELS.map((l) => l.label);
    const values = ANNOTATION_LABELS.map((l) => Number(labels[l.key] || 0));
    return {
      tooltip: { trigger: 'axis', axisPointer: { type: 'shadow' } },
      grid: { left: 32, right: 16, top: 16, bottom: 28 },
      xAxis: { type: 'category', data: names, axisLabel: { color: '#475569', fontSize: 12 } },
      yAxis: { type: 'value', minInterval: 1, splitLine: { lineStyle: { color: '#eef2f7' } } },
      series: [
        {
          type: 'bar',
          barMaxWidth: 36,
          data: values.map((v, i) => ({
            value: v,
            itemStyle: {
              borderRadius: [6, 6, 0, 0],
              color: i === 0 ? '#16803c' : i === 1 ? '#1e4d8c' : i === 5 ? '#c59b3b' : '#94a3b8',
            },
          })),
          label: { show: true, position: 'top', color: '#334155', fontSize: 12, fontWeight: 600 },
        },
      ],
    };
  }, [evalData?.labels]);

  const gradesObj = evalData?.grades || {};
  const mis = evalData?.misjudged || {};

  return (
    <div id="view-evaluation" className="space-y-4">
      <div className="bg-white rounded-xl border border-[#e4eaf3] shadow-sm p-4 flex flex-wrap items-center justify-between gap-3">
        <div>
          <h2 className="m-0 text-[16px] font-bold text-navy-900">人工标注与评分准确率评估</h2>
          <p className="m-0 mt-1 text-[12.5px] text-slate-500">
            {evalData?.scope?.description || '仅评估真实线索（已自动排除演示与回收站线索）；无法判断单列统计，不计入误判与漏判。'}
          </p>
        </div>
        <label className="inline-flex items-center gap-2 text-[13px] font-medium text-navy-900 cursor-pointer">
          <Switch id="toggleBlindModeEval" checked={blindMode} onChange={onToggleBlindMode} />
          <span>盲标模式</span>
        </label>
      </div>

      {blindMode && (
        <div className="blind-banner">
          <ShieldAlert className="w-4 h-4 shrink-0" />
          <span>盲标模式已开启：自动评分、分级、画像、误判统计与分层样本等级均已隐藏，仅显示人工标注进度。</span>
        </div>
      )}

      <Spin spinning={loading}>
        {/* Progress Summary */}
        <div className="bg-white rounded-xl border border-[#e4eaf3] shadow-sm p-4 space-y-3">
          <div className="eval-progress-grid tabular-nums">
            <div className="p-3 rounded-lg bg-[#f8fafd] border border-slate-100">
              <div className="text-[12px] text-slate-500">评估范围真实线索</div>
              <div className="text-[24px] font-bold text-navy-900 mt-1">{evalData?.total ?? 0}</div>
            </div>
            <div className="p-3 rounded-lg bg-[#f8fafd] border border-slate-100">
              <div className="text-[12px] text-slate-500">已完成标注</div>
              <div className="text-[24px] font-bold text-emerald-700 mt-1">{evalData?.annotated ?? 0}</div>
            </div>
            <div className="p-3 rounded-lg bg-[#f8fafd] border border-slate-100">
              <div className="text-[12px] text-slate-500">有效标注（不含无法判断）</div>
              <div className="text-[24px] font-bold text-navy-700 mt-1">{evalData?.valid_annotated ?? 0}</div>
            </div>
            <div className="p-3 rounded-lg bg-[#f8fafd] border border-slate-100">
              <div className="text-[12px] text-slate-500">待标注</div>
              <div className="text-[24px] font-bold text-amber-700 mt-1">{evalData?.unannotated ?? 0}</div>
            </div>
            <div className="p-3 rounded-lg bg-[#f8fafd] border border-slate-100">
              <div className="text-[12px] text-slate-500">标注覆盖率</div>
              <div className="text-[24px] font-bold text-navy-900 mt-1">{fmtPct(evalData?.coverage)}</div>
            </div>
          </div>
          <Progress
            percent={Math.round(Number(evalData?.coverage || 0) * 100)}
            strokeColor="#1e4d8c"
            showInfo={false}
          />
        </div>

        {/* Per-Grade Precision Cards (hidden in blind mode) */}
        {!blindMode && (
          <div id="evalGradeCards" className="eval-grid mt-4">
            {(['S', 'A', 'B', 'C'] as const).map((g) => {
              const row = gradesObj[g];
              if (!row) return null;
              return (
                <div key={g} className="bg-white rounded-xl border border-[#e4eaf3] shadow-sm p-4 space-y-2 tabular-nums">
                  <div className="flex items-center justify-between">
                    <span className={`grade-badge grade-${g}`}>{g} 类线索</span>
                    <span className="text-[12px] text-slate-500">共 {row.total ?? 0} 条</span>
                  </div>
                  <div className="text-[24px] font-bold text-navy-900">{fmtPct(row.high_intent_rate)}</div>
                  <div className="text-[12px] text-slate-500">
                    高意向精确率（高意向 {row.high_intent ?? 0} / 有效标注 {row.valid_annotated ?? 0}）
                  </div>
                  <div className="text-[11.5px] text-slate-400">
                    已标 {row.annotated ?? 0} · 未标 {row.unannotated ?? 0}
                  </div>
                </div>
              );
            })}
          </div>
        )}

        {/* Misjudged & Label Distribution */}
        <div className="grid grid-cols-1 lg:grid-cols-2 gap-4 mt-4">
          {!blindMode && (
            <div id="evalMisjudgedCard" className="bg-white rounded-xl border border-[#e4eaf3] shadow-sm p-4 space-y-3">
              <div className="flex items-center justify-between">
                <h3 className="m-0 text-[14.5px] font-bold text-navy-900">误判与漏判统计</h3>
                <span className="text-[11.5px] text-slate-400">无法判断单列，不计入误判</span>
              </div>
              <div className="grid grid-cols-3 gap-3 tabular-nums">
                <div className="p-3 rounded-lg bg-red-50/60 border border-red-200/70">
                  <div className="text-[12px] text-red-700">高意向误判（S/A 非高意向）</div>
                  <div className="text-[22px] font-bold text-red-700 mt-1">{mis.false_positive_total ?? 0}</div>
                </div>
                <div className="p-3 rounded-lg bg-amber-50/70 border border-amber-200/70">
                  <div className="text-[12px] text-amber-800">低分漏判（B/C 实为高意向）</div>
                  <div className="text-[22px] font-bold text-amber-800 mt-1">{mis.missed_total ?? 0}</div>
                </div>
                <div className="p-3 rounded-lg bg-slate-50 border border-slate-200">
                  <div className="text-[12px] text-slate-600">无法判断（单列）</div>
                  <div className="text-[22px] font-bold text-slate-700 mt-1">{mis.unknown_total ?? 0}</div>
                </div>
              </div>
              {mis.definition && (
                <div className="text-[12px] text-slate-500 leading-relaxed space-y-1">
                  {typeof mis.definition === 'string' ? (
                    <div>{mis.definition}</div>
                  ) : (
                    Object.values(mis.definition)
                      .filter(Boolean)
                      .map((line: any, idx: number) => <div key={idx}>• {String(line)}</div>)
                  )}
                </div>
              )}
            </div>
          )}

          <div className="bg-white rounded-xl border border-[#e4eaf3] shadow-sm p-4">
            <h3 className="m-0 text-[14.5px] font-bold text-navy-900 mb-2">人工标签分布</h3>
            <EChartBox option={labelChartOption} height={190} />
          </div>
        </div>

        {/* Stratified B/C Sampling */}
        <div className="bg-white rounded-xl border border-[#e4eaf3] shadow-sm p-4 space-y-3 mt-4">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <div>
              <h3 className="m-0 text-[14.5px] font-bold text-navy-900">B / C 分层随机抽样复核</h3>
              <p className="m-0 text-[12px] text-slate-500">
                同一随机种子可复现同批真实样本；盲标模式下自动禁用单层选择并混合打乱。
              </p>
            </div>
            <Space>
              <Button id="btnReviewA" type="primary" icon={<Users className="w-3.5 h-3.5" />} onClick={() => onGoReviewLeads('A', 'unannotated')}>
                优先复核 A 类未标注
              </Button>
              <Button id="btnReviewUnannotated" onClick={() => onGoReviewLeads('', 'unannotated')}>
                查看全部未标注线索
              </Button>
            </Space>
          </div>

          <div className="flex flex-wrap items-center gap-3 p-3 rounded-lg bg-[#f8fafd] border border-slate-100">
            <Select
              id="sampleGrade"
              disabled={blindMode}
              value={blindMode ? 'B,C' : sampleGrade}
              onChange={setSampleGrade}
              style={{ width: 140 }}
              options={[
                { value: 'B,C', label: 'B + C 分层' },
                { value: 'B', label: '仅 B 类' },
                { value: 'C', label: '仅 C 类' },
              ]}
            />
            <div className="flex items-center gap-1.5 text-[12.5px]">
              <span className="text-slate-500">每层条数</span>
              <InputNumber id="sampleLimit" min={1} max={100} value={sampleLimit} onChange={(v) => setSampleLimit(Number(v || 10))} style={{ width: 80 }} />
            </div>
            <Input
              id="sampleSeed"
              placeholder="随机种子（留空自动生成）"
              value={sampleSeed}
              onChange={(e) => setSampleSeed(e.target.value)}
              style={{ width: 190 }}
            />
            <Checkbox checked={sampleOnlyUnannotated} onChange={(e) => setSampleOnlyUnannotated(e.target.checked)}>
              仅抽未标注
            </Checkbox>
            <Button id="btnRunSample" type="primary" icon={<Filter className="w-3.5 h-3.5" />} loading={sampling} onClick={handleRunSample}>
              抽取样本
            </Button>
          </div>

          {blindMode && (
            <div id="sampleBlindHint" className="text-[12px] text-amber-800 bg-amber-50 border border-amber-200 rounded-lg px-3 py-2">
              盲标模式：已禁用单层选择，自动混合 B/C 两层并打乱顺序；样本不显示分层等级。
            </div>
          )}

          {sampleResult && (
            <Table
              size="small"
              rowKey="id"
              pagination={false}
              dataSource={sampleResult.items || []}
              columns={[
                { title: '昵称', dataIndex: 'nickname', width: 140 },
                ...(!blindMode
                  ? [
                      {
                        title: '层级',
                        dataIndex: 'grade',
                        width: 80,
                        render: (g: string) => <span className={`grade-badge grade-${g}`}>{g}</span>,
                      },
                    ]
                  : []),
                { title: '最新评论', dataIndex: 'latest_text', ellipsis: true },
                {
                  title: '人工标注',
                  width: 110,
                  render: (_, r: any) =>
                    r.annotation ? <Tag color="blue">{r.annotation.label_text || r.annotation.label}</Tag> : <span className="text-slate-400">未标注</span>,
                },
              ]}
            />
          )}
        </div>
      </Spin>
    </div>
  );
};
