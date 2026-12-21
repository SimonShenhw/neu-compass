import { act, renderHook, waitFor } from '@testing-library/react';
import type { QueryClient } from '@tanstack/react-query';
import type { ReactNode } from 'react';
import { expect, it } from 'vitest';
import { privacyQuery } from '../api/privacy';
import { curriculumQuery, programListQuery } from '../api/programs';
import { configQuery, createQueryClient } from '../api/queries';
import ds from '../fixtures/landing/curriculum-ds-ms.json';
import programs from '../fixtures/landing/programs.json';
import answers from '../fixtures/n4/answers.json';
import confirmations from '../fixtures/n4/confirmations.json';
import privacy from '../fixtures/privacy/privacy-90-days-feedback-contact.json';
import curriculum from '../fixtures/programs/curriculum-cs-ms.json';
import alias from '../fixtures/search/alias-cs-6140.json';
import { fakeApi, held, json } from '../test/fakeApi';
import type { Call } from '../test/fakeApi';
import { WithApi, seededQueryClient } from '../test/withApi';
import { SearchProvider, useSearch } from './SearchContext';

const CS = 'cs-ms';
// A program with no plans (R3d's landing fixture).
const DS = 'ds-ms';
const ALIGN = 'cs-ms-boston-2026-2027-align';
const STANDARD = 'cs-ms-boston-2026-2027-standard';
const revisions = curriculum.proposed_plan_revisions;
const programBody = (planRevisions: Record<string, string> = revisions) => ({
  ...curriculum.body,
  plan_revisions: planRevisions,
});
const stream = (lines: readonly unknown[]) =>
  new Response(lines.map((line) => JSON.stringify(line)).join('\n') + '\n');
const refusal = (reason: string) =>
  json(
    {
      detail: '固定的中文说明',
      error_type: 'conflict',
      status_code: 409,
      reason,
    },
    409,
  );

// The provider under a query client of the test's own; `owner` is read on every render, so a rerender changes it.
function setup({
  feedback = true,
  // true: /auth/me has not said yet who is looking.
  unknown = false,
  answer = () => stream(alias.lines),
  program = () => json(programBody()),
}: {
  feedback?: boolean;
  unknown?: boolean;
  answer?: (call: Call) => Response | Promise<Response>;
  program?: (call: Call) => Response;
} = {}) {
  const api = fakeApi(async (call) =>
    call.path === '/chat'
      ? answer(call)
      : call.path === `/programs/${CS}`
        ? program(call)
        : call.path === `/programs/${DS}`
          ? json(ds.body)
          : json({}, 404),
  );
  const client: QueryClient = seededQueryClient({
    config: { answer_feedback_enabled: feedback, login_available: true },
  });
  // What the page around it has read: the program list (the selectors) and the privacy words (the opt-in's notice). A
  // question carries only what is on screen.
  client.setQueryData(programListQuery.queryKey, programs.body);
  client.setQueryData(privacyQuery.queryKey, privacy.body);
  const props: { owner: string | undefined } = {
    owner: unknown ? undefined : 'guest',
  };
  const hook = renderHook(() => useSearch(), {
    wrapper: ({ children }: { children: ReactNode }) => (
      <WithApi client={client}>
        <SearchProvider owner={props.owner}>{children}</SearchProvider>
      </WithApi>
    ),
  });
  const chats = () =>
    api.calls.filter((call) => call.path === '/chat').map((call) => call.body);
  return { api, client, props, hook, chats };
}
async function choose(hook: ReturnType<typeof setup>['hook'], planId: string) {
  act(() => hook.result.current.chooseProgram(CS));
  await waitFor(() => expect(hook.result.current.plans).toHaveLength(3));
  act(() => hook.result.current.choosePlan(planId));
  expect(hook.result.current.plan?.plan.plan_id).toBe(planId);
}
async function asked(hook: ReturnType<typeof setup>['hook'], question: string) {
  act(() => hook.result.current.ask(question));
  await waitFor(() => expect(hook.result.current.busy).toBe(false));
}

// The window itself (6 turns, 4000 characters each, 10 courses) is R3c's, kept by models/searchCore.test.tsx.
it('a question carries what Streamlit sends: the history so far, the last answer’s courses, the program and the exact plan', async () => {
  const { hook, chats } = setup();
  await asked(hook, 'CS 6140 讲什么？');
  expect(chats()).toEqual([
    {
      query: 'CS 6140 讲什么？',
      k: 10,
      allow_feedback_capture: false,
      history: [],
      context_course_ids: [],
    },
  ]);
  await choose(hook, ALIGN);
  act(() => hook.result.current.setAllowSave(true));
  await asked(hook, '  作业量大吗？  ');
  const answer = alias.lines
    .filter((line) => line.type === 'token')
    .map((line) => line.text)
    .join('');
  expect(chats()[1]).toEqual({
    query: '作业量大吗？',
    k: 10,
    allow_feedback_capture: true,
    history: [
      { role: 'user', content: 'CS 6140 讲什么？' },
      { role: 'assistant', content: answer },
    ],
    context_course_ids: ['c-cs-6140'],
    program_id: CS,
    plan: {
      program_id: CS,
      plan_id: ALIGN,
      campus: 'boston',
      catalog_year: '2026-2027',
      pathway: 'align',
      concentration: null,
      plan_content_sha256: revisions[ALIGN],
    },
  });
  // The opt-in stays ticked: the answers after it are saved until it is unticked (the API's notice).
  expect(hook.result.current.allowSave).toBe(true);
});

it('saves nothing while answer feedback is off, even if the opt-in were ticked', async () => {
  const { hook, chats } = setup({ feedback: false });
  act(() => hook.result.current.setAllowSave(true));
  await waitFor(() => expect(hook.result.current.allowSave).toBe(false));
  await asked(hook, 'CS 5800');
  expect(chats()[0]).toMatchObject({ allow_feedback_capture: false });
  expect(hook.result.current.feedback).toBe(false);
});

it('the opt-in goes while answer feedback is off, and stays unticked when it is back on', async () => {
  const { client, hook } = setup();
  act(() => hook.result.current.setAllowSave(true));
  expect(hook.result.current.allowSave).toBe(true);
  // The query cache tells its observers a moment later.
  const feedback = async (on: boolean) => {
    act(() =>
      client.setQueryData(configQuery.queryKey, {
        answer_feedback_enabled: on,
        login_available: true,
      }),
    );
    await waitFor(() => expect(hook.result.current.feedback).toBe(on));
  };
  await feedback(false);
  expect(hook.result.current.allowSave).toBe(false);
  await feedback(true);
  expect(hook.result.current.allowSave).toBe(false);
});

it('the opt-in goes as well when /privacy no longer says what saving means, so nothing is saved unseen', async () => {
  const { client, hook, chats } = setup();
  act(() => hook.result.current.setAllowSave(true));
  expect(hook.result.current.allowSave).toBe(true);
  act(() =>
    client.setQueryData(privacyQuery.queryKey, {
      ...privacy.body,
      capture_notice: null,
    }),
  );
  await waitFor(() => expect(hook.result.current.allowSave).toBe(false));
  await asked(hook, 'CS 5800');
  expect(chats()[0]).toMatchObject({ allow_feedback_capture: false });
});

it('while the program list cannot be read, a question goes without the program and plan, which stay for when it is back', async () => {
  const { client, hook, chats } = setup();
  await choose(hook, ALIGN);
  // The query cache tells its observers a moment later.
  const list = async (value: unknown) => {
    act(() => client.setQueryData(programListQuery.queryKey, value));
    await act(() => new Promise((resolve) => setTimeout(resolve, 20)));
  };
  await list([{ program_id: CS }]);
  await asked(hook, 'CS 5800');
  expect(chats()[0]).not.toHaveProperty('program_id');
  expect(chats()[0]).not.toHaveProperty('plan');
  expect(hook.result.current.programId).toBe(CS);
  expect(hook.result.current.plan?.plan.plan_id).toBe(ALIGN);
  await list(programs.body);
  await asked(hook, 'CS 6140');
  expect(chats()[1]).toMatchObject({
    program_id: CS,
    plan: { plan_id: ALIGN },
  });
});

it('a list that reads but no longer names the program sends neither it nor its plan', async () => {
  const { client, hook, chats } = setup();
  await choose(hook, ALIGN);
  act(() =>
    client.setQueryData(
      programListQuery.queryKey,
      programs.body.filter((row) => row.program_id !== CS),
    ),
  );
  await act(() => new Promise((resolve) => setTimeout(resolve, 20)));
  await asked(hook, 'CS 5800');
  expect(chats()[0]).not.toHaveProperty('program_id');
  expect(chats()[0]).not.toHaveProperty('plan');
});

it('a /config read once that now fails outright says nothing of answer feedback either (review B32)', async () => {
  const { client, hook } = setup();
  expect(hook.result.current.feedback).toBe(true);
  // The fake API answers /config with a 404: what was read before goes with it, as shownData has it.
  await act(() =>
    client.fetchQuery({ ...configQuery, staleTime: 0 }).catch(() => undefined),
  );
  await waitFor(() => expect(hook.result.current.feedback).toBeNull());
});

it('says nothing of answer feedback until /config has answered', () => {
  fakeApi(() => json({}, 404));
  const client = createQueryClient();
  const hook = renderHook(() => useSearch(), {
    wrapper: ({ children }: { children: ReactNode }) => (
      <WithApi client={client}>
        <SearchProvider owner="guest">{children}</SearchProvider>
      </WithApi>
    ),
  });
  expect(hook.result.current.feedback).toBeNull();
});

it('sends no blank question and none over 500 characters', async () => {
  const { hook, chats } = setup();
  act(() => hook.result.current.ask('   '));
  act(() => hook.result.current.ask('字'.repeat(501)));
  expect(hook.result.current.turns).toEqual([]);
  await asked(hook, '𝟙'.repeat(500));
  expect(chats()).toHaveLength(1);
});

it.each([
  'plan_missing',
  'plan_stale',
  'plan_draft',
  'plan_unusable',
  'plan_unavailable',
])(
  'a %s refusal clears the plan, keeps the program and asks for its plans again',
  async (reason) => {
    const { api, hook } = setup({ answer: () => refusal(reason) });
    await choose(hook, STANDARD);
    await asked(hook, 'CS 5800');
    expect(hook.result.current.turns[0]).toMatchObject({
      status: 'failed',
      failure: { status: 409, reason },
    });
    expect(hook.result.current.plan).toBeNull();
    expect(hook.result.current.programId).toBe(CS);
    await waitFor(() => expect(api.count('GET', `/programs/${CS}`)).toBe(2));
    expect(hook.result.current.planRevised).toBe(false);
  },
);

it.each(['program_ambiguous', 'program_conflict'])(
  'a %s refusal keeps the choices and the plans as they are',
  async (reason) => {
    const { api, hook } = setup({ answer: () => refusal(reason) });
    await choose(hook, STANDARD);
    await asked(hook, 'AAI first semester');
    expect(hook.result.current.plan?.plan.plan_id).toBe(STANDARD);
    expect(api.count('GET', `/programs/${CS}`)).toBe(1);
  },
);

it('a refusal clears only the plan it refused: one chosen since stays', async () => {
  let release: (response: Response) => void = () => {};
  const held = new Promise<Response>((resolve) => (release = resolve));
  const { hook } = setup({ answer: () => held });
  await choose(hook, STANDARD);
  act(() => hook.result.current.ask('CS 5800'));
  act(() => hook.result.current.choosePlan(ALIGN));
  release(refusal('plan_stale'));
  await waitFor(() => expect(hook.result.current.busy).toBe(false));
  expect(hook.result.current.plan?.plan.plan_id).toBe(ALIGN);
});

it('a refusal keeps the same plan picked again from a list asked for since (review A32)', async () => {
  let release: (response: Response) => void = () => {};
  const held = new Promise<Response>((resolve) => (release = resolve));
  let body = programBody();
  const { api, client, hook } = setup({
    answer: () => held,
    program: () => json(body),
  });
  await choose(hook, ALIGN);
  act(() => hook.result.current.ask('CS 5800'));
  // A new list comes while the question is on its way, and the same plan is picked from it.
  body = programBody({ ...revisions, [ALIGN]: 'e'.repeat(64) });
  act(() => client.setQueryData(curriculumQuery(CS).queryKey, body));
  await waitFor(() => expect(hook.result.current.planRevised).toBe(true));
  act(() => hook.result.current.choosePlan(ALIGN));
  // A late refusal still refreshes the list, but cannot clear the new revision.
  // 中文：原问仍能触发重读，只清除当时被拒的版本。
  release(refusal('plan_stale'));
  await waitFor(() => expect(hook.result.current.busy).toBe(false));
  await waitFor(() => expect(api.count('GET', `/programs/${CS}`)).toBe(2));
  expect(hook.result.current.plan?.plan.plan_id).toBe(ALIGN);
  expect(hook.result.current.plan?.revision).toBe('e'.repeat(64));
});

it('a plan list that changed under the choice takes it, once, and says so until the next choice', async () => {
  const { client, hook } = setup();
  await choose(hook, ALIGN);
  act(() =>
    client.setQueryData(
      curriculumQuery(CS).queryKey,
      programBody({ ...revisions, [STANDARD]: 'f'.repeat(64) }),
    ),
  );
  await waitFor(() => expect(hook.result.current.plan).toBeNull());
  expect(hook.result.current.planRevised).toBe(true);
  act(() => hook.result.current.choosePlan(ALIGN));
  expect(hook.result.current.plan?.plan.plan_id).toBe(ALIGN);
  expect(hook.result.current.planRevised).toBe(false);
});

it('a plan list that can no longer be read takes the choice, and says it cannot check plans', async () => {
  let gone = false;
  const { client, hook } = setup({
    program: () =>
      gone
        ? json({ detail: 'x', error_type: 'not_found', status_code: 404 }, 404)
        : json(programBody()),
  });
  await choose(hook, ALIGN);
  gone = true;
  await act(() =>
    client.invalidateQueries({ queryKey: curriculumQuery(CS).queryKey }),
  );
  await waitFor(() => expect(hook.result.current.plansUnavailable).toBe(true));
  expect(hook.result.current.plan).toBeNull();
  expect(hook.result.current.plans).toEqual([]);
  expect(hook.result.current.planRevised).toBe(false);
});

it('another program takes the plan, without saying that the plans changed', async () => {
  const { client, hook } = setup();
  await choose(hook, ALIGN);
  act(() => hook.result.current.chooseProgram(DS));
  await waitFor(() =>
    expect(client.getQueryData(curriculumQuery(DS).queryKey)).toBeDefined(),
  );
  expect(hook.result.current.programId).toBe(DS);
  expect(hook.result.current.plan).toBeNull();
  expect(hook.result.current.planRevised).toBe(false);
});

it('a new program clears the plan and the note', async () => {
  const { client, hook } = setup();
  await choose(hook, ALIGN);
  act(() =>
    client.setQueryData(
      curriculumQuery(CS).queryKey,
      programBody({ ...revisions, [STANDARD]: 'f'.repeat(64) }),
    ),
  );
  await waitFor(() => expect(hook.result.current.planRevised).toBe(true));
  act(() => hook.result.current.chooseProgram(null));
  expect(hook.result.current.programId).toBeNull();
  expect(hook.result.current.plan).toBeNull();
  expect(hook.result.current.planRevised).toBe(false);
});

it('another person, or nobody, looking empties it all; /auth/me’s first answer only says who it was all along', async () => {
  const { hook, props } = setup({ unknown: true });
  await asked(hook, 'CS 5800');
  await choose(hook, ALIGN);
  act(() => hook.result.current.setAllowSave(true));
  props.owner = 'member:u-1';
  hook.rerender();
  expect(hook.result.current.turns).toHaveLength(1);
  expect(hook.result.current.plan?.plan.plan_id).toBe(ALIGN);
  props.owner = 'guest';
  hook.rerender();
  await waitFor(() => expect(hook.result.current.turns).toEqual([]));
  expect(hook.result.current.programId).toBeNull();
  expect(hook.result.current.plan).toBeNull();
  expect(hook.result.current.allowSave).toBe(false);
});

it('replays the same turn once per click with its context and unchanged page plan', async () => {
  const replies = [
    stream(alias.lines),
    json(confirmations.programZh, 409),
    json(confirmations.planZh, 409),
    stream(answers.zh),
    stream(alias.lines),
  ];
  const { api, hook, chats } = setup({ answer: () => replies.shift()! });
  await asked(hook, 'CS 6140 讲什么？');
  await choose(hook, ALIGN);
  act(() => hook.result.current.setAllowSave(true));
  const query = 'DS 第一学期选什么？';
  await asked(hook, query);
  const first = hook.result.current.turns.at(-1)!;
  const original = first.pending!.request;
  expect(chats()).toHaveLength(2);
  expect(chats()[1]).toEqual(original);
  expect(original).toMatchObject({
    query,
    k: 10,
    program_id: CS,
    plan: { plan_id: ALIGN },
    allow_feedback_capture: true,
    context_course_ids: ['c-cs-6140'],
  });
  expect(original.history).toHaveLength(2);
  const click = hook.result.current.chooseScope;
  act(() => {
    click(first, 'program:DS');
    click(first, 'program:CS');
  });
  await waitFor(() => expect(hook.result.current.busy).toBe(false));
  expect(chats()).toHaveLength(3);
  expect(chats()[2]).toEqual({
    ...original,
    scope_choices: [{ id: 'program:DS' }],
  });
  const second = hook.result.current.turns.at(-1)!;
  expect(second.id).toBe(first.id);
  const { id, plan } = second.pending!.confirmation.candidates[0]!;
  const pick = hook.result.current.chooseScope;
  act(() => hook.result.current.setAllowSave(false));
  act(() => {
    click(first, 'program:CS');
    pick(second, 'not-offered');
    pick(second, id);
  });
  await waitFor(() => expect(hook.result.current.busy).toBe(false));
  expect(chats()).toHaveLength(4);
  expect(chats()[3]).toEqual({
    ...original,
    allow_feedback_capture: false,
    scope_choices: [{ id: 'program:DS' }, { id, plan }],
  });
  expect(original).not.toHaveProperty('scope_choices');
  expect(hook.result.current.programId).toBe(CS);
  expect(hook.result.current.plan?.plan.plan_id).toBe(ALIGN);
  expect(api.count('GET', `/programs/${CS}`)).toBe(1);
  expect(hook.result.current.turns).toHaveLength(2);
  expect(hook.result.current.turns.at(-1)).toMatchObject({
    id: first.id,
    status: 'done',
    question: query,
    text: answers.zh[1]!.text,
    allowSave: false,
  });
  act(() => pick(second, id));
  await asked(hook, '再介绍一门课');
  expect(chats()).toHaveLength(5);
  expect(chats()[4]).not.toHaveProperty('scope_choices');
  expect(chats()[4]).toMatchObject({
    history: [
      ...original.history!,
      { role: 'user', content: query },
      { role: 'assistant', content: answers.zh[1]!.text },
    ],
  });
});

it('keeps other-page clicks and never adds a later opt-in to an old question', async () => {
  const replies = [
    json(confirmations.programEn, 409),
    json(confirmations.moreEn, 409),
    stream(answers.en),
  ];
  const { hook, chats } = setup({ answer: () => replies.shift()! });
  await asked(hook, 'Which program covers AI?');
  act(() => hook.result.current.setAllowSave(true));
  for (const id of ['other_program', 'program:INFO']) {
    const current = hook.result.current;
    act(() => current.chooseScope(current.turns[0]!, id));
    await waitFor(() => expect(hook.result.current.busy).toBe(false));
  }
  expect(chats()).toHaveLength(3);
  expect(chats()[2]).toMatchObject({
    scope_choices: [{ id: 'other_program' }, { id: 'program:INFO' }],
    allow_feedback_capture: false,
  });
  expect(hook.result.current.programId).toBeNull();
  expect(hook.result.current.allowSave).toBe(true);
  expect(hook.result.current.turns[0]?.status).toBe('done');
});

it('skips pending and expired questions in history and keeps earlier courses', async () => {
  const replies = [
    stream(alias.lines),
    json(confirmations.departmentEn, 409),
    json(confirmations.programEn, 409),
    stream(answers.en),
  ];
  const { hook, chats } = setup({ answer: () => replies.shift()! });
  await asked(hook, 'Tell me about CS 6140');
  await asked(hook, 'Show me computing courses');
  const old = hook.result.current;
  const previous = old.turns.at(-1)!;
  await asked(hook, 'What should I take in AI?');
  act(() => old.chooseScope(previous, 'department:CS'));
  expect(hook.result.current.turns[1]?.status).toBe('expired');
  expect(hook.result.current.turns[1]).not.toHaveProperty('pending');
  // The note under it speaks the language of its question. 中文：失效提示沿用那次确认问题的语言。
  expect(hook.result.current.turns[1]?.scopeLang).toBe('en');
  await asked(hook, 'What about prerequisites?');
  expect(chats()).toHaveLength(4);
  for (const request of chats().slice(2)) {
    expect(request).toMatchObject({
      history: previous.pending!.request.history,
      context_course_ids: ['c-cs-6140'],
    });
    expect(request).not.toHaveProperty('scope_choices');
  }
});

it.each(['program', 'plan', 'revision', 'owner'])(
  'a change to %s revokes even a captured callback',
  async (change) => {
    const { hook, client, props, chats } = setup({
      answer: () => json(confirmations.programZh, 409),
    });
    await choose(hook, STANDARD);
    await asked(hook, 'DS 的核心课有哪些？');
    const old = hook.result.current;
    expect(old.turns[0]?.status).toBe('confirming');
    if (change === 'owner') {
      props.owner = 'changed';
      hook.rerender();
      expect(hook.result.current.turns).toEqual([]);
    } else if (change === 'revision') {
      act(() =>
        client.setQueryData(
          curriculumQuery(CS).queryKey,
          programBody({ ...revisions, [STANDARD]: 'f'.repeat(64) }),
        ),
      );
      await waitFor(() => expect(hook.result.current.planRevised).toBe(true));
    } else if (change === 'plan') {
      act(() => old.choosePlan(ALIGN));
      act(() => hook.result.current.choosePlan(STANDARD));
    } else {
      act(() => old.chooseProgram(null));
      await choose(hook, STANDARD);
    }
    act(() => old.chooseScope(old.turns[0]!, 'program:DS'));
    expect(hook.result.current.turns.at(-1)?.pending).toBeUndefined();
    expect(chats()).toHaveLength(1);
  },
);

it.each(['program', 'owner'])(
  'drops a late confirmation or answer after a change of %s',
  async (change) => {
    const late = held();
    const replies = [
      json(confirmations.programZh, 409),
      late.response,
      stream(answers.en),
    ];
    const { hook, api, chats, props } = setup({
      answer: () => replies.shift()!,
    });
    await choose(hook, STANDARD);
    await asked(hook, 'DS 的核心课有哪些？');
    const old = hook.result.current;
    act(() => old.chooseScope(old.turns[0]!, 'program:DS'));
    expect(hook.result.current.busy).toBe(true);
    if (change === 'owner') {
      props.owner = 'changed';
      hook.rerender();
    } else {
      act(() => old.chooseProgram(null));
    }
    expect(hook.result.current.busy).toBe(false);
    const requests = api.calls.filter((c) => c.path === '/chat');
    expect(requests[1]!.init.signal?.aborted).toBe(true);
    await asked(hook, 'What courses are available?');
    const current = hook.result.current.turns;
    await act(async () => {
      late.answer(
        change === 'owner'
          ? stream(answers.zh)
          : json(confirmations.planZh, 409),
      );
      await late.response;
    });
    expect(hook.result.current.turns).toBe(current);
    expect(current.at(-1)?.text).toBe(answers.en[1]!.text);
    expect(current).toHaveLength(change === 'owner' ? 1 : 2);
    // The cancelled replay keeps the language of the question it answered. 中文：被取消的重问保留原问题的语言。
    if (change === 'program')
      expect(current[0]).toMatchObject({ status: 'expired', scopeLang: 'zh' });
    expect(chats()).toHaveLength(3);
  },
);

it('expires a late first confirmation after a change of plan', async () => {
  const late = held();
  const { hook } = setup({ answer: () => late.response });
  await choose(hook, STANDARD);
  act(() => hook.result.current.ask('DS 的核心课有哪些？'));
  act(() => hook.result.current.choosePlan(ALIGN));
  late.answer(json(confirmations.programZh, 409));
  await waitFor(() => expect(hook.result.current.busy).toBe(false));
  expect(hook.result.current.turns[0]?.status).toBe('expired');
  expect(hook.result.current.turns[0]?.pending).toBeUndefined();
  expect(hook.result.current.turns[0]?.scopeLang).toBe('zh');
});

it('keeps streaming an ordinary answer when the plan changes', async () => {
  let feed!: ReadableStreamDefaultController<Uint8Array>;
  const body = new ReadableStream<Uint8Array>({
    start(controller) {
      feed = controller;
    },
  });
  const push = (line: unknown) =>
    feed.enqueue(new TextEncoder().encode(JSON.stringify(line) + '\n'));
  const { hook } = setup({ answer: () => new Response(body) });
  await choose(hook, STANDARD);
  act(() => hook.result.current.ask('CS 的核心课有哪些？'));
  push(answers.zh[0]);
  push({ type: 'token', text: '已显示' });
  await waitFor(() =>
    expect(hook.result.current.turns[0]?.text).toBe('已显示'),
  );
  act(() => hook.result.current.choosePlan(ALIGN));
  await act(async () => {
    push({ type: 'token', text: '迟到' });
    push({ type: 'done' });
    feed.close();
  });
  expect(hook.result.current.turns[0]).toMatchObject({
    status: 'done',
    text: '已显示迟到',
  });
  expect(hook.result.current.busy).toBe(false);
});
