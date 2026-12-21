import { useCallback, useEffect, useRef, useState } from 'react';
import type { AskOptions } from '../../api/chat';
import type { ChatRequest } from '../../api/chatStream';
import {
  confirmationFor,
  isChatFailure,
  UNKNOWN_FAILURE,
} from '../../models/chatFailure';
import {
  incompleteTurn,
  isRunning,
  newTurn,
  turnReducer,
} from '../../models/chatTurn';
import type { Turn } from '../../models/chatTurn';

interface Attempt extends AskOptions {
  request?: ChatRequest;
  retry?: Turn | undefined;
}

interface ActiveRequest {
  controller: AbortController;
  replay: boolean;
  acceptChoices: boolean;
}

// Release the request and its history once a button becomes obsolete.
// 中文：旧轮不再保留候选、原始请求或那次随请求发送的历史。
function expireLast(turns: readonly Turn[]): readonly Turn[] {
  const last = turns.at(-1);
  if (!last || (last.status !== 'confirming' && !isRunning(last))) return turns;
  // Keep what was already on screen. 中文：保留已经显示的部分回答，丢弃后续事件。
  if (last.status === 'answering')
    return [...turns.slice(0, -1), incompleteTurn(last)];
  const expired: Turn = {
    ...newTurn(last.id, last.question, false),
    status: 'expired',
    ...(last.scopeLang ? { scopeLang: last.scopeLang } : {}),
  };
  return [...turns.slice(0, -1), expired];
}

export function useConversation() {
  const [turns, setTurns] = useState<readonly Turn[]>([]);
  const [busy, setBusy] = useState(false);
  const owner = useRef<ActiveRequest | null>(null);
  const pending = useRef<Turn | null>(null);
  const mounted = useRef(false);
  const nextId = useRef(1);
  useEffect(() => {
    mounted.current = true;
    return () => {
      mounted.current = false;
      pending.current = null;
      owner.current?.controller.abort();
      owner.current = null;
    };
  }, []);
  const ask = useCallback((attempt: Attempt) => {
    const { question, allowSave, source, request, retry } = attempt;
    if (!mounted.current || owner.current !== null) return;
    // Identity also changes across pages of the same turn. Lock before starting the source.
    // 中文：同一轮翻页也换对象。启动请求前同步锁住，旧点击和连点都无效。
    if (retry && pending.current !== retry) return;
    pending.current = null;
    const controller = new AbortController();
    const job = { controller, replay: !!retry, acceptChoices: true };
    owner.current = job;
    let current: Turn = {
      ...newTurn(retry?.id ?? nextId.current++, question, allowSave),
      // A replay keeps the language of the question it answers. 中文：重问沿用那次确认问题的语言。
      ...(retry?.scopeLang ? { scopeLang: retry.scopeLang } : {}),
    };
    const initial = current;
    setTurns((previous) =>
      retry
        ? [...previous.slice(0, -1), initial]
        : [...expireLast(previous), initial],
    );
    setBusy(true);
    const active = () =>
      mounted.current && owner.current === job && !controller.signal.aborted;
    const update = () => {
      const snapshot = current;
      if (active())
        setTurns((previous) =>
          previous.map((turn) => (turn.id === snapshot.id ? snapshot : turn)),
        );
    };
    void (async () => {
      let received = false;
      try {
        for await (const event of source(controller.signal)) {
          if (!active()) return;
          received = true;
          current = turnReducer(current, event);
          update();
          if (!isRunning(current)) break;
        }
        if (active() && isRunning(current)) {
          current = incompleteTurn(current);
          update();
        }
      } catch (failure) {
        if (!active()) return;
        if (received) {
          current = incompleteTurn(current);
        } else {
          const error = isChatFailure(failure) ? failure : UNKNOWN_FAILURE;
          const confirmation = request ? confirmationFor(request, error) : null;
          if (confirmation && !job.acceptChoices) {
            current = {
              ...current,
              status: 'expired',
              scopeLang: confirmation.lang,
            };
          } else if (request && confirmation) {
            current = {
              ...current,
              status: 'confirming',
              pending: { request, confirmation },
              scopeLang: confirmation.lang,
            };
            pending.current = current;
          } else {
            current = { ...current, status: 'failed', failure: error };
          }
        }
        update();
      } finally {
        if (owner.current === job) {
          owner.current = null;
          if (mounted.current) setBusy(false);
        }
      }
    })();
  }, []);
  const invalidate = useCallback(() => {
    const job = owner.current;
    // A change invalidates buttons and their replays. Ordinary answers keep
    // streaming, but a late confirmation can no longer offer the old choices.
    // 中文：换选择只取消待确认和重问。普通回答继续接收，迟到的候选不再显示。
    if (job && !job.replay) {
      job.acceptChoices = false;
      return;
    }
    if (!job && !pending.current) return;
    pending.current = null;
    job?.controller.abort();
    owner.current = null;
    setTurns(expireLast);
    setBusy(false);
  }, []);
  // R3e: the conversation belongs to who is looking, so a logout or another person's login empties it. The question on
  // its way is cancelled first; its stream then updates nothing (it is no longer the owner).
  const reset = useCallback(() => {
    pending.current = null;
    owner.current?.controller.abort();
    owner.current = null;
    setBusy(false);
    setTurns([]);
  }, []);
  return { turns, busy, ask, invalidate, reset };
}
