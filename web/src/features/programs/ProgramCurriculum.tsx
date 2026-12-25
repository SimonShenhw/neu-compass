import { ArrowLeft } from 'lucide-react';
import { useRef, type ReactNode, type Ref } from 'react';
import type { Load } from '../../api/load';
import type { ProgramNode } from '../../api/requisites';
import { Button } from '../../components/Button';
import { Select } from '../../components/Select';
import {
  dayLabel,
  parsePlanSchedule,
  termLabel,
} from '../../models/classSchedule';
import { parseCurriculum } from '../../models/programs';
import { availablePlans } from '../../models/programPlans';
import { hash } from '../../models/programGuard';
import { oneLine } from '../../models/courseDetailFormat';
import { CourseLinks, ProgramRules } from '../requisites/ProgramRules';
import {
  apiErrorMessage,
  collapseSpace,
  PLAN_LABEL,
  PLAN_PLACEHOLDER,
  PROGRAM_INTRO,
  scopeLabel,
  shareUrl,
} from '../../models/programFormat';
import { Disclosure, Line, SourceLink } from './ProgramParts';
import { ProgramPolicies } from './ProgramPolicies';
import styles from './Programs.module.css';

export interface ProgramCurriculumProps {
  programId: string;
  curriculum: Load;
  planRevisions: Readonly<Record<string, string>>;
  selectedPlanId: string | null;
  onSelectPlan: (planId: string | null) => void;
  planRevised: boolean;
  policies: Load | null;
  publicBaseUrl: string;
  onBack: () => void;
  onRefresh: () => void;
  // R4b: the course draft for the selected plan, shown as given right after that plan's block (R4a spec 6.9);
  // nothing when no plan is selected or none is passed.
  draft?: ReactNode;
  // R4c: the selected plan's block, which goes with the draft, and the plan selector, which goes when no plan is left to
  // offer or the curriculum goes; the page hands focus on when one goes with focus in it.
  planRef?: Ref<HTMLElement>;
  selectRef?: Ref<HTMLDivElement>;
  ref?: Ref<HTMLElement>;
}
function requiredCodes(node: ProgramNode): string[] {
  if (node.kind === 'course') return [node.course_code!];
  return node.kind === 'all_of' ? node.children.flatMap(requiredCodes) : [];
}

// The refs come out first: the React Compiler takes a prop named like a ref for one, and every later props.x for
// reading it during render.
function CurriculumBody({
  planRef,
  selectRef,
  ...props
}: ProgramCurriculumProps) {
  const picker = useRef<HTMLButtonElement>(null);
  const { curriculum, programId } = props;
  if (curriculum.status === 'loading')
    return <p role="status">正在加载项目方案…</p>;
  if (curriculum.status === 'failed')
    return (
      <Line kind="warning">
        {curriculum.failure.status === 404
          ? '找不到这个培养方案，可能已经下线。'
          : `无法加载项目方案。${apiErrorMessage(curriculum.failure)}`}
      </Line>
    );
  const parsed = parseCurriculum(curriculum.data, programId);
  if (parsed.kind === 'invalid')
    return <Line kind="warning">项目方案的格式不对，没有显示。</Line>;
  const data = parsed.data;
  const { plans, notes } = availablePlans(data.plans, programId);
  const plan = plans.find((p) => p.plan_id === props.selectedPlanId);
  const schedule = plan ? parsePlanSchedule(data.class_schedule) : null;
  const revision =
    plan && Object.hasOwn(props.planRevisions, plan.plan_id)
      ? props.planRevisions[plan.plan_id]
      : undefined;
  const share =
    plan?.review_status === 'source_checked' && hash(revision)
      ? { ...plan, plan_content_sha256: revision }
      : null;
  return (
    <>
      <header data-kind="header" className={styles.header}>
        <h2 data-prefix>{oneLine(data.prefix)}</h2>
        <p data-name>{oneLine(data.full_name)}</p>
      </header>
      {props.planRevised && (
        <Line kind="info">
          这个项目的版本化方案有更新，之前选的目录版本与路径已清除，请重新选择。
        </Line>
      )}
      {notes.map((n, i) => (
        <Line kind="note" key={i}>
          {n}
        </Line>
      ))}
      {plans.length === 0 ? (
        <Line kind="note">本站还没有收录这个项目的官方方案。</Line>
      ) : (
        <>
          <div data-kind="select" ref={selectRef}>
            <Select
              ref={picker}
              label={PLAN_LABEL}
              value={plan?.plan_id ?? '__none__'}
              onChange={(id) =>
                props.onSelectPlan(id === '__none__' ? null : id)
              }
              options={[
                { value: '__none__', label: PLAN_PLACEHOLDER },
                ...plans.map((p) => ({
                  value: p.plan_id,
                  label: scopeLabel(p),
                })),
              ]}
            />
          </div>
          {!plan && (
            <>
              <Line kind="note">
                下面只列每个人都要修的课；要选的课、学分和例外情况，点开方案再看。
              </Line>
              <div className={styles.cards}>
                {plans.map((p) => {
                  const label = scopeLabel(p);
                  const codes = [...new Set(requiredCodes(p.requirements))];
                  return (
                    <article key={p.plan_id} className={styles.card}>
                      <h3>{label}</h3>
                      <p>
                        必修：
                        {codes.length ? (
                          <CourseLinks codes={codes} />
                        ) : (
                          '方案中未单独列出'
                        )}
                      </p>
                      <Button
                        aria-label={`看这份方案（${label}）`}
                        onClick={() => {
                          picker.current?.focus({ preventScroll: true });
                          props.onSelectPlan(p.plan_id);
                        }}
                      >
                        看这份方案
                      </Button>
                    </article>
                  );
                })}
              </div>
            </>
          )}
        </>
      )}
      {plan && (
        <section
          key={plan.plan_id}
          ref={planRef}
          className={styles.plan}
          aria-label="已选方案的版本化规则"
        >
          <h2 data-kind="note">
            {scopeLabel({
              ...plan,
              concentration:
                plan.concentration === null
                  ? null
                  : collapseSpace(plan.concentration),
            })}
          </h2>
          <Line kind="note">
            入学年份／Spring-Fall
            学期需另行确认；此处只展示规则，不判断注册或毕业资格。
          </Line>
          <Line kind="note">{`${plan.coverage === 'partial' ? '仅规则片段，不是完整培养方案' : '完整性由导入方声明，仍非个人资格审核'} · ${plan.review_status === 'source_checked' ? '来源片段已对照' : '尚未完成来源对照'}`}</Line>
          <Line>{plan.notes}</Line>
          {schedule && (
            <Line kind="note">
              {`${termLabel(schedule.term)}课表${schedule.ended ? '（这学期已经结束）' : ''}：每组候选按波士顿校区有没有班分好了。课表是 ${dayLabel(schedule.checked_on)}查的：有班不等于选得上，没有也不等于停开；空位和任课老师看`}
              <SourceLink href={schedule.source_url}>官方课表</SourceLink>。
            </Line>
          )}
          <ProgramRules node={plan.requirements} schedule={schedule} />
          <SourceLink href={plan.source_url}>官方目录来源</SourceLink>
          <Line kind="note">{`来源版次 ${plan.source_catalog_year} · 摘录日期 ${plan.captured_on} · 不证明当前班次开课`}</Line>
          {plan.source_html_sha256 !== null && (
            <Line>{`来源 HTML 字节摘要：${plan.source_html_sha256}（不证明来源真实或个人适用性）`}</Line>
          )}
          {plan.checked_by !== null && plan.checked_on !== null && (
            <Line>{`对照记录：${plan.checked_by} · ${plan.checked_on}`}</Line>
          )}
          <Disclosure title="来源摘录（非完整页面存档）">
            <Line>{plan.source_excerpt}</Line>
          </Disclosure>
          <ProgramPolicies
            plan={plan}
            revision={revision}
            policies={props.policies}
          />
        </section>
      )}
      {plan && props.draft}
      <Disclosure title="分享这个培养方案">
        <Line kind="share_url">
          {shareUrl(props.publicBaseUrl, programId, share)}
        </Line>
        <Line kind="note">
          {share
            ? '链接定位已选方案的完整范围和当前内容版本；不是个人适用性或资格证明。'
            : '这里只分享项目入口，不携带方案年度／路径；对方仍需明确选择版本。'}
        </Line>
      </Disclosure>
    </>
  );
}
export function ProgramCurriculum({ ref, ...props }: ProgramCurriculumProps) {
  return (
    <section
      ref={ref}
      tabIndex={-1}
      className={styles.page}
      aria-label="项目方案"
    >
      <Line kind="note">{PROGRAM_INTRO}</Line>
      <div className={styles.actions}>
        <Button
          data-kind="button"
          data-action="back"
          onClick={() => props.onBack()}
        >
          <ArrowLeft aria-hidden="true" />
          所有培养方案
        </Button>
        <Button
          data-kind="button"
          data-action="refresh"
          onClick={() => props.onRefresh()}
        >
          刷新方案及政策证据
        </Button>
      </div>
      <CurriculumBody {...props} />
    </section>
  );
}
