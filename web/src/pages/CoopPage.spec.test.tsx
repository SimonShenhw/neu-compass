import { act, fireEvent, render, screen, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { MemoryRouter } from 'react-router-dom';
import { expect, it, vi } from 'vitest';
import { axe } from 'vitest-axe';
import { failureFrom } from '../api/client';
import { submitFailure } from '../api/coop';
import type { CoopPageProps, CoopRecord, SubmitOutcome } from '../api/coop';
import guest from '../fixtures/coop/list-guest.json';
import member0 from '../fixtures/coop/list-member-0.json';
import member1 from '../fixtures/coop/list-member-1.json';
import member2 from '../fixtures/coop/list-member-2.json';
import pending from '../fixtures/coop/upload-pending.json';
import dupPending from '../fixtures/coop/upload-duplicate-pending.json';
import approved from '../fixtures/coop/upload-duplicate-approved.json';
import published from '../fixtures/coop/upload-duplicate-published.json';
import rejected from '../fixtures/coop/upload-duplicate-rejected.json';
import unauthorized from '../fixtures/coop/upload-401-unknown-user.json';
import invalid from '../fixtures/coop/upload-422-duration.json';
import unavailable from '../fixtures/coop/upload-503-no-moderation.json';
import { CoopPage } from './CoopPage';

function page(overrides: Partial<CoopPageProps> = {}) {
  const input: CoopPageProps = {
    viewer: { kind: 'member', contributionCount: 0 },
    list: { status: 'ready', records: member0.body as CoopRecord[] },
    onLogin: vi.fn(),
    onRetryList: vi.fn(),
    onSubmit: vi.fn(
      async () => ({ ok: true, result: pending.body }) as SubmitOutcome,
    ),
    ...overrides,
  };
  return {
    ...render(
      <MemoryRouter>
        <CoopPage {...input} />
      </MemoryRouter>,
    ),
    input,
  };
}
function form() {
  return screen.getByRole('form', { name: '分享你的 Co-op 经验' });
}
function field(label: RegExp) {
  return within(form()).getByLabelText(label);
}
it('native badInput with an empty DOM value is invalid, not an omitted duration', async () => {
  const { input } = page();
  await required();
  const duration = field(/^时长/);
  if (!(duration instanceof HTMLInputElement))
    throw new Error('Expected the native duration input');
  expect(duration).toHaveValue(null);
  // jsdom sanitizes incomplete numeric strings without emulating the browser's
  // editing buffer. Model the badInput flag observed with real keyboard input.
  const validity = vi.spyOn(duration, 'validity', 'get').mockReturnValue({
    badInput: true,
    customError: false,
    patternMismatch: false,
    rangeOverflow: false,
    rangeUnderflow: false,
    stepMismatch: false,
    tooLong: false,
    tooShort: false,
    typeMismatch: false,
    valid: false,
    valueMissing: false,
  });
  try {
    await userEvent.click(screen.getByRole('button', { name: '提交经验' }));
    expect(input.onSubmit).not.toHaveBeenCalled();
    expect(duration).toHaveAccessibleDescription(
      '时长只能是 1–8 的整数，或留空。',
    );
    expect(duration).toHaveAttribute('aria-invalid', 'true');
    expect(field(/^公司/)).toHaveValue('  Example Co.  ');
    expect(screen.getByRole('status', { name: '投稿结果' })).toHaveFocus();
  } finally {
    validity.mockRestore();
  }
});
async function required() {
  const user = userEvent.setup();
  await user.type(field(/^公司/), '  Example Co.  ');
  await user.type(field(/^职位/), '  Data Co-op  ');
  return user;
}
const interviewLock = '这条有面试细节：你分享的经验有 1 条公开后解锁';
const salaryLock = '这条有薪资区间：你分享的经验有 2 条公开后解锁';
it('keyword search is trimmed and case-insensitive', async () => {
  page();
  await userEvent.type(screen.getByRole('searchbox'), '  hEaLtH  ');
  expect(screen.getAllByRole('article')).toHaveLength(1);
  expect(
    screen.getByRole('article', { name: /Sample Health/ }),
  ).toBeInTheDocument();
});
it('injected viewer scope resets filters and removes private details', async () => {
  const { input, rerender } = page({
    viewer: { kind: 'member', contributionCount: 2 },
    list: { status: 'ready', records: member2.body as CoopRecord[] },
  });
  await userEvent.type(screen.getByRole('searchbox'), 'health');
  expect(screen.getAllByRole('article')).toHaveLength(1);
  rerender(
    <MemoryRouter>
      <CoopPage
        {...input}
        viewer={{ kind: 'guest' }}
        list={{ status: 'ready', records: guest.body as CoopRecord[] }}
      />
    </MemoryRouter>,
  );
  expect(screen.getAllByRole('article')).toHaveLength(4);
  expect(screen.getByRole('searchbox')).toHaveValue('');
  expect(screen.queryByText('$40-45/hr')).not.toBeInTheDocument();
});
it('industry and keyword filters intersect and clear restores focus', async () => {
  page();
  const user = userEvent.setup();
  await user.click(screen.getByRole('combobox', { name: /^筛选行业/ }));
  await user.click(screen.getByRole('option', { name: '量化 / 金融科技' }));
  await user.type(screen.getByRole('searchbox'), 'health');
  expect(screen.queryAllByRole('article')).toHaveLength(0);
  await user.click(screen.getByRole('button', { name: '查看全部记录' }));
  expect(screen.getAllByRole('article')).toHaveLength(4);
  expect(screen.getByRole('searchbox')).toHaveValue('');
  expect(screen.getByRole('searchbox')).toHaveFocus();
  expect(screen.getByRole('combobox', { name: /^筛选行业/ })).toHaveTextContent(
    '全部行业',
  );
});
for (const [name, count, fixture] of [
  ['guest', null, guest],
  ['member0', 0, member0],
  ['member1', 1, member1],
  ['member2', 2, member2],
] as const) {
  it(`API fixture visibility and exact lock placement for ${name}`, () => {
    page({
      viewer:
        count === null
          ? { kind: 'guest' }
          : { kind: 'member', contributionCount: count },
      list: { status: 'ready', records: fixture.body as CoopRecord[] },
    });
    expect(screen.getAllByRole('article')).toHaveLength(4);
    for (const record of fixture.body) {
      const card = screen.getByRole('article', {
        name: new RegExp(record.company),
      });
      expect(within(card).queryByText(interviewLock) !== null).toBe(
        record.visibility_level === 1 &&
          !record.interview_summary &&
          !record.technical_questions,
      );
      expect(within(card).queryByText(salaryLock) !== null).toBe(
        record.visibility_level === 2 && !record.salary_range_usd,
      );
      for (const key of [
        'interview_summary',
        'technical_questions',
        'salary_range_usd',
      ] as const)
        if (record[key])
          expect(within(card).getByText(record[key]!)).toBeInTheDocument();
    }
    for (const record of member2.body)
      for (const key of [
        'interview_summary',
        'technical_questions',
        'salary_range_usd',
      ] as const)
        if (
          record[key] &&
          ((count ?? 0) === 0 || (count === 1 && key === 'salary_range_usd'))
        )
          expect(screen.queryByText(record[key]!)).not.toBeInTheDocument();
    expect(
      within(
        screen.getByRole('article', { name: /Demo Robotics/ }),
      ).queryByText(/这条有/),
    ).not.toBeInTheDocument();
  });
}
it('salary-tier records do not invent interview availability', () => {
  page({
    list: {
      status: 'ready',
      records: [
        {
          ...member0.body[0]!,
          visibility_level: 2,
          interview_summary: null,
          technical_questions: null,
        } as CoopRecord,
      ],
    },
  });
  expect(screen.queryByText(interviewLock)).not.toBeInTheDocument();
  expect(screen.getByText(salaryLock)).toBeInTheDocument();
});
it('returned interview fields use collapsed native details', async () => {
  page({ list: { status: 'ready', records: member1.body as CoopRecord[] } });
  const card = screen.getByRole('article', { name: /Sample Health/ });
  const text = member1.body.find(
    (record) => record.coop_id === 'coop-seed-health',
  )!.interview_summary!;
  expect(within(card).getByText(text)).not.toBeVisible();
  await userEvent.click(within(card).getByText('面试经过'));
  expect(within(card).getByText(text)).toBeVisible();
});
it('guest only sees login callbacks, not upload fields', async () => {
  const { input } = page({ viewer: { kind: 'guest' } });
  expect(
    screen.queryByRole('form', { name: '分享你的 Co-op 经验' }),
  ).not.toBeInTheDocument();
  expect(screen.getByText('用 NEU 邮箱登录后才能分享。')).toBeInTheDocument();
  const login = screen.getAllByRole('button', { name: /^登录$/ });
  await userEvent.click(login[0]!);
  await userEvent.click(login[1]!);
  expect(input.onLogin).toHaveBeenCalledTimes(2);
});
it('error is separate from empty and retry invokes the injected callback', async () => {
  const { input } = page({ list: { status: 'error' } });
  expect(screen.getByRole('alert')).toHaveTextContent(
    'Co-op 列表暂时加载不了，请稍后重试。',
  );
  expect(screen.queryByText(/还没有/)).not.toBeInTheDocument();
  await userEvent.click(screen.getByRole('button', { name: '重试' }));
  expect(input.onRetryList).toHaveBeenCalledExactlyOnceWith();
});
it('loading is busy and not empty', () => {
  page({ list: { status: 'loading' } });
  expect(
    screen.getByRole('region', { name: 'Co-op 经历列表' }),
  ).toHaveAttribute('aria-busy', 'true');
  expect(screen.getByText('正在加载')).toBeInTheDocument();
  expect(screen.queryByText(/还没有/)).not.toBeInTheDocument();
});
it('ready empty has the specified invitation', () => {
  page({ list: { status: 'ready', records: [] } });
  expect(
    screen.getByText('还没有可以公开的 Co-op 经验，欢迎分享第一条。'),
  ).toBeInTheDocument();
  expect(screen.queryByRole('alert')).not.toBeInTheDocument();
});
it.each(['公司', '职位'])(
  'whitespace-only %s prevents submission and connects its field error',
  async (label) => {
    const { input } = page();
    await required();
    fireEvent.change(field(new RegExp(`^${label}`)), {
      target: { value: '   ' },
    });
    await userEvent.click(screen.getByRole('button', { name: '提交经验' }));
    expect(input.onSubmit).not.toHaveBeenCalled();
    expect(field(new RegExp(`^${label}`))).toHaveAttribute(
      'aria-invalid',
      'true',
    );
    expect(field(new RegExp(`^${label}`))).toHaveAccessibleDescription(
      '公司和职位是必填项。',
    );
    expect(screen.getByRole('status', { name: '投稿结果' })).toHaveFocus();
  },
);
it.each(['9', '0', '2.5'])(
  'invalid duration %s prevents submission',
  async (value) => {
    const { input } = page();
    await required();
    fireEvent.change(field(/^时长/), { target: { value } });
    await userEvent.click(screen.getByRole('button', { name: '提交经验' }));
    expect(input.onSubmit).not.toHaveBeenCalled();
    expect(field(/^时长/)).toHaveAccessibleDescription(
      '时长只能是 1–8 的整数，或留空。',
    );
  },
);
it('request has exact trimmed keys, nullable blanks and deduplicated courses from all delimiters', async () => {
  const { input } = page();
  const user = await required();
  await user.type(field(/^Co-op 学期/), '  Fall 2026  ');
  await user.selectOptions(field(/^行业$/), 'big_tech');
  await user.type(
    field(/^相关课程/),
    ' CS 6140, DS 5220，CS 6140、CS 5800,, 、',
  );
  await user.type(field(/^面试经过/), '  合成面试  ');
  await user.type(field(/^技术问题/), '   ');
  await user.type(field(/^薪资区间/), '  $30/hr  ');
  await user.click(screen.getByRole('button', { name: '提交经验' }));
  expect(input.onSubmit).toHaveBeenCalledExactlyOnceWith({
    company: 'Example Co.',
    role: 'Data Co-op',
    coop_term: 'Fall 2026',
    industry: 'big_tech',
    duration_months: null,
    related_courses: ['CS 6140', 'DS 5220', 'CS 5800'],
    interview_summary: '合成面试',
    technical_questions: null,
    salary_range_usd: '$30/hr',
  });
});
it('all optional empty fields become null or an empty course array', async () => {
  const { input } = page();
  await required();
  await userEvent.click(screen.getByRole('button', { name: '提交经验' }));
  expect(input.onSubmit).toHaveBeenCalledExactlyOnceWith({
    company: 'Example Co.',
    role: 'Data Co-op',
    coop_term: null,
    industry: null,
    duration_months: null,
    related_courses: [],
    interview_summary: null,
    technical_questions: null,
    salary_range_usd: null,
  });
});
it.each([/^面试经过/, /^技术问题/, /^薪资区间/])(
  'text over 10000 Unicode characters is rejected for %s',
  async (label) => {
    const { input } = page();
    await required();
    fireEvent.change(field(label), { target: { value: '文'.repeat(10001) } });
    await userEvent.click(screen.getByRole('button', { name: '提交经验' }));
    expect(input.onSubmit).not.toHaveBeenCalled();
    expect(field(label)).toHaveAccessibleDescription('最多 10,000 字。');
  },
);
// POST /coop's caps since #81, which the page only answered with 「有一项不符合要求」 once the API refused.
it.each([
  [/^公司/, 200, '最多 200 字。'],
  [/^职位/, 200, '最多 200 字。'],
  [/^Co-op 学期/, 40, '最多 40 字。'],
])(
  'over its cap, %s is refused before sending, saying the cap',
  async (label, cap, message) => {
    const { input } = page();
    await required();
    fireEvent.change(field(label), {
      target: { value: '文'.repeat(cap + 1) },
    });
    await userEvent.click(screen.getByRole('button', { name: '提交经验' }));
    expect(input.onSubmit).not.toHaveBeenCalled();
    expect(field(label)).toHaveAccessibleDescription(message);
    expect(field(label)).toHaveAttribute('aria-invalid', 'true');
  },
);
it('at their caps, counted in characters once trimmed, company, role and term are sent', async () => {
  const { input } = page();
  await required();
  // Astral characters, two UTF-16 code units each, and spaces around: the API counts characters after trimming.
  fireEvent.change(field(/^公司/), {
    target: { value: ` ${'𠀀'.repeat(200)} ` },
  });
  fireEvent.change(field(/^职位/), { target: { value: '职'.repeat(200) } });
  fireEvent.change(field(/^Co-op 学期/), {
    target: { value: `  ${'𠀀'.repeat(40)}  ` },
  });
  await userEvent.click(screen.getByRole('button', { name: '提交经验' }));
  expect(input.onSubmit).toHaveBeenCalledExactlyOnceWith(
    expect.objectContaining({
      company: '𠀀'.repeat(200),
      role: '职'.repeat(200),
      coop_term: '𠀀'.repeat(40),
    }),
  );
});
// At the ends of a field the API strips U+0085 and U+001C (Python's str.strip(); pydantic's strip_whitespace takes
// U+0085 but not U+001C) and keeps U+FEFF; String.prototype.trim() does the opposite. The form strips all three, so
// it counts what the API counts and sends nothing the API would strip.
const NEL = String.fromCharCode(0x85),
  FS = String.fromCharCode(0x1c),
  BOM = String.fromCharCode(0xfeff);
it('a required field of nothing but what the API strips is empty', async () => {
  const { input } = page();
  await required();
  fireEvent.change(field(/^公司/), { target: { value: `${NEL}${FS}` } });
  await userEvent.click(screen.getByRole('button', { name: '提交经验' }));
  expect(input.onSubmit).not.toHaveBeenCalled();
  expect(field(/^公司/)).toHaveAccessibleDescription('公司和职位是必填项。');
});
it('what the API strips from the ends is neither counted nor sent', async () => {
  const { input } = page();
  await required();
  fireEvent.change(field(/^公司/), {
    target: { value: `${'a'.repeat(200)}${NEL}` },
  });
  fireEvent.change(field(/^职位/), {
    target: { value: `${BOM}Data Co-op${BOM}` },
  });
  fireEvent.change(field(/^Co-op 学期/), {
    target: { value: `${FS}${'b'.repeat(40)}${NEL}` },
  });
  fireEvent.change(field(/^相关课程/), {
    target: { value: `${'C'.repeat(32)}${FS}, ${NEL}CS 5800` },
  });
  await userEvent.click(screen.getByRole('button', { name: '提交经验' }));
  expect(input.onSubmit).toHaveBeenCalledExactlyOnceWith(
    expect.objectContaining({
      company: 'a'.repeat(200),
      role: 'Data Co-op',
      coop_term: 'b'.repeat(40),
      related_courses: ['C'.repeat(32), 'CS 5800'],
    }),
  );
});
const codes = (n: number) =>
  Array.from({ length: n }, (_, i) => `CS ${5000 + i}`);
it('more than 20 related courses are refused, saying how many fit; repeats count once', async () => {
  const first = page();
  await required();
  fireEvent.change(field(/^相关课程/), {
    target: { value: codes(21).join(', ') },
  });
  await userEvent.click(screen.getByRole('button', { name: '提交经验' }));
  expect(first.input.onSubmit).not.toHaveBeenCalled();
  expect(field(/^相关课程/)).toHaveAccessibleDescription('最多 20 门课。');
  first.unmount();
  const second = page();
  await required();
  fireEvent.change(field(/^相关课程/), {
    target: { value: [...codes(20), 'CS 5000', 'CS 5019'].join('，') },
  });
  await userEvent.click(screen.getByRole('button', { name: '提交经验' }));
  expect(second.input.onSubmit).toHaveBeenCalledExactlyOnceWith(
    expect.objectContaining({ related_courses: codes(20) }),
  );
});
it('a related course longer than 32 characters is refused, saying the cap; 32 is sent', async () => {
  const first = page();
  await required();
  fireEvent.change(field(/^相关课程/), {
    target: { value: `CS 5800, ${'C'.repeat(33)}` },
  });
  await userEvent.click(screen.getByRole('button', { name: '提交经验' }));
  expect(first.input.onSubmit).not.toHaveBeenCalled();
  expect(field(/^相关课程/)).toHaveAccessibleDescription('每门课最多 32 字。');
  first.unmount();
  const second = page();
  await required();
  fireEvent.change(field(/^相关课程/), {
    target: { value: `CS 5800, ${'𠀀'.repeat(32)} ` },
  });
  await userEvent.click(screen.getByRole('button', { name: '提交经验' }));
  expect(second.input.onSubmit).toHaveBeenCalledExactlyOnceWith(
    expect.objectContaining({ related_courses: ['CS 5800', '𠀀'.repeat(32)] }),
  );
});
it('10000 astral characters match backend character limits instead of UTF16 code units', async () => {
  const { input } = page();
  await required();
  fireEvent.change(field(/^面试经过/), {
    target: { value: '𠀀'.repeat(10000) },
  });
  await userEvent.click(screen.getByRole('button', { name: '提交经验' }));
  expect(input.onSubmit).toHaveBeenCalledTimes(1);
});
it('in-flight submission disables the button and suppresses double submit', async () => {
  let resolve: ((outcome: SubmitOutcome) => void) | undefined;
  const onSubmit = vi.fn(
    () =>
      new Promise<SubmitOutcome>((done) => {
        resolve = done;
      }),
  );
  page({ onSubmit });
  await required();
  await userEvent.dblClick(screen.getByRole('button', { name: '提交经验' }));
  expect(screen.getByRole('button', { name: '提交中' })).toBeDisabled();
  fireEvent.submit(form());
  expect(onSubmit).toHaveBeenCalledTimes(1);
  await act(async () => {
    resolve?.({
      ok: true,
      result: pending.body as Extract<SubmitOutcome, { ok: true }>['result'],
    });
  });
});
for (const [fixture, message] of [
  [pending, '已私有收集，等待人工脱敏审核；尚未公开，也未新增贡献奖励。'],
  [dupPending, '已私有收集，等待人工脱敏审核；尚未公开，也未新增贡献奖励。'],
  [approved, '已审核，等待至少两个不同贡献者的同组经历齐备后公开。'],
  [published, '已审核并公开；贡献奖励以服务端计数为准。'],
  [rejected, '此提交已被审核拒绝；未公开，请联系审核员处理。'],
] as const) {
  it(`success clears every field and focuses exact outcome for ${fixture.case}`, async () => {
    page({
      onSubmit: vi.fn(
        async () => ({ ok: true, result: fixture.body }) as SubmitOutcome,
      ),
    });
    const user = await required();
    await user.type(field(/^Co-op 学期/), 'Fall 2026');
    await user.selectOptions(field(/^行业$/), 'other');
    await user.type(field(/^时长/), '6');
    await user.type(field(/^相关课程/), 'CS 6140');
    await user.type(field(/^面试经过/), '面试');
    await user.type(field(/^技术问题/), '问题');
    await user.type(field(/^薪资区间/), '$30/hr');
    await user.click(screen.getByRole('button', { name: '提交经验' }));
    const result = screen.getByRole('status', { name: '投稿结果' });
    expect(result).toHaveTextContent(message);
    expect(result).toHaveTextContent(fixture.body.coop_id);
    expect(result).toHaveFocus();
    expect(
      result.textContent?.includes('重复提交，保留原记录（内容未替换）。'),
    ).toBe(fixture.body.duplicate);
    for (const control of form().querySelectorAll('input, textarea, select'))
      expect(control).toHaveValue(
        control.getAttribute('type') === 'number' ? null : '',
      );
    expect(
      screen.getByText('已公开贡献：0 条 · 当前等级 0'),
    ).toBeInTheDocument();
    expect(screen.getAllByText(salaryLock)).toHaveLength(2);
  });
}
// A fixture's failed upload as the live page has it: R2b's failureFrom keeps the status, error_type and the refused
// fields, never the detail (R5d).
function failedUpload(fixture: { status: number; body: unknown }) {
  const text = JSON.stringify(fixture.body);
  return submitFailure(
    failureFrom(new Response(text, { status: fixture.status }), text),
  );
}
const unavailableLine = '投稿暂时提交不了，请稍后再试。你填的内容还在。';
const noFields: readonly string[] = [];
for (const [name, outcome, message] of [
  ['401', failedUpload(unauthorized), '登录已经失效，请重新登录后再提交。'],
  ['422', failedUpload(invalid), '有一项不符合要求，请检查后再提交。'],
  ['503', failedUpload(unavailable), unavailableLine],
  [
    'network',
    {
      ok: false,
      status: 503,
      errorType: 'transport_error',
      invalidFields: noFields,
    },
    unavailableLine,
  ],
  [
    '504',
    {
      ok: false,
      status: 504,
      errorType: 'transport_timeout',
      invalidFields: noFields,
    },
    unavailableLine,
  ],
  [
    'proxy page',
    { ok: false, status: 502, errorType: null, invalidFields: noFields },
    unavailableLine,
  ],
  [
    'unreadable 201',
    {
      ok: false,
      status: 502,
      errorType: 'invalid_response',
      invalidFields: noFields,
    },
    unavailableLine,
  ],
  [
    'waiting limit',
    {
      ok: false,
      status: 429,
      errorType: 'rate_limited',
      invalidFields: noFields,
    },
    '你等审核的投稿已经满 10 条，审完一些再来投。你填的内容还在。',
  ],
  [
    "a proxy's own 429",
    {
      ok: false,
      status: 429,
      errorType: null,
      invalidFields: noFields,
    },
    unavailableLine,
  ],
  [
    'other',
    {
      ok: false,
      status: 500,
      errorType: 'server_error',
      invalidFields: noFields,
    },
    '提交没有成功，请稍后再试。',
  ],
] as const satisfies readonly (readonly [string, SubmitOutcome, string])[]) {
  it(`failure ${name} preserves fields and focuses fixed Chinese`, async () => {
    const { input } = page({ onSubmit: vi.fn(async () => outcome) });
    await required();
    await userEvent.click(screen.getByRole('button', { name: '提交经验' }));
    const result = screen.getByRole('status', { name: '投稿结果' });
    expect(result).toHaveTextContent(message);
    expect(result).toHaveFocus();
    expect(field(/^公司/)).toHaveValue('  Example Co.  ');
    if (name === '422')
      expect(field(/^时长/)).toHaveAccessibleDescription(
        '有一项不符合要求，请检查后再提交。',
      );
    if (name === '401') {
      await userEvent.click(
        within(result).getByRole('button', { name: '登录' }),
      );
      expect(input.onLogin).toHaveBeenCalledTimes(1);
    }
  });
}
it.each([
  'company',
  'role',
  'coop_term',
  'industry',
  'duration_months',
  'related_courses',
  'interview_summary',
  'technical_questions',
  'salary_range_usd',
])('a 422 that refused %s marks that field', async (name) => {
  page({
    onSubmit: vi.fn(async () => ({
      ok: false as const,
      status: 422,
      errorType: 'invalid_input',
      invalidFields: [name],
    })),
  });
  await required();
  await userEvent.click(screen.getByRole('button', { name: '提交经验' }));
  const control = form().querySelector(`[name="${name}"]`);
  expect(control).toHaveAttribute('aria-invalid', 'true');
  expect(control).toHaveAccessibleDescription(
    '有一项不符合要求，请检查后再提交。',
  );
  expect(form().querySelectorAll('[aria-invalid="true"]')).toHaveLength(1);
});
it('a 422 that refused two fields marks both', async () => {
  page({
    onSubmit: vi.fn(async () => ({
      ok: false as const,
      status: 422,
      errorType: 'invalid_input',
      invalidFields: ['company', 'salary_range_usd'],
    })),
  });
  await required();
  await userEvent.click(screen.getByRole('button', { name: '提交经验' }));
  expect(
    [...form().querySelectorAll('[aria-invalid="true"]')].map((control) =>
      control.getAttribute('name'),
    ),
  ).toEqual(['company', 'salary_range_usd']);
});
it('unknown 422 field remains generic with no invalid field', async () => {
  page({
    onSubmit: vi.fn(async () => ({
      ok: false as const,
      status: 422,
      errorType: 'invalid_input',
      invalidFields: ['__proto__', 'constructor'],
    })),
  });
  await required();
  await userEvent.click(screen.getByRole('button', { name: '提交经验' }));
  expect(form().querySelector('[aria-invalid="true"]')).toBeNull();
  expect(screen.getByRole('status', { name: '投稿结果' })).toHaveTextContent(
    '有一项不符合要求，请检查后再提交。',
  );
});
it('only a 422 marks fields', async () => {
  page({
    onSubmit: vi.fn(async () => ({
      ok: false as const,
      status: 400,
      errorType: 'bad_request',
      invalidFields: ['company'],
    })),
  });
  await required();
  await userEvent.click(screen.getByRole('button', { name: '提交经验' }));
  expect(form().querySelector('[aria-invalid="true"]')).toBeNull();
});
it('rejected callback does not leak its message or discard inputs', async () => {
  page({
    onSubmit: vi.fn(async () => {
      throw new Error('PRIVATE CALLBACK');
    }),
  });
  await required();
  await userEvent.click(screen.getByRole('button', { name: '提交经验' }));
  expect(screen.getByRole('status', { name: '投稿结果' })).toHaveTextContent(
    '投稿暂时提交不了',
  );
  expect(screen.queryByText(/PRIVATE CALLBACK/)).not.toBeInTheDocument();
  expect(field(/^公司/)).toHaveValue('  Example Co.  ');
});
for (const mode of ['guest', 'member2', 'invalid'] as const)
  it(`axe has no violations for Co-op ${mode}`, async () => {
    const { container } = page(
      mode === 'guest'
        ? { viewer: { kind: 'guest' } }
        : mode === 'member2'
          ? {
              viewer: { kind: 'member', contributionCount: 2 },
              list: { status: 'ready', records: member2.body as CoopRecord[] },
            }
          : {},
    );
    if (mode === 'invalid')
      await userEvent.click(screen.getByRole('button', { name: '提交经验' }));
    expect(
      (
        await axe(container, {
          rules: { 'color-contrast': { enabled: false } },
        })
      ).violations,
    ).toEqual([]);
  });
