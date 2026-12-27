import {
  act,
  fireEvent,
  screen,
  waitFor,
  within,
} from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { expect, it, vi } from 'vitest';
import { axe } from 'vitest-axe';
import { INVALID_DETAIL } from '../features/course-detail/CourseDetail';
import { FALLBACK_NOTICE } from '../layout/AppShell';
import { addToCompare, getCompareList } from '../models/compareList';
import { courseSchedule, section } from '../test/classScheduleData';
import { apiError, asked, held, json } from '../test/fakeApi';
import type { Call } from '../test/fakeApi';
import { SHARE_NOTE, notFound } from './CourseRoute';
import {
  chats,
  courses,
  identity,
  page,
  stateOf,
  where,
  world,
} from './searchRouteTestUtils';

// What the course page itself asked: the search column beside it asks for its landing.
const own = (calls: readonly Call[]) =>
  calls
    .filter(
      (call) =>
        call.path === '/resolve/course' || call.path.startsWith('/course/'),
    )
    .map(asked);
const heading = (name: string) => screen.findByRole('heading', { name });
const detail = () => screen.getByRole('region', { name: '课程详情' });
const LOOKUP_FAILED = /^链接里的课程暂时打不开。/;

it('the address’s code is looked up, and the first course it names is shown from one GET /course/{id}', async () => {
  const api = world();
  page('/course/CS-6140');
  expect(await heading('Machine Learning')).toBeInTheDocument();
  expect(own(api.calls)).toEqual([
    'GET /resolve/course?ref=CS-6140',
    'GET /course/c-cs-6140',
  ]);
  // R3a's requisites panel is inside, from the same answer.
  expect(
    within(detail()).getByRole('region', { name: '课程先修要求' }),
  ).toBeInTheDocument();
  expect(screen.getByRole('link', { name: '回到课程搜索' })).toHaveAttribute(
    'href',
    '/',
  );
});

it('says it is looking the code up, then loading the detail', async () => {
  world();
  page('/course/CS-6140');
  expect(screen.getByText('正在查找 CS 6140…')).toBeInTheDocument();
  expect(await screen.findByText('正在加载课程详情…')).toBeInTheDocument();
  expect(await heading('Machine Learning')).toBeInTheDocument();
});

it('a link inside the site hands the course ID along: no lookup', async () => {
  const api = world();
  page({ pathname: '/course/CS-6140', state: { courseId: 'c-cs-6140' } });
  expect(await heading('Machine Learning')).toBeInTheDocument();
  expect(own(api.calls)).toEqual(['GET /course/c-cs-6140']);
});

it.each([
  ['an ID that is not text', { courseId: 5 }],
  ['an empty ID', { courseId: '' }],
  // No API path can carry these (apiPath), so they are not taken for an ID either (review A32).
  ['the ID "."', { courseId: '.' }],
  ['the ID ".."', { courseId: '..' }],
  ['something else', 'c-cs-6140'],
])(
  'state with %s is not a course ID: the code is looked up',
  async (_name, state) => {
    const api = world();
    page({ pathname: '/course/CS-6140', state });
    expect(await heading('Machine Learning')).toBeInTheDocument();
    expect(own(api.calls)[0]).toBe('GET /resolve/course?ref=CS-6140');
  },
);

// The browser's title, so that the tabs of several courses tell them apart. The heading inside the page stays the search
// page's.
it.each([
  ['its code', 'CS-6140'],
  ['its code spelled another way', 'cs6140'],
  ['a short name', 'ML'],
  ['its internal ID', 'c-cs-6140'],
  ['another code that opens it', 'DS-6140'],
])(
  'the browser calls the page by the course that opened, when the address gives %s',
  async (_name, segment) => {
    world((call) =>
      call.path === '/resolve/course'
        ? json({ ref: segment, matches: [identity(courses[0]!)] })
        : undefined,
    );
    page(`/course/${segment}`);
    expect(document.title).toBe('课程搜索 · NEU-Compass');
    await heading('Machine Learning');
    expect(document.title).toBe('CS 6140 · NEU-Compass');
    expect(screen.getByRole('heading', { level: 1 })).toHaveTextContent(
      '课程搜索',
    );
  },
);

const goBack = () =>
  userEvent.click(screen.getByRole('button', { name: 'back' }));

it('the browser title goes along from course to course, and back to the search page', async () => {
  world();
  page(['/', '/course/CS-7800']);
  await heading('Advanced Algorithms');
  expect(document.title).toBe('CS 7800 · NEU-Compass');
  await userEvent.click(
    screen
      .getAllByRole('button', { name: '查看 CS 5800' })
      .find((button) => button.dataset.part === 'legacy')!,
  );
  await heading('Algorithms');
  expect(document.title).toBe('CS 5800 · NEU-Compass');
  // Read before, so the course is there at once, in the same render as the new address.
  await goBack();
  expect(
    screen.getByRole('heading', { name: 'Advanced Algorithms' }),
  ).toBeInTheDocument();
  expect(document.title).toBe('CS 7800 · NEU-Compass');
  await goBack();
  expect(where()).toBe('/');
  expect(document.title).toBe('课程搜索 · NEU-Compass');
});

it('the browser title stays with a course whose address only gains a slash', async () => {
  world();
  page(['/course/CS-6140/', '/course/CS-6140']);
  await heading('Machine Learning');
  await goBack();
  expect(where()).toBe('/course/CS-6140/');
  expect(document.title).toBe('CS 6140 · NEU-Compass');
});

it('another course under the same address has its own browser title, once it has loaded', async () => {
  // A code can name two courses. The other one opens at this same address, with its ID in the history entry.
  const later = held();
  world((call) =>
    call.path === '/resolve/course'
      ? json({
          ref: 'DS-5220',
          matches: [courses[0]!, courses[2]!].map(identity),
        })
      : call.path === '/course/c-ds-5220'
        ? later.response
        : undefined,
  );
  page('/course/DS-5220');
  await heading('Machine Learning');
  expect(document.title).toBe('CS 6140 · NEU-Compass');
  await userEvent.click(
    within(
      screen.getByRole('group', { name: '同一个课号的其他课程' }),
    ).getByRole('button'),
  );
  expect(where()).toBe('/course/DS-5220');
  expect(stateOf()).toEqual({ courseId: 'c-ds-5220' });
  expect(screen.getByText('正在加载课程详情…')).toBeInTheDocument();
  expect(document.title).toBe('课程搜索 · NEU-Compass');
  later.answer(json(courses[2]));
  await heading('Supervised Machine Learning and Learning Theory');
  expect(document.title).toBe('DS 5220 · NEU-Compass');
  await goBack();
  expect(stateOf()).toBeNull();
  expect(
    screen.getByRole('heading', { name: 'Machine Learning' }),
  ).toBeInTheDocument();
  expect(document.title).toBe('CS 6140 · NEU-Compass');
});

it.each([
  [
    'its code names no course any more',
    '/resolve/course',
    404,
    notFound('CS 6140'),
    '课程搜索 · NEU-Compass',
  ],
  [
    'its detail is gone',
    '/course/c-cs-6140',
    404,
    '找不到这门课的详情，可能已经下线。',
    '课程搜索 · NEU-Compass',
  ],
  // The page keeps showing the course it had, and says so.
  [
    'its detail fails for a moment',
    '/course/c-cs-6140',
    503,
    FALLBACK_NOTICE,
    'CS 6140 · NEU-Compass',
  ],
])(
  'the browser title names a course only while the page shows it: after 刷新页面内容, %s',
  async (_name, path, status, text, title) => {
    let failing = false;
    world((call) =>
      call.path === path && failing
        ? apiError(status, 'failed', 'failed')
        : undefined,
    );
    const refresh = () =>
      userEvent.click(screen.getByRole('button', { name: '刷新页面内容' }));
    page('/course/CS-6140');
    await heading('Machine Learning');
    failing = true;
    await refresh();
    expect(await screen.findByText(text)).toBeInTheDocument();
    expect(document.title).toBe(title);
    failing = false;
    await refresh();
    await waitFor(() =>
      expect(screen.queryByText(text)).not.toBeInTheDocument(),
    );
    await heading('Machine Learning');
    expect(document.title).toBe('CS 6140 · NEU-Compass');
  },
);

// A plan page lists every course with a class this term, some of them missing from this site's catalog.
it.each([
  ['INFO 7375', 'New Course', 'New Course'],
  ['INFO 7375', null, '专题课，各班题目不同'],
  ['DS 5230A', 'New Course', 'New Course'],
])(
  '%s, a course only the class schedule has (named %j), shows its classes, not a dead link',
  async (code, name, title) => {
    const ref = code.replace(' ', '-');
    const api = world((call) =>
      call.path === '/resolve/course'
        ? json({
            ref,
            matches: [],
            scheduled: {
              code,
              name,
              class_schedule: courseSchedule({
                sections: [section({ title: 'Agents' })],
              }),
            },
          })
        : undefined,
    );
    const { container } = page(`/course/${ref}`);
    expect(await heading(title)).toBeInTheDocument();
    expect(detail()).toHaveTextContent(
      new RegExp(
        `^${code}.*本站还没有这门课的介绍和先修要求，下面只有学校课表上的信息。2027 春季课表波士顿周一、周四 11:45–13:25 · 面授 · Agents`,
      ),
    );
    // Looked up by its code: a name like this one finds nothing there.
    expect(screen.getByRole('link', { name: /SearchNEU/ })).toHaveAttribute(
      'href',
      `https://searchneu.com/catalog/2027301/${code.replace(' ', '%20')}`,
    );
    expect(document.title).toBe(`${code} · NEU-Compass`);
    expect(screen.queryByText(notFound(code))).toBeNull();
    expect(own(api.calls)).toEqual([`GET /resolve/course?ref=${ref}`]);
    expect(
      (
        await axe(container, {
          rules: { 'color-contrast': { enabled: false } },
        })
      ).violations,
    ).toEqual([]);
  },
);

it('a page opened from a course keeps its own browser title', async () => {
  world();
  page(['/compare', '/course/CS-6140']);
  await heading('Machine Learning');
  await goBack();
  expect(where()).toBe('/compare');
  expect(document.title).toBe('课程对比 · NEU-Compass');
});

it.each([
  ['an address that names no course', '/course/CS-9999', notFound('CS 9999')],
  [
    'a course whose detail is gone',
    '/course/CS-5800',
    '找不到这门课的详情，可能已经下线。',
  ],
])(
  '%s has the search page’s browser title, not the last course’s',
  async (_name, address, text) => {
    world((call) =>
      call.path === '/course/c-cs-5800'
        ? apiError(404, 'not_found', 'Course not found')
        : undefined,
    );
    page([address, '/course/CS-6140']);
    await heading('Machine Learning');
    expect(document.title).toBe('CS 6140 · NEU-Compass');
    await goBack();
    expect(await screen.findByText(text)).toBeInTheDocument();
    expect(document.title).toBe('课程搜索 · NEU-Compass');
  },
);

it.each([
  ['missing', undefined],
  ['empty', ''],
  ['not text', 5],
])(
  'a detail whose code is %s leaves the browser title alone',
  async (_name, code) => {
    world((call) =>
      call.path === '/course/c-cs-6140'
        ? json({ ...courses[0], primary_code: code })
        : undefined,
    );
    page('/course/CS-6140');
    expect(await screen.findByText(INVALID_DETAIL)).toBeInTheDocument();
    expect(document.title).toBe('课程搜索 · NEU-Compass');
  },
);

it('加入对比 adds the course to the comparison', async () => {
  world();
  page('/course/CS-6140');
  await heading('Machine Learning');
  await userEvent.click(screen.getByRole('button', { name: '加入对比' }));
  expect(getCompareList()).toEqual(['c-cs-6140']);
  expect(screen.getByText('已在对比中（1/4）')).toBeInTheDocument();
  expect(screen.getByRole('button', { name: '加入对比' })).toBeDisabled();
});

it('the share box gives the page’s address on the site, spelled from the course’s code', async () => {
  world();
  // However the address spelled it, the link shared is the course's own.
  page('/course/cs6140');
  await heading('Machine Learning');
  await userEvent.click(screen.getByText('分享这门课'));
  const box = screen.getByRole('textbox', { name: '这门课的链接' });
  expect(box).toHaveValue('http://127.0.0.1:5173/course/CS-6140');
  expect(box).toHaveAttribute('readonly');
  expect(screen.getByText(SHARE_NOTE)).toBeVisible();
  // Focus selects the whole link, ready to copy (review B32).
  const field = box as HTMLInputElement;
  const selected = () => [field.selectionStart, field.selectionEnd];
  act(() => field.focus());
  expect(selected()).toEqual([0, field.value.length]);
  // A press on what is selected drops the selection as it ends, after the click event: in Safari the first one too, on
  // what focus has only just selected (bugs.webkit.org 22691).
  fireEvent.click(field);
  field.setSelectionRange(0, 0);
  await waitFor(() => expect(selected()).toEqual([0, field.value.length]));
  // With the focus gone elsewhere since, it stays there: select() would take it back.
  fireEvent.click(field);
  act(() => field.blur());
  field.setSelectionRange(0, 0);
  await act(() => new Promise((done) => setTimeout(done)));
  expect(selected()).toEqual([0, 0]);
});

it.each([
  ['names no course', () => json({ ref: 'CS-9999', matches: [] })],
  [
    'is refused as too long',
    () => apiError(422, 'invalid_input', 'ref: too long'),
  ],
  ['is not found', () => apiError(404, 'not_found', 'Not found')],
])(
  'an address that %s says so, with nothing to try again',
  async (_name, answer) => {
    const api = world((call) =>
      call.path === '/resolve/course' ? answer() : undefined,
    );
    page('/course/CS-9999');
    expect(await screen.findByText(notFound('CS 9999'))).toBeInTheDocument();
    expect(
      within(screen.getByRole('main')).queryByRole('button', {
        name: '重新加载',
      }),
    ).not.toBeInTheDocument();
    expect(own(api.calls)).toEqual(['GET /resolve/course?ref=CS-9999']);
  },
);

it('a lookup that fails for a moment says so and can be tried again', async () => {
  let down = true;
  const api = world((call) =>
    call.path === '/resolve/course' && down
      ? apiError(503, 'service_unavailable', 'down')
      : undefined,
  );
  page('/course/CS-6140');
  expect(await screen.findByText(LOOKUP_FAILED)).toHaveTextContent(
    '链接里的课程暂时打不开。服务暂不可用，请稍后手动重试。',
  );
  down = false;
  await userEvent.click(screen.getByRole('button', { name: '重新加载' }));
  expect(await heading('Machine Learning')).toBeInTheDocument();
  expect(api.count('GET', '/resolve/course')).toBe(2);
});

// The failure and its button give way to the loading line, so focus used to fall to the body (section 38's known
// item); now it goes to the course's panel, which stays, without scrolling (R6), and is named for the course (review
// A34). Opened from an answer, a landing pick or the comparison, the page has the course's ID and asks no lookup
// (review B34).
it.each([
  ['the code’s lookup', '/resolve/course', LOOKUP_FAILED, null],
  ['the detail', '/course/c-cs-6140', /^无法加载课程详情。/, null],
  [
    'the detail of a course opened with its ID',
    '/course/c-cs-6140',
    /^无法加载课程详情。/,
    { courseId: 'c-cs-6140' },
  ],
])(
  '重新加载 after %s failed for a moment hands focus to the course’s panel, still there once the course is shown',
  async (_name, path, failed, state) => {
    const user = userEvent.setup();
    let down = true;
    const api = world((call) =>
      call.path === path && down
        ? apiError(503, 'service_unavailable', 'down')
        : undefined,
    );
    page({ pathname: '/course/CS-6140', state });
    expect(await screen.findByText(failed)).toBeInTheDocument();
    expect(api.count('GET', '/resolve/course')).toBe(state === null ? 1 : 0);
    down = false;
    const focus = vi.spyOn(HTMLElement.prototype, 'focus');
    await user.click(screen.getByRole('button', { name: '重新加载' }));
    const panel = screen.getByRole('link', {
      name: '回到课程搜索',
    }).parentElement!;
    expect(panel).toBe(screen.getByRole('group', { name: 'CS 6140' }));
    expect(panel).toHaveFocus();
    expect(focus.mock.calls[focus.mock.contexts.indexOf(panel)]).toEqual([
      { preventScroll: true },
    ]);
    expect(await heading('Machine Learning')).toBeInTheDocument();
    expect(panel).toHaveFocus();
  },
);

it('the other courses’ codes and names from the API are said on one line (review A32)', async () => {
  world((call) =>
    call.path === '/resolve/course'
      ? json({
          ref: 'CS-6140',
          matches: [
            identity(courses[0]!),
            {
              course_id: 'c-x',
              primary_code: 'CS\n6141',
              primary_name: 'Two\nlines',
            },
          ],
        })
      : undefined,
  );
  page('/course/CS-6140');
  await heading('Machine Learning');
  const others = screen.getByRole('group', { name: '同一个课号的其他课程' });
  expect(within(others).getByRole('button').textContent).toBe(
    'CS 6141 · Two lines',
  );
});

// TanStack keeps a query that once had data in its error state while it tries again: a lookup or a detail asked again
// after a definite failure (a refresh, say) is loading until its answer comes, not failed.
it('a lookup asked again after a definite failure says it is looking until the answer comes', async () => {
  let lookup: 'ok' | 'gone' | 'held' = 'ok';
  const later = held();
  world((call) =>
    call.path !== '/resolve/course' || lookup === 'ok'
      ? undefined
      : lookup === 'gone'
        ? apiError(404, 'not_found', 'Not found')
        : later.response,
  );
  const { client } = page('/course/CS-6140');
  expect(await heading('Machine Learning')).toBeInTheDocument();
  lookup = 'gone';
  await act(() => client.invalidateQueries({ queryKey: ['resolve'] }));
  expect(await screen.findByText(notFound('CS 6140'))).toBeInTheDocument();
  lookup = 'held';
  act(() => {
    void client.invalidateQueries({ queryKey: ['resolve'] });
  });
  expect(await screen.findByText('正在查找 CS 6140…')).toBeInTheDocument();
  expect(screen.queryByText(notFound('CS 6140'))).toBeNull();
  later.answer(json({ ref: 'CS-6140', matches: [identity(courses[0]!)] }));
  expect(await heading('Machine Learning')).toBeInTheDocument();
});

it('a detail asked again after a definite failure says it is loading until the answer comes', async () => {
  let detail: 'ok' | 'gone' | 'held' = 'ok';
  const later = held();
  world((call) =>
    call.path !== '/course/c-cs-6140' || detail === 'ok'
      ? undefined
      : detail === 'gone'
        ? apiError(404, 'not_found', 'Course not found')
        : later.response,
  );
  const { client } = page({
    pathname: '/course/CS-6140',
    state: { courseId: 'c-cs-6140' },
  });
  expect(await heading('Machine Learning')).toBeInTheDocument();
  detail = 'gone';
  await act(() => client.invalidateQueries({ queryKey: ['course'] }));
  expect(
    await screen.findByText('找不到这门课的详情，可能已经下线。'),
  ).toBeInTheDocument();
  detail = 'held';
  act(() => {
    void client.invalidateQueries({ queryKey: ['course'] });
  });
  expect(await screen.findByText('正在加载课程详情…')).toBeInTheDocument();
  expect(screen.queryByText('找不到这门课的详情，可能已经下线。')).toBeNull();
  later.answer(json(courses[0]));
  expect(await heading('Machine Learning')).toBeInTheDocument();
});

it('a code that names several courses opens the first and offers three of the others, each by its ID', async () => {
  const [first, ...rest] = courses;
  const api = world((call) =>
    call.path === '/resolve/course'
      ? json({ ref: 'CS-6140', matches: [first!, ...rest].map(identity) })
      : undefined,
  );
  page('/course/CS-6140');
  await heading('Machine Learning');
  const others = screen.getByRole('group', {
    name: '同一个课号的其他课程',
  });
  expect(others).toHaveTextContent(
    '「CS 6140」对应多门课程，已打开 CS 6140；其他：',
  );
  expect(
    within(others)
      .getAllByRole('button')
      .map((button) => button.textContent),
  ).toEqual([
    'CS 5800 · Algorithms',
    'DS 5220 · Supervised Machine Learning and Learning Theory',
    'CS 7800 · Advanced Algorithms',
  ]);
  await userEvent.click(
    within(others).getByRole('button', {
      name: 'CS 7800 · Advanced Algorithms',
    }),
  );
  expect(where()).toBe('/course/CS-7800');
  expect(stateOf()).toEqual({ courseId: 'c-cs-7800' });
  expect(await heading('Advanced Algorithms')).toBeInTheDocument();
  expect(
    screen.queryByRole('group', { name: '同一个课号的其他课程' }),
  ).not.toBeInTheDocument();
  expect(own(api.calls)).toEqual([
    'GET /resolve/course?ref=CS-6140',
    'GET /course/c-cs-6140',
    'GET /course/c-cs-7800',
  ]);
});

it.each([
  [
    404,
    () => apiError(404, 'not_found', 'Course not found'),
    '找不到这门课的详情，可能已经下线。',
    false,
  ],
  [
    503,
    () => apiError(503, 'service_busy', 'busy'),
    '无法加载课程详情。服务正忙，请稍后手动重试。',
    true,
  ],
])('a detail that answers %s says so', async (_status, answer, text, retry) => {
  let failing = true;
  const api = world((call) =>
    call.path === '/course/c-cs-6140' && failing ? answer() : undefined,
  );
  page('/course/CS-6140');
  expect(await screen.findByText(text)).toBeInTheDocument();
  const button = within(screen.getByRole('main')).queryByRole('button', {
    name: '重新加载',
  });
  expect(button !== null).toBe(retry);
  if (button) {
    failing = false;
    await userEvent.click(button);
    expect(await heading('Machine Learning')).toBeInTheDocument();
    expect(api.count('GET', '/course/c-cs-6140')).toBe(2);
    // The code was looked up once.
    expect(api.count('GET', '/resolve/course')).toBe(1);
  }
});

it('a course the requisites name opens its page by its code', async () => {
  const api = world();
  page('/course/CS-7800');
  await heading('Advanced Algorithms');
  const view = screen
    .getAllByRole('button', { name: '查看 CS 5800' })
    .find((button) => button.dataset.part === 'legacy')!;
  await userEvent.click(view);
  expect(where()).toBe('/course/CS-5800');
  expect(stateOf()).toBeNull();
  expect(await heading('Algorithms')).toBeInTheDocument();
  expect(own(api.calls)).toEqual([
    'GET /resolve/course?ref=CS-7800',
    'GET /course/c-cs-7800',
    'GET /resolve/course?ref=CS-5800',
    'GET /course/c-cs-5800',
  ]);
});

it('another course opens as a page of its own: what was opened on the last one is closed (review B32)', async () => {
  world();
  page('/course/CS-7800');
  await heading('Advanced Algorithms');
  const toAlgorithms = () =>
    userEvent.click(
      screen
        .getAllByRole('button', { name: '查看 CS 5800' })
        .find((button) => button.dataset.part === 'legacy')!,
    );
  // Both courses are read once first, so the second time no loading sentence comes in between to close it anyway.
  await toAlgorithms();
  await heading('Algorithms');
  await userEvent.click(screen.getByRole('button', { name: 'back' }));
  await heading('Advanced Algorithms');
  await userEvent.click(screen.getByText('分享这门课'));
  const shared = () => screen.getByText('分享这门课').closest('details')!;
  expect(shared()).toHaveAttribute('open');
  await toAlgorithms();
  expect(
    screen.getByRole('heading', { name: 'Algorithms' }),
  ).toBeInTheDocument();
  expect(shared()).not.toHaveAttribute('open');
});

it('what the address names is said back on one line, without backticks, at most 64 characters; it is looked up as it is', async () => {
  const segment = '`CS`　　' + 'X'.repeat(100);
  const api = world((call) =>
    call.path === '/resolve/course'
      ? json({ ref: segment, matches: [] })
      : undefined,
  );
  page(`/course/${encodeURIComponent(segment)}`);
  const label = 'CS ' + 'X'.repeat(61);
  expect(screen.getByText(`正在查找 ${label}…`)).toBeInTheDocument();
  expect(await screen.findByText(notFound(label))).toBeInTheDocument();
  const lookup = api.calls.find((call) => call.path === '/resolve/course')!;
  expect(new URLSearchParams(lookup.search).get('ref')).toBe(segment);
});

it('from the comparison, 查看 opens that course by its ID', async () => {
  const api = world();
  act(() => {
    addToCompare('c-cs-5800');
  });
  page('/compare');
  await userEvent.click(
    await screen.findByRole('link', { name: '查看 CS 5800' }),
  );
  expect(where()).toBe('/course/CS-5800');
  expect(stateOf()).toEqual({ courseId: 'c-cs-5800' });
  expect(await heading('Algorithms')).toBeInTheDocument();
  expect(api.count('GET', '/resolve/course')).toBe(0);
});

it('the conversation stays beside a course and after it', async () => {
  const api = world();
  page('/');
  await userEvent.type(
    screen.getByRole('textbox', { name: '课程问题' }),
    'CS 6140 讲什么？{Enter}',
  );
  await screen.findByRole('group', { name: '接着问' });
  await userEvent.click(screen.getByRole('button', { name: '查看 CS 6140' }));
  expect(await heading('Machine Learning')).toBeInTheDocument();
  expect(
    screen.getByRole('region', { name: '第 1 轮问答' }),
  ).toBeInTheDocument();
  await userEvent.click(screen.getByRole('link', { name: '回到课程搜索' }));
  expect(where()).toBe('/');
  expect(
    screen.getByRole('region', { name: '第 1 轮问答' }),
  ).toBeInTheDocument();
  expect(chats(api.calls)).toHaveLength(1);
  // The landing's Co-op rows are not asked again for a page that shows the conversation.
  expect(api.count('GET', '/coop')).toBe(1);
});

// Only a question just asked brings the conversation into view (R6): a course opened from it comes with state of its
// own (the course ID), and opens with the course first, not scrolled down to the conversation beside it.
it('a course opened from the conversation brings no question into view', async () => {
  world();
  page('/');
  await userEvent.type(
    screen.getByRole('textbox', { name: '课程问题' }),
    'CS 6140 讲什么？{Enter}',
  );
  await screen.findByRole('group', { name: '接着问' });
  const into = vi.spyOn(Element.prototype, 'scrollIntoView');
  await userEvent.click(screen.getByRole('button', { name: '查看 CS 6140' }));
  expect(await heading('Machine Learning')).toBeInTheDocument();
  expect(stateOf()).toEqual({ courseId: 'c-cs-6140' });
  expect(
    screen.getByRole('region', { name: '第 1 轮问答' }),
  ).toBeInTheDocument();
  expect(into).not.toHaveBeenCalled();
});

it('a question asked on a course page goes to the search page, where the conversation is', async () => {
  const api = world();
  page('/course/CS-6140');
  await heading('Machine Learning');
  await userEvent.type(
    screen.getByRole('textbox', { name: '课程问题' }),
    'CS 6140 讲什么？{Enter}',
  );
  await waitFor(() => expect(where()).toBe('/'));
  expect(
    await screen.findByRole('group', { name: '接着问' }),
  ).toBeInTheDocument();
  expect(chats(api.calls)).toHaveLength(1);
  expect(screen.queryByRole('region', { name: '课程详情' })).toBeNull();
});

// The search page used to open at its top, with the question at the end of the conversation (R6, the user's choice
// of 10-29). The shell's scroll to the top runs first, in a layout effect, and the question's after it.
it('a question asked on a course page opens the search page with that question in view, after the shell’s scroll to the top', async () => {
  world();
  page('/course/CS-6140');
  await heading('Machine Learning');
  const order: string[] = [];
  vi.spyOn(window, 'scrollTo').mockImplementation(() => {
    order.push('top');
  });
  const into = vi
    .spyOn(Element.prototype, 'scrollIntoView')
    .mockImplementation(function (this: Element) {
      order.push(`into ${this.textContent}`);
    });
  await userEvent.type(
    screen.getByRole('textbox', { name: '课程问题' }),
    'CS 6140 讲什么？{Enter}',
  );
  await waitFor(() => expect(where()).toBe('/'));
  await waitFor(() => expect(order.at(-1)).toBe('into CS 6140 讲什么？'));
  // Read once: the entry keeps no state that would bring the question into view again (reviews A34, B34).
  expect(stateOf()).toBeNull();
  expect(order.lastIndexOf('top')).toBeGreaterThan(-1);
  expect(order.lastIndexOf('top')).toBeLessThan(
    order.lastIndexOf('into CS 6140 讲什么？'),
  );
  expect(into.mock.calls.at(-1)).toEqual([{ block: 'start' }]);
  expect(screen.getByRole('main')).toHaveFocus();
});

// Back or Forward to that entry used to bring the newest question into view again, as the state stayed in it
// (reviews A34, B34); it shows the conversation again, as coming back to the page does.
it('Back to the search page a course-page question opened does not bring the newest question into view again', async () => {
  world();
  page('/course/CS-6140');
  await heading('Machine Learning');
  await userEvent.type(
    screen.getByRole('textbox', { name: '课程问题' }),
    'CS 6140 讲什么？{Enter}',
  );
  await waitFor(() => expect(where()).toBe('/'));
  await screen.findByRole('group', { name: '接着问' });
  await userEvent.click(
    screen.getAllByRole('button', { name: '查看 CS 6140' })[0]!,
  );
  await heading('Machine Learning');
  const into = vi.spyOn(Element.prototype, 'scrollIntoView');
  await userEvent.click(screen.getByRole('button', { name: 'back' }));
  await waitFor(() => expect(where()).toBe('/'));
  await screen.findByRole('region', { name: '第 1 轮问答' });
  expect(into).not.toHaveBeenCalled();
});

// The mark is read once by replacing the entry it came with: an entry added instead held Back on the search page, as
// each Back to the marked one added another (recheck 1 of round 34).
it('after a question asked on a course page, one Back goes to that course page, and Forward scrolls nowhere', async () => {
  world();
  page('/course/CS-6140');
  await heading('Machine Learning');
  await userEvent.type(
    screen.getByRole('textbox', { name: '课程问题' }),
    'CS 6140 讲什么？{Enter}',
  );
  await waitFor(() => expect(where()).toBe('/'));
  await screen.findByRole('group', { name: '接着问' });
  expect(stateOf()).toBeNull();
  const into = vi.spyOn(Element.prototype, 'scrollIntoView');
  await userEvent.click(screen.getByRole('button', { name: 'back' }));
  await waitFor(() => expect(where()).toBe('/course/CS-6140'));
  await heading('Machine Learning');
  await userEvent.click(screen.getByRole('button', { name: 'forward' }));
  await waitFor(() => expect(where()).toBe('/'));
  await screen.findByRole('region', { name: '第 1 轮问答' });
  expect(into).not.toHaveBeenCalled();
});

// On a laptop's width the course showed under the whole conversation, or under the landing (R6, the user's choice of
// 10-29): it is first in the page now, and only two columns put the conversation back on the left.
it('a course page has the course before the conversation in the page', async () => {
  world();
  page('/course/CS-6140');
  await heading('Machine Learning');
  const course = screen.getByRole('region', { name: '课程详情' });
  const conversation = screen.getByRole('region', { name: '课程问答' });
  expect(
    course.compareDocumentPosition(conversation) &
      Node.DOCUMENT_POSITION_FOLLOWING,
  ).toBeTruthy();
});

it('has no DOM axe violations with a course open, the others offered and the search column beside it', async () => {
  world((call) =>
    call.path === '/resolve/course'
      ? json({ ref: 'CS-6140', matches: courses.slice(0, 3).map(identity) })
      : undefined,
  );
  const { container } = page('/course/CS-6140');
  await heading('Machine Learning');
  await screen.findByRole('button', { name: 'CS · 4 份方案' });
  const result = await axe(container, {
    rules: { 'color-contrast': { enabled: false } },
  });
  expect(result.violations).toEqual([]);
  expect(screen.getAllByRole('heading', { level: 1 })).toHaveLength(1);
});
