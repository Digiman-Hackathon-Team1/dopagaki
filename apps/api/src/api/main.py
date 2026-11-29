from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Literal

from fastapi import FastAPI
from pydantic import BaseModel

from api.agent.router import router as agent_router
from api.agent.service import warm_up
from api.pricing.router import router as pricing_router


@asynccontextmanager
async def lifespan(_: FastAPI) -> AsyncIterator[None]:
    # 첫 상담이 데이터·환율·LLM 클라이언트 준비를 기다리지 않게 요청을 받기 전에 만든다.
    warm_up()
    yield


app = FastAPI(title="API", lifespan=lifespan)
app.include_router(agent_router)
app.include_router(pricing_router)


class Health(BaseModel):
    status: Literal["ok"]


@app.get("/api/health", operation_id="getHealth")
def get_health() -> Health:
    return Health(status="ok")
