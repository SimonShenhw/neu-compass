import { isTransient } from '../api/load';
import type { Load } from '../api/load';
import type { ProgramCurriculum } from '../api/programs';
import type { Turn } from './chatTurn';
import { parseProgramList, parseCurriculum } from './programs';
import { parseCoopPreview } from './coopPreview';
import type { CoopPreview } from './coopPreview';

export const FEATURED_PROGRAM_IDS = ['aai-ms', 'cs-ms', 'ds-ms'] as const;
// A button asks exactly its own words, as someone would type them, so the conversation shows the question that was
// clicked. Each was put to the live API on 12-16 (POST /search, retrieval only): none was refused and the courses
// that came first fit the question. So were the two examples under them and the ask box's (AskBar's PLACEHOLDER).
// The first was the bare code then; since 12-19 it asks in Chinese, as a code alone gave the model no language to
// answer in (it answered a Chinese page in English). 中文：第一句原来只有课号，模型看不出该用哪种语言回答；
// 12-19 起改成中文问句。
// None says 入门 or 基础 with 课, so a program picked in the selector does not make one a first-semester question
// (api/routes/chat.py's _FOUNDATIONAL_INTENT_RE; tests/test_landing_samples.py). The offline demo plays
// fixtures/landing/chat-sample-<n>.json for the nth, recorded with the same words.
export const SAMPLE_QUESTIONS = [
  'CS 5800 讲什么？',
  '人工智能导论课',
  '数据库方向的课',
  '讲大语言模型的课',
] as const;
export const showLanding = (turns: readonly Turn[]) => turns.length === 0;
export function semester1Pick(
  curriculum: Pick<ProgramCurriculum, 'semesters'>,
) {
  for (const group of curriculum.semesters) {
    if (group.semester !== 1) continue;
    const pick = group.courses.find(
      (c) =>
        c.requirement_type === 'core' || c.requirement_type === 'foundation',
    );
    if (pick) return pick;
  }
  return null;
}
export function coopLock(row: CoopPreview): '面试细节' | '薪资区间' | null {
  if (
    row.visibility_level === 1 &&
    !row.interview_summary &&
    !row.technical_questions
  )
    return '面试细节';
  if (row.visibility_level === 2 && !row.salary_range_usd) return '薪资区间';
  return null;
}
export const landingText = (text: string) => text.replaceAll('\r', '');
const loading: Load = { status: 'loading' };
export function landingView(
  programs: Load,
  curricula: Readonly<Record<string, Load>>,
  coop: Load,
) {
  const parsed =
    programs.status === 'ready' ? parseProgramList(programs.data) : null;
  const rows = parsed?.kind === 'ok' ? parsed.data : [];
  const featured = FEATURED_PROGRAM_IDS.filter((id) =>
    rows.some((p) => p.program_id === id),
  );
  const entries = featured.map((id) => ({
    id,
    load: Object.hasOwn(curricula, id) ? curricula[id]! : loading,
  }));
  const pending =
    programs.status === 'loading' ||
    coop.status === 'loading' ||
    entries.some((e) => e.load.status === 'loading');
  const relevant = [programs, coop, ...entries.map((e) => e.load)];
  const transient = relevant.some(
    (l) => l.status === 'failed' && isTransient(l.failure),
  );
  const starters = entries.some((e) => e.load.status === 'loading')
    ? []
    : entries.flatMap(({ id, load }) => {
        const c =
          load.status === 'ready' ? parseCurriculum(load.data, id) : null;
        const pick = c?.kind === 'ok' ? semester1Pick(c.data) : null;
        return pick && c?.kind === 'ok'
          ? [{ programId: id, prefix: c.data.prefix, course: pick }]
          : [];
      });
  const preview = coop.status === 'ready' ? parseCoopPreview(coop.data) : null;
  return {
    programs: rows,
    starters,
    coop: preview?.kind === 'ok' ? preview.data : [],
    pending,
    transient,
  };
}
