import type { CoopRecord, CoopUploadRequest } from '../api/coop';
export type { CoopRecord } from '../api/coop';

export const industryLabels: Readonly<Record<string, string>> = {
  quant_fintech: '量化 / 金融科技',
  big_tech: '大型科技公司',
  biotech_health: '生物科技 / 医疗',
  startup: '创业公司',
  consulting: '咨询',
  other: '其他',
};
export const industryOptions = [
  { value: 'all', label: '全部行业' },
  ...Object.entries(industryLabels).map(([value, label]) => ({ value, label })),
  { value: 'missing', label: '未提供行业' },
];
export function filterCoops(
  records: readonly CoopRecord[],
  query: string,
  industry: string,
) {
  const needle = query.trim().toLowerCase();
  return records.filter((record) => {
    const matchesIndustry =
      industry === 'all' ||
      (industry === 'missing'
        ? record.industry === null
        : record.industry === industry);
    const matchesQuery = `${record.company} ${record.role}`
      .toLowerCase()
      .includes(needle);
    return matchesIndustry && matchesQuery;
  });
}
export function industryName(value: string) {
  return Object.hasOwn(industryLabels, value) ? industryLabels[value] : value;
}

export const fieldLabels = {
  company: '公司 *',
  role: '职位 *',
  coop_term: 'Co-op 学期（例如 Summer 2025）',
  industry: '行业',
  duration_months: '时长（月）',
  related_courses: '相关课程（用逗号分隔课程代码，例如 CS 6140, DS 5220）',
  interview_summary: '面试经过（请先去掉姓名、联系方式等个人信息）',
  technical_questions: '技术问题（请先去掉个人信息）',
  salary_range_usd: '薪资区间（例如 $30-35/hr，可不填）',
} satisfies Record<keyof CoopUploadRequest, string>;
export type CoopField = keyof typeof fieldLabels;
export type CoopDraft = Record<CoopField, string>;
export type FieldErrors = Partial<Record<CoopField, string>>;
export const emptyDraft: CoopDraft = {
  company: '',
  role: '',
  coop_term: '',
  industry: '',
  duration_months: '',
  related_courses: '',
  interview_summary: '',
  technical_questions: '',
  salary_range_usd: '',
};
export const invalidMessage = '有一项不符合要求，请检查后再提交。';
// The caps POST /coop holds a body to (CoopUploadRequest in api/models.py), counted as the API counts them: characters,
// not UTF-16 code units, once the ends are stripped (strip, below). relatedCourses caps how many course codes,
// relatedCourse each one's length. coop.test.ts checks them against openapi.json.
export const COOP_LIMITS = {
  company: 200,
  role: 200,
  coop_term: 40,
  interview_summary: 10000,
  technical_questions: 10000,
  salary_range_usd: 10000,
  relatedCourses: 20,
  relatedCourse: 32,
} as const;
const cappedFields = [
  'company',
  'role',
  'coop_term',
  'interview_summary',
  'technical_questions',
  'salary_range_usd',
] as const;
// What the API strips from each end: Python's str.strip() for the text fields (its validators) and pydantic's
// strip_whitespace for each related course strip no more than these, and String.prototype.trim() also strips
// U+FEFF. The form strips all of them before it counts and before it sends, so the API has nothing left to strip
// and both count the same characters. All are single UTF-16 units, so the ends are walked unit by unit.
const EDGE_SPACE = new RegExp(
  String.raw`^[\u0009-\u000d\u001c-\u0020\u0085\u00a0\u1680\u2000-\u200a\u2028\u2029\u202f\u205f\u3000\ufeff]$`,
  'u',
);
export function strip(text: string) {
  let start = 0,
    end = text.length;
  while (start < end && EDGE_SPACE.test(text[start]!)) start += 1;
  while (end > start && EDGE_SPACE.test(text[end - 1]!)) end -= 1;
  return text.slice(start, end);
}
const characters = (text: string) => Array.from(strip(text)).length;
const tooLong = (cap: number) => `最多 ${cap.toLocaleString('en-US')} 字。`;
export function prepareSubmission(
  draft: CoopDraft,
  durationBadInput = false,
): {
  errors: FieldErrors;
  request: CoopUploadRequest | null;
} {
  const errors: FieldErrors = {};
  for (const name of cappedFields)
    if (characters(draft[name]) > COOP_LIMITS[name])
      errors[name] = tooLong(COOP_LIMITS[name]);
  for (const name of ['company', 'role'] as const)
    if (!strip(draft[name])) errors[name] = '公司和职位是必填项。';
  const duration =
    draft.duration_months.trim() === '' ? null : Number(draft.duration_months);
  if (
    durationBadInput ||
    (duration !== null &&
      (!Number.isInteger(duration) || duration < 1 || duration > 8))
  )
    errors.duration_months = '时长只能是 1–8 的整数，或留空。';
  const relatedCourses = [
    ...new Set(
      draft.related_courses
        .split(/[,，、]/)
        .map(strip)
        .filter(Boolean),
    ),
  ];
  if (relatedCourses.length > COOP_LIMITS.relatedCourses)
    errors.related_courses = `最多 ${COOP_LIMITS.relatedCourses} 门课。`;
  else if (
    relatedCourses.some((code) => characters(code) > COOP_LIMITS.relatedCourse)
  )
    errors.related_courses = `每门课最多 ${COOP_LIMITS.relatedCourse} 字。`;
  const industry = draft.industry;
  if (industry !== '' && !Object.hasOwn(industryLabels, industry))
    errors.industry = invalidMessage;
  if (Object.keys(errors).length) return { errors, request: null };
  const nullable = (value: string) => strip(value) || null;
  return {
    errors,
    request: {
      company: strip(draft.company),
      role: strip(draft.role),
      coop_term: nullable(draft.coop_term),
      industry:
        industry === '' ? null : (industry as CoopUploadRequest['industry']),
      duration_months: duration,
      related_courses: relatedCourses,
      interview_summary: nullable(draft.interview_summary),
      technical_questions: nullable(draft.technical_questions),
      salary_range_usd: nullable(draft.salary_range_usd),
    },
  };
}
// The form's own fields among those a 422 refused. R2b reads the names from the API's detail; the detail itself never
// reaches the page (R5d).
export function errorFields(names: readonly string[]): CoopField[] {
  return names.filter((name): name is CoopField =>
    Object.hasOwn(fieldLabels, name),
  );
}
export const outcomeMessages = {
  pending: '已私有收集，等待人工脱敏审核；尚未公开，也未新增贡献奖励。',
  approved: '已审核，等待至少两个不同贡献者的同组经历齐备后公开。',
  published: '已审核并公开；贡献奖励以服务端计数为准。',
  rejected: '此提交已被审核拒绝；未公开，请联系审核员处理。',
};
// No answer from the API itself: none came (R2b's transport_*), it was not the API's (a proxy's page has no
// error_type), or it could not be read.
const NOT_THE_API = new Set<string | null>([
  null,
  'transport_error',
  'transport_timeout',
  'invalid_response',
]);
export function failureMessage(status: number, errorType: string | null) {
  if (status === 401) return '登录已经失效，请重新登录后再提交。';
  if (status === 422) return invalidMessage;
  // The API takes ten waiting submissions from one account. A proxy's own 429 has no error_type and says nothing
  // about them.
  if (status === 429 && errorType === 'rate_limited')
    return '你等审核的投稿已经满 10 条，审完一些再来投。你填的内容还在。';
  if (status === 503 || NOT_THE_API.has(errorType))
    return '投稿暂时提交不了，请稍后再试。你填的内容还在。';
  return '提交没有成功，请稍后再试。';
}
