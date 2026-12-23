import React, { useMemo, useRef, useState } from 'react';
import { Alert, Button, Input, Select, Space, Table, Tag, message } from 'antd';
import { Database, FileUp, Sparkles } from 'lucide-react';
import { api, parseCSV } from '../api/client';

interface ImportViewProps {
  onImportDone: () => void;
}

const EXAMPLE_JSON = JSON.stringify(
  [
    {
      nickname: '湘潭中专小周',
      author_id: 'demo_import_001',
      author_region: '湖南·湘潭',
      text: '我中专二年级2027单招，平时210分报株洲科技职业学院无人机专业稳吗？',
      keyword: '株洲科技职业学院',
      video_title: '2027湖南单招民办大专推荐',
    },
    {
      nickname: '株洲家长李姐',
      author_id: 'demo_import_002',
      author_region: '湖南·株洲',
      text: '请问株洲科技职业学院新能源和轨道交通学费多少？可以私信发招生简章吗',
      keyword: '株洲单招',
      video_title: '株洲本地高职单招专业介绍',
    },
  ],
  null,
  2,
);

export const ImportView: React.FC<ImportViewProps> = ({ onImportDone }) => {
  const [rawText, setRawText] = useState('');
  const [dataMode, setDataMode] = useState<'real' | 'demo'>('real');
  const [importing, setImporting] = useState(false);
  const [result, setResult] = useState<any>(null);
  const fileRef = useRef<HTMLInputElement | null>(null);

  const parsed = useMemo(() => {
    const t = rawText.trim();
    if (!t) return { records: [], error: '' };
    if (t.startsWith('[') || t.startsWith('{')) {
      try {
        const obj = JSON.parse(t);
        const list = Array.isArray(obj) ? obj : Array.isArray(obj?.records) ? obj.records : [];
        return { records: list, error: list.length ? '' : 'JSON 中未找到记录数组' };
      } catch (e: any) {
        return { records: [], error: `JSON 解析失败：${e?.message || ''}` };
      }
    }
    const csvRows = parseCSV(t);
    return { records: csvRows, error: csvRows.length ? '' : '未识别到有效的 JSON 或 CSV 行' };
  }, [rawText]);

  const handleFileChange = (file?: File) => {
    if (!file) return;
    const reader = new FileReader();
    reader.onload = () => setRawText(String(reader.result || ''));
    reader.readAsText(file, 'utf-8');
  };

  const handleImport = async () => {
    if (!parsed.records.length) {
      message.warning(parsed.error || '请先输入或上传有效数据');
      return;
    }
    setImporting(true);
    try {
      const res = await api('/api/import', {
        method: 'POST',
        body: JSON.stringify({ records: parsed.records, data_mode: dataMode }),
      });
      setResult(res);
      message.success(`导入完成：新增 ${res.new_leads ?? 0} 条，更新 ${res.updated_leads ?? 0} 条`);
      onImportDone();
    } catch (err: any) {
      message.error(err?.message || '导入失败');
    } finally {
      setImporting(false);
    }
  };

  return (
    <div id="view-import" className="grid grid-cols-1 xl:grid-cols-3 gap-5">
      <div className="xl:col-span-2 bg-white rounded-xl border border-[#e4eaf3] shadow-sm p-5 space-y-4">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <div>
            <h2 className="m-0 text-[15.5px] font-bold text-navy-900">导入外部采集结果（JSON / CSV）</h2>
            <p className="m-0 mt-0.5 text-[12.5px] text-slate-500">支持将其他工具导出的评论数据批量去重、过滤并自动执行本校评分入库。</p>
          </div>
          <Space>
            <Button size="small" icon={<Sparkles className="w-3.5 h-3.5" />} onClick={() => setRawText(EXAMPLE_JSON)}>
              填入示例
            </Button>
            <input
              ref={fileRef}
              type="file"
              accept=".json,.csv,application/json,text/csv"
              className="hidden"
              onChange={(e) => handleFileChange(e.target.files?.[0])}
            />
            <Button size="small" icon={<FileUp className="w-3.5 h-3.5" />} onClick={() => fileRef.current?.click()}>
              读取 JSON / CSV 文件
            </Button>
          </Space>
        </div>

        <Input.TextArea
          rows={13}
          value={rawText}
          onChange={(e) => setRawText(e.target.value)}
          className="font-mono text-[12.5px]"
          placeholder='在此粘贴 JSON 数组或 CSV 文本，例如：[{"nickname":"...","text":"..."}]'
        />

        <div className="flex flex-wrap items-center justify-between gap-3">
          <div className="flex items-center gap-3 text-[12.5px]">
            <span className="text-slate-500">数据标记：</span>
            <Select
              size="small"
              value={dataMode}
              onChange={setDataMode}
              style={{ width: 110 }}
              options={[
                { value: 'real', label: '真实数据' },
                { value: 'demo', label: '演示数据' },
              ]}
            />
            {parsed.records.length > 0 ? (
              <Tag color="blue" className="!m-0 tabular-nums">已解析 {parsed.records.length} 条记录</Tag>
            ) : parsed.error ? (
              <span className="text-red-600">{parsed.error}</span>
            ) : (
              <span className="text-slate-400">等待输入</span>
            )}
          </div>
          <Button
            type="primary"
            icon={<Database className="w-4 h-4" />}
            loading={importing}
            disabled={!parsed.records.length}
            onClick={handleImport}
          >
            导入并评分
          </Button>
        </div>

        {result && (
          <Alert
            type="success"
            showIcon
            message={`导入完成：新增线索 ${result.new_leads ?? 0} 条 · 更新线索 ${result.updated_leads ?? 0} 条 · 新证据 ${result.new_evidence ?? 0} 条 · 跳过 ${result.skipped ?? 0} 条`}
          />
        )}
      </div>

      <div className="space-y-4">
        <div className="bg-white rounded-xl border border-[#e4eaf3] shadow-sm p-4">
          <h3 className="m-0 text-[14px] font-bold text-navy-900 mb-3">字段规范（仅 text 必填）</h3>
          <Table
            size="small"
            pagination={false}
            rowKey="field"
            dataSource={[
              { field: 'text', desc: '评论正文（必填）' },
              { field: 'nickname', desc: '用户昵称，缺省记为“抖音用户”' },
              { field: 'author_id', desc: '平台用户 ID，用于去重合并' },
              { field: 'author_region', desc: 'IP 属地，如“湖南·株洲”' },
              { field: 'keyword', desc: '来源关键词' },
              { field: 'video_title', desc: '视频标题，辅助判断场景' },
              { field: 'profile_url', desc: '抖音个人主页链接' },
              { field: 'is_creator', desc: 'true 表示机构/创作者号' },
            ]}
            columns={[
              { title: '字段名', dataIndex: 'field', width: 110, render: (v) => <code className="text-navy-700 font-semibold">{v}</code> },
              { title: '说明', dataIndex: 'desc' },
            ]}
          />
        </div>
        <div className="bg-white rounded-xl border border-[#e4eaf3] shadow-sm p-4 space-y-2 text-[12.5px] text-slate-600">
          <h3 className="m-0 text-[14px] font-bold text-navy-900 mb-1">本地接口直连</h3>
          <p className="m-0 leading-relaxed">
            支持通过本地 HTTP 接口 <code className="px-1.5 py-0.5 rounded bg-slate-100 text-navy-900">POST /api/ingest</code> 直接写入 JSON：
            <code className="ml-1 px-1.5 py-0.5 rounded bg-slate-100 text-navy-900">{`{"records":[...]}`}</code>
          </p>
        </div>
      </div>
    </div>
  );
};
