# 개인 AI 에이전트(AI 상담실장 도파) 전체 개발설계 참조 아카이브

> **원본 출처:** `darkhos/dopagaki` (`main@1fd8936`, 2026-11-29 기준)  
> **목적:** 팀 백엔드(`apps/api`)와 팀 웹 앱(`apps/web`)을 건드리지 않고, 개인 레포에서 설계·구현·운영한 AI 상담실장 도파의 **Cloudflare Worker 백엔드 · 프론트엔드 UI/훅/API · 프롬프트/도구/후처리 · 기획서 및 개발 문서 전체**를 팀원들이 참고·검토할 수 있도록 그대로 수록한 참조 아카이브입니다.

> [!NOTE]
> 이 디렉토리(`docs/personal-ai-agent/`)는 팀 모노레포 워크스페이스(`pnpm-workspace.yaml`: `apps/*`, `packages/*`) 바깥에 위치하므로 `pnpm check`, `pnpm build`, `pnpm generate`, Railway 배포에 일체 영향을 주지 않습니다.  
> 공용 카탈로그·환율·증빙 데이터(`prices.json`, `naver-fx.json`, `clinic-channels.ts`, `official-proofs.ts`, `ai-rating.ts`, `calc.ts`)는 팀 레포 `apps/web/src/`에 이미 동일 스키마로 존재하므로 중복 적재하지 않았습니다.

---

## 1. 전체 아키텍처

```mermaid
flowchart LR
  subgraph Web["Frontend (React 19 + Vite)"]
    UI["ConciergeView.tsx<br/>미니멀 에디토리얼 셸"]
    Hook["useConciergeChat.ts<br/>세션 복원 · 스트리밍 · 실시간 한/일 번역"]
    Api["agent-api.ts<br/>SSE 클라이언트 + Translate API"]
    Comp["agent/ (Reply · Cards · Questions ·<br/>DopaThinkingOrb · agent.css)"]
    UI --> Hook --> Api
    UI --> Comp
  end

  subgraph Edge["Cloudflare Worker (Hono + Durable Object)"]
    Hono["worker/src/index.ts<br/>/api/health · /api/agent/chat<br/>/api/agent/chat/stream · /api/agent/translate"]
    Svc["service.ts<br/>입력 검증 · IP SHA-256 해시 · 한도 체크"]
    DO["coordinator.ts (SQLite Durable Object)<br/>원자적 일일/분당 레이트 리밋 · 스레드 저장"]
    Eng["engine.ts (Claude Sonnet 5.5)<br/>Tool Loop · Prompt Caching · JSON Schema · 부분 복구"]
    Tools["tools.ts (6개 도구)<br/>단독·묶음 검색 · 위치 · 일본명 매핑 · 추천 · 예약"]
    Post["후처리 파이프라인<br/>amounts.ts · safety.ts · plain-language.ts · memory.ts"]
    Tr["translate.ts (Claude Haiku 5.5)<br/>실시간 KO ↔ JA 카드/답변 번역"]

    Hono --> Svc --> DO
    Hono --> Eng --> Tools
    Eng --> Post
    Hono --> Tr
  end

  Api -- "POST /api/agent/chat/stream (SSE)" --> Hono
  Api -- "POST /api/agent/translate" --> Hono
```

---

## 2. 디렉토리 및 수록 파일 전체 목록 (총 50개)

### 2.1 기획서 · 개발 문서 (`docs/`)
| 파일 | 내용 |
| :--- | :--- |
| `docs/AI_에이전트_AI상담실장_기획서.pdf` | 8페이지 AI 상담실장 제품 기획서 (왜 에이전트인가, 3대 기획 축, 5대 원칙, 10대 편의기능, 로드맵) |
| `docs/DEV_DOCS.md` | 개인 레포 전체 기술 스택·구조·테스트·배포 문서 |
| `docs/5sec-test-ja.md` | 일본인 5초 테스트 체크리스트 |
| `.env.example` | 프론트엔드 환경변수 예시 (`VITE_CONCIERGE_API` 등) |

### 2.2 Cloudflare Worker 백엔드 (`worker/` — 21개 파일 원본 전체)
| 파일 | 역할 |
| :--- | :--- |
| `worker/src/index.ts` | Hono HTTP 컨트롤러 (`/api/health`, `/api/agent/chat`, `/api/agent/chat/stream`, `/api/agent/translate`), CORS, 16KB 바디 제한 |
| `worker/src/agent/engine.ts` | 시스템 프롬프트(MODE A/B/C + 검증 9개 시술 팩트), Anthropic Tool Loop, Prompt Cache Breakpoints, 중복 도구 호출 가드, 강제 최종 응답 및 부분 복구, SSE 스트리밍(`partial-json`) |
| `worker/src/agent/tools.ts` | 6개 검증 코드 도구 (`search_clinics`, `search_bundle_clinics`, `resolve_location`, `match_jp_treatment`, `recommend_treatments`, `get_booking_options`) 및 라이브 가격/환율 로더 |
| `worker/src/agent/coordinator.ts` | SQLite Durable Object (`AgentCoordinator`) — 전역/유저/IP 일일 한도 + IP 1분 슬라이딩 버스트 한도 원자적 처리, 24시간 TTL 스레드 상태 저장 |
| `worker/src/agent/service.ts` | 요청 검증(`validateChatRequest`), IP 해시, DO/KV 폴백 쿼터 체크, 에이전트 턴 오케스트레이션 |
| `worker/src/agent/translate.ts` | Claude Haiku 5.5 기반 실시간 한↔일 응답 번역(`conditionSummary`, `answer`, `cardReasons`, `questions`, `suggestions`, `cautions`, `disclaimer`) — 숫자·금액·브랜드명 보존 |
| `worker/src/agent/plain-language.ts` | 피부과 전문용어 → 쉬운 일상어 결정론적 치환 안전망 (`다운타임`→`회복 기간(붓기·붉은기)`, `엠보싱`→`주사 자국`, `저작근`→`턱 근육`, `숙소나 원하는 지역`→`원하는 지역` 등) |
| `worker/src/agent/amounts.ts` | 도구 결과에 없는 환각 금액(₩/¥) 탐지 및 제거 검증기 |
| `worker/src/agent/safety.ts` | 임신·수유·항암 등 안전 정지 토픽 검사 및 요약문 건강정보 제거 |
| `worker/src/agent/memory.ts` | 스레드 턴 간 조건 메모리 누적(`updateMemoryFromToolCall`, `formatMemoryNote`) |
| `worker/src/agent/inquiry.ts` | 자연스러운 대화체 한/일 예약 문의 메시지 및 강매 방어 접수 메모 생성기 |
| `worker/src/agent/jp-names.ts` | 일본 시술명·일본 벤치마크 병원 매핑 및 단위 차이 안내(`UNIT_NOTES`, `JP_NAMES`) |
| `worker/src/agent/locations.ts` & `stations.json` | 서울 지하철역·랜드마크·생활권 좌표 인덱스 및 거리 계산 |
| `worker/src/agent/price-tags.ts` | 첫 방문·이벤트·요일 한정·앱 혜택·마취비/추가비 태그 분류 |
| `worker/src/agent/agent.test.ts` | Worker 에이전트 통합·단위 테스트(1,156줄) |
| `worker/wrangler.toml`, `package.json`, `package-lock.json`, `tsconfig.json`, `README.md` | Cloudflare Workers 배포·DO 마이그레이션·의존성 설정 및 가이드 |

### 2.3 AI 에이전트 프론트엔드 & 공유 모듈 (`src/`, `audit/`)
| 파일 | 역할 |
| :--- | :--- |
| `src/components/ConciergeView.tsx` | 미니멀 에디토리얼 AI 채팅 셸 (컴팩트 헤더, 4개 스타터 카드, 글래스 알약 입력창, `use-stick-to-bottom`, 부분 복구 재시도 버튼) |
| `src/components/agent/Reply.tsx` | 답변 마크다운 정규화(`normalizeAgentMarkdown`), 4행 비교표 렌더링, 추천/묶음/예약/위치/일본명 카드 조립 |
| `src/components/agent/Cards.tsx` | 1위 번개 스윕(`is-rank1-lightning`), `YenFlow`/`NumFlow` 롤링 숫자, 북마크 저장 버튼, 예약 날짜/시간·인원 선택 및 한/일 문의 메시지 미리보기 |
| `src/components/agent/Questions.tsx` | 인라인 터치 선택형 후속 질문 카드 (단일 선택 즉시 진행 / 다중 선택) |
| `src/components/agent/DopaThinkingOrb.tsx` | 탐색·스트리밍·도파민 버스트(10개 파티클)·안정 4단계 애니메이션 오브 |
| `src/components/agent/PriceTableLink.tsx`, `copy.ts`, `user-id.ts` | 시세표 폴백 링크, 한/일 카피, 익명 유저 ID |
| `src/components/agent/agent.css` | AI 상담 전용 스타일 전체 (2,319줄 — 네이비 가격 강조, 1위 번개 스윕, 탄성 팝, 깜빡임 커서, 비교표, 인라인 질문 카드) |
| `src/components/BilingualMessageBox.tsx`, `DateTimePickerPopover.tsx`, `dopamine-burst.ts` | 예약 카드용 한/일 대조 메시지 박스, `react-day-picker` 날짜·시간 팝오버, 도파민 버스트 이펙트 |
| `src/hooks/useConciergeChat.ts` | SSE 스트리밍 상태 관리, `sessionStorage` 탭 이동 영속화, 페이지 언어 전환 시 자동 실시간 번역(`translateTurnsTo`) |
| `src/lib/agent-api.ts`, `agent-types.ts`, `message-lang.ts`, `bilingual-message.ts` | SSE 클라이언트, 스키마 타입, 2-Layer 하이브리드 언어 감지(`detectMessageLang`), 예약 메시지 치환 유틸 |
| `src/lib/concierge.ts`, `concierge.test.ts`, `concierge-parse.ts`, `concierge-parse.test.ts`, `concierge-ai.ts`, `src/types.ts` | 시술별 회복기간·바늘·고민 매핑(`CONCERN_MENUS`, `DOWNTIME_MAX_DAYS`, `NEEDLE_MENUS`), 오프라인 규칙 파서 및 테스트 |
| `audit/concierge.fuzz.test.ts` | 규칙 파서·입력 퍼즈 테스트 |

---

## 3. 핵심 개발설계 요약

### 3.1 프롬프트 3-모드 출력 규격 (`worker/src/agent/engine.ts`)
| 모드 | 트리거 조건 | 출력 규칙 |
| :--- | :--- | :--- |
| **MODE A** (카드 동반 요약) | 병원·묶음·예약 카드가 함께 반환될 때 (2개 이상 시술 비교 제외) | `answer`를 **1~2문장(한글 ~65자 / 일본어 ~75자)** 핵심 헤드라인으로 제한. 카드에 이미 있는 가격·절약액·평점·주소·URL 반복 금지, 마크다운 표 금지 |
| **MODE B** (시술 비교) | 2개 이상 시술 비교 질문 (`리쥬란 vs 리투오`, `슈링크 인모드 차이` 등) | 1줄 결론 + **검증 9개 시술 팩트 기반 4행 GFM 비교표**(`핵심 효과`, `추천 피부`, `통증`, `회복·외출` — 셀당 4~14자 키워드) + 1줄 추천 가이드 |
| **MODE C** (단일 시술 Q&A) | 단일 시술 통증·유지기간·특징 질문 (`포텐자 아파?`, `리쥬란 몇일 가?`) | 검증 9개 시술 팩트 기반 **2~4줄(한글 120~210자)** 직답 ("병원 상담에서 확인하세요" 회피 금지) |

### 3.2 스캔 최적화 길이 제한 & 질문 억제 원칙
- **`condition_summary`**: 32자 이내 초간결 태그 (예: `리쥬란 2cc + 슈링크 300샷 묶음`, 기본값·제한 없음 나열 금지)
- **`card_reasons`**: 카드당 26자 이내 1줄 포인트 (예: `묶음 총액 최저 · 일본 대비 82% 절약`)
- **`cautions`**: 최대 1줄(45자 이내) 또는 빈 배열
- **`suggestions`**: 2~3개, 각 14자 이내 원탭 칩
- **불필요한 후속 질문 억제**: 이미 병원·묶음·예약 카드를 반환한 턴에는 `questions: []`를 강제하고, 지역을 물을 때도 호텔을 가정하지 않고 `"원하는 지역이 있나요?"` / `"希望のエリアはありますか？"`로 질문
- **일상 피부 고민 거절 방지**: 여드름·모공·홍조·기미·예민 피부 등은 `safety_stop` 대상에서 제외하고 `recommend_treatments` → 병원 검색으로 연결 (`safety_stop`은 현재 임신·수유·항암/이소트레티노인/항응고제 등 명시적 의료 중단 사유만 허용)

### 3.3 속도·안정성·신뢰성 장치
1. **Prompt Caching (`applyPromptCacheBreakpoints`)**: 시스템 프롬프트·도구 정의·대화 이력에 Anthropic 캐시 브레이크포인트 적용
2. **2~3턴 도구 규율 & 중복 호출 가드 (`canonicalToolCallKey`)**: 병렬 도구 호출 유도 + 동일 파라미터 반복 루프 차단 + 스텝 한도 도달 시 최종 구조화 답변 강제 생성
3. **2-Layer 하이브리드 언어 감지 + 실시간 번역**: 입력 텍스트 한글/가나/한자 비율(`detectMessageLang`) + 모델 `reply_lang` + 스레드 fallback 동기화. 사용자가 상단 KO/JA 토글을 바꾸면 기존 턴 전체를 `/api/agent/translate`(Haiku 5.5)로 즉시 번역
4. **결정론적 안전망**:
   - `amounts.ts`: 도구 결과와 유저 입력에 없는 금액(₩/¥)이 `answer`에 등장하면 해당 문장을 제거하고 안내 문구 추가
   - `plain-language.ts`: 모델이 실수로 `다운타임`, `SMAS`, `엠보싱`, `저작근` 등을 출력해도 쉬운 일상어로 자동 치환
   - `safety.ts`: 건강 관련 문구가 `condition_summary` 등에 남지 않도록 제거
5. **SQLite Durable Object 레이트 리밋 (`coordinator.ts`)**: `quota:YYYY-MM-DD` 인스턴스 단일 스레드에서 전역 일일(1,000)·유저 일일(200)·IP 일일(150)·IP 1분 버스트(12)를 원자적으로 검증하고, `thread:<userId>:<threadId>` 인스턴스에 24시간 스레드 상태 저장

---

## 4. 팀 레포(`apps/api` · `apps/web`)와의 주요 설계 차이 비교

| 항목 | 팀 레포 (`apps/api` + `apps/web`) | 개인 설계 (`docs/personal-ai-agent/`) |
| :--- | :--- | :--- |
| **백엔드 런타임** | Python FastAPI + LangGraph (`apps/api`) | Cloudflare Workers + Hono + SQLite Durable Object (`worker/`) |
| **조건 요약 배지** | 적용된 기본값("제한 없음·상관없음")까지 상세 나열 | 32자 이내 초간결 태그 |
| **답변 본문 길이** | 단독 분할 vs 묶음 차액 비교 + 타 지점 비교 + 귀국일 질문 포함 (5~7줄) | 카드 동반 시 1~2문장(~65자) 초간결 요약 (1·2위 카드 첫 화면 노출 우선) |
| **시술 비교표** | 회복기간·바늘·최저가 3행 (통증·효과 행 금지, `test_eval_scenarios.py` 검증) | 검증 9개 시술 팩트 기반 `핵심 효과 · 추천 피부 · 통증 · 회복·외출` 4행 표 |
| **카드 추천 사유** | 신규 개원 지점은 개원일 + "평점 집계 중" 문장 서술 (`#101`) | 26자 이내 짧은 1줄 태그 + 카드 상단 `NEW` 배지 |
| **실시간 KO↔JA 번역** | 미구현 (페이지 언어 전환 시 기존 답변 언어 유지) | `/api/agent/translate`(Haiku 5.5)로 기존 대화·카드 사유 실시간 번역 |
| **장기 기억 / 일정표** | `MemorySheet` 프로필 저장 + `plan_trip` 다일 일정표 + 단계별 `progress` 스트리밍 (`#107`) | 스레드 단기 메모리(`memory.ts`) + 여행객 단일 플로우 집중 |
| **예약 문의 메시지** | 정중한 비즈니스 격식체 (`order-sheet-expected.json` 픽스처 검증) | 자연스러운 일상 대화체 (`inquiry.ts`, `bilingual-message.ts`) |
| **가격 색상 CSS** | `agent.css`가 번들 뒤에 배치되어 `.agent-card strong`이 핑크색(`var(--color-accent)`)으로 덮어씀 | 단일 `agent.css`에서 가격을 다크 네이비(`var(--color-ink)`)로 일관 표시 |
