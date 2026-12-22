import { expect, it } from 'vitest';
import type { Schemas } from '../api/types';
import confirmations from '../fixtures/n4/confirmations.json';
import refusals from '../fixtures/n4/refusals.json';
import searchInstead from '../fixtures/n4/searchInstead.json';
import {
  chatFailureMessage,
  confirmationFor,
  retryScope,
  scopeConfirmation,
  scopeQuestion,
  UNKNOWN_FAILURE,
} from './chatFailure';

const { programZh, programEn, planEn, departmentEn, pathEn, aaiPathZh } =
  confirmations;
const cs = programZh.candidates[0]!;
const ds = programZh.candidates[1]!;
const other = programEn.candidates[1]!;
const exact = scopeConfirmation(planEn)!.candidates[0]!;
const plan = exact.plan!;

it('keeps only the checked fields for every supported page, never detail', () => {
  for (const body of Object.values(confirmations)) {
    const confirmation = scopeConfirmation({ ...body, detail: null });
    expect(confirmation).toEqual({
      status_code: 409,
      error_type: 'conflict',
      reason: body.reason,
      result: 'needs_confirmation',
      lang: body.lang,
      candidates: body.candidates,
    });
  }
  const programs = scopeConfirmation({
    ...programEn,
    candidates: [
      { ...cs, id: 'program_id:cs-ms' },
      { ...ds, id: 'program_id:ds-ms' },
      other,
    ],
  });
  expect(scopeQuestion(programs!)).toBe('Which program?');
  expect(scopeQuestion(scopeConfirmation(pathEn)!)).toBe('Which plan?');
});

it('rejects a whole group on any bad envelope, button or page marker', () => {
  for (const body of [
    ...Object.values(refusals),
    null,
    { ...programZh, status_code: 200 },
    { ...programZh, error_type: 'other' },
    { ...programZh, result: 'ok' },
    { ...programZh, reason: 'plan_stale' },
    { ...programZh, reason: 'unknown' },
    { ...programZh, lang: 'fr' },
    { ...programZh, candidates: null },
    { ...programZh, candidates: [cs] },
    { ...programZh, candidates: [cs, ds, ...programEn.candidates] },
    { ...programZh, candidates: [cs, null] },
    { ...programEn, candidates: [other, cs] },
    { ...programEn, candidates: [cs, other, ds] },
    { ...programEn, candidates: [cs, departmentEn.candidates[0]] },
    { ...programEn, candidates: [cs, { ...other, id: 'other_plan' }] },
    {
      ...aaiPathZh,
      candidates: [aaiPathZh.candidates[0], { ...other, id: 'other_plan' }],
    },
    { ...programZh, candidates: departmentEn.candidates },
  ])
    expect(scopeConfirmation(body)).toBeNull();
  for (const broken of [
    { type: 'unknown' },
    { type: 'department' },
    { id: '' },
    { id: 'program:DS ' },
    { id: 'program:CS-extra' },
    { id: 'program_id:' + 'a'.repeat(65) },
    { label: 7 },
    { label: '\t' },
    { label: '\u200b' },
    { label: 'DS\nCS' },
    { label: '课'.repeat(301) },
    { plan },
  ])
    expect(
      scopeConfirmation({
        ...programZh,
        candidates: [cs, { ...ds, ...broken }],
      }),
    ).toBeNull();
});

it.each([
  'plan:AAI-',
  'plan:XX-Connect',
  'plan:AAI-Connect2',
  'plan:AAI-Connect ',
])('rejects the whole group for malformed path ID "%s"', (id) => {
  expect(
    scopeConfirmation({
      ...aaiPathZh,
      candidates: [{ ...aaiPathZh.candidates[0], id }, other],
    }),
  ).toBeNull();
});

it('requires a matching, complete plan only for an exact version', () => {
  for (const broken of [
    { plan: null },
    { plan: { ...plan, campus: '' } },
    { plan: { ...plan, catalog_year: '2026-2029' } },
    { plan: { ...plan, pathway: 'other' } },
    { plan: { ...plan, program_id: '' } },
    { plan: { ...plan, plan_id: 'changed' } },
    { plan: { ...plan, plan_content_sha256: 'b'.repeat(64) } },
    { plan: { ...plan, extra: true } },
    { id: 'plan:CS-Align' },
    { id: exact.id + 'x' },
  ])
    expect(
      scopeConfirmation({
        ...planEn,
        candidates: [{ ...exact, ...broken }, ...planEn.candidates.slice(1)],
      }),
    ).toBeNull();
});

// Bodies the server sends (tests/test_plan_facts.py keeps them equal). 中文：服务端真返回的内容，后端测试保证逐字一样。
it('reads the search button that closes a program or plan page', () => {
  const request: Schemas['ChatRequest'] = {
    query: '毕业一共要多少学分',
    k: 10,
    allow_feedback_capture: false,
    scope_choices: [{ id: 'other_program' }],
  };
  for (const body of Object.values(searchInstead)) {
    const confirmation = scopeConfirmation(body)!;
    expect(confirmation.candidates).toEqual(body.candidates);
    expect(
      retryScope(request, confirmation, 'other_search')!.scope_choices,
    ).toEqual([{ id: 'other_program' }, { id: 'other_search' }]);
  }
});

it('rejects the whole group when the search button is misplaced or misnamed', () => {
  const { programsZh, plansZh } = searchInstead;
  const [ds, info, search] = programsZh.candidates;
  const [connect, , planSearch] = plansZh.candidates;
  for (const candidates of [
    [search, ds, info],
    [ds, search, info],
    [connect, planSearch, plansZh.candidates[1]],
    [ds, search, other],
    [ds, info, { ...search, id: 'other_searches' }],
    [ds, info, { ...search, id: 'other_search ' }],
    [ds, info, { ...search, id: 'Other_search' }],
    [ds, info, { ...search, type: 'program' }],
  ])
    expect(scopeConfirmation({ ...programsZh, candidates })).toBeNull();
});

it('appends only offered clicks, preserving pages and replacing a stale version', () => {
  const request: Schemas['ChatRequest'] = {
    query: 'Which courses do I need?',
    k: 10,
    allow_feedback_capture: false,
    scope_choices: [{ id: 'program:DS' }],
  };
  const first = scopeConfirmation(planEn)!;
  expect(retryScope(request, first, 'other_program')).toBeNull();
  const page = retryScope(request, first, 'other_plan')!;
  const next = scopeConfirmation(confirmations.morePlans)!;
  const pick = next.candidates[1]!;
  const retry = retryScope(page, next, pick.id)!;
  expect(retry.scope_choices).toEqual([
    { id: 'program:DS' },
    { id: 'other_plan' },
    { id: pick.id, plan: pick.plan },
  ]);
  expect(request.scope_choices).toEqual([{ id: 'program:DS' }]);
  const revision = 'e'.repeat(64);
  const updated = {
    ...pick,
    id: `version:${pick.plan!.plan_id}:${revision}`,
    plan: { ...pick.plan!, plan_content_sha256: revision },
  };
  const refreshed = scopeConfirmation({
    ...next,
    candidates: [next.candidates[0], updated],
  })!;
  expect(retryScope(retry, refreshed, updated.id)).toEqual({
    ...page,
    scope_choices: [
      ...page.scope_choices,
      { id: updated.id, plan: updated.plan },
    ],
  });
  expect(retryScope(retry, refreshed, next.candidates[0]!.id)).toEqual(
    retryScope(page, next, next.candidates[0]!.id),
  );
});

it('checks the failure reason and the replay limit before offering buttons', () => {
  const confirmation = scopeConfirmation(departmentEn)!;
  const failure = {
    ...UNKNOWN_FAILURE,
    status: 409,
    reason: confirmation.reason,
    confirmation,
  };
  const request: Schemas['SearchRequest'] = {
    query: 'Which department?',
    k: 5,
  };
  expect(confirmationFor(request, failure)).toEqual(confirmation);
  expect(
    confirmationFor(request, { ...failure, reason: 'program_conflict' }),
  ).toBeNull();
  const full = {
    ...request,
    scope_choices: Array.from({ length: 64 }, () => ({
      id: 'other_department',
    })),
  };
  expect(confirmationFor(full, failure)).toBeNull();
  expect(retryScope(full, confirmation, 'department:CS')).toBeNull();
});

it('keeps the old program and plan advice for refusals without buttons', () => {
  for (const [body, advice] of [
    [refusals.legacy, '「项目」里选的项目和问题里的专业前缀不一致'],
    [refusals.bad, '「项目」里选的项目和问题里的专业前缀不一致'],
    [refusals.legacyPlan, '所选方案的范围或内容版本已变化'],
  ] as const) {
    expect(
      chatFailureMessage({
        ...UNKNOWN_FAILURE,
        status: 409,
        reason: body.reason,
        confirmation: scopeConfirmation(body),
      }),
    ).toContain(advice);
  }
});
