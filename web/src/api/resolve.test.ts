import type { QueryClient } from '@tanstack/react-query';
import { expect, it } from 'vitest';
import { ApiError } from './client';
import { createQueryClient } from './queries';
import { parseResolved, resolveQuery } from './resolve';
import { courseSchedule, past, section } from '../test/classScheduleData';
import { asked, fakeApi, json } from '../test/fakeApi';
import { expectTimeout } from '../test/timeouts';

const match = {
  course_id: 'c-cs-5800',
  primary_code: 'CS 5800',
  primary_name: 'Algorithms',
};

it('reads the matches, most specific first, and keeps only their three fields', () => {
  expect(
    parseResolved({
      ref: 'CS-5800',
      matches: [
        { ...match, extra: 'x' },
        { ...match, course_id: 'c-2' },
      ],
    }),
  ).toEqual({
    matches: [match, { ...match, course_id: 'c-2' }],
    scheduled: null,
  });
  expect(parseResolved({ ref: 'dead-link', matches: [] })).toEqual({
    matches: [],
    scheduled: null,
  });
  expect(
    parseResolved({ ref: 'x', matches: [{ ...match, primary_name: '' }] })
      .matches,
  ).toEqual([{ ...match, primary_name: '' }]);
});

it('reads a course only the class schedule has; one that is not as it should be is left out, not an error', () => {
  const scheduled = {
    code: 'INFO 7375',
    name: null,
    class_schedule: courseSchedule({ sections: [section()] }),
  };
  const read = (value: unknown) =>
    parseResolved({ ref: 'x', matches: [], scheduled: value }).scheduled;
  expect(read({ ...scheduled, extra: 1 })).toEqual(scheduled);
  expect(read({ ...scheduled, name: 'New' })?.name).toBe('New');
  // A thesis or project has no class of its own, and a course may have run in earlier terms only.
  for (const class_schedule of [
    courseSchedule({ arranged: 2 }),
    courseSchedule({ past: [past('fall', 2026)] }),
  ])
    expect(read({ ...scheduled, class_schedule })?.class_schedule).toEqual(
      class_schedule,
    );
  for (const value of [
    null,
    'INFO 7375',
    { ...scheduled, code: ' ' },
    { ...scheduled, name: undefined },
    { ...scheduled, name: '' },
    { ...scheduled, class_schedule: null },
    { ...scheduled, class_schedule: { ...scheduled.class_schedule, past: 1 } },
  ])
    expect(read(value)).toBeNull();
});

it.each([
  null,
  [],
  { ref: 'x' },
  { ref: 'x', matches: 'c-cs-5800' },
  { ref: 'x', matches: [null] },
  { ref: 'x', matches: [{ ...match, course_id: '' }] },
  { ref: 'x', matches: [{ ...match, course_id: ' ' }] },
  { ref: 'x', matches: [{ ...match, primary_code: 5800 }] },
  { ref: 'x', matches: [{ ...match, primary_name: null }] },
])('an answer that is not a list of courses is unreadable: %j', (value) => {
  expect(() => parseResolved(value)).toThrow(
    expect.objectContaining({ status: 502, errorType: 'invalid_response' }),
  );
});

it('asks /resolve/course with the ref as it is, and keeps the answer five minutes', async () => {
  const api = fakeApi(async () => json({ ref: 'CS-5800', matches: [match] }));
  const client: QueryClient = createQueryClient();
  expect(await client.fetchQuery(resolveQuery('CS-5800'))).toEqual({
    matches: [match],
    scheduled: null,
  });
  expect(api.calls.map(asked)).toEqual(['GET /resolve/course?ref=CS-5800']);
  await client.fetchQuery(resolveQuery('CS-5800'));
  expect(api.calls).toHaveLength(1);
  expect(resolveQuery('CS-5800').staleTime).toBe(5 * 60_000);
});

it('waits 8 seconds for the lookup', async () => {
  await expectTimeout(
    () => createQueryClient().fetchQuery(resolveQuery('CS-5800')),
    'read',
  );
});

it('a refused ref is an ApiError, as the client makes it', async () => {
  fakeApi(async () =>
    json(
      {
        detail: 'ref: too long',
        error_type: 'invalid_input',
        status_code: 422,
      },
      422,
    ),
  );
  await expect(
    createQueryClient().fetchQuery(resolveQuery('x'.repeat(201))),
  ).rejects.toBeInstanceOf(ApiError);
});
