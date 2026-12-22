import { expectTypeOf, it } from 'vitest';
import type {
  ProgramSummary,
  ProgramCurriculum,
  ProgramPlanDoc,
  PolicyScope,
  PolicyLink,
  PolicyFragment,
  PolicyEvidence,
  ProgramPolicyView,
} from './programs';
import type { Schemas } from './types';
import type { Misfits } from '../test/misfits';

it('program view types stay compatible with generated API fields for lists and projects', () => {
  expectTypeOf<
    Misfits<ProgramSummary, Schemas['ProgramSummaryOut']>
  >().toBeNever();
  expectTypeOf<
    Misfits<ProgramCurriculum, Schemas['ProgramCurriculumOut']>
  >().toBeNever();
});

it('plan and policy consumption types match every generated nested contract', () => {
  expectTypeOf<Misfits<ProgramPlanDoc, Schemas['ProgramPlan']>>().toBeNever();
  expectTypeOf<Misfits<PolicyScope, Schemas['PolicyScope']>>().toBeNever();
  expectTypeOf<Misfits<PolicyLink, Schemas['PlanPolicyLink']>>().toBeNever();
  expectTypeOf<
    Misfits<PolicyFragment, Schemas['PolicyFragmentOut']>
  >().toBeNever();
  expectTypeOf<
    Misfits<PolicyEvidence, Schemas['PolicyEvidenceOut']>
  >().toBeNever();
  expectTypeOf<
    Misfits<PolicyEvidence['source'], Schemas['SourceCapture']>
  >().toBeNever();
  expectTypeOf<
    Misfits<ProgramPolicyView, Schemas['ProgramPolicyView']>
  >().toBeNever();
});
