import { render } from '@testing-library/react';
import { expect, it } from 'vitest';
import { answerBlocks } from './answerText';
import type { AnswerBlock, Inline } from './answerText';
import { AnswerText } from '../features/search-answer/AnswerText';
import {
  fixtureTurn,
  loadExpected,
  readAnswerDOM,
  scenarios,
  settledTurns,
} from '../features/search-answer/searchTestUtils';
import { contextCourseIds, recentHistory } from './conversation';
import { incompleteTurn, newTurn, turnReducer } from './chatTurn';
import { scorePercent, scoreText } from './chatMeta';
import { chatFailureMessage, UNKNOWN_FAILURE } from './chatFailure';
import type { ChatFailure } from '../api/chat';
import { STREAM_MESSAGES } from '../api/chatStream';

const schedule =
  'https://nubanner.neu.edu/StudentRegistrationSsb/ssb/term/termSelection?mode=search';
const vectors = loadExpected<
  { name: string; text: string; blocks: AnswerBlock[] }[]
>('answer-text-vectors.json');
it('freezes all 86 independent answer text vectors', () =>
  expect(vectors).toHaveLength(86));
it.each(vectors)('answer parser and real DOM: $name', ({ text, blocks }) => {
  expect(answerBlocks(text)).toEqual(blocks);
  const { container } = render(<AnswerText text={text} />);
  expect(readAnswerDOM(container.firstElementChild!)).toEqual(blocks);
  expect(container.querySelector('h1,h2,h3,h4,h5,h6,img,script,b')).toBeNull();
  expectOnlyKnownLinks(container);
});
// A subject's page in the official catalog, its index of subjects, or the school's class schedule: nothing else is ever
// a link.
function expectOnlyKnownLinks(container: HTMLElement) {
  for (const a of container.querySelectorAll('a')) {
    if (a.getAttribute('href') !== schedule)
      expect(a.getAttribute('href')).toMatch(
        /^https:\/\/catalog\.northeastern\.edu\/course-descriptions\/([a-z]{2,8}\/(#[A-Za-z0-9_-]{1,64})?)?$/,
      );
    expect(a).toHaveAttribute('target', '_blank');
    expect(a).toHaveAttribute('rel', 'noopener noreferrer');
  }
}
const words = (v: string) => ({ t: 'text', v });
const italic = (v: string) => ({ t: 'em', c: [words(v)] });
const list = (start: number | null, ...items: unknown[]) => ({
  type: 'list',
  ordered: start !== null,
  start,
  items: items.map((item) => (typeof item === 'string' ? [words(item)] : item)),
});
const parent = (v: string, ...children: unknown[]) => ({
  inlines: [words(v)],
  children,
});
const link = (v: string) => ({ t: 'link', v, href: schedule });
it.each([
  [
    'resume numbering',
    '3. A\n  - B\n  * C\n4. D',
    [list(3, parent('A', list(null, 'B', 'C')), 'D')],
  ],
  [
    'two child lists',
    '*   A\n    *   B\n    7) C\n* D',
    [list(null, parent('A', list(null, 'B'), list(7, 'C')), 'D')],
  ],
  ['one space stays flat', '- A\n * B\n  - C', [list(null, 'A', 'B', 'C')]],
  [
    'tab counts as four',
    '- A\n\t- B\n     - C',
    [list(null, parent('A', list(null, 'B', 'C')))],
  ],
  [
    'between levels',
    '- A\n    - B\n  - C\n- D',
    [list(null, parent('A', list(null, 'B', 'C')), 'D')],
  ],
  [
    'three levels only',
    '- A\n  2. B\n    - C\n      - D\n        - E\n  3. F\n- G',
    [
      list(
        null,
        parent('A', list(2, parent('B', list(null, 'C', 'D', 'E')), 'F')),
        'G',
      ),
    ],
  ],
  [
    'blank resets nesting',
    '- A\n  - B\n\n  - C',
    [list(null, parent('A', list(null, 'B'))), list(null, 'C')],
  ],
  [
    'nearest continuation',
    '- A\n  - B\nmore\n1. C',
    [list(null, parent('A', list(null, 'B\nmore'))), list(1, 'C')],
  ],
  [
    'course title',
    '- *Applied Deep Learning* (Mon 18:00–21:20)',
    [
      list(null, [
        italic('Applied Deep Learning'),
        words(' (Mon 18:00–21:20)'),
      ]),
    ],
  ],
] as const)('answer list: %s', (_, text, expected) => {
  expect(answerBlocks(text)).toStrictEqual(expected);
  const { container } = render(<AnswerText text={text} />);
  expect(readAnswerDOM(container.firstElementChild!)).toStrictEqual(expected);
});
it.each([
  [
    'Han and punctuation',
    '见*课名*和（*Python*，3 credits）',
    [
      words('见'),
      italic('课名'),
      words('和（'),
      italic('Python'),
      words('，3 credits）'),
    ],
  ],
  [
    'supplementary Han',
    '𠀀*课名*𠀀',
    [words('𠀀'), italic('课名'), words('𠀀')],
  ],
  [
    'next to a link',
    `见 *Python* 和 [NEU 课表](${schedule})`,
    [words('见 '), italic('Python'), words(' 和 '), link('NEU 课表')],
  ],
  [
    'around a link',
    `*[NEU 课表](${schedule})*`,
    [{ t: 'em', c: [link('NEU 课表')] }],
  ],
  ['inside a label', `[查 *课表*](${schedule})`, [link('查 *课表*')]],
  [
    'beside bold markers',
    '**粗***x*',
    [{ t: 'strong', c: [words('粗')] }, words('*x*')],
  ],
  [
    'untrusted link',
    '*[x](javascript:alert)*',
    [italic('[x](javascript:alert)')],
  ],
  [
    'code and bold',
    '`*x*` **课名**：*ST: Trading System Engineering*，周三',
    [
      { t: 'code', v: '*x*' },
      words(' '),
      { t: 'strong', c: [words('课名')] },
      words('：'),
      italic('ST: Trading System Engineering'),
      words('，周三'),
    ],
  ],
] as const)('answer emphasis: %s', (_, text, inlines) => {
  const expected = [{ type: 'paragraph', inlines }];
  expect(answerBlocks(text)).toEqual(expected);
  const { container } = render(<AnswerText text={text} />);
  expect(readAnswerDOM(container.firstElementChild!)).toEqual(expected);
  expectOnlyKnownLinks(container);
});
it.each([
  '3*4',
  'CS 5*',
  '2*3*4',
  'a*x*',
  '*x*b',
  '_*x*',
  '*x*_',
  '*x*2',
  '3*x*',
  '\\*x*',
  '*x\\*',
  '*x*\\',
  '*x *',
  '见 * x*',
  '*x\ny*',
  '*x*y*',
  '*x*y*z*',
  '(2+1)*3*(1+1)=18',
  '*见 https://example.org/*/b 那页*',
  'HTTPS://example.org/*/b/*',
  '**x*',
  '*x**',
  '**含 *课名* 加粗**',
  '_x_',
  '*Python',
])('literal emphasis: %s', (text) => {
  expect(answerBlocks(text)).toEqual([
    { type: 'paragraph', inlines: [words(text)] },
  ]);
});
const index = 'https://catalog.northeastern.edu/course-descriptions/';
it.each([
  ['a star after an address', `*${index}*`, [words(`*${index}*`)]],
  [
    'stars in an address',
    '[x](https://example.org/*/sections/*/details)',
    [words('[x](https://example.org/*/sections/*/details)')],
  ],
  [
    'stars written onto an address',
    `[x](${index}*a*)`,
    [words(`[x](${index}*a*)`)],
  ],
  [
    'bold markers in a label',
    `** [** *x*](${index})`,
    [words('** '), { t: 'link', v: '** *x*', href: index }],
  ],
  [
    'a link right after an address',
    `${schedule}[** *x*](${index})`,
    [
      { t: 'link', v: schedule, href: schedule },
      { t: 'link', v: '** *x*', href: index },
    ],
  ],
  [
    'a link in capitals is none',
    `[a](${index}CS/ "[//x")/*a*](${index})`,
    [words(`[a](${index}CS/ "//x")/*a*`)],
  ],
  [
    'italics after an address',
    `见 ${schedule}，*Python* 那门`,
    [
      words('见 '),
      { t: 'link', v: schedule, href: schedule },
      words('，'),
      italic('Python'),
      words(' 那门'),
    ],
  ],
  [
    'an address in italics',
    `*见 ${schedule} 那页*`,
    [
      {
        t: 'em',
        c: [
          words('见 '),
          { t: 'link', v: schedule, href: schedule },
          words(' 那页'),
        ],
      },
    ],
  ],
] as const)('stars and addresses: %s', (_, text, inlines) => {
  const expected = [{ type: 'paragraph', inlines }];
  expect(answerBlocks(text)).toEqual(expected);
  const { container } = render(<AnswerText text={text} />);
  expect(readAnswerDOM(container.firstElementChild!)).toEqual(expected);
  expectOnlyKnownLinks(container);
});
it('streams emphasis only after the closing star', () => {
  const { container, rerender } = render(<AnswerText text="见 *Python" />);
  expect(container.textContent).toBe('见 *Python');
  rerender(<AnswerText text="见 *Python*" />);
  expect(container.querySelector('p > em')?.textContent).toBe('Python');
});
it.each([
  [
    'fake list',
    <div data-answer-block="list">
      <li>x</li>
    </div>,
  ],
  [
    'missing start',
    <ol data-answer-block="list">
      <li>x</li>
    </ol>,
  ],
  [
    'wrong child',
    <ul data-answer-block="list">
      <div>x</div>
    </ul>,
  ],
  [
    'emphasis hidden in a code block',
    <pre data-answer-block="code">
      <code>
        <em>x</em>
      </code>
    </pre>,
  ],
  [
    'text beside a code block',
    <pre data-answer-block="code">
      <code>x</code>
      <em>y</em>
    </pre>,
  ],
  [
    'emphasis hidden in code',
    <p data-answer-block="paragraph">
      <code>
        <em>x</em>
      </code>
    </p>,
  ],
] as const)('answer DOM rejects %s', (_, block) => {
  const { container } = render(block);
  expect(() => readAnswerDOM(container)).toThrow();
});
it('answer parser tolerates long plain lines and delimiter runs without pathological slowdown', () => {
  const text =
    '**<b>x</b>**\n' +
    'x'.repeat(100000) +
    '\n' +
    '*'.repeat(10000) +
    '\n' +
    '`'.repeat(10000);
  const deep = Array.from(
    { length: 3000 },
    (_, i) => '  '.repeat(i) + '- a',
  ).join('\n');
  const singles = '*x* '.repeat(100000);
  const start = performance.now();
  expect(answerBlocks(text).length).toBeGreaterThan(0);
  expect(answerBlocks(deep)).toHaveLength(1);
  const first = answerBlocks(singles)[0];
  expect(first?.type === 'paragraph' && first.inlines.length).toBe(199999);
  expect(performance.now() - start).toBeLessThan(1500);
});
// Each limit next to its first value past it; the blocks come from the same Python reference as the vectors.
const catalog = 'https://catalog.northeastern.edu/course-descriptions/cs/',
  anchored = `${catalog}#${'a'.repeat(64)}`,
  label = 'y'.repeat(200);
const paragraph = (...inlines: Inline[]): AnswerBlock[] => [
  { type: 'paragraph', inlines },
];
it.each([
  [
    'a 64-character anchor is part of the link',
    `[x](${anchored})`,
    paragraph({ t: 'link', v: 'x', href: anchored }),
  ],
  [
    'a 65-character anchor is not',
    `[x](${anchored}a)`,
    paragraph(
      { t: 'text', v: '[x](' },
      { t: 'link', v: anchored, href: anchored },
      { t: 'text', v: 'a)' },
    ),
  ],
  [
    'a 200-character label makes a link',
    `[${label}](${catalog})`,
    paragraph({ t: 'link', v: label, href: catalog }),
  ],
  [
    'a 201-character label does not',
    `[${label}y](${catalog})`,
    paragraph(
      { t: 'text', v: `[${label}y](` },
      { t: 'link', v: catalog, href: catalog },
      { t: 'text', v: ')' },
    ),
  ],
  [
    'tildes do not close a backtick fence',
    '```\n~~~\n代码\n```',
    [{ type: 'code', text: '~~~\n代码' }],
  ],
  [
    'backticks do not close a tilde fence',
    '~~~\n```\n代码\n~~~',
    [{ type: 'code', text: '```\n代码' }],
  ],
  [
    'a heading with nothing after the space is a paragraph',
    '# ',
    paragraph({ t: 'text', v: '#' }),
  ],
  [
    'a heading with nothing after the tab is a paragraph',
    '##\t',
    paragraph({ t: 'text', v: '##' }),
  ],
  [
    'nine digits start a list',
    '123456789. 九位',
    [
      {
        type: 'list',
        ordered: true,
        start: 123456789,
        items: [[{ t: 'text', v: '九位' }]],
      },
    ],
  ],
  [
    'ten digits are a paragraph',
    '1234567890. 十位',
    paragraph({ t: 'text', v: '1234567890. 十位' }),
  ],
] as [string, string, AnswerBlock[]][])(
  'answer parser limit: %s',
  (_name, text, blocks) => {
    expect(answerBlocks(text)).toEqual(blocks);
  },
);
// The catalog's index of subjects, which the model writes when no subject fits (seen live on 12-16), links as a
// subject's page does, written in any of the three ways. Anything written onto the index stays text, whole.
const catalogIndex = 'https://catalog.northeastern.edu/course-descriptions/';
it.each([
  ['subject over index', catalog, catalogIndex, catalog],
  ['index over subject', catalogIndex, catalog, catalogIndex],
  ['subject over the class schedule', catalog, schedule, catalog],
  ['the class schedule over a subject', schedule, catalog, schedule],
  ['different anchor', anchored, catalog, anchored],
  ['disallowed protocol', catalog.replace('https:', 'http:'), catalog, null],
  ['disallowed suffix', `${catalog}?q=cs`, catalogIndex, null],
  ['another site carrying it', `https://evil.test/${catalog}`, catalog, null],
  ['subject in angle brackets', `<${catalog}>`, schedule, catalog],
  [
    'subject in angle brackets and spaces',
    ` < ${catalog} > `,
    schedule,
    catalog,
  ],
  ['another site in angle brackets', '<https://evil.test/>', schedule, null],
  ['same address', catalog, catalog, catalog],
  ['same page without its final slash', catalog.slice(0, -1), catalog, catalog],
  ['same page in capitals', catalog.toUpperCase(), catalog, catalog],
  [
    'index without its final slash',
    catalogIndex.slice(0, -1),
    catalogIndex,
    catalogIndex,
  ],
  ['ordinary words', '查看课程目录', catalog, catalog],
] as const)(
  'markdown destination follows its visible URL: %s',
  (_, v, target, href) => {
    const text = `[${v}](${target})`;
    const blocks = paragraph(
      href === null ? { t: 'text', v } : { t: 'link', v, href },
    );
    expect(answerBlocks(text)).toEqual(blocks);
    const { container } = render(<AnswerText text={text} />);
    expect(readAnswerDOM(container.firstElementChild!)).toEqual(blocks);
    expectOnlyKnownLinks(container);
  },
);
it.each([
  [
    'a markdown link to the catalog index',
    `可以到[课程目录](${catalogIndex})查。`,
    paragraph(
      { t: 'text', v: '可以到' },
      { t: 'link', v: '课程目录', href: catalogIndex },
      { t: 'text', v: '查。' },
    ),
  ],
  [
    'an autolink to it',
    `目录：<${catalogIndex}>`,
    paragraph(
      { t: 'text', v: '目录：' },
      { t: 'link', v: catalogIndex, href: catalogIndex },
    ),
  ],
  [
    'the bare address, before punctuation',
    `目录在 ${catalogIndex}。`,
    paragraph(
      { t: 'text', v: '目录在 ' },
      { t: 'link', v: catalogIndex, href: catalogIndex },
      { t: 'text', v: '。' },
    ),
  ],
  [
    'an anchor on the index is not',
    `[目录](${catalogIndex}#cs)`,
    paragraph({ t: 'text', v: `[目录](${catalogIndex}#cs)` }),
  ],
  [
    'a query on the index is not',
    `${catalogIndex}?q=cs`,
    paragraph({ t: 'text', v: `${catalogIndex}?q=cs` }),
  ],
  [
    'the bare address, before an English full stop',
    `See ${catalogIndex}.`,
    paragraph(
      { t: 'text', v: 'See ' },
      { t: 'link', v: catalogIndex, href: catalogIndex },
      { t: 'text', v: '.' },
    ),
  ],
  [
    'a %-escape written onto the index is not, bare',
    `见 ${catalogIndex}%63s/ 一页`,
    paragraph({ t: 'text', v: `见 ${catalogIndex}%63s/ 一页` }),
  ],
  [
    'a %-escape written onto the index is not, in a markdown link',
    `[目录](${catalogIndex}%63s/)`,
    paragraph({ t: 'text', v: `[目录](${catalogIndex}%63s/)` }),
  ],
  [
    'a %-escape written onto the index is not, in an autolink',
    `<${catalogIndex}%63s/>`,
    paragraph({ t: 'text', v: `<${catalogIndex}%63s/>` }),
  ],
  [
    'a second slash after the index is not',
    `${catalogIndex}/cs/`,
    paragraph({ t: 'text', v: `${catalogIndex}/cs/` }),
  ],
  [
    'the index without its slash is not',
    `[目录](${catalogIndex.slice(0, -1)})`,
    paragraph({ t: 'text', v: `[目录](${catalogIndex.slice(0, -1)})` }),
  ],
  [
    'a subject without its slash is not, not even its first part',
    `见 ${catalogIndex}cs 一页`,
    paragraph({ t: 'text', v: `见 ${catalogIndex}cs 一页` }),
  ],
  [
    'the index on another site is not',
    '[目录](https://catalog.northeastern.edu.evil.test/course-descriptions/)',
    paragraph({
      t: 'text',
      v: '[目录](https://catalog.northeastern.edu.evil.test/course-descriptions/)',
    }),
  ],
] as [string, string, AnswerBlock[]][])(
  'answer catalog index: %s',
  (_name, text, blocks) => {
    expect(answerBlocks(text)).toEqual(blocks);
    const { container } = render(<AnswerText text={text} />);
    expect(readAnswerDOM(container.firstElementChild!)).toEqual(blocks);
    expectOnlyKnownLinks(container);
  },
);
// The school's class schedule, which the chat prompt has the model link when an answer uses it. Answers showed it as raw
// Markdown (seen live on 12-26). That one page, whole: nothing written onto it, no other page of the site.
// 中文：回答用到课表时会给学校课表的链接，原来连方括号带网址原样露着。只认这一页，一个字都不能多。
const other = (address: string) => {
  const text = `[NEU 课表](${address})`;
  return [text, paragraph({ t: 'text', v: text })] as const;
};
it.each([
  [
    'a markdown link, as answers write it',
    `具体班次、余位请以 [NEU 课表](${schedule}) 为准。`,
    paragraph(
      { t: 'text', v: '具体班次、余位请以 ' },
      { t: 'link', v: 'NEU 课表', href: schedule },
      { t: 'text', v: ' 为准。' },
    ),
  ],
  [
    'the bare address, before punctuation',
    `课表在 ${schedule}。`,
    paragraph(
      { t: 'text', v: '课表在 ' },
      { t: 'link', v: schedule, href: schedule },
      { t: 'text', v: '。' },
    ),
  ],
  [
    'an autolink, before an English full stop',
    `See <${schedule}>.`,
    paragraph(
      { t: 'text', v: 'See ' },
      { t: 'link', v: schedule, href: schedule },
      { t: 'text', v: '.' },
    ),
  ],
  ['more of a query is not', ...other(`${schedule}&term=202730`)],
  ['letters written onto it are not', ...other(`${schedule}es`)],
  ['an anchor on it is not', ...other(`${schedule}#main`)],
  ['its page without the query is not', ...other(schedule.split('?')[0]!)],
  ['its page in lower case is not', ...other(schedule.toLowerCase())],
  ['http is not', ...other(schedule.replace('https:', 'http:'))],
  [
    'it on another site is not',
    ...other(schedule.replace('.edu/', '.edu.evil.test/')),
  ],
  [
    'it as a user name is not',
    ...other(schedule.replace('.edu/', '.edu@evil.test/')),
  ],
  [
    'a look-alike site is not',
    ...other(schedule.replace('nubanner.', 'nubanner-')),
  ],
  [
    'another look-alike is not',
    ...other(schedule.replace('neu.edu', 'neu-edu')),
  ],
] as [string, string, AnswerBlock[]][])(
  'answer class schedule: %s',
  (_name, text, blocks) => {
    expect(answerBlocks(text)).toEqual(blocks);
    const { container } = render(<AnswerText text={text} />);
    expect(readAnswerDOM(container.firstElementChild!)).toEqual(blocks);
    expectOnlyKnownLinks(container);
  },
);
// Every character that would carry either address on, one at a time: a letter, a digit, a path, a query, an anchor.
it.each([...'aZ0_~%/#?=&+@$*-'])(
  'nothing is written onto the index or the class schedule: %s',
  (character) => {
    for (const address of [catalogIndex, schedule]) {
      const text = `见 ${address}${character} 一页`;
      expect(answerBlocks(text)).toEqual(paragraph({ t: 'text', v: text }));
    }
  },
);
const formats = loadExpected<
  { scores: number[]; rows: { score: number; text: string; pct: number }[] }[]
>('format-vectors.json');
it('search score exact Python format locks multiply-before-divide at a real rounding tie', () => {
  // Independently checked with Python round(): 100 * score / top is exactly 20.5,
  // whereas score / top * 100 is 20.500000000000004. The eight-percent floor cannot mask it.
  expect(scorePercent(0.020500000000000004, 0.1)).toBe(20);
});
it.each(formats.map((v, index) => ({ ...v, index })))(
  'search score exact Python format and multiply-before-divide width $index',
  ({ scores, rows }) => {
    const top = Math.max(...scores);
    expect(
      scores.map((score) => ({
        score,
        text: scoreText(score),
        pct: scorePercent(score, top),
      })),
    ).toEqual(rows);
  },
);
it.each(scenarios)(
  'search timeline and next request $caseName / $name',
  (scenario) => {
    expect(
      scenario.turns.map(
        (name, i) => fixtureTurn(name, i + 1, scenario.with_reason).timeline,
      ),
    ).toEqual(scenario.timeline);
    const turns = settledTurns(scenario);
    expect({
      history: recentHistory(turns),
      context_course_ids: contextCourseIds(turns),
    }).toEqual(scenario.next_request);
  },
);
it('turn reducer ignores impossible transitions and preserves identity for no-ops', () => {
  const waiting = newTurn(1, 'q', true);
  const token = { type: 'token' as const, text: 'x' },
    done = { type: 'done' as const, feedback: { raw: true } };
  expect(turnReducer(waiting, token)).toBe(waiting);
  expect(turnReducer(waiting, done)).toBe(waiting);
  const answering = turnReducer(waiting, {
    type: 'meta',
    meta: { matched_via: 'alias', results: [] },
  });
  expect(turnReducer(answering, { type: 'meta', meta: {} })).toBe(answering);
  const ended = turnReducer(answering, done);
  expect(ended.receipt).toBe(done.feedback);
  for (const event of [
    token,
    done,
    { type: 'error' as const, errorType: 'x', message: 'x' },
  ])
    expect(turnReducer(ended, event)).toBe(ended);
});
// The client's own two sentences say that part of the answer is kept, which is untrue with none of it here. What the
// API says of itself is shown as sent.
it.each([
  ['a lost connection', STREAM_MESSAGES.lost, false],
  ['a stream cut short', STREAM_MESSAGES.incomplete, false],
  ['the API’s own sentence', '今天的回答次数用完了。', true],
])('%s before the first word of the answer', (_name, message, asSent) => {
  const error = { type: 'error' as const, errorType: 'x', message };
  const answering = turnReducer(newTurn(1, 'q', false), {
    type: 'meta',
    meta: { matched_via: 'alias', results: [] },
  });
  expect(turnReducer(answering, error).error?.message).toBe(
    asSent ? message : '回答没有送到，请稍后重新提问。',
  );
  const blank = turnReducer(answering, { type: 'token', text: ' \n　\n' });
  expect(turnReducer(blank, error).error?.message).toBe(
    asSent ? message : '回答没有送到，请稍后重新提问。',
  );
  const begun = turnReducer(answering, { type: 'token', text: '部分' });
  expect(turnReducer(begun, error).error?.message).toBe(message);
});
it('history slices six messages before removing blanks, truncates Unicode code points, and ignores active turns', () => {
  const turns = [
    newTurn(1, 'first', false),
    newTurn(2, 'second', false),
    newTurn(3, 'third', false),
    newTurn(4, 'fourth', false),
  ].map((t) => ({ ...t, status: 'done' as const, text: '' }));
  turns[3]!.text = '😀'.repeat(4001);
  expect(recentHistory(turns)).toEqual([
    { role: 'user', content: 'second' },
    { role: 'user', content: 'third' },
    { role: 'user', content: 'fourth' },
    { role: 'assistant', content: '😀'.repeat(4000) },
  ]);
  expect(recentHistory([...turns, newTurn(5, 'not ready', false)])).toEqual(
    recentHistory(turns),
  );
  const evidence = fixtureTurn('hybrid-neural-network').turn;
  if (evidence.meta?.kind !== 'ok') throw Error('fixture');
  const firstResult = evidence.meta.results[0]!;
  evidence.meta.results = Array.from({ length: 12 }, () => firstResult);
  expect(contextCourseIds([evidence, newTurn(2, 'waiting', false)])).toEqual(
    Array(10).fill(evidence.meta.results[0]!.course_id),
  );
});
it.each([
  [422, null, null, [], '这次提问的格式不对，没有发出去。请改一下再问。'],
  [
    408,
    null,
    null,
    [],
    '请求超时，处理可能仍在进行；请稍后手动重试，避免重复提交。',
  ],
  [
    504,
    null,
    null,
    [],
    '请求超时，处理可能仍在进行；请稍后手动重试，避免重复提交。',
  ],
  [
    502,
    'invalid_response',
    null,
    [],
    '服务返回了无法识别的内容，请稍后手动重试。',
  ],
  [500, null, null, [], '服务暂时出错，请稍后手动重试。'],
  [429, null, null, [], '请求过于频繁，请稍后手动重试。'],
  [503, 'service_busy', 0, [], '服务正忙，请0 秒后手动重试。'],
  [400, null, null, [], '请求未完成，请稍后手动重试。'],
] as const)(
  'failure message for %s',
  (status, errorType, retryAfter, invalidFields, text) => {
    expect(
      chatFailureMessage({
        status,
        errorType,
        retryAfter,
        invalidFields,
        reason: null,
      }),
    ).toBe(text);
  },
);
it('unknown failure never exposes raw error detail', () =>
  expect(chatFailureMessage(UNKNOWN_FAILURE)).toBe(
    '请求未完成，请稍后手动重试。',
  ));
it.each([
  [
    '422 naming the question among other fields',
    { status: 422, invalidFields: ['history', 'query'] },
    '问题最多 500 个字，这个问题没有发出去。请改短一点再问。',
  ],
  [
    '422 naming only other fields',
    { status: 422, invalidFields: ['history'] },
    '这次提问的格式不对，没有发出去。请改一下再问。',
  ],
  [
    '502 that is not an unreadable answer',
    { status: 502, errorType: 'upstream_error' },
    '服务暂时出错，请稍后手动重试。',
  ],
  [
    'a wait that is infinite',
    { status: 429, retryAfter: Infinity },
    '请求过于频繁，请稍后手动重试。',
  ],
  [
    'a wait that is not a number',
    { status: 503, retryAfter: NaN },
    '服务暂不可用，请稍后手动重试。',
  ],
] as [string, Partial<ChatFailure>, string][])(
  'failure message for %s',
  (_name, failure, text) => {
    expect(chatFailureMessage({ ...UNKNOWN_FAILURE, ...failure })).toBe(text);
  },
);
it('an unfinished stream stops with the spec sentence word for word', () => {
  expect(
    incompleteTurn({ ...newTurn(1, 'q', false), text: '部分' }),
  ).toMatchObject({
    status: 'stopped',
    error: {
      errorType: 'incomplete_stream',
      message: '回答流未完整结束；仅保留部分内容，请稍后手动重试。',
    },
  });
});
it('context course IDs skip a turn that is still running, even once its courses have arrived', () => {
  const ended = fixtureTurn('alias-cs-6140').turn,
    later = fixtureTurn('hybrid-neural-network', 2).turn;
  if (later.meta?.kind !== 'ok') throw Error('fixture');
  expect(contextCourseIds([ended, later])).toEqual(
    later.meta.results.map((r) => r.course_id),
  );
  expect(contextCourseIds([ended, { ...later, status: 'answering' }])).toEqual([
    'c-cs-6140',
  ]);
});
