"""예약 저장·조회와 매출 집계. 병원 화면·어드민 화면 접근은 `BACKOFFICE_KEY`로 막는다."""

import asyncio
import hashlib
import hmac
import threading
from collections import defaultdict
from collections.abc import AsyncIterator
from datetime import UTC, datetime
from functools import lru_cache
from typing import Annotated

from fastapi import Depends
from pydantic_settings import BaseSettings, SettingsConfigDict
from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from api.booking.schemas import (
    Booking,
    BookingList,
    BookingReceipt,
    BookingStatus,
    CreateBookingRequest,
    DayRevenue,
    GuestBookingStatus,
    PlaceRevenue,
    PlatformSettings,
    RevenueSummary,
)
from api.db.engine import API_ROOT, get_engine, session_factory
from api.db.models import Booking as BookingRow
from api.db.models import PlatformSetting
from api.db.seed import migrate
from api.domain.booking import (
    DEFAULT_COMMISSION_RATE,
    booking_total_krw,
    commission_krw,
)
from api.domain.catalog import Catalog, get_catalog


class BookingSettings(BaseSettings):
    model_config = SettingsConfigDict(env_file=API_ROOT / ".env", extra="ignore")

    # 어드민 키. 병원 키는 이 값으로 병원 ID를 서명해 만든다. 비어 있으면 병원·어드민 화면을 닫는다.
    backoffice_key: str = ""


class UnknownPlaceError(Exception):
    pass


class UnknownMenuForPlaceError(Exception):
    pass


class UnknownBookingError(Exception):
    pass


class BackofficeClosedError(Exception):
    pass


class ForbiddenError(Exception):
    pass


class BookingBroker:
    """새 예약을 병원 화면 스트림에 바로 넘긴다.

    shortcut: 프로세스 안 메모리라 API를 여러 대(워커·레플리카)로 띄우면 다른 프로세스에 들어온 예약은 못 받는다,
    여러 대로 늘리면 PostgreSQL LISTEN/NOTIFY나 Redis pub/sub로 바꾼다.
    """

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._subs: dict[
            str, set[tuple[asyncio.AbstractEventLoop, asyncio.Queue[Booking]]]
        ] = defaultdict(set)

    async def subscribe(self, place_id: str) -> AsyncIterator[Booking]:
        sub = (asyncio.get_running_loop(), asyncio.Queue[Booking]())
        with self._lock:
            self._subs[place_id].add(sub)
        try:
            while True:
                yield await sub[1].get()
        finally:
            with self._lock:
                self._subs[place_id].discard(sub)

    def publish(self, booking: Booking) -> None:
        # 예약 저장은 스레드 풀에서 돌 수 있어 구독자의 이벤트 루프로 넘겨 넣는다.
        with self._lock:
            subs = list(self._subs.get(booking.place_id, ()))
        for loop, queue in subs:
            loop.call_soon_threadsafe(queue.put_nowait, booking)


BROKER = BookingBroker()


class BookingService:
    def __init__(
        self,
        catalog: Catalog,
        sessions: sessionmaker[Session],
        secret: str,
        broker: BookingBroker = BROKER,
    ) -> None:
        self.catalog = catalog
        self.sessions = sessions
        self.secret = secret
        self.broker = broker

    # --- 접근 확인 ---

    def partner_key(self, place_id: str) -> str:
        return hmac.new(
            self.secret.encode(), place_id.encode(), hashlib.sha256
        ).hexdigest()[:20]

    def _check(self, given: str | None, expected: str) -> None:
        if not self.secret:
            raise BackofficeClosedError
        if not given or not hmac.compare_digest(given, expected):
            raise ForbiddenError

    def guest_token(self, booking_id: int) -> str | None:
        """예약마다 다른 손님용 조회 토큰. id가 순번이라 id만으로는 남의 예약을 볼 수 없게 한다."""
        if not self.secret:
            return None
        return hmac.new(
            self.secret.encode(), f"guest-booking:{booking_id}".encode(), hashlib.sha256
        ).hexdigest()[:24]

    def guest_status(self, booking_id: int, token: str | None) -> GuestBookingStatus:
        # 토큰을 먼저 확인해, 토큰이 틀리면 예약이 있는지도 알려 주지 않는다.
        self._check(token, self.guest_token(booking_id) or "")
        with self.sessions() as session:
            row = session.get(BookingRow, booking_id)
            if row is None:
                raise UnknownBookingError
            return GuestBookingStatus(id=row.id, status=row.status)

    def authorize_admin(self, key: str | None) -> None:
        self._check(key, self.secret)

    def authorize_place(self, place_id: str, key: str | None) -> None:
        if not any(p.id == place_id for p in self.catalog.places):
            raise UnknownPlaceError
        if key and self.secret and hmac.compare_digest(key, self.secret):
            return
        self._check(key, self.partner_key(place_id))

    # --- 예약 ---

    def create(self, req: CreateBookingRequest) -> BookingReceipt:
        try:
            place = self.catalog.place(req.place_id)
        except KeyError:
            raise UnknownPlaceError from None
        menu_ids = list(dict.fromkeys(req.menu_ids))
        try:
            total = booking_total_krw(self.catalog, place, menu_ids, req.people)
        except KeyError:
            raise UnknownMenuForPlaceError from None
        row = BookingRow(
            place_id=place.id,
            menu_ids=",".join(menu_ids),
            guest_name=req.guest_name,
            contact=req.contact,
            visit_date=req.visit_date,
            time_slot=req.time_slot,
            people=req.people,
            total_krw=total,
            commission_krw=commission_krw(total, self.settings().commission_rate),
            status="requested",
            created_at=datetime.now(UTC),
        )
        with self.sessions.begin() as session:
            session.add(row)
            session.flush()
            booking = self._to_model(row)
        self.broker.publish(booking)
        return BookingReceipt(
            id=booking.id,
            status="requested",
            total_krw=total,
            guest_token=self.guest_token(booking.id),
        )

    def settings(self) -> PlatformSettings:
        with self.sessions() as session:
            row = session.get(PlatformSetting, 1)
            rate = row.commission_rate if row else DEFAULT_COMMISSION_RATE
        return PlatformSettings(commission_rate=rate)

    def update_settings(self, settings: PlatformSettings) -> PlatformSettings:
        with self.sessions.begin() as session:
            row = session.get(PlatformSetting, 1)
            if row is None:
                session.add(
                    PlatformSetting(id=1, commission_rate=settings.commission_rate)
                )
            else:
                row.commission_rate = settings.commission_rate
        return settings

    def watch(self, place_id: str) -> AsyncIterator[Booking]:
        """이 병원에 새로 들어오는 예약. 연결이 끊기면 구독을 지운다."""
        return self.broker.subscribe(place_id)

    def list_for_place(self, place_id: str) -> BookingList:
        if not any(p.id == place_id for p in self.catalog.places):
            raise UnknownPlaceError
        with self.sessions() as session:
            rows = session.scalars(
                select(BookingRow)
                .where(BookingRow.place_id == place_id)
                .order_by(BookingRow.visit_date, BookingRow.id)
            ).all()
            return BookingList(items=[self._to_model(r) for r in rows])

    def update_status(
        self, place_id: str, booking_id: int, status: BookingStatus
    ) -> Booking:
        with self.sessions.begin() as session:
            row = session.get(BookingRow, booking_id)
            if row is None or row.place_id != place_id:
                raise UnknownBookingError
            row.status = status
            return self._to_model(row)

    def revenue(self) -> RevenueSummary:
        with self.sessions() as session:
            rows = session.scalars(select(BookingRow)).all()
        counts = {"requested": 0, "confirmed": 0, "cancelled": 0}
        places: dict[str, dict[str, int]] = defaultdict(lambda: defaultdict(int))
        days: dict[str, dict[str, int]] = defaultdict(lambda: defaultdict(int))
        for r in rows:
            counts[r.status] += 1
            p = places[r.place_id]
            p["bookings"] += 1
            # shortcut: 예약이 들어온 UTC 날짜로 묶는다, 일 단위 정산을 하게 되면 서울 날짜로 바꾼다
            d = days[r.created_at.date().isoformat()]
            d["bookings"] += 1
            if r.status == "confirmed":
                p["confirmed"] += 1
                p["gross"] += r.total_krw
                p["commission"] += r.commission_krw
                d["commission"] += r.commission_krw
        by_place = sorted(
            (
                PlaceRevenue(
                    place_id=pid,
                    place_name_ko=self._place_name(pid)[0],
                    place_name_ja=self._place_name(pid)[1],
                    bookings=v["bookings"],
                    confirmed=v["confirmed"],
                    gross_krw=v["gross"],
                    commission_krw=v["commission"],
                    partner_key=self.partner_key(pid),
                )
                for pid, v in places.items()
            ),
            key=lambda x: (-x.commission_krw, -x.bookings),
        )
        by_day = [
            DayRevenue(date=day, bookings=v["bookings"], commission_krw=v["commission"])
            for day, v in sorted(days.items())
        ]
        return RevenueSummary(
            commission_rate=self.settings().commission_rate,
            bookings=len(rows),
            requested=counts["requested"],
            confirmed=counts["confirmed"],
            cancelled=counts["cancelled"],
            gross_krw=sum(p.gross_krw for p in by_place),
            commission_krw=sum(p.commission_krw for p in by_place),
            by_place=by_place,
            by_day=by_day,
        )

    def _place_name(self, place_id: str) -> tuple[str, str]:
        try:
            place = self.catalog.place(place_id)
        except KeyError:
            return place_id, place_id
        return place.name_ko, place.name_ja

    def _menu_name(self, menu_id: str) -> tuple[str, str]:
        try:
            menu = self.catalog.menu(menu_id)
        except KeyError:
            return menu_id, menu_id
        return menu.short_ko, menu.short_ja

    def _to_model(self, r: BookingRow) -> Booking:
        name_ko, name_ja = self._place_name(r.place_id)
        menu_ids = r.menu_ids.split(",")
        created = (
            r.created_at if r.created_at.tzinfo else r.created_at.replace(tzinfo=UTC)
        )
        return Booking(
            id=r.id,
            place_id=r.place_id,
            place_name_ko=name_ko,
            place_name_ja=name_ja,
            menu_ids=menu_ids,
            menu_names_ko=[self._menu_name(m)[0] for m in menu_ids],
            menu_names_ja=[self._menu_name(m)[1] for m in menu_ids],
            guest_name=r.guest_name,
            contact=r.contact,
            visit_date=r.visit_date,
            time_slot=r.time_slot,  # type: ignore[arg-type]
            people=r.people,
            total_krw=r.total_krw,
            commission_krw=r.commission_krw,
            status=r.status,  # type: ignore[arg-type]
            created_at=created,
        )


@lru_cache
def _booking_sessions() -> sessionmaker[Session]:
    # 예약 테이블이 없으면 처음 쓸 때 만든다. 실패해도 예약 API만 영향을 받는다.
    engine = get_engine()
    migrate(engine)
    return session_factory(engine)


_MIGRATE_LOCK = threading.Lock()


def get_booking_sessions() -> sessionmaker[Session]:
    # 첫 요청 여러 개가 동시에 마이그레이션을 돌리면 SQLite에서 표만 만들어지고 버전이 안 남는다.
    with _MIGRATE_LOCK:
        return _booking_sessions()


def get_booking_service(
    sessions: Annotated[sessionmaker[Session], Depends(get_booking_sessions)],
) -> BookingService:
    return BookingService(get_catalog(), sessions, BookingSettings().backoffice_key)
