import { useEffect, useMemo, useRef, useState } from 'react';
import { motion, useReducedMotion } from 'motion/react';
import type { Schemas } from '@repo/api-client';
import { DopaThinkingOrb, type DopaOrbPhase } from './DopaThinkingOrb';
import { AnswerText, Reply } from './Reply';
import { PriceTableLink } from './PriceTableLink';
import type { Send } from './Questions';
import { copy } from './copy';
import { failed, type Turn } from './useAgentChat';

/**
 * 서버 금액 검증을 통과한 문장 단위 delta를 60fps requestAnimationFrame으로
 * 부드럽게 흘려 보여 준다(reducedMotion 또는 오류 시 즉시 전체 표시).
 */
function SmoothStreamText({ text, active }: { text: string; active: boolean }) {
  const reducedMotion = useReducedMotion();
  const chars = useMemo(() => Array.from(text), [text]);
  const [shown, setShown] = useState(() => (reducedMotion || !active ? chars.length : 0));
  const shownRef = useRef(shown);
  shownRef.current = shown;

  useEffect(() => {
    if (reducedMotion || !active) {
      shownRef.current = chars.length;
      setShown(chars.length);
      return;
    }
    if (shownRef.current >= chars.length) return;
    let raf = 0;
    let lastTs = 0;
    const tick = (ts: number) => {
      if (!lastTs) lastTs = ts;
      if (ts - lastTs >= 16) {
        lastTs = ts;
        const backlog = chars.length - shownRef.current;
        if (backlog <= 0) return;
        const next = Math.min(
          chars.length,
          shownRef.current + Math.max(2, Math.ceil(backlog / 10))
        );
        shownRef.current = next;
        setShown(next);
        if (next >= chars.length) return;
      }
      raf = window.requestAnimationFrame(tick);
    };
    raf = window.requestAnimationFrame(tick);
    return () => window.cancelAnimationFrame(raf);
  }, [chars.length, active, reducedMotion]);

  const displayed = shown >= chars.length ? text : chars.slice(0, shown).join('');
  return <AnswerText text={displayed || '\u200B'} />;
}

/**
 * 사용자 말과 에이전트 답을 차례로 그린다.
 * 대기·스트리밍 중에는 도파 탐색 오브가 움직이고, 최종 응답이 도착하면 도파민 버스트로 전환된다.
 * 답이 없거나 끊기면 상태와 시세표 안내를 보여 준다(FR-08).
 */
export function Turns({
  turns,
  lang,
  send,
  savedIds,
  onToggleSaveClinic,
  onOpenClinic,
  onPriceTable
}: {
  turns: Turn[];
  lang: Schemas['ChatRequest']['lang'];
  send: Send;
  savedIds?: string[];
  onToggleSaveClinic?: (placeId: string, menuIds?: string[]) => void;
  onOpenClinic?: (placeId: string, menuIds: string[], options?: { booking?: boolean }) => void;
  onPriceTable?: () => void;
}) {
  const t = copy[lang];
  const ja = lang === 'ja';
  const reducedMotion = useReducedMotion();

  return turns.map(turn => {
    const hasStream = Boolean(turn.streamed?.trim());
    const isFailed = failed(turn.status);
    const hasResultCards = Boolean(
      turn.reply?.cards.some(
        c =>
          c.kind === 'recommendation' ||
          c.kind === 'bundle' ||
          c.kind === 'booking' ||
          c.kind === 'trip_plan'
      )
    );
    const phase: DopaOrbPhase = turn.reply
      ? turn.reply.fallback
        ? 'calm'
        : 'bliss'
      : isFailed || !turn.status
        ? 'calm'
        : hasStream
          ? 'streaming'
          : 'thinking';

    const statusText =
      phase === 'thinking'
        ? turn.status === 'waiting'
          ? (ja ? '前の質問が終わるのを待っています…' : '앞선 질문이 끝나기를 기다리는 중…')
          // 서버에 새 단계가 생겼는데 화면이 이전 버전이면 문구가 없으므로 기본 문구로 둔다.
          : (turn.stage && t.progress[turn.stage]) ||
            (ja ? 'ドパがソウル137院の公式価格を探索中…' : '도파가 서울 137곳 공식가 쏙쏙 찾는 중…')
        : phase === 'streaming'
          ? (ja ? 'おトク発見！要点だけぎゅっと整理中…' : '도파민 팡! 핵심만 쏙 정리 중…')
          : undefined;

    const doneLabel =
      phase === 'bliss'
        ? hasResultCards
          ? (ja ? 'ドパミンMAX！最安みつけたよ' : '도파민 팡! 최저가 찾았어요')
          : (ja ? 'ドパミンMAX！要点まとめたよ' : '도파민 팡! 핵심 정리 완료')
        : undefined;

    return (
      <motion.section
        data-turn={turn.id}
        key={turn.id}
        className="agent-turn"
        initial={reducedMotion ? false : { opacity: 0, y: 8 }}
        animate={{ opacity: 1, y: 0 }}
        transition={{ duration: 0.18, ease: [0.23, 1, 0.32, 1] }}
      >
        {turn.answers?.length ? (
          <dl className="agent-user agent-user-answers">
            {turn.answers.map((item, index) => (
              <div key={index}>
                <dt>{item.question}</dt>
                <dd>{item.answer}</dd>
              </div>
            ))}
          </dl>
        ) : (
          <p className="agent-user">{turn.message}</p>
        )}

        <div className="dopa-agent-turn-reply">
          <DopaThinkingOrb
            phase={phase}
            statusText={statusText}
            doneLabel={doneLabel}
            brandName={t.counselor}
            isJa={ja}
          />

          {turn.reply ? (
            <Reply
              lang={lang}
              reply={turn.reply}
              send={send}
              wasStreamed={hasStream}
              savedIds={savedIds}
              onToggleSaveClinic={onToggleSaveClinic}
              onOpenClinic={onOpenClinic}
              onPriceTable={onPriceTable}
            />
          ) : (
            <>
              {hasStream && (
                <div className="agent-reply agent-streaming" aria-busy={!isFailed}>
                  <SmoothStreamText text={turn.streamed!} active={!isFailed} />
                </div>
              )}
              {isFailed && (
                <div className="agent-status">
                  <small role="status">
                    {turn.status && t[turn.status]} {turn.httpStatus && '(' + turn.httpStatus + ')'}
                  </small>
                  <PriceTableLink lang={lang} onClick={onPriceTable} />
                </div>
              )}
            </>
          )}
        </div>
      </motion.section>
    );
  });
}
