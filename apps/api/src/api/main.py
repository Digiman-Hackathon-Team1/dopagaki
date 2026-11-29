import logging
from typing import Literal

from fastapi import FastAPI
from pydantic import BaseModel

from api.agent.router import router as agent_router
from api.pricing.router import router as pricing_router

# api.* 로거의 INFO 로그(턴 시간 등, 설계 문서 6장 관측)를 서버 출력에 남긴다. uvicorn은 자기 로거만 설정해,
# 그대로 두면 WARNING 미만은 나가지 않는다.
_api_logger = logging.getLogger("api")
if not _api_logger.handlers:
    _handler = logging.StreamHandler()
    _handler.setFormatter(
        logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s")
    )
    _api_logger.addHandler(_handler)
    _api_logger.setLevel(logging.INFO)

app = FastAPI(title="API")
app.include_router(agent_router)
app.include_router(pricing_router)


class Health(BaseModel):
    status: Literal["ok"]


@app.get("/api/health", operation_id="getHealth")
def get_health() -> Health:
    return Health(status="ok")
