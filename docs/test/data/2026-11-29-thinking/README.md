# 2026-11-29 thinking 줄이기 측정 원본 (#125)

결과 문서: [`../../2026-11-29-thinking-latency.md`](../../2026-11-29-thinking-latency.md)

| 파일 | 내용 | 만든 도구 |
| --- | --- | --- |
| `speed-1.jsonl` | 속도. 커밋 `f816cd1`, 설정 4개(`haiku-medium-a`, `haiku-medium-b`, `haiku-low`, `sonnet-low`)를 번갈아 s15·s16·s17·s18·s1·s9·s13 × 3번(설정마다 27턴, 모두 108턴). 설정마다 첫 턴을 한 번 보내 캐시를 채운 뒤 쟀다(`--warmup`) | `scripts/measure_turn_cost.py run --variant ...` |
| `thinking-summary.jsonl` | thinking 요약(`display: "summarized"`)으로 본 마지막 답변 호출의 고민 내용. Haiku medium, s16·s9·s13·s15 한 번씩 | `probes/inspect_thinking.py` |
| `quality-haiku-medium.json` | 품질. 기본 평가 11개 + s15~s18 × 3번, effort medium, 커밋 `f816cd1`, 고치기 전 judge | `scripts/eval_scenarios.py --runs 3 --judge` |
| `quality-haiku-low.json` | 위와 같은 조건, effort low | 같음 |
| `quality-haiku-medium-rejudged.json` | `quality-haiku-medium.json`의 답변을 고친 judge(신규 개원 정보 포함, `644aaad`)로 다시 판정 | `scripts/eval_scenarios.py --rejudge` |
| `quality-haiku-low-prompt.json` | effort low + 프롬프트 맨 앞 규칙(`244f6f5`, 뒤에 되돌림) + 같은 가격 표시(`872bc2d`), 고친 judge | `scripts/eval_scenarios.py --runs 3 --judge` |
| `quality-haiku-medium-tie.json` | effort medium + 같은 가격 표시(`872bc2d`, 뒤에 되돌림), 프롬프트는 develop과 같음, 고친 judge | 같음 |
| `probes/` | 확인용 스크립트 3개(`inspect_thinking.py`, `stream_probe.py`, `graph_probe.py`)와 그 출력. 응답 칸 JSON이 조각으로 흐르는지, Sonnet 마지막 답변의 첫 조각이 언제 오는지 | `probes/README.md` |

- 속도 기록 형식은 `../2026-11-29-latency/README.md`와 같다. 이번부터 호출·턴 줄에 `model`이 있어 비용을 모델 단가로 셈한다. 다시 집계: `uv run python scripts/measure_turn_cost.py summary <파일>`(apps/api에서).
- 품질 기록은 `summary`(시나리오·회차 통과 수, judge별 통과 수)와 `results`(시나리오 → 회차 → 턴: 보낸 말, 도구 호출, 원래 답변, 화면 응답, 채점 실패, judge 판정과 이유)다.
- `thinking-summary.jsonl`은 `probes/inspect_thinking.py`로 만들었다. 에이전트와 같은 그래프에 `ChatAnthropic(thinking={"type": "adaptive", "display": "summarized"})`만 바꿔 넣고 `/api/agent/chat`으로 보낸 뒤, 그 턴 AI 메시지의 thinking 블록을 저장했다. display는 보이는 방식만 바꾸고 thinking 양과 비용은 같다.
- `speed-1.jsonl`의 `haiku-low` s15 2회차는 측정 중 노트북 덮개를 닫아 55분 멈춘 뒤 `ReadTimeout`으로 끝난 턴이다(시세표 안내). 구간 집계에서는 빠진다.
- 원본에는 사용자 ID·API 키가 없다. 품질 기록의 `threadId`는 평가가 턴마다 새로 만든 무작위 대화 ID다. 그 밖에는 대본 문장과 답변 본문만 있다.
