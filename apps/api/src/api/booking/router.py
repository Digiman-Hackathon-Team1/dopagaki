"""예약 API. 손님 예약 요청, 병원 예약 확인, 어드민 매출 조회."""

from collections.abc import AsyncIterator, Callable
from typing import Annotated

from fastapi import APIRouter, Depends, Header, HTTPException
from fastapi.sse import EventSourceResponse

from api.booking.schemas import (
    Booking,
    BookingList,
    BookingReceipt,
    CreateBookingRequest,
    GuestBookingStatus,
    NewBookingEvent,
    PartnerStreamEvent,
    PlatformSettings,
    RevenueSummary,
    StreamReadyEvent,
    UpdateBookingStatusRequest,
)
from api.booking.service import (
    BackofficeClosedError,
    BookingService,
    ForbiddenError,
    UnknownBookingError,
    UnknownMenuForPlaceError,
    UnknownPlaceError,
    get_booking_service,
)

router = APIRouter(prefix="/api", tags=["booking"])

Service = Annotated[BookingService, Depends(get_booking_service)]
PartnerKey = Annotated[str | None, Header(alias="X-Partner-Key")]
AdminKey = Annotated[str | None, Header(alias="X-Admin-Key")]

AUTH_RESPONSES: dict[int | str, dict[str, str]] = {
    403: {"description": "키가 맞지 않음"},
    503: {"description": "BACKOFFICE_KEY가 설정되지 않음"},
}


def _authorize(check: Callable[[], None]) -> None:
    try:
        check()
    except BackofficeClosedError:
        raise HTTPException(503, "백오피스가 설정되지 않았다") from None
    except ForbiddenError:
        raise HTTPException(403, "키가 맞지 않는다") from None
    except UnknownPlaceError:
        raise HTTPException(404, "없는 병원") from None


def partner_service(
    place_id: str, service: Service, key: PartnerKey = None
) -> BookingService:
    """병원 화면 API의 키 확인. 스트림 응답을 열기 전에 막으려고 의존성으로 둔다."""
    _authorize(lambda: service.authorize_place(place_id, key))
    return service


def admin_service(service: Service, key: AdminKey = None) -> BookingService:
    _authorize(lambda: service.authorize_admin(key))
    return service


PartnerService = Annotated[BookingService, Depends(partner_service)]
AdminService = Annotated[BookingService, Depends(admin_service)]


@router.post(
    "/bookings",
    operation_id="createBooking",
    status_code=201,
    responses={
        404: {"description": "없는 병원"},
        422: {"description": "병원에 없는 시술"},
    },
)
def create_booking(body: CreateBookingRequest, service: Service) -> BookingReceipt:
    try:
        return service.create(body)
    except UnknownPlaceError:
        raise HTTPException(404, "없는 병원") from None
    except UnknownMenuForPlaceError:
        raise HTTPException(422, "병원에 없는 시술") from None


@router.get(
    "/bookings/{booking_id}",
    operation_id="getGuestBooking",
    responses={**AUTH_RESPONSES, 404: {"description": "없는 예약"}},
)
def get_guest_booking(
    booking_id: int, token: str, service: Service
) -> GuestBookingStatus:
    """손님이 예약할 때 받은 토큰으로 자기 예약 상태(요청·확정·취소)를 다시 본다."""
    try:
        return service.guest_status(booking_id, token)
    except BackofficeClosedError:
        raise HTTPException(503, "백오피스가 설정되지 않았다") from None
    except ForbiddenError:
        raise HTTPException(403, "토큰이 맞지 않는다") from None
    except UnknownBookingError:
        raise HTTPException(404, "없는 예약") from None


@router.get(
    "/partner/{place_id}/bookings",
    operation_id="listPartnerBookings",
    responses={**AUTH_RESPONSES, 404: {"description": "없는 병원"}},
)
def list_partner_bookings(place_id: str, service: PartnerService) -> BookingList:
    return service.list_for_place(place_id)


@router.get(
    "/partner/{place_id}/bookings/stream",
    operation_id="streamPartnerBookings",
    response_class=EventSourceResponse,
    responses={**AUTH_RESPONSES, 404: {"description": "없는 병원"}},
)
async def stream_partner_bookings(
    place_id: str, service: PartnerService
) -> AsyncIterator[PartnerStreamEvent]:
    """ready 다음, 새 예약 요청이 들어올 때마다 booking을 보낸다. 연결 동안 계속 열려 있다."""
    yield StreamReadyEvent()
    async for booking in service.watch(place_id):
        yield NewBookingEvent(booking=booking)


@router.patch(
    "/partner/{place_id}/bookings/{booking_id}",
    operation_id="updatePartnerBooking",
    responses={**AUTH_RESPONSES, 404: {"description": "없는 예약"}},
)
def update_partner_booking(
    place_id: str,
    booking_id: int,
    body: UpdateBookingStatusRequest,
    service: PartnerService,
) -> Booking:
    try:
        return service.update_status(place_id, booking_id, body.status)
    except UnknownBookingError:
        raise HTTPException(404, "없는 예약") from None


@router.get("/admin/revenue", operation_id="getAdminRevenue", responses=AUTH_RESPONSES)
def get_admin_revenue(service: AdminService) -> RevenueSummary:
    return service.revenue()


@router.get(
    "/admin/settings", operation_id="getAdminSettings", responses=AUTH_RESPONSES
)
def get_admin_settings(service: AdminService) -> PlatformSettings:
    return service.settings()


@router.put(
    "/admin/settings", operation_id="updateAdminSettings", responses=AUTH_RESPONSES
)
def update_admin_settings(
    body: PlatformSettings, service: AdminService
) -> PlatformSettings:
    """수수료율을 바꾼다. 이미 들어온 예약의 수수료는 그대로 둔다."""
    return service.update_settings(body)
