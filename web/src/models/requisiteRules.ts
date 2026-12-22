import type { ProgramPlan, RequisiteNode } from '../api/requisites';
import { scopeLabel } from './programFormat';

export function leafSuffix(node: Extract<RequisiteNode, { kind: 'course' }>) {
  const details: string[] = [];
  if (node.minimum_grade) details.push(`最低成绩：${node.minimum_grade}`);
  if (node.academic_level)
    details.push(
      `原文 level 标记：${node.academic_level}（不自动判断适用学生）`,
    );
  if (node.concurrent_allowed) details.push('原文明示可并修；仍需核实其余条件');
  return details.length ? `（${details.join('；')}）` : '';
}
export function groupChildren(
  node: Exclude<RequisiteNode, { kind: 'course' }>,
) {
  const seen = new Set<string>();
  return node.children.filter((child) => {
    if (child.kind !== 'course') return true;
    const key = JSON.stringify([
      child.kind,
      child.course_code,
      child.minimum_grade,
      child.academic_level,
      child.concurrent_allowed,
    ]);
    if (seen.has(key)) return false;
    seen.add(key);
    return true;
  });
}
export function groupTitle(node: Exclude<RequisiteNode, { kind: 'course' }>) {
  const operator =
    node.kind === 'all_of' ? '全部分支（AND）' : '任一分支（OR）';
  return (
    operator +
    (groupChildren(node).length < node.children.length
      ? '（目录原文在这一组里把同一门课列了不止一次，这里只显示一次）'
      : '')
  );
}
export function ruleLines(node: RequisiteNode, depth = 0): string[] {
  const prefix = `${'  '.repeat(depth)}- `;
  if (node.kind === 'course')
    return [prefix + node.course_code + leafSuffix(node)];
  return [
    prefix + groupTitle(node),
    ...groupChildren(node).flatMap((child) => ruleLines(child, depth + 1)),
  ];
}
export function planLabel(plan: ProgramPlan) {
  return `${plan.program_id} · ${scopeLabel(plan)}`;
}
