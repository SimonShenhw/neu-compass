import type { ApiFailure } from '../api/load';
import type { PolicyScope, ProgramSummary } from '../api/programs';
import { ApiError, apiErrorMessage as errorMessage } from '../api/client';
import { oneLine } from './courseDetailFormat';

export const PLAN_PLACEHOLDER = '请明确选择；不默认最新版本';
export const PLAN_LABEL = '选择目录版本与路径（不自动判定你的适用年度）';
export const PROGRAM_INTRO =
  '版本化规则与旧课程表分开浏览；规则展示不是个人选课资格审核';

// Shown while no program is chosen. Either a course table or a versioned plan counts as a curriculum.
export function curriculumCoverage(rows: readonly ProgramSummary[]) {
  const prefixes = new Set(
    rows
      .filter((row) => row.course_count > 0 || row.plan_count > 0)
      .map((row) => oneLine(row.prefix)),
  );
  return prefixes.size > 0
    ? `目前只有 ${[...prefixes].join('、')} 有培养方案。`
    : null;
}

export const collapseSpace = (text: string) =>
  text
    // Python split includes these control separators; JS \s has a different set.
    .split(
      // eslint-disable-next-line no-control-regex
      /[\u0009-\u000d\u001c-\u0020\u0085\u00a0\u1680\u2000-\u200a\u2028\u2029\u202f\u205f\u3000]+/,
    )
    .filter(Boolean)
    .join(' ');
// The Chinese names of the direction codes stored in plans, the same as on the confirmation buttons (DIRECTION_NAMES in
// schemas/program_names.py; tests/test_direction_names.py compares the two). A code without a name is shown as it is.
// Requests and links carry the code. 中文：方案里方向代号的中文名，跟后端确认按钮用的一致，有测试对照。没登记的照代号
// 显示，请求和链接里仍是代号。
const DIRECTION_NAMES = new Map<string | null, string>([
  ['computer-science', '计算机科学方向'],
  ['data-design-visualization', '数据设计与可视化方向'],
  ['engineering-theory-modeling', '工程理论与建模方向'],
  ['general', '通用方向'],
]);
export function scopeLabel(plan: PolicyScope) {
  const path = { standard: '普通 MS', align: 'Align', bridge: 'Bridge' }[
    plan.pathway as 'standard' | 'align' | 'bridge'
  ];
  const direction =
    DIRECTION_NAMES.get(plan.concentration) ??
    plan.concentration ??
    '共同部分／未限定 concentration';
  return `${plan.campus} · Catalog ${plan.catalog_year} · ${path} · ${direction}`;
}
export function requirementLabel(type: string) {
  const labels = new Map([
    ['core', '核心 · core'],
    ['foundation', '基础 · foundation'],
    ['elective_pool', '选修池 · elective'],
    ['capstone', '毕业项目 · capstone'],
  ]);
  return labels.get(type) ?? '基础 · foundation';
}
export const semesterHeading = (n: number | null) =>
  n === null
    ? '未提供推荐学期（不等于任意学期都可修）'
    : `旧课程表：第 ${n} 学期建议（未核验）`;
export const capturedText = (text: string) => text.replace(/Z$/, '+00:00');
export const apiErrorMessage = (failure: ApiFailure) =>
  errorMessage(new ApiError(failure.status, failure));
export interface SharePlan extends PolicyScope {
  plan_id: string;
  plan_content_sha256: string;
}
function quote(text: string) {
  return encodeURIComponent(text)
    .replace(
      /[!'()*]/g,
      (c) => `%${c.charCodeAt(0).toString(16).toUpperCase()}`,
    )
    .replaceAll('%20', '+');
}
// A program's page (R4c: one address per program, the user's choice of 10-27).
export const programPath = (programId: string) =>
  `/programs/${encodeURIComponent(programId)}`;
// The share box: a program by its page; a source-checked plan by Streamlit's eight-key link, the one link that carries
// the plan's content version, which both front ends read (R4c).
export function shareUrl(
  base: string,
  programId: string,
  link: SharePlan | null,
) {
  const root = base.replace(/\/+$/, '');
  if (!link) return `${root}${programPath(programId)}`;
  const pairs = [
    ['plan_v', '1'],
    ['program', programId],
    ['plan', link.plan_id],
    ['campus', link.campus],
    ['catalog_year', link.catalog_year],
    ['pathway', link.pathway],
    ['concentration', JSON.stringify(link.concentration)],
    ['plan_revision', link.plan_content_sha256],
  ];
  return `${root}/?${pairs.map(([k, v]) => `${quote(k!)}=${quote(v!)}`).join('&')}`;
}
