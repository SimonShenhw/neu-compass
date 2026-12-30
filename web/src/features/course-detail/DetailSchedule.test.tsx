import { render, screen, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { expect, it, vi } from 'vitest';
import { axe } from 'vitest-axe';
import { courseSchedule, past, section } from '../../test/classScheduleData';
import { CourseDetail } from './CourseDetail';
import { detailData } from './detailTestUtils';

const page = (class_schedule?: unknown) =>
  render(
    <CourseDetail
      course={{ ...detailData(), class_schedule }}
      compare={[]}
      onAddToCompare={vi.fn()}
      onOpenCourse={vi.fn()}
    />,
  );
const block = (name = '2027 春季课表') => screen.getByRole('region', { name });
// What the block says: its paragraphs and headings, its list items and the summaries, in order.
const said = () =>
  [...block().querySelectorAll('h3, h4, p, li, summary')].map(
    (e) => e.textContent,
  );
const FOOT =
  '课表是 2026 年 12 月 25 日查的，有班不等于选得上。空位、任课老师和班号看 SearchNEU（学生做的网站）或 官方课表。';
const FOOT_WITHOUT =
  '课表是 2026 年 12 月 25 日查的，之后有没有变看 官方课表。';

it('lists the classes by place, the earlier terms and where to look further', () => {
  page(
    courseSchedule({
      sections: [
        section(),
        section({
          title: 'Geometric Deep Learning',
          meetings: [{ days: 'TF', begin: '13:35', end: '15:15', dates: null }],
        }),
        section({ campus: 'Online', mode: 'online', meetings: [] }),
        section({ campus: 'Seattle, WA', count: 2 }),
        section({ campus: 'Silicon Valley, CA' }),
      ],
      arranged: 3,
      past: [past('fall', 2026, ['boston', 'online']), past('spring', 2026)],
    }),
  );
  expect(said()).toEqual([
    '2027 春季课表',
    '波士顿',
    '周一、周四 11:45–13:25 · 面授',
    '周二、周五 13:35–15:15 · 面授 · Geometric Deep Learning',
    '线上',
    '课表没写上课时间',
    '别的校区：西雅图 2 个班、硅谷 1 个班',
    '另外还有单独安排的，没有固定时间（论文、项目、独立研究这类），要自己联系老师或项目。',
    '以前开过（往前查到 2024 秋季）：2026 秋季（波士顿、线上）、2026 春季（波士顿）',
    FOOT,
  ]);
  expect(
    within(block())
      .getAllByRole('link')
      .map((a) => [a.textContent, a.getAttribute('href')]),
  ).toEqual([
    ['SearchNEU', 'https://searchneu.com/catalog/2027301/CS%206140'],
    [
      '官方课表',
      'https://nubanner.neu.edu/StudentRegistrationSsb/ssb/term/termSelection?mode=search',
    ],
  ]);
});
it('stands between the overview and the students’ estimates', () => {
  const { container } = page(courseSchedule());
  const overview = container.querySelector('[data-kind="note_link"]')!;
  const estimates = screen.getByText('学生评价里的估计：');
  const { DOCUMENT_POSITION_FOLLOWING: following } = Node;
  expect(overview.compareDocumentPosition(block()) & following).toBeTruthy();
  expect(block().compareDocumentPosition(estimates) & following).toBeTruthy();
});
it('shows eight lines of a campus and folds the rest', () => {
  const sections = (n: number) =>
    Array.from({ length: n }, (_, i) => section({ title: `Topic ${i + 1}` }));
  const { unmount } = page(courseSchedule({ sections: sections(20) }));
  const rest = block().querySelector('details')!;
  expect(rest.open).toBe(false);
  expect(rest.querySelector('summary')).toHaveTextContent(/^还有 12 行$/);
  expect(rest.querySelectorAll('li')).toHaveLength(12);
  expect(rest.querySelector('li')).toHaveTextContent(/Topic 9$/);
  expect(block().querySelectorAll('li')).toHaveLength(20);
  unmount();
  page(courseSchedule({ sections: sections(8) }));
  expect(block().querySelector('details')).toBeNull();
});
it('says when all of it is arranged one by one', () => {
  page(courseSchedule({ arranged: 2 }));
  expect(said()).toEqual([
    '2027 春季课表',
    '单独安排的，没有固定时间（论文、项目、独立研究这类），要自己联系老师或项目。',
    FOOT_WITHOUT,
  ]);
});
it('says that Boston has none when only other places do, unless it can be arranged here', () => {
  const online = section({ campus: 'Online', mode: 'online', meetings: [] });
  const { unmount } = page(courseSchedule({ sections: [online] }));
  expect(said()).toEqual([
    '2027 春季课表',
    '波士顿校区没有班。',
    '线上',
    '课表没写上课时间',
    FOOT,
  ]);
  unmount();
  page(
    courseSchedule({
      sections: [section({ campus: 'Seattle, WA' })],
      arranged: 1,
    }),
  );
  expect(said().join()).toMatch(/西雅图 1 个班,另外还有单独安排的/);
  expect(said().join()).not.toContain('波士顿');
});
it('a class whose campus the schedule leaves out is neither in Boston nor elsewhere', () => {
  const unstated = section({ campus: 'Not stated' });
  const { unmount } = page(courseSchedule({ sections: [unstated] }));
  expect(said()).toEqual([
    '2027 春季课表',
    '课表没写校区',
    '周一、周四 11:45–13:25 · 面授',
    FOOT,
  ]);
  unmount();
  page(
    courseSchedule({ sections: [unstated, section({ campus: 'Burlington' })] }),
  );
  expect(said().slice(1, -1)).toEqual([
    '课表没写校区',
    '周一、周四 11:45–13:25 · 面授',
    '别的校区：伯灵顿 1 个班',
  ]);
});
it('a co-op registration says where to ask, listed or not', () => {
  const COOP =
    '这是 Co-op 登记用的课号，不是一门要上的课，公开课表常常不列；登记问项目或 Co-op 顾问。';
  for (const arranged of [0, 1]) {
    // Its earlier terms would read as a course that was taught.
    const { unmount } = page(
      courseSchedule({ coop: true, arranged, past: [past('fall', 2025)] }),
    );
    expect(said()).toEqual(['2027 春季课表', COOP, FOOT_WITHOUT]);
    unmount();
  }
  page(courseSchedule({ coop: true, arranged: 1, sections: [section()] }));
  expect(said().join()).toMatch(/波士顿,周一.*,另外还有单独安排的/);
  expect(said()).not.toContain(COOP);
});
it('says when there is no class, with the earlier terms or that there were none', () => {
  const { unmount } = page(courseSchedule({ past: [past('fall', 2025)] }));
  expect(within(block()).getAllByRole('link')).toHaveLength(1);
  expect(said()).toEqual([
    '2027 春季课表',
    '2027 春季的课表上没有这门课。',
    '以前开过（往前查到 2024 秋季）：2025 秋季（波士顿）',
    FOOT_WITHOUT,
  ]);
  unmount();
  page(courseSchedule());
  expect(said()).toEqual([
    '2027 春季课表',
    '2027 春季的课表上没有这门课。',
    '往前查到 2024 秋季，课表上都没有。',
    FOOT_WITHOUT,
  ]);
});
it('lists six earlier terms and counts the others', () => {
  const terms = [2026, 2025, 2024, 2023].flatMap((year) => [
    past('fall', year),
    past('spring', year),
  ]);
  const { unmount } = page(
    courseSchedule({ sections: [section()], past: terms }),
  );
  expect(said().at(-2)).toBe(
    '以前开过（往前查到 2024 秋季）：2026 秋季（波士顿）、2026 春季（波士顿）、2025 秋季（波士顿）、2025 春季（波士顿）、2024 秋季（波士顿）、2024 春季（波士顿），共 8 个学期',
  );
  unmount();
  page(courseSchedule({ sections: [section()], past: terms.slice(0, 6) }));
  expect(said().at(-2)).toMatch(/2024 春季（波士顿）$/);
});
it.each([
  ['classes', [section()]],
  ['none', []],
])('says in the heading that the term is over (with %s)', (_name, sections) => {
  page(courseSchedule({ ended: true, sections }));
  expect(
    screen.getByRole('heading', {
      name: '2027 春季课表（这学期已经结束）',
      level: 3,
    }),
  ).toBeVisible();
});
it('without a usable schedule the page is what it was', () => {
  const { container, unmount } = page();
  const before = container.innerHTML.replaceAll(/[_«:]r[\da-z]+[_»:]/g, '');
  unmount();
  for (const value of [null, {}, { ...courseSchedule(), sections: null }]) {
    const { container, unmount } = page(value);
    expect(container.innerHTML.replaceAll(/[_«:]r[\da-z]+[_»:]/g, '')).toBe(
      before,
    );
    unmount();
  }
  expect(before).not.toContain('春季课表');
});
it('a missing meeting list on a later section leaves the course usable without a timetable', () => {
  const later: Partial<ReturnType<typeof section>> = section();
  delete later.meetings;
  page({ ...courseSchedule(), sections: [section(), later] });
  expect(screen.queryByRole('region', { name: /春季课表/ })).toBeNull();
  expect(
    screen.getByRole('heading', { name: 'Machine Learning' }),
  ).toBeVisible();
  expect(screen.getByRole('button', { name: '加入对比' })).toBeEnabled();
});

it('a first timetable with no earlier terms says only that this term has no class', () => {
  page(courseSchedule({ past_since: null }));
  expect(said()).toEqual([
    '2027 春季课表',
    '2027 春季的课表上没有这门课。',
    FOOT_WITHOUT,
  ]);
});

it('one extra section can be opened to read its time and topic', async () => {
  const sections = Array.from({ length: 8 }, (_, i) =>
    section({ title: `Topic ${i + 1}` }),
  );
  page(
    courseSchedule({ sections: [...sections, section({ title: 'Robotics' })] }),
  );
  const schedule = within(block());
  await userEvent.click(schedule.getByText('还有 1 行'));
  expect(schedule.getByText(/11:45–13:25 .*Robotics$/)).toBeVisible();
});

it('has no axe violations', async () => {
  const sections = Array.from({ length: 9 }, () => section());
  const { container } = page(courseSchedule({ sections }));
  expect(
    (await axe(container, { rules: { 'color-contrast': { enabled: false } } }))
      .violations,
  ).toEqual([]);
});
