import { useState } from 'react';
import { format } from 'date-fns';
import { api, type Schemas } from '@repo/api-client';
import { CalendarCheck } from 'lucide-react';
import type { Lang } from '@/types.ts';
import { triggerHaptic } from '@/lib/fluid.ts';
import { addMyBooking } from '@/lib/my-bookings.ts';
import type { BookingTimeSlot } from '@/components/DateTimePickerPopover.tsx';

interface BookingRequestFormProps {
  lang: Lang;
  placeId: string;
  menuIds: string[];
  guestName: string;
  selectedDate: Date | undefined;
  timeSlot: BookingTimeSlot;
  people: number;
  /** 보낸 결과. 토스트를 띄우는 화면은 여기서 띄우고, 없으면 폼 안에 실패 문구를 보인다. */
  onResult?: (ok: boolean) => void;
}

/** 연락처를 받아 도파가키 예약 요청(POST /api/bookings)을 보내는 폼. 예약 시트와 AI 상담 예약 카드가 함께 쓴다. */
export function BookingRequestForm({
  lang,
  placeId,
  menuIds,
  guestName,
  selectedDate,
  timeSlot,
  people,
  onResult
}: BookingRequestFormProps) {
  const isJa = lang === 'ja';
  const [contact, setContact] = useState('');
  const [submitting, setSubmitting] = useState(false);
  const [failed, setFailed] = useState(false);
  const [receipt, setReceipt] = useState<Schemas['BookingReceipt'] | null>(null);

  const canSubmit =
    !submitting &&
    menuIds.length > 0 &&
    guestName.trim() !== '' &&
    contact.trim() !== '' &&
    selectedDate !== undefined;

  const submitBooking = async () => {
    if (!selectedDate) return;
    triggerHaptic(10);
    setSubmitting(true);
    setFailed(false);
    const { data } = await api
      .POST('/api/bookings', {
        body: {
          placeId,
          menuIds,
          guestName,
          contact,
          visitDate: format(selectedDate, 'yyyy-MM-dd'),
          timeSlot,
          people
        }
      })
      .catch(() => ({ data: undefined }));
    setSubmitting(false);
    if (!data) {
      setFailed(true);
      onResult?.(false);
      return;
    }
    setReceipt(data);
    addMyBooking({
      id: data.id,
      placeId,
      menuIds,
      guestName,
      visitDate: format(selectedDate, 'yyyy-MM-dd'),
      timeSlot,
      people,
      totalKrw: data.totalKrw,
      status: data.status,
      createdAt: Date.now(),
      guestToken: data.guestToken ?? undefined
    });
    onResult?.(true);
  };

  if (receipt) {
    return (
      <div className="dopa-book-done" role="status">
        <CalendarCheck size={16} strokeWidth={2.2} />
        <div>
          <strong>
            {isJa ? `予約リクエスト #${receipt.id} を送りました` : `예약 요청 #${receipt.id}을 보냈어요`}
          </strong>
          <p>
            {isJa
              ? 'クリニックが確認後、ご入力の連絡先にご連絡します。「保存」タブの予約リクエストで見返せます。'
              : '병원이 확인한 뒤 남긴 연락처로 연락드려요. 저장 탭의 내 예약 요청에서 다시 볼 수 있어요.'}
          </p>
        </div>
      </div>
    );
  }

  return (
    <div className="dopa-book-request">
      <label className="dopa-qf-cell dopa-book-contact">
        <span>{isJa ? '連絡先（LINE ID・メール）' : '연락처 (LINE ID · 이메일 · 전화)'}</span>
        <input
          type="text"
          value={contact}
          maxLength={80}
          autoComplete="email"
          placeholder={isJa ? 'LINE ID またはメール' : 'LINE ID 또는 이메일'}
          onChange={(e) => setContact(e.target.value)}
        />
      </label>
      <button
        type="button"
        className="dopa-book-submit"
        disabled={!canSubmit}
        onClick={() => void submitBooking()}
      >
        <CalendarCheck size={15} strokeWidth={2.2} />
        <span>
          {submitting
            ? isJa
              ? '送信中…'
              : '보내는 중…'
            : isJa
              ? 'ドパガキで予約リクエスト'
              : '도파가키로 예약 요청하기'}
        </span>
      </button>
      <p className="dopa-bmsg-hint" role={failed && !onResult ? 'alert' : undefined}>
        {failed && !onResult
          ? isJa
            ? '予約リクエストを送れませんでした。もう一度お試しください'
            : '예약 요청을 보내지 못했어요. 다시 시도해 주세요'
          : isJa
            ? 'お名前・希望日・連絡先を入れると送れます。費用はかかりません。'
            : '이름 · 희망일 · 연락처를 넣으면 보낼 수 있어요. 손님이 내는 수수료는 없어요.'}
      </p>
    </div>
  );
}
