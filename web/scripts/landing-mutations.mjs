// R3d: named mutations of the search landing, what it reads and its demo.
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
const model = 'src/models/landing.ts',
  ui = 'src/features/search-landing/SearchLanding.tsx',
  core = 'src/models/landing.test.ts',
  view = 'src/features/search-landing/SearchLanding.test.tsx',
  demo = 'src/pages/SearchLandingDemoPage.test.tsx';
add(
  'L07',
  'empty interview is missing',
  model,
  '!row.interview_summary',
  'row.interview_summary === null',
  core,
  'Co-op lock reference',
);
add(
  'L08',
  'zero level never locks',
  model,
  'row.visibility_level === 1',
  'row.visibility_level <= 1',
  core,
  'Co-op lock reference',
);
add(
  'L09',
  'only first two Co-op rows inspected',
  'src/models/coopPreview.ts',
  'value.slice(0, 2)',
  'value.slice(0, 3)',
  core,
  'Co-op preview defaults optional strings',
);
add(
  'L10',
  'plain failures are transient via adapter',
  'src/api/load.ts',
  'isTransientError(new ApiError(failure.status, failure))',
  'isTransientError(failure)',
  core,
  'transient reference',
);
add(
  'L11',
  'definite failures do not retry',
  'src/api/load.ts',
  'isTransientError(new ApiError(failure.status, failure))',
  'failure.status >= 400',
  core,
  'transient reference',
);
add(
  'L12',
  'all temporary statuses included',
  'src/api/load.ts',
  'isTransientError(new ApiError(failure.status, failure))',
  'failure.status === 503',
  core,
  'transient reference',
);
add(
  'L16',
  'one retry notice for multiple failures',
  ui,
  '部分内容暂时没加载出来。',
  '部分内容暂时没加载出来。部分内容暂时没加载出来。',
  view,
  'failures and pending coexist once',
);
add(
  'L17',
  'sample asks its own words',
  ui,
  'props.onAsk(q)',
  'props.onAsk(SAMPLE_QUESTIONS[0])',
  view,
  'each landing button',
);
add(
  'L18',
  'any existing turn hides landing',
  model,
  'turns.length === 0',
  "turns.every(t => t.text === '')",
  core,
  'landing visibility',
);
add(
  'L19',
  'conversation receives focus',
  'src/features/search-landing/LandingDemoConversation.tsx',
  'if (hasConversation) region.current?.focus({ preventScroll: true });',
  'if (false) region.current?.focus({ preventScroll: true });',
  demo,
  'sample',
);
add(
  'L20',
  'read source delay remains 300ms',
  'src/features/search-landing/useLandingDemo.ts',
  'later(300, () => {',
  'later(301, () => {',
  demo,
  'demo sources release',
);
add(
  'L21',
  'unmount cancels every read timer',
  'src/features/search-landing/useLandingDemo.ts',
  'for (const timer of timers) clearTimeout(timer);',
  'for (const timer of []) clearTimeout(timer);',
  demo,
  'slow multiplies',
);
add(
  'L22',
  'scenario changes rebuild the session',
  'src/pages/SearchLandingDemoPage.tsx',
  'key={`${options.scenario}:${options.speed}:${replay}`}',
  'key={replay}',
  demo,
  'scenario and speed changes',
);
add(
  'L23',
  'program duplicate IDs invalid',
  'src/models/programs.ts',
  'new Set(rows.map((r) => r.program_id)).size === rows.length',
  'true',
  core,
  'program list rejects duplicate IDs',
);
add(
  'L24',
  'curriculum identity checked',
  'src/models/programs.ts',
  'value.program_id !== programId',
  'false',
  core,
  'curriculum checks required project fields',
);
add(
  'L27',
  'plain text drops CR only',
  model,
  "text.replaceAll('\\r', '')",
  'text',
  core,
  'landing plain text',
);
add(
  'L28',
  'compile-time scalar schema drift',
  'src/api/programs.ts',
  'plan_count: number;',
  'plan_count: boolean;',
  null,
  'src/api/programs.types.test.ts',
  'types',
);
if (import.meta.main !== false) runSuite('landing-mutations', cases);
