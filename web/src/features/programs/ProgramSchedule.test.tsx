import { render as renderPlain, screen } from '@testing-library/react';
import { expect, it } from 'vitest';
import { offer, past, planSchedule } from '../../test/classScheduleData';
import { renderWithRouter as render } from '../../test/renderWithRouter';
import { answerOf, draftProps, readDraftDom } from './draftTestUtils';
import { PlanDraft } from './PlanDraft';
import { ProgramCurriculum } from './ProgramCurriculum';
import { curriculumProps, edit } from './programTestUtils';

// A program with a selected plan of one required course, and the schedule its answer carries.
function program(class_schedule: unknown) {
  const props = curriculumProps('ds-plan-selected');
  if (props.curriculum.status !== 'ready') throw Error('fixture');
  edit(props.curriculum.data, 'plans.0.requirements', {
    kind: 'course',
    label: 'Programming 主课',
    course_code: 'CS 5010',
    children: [],
  });
  edit(props.curriculum.data, 'class_schedule', class_schedule);
  return props;
}
const schedule = (ended = false) =>
  planSchedule({ 'CS 5010': offer({ boston: 1 }) }, { ended });
const lead = () => screen.queryByText(/^2027 春季课表/);

it('the selected plan says which term’s schedule it is read against, when it was read and where the rest is', () => {
  const { container } = render(<ProgramCurriculum {...program(schedule())} />);
  expect(lead()!.textContent).toBe(
    '2027 春季课表：每组候选按波士顿校区有没有班分好了。课表是 2026 年 12 月 25 日查的：有班不等于选得上，没有也不等于停开；空位和任课老师看官方课表。',
  );
  expect(screen.getByRole('link', { name: '官方课表' })).toHaveAttribute(
    'href',
    'https://nubanner.neu.edu/StudentRegistrationSsb/ssb/term/termSelection?mode=search',
  );
  const rules = container.querySelector('ul[data-kind="text"]')!;
  expect(lead()!.nextElementSibling).toBe(rules);
  expect(rules).toHaveTextContent(/^CS 5010：Programming 主课 波士顿有班$/);
});
it('a term that is over is said to be', () => {
  render(<ProgramCurriculum {...program(schedule(true))} />);
  expect(lead()).toHaveTextContent(
    /^2027 春季课表（这学期已经结束）：每组候选/,
  );
});
it('each of the program’s plans reads the same schedule, not the first one only', () => {
  const props = program(schedule());
  if (props.curriculum.status !== 'ready') throw Error('fixture');
  const { plans } = props.curriculum.data as unknown as {
    plans: { plan_id: string; concentration: string | null }[];
  };
  plans.push({
    ...structuredClone(plans[0]!),
    plan_id: 'another-plan',
    concentration: 'Another',
  });
  const { container } = render(
    <ProgramCurriculum {...props} selectedPlanId="another-plan" />,
  );
  expect(container.querySelector('ul[data-kind="text"]')).toHaveTextContent(
    /^CS 5010：Programming 主课 波士顿有班$/,
  );
});
it('the plan cards never show the schedule', () => {
  const { container } = render(
    <ProgramCurriculum {...program(schedule())} selectedPlanId={null} />,
  );
  expect(container).toHaveTextContent('必修：CS 5010');
  expect(container).not.toHaveTextContent(/课表|有班/);
});
it.each([undefined, null, {}, { ...schedule(), courses: { 'CS 5010': 1 } }])(
  'without a usable schedule (%j) the plan reads as before',
  (value) => {
    const { container } = render(<ProgramCurriculum {...program(value)} />);
    expect(lead()).toBeNull();
    expect(container.querySelector('ul[data-kind="text"]')).toHaveTextContent(
      /^CS 5010：Programming 主课$/,
    );
  },
);

it('each course of the draft says what this term’s schedule has, and nothing else changes', () => {
  const answer = answerOf('draft-standard-mixed');
  const codes = (answer.courses as { code: string }[]).map((c) => c.code);
  const texts = (container: HTMLElement) =>
    readDraftDom(container).map((item) => item.text);
  const plain = renderPlain(
    <PlanDraft {...draftProps(undefined, { answer })} />,
  );
  const before = texts(plain.container);
  plain.unmount();
  const tags = new Map([
    [codes[0], ' 2027 春季：波士顿有班'],
    [codes[1], ' 2027 春季：课表上没有（上次 2026 夏季）'],
    [codes[2], ' 2027 春季：只在别的校区有班'],
  ]);
  answer.class_schedule = planSchedule({
    [codes[0]!]: offer({ boston: 1 }),
    [codes[1]!]: offer({ last: past('summer', 2026) }),
    [codes[2]!]: offer({ elsewhere: 2 }),
  });
  const { container, rerender } = renderPlain(
    <PlanDraft {...draftProps(undefined, { answer })} />,
  );
  const courses = readDraftDom(container).filter((i) => i.kind === 'course');
  expect(courses).toHaveLength(codes.length);
  const note =
    '有没有班照 2027 春季课表，2026 年 12 月 25 日查的；有班不等于选得上。';
  const after = texts(container);
  expect(after.filter((text) => text === note)).toHaveLength(1);
  expect(after.filter((text) => text !== note)).toEqual(
    before.map((text) => {
      const code = codes.find((c) => String(text).startsWith(`${c} · `));
      const isCourse = courses.some((c) =>
        String(c.text).startsWith(String(text)),
      );
      return isCourse ? `${String(text)}${tags.get(code) ?? ''}` : text;
    }),
  );
  rerender(
    <PlanDraft
      {...draftProps(undefined, {
        answer: { ...answer, courses: [], added: [] },
      })}
    />,
  );
  expect(texts(container)).toContain('已填 0/20 门（不区分已修与打算修）');
  expect(texts(container)).not.toContain(note);
  rerender(
    <PlanDraft
      {...draftProps(undefined, { answer: { ...answer, class_schedule: {} } })}
    />,
  );
  expect(texts(container)).toEqual(before);
});
