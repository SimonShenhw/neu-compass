// GET /resolve/course (R3e): a course page's address, or an old ?course= link, as the courses it names, most specific
// first, none for a dead link, which is an answer and not an error (api/routes/resolve.py); then `scheduled` can hold a
// course that only the class schedule has. The ref is a course the student opened: it stays in this tab's query cache
// and is never logged (R0 14.1).
import { queryOptions } from '@tanstack/react-query';
import { parseCourseSchedule } from '../models/classSchedule';
import { apiGet, apiPath, isJsonObject, unreadableAnswer } from './client';
import { PUBLIC_FRESH_MS } from './queries';

export interface ResolvedCourse {
  course_id: string;
  primary_code: string;
  primary_name: string;
}

export interface ScheduledCourse {
  code: string;
  name: string | null;
  class_schedule: unknown;
}
export interface Resolved {
  matches: ResolvedCourse[];
  scheduled: ScheduledCourse | null;
}

const text = (value: unknown): value is string =>
  typeof value === 'string' && value.trim() !== '';

// The class schedule is extra everywhere: misshapen, it is left out and the address names no course, as before.
function parseScheduled(value: unknown): ScheduledCourse | null {
  return isJsonObject(value) &&
    text(value.code) &&
    (value.name === null || text(value.name)) &&
    parseCourseSchedule(value.class_schedule)
    ? {
        code: value.code,
        name: value.name,
        class_schedule: value.class_schedule,
      }
    : null;
}

// The matches, each checked; one that is not a course makes the whole answer unreadable, as R2b's parsers do.
export function parseResolved(value: unknown): Resolved {
  if (!isJsonObject(value) || !Array.isArray(value.matches))
    throw unreadableAnswer();
  const matches = value.matches.map((match: unknown) => {
    if (
      !isJsonObject(match) ||
      !text(match.course_id) ||
      !text(match.primary_code) ||
      typeof match.primary_name !== 'string'
    )
      throw unreadableAnswer();
    return {
      course_id: match.course_id,
      primary_code: match.primary_code,
      primary_name: match.primary_name,
    };
  });
  return { matches, scheduled: parseScheduled(value.scheduled) };
}

export function resolveQuery(ref: string) {
  return queryOptions({
    queryKey: ['resolve', ref],
    queryFn: async ({ signal }) =>
      parseResolved(
        await apiGet(apiPath('/resolve/course'), {
          timeout: 'read',
          signal,
          query: { ref },
        }),
      ),
    staleTime: PUBLIC_FRESH_MS,
  });
}
