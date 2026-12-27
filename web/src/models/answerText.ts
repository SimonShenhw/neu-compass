export type Inline =
  | { t: 'text'; v: string }
  | { t: 'code'; v: string }
  | { t: 'strong'; c: Inline[] }
  | { t: 'em'; c: Inline[] }
  | { t: 'link'; v: string; href: string };
export type AnswerList = {
  type: 'list';
  ordered: boolean;
  start: number | null;
  items: (Inline[] | { inlines: Inline[]; children: AnswerList[] })[];
};
export type AnswerBlock =
  | { type: 'paragraph' | 'heading'; inlines: Inline[] }
  | AnswerList
  | { type: 'code'; text: string };

// The only addresses an answer links to: a subject's page in the official catalog, the catalog's index of subjects,
// which the model names when no subject fits, and the school's class schedule, which the chat prompt has it link when an
// answer uses it (tests/test_answer_links.py compares the two). The index and the schedule take no anchor and nothing
// written onto them: followed by a character that would carry an address on (a letter, a digit or one of
// _ ~ % / # ? = & + @ $ * -), they are no link, so .../course-descriptions/cs without its slash, or with a %-escape,
// stays text rather than linking its first part. Sentence punctuation may follow them.
// 中文：回答里只有三种地址能点：官方目录的院系页、院系总表、学校的课表。提示词里要是多让模型给一种链接，这里也得加。
const END = String.raw`(?![A-Za-z0-9_~%/#?=&+@$*-])`;
const CATALOG = String.raw`https://catalog\.northeastern\.edu/course-descriptions/(?:[a-z]{2,8}/(?:#[A-Za-z0-9_-]{1,64})?|${END})`;
const SCHEDULE = String.raw`https://nubanner\.neu\.edu/StudentRegistrationSsb/ssb/term/termSelection\?mode=search${END}`;
const URL = `(?:${CATALOG}|${SCHEDULE})`;
const markdownLink = new RegExp(
  String.raw`\[([^\[\]\n]{1,200})\]\([ \t]{0,20}<?(${URL})>?(?:[ \t]{1,20}"[^"\n]{0,200}")?[ \t]{0,20}\)`,
  'gu',
);
const allowedTarget = new RegExp(`^${URL}$`, 'u');
const address = /^(?:[a-z][a-z\d+.-]*:|\/\/)\S+$/iu;
const autolink = new RegExp(`<(${URL})>`, 'gu');
const bareLink = new RegExp(URL, 'gu');
const code = /`([^`\n]+)`/gu;
const strong = /\*\*([^ \t\n*](?:[^*\n]*[^ \t\n*])?)\*\*/gu;
const fencePattern = /^ {0,3}(`{3,}|~{3,})(.*)$/u;
const plain = (v: string): Inline[] => (v ? [{ t: 'text', v }] : []);
function merge(nodes: Inline[]): Inline[] {
  const out: Inline[] = [];
  for (const node of nodes) {
    const previous = out.at(-1);
    if (previous?.t === 'text' && node.t === 'text') previous.v += node.v;
    else out.push(node);
  }
  return out;
}
// A long answer can exceed the argument limit of push(...nodes).
// 中文：长回答的节点数可能超过函数实参数量上限。
function append(target: Inline[], nodes: Inline[]) {
  for (const node of nodes) target.push(node);
}
function split(
  text: string,
  pattern: RegExp,
  make: (m: RegExpMatchArray) => Inline,
  rest: (text: string, offset: number) => Inline[],
): Inline[] {
  const nodes: Inline[] = [];
  let at = 0;
  for (const match of text.matchAll(pattern)) {
    append(nodes, rest(text.slice(at, match.index), at));
    nodes.push(make(match));
    at = match.index + match[0].length;
  }
  if (!at) return rest(text, 0);
  append(nodes, rest(text.slice(at), at));
  return nodes;
}
function links(text: string): Inline[] {
  const bare = (part: string) =>
    split(part, bareLink, (m) => ({ t: 'link', v: m[0], href: m[0] }), plain);
  const auto = (part: string) =>
    split(part, autolink, (m) => ({ t: 'link', v: m[1]!, href: m[1]! }), bare);
  return split(
    text,
    markdownLink,
    (m) => {
      const v = m[1]!;
      const href = m[2]!;
      // The label may be an address, in angle brackets even. 中文：标签可能本身就是网址，外面还可能套着尖括号。
      const label = v.replace(/^[\s<]+|[\s>]+$/gu, '');
      // The same page written another way (capitals, no final slash) links where it did before.
      // 中文：同一页换个写法（大写、少了结尾的斜杠），照旧链到原来的地方。
      const loose = (s: string) => s.toLowerCase().replace(/\/+$/u, '');
      if (!address.test(label) || loose(label) === loose(href))
        return { t: 'link', v, href };
      return allowedTarget.test(label)
        ? { t: 'link', v, href: label }
        : { t: 'text', v };
    },
    auto,
  );
}
// Looking for single stars, a link, any other address and an unsupported nested bold are passed over whole: a star in
// an address belongs to it, and cutting there would link the part before it.
// 中文：找单星号时，链接、别的网址和不支持的嵌套加粗整段跳过：网址里的星号是网址的，从那儿切开，前半截就变成能点的了。
const markers = new RegExp(
  markdownLink.source +
    String.raw`|(?:[hH][tT]{2}[pP][sS]?://|[wW]{3}\.)[^\s<>[\]"\p{Script=Han}\u3000-\u303F\uFF00-\uFFEF]+` +
    String.raw`|\*\*(?:[^*\n[]|\[(?![^[\]\n]*\]\()|\*(?!\*))*\*\*|\*+|\n`,
  'gu',
);
const boundary = (ch: string | undefined) =>
  ch === undefined ||
  (/[\s\p{Script=Han}\p{P}]/u.test(ch) && !/[_*\\]/u.test(ch));
function emphasis(text: string, source: string, offset: number): Inline[] {
  if (!text.includes('*')) return links(text);
  const nodes: Inline[] = [];
  let at = 0;
  let open = -1;
  for (const { 0: token, index } of text.matchAll(markers)) {
    if (/^[[hHwW]/u.test(token) && !token.includes('*')) continue;
    if (token !== '*') {
      open = -1;
      continue;
    }
    // A Han character can occupy two UTF-16 code units. 中文：有些汉字占两个 UTF-16 码元。
    const pos = offset + index;
    const before = [...source.slice(Math.max(0, pos - 2), pos)].at(-1);
    const after = [...source.slice(pos + 1, pos + 3)][0];
    if (open >= 0 && !/[\s\\]/u.test(before!) && boundary(after)) {
      append(nodes, links(text.slice(at, open)));
      nodes.push({
        t: 'em',
        c: merge(links(text.slice(open + 1, index))),
      });
      at = index + 1;
      open = -1;
    } else {
      // (2+1)*3*(1+1) is a sum: no opener after a bracket. 中文：算式里的星号不是斜体，右括号后面不算开头。
      const opens = before !== ')' && boundary(before);
      open = opens && after && !/[\s\\]/u.test(after) ? index : -1;
    }
  }
  append(nodes, links(text.slice(at)));
  return nodes;
}
export function answerInlines(text: string): Inline[] {
  const bold = (part: string) =>
    split(
      part,
      strong,
      (m) => ({ t: 'strong', c: merge(links(m[1]!)) }),
      (rest, offset) => emphasis(rest, part, offset),
    );
  return merge(split(text, code, (m) => ({ t: 'code', v: m[1]! }), bold));
}
export function answerBlocks(text: string): AnswerBlock[] {
  const blocks: AnswerBlock[] = [];
  let paragraph: string[] | null = null;
  const levels: { indent: number; list: AnswerList }[] = [];
  let lines: string[] = [];
  let fence: { marker: string; lines: string[] } | null = null;
  function finishItem() {
    if (lines.length) {
      levels.at(-1)!.list.items.push(answerInlines(lines.join('\n')));
      lines = [];
    }
  }
  function flush() {
    if (paragraph)
      blocks.push({
        type: 'paragraph',
        inlines: answerInlines(paragraph.join('\n')),
      });
    finishItem();
    levels.length = 0;
    paragraph = null;
  }
  function startItem(indent: number, start: number | null) {
    finishItem();
    // A partial dedent still belongs to the deeper list. 中文：退到两级之间仍在较深的那一级。
    while (levels.length > 1 && indent <= levels.at(-2)!.indent) levels.pop();
    const current = levels.at(-1);
    const ordered = start !== null;
    if (current && (indent < current.indent + 2 || levels.length === 3)) {
      if (current.list.ordered === ordered) {
        current.indent = indent;
        return;
      }
      levels.pop();
    }
    const list: AnswerList = { type: 'list', ordered, start, items: [] };
    const parent = levels.at(-1);
    if (parent) {
      const items = parent.list.items;
      const last = items.at(-1)!;
      if (Array.isArray(last))
        items[items.length - 1] = { inlines: last, children: [list] };
      else last.children.push(list);
    } else blocks.push(list);
    levels.push({ indent, list });
  }
  const trim = (s: string) => s.replace(/^[ \t]+|[ \t]+$/gu, '');
  for (const line of text
    .replaceAll('\r\n', '\n')
    .replaceAll('\r', '\n')
    .split('\n')) {
    if (fence) {
      const close = fencePattern.exec(line);
      if (
        close &&
        trim(close[2]!) === '' &&
        close[1]![0] === fence.marker[0] &&
        close[1]!.length >= fence.marker.length
      ) {
        blocks.push({ type: 'code', text: fence.lines.join('\n') });
        fence = null;
      } else fence.lines.push(line);
      continue;
    }
    const opening = fencePattern.exec(line);
    if (opening) {
      flush();
      fence = { marker: opening[1]!, lines: [] };
      continue;
    }
    if (/^[ \t]*$/u.test(line)) {
      flush();
      continue;
    }
    const heading = /^ {0,3}#{1,6}[ \t]+(.*?)[ \t]*$/u.exec(line);
    if (heading?.[1]) {
      flush();
      blocks.push({ type: 'heading', inlines: answerInlines(heading[1]) });
      continue;
    }
    const item = /^([ \t]*)(?:[-*+]|(\d{1,9})[.)])[ \t]+(.*)$/u.exec(line);
    if (item) {
      if (paragraph) flush();
      startItem(
        item[1]!.replaceAll('\t', '    ').length,
        item[2] ? Number(item[2]) : null,
      );
      lines.push(trim(item[3]!));
    } else if (levels.length) lines.push(trim(line));
    else {
      paragraph ??= [];
      paragraph.push(trim(line));
    }
  }
  if (fence) blocks.push({ type: 'code', text: fence.lines.join('\n') });
  flush();
  return blocks;
}
