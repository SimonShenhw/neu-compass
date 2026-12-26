import { describe, expect, it } from 'vitest';
import type { ProgramNode } from '../api/requisites';
import {
  courseSchedule,
  offer,
  past,
  planSchedule,
  section,
} from '../test/classScheduleData';
import {
  campusLabel,
  checkedLabel,
  courseCounts,
  dayLabel,
  groupOf,
  namedCodes,
  offerFor,
  offerText,
  openPool,
  parseCourseSchedule,
  parsePlanSchedule,
  pastText,
  placesLabel,
  searchNeuUrl,
  sectionLine,
  sectionsByPlace,
  termLabel,
  timesText,
} from './classSchedule';

// A copy of `value` with one field replaced, or taken out (undefined).
function edited(value: unknown, path: string, replacement: unknown) {
  const copy = structuredClone(value) as Record<string, unknown>;
  const keys = path.split('.');
  let at = copy;
  for (const key of keys.slice(0, -1)) at = at[key] as Record<string, unknown>;
  if (replacement === undefined) delete at[keys.at(-1)!];
  else at[keys.at(-1)!] = replacement;
  return copy;
}
const plan = planSchedule({
  'CS 5010': offer({ boston: 2, last: past('fall', 2026) }),
});
const course = courseSchedule({
  sections: [
    section({ title: 'T', starts_on: '2027-03-15', ends_on: '2027-05-02' }),
  ],
  past: [past('fall', 2026, ['boston', 'online'])],
});

describe('what counts as a schedule', () => {
  it('takes the API’s answers, and ignores fields it does not show', () => {
    expect(parsePlanSchedule(plan)).toEqual(plan);
    expect(parseCourseSchedule(course)).toEqual(course);
    expect(parsePlanSchedule({ ...plan, later: 1 })).not.toBeNull();
    expect(
      parseCourseSchedule(edited(course, 'sections.0.later', 1)),
    ).not.toBeNull();
    expect(
      parsePlanSchedule(edited(plan, 'term.starts_on', undefined)),
    ).not.toBeNull();
    expect(parsePlanSchedule(planSchedule({}))).not.toBeNull();
    expect(parseCourseSchedule(courseSchedule())).not.toBeNull();
    expect(
      parseCourseSchedule(courseSchedule({ past_since: null })),
    ).not.toBeNull();
    // The first file ever made has no earlier term, for a plan as for a course.
    expect(
      parsePlanSchedule(planSchedule({}, { past_since: null })),
    ).not.toBeNull();
  });
  it('takes an evening class and a single day, an exam say', () => {
    const evening = {
      days: 'M',
      begin: '20:00',
      end: '23:59',
      dates: null,
    } as const;
    const read = parseCourseSchedule(
      courseSchedule({
        sections: [
          section({ meetings: [evening, { ...evening, days: 'S', dates: 1 }] }),
        ],
      }),
    );
    expect(read?.sections[0]?.meetings).toHaveLength(2);
  });
  it('one course that is not as it should be makes a plan’s answer none, wherever it stands', () => {
    const courses = { 'CS 5010': offer({ boston: 1 }), 'CS 5800': offer() };
    expect(parsePlanSchedule(planSchedule(courses))).not.toBeNull();
    for (const code of Object.keys(courses))
      expect(
        parsePlanSchedule(
          edited(planSchedule(courses), `courses.${code}.boston`, '2'),
        ),
      ).toBeNull();
  });
  it.each([null, undefined, [], 'x', 1, {}])('%j is none', (value) => {
    expect(parsePlanSchedule(value)).toBeNull();
    expect(parseCourseSchedule(value)).toBeNull();
  });
  it.each([
    ['term', undefined],
    ['term', null],
    ['term.season', undefined],
    ['term.season', 'autumn'],
    ['term.season', 'toString'],
    ['term.year', '2027'],
    ['term.year', 20.5],
    ['term.code', undefined],
    ['term.code', 202730],
    ['term.code', '20273'],
    ['term.code', '2027300'],
    ['term.code', '20273/'],
    ['ended', undefined],
    ['ended', 'false'],
    ['checked_on', undefined],
    ['checked_on', '2026-02-30'],
    ['checked_on', '2026-12-25T00:00:00'],
    ['source_url', undefined],
    ['source_url', 'https://example.com/https://nubanner.neu.edu/'],
    ['source_url', 'http://nubanner.neu.edu/'],
    ['source_url', 'https://nubanner.neu.edu.example.com/'],
  ])('%s = %j makes either answer none', (path, value) => {
    expect(parsePlanSchedule(edited(plan, path, value))).toBeNull();
    expect(parseCourseSchedule(edited(course, path, value))).toBeNull();
  });
  it.each([
    ['courses', undefined],
    ['courses', []],
    ['courses.CS 5010', null],
    ['courses.CS 5010.title', undefined],
    ['courses.CS 5010.title', 5],
    ['courses.CS 5010.boston', undefined],
    ['courses.CS 5010.boston', '2'],
    ['courses.CS 5010.online', -1],
    ['courses.CS 5010.elsewhere', 0.5],
    ['courses.CS 5010.arranged', null],
    ['courses.CS 5010.last', undefined],
    ['courses.CS 5010.last', { season: 'fall' }],
    ['courses.CS 5010.coop', undefined],
  ])('%s = %j makes a plan’s answer none', (path, value) => {
    expect(parsePlanSchedule(edited(plan, path, value))).toBeNull();
  });
  it.each([
    ['sections', undefined],
    ['sections', {}],
    ['sections.0', null],
    ['sections.0.campus', ''],
    ['sections.0.campus', undefined],
    ['sections.0.mode', 'hybird'],
    ['sections.0.title', undefined],
    ['sections.0.count', 0],
    ['sections.0.count', '1'],
    ['sections.0.starts_on', undefined],
    ['sections.0.starts_on', '2027-02-29'],
    ['sections.0.ends_on', '2027-13-01'],
    ['sections.0.meetings', null],
    ['sections.0.meetings.0.days', ''],
    ['sections.0.meetings.0.days', 'MX'],
    ['sections.0.meetings.0.begin', '24:00'],
    ['sections.0.meetings.0.end', '1:25'],
    ['sections.0.meetings.0.dates', 0],
    ['sections.0.meetings.0.dates', undefined],
    ['arranged', undefined],
    ['arranged', -1],
    ['past', undefined],
    ['past.0.season', 'x'],
    ['past.0.places', undefined],
    ['past.0.places', []],
    ['past.0.places', ['mars']],
    ['past_since', undefined],
    ['past_since', '2024'],
    ['coop', undefined],
    ['coop', null],
  ])('%s = %j makes a course’s answer none', (path, value) => {
    expect(parseCourseSchedule(edited(course, path, value))).toBeNull();
  });
});

it.each([
  [
    { boston: 1, online: 1, elsewhere: 1, arranged: 1 },
    'boston',
    '波士顿、线上有班',
  ],
  [{ boston: 1, elsewhere: 2, arranged: 1 }, 'boston', '波士顿有班'],
  [{ online: 1, elsewhere: 1, arranged: 1 }, 'online', '线上有班、波士顿没有'],
  // A project a student here can set up, whatever another campus has.
  [{ elsewhere: 1, arranged: 1 }, 'arranged', '单独安排，要自己联系老师或项目'],
  [{ elsewhere: 1 }, 'elsewhere', '只在别的校区有班'],
  [{}, 'none', '课表上没有'],
] as const)('%j is in group %s: %s', (counts, group, text) => {
  expect(groupOf(offer(counts))).toBe(group);
  expect(offerText(offer(counts), null)).toBe(text);
});
it('the last term, or how far back there was none, is told only of a course with no class now', () => {
  const last = past('fall', 2026);
  const since = { season: 'fall', year: 2024 } as const;
  expect(offerText(offer({ last }), since)).toBe(
    '课表上没有（上次 2026 秋季）',
  );
  expect(offerText(offer(), since)).toBe(
    '课表上没有（往前查到 2024 秋季都没有）',
  );
  expect(offerText(offer({ last, boston: 1 }), since)).toBe('波士顿有班');
  expect(offerText(offer({ arranged: 1 }), since)).toBe(
    '单独安排，要自己联系老师或项目',
  );
  // A last time without Boston says where it was.
  const online = past('summer', 2026, ['online', 'elsewhere']);
  expect(offerText(offer({ last: online }), since)).toBe(
    '课表上没有（上次 2026 夏季，线上、别的校区）',
  );
  const both = past('summer', 2026, ['boston', 'online']);
  expect(offerText(offer({ last: both }), since)).toBe(
    '课表上没有（上次 2026 夏季）',
  );
});
it('a co-op registration reads the same whether the schedule lists it or not', () => {
  const coop = { coop: true, last: past('spring', 2026, ['arranged']) };
  for (const counts of [{}, { arranged: 1 }])
    expect(offerText(offer({ ...coop, ...counts }), null)).toBe(
      'Co-op 登记，问项目',
    );
  expect(offerText(offer({ ...coop, boston: 1 }), null)).toBe('波士顿有班');
  expect(offerText(offer({ ...coop, elsewhere: 1 }), null)).toBe(
    '只在别的校区有班',
  );
});
it('the earlier terms say where, how far back the schedule goes, and how many there are when not all are listed', () => {
  const past3 = [
    past('fall', 2026, ['boston', 'online']),
    past('spring', 2026, ['elsewhere']),
    past('fall', 2025),
  ];
  const read = (overrides: Parameters<typeof courseSchedule>[0]) =>
    parseCourseSchedule(courseSchedule({ past: past3, ...overrides }))!;
  expect(pastText(read({}), 3)).toBe(
    '以前开过（往前查到 2024 秋季）：2026 秋季（波士顿、线上）、2026 春季（别的校区）、2025 秋季（波士顿）',
  );
  expect(pastText(read({ past_since: null }), 2)).toBe(
    '以前开过：2026 秋季（波士顿、线上）、2026 春季（别的校区），共 3 个学期',
  );
});
it('finds a course by its own code only', () => {
  const schedule = parsePlanSchedule(plan)!;
  expect(offerFor(schedule, 'CS 5010')?.boston).toBe(2);
  expect(offerFor(schedule, 'CS 5800')).toBeNull();
  expect(offerFor(schedule, 'constructor')).toBeNull();
});

it('names terms, days, places and campuses', () => {
  expect(
    (['winter', 'spring', 'summer', 'fall'] as const).map((season) =>
      termLabel({ season, year: 2027 }),
    ),
  ).toEqual(['2027 冬季', '2027 春季', '2027 夏季', '2027 秋季']);
  expect(dayLabel('2027-03-05')).toBe('3 月 5 日');
  expect(checkedLabel(courseSchedule({ checked_on: '2027-01-02' }))).toBe(
    '2027 年 1 月 2 日',
  );
  expect(placesLabel(['boston', 'online', 'elsewhere', 'arranged'])).toBe(
    '波士顿、线上、别的校区、单独安排',
  );
  expect(
    [
      'Boston',
      'Online',
      'Seattle, WA',
      'Silicon Valley, CA',
      'Oakland, CA',
      'New York, NY',
      'Arlington, VA',
      'Miami, FL',
      'Portland, Maine',
      'Charlotte, NC',
      'Burlington',
      'Toronto, Canada',
      'Vancouver, Canada',
      'London',
      'Nahant, MA',
    ].map(campusLabel),
  ).toEqual([
    '波士顿',
    '线上',
    '西雅图',
    '硅谷',
    '奥克兰',
    '纽约',
    '阿灵顿',
    '迈阿密',
    '波特兰',
    '夏洛特',
    '伯灵顿',
    '多伦多',
    '温哥华',
    '伦敦',
    'Nahant, MA',
  ]);
});
it('writes times by weekday, says how many single days, and when no time is given', () => {
  const at = { begin: '09:00', end: '10:30', dates: null };
  expect(timesText([{ ...at, days: 'MTWRFSU' }])).toBe(
    '周一、周二、周三、周四、周五、周六、周日 09:00–10:30',
  );
  expect(
    timesText([
      { ...at, days: 'M' },
      { days: 'S', begin: '13:00', end: '17:00', dates: 8 },
    ]),
  ).toBe('周一 09:00–10:30；周六 13:00–17:00（共 8 次）');
  expect(timesText([])).toBe('课表没写上课时间');
});
it.each([
  [{}, '周一、周四 11:45–13:25 · 面授'],
  [{ mode: 'hybrid' }, '周一、周四 11:45–13:25 · 大部分到教室、一部分线上'],
  [{ mode: 'live_cast' }, '周一、周四 11:45–13:25 · 到教室，老师远程直播'],
  [{ mode: 'other' }, '周一、周四 11:45–13:25'],
  [{ mode: 'online' }, '周一、周四 11:45–13:25 · 线上'],
  [{ campus: 'Online', mode: 'online', meetings: [] }, '课表没写上课时间'],
  // A lecture and a discussion: a clash with either one is a clash.
  [
    {
      meetings: [
        { days: 'T', begin: '09:50', end: '11:30', dates: null },
        { days: 'R', begin: '18:00', end: '21:20', dates: null },
      ],
    },
    '周二 09:50–11:30；周四 18:00–21:20 · 面授',
  ],
  [
    { campus: 'Online', mode: 'hybrid', meetings: [] },
    '课表没写上课时间 · 大部分到教室、一部分线上',
  ],
  [
    {
      title: 'Geometric Deep Learning',
      count: 2,
      starts_on: '2027-03-15',
      ends_on: '2027-05-02',
    },
    '周一、周四 11:45–13:25 · 面授（2 个班） · 只上 3 月 15 日–5 月 2 日 · Geometric Deep Learning',
  ],
  [
    { ends_on: '2027-03-02' },
    '周一、周四 11:45–13:25 · 面授 · 只上 开学–3 月 2 日',
  ],
  [
    { starts_on: '2027-03-02' },
    '周一、周四 11:45–13:25 · 面授 · 只上 3 月 2 日–期末',
  ],
] as const)('a class with %j reads %s', (overrides, text) => {
  const item = section(overrides as Parameters<typeof section>[0]);
  expect(sectionLine(item)).toBe(text);
});
it('counts classes, not lines, at each place and campus', () => {
  const schedule = parseCourseSchedule(
    courseSchedule({
      arranged: 4,
      sections: [
        section({ count: 2 }),
        section(),
        section({ campus: 'Online', count: 5 }),
        section({ campus: 'Seattle, WA' }),
        section({ campus: 'Seattle, WA', mode: 'hybrid' }),
        section({ campus: 'London', count: 3 }),
      ],
    }),
  )!;
  expect(courseCounts(schedule)).toEqual({
    boston: 3,
    online: 5,
    elsewhere: 5,
    arranged: 4,
  });
  // A class whose campus the schedule leaves out is a class all the same, not in Boston as far as anyone can tell.
  const unstated = courseSchedule({
    sections: [section({ campus: 'Not stated', count: 2 })],
  });
  expect(courseCounts(parseCourseSchedule(unstated)!)).toEqual({
    boston: 0,
    online: 0,
    elsewhere: 2,
    arranged: 0,
  });
  const places = sectionsByPlace(schedule);
  expect(places.boston).toHaveLength(2);
  expect(places.online).toHaveLength(1);
  expect(places.elsewhere).toEqual([
    ['Seattle, WA', 2],
    ['London', 3],
  ]);
});
it('the SearchNEU address has the term code, a 1, and the encoded course code', () => {
  expect(searchNeuUrl(parsePlanSchedule(plan)!, 'CS 5010')).toBe(
    'https://searchneu.com/catalog/2027301/CS%205010',
  );
  // A fall term has the code of the academic year it opens: not the year of its own name.
  const fall = planSchedule({});
  Object.assign(fall.term, { season: 'fall', year: 2026, code: '202710' });
  expect(searchNeuUrl(parsePlanSchedule(fall)!, 'CS 5010')).toBe(
    'https://searchneu.com/catalog/2027101/CS%205010',
  );
});

it('a selection’s open pool: its subjects and ranges, graduate codes only, without the named and the excluded', () => {
  const schedule = parsePlanSchedule(
    planSchedule(
      Object.fromEntries(
        [
          'INFO 6205',
          'INFO 5100A',
          'INFO 4999',
          'INFO 5000',
          'INFO 6105',
          'INFO 7390',
          'CS 5099',
          'CS 5100',
          'CS 5200A',
          'CS 7980',
          'CS 7981',
          'DS 5500',
        ].map((code) => [code, offer({ boston: 1 })]),
      ),
    ),
  )!;
  const node = {
    kind: 'select',
    course_codes: ['INFO 6105'],
    excluded_course_codes: ['INFO 7390'],
    subject_codes: ['INFO'],
    course_ranges: [{ start: 'CS 5100', end: 'CS 7980' }],
  } as unknown as ProgramNode;
  expect(openPool(schedule, node, namedCodes(node))).toEqual([
    'INFO 6205',
    'INFO 5100A',
    'INFO 5000',
    'CS 5100',
    'CS 7980',
  ]);
  expect(
    openPool(schedule, { ...node, subject_codes: [], course_ranges: [] }, []),
  ).toEqual([]);
  // Any one of several subjects or ranges lets a course in.
  const several = {
    ...node,
    subject_codes: ['ART', 'DS'],
    course_ranges: [
      { start: 'INFO 5000', end: 'INFO 5999' },
      { start: 'CS 7000', end: 'CS 7999' },
    ],
  };
  expect(openPool(schedule, several, [])).toEqual([
    'INFO 5000',
    'CS 7980',
    'CS 7981',
    'DS 5500',
  ]);
});
it('a plan’s own codes: the ones it lists or rules out, at any depth, optional parts too', () => {
  const leaf = (course_code: string) => ({ kind: 'course', course_code });
  const node = {
    kind: 'all_of',
    children: [
      leaf('CS 5010'),
      { kind: 'optional', children: [leaf('CS 7990')] },
      {
        kind: 'any_of',
        children: [
          {
            kind: 'select',
            course_codes: ['CS 5200'],
            excluded_course_codes: ['CS 6964'],
          },
        ],
      },
    ],
  } as unknown as ProgramNode;
  expect(namedCodes(node)).toEqual([
    'CS 5010',
    'CS 7990',
    'CS 5200',
    'CS 6964',
  ]);
});
