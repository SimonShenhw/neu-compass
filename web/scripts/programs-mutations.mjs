// R4a: named mutations of the program plans, their formatting, the policies and the curriculum component.
import { runSuite } from './mutation-runner.mjs';

export const cases = [];
function add(id, label, file, from, to, test, expected, mode) {
  cases.push({
    id,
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
  rulesTest = 'src/features/requisites/ProgramRules.test.tsx',
  demo = 'src/pages/ProgramsDemoPage.test.tsx';
const plans = 'src/models/programPlans.ts',
  policy = 'src/models/programPolicy.ts',
  formats = 'src/models/programFormat.ts',
  ui = 'src/features/programs/ProgramCurriculum.tsx',
  rules = 'src/features/requisites/ProgramRules.tsx',
  policies = 'src/features/programs/ProgramPolicies.tsx';
add(
  'P01',
  'complete rejects unmodeled',
  plans,
  'unmodeled(value.requirements)',
  'false',
  core,
  'complete plans reject',
);
add(
  'P02',
  'foreign plan excluded',
  plans,
  'value.program_id !== programId',
  'false',
  view,
  'cs-foreign-plan matches',
);
add(
  'P03',
  'all ambiguous IDs excluded',
  plans,
  'ids.get(p.plan_id) === 1',
  'true',
  core,
  'duplicate IDs and scopes',
);
add(
  'P04',
  'all ambiguous scopes excluded',
  plans,
  'scopes.get(scopeKey(p)) === 1',
  'true',
  core,
  'duplicate IDs and scopes',
);
add(
  'P05',
  'Python whitespace differs from JS',
  formats,
  '/[\\u0009-\\u000d\\u001c-\\u0020\\u0085\\u00a0\\u1680\\u2000-\\u200a\\u2028\\u2029\\u202f\\u205f\\u3000]+/',
  '/\\s+/',
  format,
  'whitespace vector',
);
add(
  'P06',
  'capture Z uses isoformat',
  formats,
  "text.replace(/Z$/, '+00:00')",
  'text',
  format,
  'small formatting helpers',
);
add(
  'P07',
  'strip all base slashes',
  formats,
  "base.replace(/\\/+$/, '')",
  "base.replace(/\\/$/, '')",
  format,
  'share URL vector',
);
add(
  'P08',
  'concentration null stays JSON null',
  formats,
  'JSON.stringify(link.concentration)',
  "JSON.stringify(link.concentration ?? '')",
  format,
  'share URL vector',
);
add(
  'P09',
  'Python quote_plus preserves tilde',
  formats,
  'return encodeURIComponent(text)',
  "return new URLSearchParams([['x', text]]).toString().slice(2)",
  format,
  'share URL vector',
);
add(
  'P11',
  'single plan never selected automatically',
  ui,
  'plans.find((p) => p.plan_id === props.selectedPlanId)',
  'plans.find((p) => p.plan_id === props.selectedPlanId) ?? plans[0]',
  view,
  'select is controlled',
);
add(
  'P12',
  'draft never gets precise share',
  ui,
  "plan?.review_status === 'source_checked' && hash(revision)",
  'plan && hash(revision)',
  view,
  'cs-bridge-draft matches',
);
add(
  'P13',
  'scope concentration whitespace collapsed only in description',
  ui,
  'collapseSpace(plan.concentration)',
  'plan.concentration',
  view,
  'cs-text-edge matches',
);
add(
  'P14',
  'option does not include program id',
  ui,
  'label: scopeLabel(p)',
  'label: p.program_id + scopeLabel(p)',
  view,
  'cs-nothing-selected matches',
);
add(
  'P15',
  'policy version must match',
  policies,
  'view.plan_content_sha256 !== revision',
  'false',
  view,
  'cs-standard-policies-other-revision matches',
);
add(
  'P16',
  'missing revision never displays ready evidence',
  policies,
  '!hash(revision) ||\n    view.plan_content_sha256 !== revision',
  'false',
  view,
  'missing or invalid revision',
);
add(
  'P17',
  'policy selection scope must match',
  policies,
  'scopeKey(view.scope) !== scopeKey(plan)',
  'false',
  core,
  'policy matching checks',
);
add(
  'P18',
  'policy review must not predate plan',
  policies,
  'view.checked_on < plan.checked_on',
  'view.checked_on > plan.checked_on',
  core,
  'policy matching checks',
);
add(
  'P19',
  'policy link must identify same plan',
  policy,
  'link.plan_id !== value.plan_id',
  'false',
  core,
  'policy source and identity guards each stop evidence',
);
add(
  'P20',
  'policy order is exact',
  policy,
  'JSON.stringify(ids) !==\n      JSON.stringify(normalized.map((p) => p.policy_id))',
  'false',
  core,
  'policy IDs, URLs and fragment IDs',
);
add(
  'P21',
  'policy authority URL prefix checked',
  policy,
  '!path.startsWith(prefix)',
  'false',
  core,
  'policy source and identity guards each stop evidence',
);
add(
  'P22',
  'policy prefix alone is not a document',
  policy,
  'path === prefix',
  'false',
  core,
  'policy source and identity guards each stop evidence',
);
add(
  'P23',
  'non-ready may not contain evidence',
  policy,
  '\n      value.policies.length ||',
  '\n      false ||',
  core,
  'non-ready',
);
add(
  'P24',
  'review cannot predate policy capture',
  policy,
  'checked < s.captured_at.slice(0, 10)',
  'false',
  core,
  'policy source and identity guards each stop evidence',
);
add(
  'P25',
  'exact read delay',
  'src/features/programs/useProgramDemoLoad.ts',
  ': 300,',
  ': 301,',
  demo,
  'the normal read',
);
add(
  'P26',
  'unmount cancels timer',
  'src/features/programs/useProgramDemoLoad.ts',
  'clearTimeout(timer);',
  'void timer;',
  demo,
  'forever schedules nothing',
);
add(
  'P27',
  'scenario and speed remount session',
  'src/pages/ProgramsDemoPage.tsx',
  'key={`${options.scenario}:${options.speed}`}',
  'key="fixed"',
  demo,
  'scenario and speed changes reset',
);
add(
  'P28',
  'generated plan field type guarded',
  'src/api/programs.ts',
  'source_title: string;',
  'source_title: number;',
  null,
  'src/api/programs.types.test.ts',
  'types',
);
add(
  'P29',
  'generated nested policy source guarded',
  'src/api/programs.ts',
  'page_title: string;',
  'page_title: number;',
  null,
  'src/api/programs.types.test.ts',
  'types',
);
add(
  'P30',
  'all_of requires every group',
  rules,
  "'以下都要'",
  "'任选其中一组'",
  rulesTest,
  'all seven program kinds',
);
add(
  'P31',
  'any_of allows a choice',
  rules,
  "'任选其中一组'",
  "'以下都要'",
  rulesTest,
  'all seven program kinds',
);
add(
  'P32',
  'selection explains that not every course is required',
  rules,
  "[...minima, '不是每门都要修'].join('，')",
  "minima.join('，')",
  rulesTest,
  'all seven program kinds',
);
add(
  'P33',
  'optional groups show their condition',
  rules,
  "node.kind === 'optional' && (",
  'false && (',
  rulesTest,
  'all seven program kinds',
);
add(
  'P34',
  'exclusions list the excluded courses',
  rules,
  '<CourseLinks codes={node.excluded_course_codes} />',
  '<CourseLinks codes={node.course_codes} />',
  rulesTest,
  'all seven program kinds',
);
add(
  'P35',
  'every branch is shown',
  rules,
  'node.children.map(',
  'node.children.slice(0, 1).map(',
  rulesTest,
  'all seven program kinds',
);
add(
  'P36',
  'plan cards skip choices',
  ui,
  "return node.kind === 'all_of' ? node.children.flatMap(requiredCodes) : [];",
  'return node.children.flatMap(requiredCodes);',
  view,
  'only lists mandatory courses through all_of',
);
add(
  'P37',
  'plan cards include nested mandatory courses',
  ui,
  'node.children.flatMap(requiredCodes)',
  "node.children.flatMap((c) => (c.kind === 'course' ? [c.course_code!] : []))",
  view,
  'only lists mandatory courses through all_of',
);
add(
  'P38',
  'choosing a card moves focus to the picker',
  ui,
  'picker.current?.focus({ preventScroll: true });',
  '',
  view,
  'hands focus to the picker',
);
add(
  'P39',
  'a card selects its own plan',
  ui,
  'props.onSelectPlan(p.plan_id);',
  'props.onSelectPlan(plans[0]!.plan_id);',
  'src/pages/ProgramsRoute.test.tsx',
  'choosing a card selects the same plan',
);
add(
  'P40',
  'landing lists only projects with plans',
  'src/models/landing.ts',
  'rows.filter((p) => p.plan_count > 0)',
  'rows',
  'src/features/search-landing/SearchLanding.test.tsx',
  'omits projects with no plans',
);
add(
  'P41',
  'shared plan links accept Connect',
  'src/models/programLinks.ts',
  "'bridge', 'connect'] as const",
  "'bridge'] as const",
  'src/models/programLinks.test.ts',
  'reads the eight keys',
);
add(
  'P42',
  'plan pages accept Connect',
  'src/models/programGuard.ts',
  "'bridge', 'connect'])",
  "'bridge'])",
  view,
  'only lists mandatory courses through all_of',
);
add(
  'P43',
  'plan cards explain what the mandatory list covers',
  ui,
  '<Line kind="note">\n                下面只列每个人都要修的课；要选的课、学分和例外情况，点开方案再看。\n              </Line>',
  '',
  view,
  'only lists mandatory courses through all_of',
);
if (import.meta.main !== false) runSuite('programs-mutations', cases);
