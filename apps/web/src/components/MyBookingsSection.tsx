import { useEffect, useState } from 'react';
import { api } from '@repo/api-client';
import { CalendarCheck } from 'lucide-react';
import type { Lang, PriceDataset } from '@/types.ts';
import { formatKrw } from '@/lib/calc.ts';
import { loadMyBookings, updateMyBookingStatuses } from '@/lib/my-bookings.ts';

const TIME_SLOT: Record<string, { ko: string; ja: string }> = {
  any: { ko: '시간 상관없음', ja: '時間指定なし' },
  morning: { ko: '오전', ja: '午前' },
  afternoon: { ko: '오후', ja: '午後' },
  evening: { ko: '저녁', ja: '夕方' }
};

const STATUS: Record<string, { ko: string; ja: string }> = {
  requested: { ko: '요청 보냄', ja: 'リクエスト済み' },
  confirmed: { ko: '확정', ja: '確定' },
  cancelled: { ko: '취소', ja: 'キャンセル' }
};

/** 이 기기에서 보낸 예약 요청 목록. 보낸 요청이 없으면 아무것도 그리지 않는다. */
export function MyBookingsSection({
  lang,
  dataset,
  onOpenClinic
}: {
  lang: Lang;
  dataset: PriceDataset;
  onOpenClinic: (placeId: string, menuIds: string[]) => void;
}) {
  const isJa = lang === 'ja';
  const [bookings, setBookings] = useState(loadMyBookings);

  // 병원이 확정·취소했는지 열 때마다 새로 읽는다. 실패한 예약은 저장된 상태를 그대로 보인다.
  useEffect(() => {
    let alive = true;
    const pending = bookings.filter((b) => b.guestToken && b.status === 'requested');
    if (pending.length === 0) return;
    void Promise.all(
      pending.map((b) =>
        api
          .GET('/api/bookings/{booking_id}', {
            params: { path: { booking_id: b.id }, query: { token: b.guestToken! } }
          })
          .then(({ data }) => (data ? ([b.id, data.status] as const) : null))
          .catch(() => null)
      )
    ).then((results) => {
      if (!alive) return;
      const statuses = new Map(results.filter((r) => r !== null));
      if (statuses.size > 0) setBookings(updateMyBookingStatuses(statuses));
    });
    return () => {
      alive = false;
    };
    // 처음 열 때 한 번만 읽는다.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);
  if (bookings.length === 0) return null;

  const places = new Map(dataset.places.map((p) => [p.id, p]));
  const menus = new Map(dataset.menus.map((m) => [m.id, m]));

  return (
    <section className="mb-section" aria-label={isJa ? '予約リクエスト' : '내 예약 요청'}>
      <h2 className="mb-title">
        <CalendarCheck size={15} strokeWidth={2.2} aria-hidden="true" />
        {isJa ? '予約リクエスト' : '내 예약 요청'}
        <span className="mb-count num">{bookings.length}</span>
      </h2>
      <ul className="mb-list">
        {bookings.map((b) => {
          const place = places.get(b.placeId);
          const name = place ? (isJa ? place.nameJa : place.nameKo) : b.placeId;
          const menuNames = b.menuIds
            .map((id) => menus.get(id))
            .map((m) => (m ? (isJa ? m.shortJa : m.shortKo) : ''))
            .filter(Boolean)
            .join(' + ');
          const slot = TIME_SLOT[b.timeSlot] ?? TIME_SLOT.any;
          const status = STATUS[b.status] ?? STATUS.requested;
          return (
            <li key={b.id}>
              <button
                type="button"
                className="mb-item"
                disabled={!place}
                onClick={() => onOpenClinic(b.placeId, b.menuIds)}
              >
                <span className="mb-item-top">
                  <strong className="mb-name">{name}</strong>
                  <span className={`mb-status is-${b.status}`}>{status[isJa ? 'ja' : 'ko']}</span>
                </span>
                {menuNames && <span className="mb-menus">{menuNames}</span>}
                <span className="mb-meta num">
                  {b.visitDate} · {slot[isJa ? 'ja' : 'ko']} · {isJa ? `${b.people}名` : `${b.people}명`} ·{' '}
                  {formatKrw(b.totalKrw)} · #{b.id}
                </span>
              </button>
            </li>
          );
        })}
      </ul>
      <p className="mb-note">
        {isJa
          ? 'この端末で送ったリクエストです。確定はクリニックから連絡先にご連絡します。'
          : '이 기기에서 보낸 요청이에요. 확정은 병원이 남긴 연락처로 알려 드려요.'}
      </p>
    </section>
  );
}
