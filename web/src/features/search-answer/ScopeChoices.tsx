import { useId } from 'react';
import type { ScopeConfirmation } from '../../api/chat';
import { Button } from '../../components/Button';
import { scopeQuestion } from '../../models/chatFailure';
import styles from './SearchConversation.module.css';

interface Props {
  confirmation: ScopeConfirmation;
  busy: boolean;
  onChoose: (id: string) => void;
}

// Use the same controls as follow-ups, with server labels as plain text.
// 中文：复用追问按钮和换行样式，服务端文字不解析为标记或链接。
export function ScopeChoices({ confirmation, busy, onChoose }: Props) {
  const prompt = useId();
  return (
    <div className={styles.response} lang={confirmation.lang}>
      <p id={prompt} className={styles.note}>
        {scopeQuestion(confirmation)}
      </p>
      <div className={styles.actions} role="group" aria-labelledby={prompt}>
        {confirmation.candidates.map(({ id, label }) => (
          <Button
            key={id}
            size="sm"
            disabled={busy}
            onClick={(event) => {
              // A fast reply may already have replaced this page of buttons.
              // 中文：双击第二下可能落到下一页。键盘点击的 detail 为零。
              if (event.detail <= 1) onChoose(id);
            }}
          >
            {label}
          </Button>
        ))}
      </div>
    </div>
  );
}
