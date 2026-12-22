import type { FeedbackVote } from '../../api/chat';
import type { Turn } from '../../models/chatTurn';
import { isRunning } from '../../models/chatTurn';
import { BAD_RESULTS } from '../../models/chatMeta';
import { oneLine } from '../../models/courseDetailFormat';
import {
  chatFailureMessage,
  expiredScopeNote,
  scopeQuestion,
  UNKNOWN_FAILURE,
} from '../../models/chatFailure';
import { Button } from '../../components/Button';
import { AnswerText } from './AnswerText';
import { AnswerFeedback } from './AnswerFeedback';
import { ScopeChoices } from './ScopeChoices';
import { PlanPosition, RelatedCourses, SearchText } from './SearchParts';
import styles from './SearchConversation.module.css';

export interface SearchConversationProps {
  turns: readonly Turn[];
  busy: boolean;
  feedbackEnabled: boolean;
  onViewCourse: (courseId: string) => void;
  onFollowUp: (question: string) => void;
  onChooseScope?: (turn: Turn, id: string) => void;
  onFeedback: (vote: FeedbackVote) => Promise<unknown>;
}
// tests/test_followup_chips.py reads these generic questions, including the fallback, to check context routing.
// 中文：测试从这里读取所有不带课号的追问，包括兜底问法，检查是否沿用上一轮的课程。
export const SINGLE_FOLLOWUPS = [
  '这门课讲什么内容？',
  '这门课作业量大吗？',
  '这门课的先修要求是什么？',
] as const;
export const MULTI_FOLLOWUPS = [
  '这几门课怎么选？',
  '这几门课里哪门最适合零基础？',
  '这几门课里第一门的先修要求是什么？',
] as const;
function multiFollowUps(firstCode: string) {
  // The prose can start with a different course. Name the first card only when its code fits the query normalizer.
  // 中文：回答正文可能先提到另一门课。只有列表首项的课号符合查询解析格式时，才用它提问。
  const code = oneLine(firstCode).trim();
  if (!/^[A-Za-z]{2,4}[ \t]?\d{4}[A-Za-z]?$/.test(code)) return MULTI_FOLLOWUPS;
  const [choice, beginner] = MULTI_FOLLOWUPS;
  return [choice, beginner, `${code} 的先修要求是什么？`];
}
export const SCHEDULE_NOTICE =
  '该项目已有版本化培养方案规则，但没有经过核验的学期安排；以上只是检索到的相关课程，不是官方的第一学期/基础课方案。具体规则请到「培养方案」页查看。';
const SCHEDULE_NOTICE_NO_RESULTS =
  '该项目已有版本化培养方案规则，但没有经过核验的学期安排；这次也没有检索到相关课程。具体规则请到「培养方案」页查看。';
export function SearchConversation({
  turns,
  busy,
  feedbackEnabled,
  onViewCourse,
  onFollowUp,
  onChooseScope,
  onFeedback,
}: SearchConversationProps) {
  const last = turns.at(-1);
  const pending =
    last?.status === 'confirming' ? last.pending?.confirmation : null;
  const expired = last?.status === 'expired' ? last : null;
  const announcement = busy
    ? '正在回答…'
    : last?.status === 'done'
      ? '回答完成。'
      : last?.status === 'stopped'
        ? '回答没有完成。'
        : last?.status === 'failed'
          ? chatFailureMessage(last.failure ?? UNKNOWN_FAILURE)
          : pending
            ? scopeQuestion(pending)
            : expired
              ? expiredScopeNote(expired.scopeLang)
              : '';
  return (
    <div
      className={styles.conversation}
      aria-label="搜索对话"
      data-search-conversation
    >
      <p
        className={styles.srOnly}
        role="status"
        aria-label="回答状态"
        lang={pending?.lang ?? expired?.scopeLang}
      >
        {announcement}
      </p>
      {turns.map((turn, index) => (
        <section
          key={turn.id}
          className={styles.turn}
          aria-label={`第 ${index + 1} 轮问答`}
        >
          <p data-kind="question" className={styles.question}>
            {turn.question}
          </p>
          {turn.status === 'confirming' ? (
            turn === last &&
            pending &&
            onChooseScope && (
              <ScopeChoices
                confirmation={pending}
                busy={busy}
                onChoose={(id) => onChooseScope(turn, id)}
              />
            )
          ) : turn.status === 'expired' ? (
            // Say why this question has no answer. 中文：说明这一问为什么没有回答。
            <div className={styles.response} lang={turn.scopeLang}>
              <p className={styles.note}>{expiredScopeNote(turn.scopeLang)}</p>
            </div>
          ) : turn.status === 'failed' ? (
            <SearchText kind="failure">
              {chatFailureMessage(turn.failure ?? UNKNOWN_FAILURE)}
            </SearchText>
          ) : (
            <article
              aria-label={`第 ${index + 1} 轮回答`}
              aria-busy={isRunning(turn)}
              className={styles.response}
            >
              {turn.text !== '' && <AnswerText text={turn.text} />}
              {turn.status === 'waiting' && (
                <p className={styles.note}>正在查找相关的课…</p>
              )}
              {turn.status === 'answering' && turn.text === '' && (
                <p className={styles.note}>正在生成回答…</p>
              )}
              {turn.error && (
                <SearchText kind="stream_error">
                  {turn.error.message}
                </SearchText>
              )}
              {turn.meta?.kind === 'ok' && (
                <>
                  {/* Missing-plan notices arrive as text. Ignore unknown codes.
                      中文：无方案的固定正文由服务端发送，不重复提示，未知码略过。 */}
                  {Array.isArray(turn.meta.notices) &&
                    turn.meta.notices.map((code, n) =>
                      code === 'program_schedule_unverified' ? (
                        <SearchText kind="notice" key={n}>
                          {turn.meta?.kind === 'ok' &&
                          turn.meta.results.length > 0
                            ? SCHEDULE_NOTICE
                            : SCHEDULE_NOTICE_NO_RESULTS}
                        </SearchText>
                      ) : null,
                    )}
                  <PlanPosition meta={turn.meta} />
                  <RelatedCourses
                    meta={turn.meta}
                    onViewCourse={onViewCourse}
                  />
                </>
              )}
              {turn.meta?.kind === 'invalid' && (
                <SearchText kind="failure">{BAD_RESULTS}</SearchText>
              )}
              <AnswerFeedback
                turn={turn}
                feedbackEnabled={feedbackEnabled}
                onFeedback={onFeedback}
              />
              {index === turns.length - 1 &&
                (turn.status === 'done' || turn.status === 'stopped') &&
                turn.meta?.kind === 'ok' &&
                turn.meta.results.length > 0 &&
                !['rejected', 'empty'].includes(turn.meta.matched_via) && (
                  <div
                    className={styles.actions}
                    role="group"
                    aria-label="接着问"
                  >
                    {(turn.meta.results.length === 1
                      ? SINGLE_FOLLOWUPS
                      : multiFollowUps(turn.meta.results[0]!.primary_code)
                    ).map((text) => (
                      <Button
                        key={text}
                        size="sm"
                        data-kind="followup"
                        disabled={busy}
                        onClick={() => onFollowUp(text)}
                      >
                        {text}
                      </Button>
                    ))}
                  </div>
                )}
            </article>
          )}
        </section>
      ))}
    </div>
  );
}
