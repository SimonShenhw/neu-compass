import { Fragment, useContext } from 'react';
import { Link } from 'react-router-dom';
import type { ProgramNode } from '../../api/requisites';
import { coursePath } from '../../models/coursePath';
import { PanelContext } from './PanelPrimitives';
import styles from './ProgramRules.module.css';

export function CourseLinks({ codes }: { codes: string[] }) {
  return codes.map((code, i) => (
    <Fragment key={i}>
      {i > 0 && '、'}
      <Link className={styles.code} to={coursePath(code)}>
        {code}
      </Link>
    </Fragment>
  ));
}

function Selection({ node }: { node: ProgramNode }) {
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
            <CourseLinks codes={node.course_codes} />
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
        {node.excluded_course_codes.length > 0 && (
          <li>
            排除：
            <CourseLinks codes={node.excluded_course_codes} />
          </li>
        )}
        {Object.entries(node.areas).map(([name, codes]) => (
          <li key={name}>
            领域 {name}：<CourseLinks codes={codes} />
          </li>
        ))}
      </ul>
    </>
  );
}

function Rule({ node }: { node: ProgramNode }) {
  switch (node.kind) {
    case 'course':
      return (
        <>
          <CourseLinks codes={[node.course_code!]} />：{node.label}
        </>
      );
    case 'condition':
      return <>条件（要自己核实）：{node.label}</>;
    case 'unmodeled':
      return <>本站没有收录：{node.label}</>;
    case 'select':
      return <Selection node={node} />;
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
                <Rule node={child} />
              </li>
            ))}
          </ul>
        </>
      );
  }
}

export function ProgramRules({ node }: { node: ProgramNode }) {
  const { part, depth } = useContext(PanelContext);
  return (
    <ul
      className={styles.rules}
      data-kind="text"
      data-part={part}
      data-depth={depth}
    >
      <li>
        <Rule node={node} />
      </li>
    </ul>
  );
}
