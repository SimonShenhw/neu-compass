import type { ProgramNode } from '../api/requisites';
import type { Schemas } from '../api/types';
import { nonblank, oneOf, realDate } from './programGuard';
import { fullMatch, integer, list, object, string } from './searchGuard';

// Which classes a term's schedule lists (schemas/class_schedule.py). The data is optional: missing or misshapen, it
// reads as null and the pages say nothing about classes. Only the fields shown here are checked and typed.
export type TermRef = Pick<Schemas['TermRef'], 'season' | 'year'>;
interface ScheduleHead {
  term: TermRef & Pick<Schemas['ClassTerm'], 'code'>;
  ended: boolean;
  checked_on: string;
  source_url: string;
  past_since: TermRef | null;
}
type Counts = Pick<
  Schemas['CourseOffer'],
  'boston' | 'online' | 'elsewhere' | 'arranged'
>;
export type CourseOffer = Counts & {
  title: string | null;
  last: Schemas['PastTerm'] | null;
  coop: boolean;
};
export interface PlanSchedule extends ScheduleHead {
  courses: Record<string, CourseOffer>;
}
export type ClassSection = Schemas['ClassSection'];
export interface CourseSchedule extends ScheduleHead {
  sections: ClassSection[];
  arranged: number;
  past: Schemas['PastTerm'][];
  coop: boolean;
}

const BOSTON = 'Boston';
const ONLINE = 'Online';
const OFFICIAL = 'https://nubanner.neu.edu/';
const SEASONS = {
  winter: '冬季',
  spring: '春季',
  summer: '夏季',
  fall: '秋季',
};
const PLACES = {
  boston: '波士顿',
  online: '线上',
  elsewhere: '别的校区',
  arranged: '单独安排',
};
const MODES = {
  in_person: '面授',
  hybrid: '大部分到教室、一部分线上',
  online: '线上',
  live_cast: '到教室，老师远程直播',
  other: null,
};
const DAYS: Readonly<Record<string, string>> = {
  M: '周一',
  T: '周二',
  W: '周三',
  R: '周四',
  F: '周五',
  S: '周六',
  U: '周日',
};
const CAMPUSES = new Map([
  [BOSTON, '波士顿'],
  [ONLINE, '线上'],
  ['Seattle, WA', '西雅图'],
  ['Silicon Valley, CA', '硅谷'],
  ['Oakland, CA', '奥克兰'],
  ['New York, NY', '纽约'],
  ['Arlington, VA', '阿灵顿'],
  ['Miami, FL', '迈阿密'],
  ['Portland, Maine', '波特兰'],
  ['Charlotte, NC', '夏洛特'],
  ['Burlington', '伯灵顿'],
  ['Toronto, Canada', '多伦多'],
  ['Vancouver, Canada', '温哥华'],
  ['London', '伦敦'],
]);
// A class with a time whose campus the schedule leaves out: it may well be in Boston.
const UNSTATED = 'Not stated';

const orNull = (v: unknown, check: (v: unknown) => boolean) =>
  v === null || check(v);
const termRef = (v: unknown) =>
  object(v) &&
  oneOf(v.season, Object.keys(SEASONS)) &&
  integer(v.year, 2000, 2100);
const clock = (v: unknown) =>
  string(v) && fullMatch(/([01]\d|2[0-3]):[0-5]\d/, v);
const all = (v: unknown, check: (v: unknown) => boolean) =>
  list(v, (item): item is unknown => check(item)) !== null;

function head(v: Record<string, unknown>) {
  return (
    termRef(v.term) &&
    object(v.term) &&
    string(v.term.code) &&
    fullMatch(/\d{6}/, v.term.code) &&
    typeof v.ended === 'boolean' &&
    realDate(v.checked_on) &&
    string(v.source_url) &&
    v.source_url.startsWith(OFFICIAL) &&
    orNull(v.past_since, termRef)
  );
}
const meeting = (v: unknown) =>
  object(v) &&
  string(v.days) &&
  fullMatch(/[MTWRFSU]+/, v.days) &&
  clock(v.begin) &&
  clock(v.end) &&
  orNull(v.dates, (n) => integer(n, 1));
const section = (v: unknown) =>
  object(v) &&
  nonblank(v.campus, 200) &&
  oneOf(v.mode, Object.keys(MODES)) &&
  orNull(v.title, string) &&
  all(v.meetings, meeting) &&
  orNull(v.starts_on, realDate) &&
  orNull(v.ends_on, realDate) &&
  integer(v.count, 1);
const pastTerm = (v: unknown) =>
  termRef(v) &&
  object(v) &&
  all(v.places, (place) => oneOf(place, Object.keys(PLACES))) &&
  (v.places as unknown[]).length > 0;
const offer = (v: unknown) =>
  object(v) &&
  orNull(v.title, string) &&
  integer(v.boston) &&
  integer(v.online) &&
  integer(v.elsewhere) &&
  integer(v.arranged) &&
  orNull(v.last, pastTerm) &&
  typeof v.coop === 'boolean';

export function parsePlanSchedule(value: unknown): PlanSchedule | null {
  return object(value) &&
    head(value) &&
    object(value.courses) &&
    Object.values(value.courses).every(offer)
    ? (value as unknown as PlanSchedule)
    : null;
}
export function parseCourseSchedule(value: unknown): CourseSchedule | null {
  return object(value) &&
    head(value) &&
    all(value.sections, section) &&
    integer(value.arranged) &&
    all(value.past, pastTerm) &&
    typeof value.coop === 'boolean'
    ? (value as unknown as CourseSchedule)
    : null;
}

export const termLabel = ({ season, year }: TermRef) =>
  `${year} ${SEASONS[season]}`;
export function dayLabel(day: string) {
  const [, month, date] = day.split('-').map(Number);
  return `${month} 月 ${date} 日`;
}
// The day the schedule was read, with its year: it is often read before the new year and looked at after.
export const checkedLabel = ({ checked_on }: ScheduleHead) =>
  `${checked_on.slice(0, 4)} 年 ${dayLabel(checked_on)}`;
export const campusLabel = (campus: string) => CAMPUSES.get(campus) ?? campus;
export const placesLabel = (places: Schemas['PastTerm']['places']) =>
  places.map((place) => PLACES[place]).join('、');

// The one group a course belongs to, seen from Boston: the first that applies. Arranged before elsewhere: a student
// here can set up a project whose only classes are on another campus.
export type Group = 'boston' | 'online' | 'arranged' | 'elsewhere' | 'none';
export function groupOf(offer: Counts): Group {
  const order = ['boston', 'online', 'arranged', 'elsewhere'] as const;
  return order.find((place) => offer[place] > 0) ?? 'none';
}
// `since`: how far back the schedule goes, for a course it has never listed; null leaves that out.
export function offerText(
  offer: Counts & Pick<CourseOffer, 'last' | 'coop'>,
  since: TermRef | null,
): string {
  const group = groupOf(offer);
  // The public schedule often leaves a co-op registration out, so what it says of one is no help either way.
  if (offer.coop && (group === 'none' || group === 'arranged'))
    return 'Co-op 登记，问项目';
  switch (group) {
    case 'boston':
      return offer.online > 0 ? '波士顿、线上有班' : '波士顿有班';
    case 'online':
      return '线上有班、波士顿没有';
    case 'elsewhere':
      return '只在别的校区有班';
    case 'arranged':
      return '单独安排，要自己联系老师或项目';
    case 'none': {
      const before = beforeText(offer.last, since);
      return `课表上没有${before ? `（${before}）` : ''}`;
    }
  }
}
// When a course without a class now last had one, which tells a student whether waiting a term may help.
export const beforeText = (
  last: Schemas['PastTerm'] | null,
  since: TermRef | null,
) =>
  last
    ? `上次 ${lastLabel(last)}`
    : since && `往前查到 ${termLabel(since)}都没有`;
// Where the last one was is said only when it was not in Boston, whose classes these pages are about.
const lastLabel = (last: Schemas['PastTerm']) =>
  termLabel(last) +
  (last.places.includes('boston') ? '' : `，${placesLabel(last.places)}`);
// The earlier terms with a class, newest first, `most` of them; it says how far back the schedule goes, or the list would
// read as the course's whole history.
export function pastText({ past, past_since }: CourseSchedule, most: number) {
  const terms = past
    .slice(0, most)
    .map((term) => `${termLabel(term)}（${placesLabel(term.places)}）`)
    .join('、');
  const since = past_since && `（往前查到 ${termLabel(past_since)}）`;
  const all = past.length > most ? `，共 ${past.length} 个学期` : '';
  return `以前开过${since ?? ''}：${terms}${all}`;
}
export function offerFor(schedule: PlanSchedule, code: string) {
  return Object.hasOwn(schedule.courses, code) ? schedule.courses[code]! : null;
}
export function courseCounts({ sections, arranged }: CourseSchedule): Counts {
  const counts = { boston: 0, online: 0, elsewhere: 0, arranged };
  for (const { campus, count } of sections)
    if (campus === BOSTON) counts.boston += count;
    else if (campus === ONLINE) counts.online += count;
    else counts.elsewhere += count;
  return counts;
}
// The sections of the course page's places; elsewhere only says how many classes each campus has.
export function sectionsByPlace({ sections }: CourseSchedule) {
  const at = (place: string) => sections.filter((s) => s.campus === place);
  const elsewhere = new Map<string, number>();
  for (const { campus, count } of sections)
    if (![BOSTON, ONLINE, UNSTATED].includes(campus))
      elsewhere.set(campus, (elsewhere.get(campus) ?? 0) + count);
  return {
    boston: at(BOSTON),
    online: at(ONLINE),
    unstated: at(UNSTATED),
    elsewhere: [...elsewhere],
  };
}
// A co-op registration that is not taught: the schedule says nothing useful of it, its earlier terms included.
export const onlyRegistration = ({ coop, sections }: CourseSchedule) =>
  coop && sections.length === 0;

// Every code a plan names anywhere, its exclusions too, as explicitly_named in schemas/course_program_context.py has
// it: a named code is never also said to count by its subject or number. By kind, as only the fields of a node's own
// kind are sure to be there (programTree).
export function namedCodes(node: ProgramNode): string[] {
  if (node.kind === 'course') return [node.course_code!];
  if (node.kind === 'select')
    return [...node.course_codes, ...node.excluded_course_codes];
  return node.children.flatMap(namedCodes);
}
// The codes a selection lets in by subject or number range that its plan does not name (`named`: namedCodes of the
// whole plan). The schedule covers all of the program's plans, so each selection picks out its own.
export function openPool(
  schedule: PlanSchedule,
  node: ProgramNode,
  named: readonly string[],
): string[] {
  return Object.keys(schedule.courses).filter((code) => {
    const [subject = '', number = ''] = code.split(' ');
    return (
      !named.includes(code) &&
      Number(number.replace(/\D/g, '')) >= 5000 &&
      (node.subject_codes.includes(subject) ||
        node.course_ranges.some(({ start, end }) => {
          const [from, first] = start.split(' ');
          return (
            subject === from &&
            /^\d+$/.test(number) &&
            Number(number) >= Number(first) &&
            Number(number) <= Number(end.split(' ')[1])
          );
        }))
    );
  });
}

export function timesText(meetings: ClassSection['meetings']) {
  return (
    meetings
      .map(
        ({ days, begin, end, dates }) =>
          `${Array.from(days, (day) => DAYS[day]).join('、')} ${begin}–${end}` +
          (dates === null ? '' : `（共 ${dates} 次）`),
      )
      .join('；') || '课表没写上课时间'
  );
}
export function sectionLine(section: ClassSection) {
  const { campus, mode, starts_on, ends_on, count, title } = section;
  // Under "online" the word would only repeat the heading.
  const how = campus === ONLINE && mode === 'online' ? null : MODES[mode];
  const when = [timesText(section.meetings), how].filter(Boolean).join(' · ');
  return [
    count > 1 ? `${when}（${count} 个班）` : when,
    (starts_on !== null || ends_on !== null) &&
      `只上 ${starts_on === null ? '开学' : dayLabel(starts_on)}–${ends_on === null ? '期末' : dayLabel(ends_on)}`,
    title,
  ]
    .filter(Boolean)
    .join(' · ');
}

// SearchNEU's addresses put a 1 after the registrar's term code.
export const searchNeuUrl = (schedule: ScheduleHead, code: string) =>
  `https://searchneu.com/catalog/${schedule.term.code}1/${encodeURIComponent(code)}`;
