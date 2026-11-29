import { afterEach, beforeEach, expect, test } from 'vitest';
import { addMyBooking, loadMyBookings, updateMyBookingStatuses, type MyBooking } from './my-bookings';

const store = new Map<string, string>();
const prev = (globalThis as { localStorage?: Storage }).localStorage;

beforeEach(() => {
  store.clear();
  (globalThis as { localStorage?: unknown }).localStorage = {
    getItem: (k: string) => store.get(k) ?? null,
    setItem: (k: string, v: string) => void store.set(k, v)
  };
});
afterEach(() => {
  (globalThis as { localStorage?: Storage | undefined }).localStorage = prev;
});

const booking = (id: number, createdAt: number): MyBooking => ({
  id,
  placeId: 'p',
  menuIds: ['m'],
  guestName: 'TEST',
  visitDate: '2026-11-30',
  timeSlot: 'any',
  people: 1,
  totalKrw: 1000,
  status: 'requested',
  createdAt
});

test('최근에 보낸 예약이 먼저 나오고, 같은 id는 한 번만 남는다', () => {
  addMyBooking(booking(1, 100));
  addMyBooking(booking(2, 200));
  addMyBooking(booking(1, 300));
  expect(loadMyBookings().map((b) => b.id)).toEqual([1, 2]);
});

test('깨진 저장값은 빈 목록으로 읽는다', () => {
  store.set('dopagaki:my-bookings:v1', '{not json');
  expect(loadMyBookings()).toEqual([]);
  store.set('dopagaki:my-bookings:v1', JSON.stringify([{ id: 'x' }, booking(3, 1)]));
  expect(loadMyBookings().map((b) => b.id)).toEqual([3]);
});

test('서버에서 읽은 상태를 반영하고 다시 읽어도 남는다', () => {
  addMyBooking(booking(1, 100));
  addMyBooking(booking(2, 200));
  const next = updateMyBookingStatuses(new Map([[1, 'confirmed']]));
  expect(next.map((b) => [b.id, b.status])).toEqual([[2, 'requested'], [1, 'confirmed']]);
  expect(loadMyBookings().find((b) => b.id === 1)?.status).toBe('confirmed');
});
