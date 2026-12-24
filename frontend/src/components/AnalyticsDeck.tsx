import React, { useMemo, useState } from 'react';
import { Button, Segmented } from 'antd';
import { ChevronDown, ChevronUp } from 'lucide-react';
import type { EChartsCoreOption } from 'echarts/core';
import { EChartBox } from './EChartBox';
import type { LeadFilters, OverviewData } from '../types/radar';

interface AnalyticsDeckProps {
  overview: OverviewData | null;
  filters: LeadFilters;
  blindMode: boolean;
  onToggleFilter: (key: keyof LeadFilters, value: string) => void;
}

function buildHBarOption(
  items: Array<{ label: string; count: number }>,
  activeValue: string,
  emptyText: string,
): EChartsCoreOption {
  const sliced = items.slice(0, 6);
  if (!sliced.length) {
    return {
      title: {
        text: emptyText,
        left: 'center',
        top: 'middle',
        textStyle: { color: '#9ca3af', fontSize: 12, fontWeight: 400 },
      },
    };
  }
  const reversed = [...sliced].reverse();
  return {
    tooltip: {
      trigger: 'axis',
      axisPointer: { type: 'shadow' },
      backgroundColor: 'rgba(29, 29, 31, 0.92)',
      borderWidth: 0,
      textStyle: { color: '#fff', fontSize: 12 },
      formatter: (params: any) => {
        const p = Array.isArray(params) ? params[0] : params;
        return `${p.name}：<b>${p.value}</b> 条`;
      },
    },
    grid: { left: 4, right: 28, top: 6, bottom: 4, containLabel: true },
    xAxis: { type: 'value', show: false },
    yAxis: {
      type: 'category',
      data: reversed.map((i) => i.label),
      axisLine: { show: false },
      axisTick: { show: false },
      axisLabel: { color: '#6e6e73', fontSize: 12, width: 88, overflow: 'truncate' },
    },
    series: [
      {
        type: 'bar',
        barWidth: 9,
        cursor: 'pointer',
        showBackground: true,
        backgroundStyle: { color: '#f2f2f7', borderRadius: 99 },
        label: { show: true, position: 'right', color: '#6e6e73', fontSize: 11.5, fontWeight: 500 },
        data: reversed.map((i) => ({
          value: i.count,
          name: i.label,
          itemStyle: {
            borderRadius: 99,
            color: activeValue === i.label ? '#0071e3' : '#1d1d1f',
          },
        })),
      },
    ],
  };
}

export const AnalyticsDeck: React.FC<AnalyticsDeckProps> = ({
  overview,
  filters,
  blindMode,
  onToggleFilter,
}) => {
  const [expanded, setExpanded] = useState(false);
  const [tab, setTab] = useState<'profile' | 'source'>('profile');

  const kpis = overview?.kpis;
  const total = kpis?.total || 0;
  const saCount = (kpis?.grade_s || 0) + (kpis?.grade_a || 0);
  const saPct = total > 0 ? Math.round((saCount / total) * 100) : 0;

  const personaOption = useMemo(
    () => buildHBarOption((overview?.personas || []).map((x) => ({ label: x.name, count: x.count })), filters.persona, '暂无画像数据'),
    [overview?.personas, filters.persona],
  );
  const needOption = useMemo(
    () => buildHBarOption((overview?.needs || []).map((x) => ({ label: x.name, count: x.count })), filters.need_type, '暂无需求分类'),
    [overview?.needs, filters.need_type],
  );
  const yearOption = useMemo(
    () => buildHBarOption((overview?.years || []).map((x) => ({ label: x.name, count: x.count })), filters.year_tag, '暂无年份数据'),
    [overview?.years, filters.year_tag],
  );
  const regionOption = useMemo(
    () => buildHBarOption((overview?.regions || []).map((x) => ({ label: x.region, count: x.count })), filters.region, '暂无地域数据'),
    [overview?.regions, filters.region],
  );
  const keywordOption = useMemo(
    () => buildHBarOption((overview?.keywords || []).map((x) => ({ label: x.keyword, count: x.count })), filters.keyword, '暂无来源数据'),
    [overview?.keywords, filters.keyword],
  );

  const donutOption = useMemo<EChartsCoreOption>(() => {
    const s = kpis?.grade_s || 0;
    const a = kpis?.grade_a || 0;
    const b = kpis?.grade_b || 0;
    const c = kpis?.grade_c || 0;
    const data = [
      ...(s > 0 ? [{ value: s, name: 'S 极高意向', grade: 'S', itemStyle: { color: '#1d1d1f' } }] : []),
      { value: a, name: 'A 高意向', grade: 'A', itemStyle: { color: '#0071e3' } },
      { value: b, name: 'B 可培育', grade: 'B', itemStyle: { color: '#8e8e93' } },
      { value: c, name: 'C 低意向', grade: 'C', itemStyle: { color: '#e5e5ea' } },
    ];
    return {
      tooltip: {
        trigger: 'item',
        backgroundColor: 'rgba(29, 29, 31, 0.92)',
        borderWidth: 0,
        textStyle: { color: '#fff', fontSize: 12 },
        formatter: '{b}：<b>{c}</b> 条 ({d}%)',
      },
      legend: {
        orient: 'vertical',
        right: 6,
        top: 'middle',
        itemWidth: 8,
        itemHeight: 8,
        icon: 'circle',
        textStyle: { color: '#6e6e73', fontSize: 12 },
      },
      series: [
        {
          type: 'pie',
          radius: ['60%', '80%'],
          center: ['33%', '50%'],
          itemStyle: { borderRadius: 4, borderColor: '#fff', borderWidth: 2 },
          label: {
            show: true,
            position: 'center',
            formatter: `{num|${saPct}%}\n{sub|S+A 占比}`,
            rich: {
              num: { fontSize: 17, fontWeight: 600, color: '#1d1d1f', lineHeight: 22 },
              sub: { fontSize: 11, color: '#86868b', lineHeight: 16 },
            },
          },
          data,
        },
      ],
    };
  }, [kpis, saPct]);

  if (blindMode) return null;

  return (
    <div className="bg-white rounded-[10px] border border-gray-200 overflow-hidden">
      <div className="flex flex-wrap items-center justify-between gap-3 px-4 py-2.5 border-b border-gray-100">
        <div className="flex items-center gap-3">
          <span className="text-[13px] font-medium text-gray-800">生源结构分析</span>
          {expanded && (
            <Segmented
              size="small"
              value={tab}
              onChange={(v) => setTab(v as 'profile' | 'source')}
              options={[
                { label: '画像与需求', value: 'profile' },
                { label: '意向与来源', value: 'source' },
              ]}
            />
          )}
        </div>
        <div className="flex items-center gap-4 text-[12.5px] text-gray-500 tabular-nums">
          <span>高意向占比 <strong className="text-gray-900 font-semibold">{saPct}%</strong></span>
          <span className="text-gray-200">|</span>
          <span>已转化 <strong className="text-gray-900 font-semibold">{kpis?.converted || 0}</strong></span>
          <span className="text-gray-200">|</span>
          <span>评论证据 <strong className="text-gray-900 font-semibold">{kpis?.evidences || 0}</strong></span>
          <Button
            type="text"
            size="small"
            className="!px-1.5 !h-6 text-[12px] text-gray-500 hover:!text-gray-900"
            onClick={() => setExpanded((e) => !e)}
          >
            <span className="inline-flex items-center gap-1">
              {expanded ? '收起' : '展开图表'}
              {expanded ? <ChevronUp className="w-3.5 h-3.5" /> : <ChevronDown className="w-3.5 h-3.5" />}
            </span>
          </Button>
        </div>
      </div>

      {expanded && (
        <div className="p-4 grid grid-cols-1 md:grid-cols-3 gap-6">
          {tab === 'profile' ? (
            <>
              <div>
                <div className="flex items-center justify-between mb-1">
                  <span className="text-[12.5px] font-medium text-gray-700">人群画像</span>
                  <span className="text-[11px] text-gray-400">点击筛选</span>
                </div>
                <EChartBox option={personaOption} height={160} onItemClick={(p) => p?.name && onToggleFilter('persona', p.name)} />
              </div>
              <div>
                <div className="flex items-center justify-between mb-1">
                  <span className="text-[12.5px] font-medium text-gray-700">核心需求</span>
                  <span className="text-[11px] text-gray-400">点击筛选</span>
                </div>
                <EChartBox option={needOption} height={160} onItemClick={(p) => p?.name && onToggleFilter('need_type', p.name)} />
              </div>
              <div>
                <div className="flex items-center justify-between mb-1">
                  <span className="text-[12.5px] font-medium text-gray-700">目标年份</span>
                  <span className="text-[11px] text-gray-400">点击筛选</span>
                </div>
                <EChartBox option={yearOption} height={160} onItemClick={(p) => p?.name && onToggleFilter('year_tag', p.name)} />
              </div>
            </>
          ) : (
            <>
              <div>
                <div className="flex items-center justify-between mb-1">
                  <span className="text-[12.5px] font-medium text-gray-700">意向等级</span>
                  <span className="text-[11px] text-gray-400">点击筛选</span>
                </div>
                <EChartBox option={donutOption} height={160} onItemClick={(p) => p?.data?.grade && onToggleFilter('grade', p.data.grade)} />
              </div>
              <div>
                <div className="flex items-center justify-between mb-1">
                  <span className="text-[12.5px] font-medium text-gray-700">地域分布</span>
                  <span className="text-[11px] text-gray-400">Top 6</span>
                </div>
                <EChartBox option={regionOption} height={160} onItemClick={(p) => p?.name && onToggleFilter('region', p.name)} />
              </div>
              <div>
                <div className="flex items-center justify-between mb-1">
                  <span className="text-[12.5px] font-medium text-gray-700">关键词来源</span>
                  <span className="text-[11px] text-gray-400">Top 6</span>
                </div>
                <EChartBox option={keywordOption} height={160} onItemClick={(p) => p?.name && onToggleFilter('keyword', p.name)} />
              </div>
            </>
          )}
        </div>
      )}
    </div>
  );
};
