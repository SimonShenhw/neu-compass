import type { Schemas } from '../api/types';

// Class-schedule answers as the API sends them, for the tests; each call is a fresh copy to edit.
const head = (): Omit<Schemas['PlanScheduleOut'], 'courses'> => ({
  term: {
    season: 'spring',
    year: 2027,
    code: '202730',
    starts_on: '2027-01-06',
    ends_on: '2027-04-24',
  },
  ended: false,
  checked_on: '2026-12-25',
  source_url:
    'https://nubanner.neu.edu/StudentRegistrationSsb/ssb/term/termSelection?mode=search',
  past_since: { season: 'fall', year: 2024 },
});
export const offer = (
  overrides: Partial<Schemas['CourseOffer']> = {},
): Schemas['CourseOffer'] => ({
  title: 'A Course',
  boston: 0,
  online: 0,
  elsewhere: 0,
  arranged: 0,
  last: null,
  coop: false,
  ...overrides,
});
export const planSchedule = (
  courses: Record<string, Schemas['CourseOffer']>,
  overrides: Partial<Schemas['PlanScheduleOut']> = {},
): Schemas['PlanScheduleOut'] => ({ ...head(), courses, ...overrides });
export const section = (
  overrides: Partial<Schemas['ClassSection']> = {},
): Schemas['ClassSection'] => ({
  campus: 'Boston',
  mode: 'in_person',
  title: null,
  meetings: [{ days: 'MR', begin: '11:45', end: '13:25', dates: null }],
  starts_on: null,
  ends_on: null,
  count: 1,
  ...overrides,
});
export const courseSchedule = (
  overrides: Partial<Schemas['CourseScheduleOut']> = {},
): Schemas['CourseScheduleOut'] => ({
  ...head(),
  sections: [],
  arranged: 0,
  past: [],
  coop: false,
  ...overrides,
});
export const past = (
  season: Schemas['PastTerm']['season'],
  year: number,
  places: Schemas['PastTerm']['places'] = ['boston'],
): Schemas['PastTerm'] => ({ season, year, places });
