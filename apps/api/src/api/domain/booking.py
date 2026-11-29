"""예약 금액과 플랫폼 수수료. web 순위표와 같은 식(`calc.compute_row`의 부가세 규칙)으로 계산한다."""

from api.domain.calc import js_round
from api.domain.catalog import Catalog, Place

# 확정된 예약 금액(부가세 포함)에서 플랫폼이 받는 비율.
COMMISSION_RATE = 0.10


def booking_total_krw(
    catalog: Catalog, place: Place, menu_ids: list[str], people: int
) -> int:
    """시술별 원화 가격(부가세 포함)의 합 × 인원. 병원에 없는 시술이면 KeyError."""
    total = 0
    for menu_id in menu_ids:
        offer = place.prices[menu_id]
        menu = catalog.menu(menu_id)
        apply_vat = place.vat_excluded and menu.vat_applies_in_korea
        total += offer.krw + (
            js_round(offer.krw * catalog.meta.vat_rate) if apply_vat else 0
        )
    return total * people


def commission_krw(total_krw: int) -> int:
    return js_round(total_krw * COMMISSION_RATE)
