import type { ProgramSummary, ProgramCurriculum } from '../api/programs';
import { boundedText, integer, list, object, string } from './searchGuard';

type Parsed<T> = { kind: 'ok'; data: T } | { kind: 'invalid' };
const invalid = { kind: 'invalid' } as const;
const nullableText = (v: unknown): v is string | null | undefined =>
  v == null || string(v);

export function parseProgramList(value: unknown): Parsed<ProgramSummary[]> {
  const rows = list(
    value,
    (v): v is ProgramSummary =>
      object(v) &&
      boundedText(v.program_id, 1, 64) &&
      string(v.prefix) &&
      string(v.full_name) &&
      integer(v.plan_count),
  );
  return rows && new Set(rows.map((r) => r.program_id)).size === rows.length
    ? { kind: 'ok', data: rows }
    : invalid;
}
export function parseCurriculum(
  value: unknown,
  programId: string,
): Parsed<ProgramCurriculum> {
  if (
    !object(value) ||
    value.program_id !== programId ||
    !string(value.prefix) ||
    !string(value.full_name) ||
    !nullableText(value.notes) ||
    !Array.isArray(value.plans) ||
    typeof value.plan_schema_available !== 'boolean'
  )
    return invalid;
  return {
    kind: 'ok',
    data: {
      program_id: programId,
      prefix: value.prefix,
      full_name: value.full_name,
      notes: value.notes ?? null,
      plans: value.plans,
      plan_schema_available: value.plan_schema_available,
      class_schedule: value.class_schedule,
    },
  };
}
