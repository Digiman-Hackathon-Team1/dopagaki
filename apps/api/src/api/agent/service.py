"""상담 대화 한 턴의 오케스트레이션(설계 문서 10장).

router는 요청을 받아 `ChatService`를 부르고 응답을 돌려주기만 한다. 데모 녹화 응답, API 키 확인,
하루 한도, 그래프 실행, 실패 처리, 응답 조립은 여기서 한다.

에이전트가 답하지 못하면 오류 대신 시세표 안내를 돌려준다(FR-08). API 키가 없거나 틀림,
LLM 오류·시간 초과, 한 턴 단계 한도, 사용자별·전체 하루 한도가 그 경우다.

같은 대화의 요청은 하나씩 처리하고, 한 대화의 턴 수와 서버 메모리에 남기는 대화를 제한한다(설계 문서 8장
대화 기억 관리). 이 규칙은 `/chat`과 `/chat/stream`이 함께 쓰는 시작 처리(`_begin`)에 있다.
"""

import json
import logging
import re
import threading
import time
from collections import OrderedDict
from collections.abc import AsyncGenerator, AsyncIterator, Callable
from contextlib import aclosing
from dataclasses import dataclass, field
from datetime import UTC, date, datetime
from functools import lru_cache
from typing import Annotated
from uuid import UUID, uuid4

import anyio
from fastapi import Depends
from langchain_anthropic import ChatAnthropic
from langchain_core.messages import AIMessageChunk, BaseMessage, HumanMessage
from langchain_core.utils.json import parse_partial_json
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.graph.state import CompiledStateGraph

from api.agent.amounts import drop_unknown_amounts, known_amounts
from api.agent.config import AgentSettings, get_settings
from api.agent.demo import DemoSessions, demo_response, load_demo, recorded_messages
from api.agent.graph import (
    build_graph,
    read_cards,
    read_exclusions,
    read_failure,
    read_reply,
)
from api.agent.lang import detect_lang, turn_lang
from api.agent.memory import get_profile_store
from api.agent.schemas import (
    AgentReply,
    ChatRequest,
    ChatResponse,
    ChatStreamDelta,
    ChatStreamDone,
    ChatStreamEvent,
    ChatStreamProgress,
    ChatStreamStart,
    FallbackReason,
    Lang,
    ProfileBudgetResponse,
    ProfileLocation,
    ProgressStage,
    ThreadHistory,
    ThreadTurn,
    UserProfileResponse,
)
from api.agent.threads import ThreadStore, get_thread_store, thread_key
from api.agent.timing import TIMING_LOG, TurnTimer
from api.agent.tools import TOOLS
from api.agent.tools.search_clinics import get_fx_provider
from api.domain.catalog import get_catalog
from api.domain.jp_names import get_jp_names
from api.domain.locations import get_locations
from api.domain.profile import ProfileStore

logger = logging.getLogger(__name__)

# 대화 기억. 저장소 종류는 배포 위치가 정해진 뒤 결정한다(설계 문서 2장). 서버를 재시작하면 사라진다.
checkpointer = InMemorySaver()

DISCLAIMER: dict[Lang, str] = {
    "ja": "AIの回答は正確でない場合があります。決める前にクリニックに確認してください。",
    "ko": "AI 답변은 정확하지 않을 수 있어요. 결정 전에 병원에 확인하세요.",
}

# 시세표 안내(FR-08). 시세표는 web 첫 화면의 시술별 가격 비교표다.
FALLBACK_ANSWER: dict[FallbackReason, dict[Lang, str]] = {
    "error": {
        "ja": (
            "申し訳ありません、いまAI相談がお答えできませんでした。相場表で施術ごとのソウルのクリニック価格と"
            "日本の平均価格との差額を確認できます。少し時間をおいてもう一度お試しください。"
        ),
        "ko": (
            "죄송해요, 지금은 AI 상담이 답하지 못했어요. 시세표에서 시술별 서울 병원 가격과 일본 평균 대비 "
            "절약액을 볼 수 있어요. 잠시 뒤 다시 물어봐 주세요."
        ),
    },
    "daily_limit": {
        "ja": (
            "本日のAI相談の利用上限に達しました。相場表で施術ごとのソウルのクリニック価格と日本の平均価格との"
            "差額を確認できます。AI相談は明日またご利用ください。"
        ),
        "ko": (
            "오늘 AI 상담 이용 한도에 도달했어요. 시세표에서 시술별 서울 병원 가격과 일본 평균 대비 절약액을 "
            "볼 수 있어요. AI 상담은 내일 다시 이용해 주세요."
        ),
    },
    "busy": {
        "ja": (
            "前のメッセージにまだお答えしています。回答が届いてから、もう一度送ってください。"
            "急ぎの場合は相場表で施術ごとの価格を確認できます。"
        ),
        "ko": (
            "앞 메시지에 아직 답하는 중이에요. 답이 온 뒤 다시 보내 주세요. 급하면 시세표에서 시술별 가격을 "
            "볼 수 있어요."
        ),
    },
    "turn_limit": {
        "ja": (
            "この相談は長くなったため、これ以上続けられません。新しい相談を始めてください。"
            "相場表で施術ごとの価格も確認できます。"
        ),
        "ko": (
            "이 대화가 길어져 더 이어 갈 수 없어요. 새 대화를 열어 주세요. 시세표에서 시술별 가격도 볼 수 "
            "있어요."
        ),
    },
}


class DailyUsage:
    """사용자별·전체 하루(UTC) 대화 요청 수(설계 문서 6장 비용).

    서버 메모리에 두므로 재시작하면 0부터 센다. 사용자 ID는 브라우저가 만든 익명 ID라 바꿔 보내면
    사용자별 한도를 피할 수 있다. 비용 상한은 전체 한도가 맡는다.
    """

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._day: date | None = None
        self._total = 0
        self._users: dict[UUID, int] = {}

    def take(self, user_id: UUID, total_limit: int, user_limit: int) -> bool:
        """한도 안이면 한 번을 세고 True, 넘었으면 세지 않고 False."""
        today = datetime.now(UTC).date()
        with self._lock:
            if self._day != today:
                self._day, self._total, self._users = today, 0, {}
            used = self._users.get(user_id, 0)
            if self._total >= total_limit or used >= user_limit:
                return False
            self._total += 1
            self._users[user_id] = used + 1
            return True


@dataclass
class _Thread:
    lock: threading.Lock = field(default_factory=threading.Lock)
    # 잠금을 기다리거나 잡고 있는 요청 수. 0일 때만 지울 수 있다.
    users: int = 0


class Conversations:
    """대화별 잠금과 보관(설계 문서 8장 대화 기억 관리).

    같은 대화의 요청은 앞 요청이 끝날 때까지 기다린다. 마지막 요청 뒤 보관 시간이 지난 대화와, 대화 수
    상한을 넘은 가장 오래된 대화는 요청이 끝날 때마다 대화 기억에서 지운다. 처리 중이거나 기다리는 요청이
    있는 대화는 지우지 않는다. 서버 메모리에 두므로 재시작하면 대화 기억과 함께 사라진다.
    """

    def __init__(self, clock: Callable[[], float] = time.monotonic) -> None:
        self._clock = clock
        self._guard = threading.Lock()
        self._threads: dict[str, _Thread] = {}
        # 마지막 요청이 끝난 시각. 오래된 대화가 앞에 온다.
        self._seen: OrderedDict[str, float] = OrderedDict()

    def acquire(self, key: str, timeout: float) -> bool:
        """대화의 잠금을 잡으면 True, 시간 안에 못 잡으면 False.

        대화마다 기다리는 요청은 하나까지다. 처리 중인 요청과 기다리는 요청이 이미 있으면 기다리지 않고
        False를 돌려준다. 기다리는 요청은 서버 스레드를 하나씩 잡으므로, 한 대화로 연달아 보내 스레드를
        모두 차지하지 못하게 한다.
        """
        with self._guard:
            thread = self._threads.setdefault(key, _Thread())
            if thread.users >= 2:
                return False
            thread.users += 1
        if thread.lock.acquire(timeout=timeout):
            return True
        with self._guard:
            thread.users -= 1
        return False

    def release(
        self,
        key: str,
        delete: Callable[[str], None] | None,
        ttl: float,
        max_threads: int,
        *,
        stored: bool = True,
    ) -> None:
        """잠금을 풀고, 보관 기한이 지났거나 상한을 넘은 대화를 delete로 지운다.

        stored는 이 대화가 대화 기억에 남아 있는지다. 하루 한도·키 없음처럼 기록 없이 끝난 요청은 보관 목록과
        상한에 넣지 않는다. 그렇지 않으면 새 대화 ID로 거절된 요청만 보내도 다른 대화가 밀려 지워진다.
        삭제는 _guard 안에서 해, 지우는 동안 같은 대화의 새 요청이 잠금을 잡지 못하게 한다.
        """
        with self._guard:
            thread = self._threads[key]
            thread.users -= 1
            thread.lock.release()
            if not stored:
                if thread.users == 0 and key not in self._seen:
                    del self._threads[key]
                return
            now = self._clock()
            self._seen[key] = now
            self._seen.move_to_end(key)
            for old in self._expired(now, ttl, max_threads, keep=key):
                # 대화 키(사용자 ID:대화 ID)는 로그에 남기지 않는다.
                logger.info("보관 기한이 지났거나 대화 수 상한을 넘은 대화를 지운다")
                if delete is None:
                    continue
                try:
                    delete(old)
                except Exception:
                    # 다른 대화를 지우다 난 오류로 지금 요청을 실패시키지 않는다.
                    logger.exception("대화 기억에서 대화를 지우지 못했다")

    def _expired(
        self, now: float, ttl: float, max_threads: int, keep: str
    ) -> list[str]:
        """지울 대화를 골라 목록에서 뺀다. 오래된 대화부터 보고, 방금 끝난 대화(keep)는 남긴다.

        _guard 안에서 부른다.
        """
        idle = [k for k in self._seen if k != keep and self._threads[k].users == 0]
        over = len(self._seen) - max_threads
        expired = []
        for key in idle:
            if now - self._seen[key] > ttl or over > 0:
                expired.append(key)
                over -= 1
        for key in expired:
            del self._seen[key]
            del self._threads[key]
        return expired


def count_turns(messages: list[BaseMessage]) -> int:
    """대화 기억에 남은 사용자 턴 수."""
    return sum(isinstance(m, HumanMessage) for m in messages)


daily_usage = DailyUsage()
demo_sessions = DemoSessions()
conversations = Conversations()


@lru_cache
def _graph_for(
    model: str,
    effort: str,
    max_tokens: int,
    api_key: str,
    timeout: float,
    max_retries: int,
    max_steps: int,
    max_seconds: float,
    prompt_cache: bool,
) -> CompiledStateGraph:
    chat_model = ChatAnthropic(
        model=model,
        api_key=api_key,
        effort=effort,
        max_tokens=max_tokens,
        timeout=timeout,
        max_retries=max_retries,
    )
    return build_graph(
        chat_model,
        tools=TOOLS,
        checkpointer=checkpointer,
        max_steps=max_steps,
        max_seconds=max_seconds,
        prompt_cache=prompt_cache,
        profile_store=get_profile_store(),
    )


def get_agent(
    settings: Annotated[AgentSettings, Depends(get_settings)],
) -> CompiledStateGraph | None:
    """요청 때 그래프와 LLM 클라이언트를 만든다. API 키가 없으면 None이고 시세표 안내로 답한다."""
    if (
        settings.anthropic_api_key is None
        or not settings.anthropic_api_key.get_secret_value()
    ):
        return None
    return _graph_for(
        settings.agent_model,
        settings.agent_effort,
        settings.agent_max_tokens,
        settings.anthropic_api_key.get_secret_value(),
        settings.agent_timeout_seconds,
        settings.agent_max_retries,
        settings.agent_max_steps,
        settings.agent_turn_timeout_seconds,
        settings.agent_prompt_cache,
    )


def warm_up(settings: AgentSettings | None = None) -> None:
    """서버를 시작할 때 첫 상담이 기다릴 준비를 미리 한다(main.py lifespan).

    병원·가격·역·일본 시술명 데이터, 환율(web 파일을 기다려 한 번 읽는다), 그래프와 LLM 클라이언트를 만든다.
    하나가 실패해도 서버는 뜨고, 그 준비는 원래대로 첫 요청 때 한다.
    """
    settings = settings or get_settings()
    steps: list[tuple[str, Callable[[], object]]] = [
        ("catalog", get_catalog),
        ("locations", get_locations),
        ("jp_names", get_jp_names),
        ("fx", lambda: get_fx_provider().refresh()),
        ("agent", lambda: get_agent(settings)),
    ]
    if settings.agent_demo_cache:
        steps.append(("demo", load_demo))
    for name, step in steps:
        started = time.monotonic()
        try:
            step()
        except Exception:
            logger.exception("서버 시작 준비 실패: %s", name)
            continue
        logger.info(
            "서버 시작 준비 %s: %.0fms", name, (time.monotonic() - started) * 1000
        )


def fallback_response(
    thread_id: UUID, lang: Lang, reason: FallbackReason
) -> ChatResponse:
    return ChatResponse(
        thread_id=thread_id,
        lang=lang,
        fallback=reason,
        condition_summary="",
        answer=FALLBACK_ANSWER[reason][lang],
        cards=[],
        exclusions=[],
        questions=[],
        suggestions=[],
        cautions=[],
        disclaimer=DISCLAIMER[lang],
    )


@dataclass(frozen=True)
class _Turn:
    """한 턴을 시작할 때 정한 값. early가 있으면 그래프를 돌리지 않고 그 응답으로 끝낸다."""

    thread_id: UUID
    key: str
    config: dict
    # 1차 판별 응답 언어(메시지 글자 → 직전 턴 언어 → 화면 언어). 그래프 입력과 그래프 밖 안내에 쓴다.
    lang: Lang
    early: ChatResponse | None
    # 잠금을 잡은 대화 목록. 잡았으면 _end에서 같은 목록에 푼다. 못 잡았으면 None.
    conversations: Conversations | None
    # 이번 턴의 LLM 호출·도구 실행 시각. config의 callbacks에도 들어 있다(설계 문서 6장 관측).
    timer: TurnTimer
    # early로 끝낼 때 이 대화가 대화 기억에 있는지. 턴 시작 때 읽은 상태로 정한다. 모르면 None이고 _end가 읽는다.
    stored: bool | None = None


class ChatService:
    """대화 한 턴을 처리한다. 그래프와 설정은 요청마다 주입받는다."""

    def __init__(
        self,
        agent: CompiledStateGraph | None,
        settings: AgentSettings,
        threads: ThreadStore | None = None,
    ) -> None:
        self._agent = agent
        self._settings = settings
        # 화면이 지난 턴을 다시 그리도록 턴마다 응답을 보관한다(설계 문서 10장, #94).
        self._threads = threads if threads is not None else get_thread_store()
        self._streams: list[AsyncGenerator[ChatStreamEvent, None]] = []

    async def aclose(self) -> None:
        """요청이 끝날 때(연결이 끊긴 경우 포함) 이 요청이 연 스트림을 닫아 대화 잠금을 푼다.

        연결이 끊기면 FastAPI가 스트림을 취소해 보통은 이미 닫혀 있다. 끝까지 읽지 않은 채 남은 스트림도
        가비지 컬렉터를 기다리지 않고 여기서 닫는다.
        """
        for gen in self._streams:
            await gen.aclose()
        self._streams.clear()

    async def chat(self, body: ChatRequest) -> ChatResponse:
        turn = await self._begin(*self._open(body), body)
        response: ChatResponse | None = None
        ran = False
        try:
            if turn.early is not None:
                response = turn.early
                return response
            try:
                state = await self._agent.ainvoke(
                    self._input(body, turn.lang), turn.config
                )
            except Exception:
                logger.exception("에이전트 실행 실패")
                response = fallback_response(turn.thread_id, turn.lang, "error")
                return response
            response = self._respond(state, turn.thread_id, turn.lang)
            ran = True
            return response
        finally:
            try:
                # 그래프가 끝까지 돌았으면 대화 기억에 남아 있으므로 다시 읽지 않는다.
                self._end(turn, body, response, stored=True if ran else None)
            finally:
                _log_timing(turn.timer, "chat", response)

    def stream(self, body: ChatRequest) -> AsyncIterator[ChatStreamEvent]:
        gen = self._stream(body)
        self._streams.append(gen)
        return gen

    async def _stream(self, body: ChatRequest) -> AsyncGenerator[ChatStreamEvent, None]:
        """chat과 같은 순서로 처리하되, 답변 글을 만들어지는 대로 보낸다.

        start → progress·delta(0개 이상) → done 순서다. progress는 도구를 부르기 시작할 때 그 단계를
        알린다. done의 응답은 chat과 같고, 화면은 이어 붙인 답변을 done의 answer로 바꾼다. 답변은
        finalize가 금액을 거르기 전의 글이므로, 문장·줄이 끝날 때마다 같은 규칙(`drop_unknown_amounts`)으로 걸러 지금까지 보낸 글 뒤에 이어지는 부분만 보낸다.

        start는 대화 잠금을 기다리기 전에 보낸다. 잠금은 done을 보낸 뒤 풀고, 연결이 끊기면 FastAPI가 스트림을
        취소해(그래프 실행도 함께 취소된다) 푼다. 끝까지 읽지 않은 스트림은 요청이 끝날 때 `aclose`가 닫는다.
        """
        thread_id, key, config, timer = self._open(body)
        yield ChatStreamStart(type="start", thread_id=thread_id)
        turn = await self._begin(thread_id, key, config, timer, body)
        sent: ChatResponse | None = None
        ran: list[bool] = []
        try:
            # 이 generator가 닫히거나 취소되면 안쪽 스트림(그래프 실행)도 바로 닫는다.
            async with aclosing(self._stream_turn(turn, body, ran)) as events:
                async for event in events:
                    if isinstance(event, ChatStreamDone):
                        sent = event.response
                        turn.timer.mark_done()
                    yield event
        finally:
            try:
                self._end(turn, body, sent, stored=True if ran else None)
            finally:
                _log_timing(turn.timer, "stream", sent)

    async def _stream_turn(
        self, turn: _Turn, body: ChatRequest, ran: list[bool]
    ) -> AsyncGenerator[ChatStreamEvent, None]:
        """그래프가 끝까지 돌면 ran에 True를 넣는다(_end가 대화 기억을 다시 읽지 않게)."""
        if turn.early is not None:
            yield ChatStreamDone(type="done", response=turn.early)
            return
        # 단계가 끝날 때마다 받는 그래프 상태(values). 대화 기억을 다시 읽지 않고 금액 대조와 응답 조립에 쓴다.
        latest: dict = {}
        answers = _AnswerStream(lambda: known_amounts(latest.get("messages", [])))
        progress = _ProgressStream()
        try:
            async for mode, data in self._agent.astream(
                self._input(body, turn.lang),
                turn.config,
                stream_mode=["messages", "values"],
            ):
                if mode == "values":
                    latest = data
                    continue
                chunk, meta = data
                if meta.get("langgraph_node") != "agent" or not isinstance(
                    chunk, AIMessageChunk
                ):
                    continue
                for stage in progress.feed(chunk):
                    yield ChatStreamProgress(type="progress", stage=stage)
                if text := answers.feed(chunk):
                    turn.timer.mark_first_delta()
                    yield ChatStreamDelta(type="delta", text=text)
            state = latest or self._agent.get_state(turn.config).values
            ran.append(True)
        except Exception:
            logger.exception("에이전트 실행 실패")
            yield ChatStreamDone(
                type="done",
                response=fallback_response(turn.thread_id, turn.lang, "error"),
            )
            return
        yield ChatStreamDone(
            type="done", response=self._respond(state, turn.thread_id, turn.lang)
        )

    def _open(self, body: ChatRequest) -> tuple[UUID, str, dict, TurnTimer]:
        """대화 ID, 대화 기억 키, 그래프 설정, 턴 시간 기록을 정한다. 턴 시간은 여기서부터 잰다."""
        timer = TurnTimer()
        thread_id = body.thread_id or uuid4()
        # 다른 사용자의 대화 ID로 대화를 이어 읽지 못하도록 사용자 ID와 묶어 저장한다.
        key = thread_key(body.user_id, thread_id)
        config = {
            # 사용자 ID는 사용자 기억을 읽고 쓸 때 그래프가 쓴다. LLM에는 넘기지 않는다(ADR 0019).
            "configurable": {"thread_id": key, "user_id": str(body.user_id)},
            # 단계 한도는 그래프가 먼저 멈춘다. 이 값은 그보다 넉넉한 안전장치다(노드 4개 + 단계마다 2개).
            "recursion_limit": self._settings.agent_max_steps * 2 + 10,
            "callbacks": [timer],
        }
        return thread_id, key, config, timer

    async def _begin(
        self,
        thread_id: UUID,
        key: str,
        config: dict,
        timer: TurnTimer,
        body: ChatRequest,
    ) -> _Turn:
        """대화 잠금을 잡고, 그래프 없이 끝낼 턴(대기 초과·턴 상한·데모·키 없음·하루 한도)을 가린다.

        턴 상한과 대기 초과는 LLM을 부르지 않으므로 하루 한도에 세지 않는다.

        잠금은 스레드에서 기다려 이벤트 루프를 막지 않는다. 기다리는 동안 요청이 취소돼도 스레드가 끝날 때까지
        취소를 미루므로(anyio 기본값) 잡은 잠금을 놓치지 않는다. 잠금을 잡은 뒤에는 await 없이 _Turn을 돌려주고,
        부른 쪽은 바로 try/finally에서 _end로 푼다.
        """
        registry = conversations
        # 잠금 전에는 대화 기록을 읽지 않으므로 이번 메시지 글자만 본다(못 정하면 화면 언어).
        lang = detect_lang(body.message) or body.lang
        acquired = await anyio.to_thread.run_sync(
            registry.acquire, key, self._settings.agent_thread_wait_seconds
        )
        if not acquired:
            logger.warning("같은 대화의 앞 요청이 끝나지 않아 기다리지 않고 답한다")
            return _Turn(
                thread_id=thread_id,
                key=key,
                config=config,
                lang=lang,
                early=fallback_response(thread_id, lang, "busy"),
                conversations=None,
                timer=timer,
            )
        stored: bool | None = None
        try:
            # 대화 기억은 턴 시작 때 한 번만 읽는다. 대화가 길수록 읽을 때마다 기록 전체를 되살리는 비용이 든다.
            state = (
                self._agent.get_state(config).values if self._agent is not None else {}
            )
            lang = self._turn_lang(state, body)
            early = self._early_reply(thread_id, key, config, body, lang, state)
            # 데모 녹화 응답(fallback 없음)은 대화 기억에 녹화 턴을 넣는다.
            stored = self._agent is not None and (
                bool(state.get("messages"))
                or (early is not None and early.fallback is None)
            )
        except Exception:
            # 잠금을 잡은 뒤라 예외를 그대로 올리면 잠금이 풀리지 않는다. 시세표 안내로 끝내고 _end가 푼다.
            logger.exception("턴 시작 처리 실패")
            early = fallback_response(thread_id, lang, "error")
            stored = None
        return _Turn(
            thread_id=thread_id,
            key=key,
            config=config,
            lang=lang,
            early=early,
            conversations=registry,
            timer=timer,
            stored=stored if early is not None else None,
        )

    @staticmethod
    def _turn_lang(state: dict, body: ChatRequest) -> Lang:
        """1차 판별(설계 문서 2장). 직전 턴 응답 언어는 대화 기억(state)에 남은 값이다."""
        previous = state.get("answered_lang")
        if detect_lang(body.message):
            source = "message"
        elif previous:
            source = "previous"
        else:
            source = "screen"
        lang = turn_lang(body.message, previous, body.lang)
        # 메시지 본문은 로그에 남기지 않는다.
        logger.info("1차 응답 언어 %s (%s)", lang, source)
        return lang

    def _early_reply(
        self,
        thread_id: UUID,
        key: str,
        config: dict,
        body: ChatRequest,
        lang: Lang,
        state: dict,
    ) -> ChatResponse | None:
        """그래프 없이 끝낼 턴이면 그 응답(턴 상한·데모·키 없음·하루 한도), 아니면 None.

        state는 턴 시작 때 읽은 대화 기억이다.
        """
        if self._agent is not None and (
            count_turns(state.get("messages", [])) >= self._settings.agent_max_turns
        ):
            logger.warning("한 대화의 최대 턴 수를 넘어 새 대화를 안내한다")
            return fallback_response(thread_id, lang, "turn_limit")
        if self._settings.agent_demo_cache and (
            demo := self._demo_reply(config, key, body, thread_id, lang, state)
        ):
            return demo
        if self._agent is None:
            logger.warning("API 키가 없어 시세표 안내로 답한다")
            return fallback_response(thread_id, lang, "error")
        if not daily_usage.take(
            body.user_id,
            self._settings.agent_daily_limit,
            self._settings.agent_user_daily_limit,
        ):
            logger.warning("하루 호출 한도를 넘어 시세표 안내로 답한다")
            return fallback_response(thread_id, lang, "daily_limit")
        return None

    def _end(
        self,
        turn: _Turn,
        body: ChatRequest,
        response: ChatResponse | None,
        stored: bool | None = None,
    ) -> None:
        """잠금을 풀고, 대화 기억에 남은 대화면 이번 턴을 보관소에도 넣는다(#94).

        대화 기억에 없는 요청(첫 턴부터 하루 한도로 거절 등)은 보관하지 않는다. 넣으면 대화 기억의 보관 기한·상한
        정리에 걸리지 않아 쌓인다. 대화 기억이 오래된 대화를 지울 때 보관소에서도 같이 지워, 화면이 다시 그리는
        대화와 Claude가 기억하는 대화가 어긋나지 않게 한다.
        """
        if turn.conversations is None:
            return
        saver = self._agent.checkpointer if self._agent is not None else None
        if stored is None:
            stored = turn.stored
        if saver is None:
            stored = False
        elif stored is None:
            # 그래프가 도중에 실패한 턴처럼 남았는지 모를 때만 읽는다.
            try:
                stored = saver.get_tuple(turn.config) is not None
            except Exception:
                logger.exception("대화 기억을 읽지 못했다")
                stored = False
        if stored and response is not None:
            try:
                self._threads.append(
                    turn.key,
                    ThreadTurn(
                        message=body.message, answers=body.answers, response=response
                    ),
                )
            except Exception:
                # 보관에 실패해도 이번 응답은 그대로 나간다. 새로고침 때 그 턴만 빠진다.
                logger.exception("대화 턴을 보관하지 못했다")
        threads = self._threads

        def delete(key: str) -> None:
            try:
                threads.delete(key)
            finally:
                saver.delete_thread(key)

        turn.conversations.release(
            turn.key,
            delete if saver else None,
            self._settings.agent_thread_ttl_seconds,
            self._settings.agent_max_threads,
            stored=stored,
        )

    @staticmethod
    def _input(body: ChatRequest, lang: Lang) -> dict:
        return {"messages": [HumanMessage(body.message)], "lang": lang}

    @staticmethod
    def _respond(state: dict, thread_id: UUID, lang: Lang) -> ChatResponse:
        """lang은 1차 판별 언어다. 답을 냈으면 finalize가 상태에 남긴 실제 답의 언어를 쓴다."""
        if failure := read_failure(state):
            logger.warning("에이전트가 답하지 못해 시세표 안내로 답한다: %s", failure)
            return fallback_response(thread_id, lang, "error")
        reply = read_reply(state)
        lang = state.get("answered_lang") or lang
        return ChatResponse(
            thread_id=thread_id,
            lang=lang,
            fallback=None,
            disclaimer=DISCLAIMER[lang],
            cards=read_cards(state),
            exclusions=read_exclusions(state),
            # card_reasons는 cards에 합쳐졌으므로 응답에 따로 내보내지 않는다.
            # 안전 판정은 건강 정보라 화면에 보내지 않는다(설계 문서 4.8).
            # 기억할 조건은 그래프가 사용자 기억에 저장했으므로 화면에 보내지 않는다(ADR 0019).
            **reply.model_dump(exclude={"card_reasons", "safety_stop", "remember"}),
        )

    def _demo_reply(
        self,
        config: dict,
        key: str,
        body: ChatRequest,
        thread_id: UUID,
        lang: Lang,
        state: dict,
    ) -> ChatResponse | None:
        """대본과 같은 메시지면 녹화 응답(설계 문서 13장 데모 고정, ADR 0015). 아니면 None.

        API 키가 없거나 Claude에 닿지 않아도 대본 안에서는 답하고, 하루 한도에 세지 않는다. 키가 없으면
        대화 기억을 볼 수 없어, 대본이 처음 보는 대화 ID는 모두 새 대화로 본다. 녹화본이 잘못돼도(파일 형식,
        녹화 뒤 바뀐 응답 형식) 데모 때문에 대화가 실패하지 않도록 로그만 남기고 실제 경로로 넘어간다.
        """
        agent = self._agent
        try:
            is_new = body.thread_id is None or not state.get("messages")
            # 녹화본은 1차 판별 언어로 찾는다. 메시지 글자로 언어가 정해지면 화면 언어가 달라도 같은 녹화본이다
            # ("Rejuran?"처럼 정해지지 않는 첫 메시지는 화면 언어로 찾는다).
            hit = demo_sessions.take(load_demo(), key, is_new, body.message, lang)
            if hit is None:
                return None
            script, turn = hit
            response = demo_response(script, turn, thread_id)
            if agent is not None:
                # 대본에서 벗어난 다음 턴을 실제 Claude가 앞 맥락과 함께 이어 답하게 한다.
                agent.update_state(
                    config,
                    {
                        "messages": recorded_messages(turn),
                        "lang": response.lang,
                        "answered_lang": response.lang,
                    },
                    as_node="finalize",
                )
        except Exception:
            logger.exception("데모 녹화 응답을 쓰지 못해 실제 경로로 답한다")
            return None
        logger.info("데모 대본 %s의 녹화 응답으로 답한다", script.id)
        return response


def _log_timing(timer: TurnTimer, mode: str, response: ChatResponse | None) -> None:
    """턴별 도구 호출과 소요 시간을 구조화 로그로 남긴다(설계 문서 6장 관측, #116).

    로그 레코드의 `turn_timing`에 같은 값을 담아, 측정 스크립트가 문장을 다시 읽지 않고 쓴다.
    기록에 실패해도 응답에는 영향을 주지 않는다.
    """
    try:
        fallback = response.fallback if response is not None else "no_response"
        record = timer.record(mode=mode, fallback=fallback)
        logger.info(
            "%s %s",
            TIMING_LOG,
            json.dumps(record, ensure_ascii=False),
            extra={"turn_timing": record},
        )
    except Exception:
        logger.exception("턴 시간을 기록하지 못했다")


# 문장이나 줄이 끝나는 곳. 금액 검사는 문장·줄 단위라 여기까지만 보낸다.
_SEGMENT_END = re.compile(r"[\n。！？!?]|[.](?=\s)")
# 응답 칸에서 answer 뒤에 오는 칸들. 이 중 하나가 보이면 answer는 다 나온 것이다.
_FIELDS = list(AgentReply.model_fields)
_AFTER_ANSWER = set(_FIELDS[_FIELDS.index("answer") + 1 :])


class _AnswerStream:
    """LLM 출력 조각에서 응답 칸 JSON의 answer만 뽑아, 새로 보낼 글을 돌려준다.

    응답 칸은 구조화 출력(JSON)이라 조각을 모아 부분 JSON으로 읽는다(langchain-core
    `parse_partial_json`). 도구를 부르는 단계의 메시지에는 answer가 없어 아무것도 내지 않는다.
    빈 응답 재요청처럼 같은 턴에 메시지가 새로 시작되면 처음부터 다시 모은다.

    조각마다 모은 글 전체를 다시 읽으면 답이 길수록 느려진다(조각 수 × 글 길이). 그래서 보낼 글이 바뀔 수 있는
    조각에서만 다시 읽는다.
    - 문장·줄 끝(`_SEGMENT_END`)이나 칸 경계(따옴표, 괄호, 쉼표)가 될 글자가 든 조각, 바로 앞 조각이 그런 글자로 끝난 조각
      (". " 의 공백, JSON 줄바꿈 `\\n`의 n처럼 끝이 다음 조각에서 정해지는 경우), 아직 끝나지 않은 `\\u` 이스케이프.
    - 금액 대조는 보낼 수 있는 끝이 늘었을 때만 한다.
    - answer가 끝나 다 보냈으면 그 메시지의 나머지 칸은 읽지 않는다.
    """

    # 이 글자가 없으면 문장·줄 끝도, answer 다음 칸의 시작(따옴표, 값의 괄호·쉼표)도 생기지 않는다.
    _TRIGGERS = frozenset('\\"\n。！？!?.[]{}:,')

    def __init__(self, known: Callable[[], set]) -> None:
        self._known = known
        self._message_id: str | None = None
        self._raw = ""
        self._sent = ""
        self._screened_to = 0
        self._done = False
        self._amounts: set | None = None

    def feed(self, chunk: AIMessageChunk) -> str:
        if chunk.id != self._message_id:
            self._message_id, self._raw = chunk.id, ""
            self._screened_to, self._done = 0, False
        if chunk.tool_call_chunks or not chunk.text or self._done:
            return ""
        before = self._raw
        self._raw += chunk.text
        if not (
            self._TRIGGERS.intersection(chunk.text)
            or (before and before[-1] in self._TRIGGERS)
            or "\\" in before[-6:]
        ):
            return ""
        parsed = parse_partial_json(self._raw)
        answer = parsed.get("answer") if isinstance(parsed, dict) else None
        if not isinstance(answer, str):
            return ""
        finished = bool(parsed.keys() & _AFTER_ANSWER)
        if finished:
            # 다음 칸이 시작됐으면 답변이 끝난 것이라 끝까지 보낸다.
            end = len(answer)
        else:
            ends = [m.end() for m in _SEGMENT_END.finditer(answer)]
            if not ends:
                return ""
            end = ends[-1]
        if end == self._screened_to and not finished:
            return ""
        self._screened_to = end
        self._done = finished
        if self._amounts is None:
            # 마지막 LLM 단계에서 처음 한 번 읽는다. 그때는 이번 턴 도구 결과가 모두 기록돼 있다.
            self._amounts = self._known()
        screened, _ = drop_unknown_amounts(answer[:end], self._amounts)
        if not screened.startswith(self._sent):
            # 앞서 보낸 글과 이어지지 않으면 더 보내지 않는다. done의 answer가 최종이다.
            return ""
        text, self._sent = screened[len(self._sent) :], screened
        return text


# 도구 이름 → 화면에 알릴 진행 단계(#107). 도구를 더하면 여기에도 더한다(테스트가 빠진 도구를 잡는다).
TOOL_STAGES: dict[str, ProgressStage] = {
    "resolve_location": "location",
    "recommend_treatments": "treatments",
    "match_jp_treatment": "jp_match",
    "search_clinics": "clinics",
    "search_bundle": "bundle",
    "plan_trip": "plan",
    "get_booking_options": "booking",
}


class _ProgressStream:
    """LLM 출력 조각에서 부르기 시작한 도구를 찾아, 새로 알릴 진행 단계를 돌려준다.

    도구 이름은 도구 호출의 첫 조각(`tool_call_chunks`의 name)에만 온다. 바로 앞에 알린 단계와 같으면
    다시 알리지 않는다(같은 도구를 한 번에 여러 번 부르는 비교 질문 등).
    """

    def __init__(self) -> None:
        self._last: ProgressStage | None = None

    def feed(self, chunk: AIMessageChunk) -> list[ProgressStage]:
        stages = []
        for call in chunk.tool_call_chunks:
            stage = TOOL_STAGES.get(call.get("name") or "")
            if stage is not None and stage != self._last:
                stages.append(stage)
                self._last = stage
        return stages


async def get_chat_service(
    agent: Annotated[CompiledStateGraph | None, Depends(get_agent)],
    settings: Annotated[AgentSettings, Depends(get_settings)],
) -> AsyncIterator[ChatService]:
    """요청마다 서비스를 만들고, 응답이 끝나면(연결이 끊긴 경우 포함) 서비스가 연 스트림을 닫는다.

    router는 `scope="request"`로 받아 응답을 다 보낸 뒤에 닫히게 한다.
    """
    service = ChatService(agent, settings)
    try:
        yield service
    finally:
        await service.aclose()


class ProfileService:
    """사용자 기억 보기·지우기(설계 문서 10장, ADR 0019)."""

    def __init__(self, store: ProfileStore) -> None:
        self._store = store

    def get(self, user_id: UUID) -> UserProfileResponse:
        """저장된 기억. 없거나 보관 기한이 지났으면 모든 칸이 비어 있다."""
        profile = self._store.get(user_id)
        if profile is None:
            return UserProfileResponse(
                visitor=None,
                budget=None,
                arrival_date=None,
                return_date=None,
                location=None,
                concerns=[],
                avoid_needle=None,
                jp_treatments=[],
                updated_at=None,
            )
        location = (
            get_locations().get(profile.location_id) if profile.location_id else None
        )
        return UserProfileResponse(
            visitor=profile.visitor,
            budget=(
                ProfileBudgetResponse(**profile.budget.model_dump())
                if profile.budget
                else None
            ),
            arrival_date=profile.arrival_date,
            return_date=profile.return_date,
            location=(
                ProfileLocation(
                    location_id=location.id,
                    name_ja=location.name_ja,
                    name_ko=location.name_ko,
                )
                if location
                else None
            ),
            concerns=list(profile.concerns),
            avoid_needle=profile.avoid_needle,
            jp_treatments=list(profile.jp_treatments),
            updated_at=profile.updated_at,
        )

    def delete(self, user_id: UUID) -> None:
        """전체를 지운다. 저장된 게 없어도 같은 결과다."""
        self._store.delete(user_id)


def get_profile_service() -> ProfileService:
    return ProfileService(get_profile_store())


class UnknownThreadError(Exception):
    """보관된 대화가 없다. 보관 기한이 지났거나, 서버를 재시작했거나, 다른 사용자의 대화 ID다."""


class ThreadService:
    """지난 대화 턴 조회(설계 문서 10장 대화 기록 불러오기)."""

    def __init__(self, store: ThreadStore) -> None:
        self._store = store

    def get(self, user_id: UUID, thread_id: UUID) -> ThreadHistory:
        turns = self._store.get(thread_key(user_id, thread_id))
        if turns is None:
            raise UnknownThreadError(str(thread_id))
        return ThreadHistory(thread_id=thread_id, turns=turns)


def get_thread_service() -> ThreadService:
    return ThreadService(get_thread_store())
