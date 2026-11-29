# 2026-11-29 응답 시간 측정 원본

결과 문서: [`../../2026-11-29-latency-profile.md`](../../2026-11-29-latency-profile.md) (#116)

| 파일 | 내용 | 만든 도구 |
| --- | --- | --- |
| `baseline-c3150eb.jsonl` | 기준값. 커밋 `c3150eb`(이 PR을 #119 포함 develop에 합친 코드), s15·s16·s17·s18·s1·s9·s13 × 3번(27턴), effort medium | `scripts/measure_turn_cost.py run` |
| `baseline-f114dd9.jsonl` | #119 전. 커밋 `f114dd9`, 같은 대본 × 3번 | 같음 |
| `first-ec8a03a.jsonl` | 1차 측정. 커밋 `ec8a03a`(첫 조각 판정 수정 전), 같은 대본 × 3번 | 같음 |
| `smoke-ec8a03a.jsonl` | 실제 스트림에서 구간이 나뉘는지 본 짧은 확인(s15·s1 × 1번) | 같음 |
| `morning-medium-1.jsonl`, `morning-medium-2.jsonl` | 11/29 오전 임시 측정, effort medium 27턴씩. 앞 파일은 채점 칸이 없다 | 레포 밖 임시 스크립트(아래) |
| `morning-low.jsonl` | 11/29 오전 임시 측정, effort low 27턴 | 같음 |

- `measure_turn_cost.py` 기록은 첫 줄이 실행 조건(`kind: run`)이고, 이어서 Claude 호출마다 `kind: call`, 턴마다 `kind: turn` 줄이 온다. 턴 줄의 `server`가 서버 턴 시간 로그 그대로다. 다시 집계하려면 `uv run python scripts/measure_turn_cost.py summary <파일>`(apps/api에서)을 실행한다.
- 오전 임시 측정 기록은 형식이 다르다. 턴마다 한 줄이고, `events`에 Claude 호출(start·first·end, 사용량)과 도구 실행 시각, `answer`에 답변 본문이 있다. 당시 대본 ID p1~p4는 지금 s15~s18이다. `first`는 사용량만 담긴 빈 시작 조각이 온 때라 thinking 구간을 나누지 못한다.
- 원본에는 사용자 ID·API 키가 없다. 대본 문장과 답변 본문(오전 기록)만 있다.
