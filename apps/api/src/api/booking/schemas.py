"""예약 API(`/api/bookings`, `/api/partner`, `/api/admin`)의 요청·응답 형식."""

from datetime import date
from typing import Annotated, Literal

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, StringConstraints
from pydantic.alias_generators import to_camel

from api.domain.booking import MAX_COMMISSION_RATE

TimeSlot = Literal["any", "morning", "afternoon", "evening"]
BookingStatus = Literal["requested", "confirmed", "cancelled"]
ShortText = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]


class ApiModel(BaseModel):
    model_config = ConfigDict(
        alias_generator=to_camel, validate_by_name=True, extra="forbid"
    )


class CreateBookingRequest(ApiModel):
    place_id: str
    menu_ids: list[str] = Field(min_length=1, max_length=10)
    guest_name: Annotated[ShortText, StringConstraints(max_length=40)]
    # LINE ID·이메일·전화번호 중 하나. 형식은 묻지 않는다.
    contact: Annotated[ShortText, StringConstraints(max_length=80)]
    visit_date: date
    time_slot: TimeSlot = "any"
    people: int = Field(default=1, ge=1, le=5)


class Booking(ApiModel):
    id: int
    place_id: str
    place_name_ko: str
    place_name_ja: str
    menu_ids: list[str]
    menu_names_ko: list[str]
    menu_names_ja: list[str]
    guest_name: str
    contact: str
    visit_date: date
    time_slot: TimeSlot
    people: int
    total_krw: int
    commission_krw: int
    status: BookingStatus
    created_at: AwareDatetime


class BookingReceipt(ApiModel):
    """예약한 사람에게 돌려주는 값. 연락처 등 개인정보는 다시 내보내지 않는다."""

    id: int
    status: BookingStatus
    total_krw: int
    guest_token: str | None = Field(
        default=None,
        description="손님이 이 예약 상태를 다시 조회할 때 쓰는 토큰. 백오피스가 설정되지 않았으면 null",
    )


class GuestBookingStatus(ApiModel):
    """손님이 자기 예약 상태를 확인할 때 돌려주는 값. 개인정보는 넣지 않는다."""

    id: int
    status: BookingStatus


class BookingList(ApiModel):
    items: list[Booking]


class UpdateBookingStatusRequest(ApiModel):
    status: BookingStatus


class PlaceRevenue(ApiModel):
    place_id: str
    place_name_ko: str
    place_name_ja: str
    bookings: int
    confirmed: int
    gross_krw: int
    commission_krw: int
    # 병원에 보낼 예약 확인 화면 키
    partner_key: str


class DayRevenue(ApiModel):
    date: date
    bookings: int
    commission_krw: int


class RevenueSummary(ApiModel):
    """매출은 확정된 예약만 센다."""

    commission_rate: float
    bookings: int
    requested: int
    confirmed: int
    cancelled: int
    gross_krw: int
    commission_krw: int
    by_place: list[PlaceRevenue]
    by_day: list[DayRevenue]


class StreamReadyEvent(ApiModel):
    """연결 직후 한 번 보낸다. 프록시가 첫 바이트까지 응답을 붙잡지 않게 한다."""

    type: Literal["ready"] = "ready"


class NewBookingEvent(ApiModel):
    """새 예약 요청이 들어오면 보낸다."""

    type: Literal["booking"] = "booking"
    booking: Booking


PartnerStreamEvent = Annotated[
    StreamReadyEvent | NewBookingEvent, Field(discriminator="type")
]


class PlatformSettings(ApiModel):
    """수수료율(0~0.5). 바꾸면 새로 들어오는 예약부터 적용한다."""

    commission_rate: float = Field(ge=0, le=MAX_COMMISSION_RATE)
