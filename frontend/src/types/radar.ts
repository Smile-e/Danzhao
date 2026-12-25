export type ViewKey =
  | 'leads'
  | 'tasks'
  | 'keywords'
  | 'scoring'
  | 'evaluation'
  | 'import'
  | 'settings';

export type GradeKey = 'S' | 'A' | 'B' | 'C';
export type LeadStatusKey = 'new' | 'contacted' | 'following' | 'converted' | 'invalid';
export type SchoolFitKey = 'direct' | 'high' | 'overflow' | 'general' | 'mismatch';
export type AnnotationLabelKey =
  | 'high_intent'
  | 'normal_consult'
  | 'invalid'
  | 'peer_org'
  | 'non_target'
  | 'unknown';

export interface SignalItem {
  label: string;
  dimension?: string;
  points: number;
  kind?: 'positive' | 'negative' | 'info' | string;
}

export interface LeadAnnotation {
  lead_id?: number;
  label: AnnotationLabelKey;
  label_text?: string;
  note: string;
  annotator: string;
  revision: number;
  created_at?: string;
  updated_at?: string;
}

export interface LeadEvidence {
  id: number;
  task_id?: number | null;
  platform_comment_id?: string;
  video_id?: string;
  video_url?: string;
  video_title?: string;
  keyword?: string;
  text: string;
  author_region?: string;
  like_count?: number;
  comment_published_at?: string;
  captured_at?: string;
}

export interface FollowLog {
  id: number;
  lead_id: number;
  status: LeadStatusKey;
  note: string;
  next_follow_at?: string;
  created_at: string;
}

export interface LeadContact {
  phones?: string[];
  wechat?: string[];
  qq?: string[];
}

export interface ManualContact {
  phone?: string;
  wechat?: string;
  qq?: string;
  note?: string;
}

export interface V4Dimension {
  key: string;
  label: string;
  weight: number;
  points: number;
  max_points?: number;
  reasons?: string[];
  hit?: boolean;
}

export interface V4SchoolAdjustment {
  enabled: boolean;
  school_name?: string;
  school_fit?: SchoolFitKey;
  school_fit_label?: string;
  bonus?: number;
  matched_majors?: string[];
  rejects_private?: boolean;
  reasons?: string[];
  capped?: boolean;
  cap_reason?: string;
}

export interface V4ScoreResult {
  score: number;
  raw_positive?: number;
  school_bonus?: number;
  school_adjustment?: V4SchoolAdjustment;
  total_penalty?: number;
  grade: GradeKey;
  dimensions?: V4Dimension[];
  penalties?: Array<{ label: string; points: number }>;
  caps?: Array<{ label: string; cap_grade?: string; cap_score?: number }>;
  video_year_ignored?: boolean;
  region_ignored?: boolean;
  summary?: string;
  explanation?: string;
  signals?: SignalItem[];
}

export interface LeadItem {
  id: number;
  platform: string;
  platform_label?: string;
  data_mode: 'real' | 'demo';
  unique_key: string;
  platform_user_id: string;
  nickname: string;
  avatar_url?: string;
  profile_url?: string;
  region?: string;
  source_keyword?: string;
  score: number | null;
  grade: GradeKey | null;
  status: LeadStatusKey;
  has_contact: boolean;
  is_creator: boolean;
  note?: string;
  first_seen?: string;
  last_seen?: string;
  created_at?: string;
  updated_at?: string;
  persona?: string | null;
  need_type?: string | null;
  year_tag?: string | null;
  manual_creator?: number | null;
  is_noise?: boolean;
  next_follow_at?: string;
  ip_location?: string;
  mentioned_region?: string;
  college_region?: string;
  last_collected_at?: string;
  last_active_at?: string;
  deleted_at?: string;
  deleted_reason?: string;
  douyin_id?: string;
  douyin_uid?: string;
  sec_uid?: string;
  douyin_id_source?: string;
  douyin_id_status?: string;
  douyin_id_error?: string;
  douyin_id_updated_at?: string;
  douyin_id_checked_at?: string;
  douyin_id_version?: number;
  douyin_id_lookup_result?: string;
  first_task_id?: number | null;
  exported_at?: string;
  export_count?: number;
  last_export_batch?: string;
  school_fit?: SchoolFitKey | null;
  rejects_private?: boolean;
  dm_status?: 'unknown' | 'open' | 'restricted';
  dm_status_label?: string;
  dm_status_source?: string;
  dm_status_note?: string;
  evidence_count?: number;
  latest_text?: string;
  latest_video_url?: string;
  contact?: LeadContact;
  manual_contact?: ManualContact;
  signals?: SignalItem[];
  tags?: string[];
  school_fit_label?: string;
  school_fit_reasons?: string[];
  matched_majors?: string[];
  advice?: string;
  has_manual_contact?: boolean;
  first_seen_at?: string;
  is_deleted?: boolean;
  is_exported?: boolean;
  douyin_id_display?: string;
  douyin_id_source_label?: string;
  douyin_id_status_label?: string;
  douyin_id_lookup_result_label?: string;
  annotation?: LeadAnnotation | null;
  evidences?: LeadEvidence[];
  follow_logs?: FollowLog[];
  v4?: V4ScoreResult | null;
}

export interface SettingsData {
  target_year: number | string;
  province: string;
  grade_a: number | string;
  grade_b: number | string;
  max_videos_per_keyword: number | string;
  max_comments_per_video: number | string;
  delay_min: number | string;
  delay_max: number | string;
  keep_days: number | string;
  only_target_province: number | string | boolean;
  auto_complete_douyin_id: number | string | boolean;
  xhs_site_edition?: 'cn' | 'global' | string;
  xhs_allow_text_region_fallback?: number | string | boolean;
  target_school_name: string;
  target_school_aliases: string;
  target_school_city: string;
  target_school_core_cities: string;
  target_school_majors: string;
  target_school_competitors: string;
  target_school_excluded_majors: string;
  target_school_logo: string;
  seeded_demo_once?: string;
  lead_scoring_version_id?: string | number;
}

export interface ScoringVersion {
  id: number;
  version_code: string;
  engine: 'v3' | 'v4' | string;
  name: string;
  config: {
    weights?: Record<string, number>;
    thresholds?: { grade_s?: number; grade_a?: number; grade_b?: number };
    school_mode?: boolean;
  };
  note?: string;
  is_builtin?: boolean;
  is_active?: boolean;
  created_at?: string;
}

export interface TaskBatchCounts {
  new_leads?: number;
  all_leads?: number;
  unexported_new?: number;
  unexported_all?: number;
  clean_new?: number;
  clean_all?: number;
}

export interface TaskItem {
  id: number;
  name: string;
  mode: 'demo' | 'real';
  status: string;
  status_label?: string;
  log_path?: string;
  pid?: number | null;
  created_at?: string;
  started_at?: string;
  finished_at?: string;
  error?: string;
  failure_reason?: string;
  parent_task_id?: number | null;
  keywords: string[];
  config: Record<string, any>;
  stats: Record<string, any>;
  failed_items?: Array<Record<string, any>>;
  batch_counts?: TaskBatchCounts;
}

export interface OverviewData {
  app: { name: string };
  kpis: {
    total: number;
    real: number;
    demo: number;
    grade_s: number;
    grade_a: number;
    grade_sa: number;
    grade_b: number;
    grade_c: number;
    contact_count: number;
    has_contact: number;
    due_follow: number;
    priority_new: number;
    noise_count: number;
    creator_count: number;
    clean_count: number;
    filtered_junk_count: number;
    excluded_region: number;
    trash_count: number;
    unexported_count: number;
    exported_count: number;
    school_direct_count: number;
    school_high_count: number;
    school_overflow_count: number;
    school_recommended_count: number;
    school_mismatch_count: number;
    dm_restricted_count?: number;
    dm_open_count?: number;
    today_new: number;
    evidences: number;
    converted: number;
    conversion_rate: number;
  };
  grades: Record<GradeKey, number>;
  statuses: Record<LeadStatusKey, number>;
  platforms?: Array<{ platform: string; label: string; count: number }>;
  regions: Array<{ region: string; count: number }>;
  keywords: Array<{ keyword: string; count: number }>;
  personas: Array<{ name: string; count: number }>;
  needs: Array<{ name: string; count: number }>;
  years: Array<{ name: string; count: number }>;
  school_fits: Array<{ key: string; name: string; count: number }>;
  school_majors: Array<{ name: string; count: number }>;
  conversion?: {
    funnel: {
      total: number;
      exported: number;
      followed: number;
      effective: number;
      converted: number;
      invalid: number;
      followed_rate: number | null;
      effective_rate: number | null;
      conversion_rate: number | null;
      follow_to_convert_rate: number | null;
    };
    by_platform: Array<{
      platform: string;
      label: string;
      total: number;
      high_intent?: number;
      high_intent_rate?: number | null;
      followed: number;
      effective: number;
      converted: number;
      invalid: number;
      follow_rate: number | null;
      conversion_rate: number | null;
      follow_to_convert_rate: number | null;
    }>;
    by_keyword: Array<{
      keyword: string;
      total: number;
      high_intent?: number;
      high_intent_rate?: number | null;
      followed: number;
      effective: number;
      converted: number;
      invalid: number;
      follow_rate: number | null;
      conversion_rate: number | null;
      follow_to_convert_rate: number | null;
    }>;
    by_grade: Array<{
      grade: string;
      total: number;
      followed: number;
      effective: number;
      converted: number;
      invalid: number;
      follow_rate: number | null;
      conversion_rate: number | null;
      follow_to_convert_rate: number | null;
      invalid_rate: number | null;
    }>;
    by_major: Array<{
      major: string;
      total: number;
      followed: number;
      effective: number;
      converted: number;
      invalid: number;
      follow_rate: number | null;
      conversion_rate: number | null;
      follow_to_convert_rate: number | null;
    }>;
    daily_trend: Array<{
      date: string;
      new_leads: number;
      converted: number;
    }>;
  };
  tasks: TaskItem[];
  task_batches: Array<{
    id: number;
    name: string;
    mode: string;
    platform?: string;
    status: string;
    created_at: string;
    batch_counts?: TaskBatchCounts;
  }>;
  keywords_stats: { enabled: number; total: number };
  settings: SettingsData;
  ip_scope: {
    only_target_province: boolean;
    province: string;
    excluded_region: number;
  };
  meta: {
    provinces: string[];
    today: string;
    lead_scoring_version?: ScoringVersion | null;
    school_profile?: Record<string, any>;
  };
}

export interface LeadFilters {
  q: string;
  grade: string;
  school_fit: string;
  matched_major: string;
  hide_mismatch: string;
  status: string;
  data_mode: string;
  platform: string;
  dm_status: string;
  hide_dm_restricted: string;
  has_contact: string;
  persona: string;
  need_type: string;
  year_tag: string;
  hide_noise: string;
  hide_creator: string;
  due_follow: string;
  deleted: string;
  region: string;
  keyword: string;
  annotation: string;
  annotation_label: string;
  douyin_id_status: string;
  exact_douyin_id: boolean;
  task_id: string;
  task_scope: 'new' | 'all';
  export_status: string;
  active_days: string;
  sort: string;
  page_size: number;
}

export interface KeywordItem {
  id: number;
  keyword: string;
  enabled: boolean;
  priority: number;
  notes?: string;
  created_at?: string;
  province_anchored: boolean;
  is_school_pack: boolean;
  school_pack_group?: string;
  evidence_count: number;
  lead_count: number;
  clean_lead_count: number;
  real_lead_count: number;
  real_clean_lead_count: number;
  qualified_count: number;
  task_runs: number;
  real_task_runs: number;
  last_hit_at?: string;
  efficiency_status?: string;
}

export interface KeywordSummary {
  province: string;
  school_name: string;
  total: number;
  enabled: number;
  anchored_enabled: number;
  broad_enabled: number;
  zero_yield_enabled: number;
  school_pack_total: number;
  school_pack_ready: number;
  school_pack_disabled: number;
  school_pack_missing: number;
}

export interface KeywordSuggestion {
  keyword: string;
  category?: string;
  group?: string;
  priority: number;
  notes?: string;
  province_anchored: boolean;
  is_school_pack?: boolean;
  exists?: boolean;
}

export interface WatchedVideoItem {
  id: number;
  platform?: 'douyin' | 'xiaohongshu' | string;
  video_id: string;
  url: string;
  label?: string;
  note?: string;
  enabled: boolean;
  scan_count?: number;
  last_scanned_at?: string;
  created_at?: string;
}

export interface SystemInfo {
  version: string;
  python: string;
  platform: string;
  playwright_installed: boolean;
  browser_found: boolean;
  browser_name: string;
  chrome_profile_exists: boolean;
  chrome_cookies_exists: boolean;
  chrome_profile_updated_at?: string;
  login_window_open: boolean;
  xhs_profile_exists?: boolean;
  xhs_cookies_exists?: boolean;
  xhs_profile_updated_at?: string;
  xhs_login_window_open?: boolean;
  xhs_site_edition?: 'cn' | 'global' | string;
  identity_lookup_open: boolean;
  identity_batch_active: boolean;
  data_dir: string;
  db_path: string;
}

export interface DimensionMeta {
  key: string;
  label: string;
  default_weight: number;
  desc: string;
}
