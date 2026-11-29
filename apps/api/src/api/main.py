import asyncio
import logging
from collections.abc import AsyncIterator
from concurrent.futures import ThreadPoolExecutor
from contextlib import asynccontextmanager
from typing import Literal

from fastapi import FastAPI
from pydantic import BaseModel

from api.agent.router import router as agent_router
from api.agent.service import warm_up
from api.booking.router import router as booking_router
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

# 그래프의 동기 노드(LLM 호출·도구)는 이벤트 루프의 기본 스레드 풀에서 돈다. 기본 크기(CPU 수 + 4)는 작은
# 배포 서버에서 동시에 LLM을 기다리는 대화 수를 제한하므로, 전에 동기 엔드포인트가 쓰던 스레드 수(40)로 맞춘다.
GRAPH_THREADS = 40


@asynccontextmanager
async def lifespan(_: FastAPI) -> AsyncIterator[None]:
    executor = ThreadPoolExecutor(GRAPH_THREADS, thread_name_prefix="graph")
    asyncio.get_running_loop().set_default_executor(executor)
    # 첫 상담이 데이터·환율·LLM 클라이언트 준비를 기다리지 않게 요청을 받기 전에 만든다.
    warm_up()
    yield
    executor.shutdown(wait=False, cancel_futures=True)


app = FastAPI(title="API", lifespan=lifespan)
app.include_router(agent_router)
app.include_router(pricing_router)
app.include_router(booking_router)


class Health(BaseModel):
    status: Literal["ok"]


@app.get("/api/health", operation_id="getHealth")
def get_health() -> Health:
    return Health(status="ok")
