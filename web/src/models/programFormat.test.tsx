import { render, cleanup, screen } from '@testing-library/react';
import { it, expect, vi } from 'vitest';
import {
  shareUrl,
  collapseSpace,
  curriculumCoverage,
  scopeLabel,
  requirementLabel,
  semesterHeading,
  capturedText,
} from './programFormat';
import type { SharePlan } from './programFormat';
import type { ApiFailure } from '../api/load';
import shares from '../fixtures/programs/expected/share-url-vectors.json';
import spaces from '../fixtures/programs/expected/collapse-space-vectors.json';
import failures from '../fixtures/programs/expected/failure-vectors.json';
import { ProgramList } from '../features/programs/ProgramList';
import { ProgramCurriculum } from '../features/programs/ProgramCurriculum';
import { curriculumProps } from '../features/programs/programTestUtils';

const program = (prefix: string, course_count: number, plan_count: number) => ({
  program_id: `${prefix}-${course_count}-${plan_count}`,
  full_name: prefix,
  prefix,
  course_count,
  plan_count,
});
it('lists course and plan prefixes once in list order, skipping programs with neither', () => {
  expect(
    curriculumCoverage([
      program('DS', 0, 1),
      program('CS', 0, 0),
      program('A\nAI', 1, 0),
      program('DS', 1, 1),
      program('A AI', 1, 0),
    ]),
  ).toBe('目前只有 DS、A AI 有培养方案。');
});

it('has no curriculum note without any courses or plans', () => {
  expect(curriculumCoverage([])).toBeNull();
  expect(curriculumCoverage([program('CS', 0, 0)])).toBeNull();
});

it.each(shares.map((v, i) => ({ ...v, i })))(
  'share URL vector $i matches: a program at its own address, a plan as Python urlencode writes it',
  (v) =>
    expect(shareUrl(v.base, v.program_id, v.link as SharePlan | null)).toBe(
      v.url,
    ),
);
it.each(spaces.map((v, i) => ({ ...v, i })))(
  'whitespace vector $i matches Python split',
  (v) => expect(collapseSpace(v.text)).toBe(v.collapsed),
);
it.each(failures.map((v, i) => ({ ...v, i })))(
  'failure vector $i matches full list and curriculum lines',
  (v) => {
    const failure = v.failure as ApiFailure;
    render(
      <ProgramList
        programs={{ status: 'failed', failure }}
        onOpenProgram={vi.fn()}
        onRetry={vi.fn()}
      />,
    );
    expect(screen.getByRole('alert')).toHaveTextContent(v.list);
    cleanup();
    render(
      <ProgramCurriculum
        {...curriculumProps()}
        curriculum={{ status: 'failed', failure }}
      />,
    );
    expect(screen.getByRole('alert')).toHaveTextContent(v.curriculum);
  },
);
it('small formatting helpers preserve exact source semantics', () => {
  expect(
    scopeLabel({
      program_id: 'x',
      campus: 'boston',
      catalog_year: '2026-2027',
      pathway: 'bridge',
      concentration: null,
    }),
  ).toBe(
    'boston · Catalog 2026-2027 · Bridge · 共同部分／未限定 concentration',
  );
  expect(
    [
      'core',
      'foundation',
      'elective_pool',
      'capstone',
      'unknown',
      '__proto__',
      'constructor',
    ].map(requirementLabel),
  ).toEqual([
    '核心 · core',
    '基础 · foundation',
    '选修池 · elective',
    '毕业项目 · capstone',
    '基础 · foundation',
    '基础 · foundation',
    '基础 · foundation',
  ]);
  expect(semesterHeading(2)).toBe('旧课程表：第 2 学期建议（未核验）');
  expect(semesterHeading(null)).toBe('未提供推荐学期（不等于任意学期都可修）');
  expect(capturedText('2026-10-02T10:00:00.123456Z')).toBe(
    '2026-10-02T10:00:00.123456+00:00',
  );
  expect(capturedText('unchanged')).toBe('unchanged');
});
it.each([
  ['data-design-visualization', '数据设计与可视化方向'],
  ['quantum-computing', 'quantum-computing'],
  ['Data-Design-Visualization', 'Data-Design-Visualization'],
  ['constructor', 'constructor'],
  ['__proto__', '__proto__'],
  ['', ''],
  [null, '共同部分／未限定 concentration'],
])(
  'a plan’s scope shows the direction %s as %s: by its name, or by the stored code when it has none',
  (concentration, shown) =>
    expect(
      scopeLabel({
        program_id: 'ds-ms',
        campus: 'boston',
        catalog_year: '2026-2027',
        pathway: 'standard',
        concentration,
      }),
    ).toBe(`boston · Catalog 2026-2027 · 普通 MS · ${shown}`),
);
