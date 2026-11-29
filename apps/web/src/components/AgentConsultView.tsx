import { useEffect, useRef, useState, type FormEvent } from 'react';
import { AnimatePresence, motion, useReducedMotion } from 'motion/react';
import { ArrowUp, Brain, Clock, Layers, Plane, RotateCcw, Sparkles } from 'lucide-react';
import dopagakiMarkUrl from '@/assets/dopagaki-mark.png';
import type { Lang } from '@/types.ts';
import { copy } from '@/components/agent/copy';
import { MemorySheet } from '@/components/agent/MemorySheet';
import type { Send } from '@/components/agent/Questions';
import { Turns } from '@/components/agent/Turns';
import { failed, type AgentChat, type Turn } from '@/components/agent/useAgentChat';
import '@/components/agent/agent.css';
import '@/components/agent/dopa-agent-ui.css';

type Phase = 'pending' | 'streaming' | 'settled';
type StarterIconKind = 'bundle' | 'travel' | 'jp' | 'quick';

const phaseOf = (turn: Turn): Phase =>
  turn.reply || failed(turn.status) ? 'settled' : turn.streamed?.trim() ? 'streaming' : 'pending';

function StarterIcon({ icon }: { icon: StarterIconKind }) {
  switch (icon) {
    case 'bundle':
      return <Layers size={14} strokeWidth={2.2} />;
    case 'travel':
      return <Plane size={14} strokeWidth={2.2} />;
    case 'jp':
      return <Sparkles size={14} strokeWidth={2.2} />;
    case 'quick':
      return <Clock size={14} strokeWidth={2.2} />;
  }
}

/**
 * AI 상담 탭. 에이전트 대화(POST /api/agent/chat/stream) 하나로 상담한다(설계 문서 1장, ADR 0002, #44).
 * 답변 글은 만들어지는 대로 보여 주고, 에이전트가 답하지 못하면 시세표로 안내한다(FR-08).
 */
export function AgentConsultView({
  lang,
  chat,
  savedIds,
  onToggleSaveClinic,
  onOpenClinic,
  onOpenPriceTable,
  onHaptic
}: {
  lang: Lang;
  /** App이 가진 대화. 다른 탭에 다녀와도 대화가 남는다. */
  chat: AgentChat;
  savedIds?: string[];
  onToggleSaveClinic?: (placeId: string, menuIds?: string[]) => void;
  onOpenClinic?: (placeId: string, menuIds: string[], options?: { booking?: boolean }) => void;
  onOpenPriceTable: () => void;
  onHaptic: () => void;
}) {
  const t = copy[lang];
  const reducedMotion = useReducedMotion();
  const [draft, setDraft] = useState('');
  const [memoryOpen, setMemoryOpen] = useState(false);
  const tooLong = [...draft.trim()].length > 2000;
  const inputRef = useRef<HTMLInputElement>(null);
  const log = useRef<HTMLDivElement>(null);
  const followLatestRef = useRef(false);
  // 턴마다 마지막으로 본 단계. 처음 그릴 때는 이미 있는 대화로 스크롤하지 않는다.
  const seen = useRef<Map<number, Phase>>(null);
  seen.current ??= new Map(chat.turns.map(turn => [turn.id, phaseOf(turn)]));

  const lastTurn = chat.turns.length > 0 ? chat.turns[chat.turns.length - 1] : null;
  const scrollBehavior: ScrollBehavior = reducedMotion ? 'auto' : 'smooth';

  // 사용자가 위로 직접 스크롤하면 자동 추적을 즉시 멈춘다.
  useEffect(() => {
    let lastTouchY = 0;
    const onWheel = (e: WheelEvent) => {
      if (e.deltaY < -8) followLatestRef.current = false;
    };
    const onTouchStart = (e: TouchEvent) => {
      lastTouchY = e.touches[0]?.clientY ?? 0;
    };
    const onTouchMove = (e: TouchEvent) => {
      const y = e.touches[0]?.clientY ?? lastTouchY;
      if (y - lastTouchY > 18) followLatestRef.current = false;
      lastTouchY = y;
    };
    window.addEventListener('wheel', onWheel, { passive: true });
    window.addEventListener('touchstart', onTouchStart, { passive: true });
    window.addEventListener('touchmove', onTouchMove, { passive: true });
    return () => {
      window.removeEventListener('wheel', onWheel);
      window.removeEventListener('touchstart', onTouchStart);
      window.removeEventListener('touchmove', onTouchMove);
    };
  }, []);

  // 새로 보낸 턴, 스트리밍 글, 완료 응답·카드가 입력창 아래로 가리지 않도록 부드럽게 맞춘다.
  useEffect(() => {
    const known = seen.current!;
    let changedTurnId: number | null = null;
    let changedPhase: Phase | null = null;
    for (const turn of chat.turns) {
      const phase = phaseOf(turn);
      const before = known.get(turn.id);
      known.set(turn.id, phase);
      if (before !== phase) {
        changedTurnId = turn.id;
        changedPhase = phase;
      }
    }

    if (!lastTurn) return;
    if (changedPhase === 'pending') {
      followLatestRef.current = true;
    }
    if (!followLatestRef.current) return;

    const targetTurnId = changedTurnId ?? lastTurn.id;
    const isSettled = phaseOf(lastTurn) === 'settled';
    const isStreaming = phaseOf(lastTurn) === 'streaming';

    let raf2 = 0;
    const raf1 = window.requestAnimationFrame(() => {
      raf2 = window.requestAnimationFrame(() => {
        if (!followLatestRef.current) return;
        const turnEl = log.current?.querySelector(`[data-turn="${targetTurnId}"]`);
        if (!turnEl) return;
        const topMargin = 76;
        const bottomSafe = window.innerHeight - 138;

        if (changedPhase === 'pending') {
          const rect = turnEl.getBoundingClientRect();
          const targetTop = Math.max(0, window.scrollY + rect.top - topMargin);
          window.scrollTo({ top: targetTop, behavior: scrollBehavior });
          return;
        }

        const botEl = turnEl.querySelector('.dopa-agent-turn-reply') ?? turnEl;
        const rect = botEl.getBoundingClientRect();

        if (isSettled) {
          if (rect.top < topMargin || rect.top > window.innerHeight * 0.45 || rect.bottom > bottomSafe) {
            const targetTop = Math.max(0, window.scrollY + rect.top - topMargin);
            window.scrollTo({ top: targetTop, behavior: scrollBehavior });
          }
          followLatestRef.current = false;
        } else if (isStreaming && rect.bottom > bottomSafe) {
          const maxTopForBot = Math.max(0, window.scrollY + rect.top - topMargin);
          const desiredTop = Math.min(
            maxTopForBot,
            Math.max(0, window.scrollY + (rect.bottom - bottomSafe))
          );
          if (desiredTop > window.scrollY + 8) {
            window.scrollTo({ top: desiredTop, behavior: scrollBehavior });
          }
        }
      });
    });

    return () => {
      window.cancelAnimationFrame(raf1);
      if (raf2) window.cancelAnimationFrame(raf2);
    };
  }, [chat.turns, lastTurn?.id, lastTurn?.streamed, lastTurn?.reply, lastTurn?.status, scrollBehavior]);

  const send: Send = (value, answers) => {
    inputRef.current?.blur();
    if (chat.send(value, answers) !== undefined) {
      followLatestRef.current = true;
      onHaptic();
    }
  };

  const submit = (event: FormEvent) => {
    event.preventDefault();
    if (tooLong || !draft.trim()) return;
    send(draft);
    setDraft('');
  };

  return (
    <div className="dopa-chat-shell" id="concierge-view">
      <header className="dopa-chat-head">
        <div className="dopa-chat-brand">
          <img
            src={dopagakiMarkUrl}
            alt=""
            className="dopa-chat-avatar"
            width={28}
            height={28}
            aria-hidden="true"
          />
          <div className="dopa-chat-title-wrap">
            <h1 className="dopa-chat-title">{t.shortTitle}</h1>
            <span className="dopa-chat-pill">{t.headerPill}</span>
          </div>
        </div>
        <div className="dopa-head-actions">
          {/* 기억한 조건은 대화가 없어도 보고 지울 수 있다(ADR 0019). */}
          <button
            type="button"
            className="dopa-memory-btn"
            aria-label={t.memoryButton}
            title={t.memoryButton}
            onClick={() => {
              onHaptic();
              setMemoryOpen(true);
            }}
          >
            <Brain size={14} strokeWidth={2.2} />
          </button>
          {chat.turns.length > 0 && (
            <button
              type="button"
              className="dopa-reset-btn"
              aria-label={t.restart}
              title={t.restart}
              onClick={() => {
                onHaptic();
                followLatestRef.current = false;
                seen.current?.clear();
                chat.reset();
                setDraft('');
              }}
            >
              <RotateCcw size={13} strokeWidth={2.2} />
              <span>{t.restartShort}</span>
            </button>
          )}
        </div>
      </header>

      <MemorySheet
        open={memoryOpen}
        onOpenChange={setMemoryOpen}
        lang={lang}
        hasTurns={chat.turns.length > 0}
        onRestart={() => {
          followLatestRef.current = false;
          seen.current?.clear();
          chat.reset();
          setDraft('');
        }}
      />

      <div className="dopa-chat-scroll">
        <div className="dopa-chat-content" ref={log} aria-live="polite">
          <AnimatePresence mode="wait">
            {chat.turns.length === 0 ? (
              <motion.section
                key="welcome"
                className="dopa-welcome"
                initial={reducedMotion ? false : { opacity: 0, y: 8 }}
                animate={{ opacity: 1, y: 0 }}
                exit={reducedMotion ? undefined : { opacity: 0, y: -6 }}
                transition={{ duration: 0.2, ease: [0.23, 1, 0.32, 1] }}
              >
                <p className="dopa-welcome-eyebrow">{t.welcomeEyebrow}</p>
                <h2 className="dopa-welcome-title">{t.welcomeTitle}</h2>
                <p className="dopa-welcome-sub">{t.welcomeSub}</p>

                <div className="dopa-starters-block">
                  <span className="dopa-starters-label">{t.startersLabel}</span>
                  <div className="dopa-starters" role="list">
                    {t.starters.map(starter => (
                      <motion.button
                        key={starter.id}
                        type="button"
                        className={`dopa-starter-chip${starter.icon === 'bundle' ? ' is-featured' : ''}`}
                        whileTap={reducedMotion ? undefined : { scale: 0.985 }}
                        onClick={() => send(starter.text)}
                      >
                        <span className="dopa-starter-icon" aria-hidden="true">
                          <StarterIcon icon={starter.icon} />
                        </span>
                        <span className="dopa-starter-body">
                          <span className="dopa-starter-tag">{starter.tag}</span>
                          <span className="dopa-starter-text">{starter.text}</span>
                        </span>
                      </motion.button>
                    ))}
                  </div>
                </div>
              </motion.section>
            ) : (
              <div key="thread" className="dopa-thread">
                <Turns
                  turns={chat.turns}
                  lang={lang}
                  send={send}
                  savedIds={savedIds}
                  onToggleSaveClinic={onToggleSaveClinic}
                  onOpenClinic={onOpenClinic}
                  onPriceTable={onOpenPriceTable}
                />
              </div>
            )}
          </AnimatePresence>
        </div>
      </div>

      <form className="dopa-composer" onSubmit={submit}>
        <div className="dopa-composer-pill">
          <input
            ref={inputRef}
            id="cg-ask-input"
            type="text"
            value={draft}
            onChange={event => setDraft(event.target.value)}
            placeholder={t.consultPlaceholder}
            autoComplete="off"
            enterKeyHint="send"
            aria-label={t.message}
            aria-invalid={tooLong}
          />
          <button
            type="submit"
            className="dopa-send-btn"
            disabled={!draft.trim() || tooLong}
            aria-label={t.send}
          >
            <ArrowUp size={17} strokeWidth={2.5} />
          </button>
        </div>
        <p className="dopa-composer-note" role={tooLong ? 'alert' : undefined}>
          {tooLong ? t.tooLong : t.consultNote}
        </p>
      </form>
    </div>
  );
}
