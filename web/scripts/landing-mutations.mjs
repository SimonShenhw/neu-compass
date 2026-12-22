// R3d: named mutations of the search landing, what it reads and its demo.
import { runSuite } from './mutation-runner.mjs';

export const cases = [];
function add(label, file, from, to, test, expected, mode) {
  cases.push({
    id: 'L' + String(cases.length + 1).padStart(2, '0'),
    label,
    file,
    changes: [[from, to]],
    test,
    expected,
    mode,
  });
}
const model = 'src/models/landing.ts',
  ui = 'src/features/search-landing/SearchLanding.tsx',
  core = 'src/models/landing.test.ts',
  view = 'src/features/search-landing/SearchLanding.test.tsx',
  demo = 'src/pages/SearchLandingDemoPage.test.tsx';
add(
  'only semester one',
  model,
  'group.semester !== 1',
  'group.semester < 1',
  core,
  'semester1 reference',
);
add(
  'core or foundation only',
  model,
  "c.requirement_type === 'foundation'",
  "c.requirement_type === 'elective_pool'",
  core,
  'semester1 reference',
);
add(
  'later semester-one groups still searched',
  model,
  'if (pick) return pick;',
  'return pick ?? null;',
  core,
  'semester1 reference',
);
add(
  'featured program order',
  model,
  "['aai-ms', 'cs-ms', 'ds-ms']",
  "['cs-ms', 'aai-ms', 'ds-ms']",
  view,
  'landing golden',
);
add(
  'featured program must be listed',
  model,
  'rows.some((p) => p.program_id === id)',
  'true',
  view,
  'landing golden aai-not-listed',
);
add(
  'curriculum prefix wins',
  model,
  'prefix: c.data.prefix',
  'prefix: rows.find(p => p.program_id === id)!.prefix',
  view,
  'landing golden cs-curriculum-text-edge',
);
add(
  'empty interview is missing',
  model,
  '!row.interview_summary',
  'row.interview_summary === null',
  core,
  'Co-op lock reference',
);
add(
  'zero level never locks',
  model,
  'row.visibility_level === 1',
  'row.visibility_level <= 1',
  core,
  'Co-op lock reference',
);
add(
  'only first two Co-op rows inspected',
  'src/models/coopPreview.ts',
  'value.slice(0, 2)',
  'value.slice(0, 3)',
  core,
  'Co-op preview defaults optional strings',
);
add(
  'plain failures are transient via adapter',
  'src/api/load.ts',
  'isTransientError(new ApiError(failure.status, failure))',
  'isTransientError(failure)',
  core,
  'transient reference',
);
add(
  'definite failures do not retry',
  'src/api/load.ts',
  'isTransientError(new ApiError(failure.status, failure))',
  'failure.status >= 400',
  core,
  'transient reference',
);
add(
  'all temporary statuses included',
  'src/api/load.ts',
  'isTransientError(new ApiError(failure.status, failure))',
  'failure.status === 503',
  core,
  'transient reference',
);
add(
  'starters wait for every relevant curriculum',
  model,
  "const starters = entries.some((e) => e.load.status === 'loading')",
  'const starters = false',
  view,
  'loading',
);
add(
  'missing curriculum stays loading',
  model,
  'curricula[id]! : loading',
  "curricula[id]! : { status: 'ready' as const, data: null }",
  view,
  'a missing required curriculum',
);
add(
  'program failure ignores dependent pending',
  model,
  "entries.some((e) => e.load.status === 'loading');",
  "Object.values(curricula).some(e => e.status === 'loading');",
  view,
  'definite failure',
);
add(
  'one retry notice for multiple failures',
  ui,
  '部分内容暂时没加载出来。',
  '部分内容暂时没加载出来。部分内容暂时没加载出来。',
  view,
  'a missing required curriculum',
);
add(
  'sample asks its own words',
  ui,
  'props.onAsk(q)',
  'props.onAsk(SAMPLE_QUESTIONS[0])',
  view,
  'each landing button',
);
add(
  'any existing turn hides landing',
  model,
  'turns.length === 0',
  "turns.every(t => t.text === '')",
  core,
  'landing visibility',
);
add(
  'conversation receives focus',
  'src/features/search-landing/LandingDemoConversation.tsx',
  'if (hasConversation) region.current?.focus({ preventScroll: true });',
  'if (false) region.current?.focus({ preventScroll: true });',
  demo,
  'sample',
);
add(
  'read source delay remains 300ms',
  'src/features/search-landing/useLandingDemo.ts',
  'later(300, () => {',
  'later(301, () => {',
  demo,
  'demo sources release',
);
add(
  'unmount cancels every read timer',
  'src/features/search-landing/useLandingDemo.ts',
  'for (const timer of timers) clearTimeout(timer);',
  'for (const timer of []) clearTimeout(timer);',
  demo,
  'slow multiplies',
);
add(
  'scenario changes rebuild the session',
  'src/pages/SearchLandingDemoPage.tsx',
  'key={`${options.scenario}:${options.speed}:${replay}`}',
  'key={replay}',
  demo,
  'scenario and speed changes',
);
add(
  'program duplicate IDs invalid',
  'src/models/programs.ts',
  'new Set(rows.map((r) => r.program_id)).size === rows.length',
  'true',
  core,
  'program list rejects duplicate IDs',
);
add(
  'curriculum identity checked',
  'src/models/programs.ts',
  'value.program_id !== programId',
  'false',
  core,
  'curriculum checks every',
);
add(
  'semester has upper bound eight',
  'src/models/programs.ts',
  'integer(v.semester, 1, 8)',
  'integer(v.semester, 1, 9)',
  core,
  'curriculum checks every',
);
add(
  'course IDs cannot be empty',
  'src/models/programs.ts',
  "v.course_id === ''",
  'false',
  core,
  'curriculum checks every',
);
add(
  'plain text drops CR only',
  model,
  "text.replaceAll('\\r', '')",
  'text',
  core,
  'landing plain text',
);
add(
  'compile-time scalar schema drift',
  'src/api/programs.ts',
  'plan_count: number;',
  'plan_count: boolean;',
  null,
  'src/api/programs.types.test.ts',
  'types',
);
add(
  'compile-time nested course drift',
  'src/api/programs.ts',
  'primary_name: string;',
  'primary_name: number;',
  null,
  'src/api/programs.types.test.ts',
  'types',
);
if (import.meta.main !== false) runSuite('landing-mutations', cases);
