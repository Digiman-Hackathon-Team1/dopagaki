import { useCallback, useEffect, useRef, useState } from 'react';
import { EventSourceParserStream } from 'eventsource-parser/stream';
import { Bell, BellOff, CalendarCheck, Copy, KeyRound, Percent, RefreshCw } from 'lucide-react';
import { api, type Schemas } from '@repo/api-client';
import { formatKrw } from '@/lib/calc.ts';

// 병원 예약 확인(?view=partner&place=<id>#key=<키>)과 어드민 매출(?view=admin) 화면. 한국어만 쓴다.

type Booking = Schemas['Booking'];
type Status = Booking['status'];

const STATUS_LABEL: Record<Status, string> = {
  requested: '확인 대기',
  confirmed: '확정',
  cancelled: '취소'
};
const SLOT_LABEL: Record<Booking['timeSlot'], string> = {
  any: '시간 무관',
  morning: '오전',
  afternoon: '오후',
  evening: '저녁'
};
const KEY_STORE = 'dopa-backoffice-key';
const SOUND_STORE = 'dopa-backoffice-sound';

// 새 예약 알림음: 사인파 두 음(E5 → B5)을 바쁜 접수대에서도 들리게, 천천히 사라지게 낸다. 브라우저 정책상 사용자가 한 번 누른 뒤에만 소리가 난다.
let audio: AudioContext | null = null;

function unlockAudio() {
  audio ??= new AudioContext();
  void audio.resume();
}

function playChime() {
  if (!audio || audio.state !== 'running') return;
  const ctx = audio;
  const t = ctx.currentTime;
  [659.25, 987.77].forEach((freq, i) => {
    const osc = ctx.createOscillator();
    const gain = ctx.createGain();
    const start = t + i * 0.18;
    osc.type = 'sine';
    osc.frequency.value = freq;
    gain.gain.setValueAtTime(0, start);
    gain.gain.linearRampToValueAtTime(0.2, start + 0.03);
    gain.gain.exponentialRampToValueAtTime(0.0001, start + 1.4);
    osc.connect(gain).connect(ctx.destination);
    osc.start(start);
    osc.stop(start + 1.5);
  });
}

function readSoundPref(): boolean {
  try {
    return localStorage.getItem(SOUND_STORE) !== 'off';
  } catch {
    return true;
  }
}

function readKey(scope: string): string {
  const fromHash = new URLSearchParams(window.location.hash.slice(1)).get('key');
  if (fromHash) return fromHash;
  try {
    return localStorage.getItem(`${KEY_STORE}:${scope}`) ?? '';
  } catch {
    return '';
  }
}

function saveKey(scope: string, key: string) {
  try {
    localStorage.setItem(`${KEY_STORE}:${scope}`, key);
  } catch {
    // 저장 못 해도 이번 화면에서는 쓴다.
  }
}

function errorText(status: number | undefined): string {
  if (status === 403) return '키가 맞지 않아요.';
  if (status === 503) return '서버에 BACKOFFICE_KEY가 설정되지 않았어요.';
  if (status === 404) return '없는 병원이에요.';
  return '불러오지 못했어요. 잠시 뒤 다시 시도해 주세요.';
}

function KeyForm({ label, onSubmit }: { label: string; onSubmit: (key: string) => void }) {
  const [value, setValue] = useState('');
  return (
    <form
      className="bo-keyform"
      onSubmit={(e) => {
        e.preventDefault();
        if (value.trim()) onSubmit(value.trim());
      }}
    >
      <KeyRound size={16} strokeWidth={2.2} aria-hidden="true" />
      <label>
        <span>{label}</span>
        <input
          type="password"
          value={value}
          autoComplete="off"
          onChange={(e) => setValue(e.target.value)}
        />
      </label>
      <button type="submit" className="dopa-book-submit">
        열기
      </button>
    </form>
  );
}

function Shell({ title, sub, children }: { title: string; sub: string; children: React.ReactNode }) {
  return (
    <main className="bo-page">
      <header className="bo-head">
        <p className="bo-eyebrow">DOPAGAKI · BACKOFFICE</p>
        <h1>{title}</h1>
        <p className="bo-sub">{sub}</p>
      </header>
      {children}
    </main>
  );
}

export function PartnerBookingsView({ placeId }: { placeId: string }) {
  const scope = `partner:${placeId}`;
  const [key, setKey] = useState(() => readKey(scope));
  const [items, setItems] = useState<Booking[] | null>(null);
  const [error, setError] = useState('');
  const [filter, setFilter] = useState<Status | 'all'>('all');
  const [fresh, setFresh] = useState<number[]>([]);
  const [live, setLive] = useState(false);
  const [sound, setSound] = useState(readSoundPref);
  const soundRef = useRef(sound);
  soundRef.current = sound;
  const authorized = items !== null;

  const load = useCallback(async () => {
    if (!key) return;
    const { data, response } = await api.GET('/api/partner/{place_id}/bookings', {
      params: { path: { place_id: placeId }, header: { 'X-Partner-Key': key } }
    });
    if (!data) {
      setError(errorText(response.status));
      return;
    }
    saveKey(scope, key);
    setError('');
    setItems(data.items);
  }, [key, placeId, scope]);

  useEffect(() => {
    void load();
  }, [load]);

  // 새 예약을 SSE로 받아 목록 맨 앞에 넣는다. 끊기면 3초 뒤 다시 연결한다.
  useEffect(() => {
    if (!authorized || !key) return;
    const controller = new AbortController();
    const listen = async () => {
      while (!controller.signal.aborted) {
        try {
          const { data, response } = await api.GET('/api/partner/{place_id}/bookings/stream', {
            params: { path: { place_id: placeId }, header: { 'X-Partner-Key': key } },
            parseAs: 'stream',
            signal: controller.signal
          });
          if (response.status === 403 || response.status === 404) return;
          if (data) {
            setLive(true);
            const reader = data
              .pipeThrough(new TextDecoderStream())
              .pipeThrough(new EventSourceParserStream())
              .getReader();
            for (;;) {
              const { value, done } = await reader.read();
              if (done) break;
              const event = JSON.parse(value.data) as Schemas['NewBookingEvent'];
              if (event.type !== 'booking') continue;
              const booking = event.booking;
              setItems((prev) =>
                prev?.some((b) => b.id === booking.id) ? prev : [booking, ...(prev ?? [])]
              );
              setFresh((prev) => [...prev, booking.id]);
              if (soundRef.current) playChime();
            }
          }
        } catch {
          // 연결 끊김. 아래에서 다시 연결한다.
        }
        setLive(false);
        if (controller.signal.aborted) return;
        await new Promise((r) => setTimeout(r, 3000));
      }
    };
    void listen();
    return () => controller.abort();
  }, [authorized, key, placeId]);

  // 알림음은 사용자가 화면을 한 번 누른 뒤부터 난다.
  useEffect(() => {
    if (!sound) return;
    const onDown = () => unlockAudio();
    window.addEventListener('pointerdown', onDown, { once: true });
    return () => window.removeEventListener('pointerdown', onDown);
  }, [sound]);

  useEffect(() => {
    document.title = fresh.length > 0 ? `(${fresh.length}) 새 예약 · 도파가키` : '예약 확인 · 도파가키';
  }, [fresh.length]);

  const toggleSound = () => {
    const next = !sound;
    setSound(next);
    if (next) {
      unlockAudio();
      playChime();
    }
    try {
      localStorage.setItem(SOUND_STORE, next ? 'on' : 'off');
    } catch {
      // 저장 못 해도 이번 화면에서는 쓴다.
    }
  };

  const setStatus = async (id: number, status: Status) => {
    const { data, response } = await api.PATCH('/api/partner/{place_id}/bookings/{booking_id}', {
      params: { path: { place_id: placeId, booking_id: id }, header: { 'X-Partner-Key': key } },
      body: { status }
    });
    if (!data) {
      setError(errorText(response.status));
      return;
    }
    setItems((prev) => prev?.map((b) => (b.id === id ? data : b)) ?? null);
    setFresh((prev) => prev.filter((x) => x !== id));
  };

  const name = items?.[0]?.placeNameKo ?? placeId;
  const shown = (items ?? []).filter((b) => filter === 'all' || b.status === filter);
  const waiting = (items ?? []).filter((b) => b.status === 'requested').length;

  return (
    <Shell title={`${name} 예약 확인`} sub="도파가키에서 들어온 예약 요청이에요. 확정하면 손님에게 연락해 주세요.">
      {!key || (error && !items) ? (
        <>
          {error && <p className="bo-error">{error}</p>}
          <KeyForm label="병원 예약 확인 키" onSubmit={setKey} />
        </>
      ) : (
        <>
          <div className="bo-toolbar">
            <div className="bo-chips" role="tablist" aria-label="상태">
              {(['all', 'requested', 'confirmed', 'cancelled'] as const).map((s) => (
                <button
                  key={s}
                  type="button"
                  role="tab"
                  aria-selected={filter === s}
                  className={`bo-chip${filter === s ? ' is-on' : ''}`}
                  onClick={() => setFilter(s)}
                >
                  {s === 'all' ? '전체' : STATUS_LABEL[s]}
                  {s === 'requested' && waiting > 0 && <b className="bo-badge">{waiting}</b>}
                </button>
              ))}
            </div>
            <div className="bo-tools">
              <span className={`bo-live${live ? ' is-on' : ''}`}>
                <i aria-hidden="true" />
                {live ? '실시간' : '연결 중'}
              </span>
              <button
                type="button"
                className="bo-icon-btn"
                aria-label={sound ? '알림음 끄기' : '알림음 켜기'}
                aria-pressed={sound}
                onClick={toggleSound}
              >
                {sound ? <Bell size={15} strokeWidth={2.2} /> : <BellOff size={15} strokeWidth={2.2} />}
              </button>
              <button type="button" className="bo-icon-btn" aria-label="새로고침" onClick={() => void load()}>
                <RefreshCw size={15} strokeWidth={2.2} />
              </button>
            </div>
          </div>
          {error && <p className="bo-error">{error}</p>}
          <p className="bo-sr" aria-live="polite">
            {fresh.length > 0 ? `새 예약 요청 ${fresh.length}건` : ''}
          </p>
          {items === null ? (
            <p className="bo-empty">불러오는 중…</p>
          ) : shown.length === 0 ? (
            <p className="bo-empty">예약 요청이 없어요.</p>
          ) : (
            <ul className="bo-list">
              {shown.map((b) => (
                <li key={b.id} className={`bo-card is-${b.status}${fresh.includes(b.id) ? ' is-fresh' : ''}`}>
                  <div className="bo-card-top">
                    <span className="bo-date num">
                      <CalendarCheck size={14} strokeWidth={2.2} aria-hidden="true" />
                      {b.visitDate} · {SLOT_LABEL[b.timeSlot]}
                    </span>
                    <span className="bo-tags">
                      {fresh.includes(b.id) && <span className="bo-new">NEW</span>}
                      <span className={`bo-status is-${b.status}`}>{STATUS_LABEL[b.status]}</span>
                    </span>
                  </div>
                  <strong className="bo-guest">
                    {b.guestName} <small>{b.people}명</small>
                  </strong>
                  <p className="bo-meta">{b.menuNamesKo.join(' + ')}</p>
                  <p className="bo-meta">연락처 {b.contact}</p>
                  <p className="bo-total num">
                    예상 금액 {formatKrw(b.totalKrw)}
                    <small> · 요청 #{b.id}</small>
                  </p>
                  {b.status === 'requested' && (
                    <div className="bo-actions">
                      <button type="button" className="dopa-book-submit" onClick={() => void setStatus(b.id, 'confirmed')}>
                        예약 확정
                      </button>
                      <button
                        type="button"
                        className="dopa-rect-outline-btn"
                        onClick={() => void setStatus(b.id, 'cancelled')}
                      >
                        거절
                      </button>
                    </div>
                  )}
                  {b.status === 'confirmed' && (
                    <button
                      type="button"
                      className="dopa-rect-outline-btn"
                      onClick={() => void setStatus(b.id, 'cancelled')}
                    >
                      예약 취소
                    </button>
                  )}
                </li>
              ))}
            </ul>
          )}
        </>
      )}
    </Shell>
  );
}

function partnerLink(placeId: string, key: string): string {
  const url = new URL(window.location.href);
  url.search = new URLSearchParams({ view: 'partner', place: placeId }).toString();
  url.hash = new URLSearchParams({ key }).toString();
  return url.toString();
}

// 수수료율 설정. 화면은 %로 받고 API에는 비율(0.1)로 보낸다.
function CommissionSettings({ adminKey, rate, onSaved }: { adminKey: string; rate: number; onSaved: () => void }) {
  const [pct, setPct] = useState(() => String(Math.round(rate * 1000) / 10));
  const [state, setState] = useState<'idle' | 'saving' | 'saved' | 'error'>('idle');
  const value = Number(pct);
  const valid = pct.trim() !== '' && Number.isFinite(value) && value >= 0 && value <= 50;
  const changed = valid && Math.abs(value / 100 - rate) > 1e-9;

  const save = async () => {
    setState('saving');
    const { data } = await api.PUT('/api/admin/settings', {
      params: { header: { 'X-Admin-Key': adminKey } },
      body: { commissionRate: Math.round(value * 10) / 1000 }
    });
    setState(data ? 'saved' : 'error');
    if (data) onSaved();
  };

  return (
    <section className="bo-sec">
      <div className="bo-sec-head">
        <h2>수수료 설정</h2>
      </div>
      <form
        className="bo-rate-form"
        onSubmit={(e) => {
          e.preventDefault();
          if (changed) void save();
        }}
      >
        <label className="bo-rate-field">
          <span>확정 예약 금액 대비</span>
          <span className="bo-rate-input">
            <input
              type="number"
              inputMode="decimal"
              min={0}
              max={50}
              step={0.5}
              value={pct}
              aria-invalid={!valid}
              onChange={(e) => {
                setPct(e.target.value);
                setState('idle');
              }}
            />
            <Percent size={14} strokeWidth={2.4} aria-hidden="true" />
          </span>
        </label>
        <button type="submit" className="dopa-book-submit" disabled={!changed || state === 'saving'}>
          {state === 'saving' ? '저장 중…' : '저장'}
        </button>
      </form>
      <p className={`bo-rate-note${!valid || state === 'error' ? ' is-error' : ''}`} role="status">
        {!valid
          ? '0~50% 사이로 넣어 주세요.'
          : state === 'error'
            ? '저장하지 못했어요. 다시 시도해 주세요.'
            : state === 'saved'
              ? '저장했어요. 새로 들어오는 예약부터 적용돼요.'
              : '바꾸면 새로 들어오는 예약부터 적용돼요. 이미 들어온 예약의 수수료는 그대로예요.'}
      </p>
    </section>
  );
}

export function AdminRevenueView() {
  const [key, setKey] = useState(() => readKey('admin'));
  const [data, setData] = useState<Schemas['RevenueSummary'] | null>(null);
  const [error, setError] = useState('');
  const [copied, setCopied] = useState('');

  const load = useCallback(async () => {
    if (!key) return;
    const { data, response } = await api.GET('/api/admin/revenue', {
      params: { header: { 'X-Admin-Key': key } }
    });
    if (!data) {
      setError(errorText(response.status));
      return;
    }
    saveKey('admin', key);
    setError('');
    setData(data);
  }, [key]);

  useEffect(() => {
    void load();
  }, [load]);

  const maxDay = Math.max(1, ...(data?.byDay ?? []).map((d) => d.commissionKrw));
  const ratePct = data ? Math.round(data.commissionRate * 1000) / 10 : 0;

  return (
    <Shell title="플랫폼 매출" sub={data ? `지금 수수료율은 확정된 예약 금액의 ${ratePct}%예요.` : '예약 수수료로 들어오는 플랫폼 매출이에요.'}>
      {!key || (error && !data) ? (
        <>
          {error && <p className="bo-error">{error}</p>}
          <KeyForm label="어드민 키" onSubmit={setKey} />
        </>
      ) : !data ? (
        <p className="bo-empty">불러오는 중…</p>
      ) : (
        <>
          <section className="bo-kpis" aria-label="요약">
            <div className="bo-kpi is-accent">
              <span>플랫폼 수수료</span>
              <strong className="num">{formatKrw(data.commissionKrw)}</strong>
            </div>
            <div className="bo-kpi">
              <span>확정 예약 금액</span>
              <strong className="num">{formatKrw(data.grossKrw)}</strong>
            </div>
            <div className="bo-kpi">
              <span>전체 예약</span>
              <strong className="num">{data.bookings}건</strong>
            </div>
            <div className="bo-kpi">
              <span>확정 · 대기 · 취소</span>
              <strong className="num">
                {data.confirmed} · {data.requested} · {data.cancelled}
              </strong>
            </div>
          </section>

          <CommissionSettings
            adminKey={key}
            rate={data.commissionRate}
            onSaved={() => void load()}
          />

          <section className="bo-sec">
            <div className="bo-sec-head">
              <h2>일별 수수료</h2>
              <button type="button" className="bo-icon-btn" aria-label="새로고침" onClick={() => void load()}>
                <RefreshCw size={15} strokeWidth={2.2} />
              </button>
            </div>
            {data.byDay.length === 0 ? (
              <p className="bo-empty">아직 예약이 없어요.</p>
            ) : (
              <ul className="bo-bars">
                {data.byDay.map((d) => (
                  <li key={d.date}>
                    <span className="bo-bar-label num">{d.date.slice(5)}</span>
                    <span className="bo-bar-track">
                      <span className="bo-bar" style={{ width: `${(d.commissionKrw / maxDay) * 100}%` }} />
                    </span>
                    <span className="bo-bar-value num">
                      {formatKrw(d.commissionKrw)} <small>{d.bookings}건</small>
                    </span>
                  </li>
                ))}
              </ul>
            )}
          </section>

          <section className="bo-sec">
            <div className="bo-sec-head">
              <h2>병원별</h2>
            </div>
            {data.byPlace.length === 0 ? (
              <p className="bo-empty">아직 예약이 없어요.</p>
            ) : (
              <div className="bo-table-wrap">
                <table className="bo-table">
                  <thead>
                    <tr>
                      <th scope="col">병원</th>
                      <th scope="col">예약</th>
                      <th scope="col">확정</th>
                      <th scope="col">확정 금액</th>
                      <th scope="col">수수료</th>
                      <th scope="col">
                        <span className="sr-only">병원 링크</span>
                      </th>
                    </tr>
                  </thead>
                  <tbody>
                    {data.byPlace.map((p) => (
                      <tr key={p.placeId}>
                        <th scope="row">{p.placeNameKo}</th>
                        <td className="num">{p.bookings}</td>
                        <td className="num">{p.confirmed}</td>
                        <td className="num">{formatKrw(p.grossKrw)}</td>
                        <td className="num">
                          <strong>{formatKrw(p.commissionKrw)}</strong>
                        </td>
                        <td>
                          <button
                            type="button"
                            className="bo-link-btn"
                            onClick={() => {
                              void navigator.clipboard
                                ?.writeText(partnerLink(p.placeId, p.partnerKey))
                                .then(() => setCopied(p.placeId));
                            }}
                          >
                            <Copy size={12} strokeWidth={2.2} aria-hidden="true" />
                            {copied === p.placeId ? '복사됨' : '병원 링크'}
                          </button>
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            )}
          </section>
        </>
      )}
    </Shell>
  );
}
