import { readFileSync, readdirSync } from 'node:fs';
import { resolve } from 'node:path';
import { expect, it } from 'vitest';
import type { RequisiteNode } from '../api/requisites';
import { requisitesFixtures } from '../fixtures/requisitesDemo';
import { parseRequisites } from './requisites';
import { ruleLines } from './requisiteRules';

const expectedDirectory = resolve('src/fixtures/requisites/expected');
const expected = readdirSync(expectedDirectory).flatMap((file) => {
  const golden = JSON.parse(
    readFileSync(resolve(expectedDirectory, file), 'utf8'),
  ) as {
    scenarios: { visible: { kind: string; text?: string }[] }[];
  };
  return golden.scenarios.flatMap((s) =>
    s.visible.filter((v) => v.kind === 'text').map((v) => v.text),
  );
});
it('every parsed course tree matches a frozen Python golden line block', () => {
  let rules = 0;
  for (const fixture of requisitesFixtures) {
    const result = parseRequisites(fixture.body.course_requisites);
    if (result.kind !== 'ok') continue;
    for (const d of result.listing.documents)
      for (const s of Object.values(d.requisites)) {
        if (s.status === 'parsed') {
          expect(expected).toContain(ruleLines(s.rule).join('\n'));
          rules++;
        }
      }
  }
  expect(rules).toBeGreaterThan(10);
});
export const leaf = (
  overrides: Partial<Extract<RequisiteNode, { kind: 'course' }>> = {},
): Extract<RequisiteNode, { kind: 'course' }> => ({
  kind: 'course',
  course_code: 'CS 5800',
  minimum_grade: null,
  academic_level: null,
  concurrent_allowed: false,
  children: [],
  ...overrides,
});
it('dedup is local identical leaves only; each leaf field and groups remain distinct', () => {
  const different = [
    leaf({ course_code: 'CS 7800' }),
    leaf({ minimum_grade: 'B' }),
    leaf({ academic_level: 'Graduate' }),
    leaf({ concurrent_allowed: true }),
  ];
  const inner: RequisiteNode = { kind: 'any_of', children: [leaf(), leaf()] };
  const root: RequisiteNode = {
    kind: 'all_of',
    children: [leaf(), leaf(), ...different, inner, inner],
  };
  const lines = ruleLines(root);
  expect(lines).toEqual([
    '- 全部分支（AND）（目录原文在这一组里把同一门课列了不止一次，这里只显示一次）',
    '  - CS 5800',
    '  - CS 7800',
    '  - CS 5800（最低成绩：B）',
    '  - CS 5800（原文 level 标记：Graduate（不自动判断适用学生））',
    '  - CS 5800（原文明示可并修；仍需核实其余条件）',
    '  - 任一分支（OR）（目录原文在这一组里把同一门课列了不止一次，这里只显示一次）',
    '    - CS 5800',
    '  - 任一分支（OR）（目录原文在这一组里把同一门课列了不止一次，这里只显示一次）',
    '    - CS 5800',
  ]);
});
