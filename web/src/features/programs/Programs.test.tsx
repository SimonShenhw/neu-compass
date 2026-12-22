import { renderWithRouter as render } from '../../test/renderWithRouter';
import { screen, fireEvent, cleanup } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { describe, it, expect, vi } from 'vitest';
import { axe } from 'vitest-axe';
import { ProgramList } from './ProgramList';
import { ProgramCurriculum } from './ProgramCurriculum';
import {
  curriculumProps,
  edit,
  goldens,
  readProgramDom,
  renderGolden,
} from './programTestUtils';
import { programScenarios } from '../../fixtures/programsScenarios';
import { coursePath } from '../../models/coursePath';
import { PROGRAM_INTRO, PLAN_PLACEHOLDER } from '../../models/programFormat';

const cardNote =
  '下面只列每个人都要修的课；要选的课、学分和例外情况，点开方案再看。';

describe('program page actual DOM reference', () => {
  it.each(goldens)(
    '$name matches every visible item, nesting, option, action and URL',
    async (g) => {
      expect(programScenarios[g.name as keyof typeof programScenarios]).toEqual(
        g.props,
      );
      const { container } = renderGolden(g);
      expect(await readProgramDom(container)).toEqual(g.visible);
    },
  );
});
it('loading and failed policy reads never hide the selected plan rules', () => {
  const props = curriculumProps();
  const { rerender } = render(
    <ProgramCurriculum {...props} policies={{ status: 'loading' }} />,
  );
  expect(screen.getByText('正在加载政策证据…')).toBeInTheDocument();
  expect(document.querySelector('ul[data-kind="text"]')).not.toBeNull();
  rerender(
    <ProgramCurriculum
      {...props}
      policies={{
        status: 'failed',
        failure: {
          status: 503,
          errorType: null,
          retryAfter: null,
          invalidFields: [],
          reason: null,
        },
      }}
    />,
  );
  expect(
    screen.getByText(
      '无法加载所选方案的政策证据；未使用旧缓存，方案规则仍可浏览。',
    ),
  ).toBeInTheDocument();
  expect(document.querySelector('ul[data-kind="text"]')).not.toBeNull();
});
it.each([undefined, 'x', 'A'.repeat(64)])(
  'missing or invalid revision %s refuses evidence and shares only the project',
  (revision) => {
    const props = curriculumProps();
    props.planRevisions = revision ? { [props.selectedPlanId!]: revision } : {};
    const { container } = render(<ProgramCurriculum {...props} />);
    expect(
      screen.getByText(
        '政策响应与当前所选方案的范围／内容版本不一致；请刷新方案后重试，未显示旧证据。',
      ),
    ).toBeInTheDocument();
    expect(
      container.querySelector('[data-kind="share_url"]'),
    ).toHaveTextContent(/^https:\/\/compass.example.test\/programs\/cs-ms$/);
    expect(screen.queryByText('官方政策来源')).not.toBeInTheDocument();
  },
);
it('only lists mandatory courses through all_of and hands focus to the picker before choosing a card', async () => {
  const props = curriculumProps('ds-plan-selected');
  if (props.curriculum.status !== 'ready') throw Error('fixture');
  const course = (course_code: string) => ({
    kind: 'course',
    label: '课',
    course_code,
    children: [],
  });
  const nested = {
    kind: 'all_of',
    label: '必修组',
    children: [course('DS 5100'), course('DS 5200')],
  };
  edit(props.curriculum.data, 'plans.0.requirements', {
    kind: 'all_of',
    label: '方案',
    children: [
      nested,
      course('DS 5100'),
      {
        kind: 'any_of',
        label: '二选一',
        children: [course('DS 5300'), course('DS 5400')],
      },
      {
        kind: 'optional',
        label: '可选',
        activate_when: '选择此方向',
        children: [course('DS 5500')],
      },
    ],
  });
  edit(props.curriculum.data, 'semesters', null);
  edit(props.curriculum.data, 'plans.0.pathway', 'connect');
  const { rerender } = render(
    <ProgramCurriculum {...props} selectedPlanId={null} />,
  );
  expect(screen.getByRole('heading', { name: /Connect/ })).toBeVisible();
  expect(screen.getByText(cardNote)).toBeVisible();
  expect(
    screen.getAllByRole('link').map((link) => link.getAttribute('href')),
  ).toEqual(['/course/DS-5100', '/course/DS-5200']);
  const button = screen.getByRole('button', { name: /看这份方案/ });
  const focus = vi.spyOn(screen.getByRole('combobox'), 'focus');
  button.focus();
  await userEvent.keyboard('{Enter}');
  expect(focus).toHaveBeenCalledWith({ preventScroll: true });
  expect(screen.getByRole('combobox')).toHaveFocus();
  expect(props.onSelectPlan).toHaveBeenCalledExactlyOnceWith(
    props.selectedPlanId,
  );
  rerender(<ProgramCurriculum {...props} />);
  expect(screen.queryByRole('article')).toBeNull();
  expect(screen.queryByText(cardNote)).toBeNull();
  expect(screen.getByRole('combobox')).toHaveTextContent('Connect');
  expect(screen.getByRole('link', { name: 'DS 5500' })).toHaveAttribute(
    'href',
    '/course/DS-5500',
  );
});
it('select is controlled, can clear, and never silently chooses the sole plan', async () => {
  const props = curriculumProps('ds-plan-selected');
  props.selectedPlanId = null;
  const { rerender } = render(<ProgramCurriculum {...props} />);
  expect(screen.getByRole('combobox')).toHaveTextContent(PLAN_PLACEHOLDER);
  expect(props.onSelectPlan).not.toHaveBeenCalled();
  await userEvent.click(screen.getByRole('combobox'));
  const options = await screen.findAllByRole('option');
  await userEvent.click(options[1]!);
  expect(props.onSelectPlan).toHaveBeenCalledWith(
    'ds-ms-boston-2026-2027-standard-ai',
  );
  expect(screen.getByRole('combobox')).toHaveTextContent(PLAN_PLACEHOLDER);
  props.selectedPlanId = 'ds-ms-boston-2026-2027-standard-ai';
  rerender(<ProgramCurriculum {...props} />);
  await userEvent.click(screen.getByRole('combobox'));
  await userEvent.click(
    await screen.findByRole('option', { name: PLAN_PLACEHOLDER }),
  );
  expect(props.onSelectPlan).toHaveBeenLastCalledWith(null);
  props.selectedPlanId = 'gone';
  rerender(<ProgramCurriculum {...props} />);
  expect(screen.getByRole('combobox')).toHaveTextContent(PLAN_PLACEHOLDER);
  expect(document.querySelector('ul[data-kind="text"]')).toBeNull();
  expect(props.onSelectPlan).toHaveBeenCalledTimes(2);
});
it('the plan selector and the plan’s heading name its direction; its ID, evidence and share link keep the stored code', async () => {
  const props = curriculumProps();
  if (props.curriculum.status !== 'ready' || props.policies?.status !== 'ready')
    throw new Error('fixtures');
  const code = 'data-design-visualization';
  edit(props.curriculum.data, 'plans.2.concentration', code);
  edit(props.policies.data, 'scope.concentration', code);
  edit(props.policies.data, 'link.concentration', code);
  const label = 'boston · Catalog 2026-2027 · 普通 · 数据设计与可视化方向';
  const { container, rerender } = render(<ProgramCurriculum {...props} />);
  expect(screen.getByRole('heading', { name: label })).toBeVisible();
  expect(screen.getAllByText('官方政策来源')).toHaveLength(2);
  expect(
    container.querySelector('[data-kind="share_url"]')!.textContent,
  ).toContain(`&concentration=%22${code}%22&`);
  rerender(<ProgramCurriculum {...props} selectedPlanId={null} />);
  await userEvent.click(screen.getByRole('combobox'));
  await userEvent.click(await screen.findByRole('option', { name: label }));
  expect(props.onSelectPlan).toHaveBeenCalledExactlyOnceWith(
    'cs-ms-boston-2026-2027-standard',
  );
});
it('all buttons call only their intended callback with the literal ID', () => {
  const props = curriculumProps();
  render(<ProgramCurriculum {...props} />);
  fireEvent.click(screen.getByRole('button', { name: '所有培养方案' }));
  fireEvent.click(screen.getByRole('button', { name: '刷新方案及政策证据' }));
  expect(props.onBack).toHaveBeenCalledExactlyOnceWith();
  expect(props.onRefresh).toHaveBeenCalledExactlyOnceWith();
  expect(props.onSelectPlan).not.toHaveBeenCalled();
  cleanup();
  const open = vi.fn(),
    retry = vi.fn();
  const { rerender } = render(
    <ProgramList
      programs={{
        status: 'ready',
        data: [
          {
            program_id: 'literal-id',
            prefix: 'P',
            full_name: 'Name',
            course_count: 1,
            plan_count: 0,
          },
        ],
      }}
      onOpenProgram={open}
      onRetry={retry}
    />,
  );
  fireEvent.click(screen.getByRole('button', { name: '查看方案（P）' }));
  expect(open).toHaveBeenCalledExactlyOnceWith('literal-id');
  rerender(
    <ProgramList
      programs={{
        status: 'failed',
        failure: {
          status: 503,
          errorType: null,
          retryAfter: null,
          invalidFields: [],
          reason: null,
        },
      }}
      onOpenProgram={open}
      onRetry={retry}
    />,
  );
  fireEvent.click(screen.getByRole('button', { name: '重新加载' }));
  expect(retry).toHaveBeenCalledExactlyOnceWith();
});
it('data is literal text, preserves spaces and only checked official URLs become anchors', () => {
  const props = curriculumProps();
  const text =
    '<b>x</b> [链接](https://example.com) javascript:alert(1)\n  next';
  if (props.curriculum.status !== 'ready' || props.policies?.status !== 'ready')
    throw new Error('fixtures');
  for (const path of [
    'prefix',
    'full_name',
    'notes',
    'plans.2.notes',
    'plans.2.source_excerpt',
    'plans.2.requirements.label',
    'plans.2.concentration',
  ])
    edit(props.curriculum.data, path, text);
  edit(props.policies.data, 'scope.concentration', text);
  edit(props.policies.data, 'link.concentration', text);
  for (const path of [
    'policies.0.fragments.0.summary',
    'policies.0.fragments.0.source_paragraph',
  ])
    edit(props.policies.data, path, text);
  const { container } = render(<ProgramCurriculum {...props} />);
  expect(container.querySelector('b,script,img')).toBeNull();
  expect(container.querySelector('ul[data-kind="text"]')).toHaveTextContent(
    '<b>x</b>',
  );
  expect(
    container.textContent!.split('javascript:alert(1)').length,
  ).toBeGreaterThan(9);
  expect(
    container.querySelector('[data-kind="share_url"]')?.textContent,
  ).toContain('concentration=%22%3Cb%3Ex');
  for (const link of container.querySelectorAll('a')) {
    if (link.getAttribute('href')?.startsWith('/course/')) {
      expect(link).toHaveAttribute('href', coursePath(link.textContent!));
      expect(link).not.toHaveAttribute('target');
      continue;
    }
    expect(['官方目录来源', '官方政策来源']).toContain(link.textContent);
    expect(link.href).toMatch(/^https:\/\/catalog\.northeastern\.edu\//);
    expect(link).toHaveAttribute('target', '_blank');
    expect(link).toHaveAttribute('rel', 'noopener noreferrer');
  }
  expect(
    container.querySelector('ul[data-kind="text"]')!.textContent,
  ).toContain('\n  next');
});
it('a policy review on the same day as the plan review is shown; only an earlier one is refused', () => {
  const props = curriculumProps();
  if (props.policies?.status !== 'ready') throw new Error('fixture');
  edit(props.policies.data, 'checked_on', '2026-10-03');
  render(<ProgramCurriculum {...props} />);
  expect(screen.getAllByText('官方政策来源')).toHaveLength(2);
});
it('every disclosure starts closed', () => {
  const { container } = renderGolden(
    goldens.find((g) => g.name === 'cs-standard-ready')!,
  );
  const details = [...container.querySelectorAll('details')];
  expect(details).toHaveLength(6);
  expect(details.filter((d) => d.open)).toEqual([]);
});
it('a draft plan with a reviewer but no review date shows no review line', () => {
  const props = curriculumProps('cs-bridge-draft');
  if (props.curriculum.status !== 'ready') throw new Error('fixture');
  edit(props.curriculum.data, 'plans.1.checked_by', 'synthetic-reviewer');
  render(<ProgramCurriculum {...props} />);
  expect(document.querySelector('ul[data-kind="text"]')).not.toBeNull();
  expect(screen.queryByText(/^对照记录：/)).toBeNull();
});
it('the curriculum header shows the prefix and the full name on one line each', () => {
  const props = curriculumProps('cs-nothing-selected');
  if (props.curriculum.status !== 'ready') throw new Error('fixture');
  edit(props.curriculum.data, 'prefix', 'CS\nX');
  edit(props.curriculum.data, 'full_name', 'MS in\nComputer  Science');
  const { container } = render(<ProgramCurriculum {...props} />);
  const header = container.querySelector('[data-kind="header"]')!;
  expect(header.querySelector('[data-prefix]')!.textContent).toBe('CS X');
  expect(header.querySelector('[data-name]')!.textContent).toBe(
    'MS in Computer  Science',
  );
});
it('a program card shows its prefix and full name on one line each', () => {
  render(
    <ProgramList
      programs={{
        status: 'ready',
        data: [
          {
            program_id: 'x',
            prefix: 'CS\nX',
            full_name: 'Name\nTwo',
            course_count: 1,
            plan_count: 0,
          },
        ],
      }}
      onOpenProgram={vi.fn()}
      onRetry={vi.fn()}
    />,
  );
  const card = document.querySelector('[data-kind="program_card"]')!;
  expect(card.querySelector('[data-prefix]')!.textContent).toBe('CS X');
  expect(card.querySelector('[data-name]')!.textContent).toBe('Name Two');
  expect(
    screen.getByRole('button', { name: '查看方案（CS X）' }),
  ).toBeInTheDocument();
});
it('shows a plan-free project without courses or a picker', () => {
  const { container } = renderGolden(
    goldens.find((g) => g.name === 'pjm-no-plans')!,
  );
  expect(screen.getByText('本站还没有收录这个项目的官方方案。')).toBeVisible();
  expect(screen.queryByText(cardNote)).toBeNull();
  expect(screen.queryByRole('combobox')).toBeNull();
  expect(container.querySelector('article,a')).toBeNull();
});
it('lists each scope once, including plans without named mandatory courses', () => {
  render(<ProgramCurriculum {...curriculumProps('cs-nothing-selected')} />);
  expect(screen.getAllByRole('article')).toHaveLength(4);
  expect(screen.queryByRole('link', { name: 'CS 6140' })).toBeNull();
  expect(screen.getAllByRole('button', { name: /^看这份方案/ })).toHaveLength(
    4,
  );
  expect(screen.getAllByText('必修：方案中未单独列出').length).toBeGreaterThan(
    0,
  );
});
it('empty curriculum notes show nothing', () => {
  const props = curriculumProps('cs-nothing-selected');
  if (props.curriculum.status !== 'ready') throw new Error('fixture');
  edit(props.curriculum.data, 'notes', '');
  const { container } = render(<ProgramCurriculum {...props} />);
  expect(
    container.querySelector('[data-kind="header"]')!.nextElementSibling,
  ).toHaveAttribute('data-kind', 'select');
  expect(container.querySelector('[data-notes]')).toBeNull();
});
it("a program's own notes, the seed's English notes for whoever maintains it, are not shown", () => {
  const props = curriculumProps('cs-nothing-selected');
  if (props.curriculum.status !== 'ready') throw new Error('fixture');
  // CS's on the live site (data/program_seed/cs_ms.json), shortened.
  edit(
    props.curriculum.data,
    'notes',
    'Seed — Layer 3 expansion beyond AAI (2026-06). Structure is best-guess from course numbering. User should verify against the official Plan of Study and revise.',
  );
  const { container } = render(<ProgramCurriculum {...props} />);
  expect(container).not.toHaveTextContent('Layer 3');
  expect(
    container.querySelector('[data-kind="header"]')!.nextElementSibling,
  ).toHaveAttribute('data-kind', 'select');
});
it.each([
  'list',
  'cs-nothing-selected',
  'cs-standard-ready',
  'cs-text-edge',
  'cs-404',
  'loading',
])('%s has no axe violations with all disclosures expanded', async (name) => {
  const rendered =
    name === 'loading'
      ? render(
          <ProgramList
            programs={{ status: 'loading' }}
            onOpenProgram={vi.fn()}
            onRetry={vi.fn()}
          />,
        )
      : renderGolden(goldens.find((g) => g.name === name)!);
  for (const d of rendered.container.querySelectorAll('details')) d.open = true;
  expect(screen.getByText(PROGRAM_INTRO)).toBeInTheDocument();
  expect(
    (
      await axe(rendered.container, {
        rules: { 'color-contrast': { enabled: false } },
      })
    ).violations,
  ).toEqual([]);
});
