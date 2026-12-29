import type {
  ChatFailure,
  ScopeCandidate,
  ScopeChoice,
  ScopeConfirmation,
} from '../api/chat';
import type { Schemas } from '../api/types';
import { hash, match, nonblank, planId, scope } from './programGuard';
import { integer, list, object, string, strings } from './searchGuard';

const planFields = new Set([
  'program_id',
  'plan_id',
  'campus',
  'catalog_year',
  'pathway',
  'concentration',
  'plan_content_sha256',
]);

// Only a complete, bounded selection can go back to the API. Never reconstruct
// a revision from the label. 中文：只回传核对过的原方案，不从按钮文字推断版本。
function exactPlan(v: unknown): v is Schemas['PlanSelection'] {
  return (
    object(v) &&
    Object.keys(v).every((key) => planFields.has(key)) &&
    match(/[a-z0-9][a-z0-9-]{0,63}/, v.program_id) &&
    planId(v.plan_id) &&
    hash(v.plan_content_sha256) &&
    scope(v)
  );
}

function candidate(v: unknown): v is ScopeCandidate {
  if (
    !object(v) ||
    !nonblank(v.id, 180) ||
    !nonblank(v.label, 300) ||
    /[\p{Cc}\p{Cs}\p{Zl}\p{Zp}]/u.test(v.label) ||
    !/[^\p{Cf}\s]/u.test(v.label)
  )
    return false;
  if (v.plan != null)
    return (
      v.type === 'plan' &&
      exactPlan(v.plan) &&
      v.id === `version:${v.plan.plan_id}:${v.plan.plan_content_sha256}`
    );
  switch (v.type) {
    case 'program':
      return match(/program:(AAI|CS|DS|INFO)|program_id:[\w-]{1,64}/, v.id);
    case 'department':
      return match(
        /department:(AAI|CSYE|CS|DS|EECE|INFO|ALY|BINF|MATH|MGSC|STAT|IE)/,
        v.id,
      );
    case 'plan':
      return match(/plan:(AAI|CS|DS|INFO)-[A-Za-z]{1,20}/, v.id);
    case 'other':
      return match(/other_(program|department|plan|search)/, v.id);
    default:
      return false;
  }
}

// A broken button invalidates the entire set. Keep the legacy reason instead.
// 中文：坏候选整组退回旧提示。只读协议字段，两端都不解析 detail。
export function scopeConfirmation(v: unknown): ScopeConfirmation | null {
  if (
    !object(v) ||
    v.status_code !== 409 ||
    v.error_type !== 'conflict' ||
    v.result !== 'needs_confirmation' ||
    (v.reason !== 'program_ambiguous' && v.reason !== 'program_conflict') ||
    (v.lang !== 'zh' && v.lang !== 'en') ||
    !Array.isArray(v.candidates) ||
    !integer(v.candidates.length, 2, 3)
  )
    return null;
  const items = list(v.candidates, candidate);
  if (!items || new Set(items.map((item) => item.id)).size !== items.length)
    return null;
  const first = items[0]!;
  if (
    first.type === 'other' ||
    (v.reason === 'program_conflict' && first.type !== 'program')
  )
    return null;
  const more =
    first.type === 'plan' && !first.plan
      ? 'other_program'
      : `other_${first.type}`;
  for (const item of items) {
    if (item.type === 'other') {
      // 「Not a plan question」 can close any page. 中文：「搜课」可以放在任何一页的最后。
      if (
        item !== items.at(-1) ||
        (item.id !== more && item.id !== 'other_search')
      )
        return null;
    } else if (item.type !== first.type || !!item.plan !== !!first.plan)
      return null;
  }
  return {
    status_code: 409,
    error_type: 'conflict',
    reason: v.reason,
    result: 'needs_confirmation',
    lang: v.lang,
    candidates: items.map(({ id, type, label, plan }) =>
      plan ? { id, type, label, plan } : { id, type, label },
    ),
  };
}

type ScopeRequest = Schemas['ChatRequest'] | Schemas['SearchRequest'];

// The API refreshes a changed revision on the same page. Remove just the
// stale click. 中文：版本刷新只换最后一步，保留前面的选择和翻页。
function earlierChoices(
  request: ScopeRequest,
  confirmation: ScopeConfirmation,
) {
  const choices: ScopeChoice[] = [...(request.scope_choices ?? [])];
  const previous = choices.at(-1)?.plan;
  if (
    previous &&
    confirmation.candidates.some(
      ({ plan }) =>
        plan != null &&
        plan.program_id === previous.program_id &&
        plan.plan_id === previous.plan_id &&
        plan.plan_content_sha256 !== previous.plan_content_sha256,
    )
  )
    choices.pop();
  return choices.length < 64 ? choices : null;
}

// Never offer a button if the replay would exceed the API limit.
// 中文：超过重放上限时退回旧提示，不显示点了无效的按钮。
export function confirmationFor(request: ScopeRequest, failure: ChatFailure) {
  if (failure.status !== 409) return null;
  const checked = scopeConfirmation(failure.confirmation);
  if (!checked || checked.reason !== failure.reason) return null;
  return earlierChoices(request, checked) ? checked : null;
}

export function retryScope<T extends ScopeRequest>(
  request: T,
  confirmation: ScopeConfirmation,
  id: string,
) {
  const picked = confirmation.candidates.find((item) => item.id === id);
  const choices = earlierChoices(request, confirmation);
  if (!picked || !choices) return null;
  choices.push(picked.plan ? { id, plan: picked.plan } : { id });
  return { ...request, scope_choices: choices };
}

const prompts = {
  program: { zh: '按哪个项目回答？', en: 'Which program?' },
  department: { zh: '只看哪个系的课？', en: 'Which department?' },
  plan: { zh: '按哪份方案解释？', en: 'Which plan?' },
};

export function scopeQuestion(confirmation: ScopeConfirmation) {
  const type = confirmation.candidates[0]!.type;
  return prompts[type === 'other' ? 'program' : type][confirmation.lang];
}

const expiredNotes = {
  zh: '这一问没有回答：页面上的项目或方案改了，或者已经接着问了，之前的选项已失效。要的话请重新问。',
  en: 'Not answered: the program or plan on the page changed, or another question was asked, so these choices expired. Ask again if you still need it.',
};

// Shown under a question whose choices expired, in that question's language.
// 中文：选项失效的那一问下面显示这句，语言跟那次确认问题一致。
export function expiredScopeNote(lang: ScopeConfirmation['lang'] = 'zh') {
  return expiredNotes[lang];
}

export const UNKNOWN_FAILURE: ChatFailure = {
  status: 0,
  errorType: null,
  retryAfter: null,
  invalidFields: [],
  reason: null,
};
export function isChatFailure(v: unknown): v is ChatFailure {
  return (
    object(v) &&
    integer(v.status, 100, 599) &&
    (v.errorType === null || string(v.errorType)) &&
    (v.reason === null || string(v.reason)) &&
    (v.retryAfter === null || typeof v.retryAfter === 'number') &&
    strings(v.invalidFields) !== null
  );
}
const planRetry =
  '，这个问题还没有回答；方案选择已清除。可以在「方案」里重新选择后再问，或不选方案直接再问。';
const conflicts = new Map([
  ['plan_missing', '所选方案已不可用' + planRetry],
  ['plan_stale', '所选方案的范围或内容版本已变化' + planRetry],
  ['plan_draft', '所选方案尚未完成来源对照' + planRetry],
  ['plan_unusable', '所选方案的身份、范围或格式无法确认' + planRetry],
  [
    'plan_unavailable',
    '暂时无法核对所选方案，这个问题还没有回答；方案选择已清除。可以先不选方案直接再问，稍后再到「方案」里选择。',
  ],
  [
    'program_ambiguous',
    '问题里的专业前缀对应好几个项目，这个问题还没有回答。请先在「项目」里选一个，再问一次。',
  ],
  [
    'program_conflict',
    '「项目」里选的项目和问题里的专业前缀不一致，这个问题还没有回答。请把「项目」改回「不指定」，或者改写问题。',
  ],
]);
function guestQuotaMessage({
  status,
  errorType,
  retryAfter,
}: Pick<ChatFailure, 'status' | 'errorType' | 'retryAfter'>): string | null {
  if (
    (status === 429 && errorType === 'guest_rate_limited') ||
    (status === 503 && errorType === 'guest_busy')
  ) {
    const delay =
      retryAfter && Number.isFinite(retryAfter)
        ? ` ${retryAfter} 秒后`
        : '稍后';
    // The page asks who is signed in only when it loads, so an expired login still shows a name there.
    return `没登录的人合用一份名额，这会儿满了。请${delay}再试，或者登录后再问；要是页面上还显示着你的名字，先刷新网页再登录。`;
  }
  return null;
}

export function chatFailureMessage(failure: ChatFailure): string {
  const guest = guestQuotaMessage(failure);
  if (guest) return guest;
  const { status, reason, errorType, retryAfter, invalidFields } = failure;
  if (status === 409)
    return (
      conflicts.get(reason ?? '') ??
      '这个问题和所选的项目或方案对不上，还没有回答。请检查「项目」和「方案」，或者改写问题后再问。'
    );
  if (status === 404)
    return '所选的项目已经不存在，这个问题还没有回答。请在「项目」里重新选择，或者改回「不指定」再问。';
  if (status === 422)
    return invalidFields.includes('query')
      ? '问题最多 500 个字，这个问题没有发出去。请改短一点再问。'
      : '这次提问的格式不对，没有发出去。请改一下再问。';
  const delay =
    retryAfter !== null && Number.isFinite(retryAfter)
      ? `${retryAfter} 秒后`
      : '稍后';
  if (status === 429) return `请求过于频繁，请${delay}手动重试。`;
  if (status === 503)
    return `${errorType === 'service_busy' ? '服务正忙' : '服务暂不可用'}，请${delay}手动重试。`;
  if (status === 408 || status === 504)
    return '请求超时，处理可能仍在进行；请稍后手动重试，避免重复提交。';
  if (status === 502 && errorType === 'invalid_response')
    return '服务返回了无法识别的内容，请稍后手动重试。';
  if (status >= 500 && status <= 599) return '服务暂时出错，请稍后手动重试。';
  return '请求未完成，请稍后手动重试。';
}
