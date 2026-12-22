// R4a: named mutations of the program plans, their formatting, the policies and the curriculum component.
import { runSuite } from './mutation-runner.mjs';

export const cases = [];
function add(label, file, from, to, test, expected, mode) {
  cases.push({
    id: 'P' + String(cases.length + 1).padStart(2, '0'),
    label,
    file,
    changes: [[from, to]],
    test,
    expected,
    mode,
  });
}
const core = 'src/models/programPlans.test.tsx',
  format = 'src/models/programFormat.test.tsx',
  view = 'src/features/programs/Programs.test.tsx',
  demo = 'src/pages/ProgramsDemoPage.test.tsx';
const plans = 'src/models/programPlans.ts',
  policy = 'src/models/programPolicy.ts',
  formats = 'src/models/programFormat.ts',
  ui = 'src/features/programs/ProgramCurriculum.tsx',
  policies = 'src/features/programs/ProgramPolicies.tsx';
add(
  'complete rejects unmodeled',
  plans,
  'unmodeled(value.requirements)',
  'false',
  core,
  'complete plans reject',
);
add(
  'foreign plan excluded',
  plans,
  'value.program_id !== programId',
  'false',
  view,
  'cs-foreign-plan matches',
);
add(
  'all ambiguous IDs excluded',
  plans,
  'ids.get(p.plan_id) === 1',
  'true',
  core,
  'duplicate IDs and scopes',
);
add(
  'all ambiguous scopes excluded',
  plans,
  'scopes.get(scopeKey(p)) === 1',
  'true',
  core,
  'duplicate IDs and scopes',
);
add(
  'Python whitespace differs from JS',
  formats,
  '/[\\u0009-\\u000d\\u001c-\\u0020\\u0085\\u00a0\\u1680\\u2000-\\u200a\\u2028\\u2029\\u202f\\u205f\\u3000]+/',
  '/\\s+/',
  format,
  'whitespace vector',
);
add(
  'capture Z uses isoformat',
  formats,
  "text.replace(/Z$/, '+00:00')",
  'text',
  format,
  'small formatting helpers',
);
add(
  'strip all base slashes',
  formats,
  "base.replace(/\\/+$/, '')",
  "base.replace(/\\/$/, '')",
  format,
  'share URL vector',
);
add(
  'concentration null stays JSON null',
  formats,
  'JSON.stringify(link.concentration)',
  "JSON.stringify(link.concentration ?? '')",
  format,
  'share URL vector',
);
add(
  'Python quote_plus preserves tilde',
  formats,
  'return encodeURIComponent(text)',
  "return new URLSearchParams([['x', text]]).toString().slice(2)",
  format,
  'share URL vector',
);
add(
  'unknown badge uses foundation',
  formats,
  "labels.get(type) ?? '基础 · foundation'",
  "labels.get(type) ?? '核心 · core'",
  format,
  'small formatting helpers',
);
add(
  'single plan never selected automatically',
  ui,
  'plans.find((p) => p.plan_id === props.selectedPlanId)',
  'plans.find((p) => p.plan_id === props.selectedPlanId) ?? plans[0]',
  view,
  'select is controlled',
);
add(
  'draft never gets precise share',
  ui,
  "plan?.review_status === 'source_checked' && hash(revision)",
  'plan && hash(revision)',
  view,
  'cs-bridge-draft matches',
);
add(
  'scope concentration whitespace collapsed only in description',
  ui,
  'collapseSpace(plan.concentration)',
  'plan.concentration',
  view,
  'cs-text-edge matches',
);
add(
  'option does not include program id',
  ui,
  'label: scopeLabel(p)',
  'label: p.program_id + scopeLabel(p)',
  view,
  'cs-nothing-selected matches',
);
add(
  'policy version must match',
  policies,
  'view.plan_content_sha256 !== revision',
  'false',
  view,
  'cs-standard-policies-other-revision matches',
);
add(
  'missing revision never displays ready evidence',
  policies,
  '!hash(revision) ||\n    view.plan_content_sha256 !== revision',
  'false',
  view,
  'missing or invalid revision',
);
add(
  'policy selection scope must match',
  policies,
  'scopeKey(view.scope) !== scopeKey(plan)',
  'false',
  core,
  'policy matching checks',
);
add(
  'policy review must not predate plan',
  policies,
  'view.checked_on < plan.checked_on',
  'view.checked_on > plan.checked_on',
  core,
  'policy matching checks',
);
add(
  'policy link must identify same plan',
  policy,
  'link.plan_id !== value.plan_id',
  'false',
  core,
  'policy source and identity guards each stop evidence',
);
add(
  'policy order is exact',
  policy,
  'JSON.stringify(ids) !==\n      JSON.stringify(normalized.map((p) => p.policy_id))',
  'false',
  core,
  'policy IDs, URLs and fragment IDs',
);
add(
  'policy authority URL prefix checked',
  policy,
  '!path.startsWith(prefix)',
  'false',
  core,
  'policy source and identity guards each stop evidence',
);
add(
  'policy prefix alone is not a document',
  policy,
  'path === prefix',
  'false',
  core,
  'policy source and identity guards each stop evidence',
);
add(
  'non-ready may not contain evidence',
  policy,
  '\n      value.policies.length ||',
  '\n      false ||',
  core,
  'non-ready',
);
add(
  'review cannot predate policy capture',
  policy,
  'checked < s.captured_at.slice(0, 10)',
  'false',
  core,
  'policy source and identity guards each stop evidence',
);
add(
  'exact read delay',
  'src/features/programs/useProgramDemoLoad.ts',
  ': 300,',
  ': 301,',
  demo,
  'the normal read',
);
add(
  'unmount cancels timer',
  'src/features/programs/useProgramDemoLoad.ts',
  'clearTimeout(timer);',
  'void timer;',
  demo,
  'forever schedules nothing',
);
add(
  'scenario and speed remount session',
  'src/pages/ProgramsDemoPage.tsx',
  'key={`${options.scenario}:${options.speed}`}',
  'key="fixed"',
  demo,
  'scenario and speed changes reset',
);
add(
  'generated plan field type guarded',
  'src/api/programs.ts',
  'source_title: string;',
  'source_title: number;',
  null,
  'src/api/programs.types.test.ts',
  'types',
);
add(
  'generated nested policy source guarded',
  'src/api/programs.ts',
  'page_title: string;',
  'page_title: number;',
  null,
  'src/api/programs.types.test.ts',
  'types',
);
if (import.meta.main !== false) runSuite('programs-mutations', cases);
