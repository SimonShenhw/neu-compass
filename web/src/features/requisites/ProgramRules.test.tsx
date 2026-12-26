import { screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { it, expect } from 'vitest';
import { axe } from 'vitest-axe';
import type { ProgramNode } from '../../api/requisites';
import { parsePlanSchedule } from '../../models/classSchedule';
import { offer, past, planSchedule } from '../../test/classScheduleData';
import { renderWithRouter } from '../../test/renderWithRouter';
import { ProgramRules } from './ProgramRules';

const program = (overrides: Partial<ProgramNode>): ProgramNode => ({
  kind: 'condition',
  label: '条款',
  course_code: null,
  children: [],
  course_codes: [],
  subject_codes: [],
  course_ranges: [],
  excluded_course_codes: [],
  activate_when: null,
  min_courses: null,
  min_credits: null,
  min_areas: null,
  areas: {},
  ...overrides,
});
it('all seven program kinds preserve pools ranges exclusions area order and optional scope', () => {
  const node = program({
    kind: 'all_of',
    children: [
      program({
        kind: 'any_of',
        children: [
          program({ kind: 'course', course_code: 'CS 1' }),
          program({ kind: 'unmodeled' }),
        ],
      }),
      program({
        kind: 'optional',
        activate_when: '自选',
        children: [program({ kind: 'condition' })],
      }),
      program({
        kind: 'select',
        min_courses: 2,
        min_credits: 8,
        min_areas: 1,
        course_codes: ['CS 1', 'CS 2'],
        subject_codes: ['DS', 'CS'],
        course_ranges: [{ start: 'CS 5000', end: 'CS 5999' }],
        excluded_course_codes: ['CS 9'],
        areas: { Zebra: ['CS 2', 'CS 1'], Alpha: ['DS 1'] },
      }),
    ],
  });

  const { container, rerender } = renderWithRouter(
    <ProgramRules node={node} />,
  );
  expect(
    [...container.querySelectorAll('li')].map((li) =>
      [...li.childNodes]
        .filter((child) => child.nodeName !== 'UL')
        .map((child) => child.textContent)
        .join(''),
    ),
  ).toEqual([
    '以下都要：条款',
    '任选其中一组：条款',
    'CS 1：条款',
    '本站没有收录：条款',
    '可选：条款（满足这个条件才算：自选）',
    '条件（要自己核实）：条款',
    '从下面选：至少 2 门，至少 8 学分，至少 1 个领域，不是每门都要修（条款）',
    '候选：CS 1、CS 2',
    '科目前缀：DS、CS（仍需核实级别、先修与开课）',
    '编号范围：CS 5000–CS 5999（不证明每个编号都有课程或当前开课）',
    '排除：CS 9',
    '领域 Zebra：CS 2、CS 1',
    '领域 Alpha：DS 1',
  ]);
  expect(
    screen.getAllByRole('link').map((a) => a.getAttribute('href')),
  ).toEqual([
    '/course/CS-1',
    '/course/CS-1',
    '/course/CS-2',
    '/course/CS-9',
    '/course/CS-2',
    '/course/CS-1',
    '/course/DS-1',
  ]);
  expect(container.querySelectorAll('ul > li > ul > li > ul')).toHaveLength(3);
  rerender(
    <ProgramRules
      node={program({
        kind: 'select',
        min_courses: 0,
        min_credits: 0,
        min_areas: 0,
      })}
    />,
  );
  expect(container).toHaveTextContent('从下面选：不是每门都要修（条款）');
});

// Each item's own words, without its nested lists.
const items = (root: Element) =>
  [...root.querySelectorAll('li')].map((li) => {
    const own = li.cloneNode(true) as Element;
    own.querySelectorAll('ul').forEach((ul) => ul.remove());
    return own.textContent;
  });
const POOL_NOTE =
  '只列波士顿和线上有班的，方案别处写过的课不重复列；哪些能算进这一组，问项目。';
const read = (courses: Parameters<typeof planSchedule>[0]) =>
  parsePlanSchedule(planSchedule(courses));
it('with a schedule each course says whether it has classes, in words', () => {
  const { container } = renderWithRouter(
    <ProgramRules
      node={program({
        kind: 'all_of',
        children: ['CS 1', 'CS 2', 'CS 3'].map((course_code) =>
          program({ kind: 'course', label: '主课', course_code }),
        ),
      })}
      schedule={read({
        'CS 1': offer({ boston: 1, online: 2 }),
        'CS 2': offer({ last: past('summer', 2026) }),
      })}
    />,
  );
  expect(items(container)).toEqual([
    '以下都要：条款',
    'CS 1：主课 波士顿、线上有班',
    'CS 2：主课 课表上没有（上次 2026 夏季）',
    'CS 3：主课',
  ]);
});
it('with a schedule the candidates are grouped by place, none lost, and areas mark what Boston lacks', () => {
  const { container } = renderWithRouter(
    <ProgramRules
      node={program({
        kind: 'select',
        min_courses: 1,
        course_codes: [1, 2, 3, 4, 5, 6, 7, 8].map((n) => `CS ${n}`),
        // Named and ruled out by the same list: it is no candidate.
        excluded_course_codes: ['CS 8'],
        areas: { 甲: ['CS 1', 'CS 2', 'CS 3'], 乙: ['CS 4', 'CS 5', 'CS 7'] },
      })}
      schedule={read({
        'CS 1': offer({
          boston: 1,
          online: 1,
          arranged: 1,
          title: 'Algorithms',
        }),
        'CS 2': offer({ online: 1, title: null }),
        'CS 3': offer({ elsewhere: 1 }),
        'CS 4': offer({ arranged: 1 }),
        'CS 5': offer(),
        'CS 6': offer({ last: past('fall', 2026) }),
        'CS 8': offer({ boston: 2 }),
      })}
    />,
  );
  expect(items(container)).toEqual([
    '从下面选：至少 1 门，不是每门都要修（条款）',
    '候选：',
    '波士顿有班（1 门）',
    'CS 1 Algorithms',
    '线上有班、波士顿没有（1 门）',
    'CS 2 专题课，各班题目不同，点进去看',
    '单独安排（论文、项目、独立研究这类，要自己联系老师或项目）：CS 4',
    '只在别的校区有班：CS 3',
    '课表上没有：CS 5（往前查到 2024 秋季都没有）、CS 6（上次 2026 秋季）',
    '没有课表数据：CS 7',
    '排除：CS 8',
    '领域 甲（没标的波士顿有班）：CS 1、CS 2（线上有，波士顿没有）、CS 3（只在别的校区）',
    '领域 乙（没标的波士顿有班）：CS 4（单独安排）、CS 5（课表上没有）、CS 7（没有课表数据）',
  ]);
  expect(screen.getAllByRole('link', { name: 'CS 2' })[0]).toHaveAttribute(
    'href',
    '/course/CS-2',
  );
  expect(container.querySelector('details')).toBeNull();
});
it('an open pool leaves out every code the shown plan names anywhere, and only that plan’s', () => {
  const pool = program({ kind: 'select', subject_codes: ['INFO'] });
  const whole = program({
    kind: 'all_of',
    children: [
      program({ kind: 'course', course_code: 'INFO 5100' }),
      pool,
      program({
        kind: 'any_of',
        children: [
          program({
            kind: 'select',
            course_codes: ['INFO 6105'],
            excluded_course_codes: ['INFO 7390'],
          }),
        ],
      }),
    ],
  });
  const schedule = read(
    Object.fromEntries(
      ['INFO 5100', 'INFO 6105', 'INFO 6205', 'INFO 7390'].map((code) => [
        code,
        offer({ boston: 1 }),
      ]),
    ),
  );
  const { container, rerender } = renderWithRouter(
    <ProgramRules node={whole} schedule={schedule} />,
  );
  const listed = () => items(container.querySelector('details')!);
  expect(listed()).toEqual([
    POOL_NOTE,
    '波士顿有班（1 门）',
    'INFO 6205 A Course',
  ]);
  // The same schedule under a plan that names none of them, as another plan of the program would be.
  rerender(<ProgramRules node={pool} schedule={schedule} />);
  expect(listed()).toEqual([
    POOL_NOTE,
    '波士顿有班（4 门）',
    'INFO 5100 A Course',
    'INFO 6105 A Course',
    'INFO 6205 A Course',
    'INFO 7390 A Course',
  ]);
});
it('empty groups are not shown', () => {
  const { container } = renderWithRouter(
    <ProgramRules
      node={program({ kind: 'select', course_codes: ['CS 1'] })}
      schedule={read({ 'CS 1': offer({ boston: 1 }) })}
    />,
  );
  expect(items(container).slice(1)).toEqual([
    '候选：',
    '波士顿有班（1 门）',
    'CS 1 A Course',
  ]);
});
it('an open pool folds away what has classes in Boston or online, and is not there without any', async () => {
  const node = program({
    kind: 'select',
    subject_codes: ['INFO'],
    course_ranges: [{ start: 'CS 5100', end: 'CS 7980' }],
  });
  const { container, rerender } = renderWithRouter(
    <ProgramRules
      node={node}
      schedule={read({
        'CS 5100': offer({ boston: 3, title: 'AI' }),
        'CS 5200': offer({ boston: 1, title: 'DBMS' }),
        'CS 6000': offer({ elsewhere: 1 }),
        'INFO 6205': offer({ online: 1, title: 'Structures' }),
        'DS 5110': offer({ boston: 1 }),
      })}
    />,
  );
  const pool = container.querySelector('details')!;
  expect(pool.open).toBe(false);
  expect(pool.querySelector('summary')).toHaveTextContent(
    /^方案没写课号、在上面前缀或编号范围里的，2027 春季：波士顿有班 2 门；线上有班、波士顿没有 1 门$/,
  );
  expect(items(pool)).toEqual([
    POOL_NOTE,
    '波士顿有班（2 门）',
    'CS 5100 AI',
    'CS 5200 DBMS',
    '线上有班、波士顿没有（1 门）',
    'INFO 6205 Structures',
  ]);
  expect(container).toHaveTextContent('科目前缀：INFO（仍需核实');
  expect(container).toHaveTextContent('编号范围：CS 5100–CS 7980（不证明');
  await userEvent.setup().click(pool.querySelector('summary')!);
  expect(screen.getByRole('link', { name: 'INFO 6205' })).toBeVisible();
  expect(
    (await axe(container, { rules: { 'color-contrast': { enabled: false } } }))
      .violations,
  ).toEqual([]);
  rerender(
    <ProgramRules
      node={node}
      schedule={read({ 'INFO 6205': offer({ online: 1 }) })}
    />,
  );
  expect(container.querySelector('summary')).toHaveTextContent(
    /^方案没写课号、在上面前缀或编号范围里的，2027 春季：线上有班、波士顿没有 1 门$/,
  );
  rerender(
    <ProgramRules
      node={node}
      schedule={read({ 'CS 6000': offer({ elsewhere: 1 }) })}
    />,
  );
  expect(container.querySelector('details')).toBeNull();
});
