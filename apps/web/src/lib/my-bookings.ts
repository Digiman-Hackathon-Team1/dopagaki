// 이 브라우저에서 보낸 예약 요청 기록. 목록은 기기에만 남긴다(연락처는 저장하지 않는다).
// 상태는 guestToken으로 GET /api/bookings/{id}를 불러 새로 읽는다(저장 탭을 열 때).

export interface MyBooking {
  id: number;
  placeId: string;
  menuIds: string[];
  guestName: string;
  visitDate: string;
  timeSlot: string;
  people: number;
  totalKrw: number;
  status: string;
  createdAt: number;
  /** 상태를 다시 조회할 때 쓰는 토큰. 서버 백오피스가 꺼져 있으면 없다. */
  guestToken?: string;
}

const STORAGE_KEY = 'dopagaki:my-bookings:v1';

function isMyBooking(x: unknown): x is MyBooking {
  if (!x || typeof x !== 'object') return false;
  const b = x as Record<string, unknown>;
  return (
    typeof b.id === 'number' &&
    typeof b.placeId === 'string' &&
    Array.isArray(b.menuIds) &&
    typeof b.visitDate === 'string' &&
    typeof b.createdAt === 'number'
  );
}

/** 최근에 보낸 것부터. 깨진 항목은 버린다. */
export function loadMyBookings(): MyBooking[] {
  try {
    const parsed: unknown = JSON.parse(localStorage.getItem(STORAGE_KEY) ?? '[]');
    if (!Array.isArray(parsed)) return [];
    return parsed.filter(isMyBooking).sort((a, b) => b.createdAt - a.createdAt);
  } catch {
    return [];
  }
}

export function addMyBooking(booking: MyBooking): void {
  const rest = loadMyBookings().filter((b) => b.id !== booking.id);
  try {
    localStorage.setItem(STORAGE_KEY, JSON.stringify([booking, ...rest]));
  } catch {
    // 저장 공간이 없어도 예약 요청 자체는 이미 보냈다.
  }
}

/** 서버에서 새로 읽은 상태를 반영한다. 바뀐 게 없으면 저장하지 않는다. */
export function updateMyBookingStatuses(statuses: Map<number, string>): MyBooking[] {
  const all = loadMyBookings();
  let changed = false;
  const next = all.map((b) => {
    const status = statuses.get(b.id);
    if (!status || status === b.status) return b;
    changed = true;
    return { ...b, status };
  });
  if (changed) {
    try {
      localStorage.setItem(STORAGE_KEY, JSON.stringify(next));
    } catch {
      // 다음에 다시 읽는다.
    }
  }
  return next;
}
