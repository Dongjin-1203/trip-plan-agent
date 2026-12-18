# 여행 챗봇 백엔드

FastAPI로 챗봇 로직을 감싼 API 서버입니다. 대화는 DB(로컬 SQLite, 운영 Cloud SQL PostgreSQL)에 사용자별로 저장됩니다.
API 계약은 [`../docs/API.md`](../docs/API.md)를 따릅니다.

## 구조
```
chatbot.py tools.py weather.py plan.py meals.py run_trace.py config.py   챗봇 도메인 로직 (Streamlit 버전에서 가져옴)
api/        settings.py db.py store.py ratelimit.py schemas.py serialize.py main.py   HTTP API·저장소
tests/      pytest (모델·카카오 호출 없이 동작)
```

## 로컬 실행
```bash
python -m venv .venv
.venv/Scripts/pip install -r requirements-dev.txt      # macOS/Linux: .venv/bin/pip
cp .env.example .env                                   # 키를 채운다
.venv/Scripts/uvicorn api.main:app --reload --port 8000
```
- `DATABASE_URL`을 비워 두면 `local.db`(SQLite)를 씁니다.
- 확인: `curl http://localhost:8000/healthz`
- 대화 호출 예(스트리밍): 
  ```bash
  curl -N -X POST http://localhost:8000/api/chat \
    -H "Content-Type: application/json" -H "X-Client-Id: 11111111-2222-3333-4444-555555555555" \
    -d '{"message":"경주 실내 관광지 추천해줘"}'
  ```

## 테스트
```bash
.venv/Scripts/python -m pytest
```
사용자 격리, SSE 순서, 실패·재시도, 제안 닫기, 요청 제한, 입력 검증을 확인합니다.

## 환경변수
| 이름 | 설명 |
|---|---|
| `OPENAI_API_KEY`, `OPENAI_MODEL`, `KAKAO_REST_API_KEY` | 외부 서비스 키 |
| `LANGFUSE_PUBLIC_KEY`, `LANGFUSE_SECRET_KEY`, `LANGFUSE_BASE_URL` | Langfuse 추적(선택). 두 키가 모두 있을 때만 켜지고 `LANGFUSE_TRACING_ENABLED=false`로 끔. 주소 기본값은 SDK 기본(EU)이라 운영은 `https://jp.cloud.langfuse.com`을 넣음. `APP_VERSION`(배포 시 커밋 SHA)이 trace의 release로 남음. 구조와 가리는 값은 `tracing.py` 참고 |
| `DATABASE_URL` | 운영: `postgresql+psycopg://사용자:비밀번호@/DB?host=/cloudsql/프로젝트:리전:인스턴스` |
| `RATE_LIMIT_PER_MINUTE`, `RATE_LIMIT_PER_DAY`, `IP_RATE_LIMIT_PER_MINUTE` | 요청 제한 |
| `IP_RATE_LIMIT_PER_DAY` | 접속 IP별 하루 요청 상한. 기본 40, 한국 시간 자정 초기화. IPv6는 /64 단위, 원본 IP를 확인할 수 없는 요청은 미확인 묶음 하나로 합쳐 셈. `0`이면 모두 막음 |
| `SERVICE_RATE_LIMIT_PER_DAY` | 서비스 전체(모든 사용자 합산) 하루 요청 상한. 기본 200, 한국 시간 자정 초기화. `0`이면 모두 막음 |
| `WEB_SEARCH_LIMIT_PER_REQUEST` | 요청 하나가 새로 실행하는 웹 검색 도구 호출(장소 정보) 상한. 기본 12, 장소마다 최대 1회, 캐시로 답한 것은 제외. `0`이면 캐시만 사용 |
| `PLACE_INFO_ENABLED`, `WEB_SEARCH_MODEL` | 장소 정보(웹검색) 기능. 기본 켜짐, `false`로 끔. 모델은 기본으로 `OPENAI_MODEL`을 쓰고 웹검색 도구를 지원하는 모델이어야 함 |
| `TRUST_CLIENT_IP_HEADER` | 웹 서버(BFF)가 보낸 `X-Client-Ip`를 믿을지. 백엔드가 비공개일 때만 `true` |

세 상한은 값이 비었거나 0 이상의 정수가 아니면 기본값을 씁니다. DB 오류로 요청 수를 셀 수 없으면 요청을 막고 503을 돌려줍니다.

## 장소 정보를 쓰지 못한 이유
장소 정보가 "확인 못 함"이나 조회 실패로 끝나면 `travel_api` 로그에 `place info dropped: <이유>`를 장소마다 한 줄 남깁니다. 이유의 이름만 남기고 장소, 질문, 응답, URL, 예외 내용은 남기지 않습니다. 여러 조건에 걸리면 먼저 확인한 것 하나만 남습니다.

| 이유 | 뜻 |
|---|---|
| `no_json` | 응답 맨 앞에서 `found`가 있는 JSON 객체를 읽지 못함. 맨 앞이 ` ``` `/` ```json ` 코드 블록이면 닫는 ` ``` ` 줄까지를, `{`이면 그 자리의 객체 하나를 읽고 다른 자리는 찾지 않는다. 빈 글, JSON 앞에 글이나 링크를 쓴 응답, 잘린 코드 블록이나 객체, 객체가 아닌 값(배열 등), 어느 깊이에서든 키가 중복된 JSON이 여기에 들어감 |
| `found_not_true` | 모델이 정보를 확인하지 못했다고 답함 |
| `no_citation` | 응답에 출처 인용(`url_citation`)이 없음 |
| `no_https_citation` | 인용은 있으나 https 주소가 없음 |
| `no_usable_value` | 형식에 맞는 시간, 메뉴, 휴무 안내가 하나도 없음 |
| `no_completed_search` | 완료된 검색 동작이 없음 |
| `search_limit` | 요청당 웹 검색 상한에 닿아 검색하지 않음 |
| `cached_miss` | 전에 못 찾은 결과가 캐시에 있어 다시 찾지 않음(최대 1일) |
| `lookup_error` | 키, 네트워크, 모델, 응답 처리 오류 |

## 참고
- Windows에서 새로 설치한 네이티브 확장(`.pyd`)이 "애플리케이션 제어 정책"에 막히는 환경이 있어, SQLAlchemy는 확장이 선택 사항인 `2.0.x`로 고정했습니다(`requirements.txt`). 컨테이너(Linux)에서는 영향이 없습니다.
- 테이블은 시작할 때 자동 생성됩니다. 스키마를 바꿔야 할 때가 오면 Alembic 마이그레이션을 도입하세요.
