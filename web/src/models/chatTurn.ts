import type { ChatEvent, ChatFailure, ScopeConfirmation } from '../api/chat';
import { STREAM_MESSAGES } from '../api/chatStream';
import type { ChatRequest } from '../api/chatStream';
import { parseChatMeta } from './chatMeta';
import type { ParsedMeta } from './chatMeta';

export interface Turn {
  id: number;
  question: string;
  allowSave: boolean;
  status:
    | 'waiting'
    | 'answering'
    | 'done'
    | 'stopped'
    | 'failed'
    | 'confirming'
    | 'expired';
  // Only while this question can be retried. 中文：仅在当前轮可确认时保留原请求。
  pending?: { request: ChatRequest; confirmation: ScopeConfirmation };
  // The language of this turn's scope question, kept after its choices expire.
  // 中文：本轮确认问题的语言，按钮失效以后仍保留，用来显示失效提示。
  scopeLang?: ScopeConfirmation['lang'];
  meta: ParsedMeta | null;
  text: string;
  error: { errorType: string; message: string } | null;
  failure: ChatFailure | null;
  receipt: unknown;
}
export function newTurn(
  id: number,
  question: string,
  allowSave: boolean,
): Turn {
  return {
    id,
    question,
    allowSave,
    status: 'waiting',
    meta: null,
    text: '',
    error: null,
    failure: null,
    receipt: null,
  };
}
export const isRunning = (turn: Turn) =>
  turn.status === 'waiting' || turn.status === 'answering';
export const INCOMPLETE = '回答流未完整结束；仅保留部分内容，请稍后手动重试。';
// The client's own sentences say that part of the answer is kept. With no word of it here, or only blanks, nothing is.
const SAY_KEPT: readonly string[] = Object.values(STREAM_MESSAGES);
const stoppedWith = (turn: Turn, message: string) =>
  turn.text.trim() === '' && SAY_KEPT.includes(message)
    ? '回答没有送到，请稍后重新提问。'
    : message;
export function turnReducer(turn: Turn, event: ChatEvent): Turn {
  if (turn.status === 'waiting' && event.type === 'meta')
    return { ...turn, status: 'answering', meta: parseChatMeta(event.meta) };
  if (turn.status !== 'answering') return turn;
  if (event.type === 'token') return { ...turn, text: turn.text + event.text };
  if (event.type === 'error')
    return {
      ...turn,
      status: 'stopped',
      error: {
        errorType: event.errorType,
        message: stoppedWith(turn, event.message),
      },
    };
  if (event.type === 'done')
    return { ...turn, status: 'done', receipt: event.feedback };
  return turn;
}
export function incompleteTurn(turn: Turn): Turn {
  return {
    ...turn,
    status: 'stopped',
    error: {
      errorType: 'incomplete_stream',
      message: stoppedWith(turn, INCOMPLETE),
    },
  };
}
