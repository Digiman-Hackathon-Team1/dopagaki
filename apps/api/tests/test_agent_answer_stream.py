"""스트림 답변 뽑기(`_AnswerStream`). 다시 읽는 조각을 줄여도 보내는 글과 시점은 조각마다 다시 읽을 때와 같다."""

import json
import random

import pytest
from agent_fakes import reply_message
from langchain_core.messages import AIMessageChunk
from langchain_core.utils.json import parse_partial_json

from api.agent import service as agent_service
from api.agent.amounts import drop_unknown_amounts
from api.agent.service import _AFTER_ANSWER, _SEGMENT_END, _AnswerStream

KNOWN = {("JPY", 21000), ("KRW", 189000)}


class EveryChunk:
    """조각마다 모은 글 전체를 다시 읽는 원래 방식. 비교 기준이다."""

    def __init__(self) -> None:
        self._message_id = None
        self._raw = ""
        self._sent = ""

    def feed(self, chunk: AIMessageChunk) -> str:
        if chunk.id != self._message_id:
            self._message_id, self._raw = chunk.id, ""
        if chunk.tool_call_chunks or not chunk.text:
            return ""
        self._raw += chunk.text
        parsed = parse_partial_json(self._raw)
        answer = parsed.get("answer") if isinstance(parsed, dict) else None
        if not isinstance(answer, str):
            return ""
        if parsed.keys() & _AFTER_ANSWER:
            ends = [len(answer)]
        else:
            ends = [m.end() for m in _SEGMENT_END.finditer(answer)]
        if not ends:
            return ""
        screened, _ = drop_unknown_amounts(answer[: ends[-1]], KNOWN)
        if not screened.startswith(self._sent):
            return ""
        text, self._sent = screened[len(self._sent) :], screened
        return text


ANSWERS = [
    "リジュランは¥21,000です。江南駅から近いです! 予約はお早めに。",
    "리쥬란은 ₩189,000이에요. 강남역에서 가까워요.\n\n| 병원 | 가격 |\n|---|---|\n| A | ₩189,000 |\n",
    "Rejuran costs ¥21,000. It is near Gangnam. Book early?",
    "金額は¥99,999です。こちらは大丈夫です。「引用」もあります。",
    '따옴표 "강조"와 역슬래시 \\ 도 있어요. 끝',
    "문장 끝 표시가 없는 답",
]


def chunks_of(text: str, sizes: list[int], message_id: str) -> list[AIMessageChunk]:
    out, i, k = [], 0, 0
    while i < len(text):
        size = sizes[k % len(sizes)]
        out.append(AIMessageChunk(content=text[i : i + size], id=message_id))
        i, k = i + size, k + 1
    return out


def raw_reply(answer: str, ascii_only: bool) -> str:
    reply = json.loads(reply_message(answer, condition_summary="리쥬란, 강남").text)
    return json.dumps(reply, ensure_ascii=ascii_only)


CHUNKINGS = [[1], [2], [3], [5], [7, 1, 2], [13]] + [
    [random.Random(seed).randint(1, 9) for _ in range(50)] for seed in range(8)
]


@pytest.mark.parametrize("ascii_only", [False, True])
@pytest.mark.parametrize("answer", ANSWERS)
def test_sends_same_text_at_same_chunks_as_reading_every_chunk(
    answer: str, ascii_only: bool
) -> None:
    raw = raw_reply(answer, ascii_only)
    for sizes in CHUNKINGS:
        stream, reference = _AnswerStream(lambda: KNOWN), EveryChunk()
        chunks = chunks_of(raw, sizes, "m1")
        got = [stream.feed(c) for c in chunks]
        want = [reference.feed(c) for c in chunks]
        assert got == want, sizes


def test_restarts_on_new_message() -> None:
    stream, reference = _AnswerStream(lambda: KNOWN), EveryChunk()
    first = chunks_of(raw_reply("첫 답이에요. 다음", False)[:40], [3], "m1")
    second = chunks_of(raw_reply("다시 쓴 답이에요. 끝.", False), [4], "m2")
    for chunk in first + second:
        assert stream.feed(chunk) == reference.feed(chunk)


def test_reads_partial_json_less_often(monkeypatch: pytest.MonkeyPatch) -> None:
    answer = "リジュランは¥21,000です" + "とても人気のある施術で" * 40 + "。終わり。"
    calls = 0

    def counting(text: str):
        nonlocal calls
        calls += 1
        return parse_partial_json(text)

    monkeypatch.setattr(agent_service, "parse_partial_json", counting)
    stream = _AnswerStream(lambda: KNOWN)
    chunks = chunks_of(raw_reply(answer, False), [2], "m1")
    text = "".join(stream.feed(c) for c in chunks)

    assert text.endswith("終わり。")
    # 조각마다 다시 읽으면 조각 수만큼 읽는다. 문장 끝·칸 경계가 될 조각에서만 읽고, 답이 끝나면 멈춘다.
    assert calls < len(chunks) / 4
