"""예약 API: 손님 예약 요청 → 병원 확인·상태 변경 → 어드민 매출."""

import asyncio
from collections.abc import Iterator
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine

from api.booking.service import get_booking_sessions
from api.db.engine import session_factory
from api.db.seed import migrate
from api.domain.booking import DEFAULT_COMMISSION_RATE
from api.domain.calc import js_round
from api.domain.catalog import get_catalog
from api.main import app

client = TestClient(app)
SECRET = "test-backoffice"


@pytest.fixture(autouse=True)
def booking_db(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    engine = create_engine(f"sqlite:///{tmp_path / 'booking.db'}")
    migrate(engine)
    app.dependency_overrides[get_booking_sessions] = lambda: session_factory(engine)
    monkeypatch.setenv("BACKOFFICE_KEY", SECRET)
    yield
    app.dependency_overrides.pop(get_booking_sessions, None)
    engine.dispose()


def _place_and_menu() -> tuple[str, str, int]:
    """부가세가 붙는 시술이 있는 병원 하나(금액 확인용)."""
    catalog = get_catalog()
    for place in catalog.places:
        for menu_id, offer in place.prices.items():
            menu = catalog.menu(menu_id)
            if place.vat_excluded and menu.vat_applies_in_korea:
                return (
                    place.id,
                    menu_id,
                    offer.krw + js_round(offer.krw * catalog.meta.vat_rate),
                )
    raise AssertionError("부가세 별도 병원이 없다")


def _book(place_id: str, menu_id: str, people: int = 1) -> dict:
    res = client.post(
        "/api/bookings",
        json={
            "placeId": place_id,
            "menuIds": [menu_id],
            "guestName": "YUKI TANAKA",
            "contact": "line:yuki",
            "visitDate": "2026-12-10",
            "timeSlot": "morning",
            "people": people,
        },
    )
    assert res.status_code == 201, res.text
    return res.json()


def _partner_key(place_id: str) -> str:
    res = client.get("/api/admin/revenue", headers={"X-Admin-Key": SECRET})
    return next(
        p["partnerKey"] for p in res.json()["byPlace"] if p["placeId"] == place_id
    )


def test_booking_flow_counts_commission_on_confirmed_only() -> None:
    place_id, menu_id, unit_krw = _place_and_menu()
    receipt = _book(place_id, menu_id, people=2)
    assert receipt == {
        "id": receipt["id"],
        "status": "requested",
        "totalKrw": unit_krw * 2,
        "guestToken": receipt["guestToken"],
    }
    assert receipt["guestToken"]
    _book(place_id, menu_id)

    key = _partner_key(place_id)
    listed = client.get(
        f"/api/partner/{place_id}/bookings", headers={"X-Partner-Key": key}
    )
    assert listed.status_code == 200
    items = listed.json()["items"]
    assert [b["guestName"] for b in items] == ["YUKI TANAKA", "YUKI TANAKA"]
    menu = get_catalog().menu(menu_id)
    assert items[0]["menuNamesJa"] == [menu.short_ja]
    assert items[0]["menuNamesKo"] == [menu.short_ko]

    confirmed = client.patch(
        f"/api/partner/{place_id}/bookings/{receipt['id']}",
        json={"status": "confirmed"},
        headers={"X-Partner-Key": key},
    )
    assert confirmed.json()["status"] == "confirmed"

    revenue = client.get("/api/admin/revenue", headers={"X-Admin-Key": SECRET}).json()
    assert revenue["commissionRate"] == DEFAULT_COMMISSION_RATE
    assert (revenue["bookings"], revenue["confirmed"], revenue["requested"]) == (
        3 - 1,
        1,
        1,
    )
    assert revenue["grossKrw"] == unit_krw * 2
    assert revenue["commissionKrw"] == js_round(unit_krw * 2 * DEFAULT_COMMISSION_RATE)


def test_partner_key_only_opens_its_own_place() -> None:
    catalog = get_catalog()
    place_id, menu_id, _ = _place_and_menu()
    _book(place_id, menu_id)
    other = next(p.id for p in catalog.places if p.id != place_id)
    key = _partner_key(place_id)

    res = client.get(f"/api/partner/{other}/bookings", headers={"X-Partner-Key": key})
    assert res.status_code == 403
    assert client.get(f"/api/partner/{place_id}/bookings").status_code == 403
    assert (
        client.get("/api/admin/revenue", headers={"X-Admin-Key": "wrong"}).status_code
        == 403
    )


def test_backoffice_closed_without_key(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("BACKOFFICE_KEY", "")
    res = client.get("/api/admin/revenue", headers={"X-Admin-Key": ""})
    assert res.status_code == 503


def test_cannot_patch_booking_of_other_place() -> None:
    catalog = get_catalog()
    place_id, menu_id, _ = _place_and_menu()
    receipt = _book(place_id, menu_id)
    other = next(p.id for p in catalog.places if p.id != place_id)
    res = client.patch(
        f"/api/partner/{other}/bookings/{receipt['id']}",
        json={"status": "cancelled"},
        headers={"X-Admin-Key": SECRET, "X-Partner-Key": SECRET},
    )
    assert res.status_code == 404


def test_rejects_unknown_place_and_menu() -> None:
    place_id, _, _ = _place_and_menu()
    body = {
        "menuIds": ["rejuran-2cc"],
        "guestName": "A",
        "contact": "a@b.c",
        "visitDate": "2026-12-10",
    }
    assert (
        client.post("/api/bookings", json={**body, "placeId": "nope"}).status_code
        == 404
    )
    bad_menu = {**body, "placeId": place_id, "menuIds": ["nope"]}
    assert client.post("/api/bookings", json=bad_menu).status_code == 422
    blank_name = {**body, "placeId": place_id, "guestName": "  "}
    assert client.post("/api/bookings", json=blank_name).status_code == 422


def test_stream_rejects_wrong_key() -> None:
    place_id, _, _ = _place_and_menu()
    res = client.get(
        f"/api/partner/{place_id}/bookings/stream", headers={"X-Partner-Key": "x"}
    )
    assert res.status_code == 403


def test_new_booking_reaches_watching_place_only(tmp_path: Path) -> None:
    """병원 화면 스트림이 구독 중일 때 들어온 예약은 그 병원 구독자에게만 바로 간다."""
    from api.booking.schemas import CreateBookingRequest
    from api.booking.service import BookingBroker, BookingService

    catalog = get_catalog()
    place_id, menu_id, _ = _place_and_menu()
    other = next(p.id for p in catalog.places if p.id != place_id)
    engine = create_engine(f"sqlite:///{tmp_path / 'watch.db'}")
    migrate(engine)
    service = BookingService(catalog, session_factory(engine), SECRET, BookingBroker())
    request = CreateBookingRequest(
        place_id=place_id,
        menu_ids=[menu_id],
        guest_name="YUKI",
        contact="line:yuki",
        visit_date="2026-12-10",
    )

    async def run() -> tuple[int, bool]:
        mine = service.watch(place_id)
        others = service.watch(other)
        first = asyncio.ensure_future(anext(mine))
        other_first = asyncio.ensure_future(anext(others))
        await asyncio.sleep(0)  # 구독 등록
        # 저장은 스레드 풀에서 돈다(동기 엔드포인트와 같다).
        receipt = await asyncio.to_thread(service.create, request)
        booking = await asyncio.wait_for(first, 1)
        await asyncio.sleep(0.05)
        leaked = other_first.done()
        other_first.cancel()
        assert booking.id == receipt.id
        return booking.id, leaked

    booking_id, leaked = asyncio.run(run())
    assert booking_id == 1
    assert not leaked


def test_admin_commission_rate_applies_to_new_bookings_only() -> None:
    place_id, menu_id, unit_krw = _place_and_menu()
    admin = {"X-Admin-Key": SECRET}
    old = _book(place_id, menu_id)

    res = client.put(
        "/api/admin/settings", json={"commissionRate": 0.15}, headers=admin
    )
    assert res.json() == {"commissionRate": 0.15}
    assert client.get("/api/admin/settings", headers=admin).json() == {
        "commissionRate": 0.15
    }
    new = _book(place_id, menu_id)

    key = _partner_key(place_id)
    items = client.get(
        f"/api/partner/{place_id}/bookings", headers={"X-Partner-Key": key}
    ).json()["items"]
    by_id = {b["id"]: b["commissionKrw"] for b in items}
    assert by_id[old["id"]] == js_round(unit_krw * DEFAULT_COMMISSION_RATE)
    assert by_id[new["id"]] == js_round(unit_krw * 0.15)
    revenue = client.get("/api/admin/revenue", headers=admin).json()
    assert revenue["commissionRate"] == 0.15


def test_admin_settings_reject_bad_rate_and_key() -> None:
    admin = {"X-Admin-Key": SECRET}
    assert (
        client.put(
            "/api/admin/settings", json={"commissionRate": 0.9}, headers=admin
        ).status_code
        == 422
    )
    assert (
        client.put(
            "/api/admin/settings", json={"commissionRate": -0.1}, headers=admin
        ).status_code
        == 422
    )
    assert (
        client.put("/api/admin/settings", json={"commissionRate": 0.2}).status_code
        == 403
    )
    assert client.get("/api/admin/settings", headers=admin).json() == {
        "commissionRate": DEFAULT_COMMISSION_RATE
    }


def test_guest_sees_own_booking_status_with_token_only() -> None:
    place_id, menu_id, _ = _place_and_menu()
    receipt = _book(place_id, menu_id)
    other = _book(place_id, menu_id)
    url = f"/api/bookings/{receipt['id']}"

    res = client.get(url, params={"token": receipt["guestToken"]})
    assert res.json() == {"id": receipt["id"], "status": "requested"}

    client.patch(
        f"/api/partner/{place_id}/bookings/{receipt['id']}",
        json={"status": "confirmed"},
        headers={"X-Partner-Key": _partner_key(place_id)},
    )
    res = client.get(url, params={"token": receipt["guestToken"]})
    assert res.json()["status"] == "confirmed"

    # 다른 예약의 토큰, 토큰 없음, 없는 예약은 상태를 내주지 않는다.
    assert client.get(url, params={"token": other["guestToken"]}).status_code == 403
    assert client.get(url).status_code == 422
    missing = client.get("/api/bookings/99999", params={"token": "x"})
    assert missing.status_code == 403
