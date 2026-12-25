import { LeadFilters } from '../types/radar';

export async function api<T = any>(path: string, options: RequestInit = {}): Promise<T> {
  const init: RequestInit = {
    method: options.method || 'GET',
    headers: { ...(options.headers || {}) },
  };
  if (options.body !== undefined) {
    (init.headers as Record<string, string>)['Content-Type'] = 'application/json';
    init.body = typeof options.body === 'string' ? options.body : JSON.stringify(options.body);
  }
  const response = await fetch(path, init);
  let data: any = {};
  try {
    data = await response.json();
  } catch {
    data = {};
  }
  if (!response.ok || data.ok === false) {
    throw new Error(data.error || `请求失败（${response.status}）`);
  }
  return data as T;
}

export function parseDownloadFilename(contentDisposition: string | null, fallbackName: string): string {
  const cd = String(contentDisposition || '');
  const utf8Match = cd.match(/filename\*=UTF-8''([^;\s]+)/i);
  if (utf8Match) {
    try {
      return decodeURIComponent(utf8Match[1]);
    } catch {
      /* fallback */
    }
  }
  const plainMatch = cd.match(/filename="([^"]+)"/i) || cd.match(/filename=([^;\s]+)/i);
  return plainMatch ? plainMatch[1] : fallbackName;
}

export async function downloadExportFile(
  url: string,
  fallbackName: string,
): Promise<{ filename: string }> {
  const response = await fetch(url, { method: 'GET', cache: 'no-store' });
  if (!response.ok) {
    let errMsg = `导出失败（HTTP ${response.status}）`;
    try {
      const data = await response.json();
      if (data && data.error) errMsg = data.error;
    } catch {
      /* ignore */
    }
    throw new Error(errMsg);
  }
  const blob = await response.blob();
  const filename = parseDownloadFilename(response.headers.get('Content-Disposition'), fallbackName);
  const blobUrl = window.URL.createObjectURL(blob);
  try {
    const a = document.createElement('a');
    a.href = blobUrl;
    a.download = filename;
    document.body.appendChild(a);
    a.click();
    a.remove();
  } finally {
    window.setTimeout(() => window.URL.revokeObjectURL(blobUrl), 4000);
  }
  return { filename };
}

export async function copyText(text: string): Promise<boolean> {
  if (!text) return false;
  try {
    if (navigator.clipboard && window.isSecureContext) {
      await navigator.clipboard.writeText(text);
      return true;
    }
  } catch {
    /* fallback */
  }
  const area = document.createElement('textarea');
  area.value = text;
  area.style.position = 'fixed';
  area.style.opacity = '0';
  document.body.appendChild(area);
  area.select();
  let ok = false;
  try {
    ok = document.execCommand('copy');
  } catch {
    ok = false;
  }
  area.remove();
  return ok;
}

export function buildFilterParams(
  filters: LeadFilters,
  blindMode: boolean,
  extra: Record<string, any> = {},
): URLSearchParams {
  const params = new URLSearchParams();
  const qVal = (filters.q || '').trim();
  if (qVal) {
    if (filters.exact_douyin_id) {
      params.set('douyin_id', qVal);
    } else {
      params.set('q', qVal);
    }
  }
  const simpleKeys: Array<keyof LeadFilters> = [
    'grade',
    'school_fit',
    'matched_major',
    'hide_mismatch',
    'status',
    'data_mode',
    'platform',
    'dm_status',
    'hide_dm_restricted',
    'has_contact',
    'persona',
    'need_type',
    'year_tag',
    'hide_noise',
    'hide_creator',
    'due_follow',
    'deleted',
    'region',
    'keyword',
    'annotation',
    'annotation_label',
    'douyin_id_status',
    'task_id',
    'export_status',
    'active_days',
  ];
  for (const key of simpleKeys) {
    const val = filters[key];
    if (val !== '' && val !== false && val !== null && val !== undefined) {
      params.set(key, String(val));
    }
  }
  if (filters.task_id) {
    params.set('task_scope', filters.task_scope || 'new');
  }
  if (blindMode) {
    params.set('blind', '1');
    for (const k of [
      'grade',
      'min_score',
      'persona',
      'need_type',
      'year_tag',
      'hide_noise',
      'hide_creator',
      'school_fit',
      'matched_major',
      'hide_mismatch',
    ]) {
      params.delete(k);
    }
  }
  Object.entries(extra).forEach(([k, v]) => {
    if (v !== '' && v !== null && v !== undefined) {
      params.set(k, String(v));
    }
  });
  return params;
}

export function buildFilterPayload(
  filters: LeadFilters,
  blindMode: boolean,
): Record<string, string> {
  const params = buildFilterParams(filters, blindMode);
  const out: Record<string, string> = {};
  params.forEach((value, key) => {
    out[key] = value;
  });
  return out;
}

export function defaultFilters(cleanMode = false): LeadFilters {
  return {
    q: '',
    grade: '',
    school_fit: '',
    matched_major: '',
    hide_mismatch: '',
    status: '',
    data_mode: '',
    platform: '',
    dm_status: '',
    hide_dm_restricted: '',
    has_contact: '',
    persona: '',
    need_type: '',
    year_tag: '',
    hide_noise: cleanMode ? '1' : '',
    hide_creator: cleanMode ? '1' : '',
    due_follow: '',
    deleted: '',
    region: '',
    keyword: '',
    annotation: '',
    annotation_label: '',
    douyin_id_status: '',
    exact_douyin_id: false,
    task_id: '',
    task_scope: 'new',
    export_status: '',
    active_days: '',
    sort: 'score',
    page_size: 20,
  };
}

export function fmtDateTime(value?: string | null): string {
  if (!value) return '—';
  const dt = new Date(value);
  if (Number.isNaN(dt.getTime())) return String(value);
  const p = (n: number) => String(n).padStart(2, '0');
  return `${dt.getFullYear()}-${p(dt.getMonth() + 1)}-${p(dt.getDate())} ${p(dt.getHours())}:${p(dt.getMinutes())}`;
}

export function fmtDate(value?: string | null): string {
  if (!value) return '—';
  const dt = new Date(value);
  if (Number.isNaN(dt.getTime())) return String(value).slice(0, 10);
  const p = (n: number) => String(n).padStart(2, '0');
  return `${dt.getFullYear()}-${p(dt.getMonth() + 1)}-${p(dt.getDate())}`;
}

export function fmtRelative(value?: string | null): string {
  if (!value) return '—';
  const dt = new Date(value);
  if (Number.isNaN(dt.getTime())) return String(value);
  const diffSec = Math.round((Date.now() - dt.getTime()) / 1000);
  if (diffSec < 60) return '刚刚';
  if (diffSec < 3600) return `${Math.floor(diffSec / 60)} 分钟前`;
  if (diffSec < 86400) return `${Math.floor(diffSec / 3600)} 小时前`;
  const days = Math.floor(diffSec / 86400);
  if (days < 30) return `${days} 天前`;
  return fmtDate(value);
}

export function fmtDuration(start?: string | null, end?: string | null): string {
  if (!start || !end) return '';
  const a = new Date(start).getTime();
  const b = new Date(end).getTime();
  if (Number.isNaN(a) || Number.isNaN(b) || b < a) return '';
  const sec = Math.max(1, Math.round((b - a) / 1000));
  if (sec < 60) return `${sec} 秒`;
  return `${Math.floor(sec / 60)} 分 ${sec % 60} 秒`;
}

export function fmtPct(value?: number | null): string {
  if (value === null || value === undefined || Number.isNaN(Number(value))) return '—';
  return `${(Number(value) * 100).toFixed(1)}%`;
}

export function localTodayStr(): string {
  const now = new Date();
  const p = (n: number) => String(n).padStart(2, '0');
  return `${now.getFullYear()}-${p(now.getMonth() + 1)}-${p(now.getDate())}`;
}

export function addDaysStr(days: number): string {
  const dt = new Date();
  dt.setDate(dt.getDate() + days);
  const p = (n: number) => String(n).padStart(2, '0');
  return `${dt.getFullYear()}-${p(dt.getMonth() + 1)}-${p(dt.getDate())}`;
}

export function adaptXhsUrl(url?: string | null, edition?: string | null): string {
  const raw = String(url || '').trim();
  if (!raw) return '';
  const targetHost = String(edition || '').toLowerCase() === 'global' ? 'www.rednote.com' : 'www.xiaohongshu.com';
  return raw.replace(/^https?:\/\/(?:www\.)?(?:xiaohongshu\.com|rednote\.com)(?=\/|$|\?)/i, `https://${targetHost}`);
}

export function resizeLogoFileToDataUrl(file: File): Promise<string> {
  return new Promise((resolve, reject) => {
    const reader = new FileReader();
    reader.onerror = () => reject(new Error('读取图片文件失败'));
    reader.onload = () => {
      const rawUrl = String(reader.result || '');
      if (file.type === 'image/svg+xml' || /\.svg$/i.test(file.name || '')) {
        if (rawUrl.length > 480000) {
          reject(new Error('SVG 文件过大，请压缩至 350KB 以内'));
          return;
        }
        resolve(rawUrl);
        return;
      }
      const img = new Image();
      img.onerror = () => reject(new Error('无法解析该图片文件，请使用 PNG / JPG / WebP / SVG'));
      img.onload = () => {
        const maxSide = 256;
        const scale = Math.min(1, maxSide / Math.max(img.width || 1, img.height || 1));
        const w = Math.max(1, Math.round(img.width * scale));
        const h = Math.max(1, Math.round(img.height * scale));
        const canvas = document.createElement('canvas');
        canvas.width = w;
        canvas.height = h;
        const ctx = canvas.getContext('2d');
        if (!ctx) {
          resolve(rawUrl);
          return;
        }
        ctx.clearRect(0, 0, w, h);
        ctx.drawImage(img, 0, 0, w, h);
        resolve(canvas.toDataURL('image/png'));
      };
      img.src = rawUrl;
    };
    reader.readAsDataURL(file);
  });
}

export function parseCSV(text: string): Record<string, string>[] {
  const rows: string[][] = [];
  let row: string[] = [];
  let cell = '';
  let inQuote = false;
  for (let i = 0; i < text.length; i += 1) {
    const ch = text[i];
    const next = text[i + 1];
    if (inQuote) {
      if (ch === '"' && next === '"') {
        cell += '"';
        i += 1;
      } else if (ch === '"') {
        inQuote = false;
      } else {
        cell += ch;
      }
    } else if (ch === '"') {
      inQuote = true;
    } else if (ch === ',') {
      row.push(cell);
      cell = '';
    } else if (ch === '\n' || ch === '\r') {
      if (ch === '\r' && next === '\n') i += 1;
      row.push(cell);
      if (row.some((v) => v.trim() !== '')) rows.push(row);
      row = [];
      cell = '';
    } else {
      cell += ch;
    }
  }
  row.push(cell);
  if (row.some((v) => v.trim() !== '')) rows.push(row);
  if (rows.length < 2) return [];
  const headers = rows[0].map((h) => h.trim());
  return rows.slice(1).map((cols) => {
    const obj: Record<string, string> = {};
    headers.forEach((h, idx) => {
      obj[h] = (cols[idx] || '').trim();
    });
    return obj;
  });
}

export function parseTargetVideosPreview(rawText: string): Array<{ raw: string; normalized: string; kind: string }> {
  const lines = String(rawText || '')
    .split(/\r?\n/)
    .map((l) => l.trim())
    .filter(Boolean);
  const seen = new Set<string>();
  const items: Array<{ raw: string; normalized: string; kind: string }> = [];
  for (const line of lines) {
    const fullMatch = line.match(/https?:\/\/(?:www\.)?douyin\.com\/(video|note)\/(\d{15,22})/i);
    if (fullMatch) {
      const normalized = `https://www.douyin.com/${fullMatch[1].toLowerCase()}/${fullMatch[2]}`;
      if (!seen.has(normalized)) {
        seen.add(normalized);
        items.push({ raw: line, normalized, kind: fullMatch[1].toLowerCase() === 'note' ? '图文' : '视频' });
      }
      continue;
    }
    const shortMatch = line.match(/https?:\/\/v\.douyin\.com\/[A-Za-z0-9_-]+\/?/i);
    if (shortMatch) {
      const normalized = shortMatch[0];
      if (!seen.has(normalized)) {
        seen.add(normalized);
        items.push({ raw: line, normalized, kind: '短链' });
      }
      continue;
    }
    const modalMatch = line.match(/[?&]modal_id=(\d{15,22})/i);
    if (modalMatch) {
      const normalized = `https://www.douyin.com/video/${modalMatch[1]}`;
      if (!seen.has(normalized)) {
        seen.add(normalized);
        items.push({ raw: line, normalized, kind: '视频' });
      }
      continue;
    }
    const idMatch = line.match(/^(\d{18,22})$/);
    if (idMatch) {
      const normalized = `https://www.douyin.com/video/${idMatch[1]}`;
      if (!seen.has(normalized)) {
        seen.add(normalized);
        items.push({ raw: line, normalized, kind: '视频ID' });
      }
    }
  }
  return items;
}

export function parseXhsNoteTargetsPreview(rawText: string): Array<{ raw: string; normalized: string; kind: string }> {
  const lines = String(rawText || '')
    .split(/\r?\n/)
    .map((l) => l.trim())
    .filter(Boolean);
  const seen = new Set<string>();
  const items: Array<{ raw: string; normalized: string; kind: string }> = [];
  for (const line of lines) {
    const urlMatches = line.match(/https?:\/\/[^\s<>"'，。；！？、)）\]】]+/gi);
    if (urlMatches) {
      for (const u of urlMatches) {
        const cleaned = u.replace(/[.,;!?，。；！？)）\]】"']+$/, '');
        if (!/(xiaohongshu\.com|rednote\.com|xhslink\.com)/i.test(cleaned)) continue;
        if (!seen.has(cleaned)) {
          seen.add(cleaned);
          items.push({ raw: line, normalized: cleaned, kind: /xhslink\.com/i.test(cleaned) ? '短链' : '笔记' });
        }
      }
      continue;
    }
    const idMatch = line.match(/^([0-9a-fA-F]{24})$/);
    if (idMatch) {
      const normalized = `https://www.xiaohongshu.com/explore/${idMatch[1]}`;
      if (!seen.has(normalized)) {
        seen.add(normalized);
        items.push({ raw: line, normalized, kind: '笔记ID' });
      }
    }
  }
  return items;
}

export const STATUS_META: Record<string, { label: string; color: string; bg: string; border: string }> = {
  new: { label: '待跟进', color: '#0071e3', bg: 'rgba(0,113,227,0.08)', border: 'rgba(0,113,227,0.2)' },
  contacted: { label: '已联系', color: '#5856d6', bg: 'rgba(88,86,214,0.09)', border: 'rgba(88,86,214,0.22)' },
  following: { label: '跟进中', color: '#b25000', bg: '#fff4e5', border: 'rgba(178,80,0,0.22)' },
  converted: { label: '已转化', color: '#248a3d', bg: '#eaf7ed', border: 'rgba(36,138,61,0.22)' },
  invalid: { label: '无效', color: '#86868b', bg: '#f5f5f7', border: 'rgba(0,0,0,0.08)' },
};

export const ANNOTATION_LABELS: Array<{ key: string; label: string; color: string; desc: string }> = [
  { key: 'high_intent', label: '高意向', color: 'green', desc: '确认有明确湖南单招/升学意向，应优先跟进' },
  { key: 'normal_consult', label: '普通咨询', color: 'blue', desc: '有泛泛了解或信息需求，但紧迫度一般' },
  { key: 'invalid', label: '无效线索', color: 'default', desc: '纯水评、情绪吐槽、无招生跟进价值' },
  { key: 'peer_org', label: '同行机构', color: 'orange', desc: '培训机构、招生老师、中介引流或托' },
  { key: 'non_target', label: '非目标学生', color: 'purple', desc: '已毕业、外省考生、本科/非单招人群' },
  { key: 'unknown', label: '无法判断', color: 'gold', desc: '信息不足，单列统计，不计入误判与漏判' },
];

export const SCHOOL_FIT_META: Record<string, { label: string; dot: string; color: string; bg: string }> = {
  direct: { label: '本校直询', dot: '#b25000', color: '#8a3d00', bg: '#fff4e5' },
  high: { label: '本校高匹配', dot: '#0071e3', color: '#0071e3', bg: 'rgba(0,113,227,0.08)' },
  overflow: { label: '竞品溢出', dot: '#248a3d', color: '#1b6e30', bg: '#eaf7ed' },
  general: { label: '省内单招', dot: '#86868b', color: '#6e6e73', bg: '#f5f5f7' },
  mismatch: { label: '排斥民办/慎跟', dot: '#d70015', color: '#d70015', bg: '#ffeceb' },
};
