// R3c's consumption contract. Since R3e the stream's events and a refusal's failure are R2b's own (chatStream.ts,
// client.ts), so R3c's components read exactly what streamChat gives; the rest is the page's view of meta and of the
// feedback receipt.
import type { ApiFailure } from './load';
import type { ChatEvent } from './chatStream';
import type { Schemas } from './types';

export type { ChatEvent };
export type ScopeCandidate = Schemas['ScopeCandidate'];
export type ScopeChoice = Schemas['ScopeChoice'];
// HTTP detail stays out of the UI. 中文：只留核验后的确认字段，不保存错误原文。
export type ScopeConfirmation = Omit<Schemas['ScopeConfirmation'], 'detail'>;
export type ChatFailure = ApiFailure & {
  confirmation?: ScopeConfirmation | null;
};
export interface ChatResult {
  course_id: string;
  primary_code: string;
  primary_name: string;
  score: number;
  answer_evidence?: unknown;
}
export interface ChatMeta {
  matched_via: string;
  results: ChatResult[];
  notices?: unknown;
  plan_context?: unknown;
}
export interface FeedbackReceipt {
  answer_id: string;
  answer_sha256: string;
  feedback_token: string;
}
export type ChatSource = (signal: AbortSignal) => AsyncIterable<ChatEvent>;
export interface AskOptions {
  question: string;
  allowSave: boolean;
  source: ChatSource;
}
export type FeedbackVote = FeedbackReceipt & { rating: 'up' | 'down' };
