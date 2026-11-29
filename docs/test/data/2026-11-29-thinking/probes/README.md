# 확인용 스크립트와 결과 (#125)

측정 도구(`measure_turn_cost.py`, `eval_scenarios.py`)로는 보이지 않는 것을 확인하려고 만든 일회용 스크립트다. 레포 코드가 아니라 기록으로 둔다. 모두 `apps/api`에서 `uv run python <스크립트 경로> ...`로 실행한다(실제 Claude 호출).

## inspect_thinking.py: 마지막 답변이 무엇을 고민하나

- 에이전트와 같은 그래프에서 `ChatAnthropic(thinking={"type": "adaptive", "display": "summarized"})`만 바꿔 `/api/agent/chat`으로 보낸다. display는 보이는 방식만 바꾸고 thinking 양과 비용은 같다.
- 실행: `uv run python <이 폴더>/inspect_thinking.py --out <결과.jsonl> --only s16,s9,s13,s15` (Haiku medium, 약 $0.01)
- 결과: [`../thinking-summary.jsonl`](../thinking-summary.jsonl). 해석은 결과 문서 6장.

## stream_probe.py: 응답 칸 JSON이 조각으로 흘러오나

- 도구·시스템 프롬프트 없이 짧은 질문 하나("서울에서 리쥬란 받을 때 주의할 점을 다섯 문장으로 알려 줘.")를 보낸다. `response_format=AgentReply`(응답 칸 JSON)가 있을 때와 없을 때를 비교한다.
- 실행: `uv run python <이 폴더>/stream_probe.py` (Haiku 2번, Sonnet 2번, 약 $0.01)
- 2026-11-29 출력:

```text
claude-haiku-5-5   effort=medium json=True  조각  107개, 첫 조각 3.20초, 끝 5.64초, 글자 528
claude-haiku-5-5   effort=medium json=False 조각  111개, 첫 조각 0.72초, 끝 6.49초, 글자 464
claude-sonnet-5-5  effort=low    json=True  조각  141개, 첫 조각 1.27초, 끝 5.55초, 글자 639
claude-sonnet-5-5  effort=low    json=False 조각  155개, 첫 조각 0.46초, 끝 5.47초, 글자 592
```

- 짧은 요청에서는 Sonnet도 응답 칸 JSON을 조각으로 흘려 보낸다. 응답 칸 JSON이 있으면 두 모델 모두 첫 조각이 늦다(Haiku 0.72초 → 3.20초, Sonnet 0.46초 → 1.27초). Haiku의 첫 조각 3.20초는 thinking이 섞였을 수 있다(이 스크립트는 thinking 조각을 따로 세지 않는다).

## graph_probe.py: 실제 그래프에서 마지막 답변 조각이 언제 오나

- 에이전트 그래프를 `stream_mode="messages"`로 돌리며 호출별 조각 수·종류·시각을 출력한다.
- 실행: `uv run python <이 폴더>/graph_probe.py <모델> <effort> "<메시지>"` (Sonnet 1턴 약 $0.03, Haiku 1턴 약 $0.002)
- 2026-11-29 출력. 메시지는 s16 「2泊3日のソウル旅行です。毛穴とハリが気になります。スケジュールを立ててください。」(2박 3일 서울 여행이에요. 모공과 탄력이 신경 쓰여요. 일정을 짜 주세요.)

```text
# claude-sonnet-5-5 low
호출 0: 조각 16개, 종류 ['input_json_delta', 'tool_use'], 도구조각 14, 글 조각 0개 첫 1.47초 끝 1.85초
호출 1: 조각 11개, 종류 ['input_json_delta', 'tool_use'], 도구조각 9, 글 조각 0개 첫 2.47초 끝 2.64초
호출 2: 조각 10개, 종류 ['input_json_delta', 'tool_use'], 도구조각 8, 글 조각 0개 첫 3.46초 끝 3.61초
호출 3: 조각 188개, 종류 ['text'], 도구조각 0, 글 조각 186개 첫 8.69초 끝 10.33초 글 첫 8.69초 글 끝 10.33초 글자 1328
# claude-haiku-5-5 low
호출 0: 조각 19개, 종류 ['input_json_delta', 'thinking', 'tool_use'], 도구조각 14, 글 조각 0개 첫 1.16초 끝 2.55초
호출 1: 조각 195개, 종류 ['text'], 도구조각 0, 글 조각 193개 첫 3.52초 끝 7.49초 글 첫 3.52초 글 끝 7.47초 글자 1107
```

- Sonnet은 마지막 호출(호출 3)을 3.6초쯤 보낸 뒤 8.69초에야 첫 조각이 왔다(약 5.1초). thinking 블록은 없었다. 그 뒤 1,328자가 1.6초 동안 흘렀다.
- Haiku low는 마지막 호출의 첫 조각이 약 1초 만에 왔고 1,107자가 4초 동안 흘렀다.
- 이 Sonnet 턴은 도구를 세 번 불렀다. 세 호출의 도구 이름은 출력하지 않았다.
