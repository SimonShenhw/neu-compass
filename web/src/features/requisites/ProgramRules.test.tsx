import { screen } from '@testing-library/react';
import { it, expect } from 'vitest';
import type { ProgramNode } from '../../api/requisites';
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
