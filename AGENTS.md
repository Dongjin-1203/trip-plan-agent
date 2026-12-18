# AGENTS.md

이 저장소에서 작업하는 모든 사람과 코딩 에이전트가 따르는 안내다. 특정 도구에 묶인 규칙은 여기에 쓰지 않는다.

한국어로 답한다. 여행 챗봇 v2: FastAPI 백엔드 + Next.js 15 웹, GCP Cloud Run에 배포되어 있다.

## 일하는 방식

1주 스프린트로 진행한다. 할 일과 순서는 `docs/BACKLOG.md`, 제품 요구사항은 `docs/PRD.md`, AI와 코드의 책임 구분은 `docs/AI_ROLE_SPEC.md`가 기준이다.

- **세로 단위**: 스토리는 사용자가 확인할 수 있는 결과 하나다. 필요한 백엔드·화면·프롬프트·테스트·문서를 한 스토리에서 함께 끝낸다. 계층별로 나눠 반쪽만 머지하지 않는다.
- **스토리 하나에 PR 하나**: PR 본문에 스토리 번호와 완료 기준별 확인 결과를 적는다. 커지면 스토리를 먼저 나눈다. 관련 없는 변경은 섞지 않는다.
- **시작 전**: 완료 기준이 없거나 "결정 대기"인 스토리는 구현하지 않는다. 필요한 결정만 해당 스토리에 적고, 새 명세서는 만들지 않는다.
- **검수와 머지**: 작성자와 다른 사람 또는 별도 세션이 검수하고, 머지는 오너가 결정한다. main 머지는 곧 배포가 될 수 있다(아래 "배포").
- **완료**: 머지하고 완료 기준의 증거를 남긴 뒤에 완료로 바꾼다. 못 한 확인은 못 했다고 적는다. 증거는 스토리 성격에 맞춘다.
  - 배포되는 서비스가 바뀌면: 배포된 서비스에서 동작 확인
  - 개발 절차만 바뀌면: PR 검사 실행 결과
  - 운영 설정이나 점검이면: 설정 확인과 실행 기록(비밀 값, 결제 정보 제외)
- **스프린트 끝**: 배포된 서비스에서 스프린트 목표를 처음부터 끝까지 실행해 보고, 잘된 점·막힌 점·다음에 바꿀 한 가지를 `docs/BACKLOG.md`의 회고에 남긴다. 못 끝낸 스토리는 우선순위를 다시 정한다.

## 명령어

환경은 Windows다. bash 스크립트(`infra/*.sh`)는 Git Bash(`C:\Program Files\Git\bin\bash.exe`)로 실행한다. PowerShell의 `bash`는 깨진 WSL로 연결된다.

백엔드 (`backend/`에서):
```bash
python -m venv .venv
.venv/Scripts/pip install -r requirements-dev.txt
cp .env.example .env                                  # DATABASE_URL을 비우면 local.db(SQLite)
.venv/Scripts/uvicorn api.main:app --reload --port 8000
.venv/Scripts/python -m pytest                        # 전체 (pytest.ini: testpaths=tests, -q)
.venv/Scripts/python -m pytest tests/test_api.py::test_rate_limit_per_ip   # 단일 테스트
```

프론트엔드 (`frontend/`에서, Node 20+):
```bash
cp .env.example .env.local     # BACKEND_URL=http://localhost:8000
npm install
npm run dev                    # http://localhost:3000
npm run mock                   # 백엔드 대신 docs/API.md를 따르는 목 서버 (mock/server.mjs)
npm run build                  # 타입 검사 포함. 별도 lint 스크립트는 없다
npm test                       # 화면 로직 단위 테스트(node --test, lib/*.test.ts)
```
목 서버 키워드: `날씨`(초안 제안), `네, 작성해`(초안), `오류`(실패 → 다시 시도), `429`(요청 제한).

## 아키텍처

요청 흐름: 브라우저 → Next.js `middleware.ts` → BFF `app/api/[...path]/route.ts` → FastAPI(`backend/api/main.py`) → `chatbot.ask_events`.

- **익명 사용자 ID**: `middleware.ts`가 httpOnly 쿠키 `cid`를 발급하고, 요청에 실려 온 `x-client-id`를 항상 쿠키 값으로 덮어쓴다. BFF는 이 값만 `X-Client-Id`로 백엔드에 넘긴다. 백엔드는 모든 세션·메시지를 client id로 격리하고, 남의 세션과 없는 세션을 똑같이 404로 처리한다.
- **BFF**: 허용 경로 정규식(`ALLOWED`)에 맞는 `/api/*`만 프록시한다. 백엔드가 localhost가 아니면 메타데이터 서버에서 ID 토큰을 받아(`lib/idtoken.ts`) `Authorization: Bearer`를 붙인다. SSE 본문은 그대로 스트리밍한다. 새 엔드포인트를 추가하면 `ALLOWED`도 고쳐야 한다.
- **채팅 SSE**: `POST /api/chat`은 이벤트 `session` → `status`/`token`* → `final` 또는 `error` 순으로 보낸다. 성공·실패 모두 DB에 저장하고, 실패한 턴은 `error: true`로 남겨 `retry: true` 요청 때 `store.drop_trailing_error`로 지운 뒤 다시 실행한다. 실패한 턴은 모델 history에서 제외한다.
- **에이전트(`backend/chatbot.py`)**: LangChain `ChatOpenAI` + 도구(`search_places`=카카오 로컬, `get_weather`). 이벤트를 yield하는 제너레이터다. 대화 상태는 마지막 assistant 메시지의 `facts`(조회한 장소·날씨)와 `offer`(`"draft"`/`"food"`/False)로 다음 턴에 이어진다.
  - `offer == "draft"`일 때만 `draft_travel_plan` 도구를 모델에 노출하고, 실제 초안은 코드(`plan.draft_from_facts`)가 만든다.
  - 맛집 추천은 모델 도구가 아니다. 화면 폼의 `food_request`를 받아 `meals.plan_food`가 끼니를 계산하고 반경 검색한다.
  - 숙소 조회는 `stays.py`의 서브에이전트다. 모델 없이 코드로 검증 → 마이리얼트립 MCP(`searchStays`, `requests`로 JSON-RPC 직접 호출, 인증 없음) → 정규화를 하고, 메인 에이전트에는 `find_stays` 도구 하나로 노출된다. 결과는 trace 단계의 `stays`에 담겨 화면의 `StayCards`가 그린다. 예약 링크는 gid로 만들며(검색 결과에는 링크가 없다) 예약·결제는 하지 않는다.
  - 장소 정보(`place_info.py`): 관광지 운영시간·휴무와 식당 메뉴를 OpenAI `web_search`로 조회하는 코드 서브에이전트. 모델이 채우지 않고 **출처 URL이 있는 값만** 받으며, 시간은 `HH:MM-HH:MM`/`closed`/`24h`만 허용하고 날짜별 운영 여부는 요일별 값으로 코드가 계산한다. 공휴일·임시 휴업은 반영하지 못한다. 장소마다 검색 비용이 들어 DB(`place_info_cache`, 7일; 못 찾은 결과는 1일)에 캐시한다. `PLACE_INFO_ENABLED=false`로 끄고 `WEB_SEARCH_MODEL`로 모델을 바꾼다. 실호출 점검은 `backend/scripts/smoke_place_info.py`.
  - 여행 계획 수립(`trip_plan.py`): 모델이 `save_trip_info` 도구로 조건을 넘기면 코드가 `facts["trip"]`에 누적하고 빠진 필수 항목(목적지·출발일·박수·성인 수, 1박 이상이면 숙소 필요 여부)을 판단한다. 당일치기는 숙소 필요 여부를 묻지 않는다. 단계는 `intake → confirm → compose → done`이며 조건이 바뀌면 intake로 돌아간다. 필수 항목이 모이면 `ask_events`가 모델 없이 요약과 동의 질문을 고정 문구로 내보내고(`offer: "plan"`), 동의 후 `confirm_trip_plan`을 부르면 compose 단계에서 장소·날씨와 숙소(1박 이상이고 필요하다고 했을 때만)를 조회해 텍스트 계획을 쓴다. compose 중에는 도구/모델 호출 한도가 9/11로 넓어지고(`config.PLAN_*`) 초안 카드 제안은 하지 않는다. 기존 초안 카드·맛집 흐름은 별개로 유지된다.
  - 다시 생성: `POST /api/chat`의 `regenerate:true`는 마지막 정상 질문·답변 쌍을 지우고 **저장된 질문**으로 다시 처리한다(`store.drop_last_turn`). `retry`는 실패한 쌍 전용이다.
  - `run_trace.build_trace`가 화면의 실행 기록(TracePanel)용 trace를 만든다. `ChatbotError` 메시지만 사용자에게 그대로 보이고, 그 외 예외는 고정 문구로 바꾼다.
- **도메인 모듈**(chatbot, tools, weather, plan, meals, run_trace, config)은 Streamlit 버전에서 가져온 것으로, `api/`가 HTTP·DB 계층이다(`db` 모델, `store` CRUD, `ratelimit`은 DB 카운터 기반, `serialize.public_message`가 내부 필드를 걸러 응답을 만든다).
- **테스트**: `tests/conftest.py`가 임시 SQLite와 트레이싱 끄기를 설정하고, `fake_ask` 픽스처가 `main.ask_events`를 `FakeAsk`로 바꾼다. 모델·카카오 호출 없이 API 계층만 검사한다.
- **API 계약**: `docs/API.md`. 계약(엔드포인트, SSE 이벤트, 오류 형식)을 바꾸면 이 문서와 `frontend/mock/server.mjs`, `frontend/lib/types.ts`도 같이 고친다.

## 배포 (GCP)

- 프로젝트 `trip-plan-agent`, 리전 `asia-northeast3`. 이름이 같은 미사용 프로젝트 `trip-plan-agent-512405`와 혼동한 적이 있으니 gcloud 명령에는 항상 `--project trip-plan-agent`를 붙인다.
- main에 push하면 Cloud Build 트리거가 자동 배포한다: `backend/**` → `infra/cloudbuild.backend.yaml`(pytest → 빌드 → `travel-api`), `frontend/**` → `infra/cloudbuild.frontend.yaml`(`travel-web`). 요청 제한·max-instances 값은 yaml의 substitutions에 있다.
- `travel-api`는 비공개(웹 서비스 계정 `travel-web-sa`만 `run.invoker`), `travel-web`은 공개. DB는 Cloud SQL PostgreSQL(`travel-db`), 유닉스 소켓 연결. 시크릿은 Secret Manager에 있으며 값을 채팅이나 파일에 쓰지 않는다.
- 초기 설정은 `infra/setup-gcp.sh`(멱등)와 `infra/setup-gcp.md` 참고.

## 함정

- Cloud Run이 `/healthz`를 가로채 404를 준다. 배포 확인·헬스체크는 `/readyz`(DB 확인 포함)를 쓴다.
- 접속자 IP는 X-Forwarded-For의 **마지막** 항목을 쓴다(앞 항목은 위조 가능). 백엔드는 `TRUST_CLIENT_IP_HEADER=true`일 때만 `X-Client-Ip`를 믿는다.
- SQLAlchemy는 `>=2.0,<2.1`로 고정한다. 2.1의 네이티브 확장이 이 PC의 Windows 앱 제어 정책에 막힌다. 보안 설정은 바꾸지 않는다.
- 테이블은 시작 시 `init_db()`로 자동 생성된다. 마이그레이션 도구가 없으므로 스키마 변경 시 주의한다.
- 모든 파일은 LF(`.gitattributes`로 강제). Git Bash에서 `git show origin/main:path`는 `MSYS_NO_PATHCONV=1`이 필요하고, gcloud 출력 줄 끝의 `\r`은 `tr -d '\r'`로 지운다.
- Cloud SQL은 요청이 없어도 과금된다. push, 리소스 삭제, 결제 관련 작업은 먼저 사용자에게 확인받는다.
