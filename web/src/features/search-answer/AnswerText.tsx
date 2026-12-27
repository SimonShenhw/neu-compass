import { answerBlocks } from '../../models/answerText';
import type { AnswerList, Inline } from '../../models/answerText';
import styles from './SearchConversation.module.css';

function Inlines({ nodes }: { nodes: Inline[] }) {
  return nodes.map((node, index) => {
    if (node.t === 'text') return node.v;
    if (node.t === 'code') return <code key={index}>{node.v}</code>;
    if (node.t === 'strong' || node.t === 'em') {
      const Tag = node.t;
      return (
        <Tag key={index}>
          <Inlines nodes={node.c} />
        </Tag>
      );
    }
    return (
      <a key={index} href={node.href} target="_blank" rel="noopener noreferrer">
        {node.v}
      </a>
    );
  });
}
function List({ list }: { list: AnswerList }) {
  const Tag = list.ordered ? 'ol' : 'ul';
  return (
    <Tag data-answer-block="list" start={list.start ?? undefined}>
      {list.items.map((item, index) => (
        <li key={index}>
          <Inlines nodes={Array.isArray(item) ? item : item.inlines} />
          {!Array.isArray(item) &&
            item.children.map((child, i) => <List key={i} list={child} />)}
        </li>
      ))}
    </Tag>
  );
}
export function AnswerText({ text }: { text: string }) {
  return (
    <div data-kind="answer" className={styles.answer}>
      {answerBlocks(text).map((block, index) => {
        if (block.type === 'code')
          return (
            <pre key={index} data-answer-block="code">
              <code>{block.text}</code>
            </pre>
          );
        if (block.type === 'list') return <List key={index} list={block} />;
        return (
          <p
            key={index}
            data-answer-block={block.type}
            className={
              block.type === 'heading' ? styles.modelHeading : undefined
            }
          >
            <Inlines nodes={block.inlines} />
          </p>
        );
      })}
    </div>
  );
}
