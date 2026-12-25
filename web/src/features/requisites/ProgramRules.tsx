import { Fragment, useContext } from 'react';
import { Link } from 'react-router-dom';
import type { ProgramNode } from '../../api/requisites';
import { OfferTag } from '../../components/OfferTag';
import {
  groupOf,
  lastLabel,
  namedCodes,
  offerFor,
  offerText,
  openPool,
  termLabel,
  type PlanSchedule,
} from '../../models/classSchedule';
import { coursePath } from '../../models/coursePath';
import { PanelContext } from './PanelPrimitives';
import styles from './ProgramRules.module.css';

// `note`: a few words after a code, or null for none.
export function CourseLinks({
  codes,
  note,
}: {
  codes: string[];
  note?: (code: string) => string | null;
}) {
  return codes.map((code, i) => {
    const words = note?.(code);
    return (
      <Fragment key={i}>
        {i > 0 && '、'}
        <Link className={styles.code} to={coursePath(code)}>
          {code}
        </Link>
        {words && <small className={styles.mark}>{words}</small>}
      </Fragment>
    );
  });
}

// With a class schedule (the program page only) a selection's candidates are grouped by where they have classes.
interface Scheduled {
  schedule?: PlanSchedule | null | undefined;
}
const WITH_CLASSES = [
  ['boston', '波士顿有班'],
  ['online', '线上有班、波士顿没有'],
] as const;
const WITHOUT = [
  ['elsewhere', '只在别的校区有班'],
  ['arranged', '单独安排（论文、项目、独立研究这类）'],
  ['none', '课表上没有'],
  // The API covers every code a plan names; should one be missing, it is still a candidate and must not vanish.
  [null, '没有课表数据'],
] as const;
const AREA_MARKS = {
  boston: null,
  online: '（线上）',
  elsewhere: '（别的校区）',
  arranged: '（单独安排）',
  none: '（没有班）',
};
function groupIn(schedule: PlanSchedule, code: string) {
  const offer = offerFor(schedule, code);
  return offer && groupOf(offer);
}

function OfferLists({
  codes,
  schedule,
}: {
  codes: string[];
  schedule: PlanSchedule;
}) {
  return WITH_CLASSES.map(([group, label]) => {
    const own = codes.filter((code) => groupIn(schedule, code) === group);
    return (
      own.length > 0 && (
        <li key={group}>
          {label}（{own.length} 门）
          <ul className={styles.offers}>
            {own.map((code) => (
              <li key={code}>
                <CourseLinks codes={[code]} />{' '}
                {offerFor(schedule, code)?.title ?? '各班题目不同'}
              </li>
            ))}
          </ul>
        </li>
      )
    );
  });
}

function Candidates({
  codes,
  schedule,
}: {
  codes: string[];
  schedule: PlanSchedule;
}) {
  // When it last ran tells a student whether waiting a term may help.
  const last = (code: string) => {
    const term = offerFor(schedule, code)?.last;
    if (term) return `（上次 ${lastLabel(term)}）`;
    const since = schedule.past_since;
    return since && `（从 ${termLabel(since)}起都没有）`;
  };
  return (
    <ul>
      <OfferLists codes={codes} schedule={schedule} />
      {WITHOUT.map(([group, label]) => {
        const own = codes.filter((code) => groupIn(schedule, code) === group);
        return (
          own.length > 0 && (
            <li key={label}>
              {label}：
              <CourseLinks
                codes={own}
                {...(group === 'none' && { note: last })}
              />
            </li>
          )
        );
      })}
    </ul>
  );
}

function OpenPool({
  node,
  schedule,
  named,
}: {
  node: ProgramNode;
  schedule: PlanSchedule;
  named: readonly string[];
}) {
  const codes = openPool(schedule, node, named);
  const counts = WITH_CLASSES.map(([group, label]) => ({
    label,
    count: codes.filter((code) => groupIn(schedule, code) === group).length,
  })).filter(({ count }) => count > 0);
  if (counts.length === 0) return null;
  return (
    <li>
      <details>
        <summary>
          没点名、按科目或编号能选的，{termLabel(schedule.term)}：
          {counts.map(({ label, count }) => `${label} ${count} 门`).join('；')}
        </summary>
        <ul>
          <OfferLists codes={codes} schedule={schedule} />
        </ul>
      </details>
    </li>
  );
}

// `named`: the codes the whole plan names, not only this node.
interface RuleProps extends Scheduled {
  node: ProgramNode;
  named: readonly string[];
}
function Selection({ node, schedule, named }: RuleProps) {
  const areaMark = (code: string) => {
    const group = schedule && groupIn(schedule, code);
    return group ? AREA_MARKS[group] : null;
  };
  const minima: string[] = [];
  if (node.min_courses) minima.push(`至少 ${node.min_courses} 门`);
  if (node.min_credits) minima.push(`至少 ${node.min_credits} 学分`);
  if (node.min_areas) minima.push(`至少 ${node.min_areas} 个领域`);
  return (
    <>
      从下面选：{[...minima, '不是每门都要修'].join('，')}（{node.label}）
      <ul>
        {node.course_codes.length > 0 && (
          <li>
            候选：
            {schedule ? (
              <Candidates codes={node.course_codes} schedule={schedule} />
            ) : (
              <CourseLinks codes={node.course_codes} />
            )}
          </li>
        )}
        {node.subject_codes.length > 0 && (
          <li>
            科目前缀：{node.subject_codes.join('、')}
            （仍需核实级别、先修与开课）
          </li>
        )}
        {node.course_ranges.map((range, i) => (
          <li key={i}>
            编号范围：{range.start}–{range.end}
            （不证明每个编号都有课程或当前开课）
          </li>
        ))}
        {schedule && <OpenPool node={node} schedule={schedule} named={named} />}
        {node.excluded_course_codes.length > 0 && (
          <li>
            排除：
            <CourseLinks codes={node.excluded_course_codes} />
          </li>
        )}
        {Object.entries(node.areas).map(([name, codes]) => (
          <li key={name}>
            领域 {name}：<CourseLinks codes={codes} note={areaMark} />
          </li>
        ))}
      </ul>
    </>
  );
}

function Rule({ node, schedule, named }: RuleProps) {
  switch (node.kind) {
    case 'course': {
      const offer = schedule && offerFor(schedule, node.course_code!);
      return (
        <>
          <CourseLinks codes={[node.course_code!]} />：{node.label}
          {offer && (
            <>
              {' '}
              <OfferTag>{offerText(offer)}</OfferTag>
            </>
          )}
        </>
      );
    }
    case 'condition':
      return <>条件（要自己核实）：{node.label}</>;
    case 'unmodeled':
      return <>本站没有收录：{node.label}</>;
    case 'select':
      return <Selection node={node} schedule={schedule} named={named} />;
    default:
      return (
        <>
          {node.kind === 'all_of'
            ? '以下都要'
            : node.kind === 'any_of'
              ? '任选其中一组'
              : '可选'}
          ：{node.label}
          {node.kind === 'optional' && (
            <>（满足这个条件才算：{node.activate_when}）</>
          )}
          <ul>
            {node.children.map((child, i) => (
              <li key={i}>
                <Rule node={child} schedule={schedule} named={named} />
              </li>
            ))}
          </ul>
        </>
      );
  }
}

export function ProgramRules({
  node,
  schedule,
}: { node: ProgramNode } & Scheduled) {
  const { part, depth } = useContext(PanelContext);
  const named = schedule ? namedCodes(node) : [];
  return (
    <ul
      className={styles.rules}
      data-kind="text"
      data-part={part}
      data-depth={depth}
    >
      <li>
        <Rule node={node} schedule={schedule} named={named} />
      </li>
    </ul>
  );
}
