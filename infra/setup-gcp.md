# GCP 배포 가이드

GitHub 저장소 `Dongjin-1203/trip-plan-agent`에 push하면 Cloud Build가 자동으로 Cloud Run에 배포하도록 설정합니다.

| 항목 | 값 |
|---|---|
| GCP 프로젝트 | `trip-plan-agent` (번호 `23572623744`) |
| 리전 | `asia-northeast3` (서울) |
| 웹 | Cloud Run `travel-web` — 공개 |
| 백엔드 | Cloud Run `travel-api` — **비공개**(웹 서비스 계정만 호출 가능) |
| DB | Cloud SQL PostgreSQL 16 `travel-db` (`db-f1-micro`) |
| 비밀 값 | Secret Manager (`OPENAI_API_KEY`, `KAKAO_REST_API_KEY`, `DATABASE_URL`, 선택: `LANGFUSE_PUBLIC_KEY`, `LANGFUSE_SECRET_KEY`) |

```
브라우저 → travel-web(공개) ──ID 토큰──▶ travel-api(비공개) → Cloud SQL / OpenAI / 카카오 / Open-Meteo
```

## 비용 주의
- **Cloud SQL은 요청이 없어도 켜져 있는 동안 계속 과금**됩니다(가장 작은 사양이지만 0원이 아니에요). 쓰지 않을 때는 인스턴스를 중지(`gcloud sql instances patch travel-db --activation-policy=NEVER`)하거나 삭제하세요.
- Cloud Run은 요청이 없으면 0으로 줄지만, 요청이 많으면 OpenAI·카카오 사용량이 늘어납니다. 그래서 **요청 횟수 제한**(사용자별 분당 8회·일 150회, IP별 분당 30회·일 40회, 서비스 전체 하루 200회), **요청당 새 웹 검색 12건 제한**과 `--max-instances 3`을 걸어 두었습니다. 값은 `infra/cloudbuild.backend.yaml`의 substitutions에서 바꿉니다. 횟수를 막을 뿐 청구 금액의 상한을 보장하지는 않습니다.
- **예산 알림**은 월 3만 원, 실제 비용의 50%·90%에서 오너에게 보내도록 만들어 두었습니다(2026-12-17). 알림은 지출을 막지 않습니다. 만드는 방법은 [예산 알림 설정과 확인](#예산-알림-설정과-확인), 매달 할 일은 [월 1회 비용 점검](#월-1회-비용-점검), 급할 때는 [비용이 튈 때 끄는 순서](#비용이-튈-때-끄는-순서)를 보세요.

## 1단계. 결제 연결 (직접 해야 해요)
**새 프로젝트에 처음 설치할 때만** 합니다. 운영 중인 `trip-plan-agent`는 이미 연결되어 있습니다. 연결 전에는 Cloud Run·Cloud SQL·Cloud Build를 켤 수 없어요.

1. https://console.cloud.google.com/billing/linkedaccount?project=trip-plan-agent 접속
2. 결제 계정을 선택하거나 새로 만들어 프로젝트에 연결
3. 확인:
   ```bash
   gcloud billing projects describe trip-plan-agent --format="value(billingEnabled)"
   ```
   `True`가 나오면 됩니다.

## 2단계. 초기 설정 스크립트 실행
Git Bash(또는 Cloud Shell)에서 저장소 루트로 이동해 실행합니다.

```bash
bash infra/setup-gcp.sh
```
- API 활성화, 이미지 저장소, 서비스 계정 3개, Cloud SQL, 시크릿을 만듭니다. **여러 번 실행해도 안전**합니다.
- 중간에 **OpenAI·카카오·Langfuse 키를 물어봅니다.** 터미널에 직접 붙여넣으세요(화면에 표시되지 않고 어디에도 기록되지 않습니다). Langfuse는 없으면 Enter(아래 [Langfuse 추적 켜기](#langfuse-추적-켜기-선택)).
- Cloud SQL 생성에 5~10분 걸립니다.
- DB 비밀번호는 스크립트가 무작위로 만들어 Secret Manager에만 저장하고 화면에 출력하지 않습니다.

## 3단계. GitHub 연결 (콘솔에서 직접)
Cloud Build가 GitHub 저장소를 읽으려면 한 번 연결해야 합니다(브라우저 로그인이 필요해서 스크립트로 할 수 없어요).

1. https://console.cloud.google.com/cloud-build/repositories/2nd-gen?project=trip-plan-agent 접속
2. **호스트 만들기(연결)** → **GitHub** 선택 → 리전 `asia-northeast3`, 이름 `github-conn`
3. GitHub 로그인 창에서 **Google Cloud Build 앱 설치**를 허용하고 `Dongjin-1203/trip-plan-agent` 저장소를 선택
4. **저장소 연결**에서 `trip-plan-agent`를 연결 (등록 이름은 보통 `Dongjin-1203-trip-plan-agent`)

## 4단계. 트리거 만들기
```bash
bash infra/create-triggers.sh
```
- `backend/**`가 바뀌면 백엔드만, `frontend/**`가 바뀌면 웹만 자동 배포되는 트리거 2개가 만들어집니다.
- 연결/저장소 이름이 다르면 스크립트가 지금 연결된 이름을 보여줍니다. `CONNECTION=... REPO_RESOURCE=... bash infra/create-triggers.sh`로 바꿔 실행하세요.

## 5단계. 코드 올리기 → 자동 배포
`main` 브랜치에 push하면 트리거가 실행됩니다. 진행 상황:
https://console.cloud.google.com/cloud-build/builds;region=asia-northeast3?project=trip-plan-agent

첫 배포 순서: **백엔드를 먼저**(웹이 호출할 대상), 그다음 웹. 두 트리거는 서로 독립이라 처음엔 백엔드 → 웹 순서로 push하거나, 한 번에 push한 뒤 웹이 실패하면 **다시 실행**(재시도)하세요.

## 6단계. 배포 확인
```bash
# 웹 주소 (공개)
gcloud run services describe travel-web --region asia-northeast3 --format="value(status.url)"

# 백엔드는 비공개이므로 인증 없이 부르면 403이어야 합니다
# (참고: /healthz 는 Cloud Run이 가로채는 경로라 404가 나오니 /readyz 로 확인합니다)
curl -s -o /dev/null -w "%{http_code}\n" "$(gcloud run services describe travel-api --region asia-northeast3 --format='value(status.url)')/readyz"
```
- 웹 주소를 브라우저로 열어 **장소 → 날씨 → 초안 → 맛집 폼** 순서로 써 보세요.
- 시크릿 창(다른 쿠키)에서 열었을 때 **이전 대화가 보이지 않아야** 합니다.
- 한도를 넘기면(분당 8회) "요청이 너무 많아요" 안내가 나옵니다.

## Langfuse 추적 켜기 (선택)
질문 하나마다 실행 과정(모델 호출·도구 호출), 토큰과 비용, 코드 버전(커밋 SHA)과 모델 이름이 Langfuse(일본 리전)에 남습니다. 키나 주소(`LANGFUSE_BASE_URL`)가 없으면 추적 없이 정상 동작하고, 배포도 실패하지 않습니다.

**Langfuse에 저장되는 것과 아닌 것**
- 저장: 사용자 질문 원문, 장소명, 조건(지역·종류·날짜·인원), 상태 이름, 숫자(토큰·비용·시간·횟수, 답변 글자 수), 출처 URL, **장소 정보 웹 검색 모델의 응답 원문**(검색 조건으로 넘긴 주소는 빼고).
- 저장하지 않음: 챗봇 답변 원문(글자 수만), 프롬프트 전문, 대화 기록, 주소·연락처, 도구의 허용 밖 인자, 키, 헤더, 접속 IP, 사용자 ID(client id), 오류 원문(예외 종류 이름만), 첨부 데이터(미디어 업로드는 끔).
- 보내기 전에 문자열에서 가리는 것: 키·토큰 형식(sk-·pk-, Bearer·Basic, JWT, `key=값`, 영문 대·소문자와 숫자가 섞인 32자 이상 문자열), DB 접속 주소, 이메일, IPv4·IPv6(축약 포함), 국내 전화번호, 도로명·지번 주소의 번지.
- 한계: 형식으로 알아볼 수 없는 개인 정보(이름, 형식 없는 비밀번호, 번지가 없는 주소 등)를 사용자가 질문에 쓰거나 웹 검색 원문에 들어 있으면 그대로 남을 수 있습니다. 보존 기간과 화면 안내는 US-12에서 정합니다.

**오너가 직접 할 일**
1. https://jp.cloud.langfuse.com 에서 가입하고 조직과 프로젝트(예: `travel-chatbot`)를 만듭니다. 요금제는 Hobby(무료, 월 5만 유닛, trace·observation·score 각 1유닛).
2. 프로젝트 **Settings → API Keys → Create new API keys**에서 공개 키(`pk-lf-...`)와 비밀 키(`sk-lf-...`)를 받습니다. 비밀 키는 그 화면에서만 보입니다. 채팅이나 파일에 붙여넣지 않습니다.
3. `bash infra/setup-gcp.sh`를 다시 실행해 두 키를 입력합니다. 이미 있는 값과 자원은 건너뛰고, 두 시크릿에만 `travel-api-sa`의 읽기 권한(`roles/secretmanager.secretAccessor`)과 빌드 계정의 조회 권한(`roles/secretmanager.viewer`, 값은 못 읽음)을 **시크릿 단위로** 줍니다. 배포 단계는 조건 없는 시크릿 단위 바인딩만 인정하므로, 프로젝트 단위나 조건 붙은 바인딩만 있으면 추적이 꺼진 채 배포됩니다.
   - 예전 설정 스크립트는 빌드 계정에 프로젝트 전체의 `roles/secretmanager.viewer`를 줬습니다. 이제 필요 없으니 지웁니다:
     `gcloud projects remove-iam-policy-binding trip-plan-agent --member serviceAccount:<빌드 계정 이메일> --role roles/secretmanager.viewer --condition=None`
4. 백엔드를 다시 배포합니다(Cloud Build 트리거 `backend` 다시 실행, 또는 `backend/**` 변경을 main에 머지). 키는 배포할 때 연결됩니다.

**확인**
- 빌드 로그 deploy 단계에 `Langfuse: 추적을 켜고 배포합니다(https://jp.cloud.langfuse.com).`가 있어야 합니다. 없으면 바로 위 줄에 이유(값 없음, 권한 없음)가 있습니다. `추적을 켠 배포가 실패해 추적 없이 다시 배포합니다`가 보이면 추적을 켠 `gcloud run deploy`가 어떤 이유로든 실패한 것입니다(서비스는 추적 없이 배포됨). 이 줄만으로 원인을 알 수 없으니 바로 위 deploy 오류를 확인합니다. 런타임 서비스 계정의 시크릿 접근 권한 거부가 흔한 원인이지만, 이미지·설정·할당량 같은 다른 오류에서도 같은 줄이 나옵니다.
- 키 시크릿은 배포 때 확인한 **버전 번호로 고정**해 연결합니다. 키를 바꾸면(새 버전 추가) 다시 배포해야 반영됩니다.
- 서비스에 연결된 환경변수 **이름만** 봅니다(값은 출력하지 않음):
  ```bash
  gcloud run services describe travel-api --region asia-northeast3 --project trip-plan-agent \
    --format='value(spec.template.spec.containers[0].env[].name)'
  ```
  `LANGFUSE_PUBLIC_KEY`, `LANGFUSE_SECRET_KEY`, `LANGFUSE_BASE_URL`, `APP_VERSION`이 보이면 됩니다.
- 웹에서 질문 하나(예: "경주 관광지 알려줘")를 보낸 뒤 Langfuse **Tracing**에 `travel_chat_turn` trace가 생기는지, 그 아래 모델 호출(generation)과 도구(tool)가 있는지, Release가 배포한 커밋 SHA인지, 토큰과 비용이 있는지, **Sessions**에 대화별로 묶이는지 봅니다.
- 사용량은 Langfuse **Settings → Billing/Usage**에서 봅니다. 질문 하나가 쓰는 유닛은 일반 대화 3, 장소 조회 5~6, 여행 계획 작성 9~12, 도구·모델 호출 한도까지 가는 최악의 계획 작성 20입니다(측정 조건과 표는 `backend/tests/test_trace_units.py`, `pytest tests/test_trace_units.py -s`). 하루 200회 중 2박 계획 작성이 56%를 넘으면 월 5만 유닛(Hobby 무료 한도)을 넘으니 사용량 화면을 월 중간에 한 번 봅니다.

**끄기와 되돌리기**
- 바로 끄기(코드·키 그대로, 새 리비전만 만듦): `gcloud run services update travel-api --region asia-northeast3 --project trip-plan-agent --update-env-vars LANGFUSE_TRACING_ENABLED=false`. 다음 배포에서 원래대로 켜지므로, 계속 끄려면 `infra/cloudbuild.backend.yaml`의 `_LANGFUSE_TRACING`을 `off`로 바꿔 머지합니다.
- 시크릿 버전을 먼저 비활성화하지 않습니다. 실행 중인 리비전이 그 버전 번호를 참조하므로 새 인스턴스가 뜰 때 실패합니다. 추적을 끈 배포가 끝난 뒤에 정리합니다.
- 코드까지 되돌리려면 직전 리비전으로 트래픽을 돌리거나(`gcloud run services update-traffic travel-api --region asia-northeast3 --project trip-plan-agent --to-revisions <직전 리비전>=100`) 이 변경을 되돌리는 PR을 머지합니다.
- 예전 `LANGSMITH_API_KEY` 시크릿은 더는 배포에 연결하지 않습니다. 지울지는 오너가 정합니다.

## 문제가 생겼을 때
| 증상 | 확인 |
|---|---|
| 빌드가 `pytest`에서 실패 | 빌드 로그의 실패한 테스트 이름 확인 |
| 백엔드 배포 후 `502/503` | `gcloud run services logs read travel-api --region asia-northeast3 --limit 50` |
| DB 오류 | `DATABASE_URL` 시크릿 값 존재 여부, 서비스 계정의 `roles/cloudsql.client` |
| 웹이 "백엔드에 연결할 수 없음" | 백엔드 `roles/run.invoker`에 `travel-web-sa`가 있는지: `gcloud run services get-iam-policy travel-api --region asia-northeast3` |
| 키 오류 | Secret Manager에 해당 시크릿의 **버전**이 있는지 (값을 바꾸면 새 버전을 추가하고 재배포) |
| Langfuse에 trace가 없음 | 빌드 로그의 `Langfuse:` 줄(키·권한이 없으면 추적 없이 배포됨). [Langfuse 추적 켜기](#langfuse-추적-켜기-선택)의 확인 단계 |

## 예산 알림 설정과 확인
**월 30,000원**, 프로젝트 **`trip-plan-agent` 하나**, **실제 비용** 기준 50%와 90%에서 **오너**에게 이메일을 보냅니다. 오너 결정대로 2026-12-17에 만들었고 조회로 확인했습니다. 매달 확인은 "월 1회 비용 점검" 3번에서 합니다.

- 알림은 **지출을 막지 않습니다.** 막으려면 "비용이 튈 때 끄는 순서"를 따릅니다.
- **GCP 비용만** 셉니다. 할인과 크레딧을 뺀 금액 기준이라 크레딧이 비용을 덮는 동안에는 알림이 오지 않습니다. 집계가 늦으면 알림도 늦습니다.
- **실제 알림 수신은 미확인**입니다. 첫 알림이 오면 받은 사람, 날짜, 기준(50% 또는 90%)을 비공개 기록에 남깁니다.

**새로 만들거나 고칠 때**
1. 콘솔 → **결제 → 비용 관리 → 예산 및 알림**을 엽니다. 이미 있으면 그 예산을 열고, 없으면 **예산 만들기**를 누릅니다(유형을 물으면 알림만 보내는 Alerts only).
2. 범위는 **월별**, 프로젝트는 `trip-plan-agent`만 고릅니다. 결제 계정에 다른 프로젝트가 있으면 그 비용이 섞이기 때문입니다.
3. 금액은 **지정된 금액** 30,000원, 알림 기준은 50%와 90%, 트리거는 둘 다 **실제**로 둡니다. 기본으로 들어 있는 100% 줄은 지웁니다.
4. 수신은 **결제 관리자 및 사용자에게 이메일 알림**만 켭니다. 결제 계정의 관리자와 사용자 역할 **모두**에게 가는 설정이며, 지금은 오너 한 명뿐입니다.
5. 저장한 뒤 "월 1회 비용 점검" 3번으로 값이 맞는지 확인합니다.

**나중에 결제 관리자나 사용자가 늘면** Cloud Monitoring에 오너의 이메일 알림 채널을 만들고, 예산에서 **Monitoring 이메일 알림 연결**을 켜 그 채널만 고릅니다. 역할 기반 알림(결제 관리자 및 사용자, 프로젝트 소유자)은 모두 끕니다.

## 상태 조회
월 점검과 비상 중지에서 함께 쓰는 **조회 전용** 명령입니다. Git Bash에 그대로 붙여 넣습니다. API를 켜겠냐고(`y/N`) 물으면 `N`을 입력합니다.
```bash
# 1) Cloud Run: 켜짐 상태와 인스턴스 수
gcloud run services list --project trip-plan-agent --region asia-northeast3 \
  --format="table(metadata.name:label=NAME,metadata.annotations['run.googleapis.com/scalingMode']:label=MODE,metadata.annotations['run.googleapis.com/manualInstanceCount']:label=MANUAL,metadata.annotations['run.googleapis.com/minScale']:label=SVC_MIN,metadata.annotations['run.googleapis.com/maxScale']:label=SVC_MAX,spec.template.metadata.annotations['autoscaling.knative.dev/maxScale']:label=REV_MAX)"

# 2) 백엔드 환경변수: 비용 설정만 값까지, 전체는 이름만
gcloud run services describe travel-api --project trip-plan-agent --region asia-northeast3 \
  --format="yaml(spec.template.spec.containers[0].env.filter(\"name~'^(RATE_LIMIT_PER_MINUTE|RATE_LIMIT_PER_DAY|IP_RATE_LIMIT_PER_MINUTE|IP_RATE_LIMIT_PER_DAY|SERVICE_RATE_LIMIT_PER_DAY|WEB_SEARCH_LIMIT_PER_REQUEST|PLACE_INFO_ENABLED)$'\"))"
gcloud run services describe travel-api --project trip-plan-agent --region asia-northeast3 \
  --format="value(spec.template.spec.containers[0].env[].name)"

# 3) Cloud SQL: 상태, 켜짐 설정, 사양, 저장공간(GB)
gcloud sql instances describe travel-db --project trip-plan-agent \
  --format="value(state,settings.activationPolicy,settings.tier,settings.dataDiskSizeGb)"

# 4) 이미지 저장소 용량
gcloud artifacts repositories list --project trip-plan-agent --location asia-northeast3 \
  --format="table(name.basename(),sizeBytes.size())"
```

| 항목 | 평소(2026-12-17) | 꺼졌을 때 |
|---|---|---|
| Cloud Run `MODE`, `MANUAL` | 둘 다 빈칸(`MODE`는 `automatic`일 수도 있음) | `manual`, `0` |
| Cloud Run `SVC_MIN`, `SVC_MAX`(서비스 전체) | 빈칸, `20` | 둘 다 지워짐 |
| Cloud Run `REV_MAX`(리비전) | `3` | `3` 그대로라 판단에 쓰지 않음 |
| 환경변수 | `infra/cloudbuild.backend.yaml`의 값과 같음. `PLACE_INFO_ENABLED`는 없음 | `WEB_SEARCH_LIMIT_PER_REQUEST`가 `0`, `SERVICE_RATE_LIMIT_PER_DAY`가 `0` |
| Cloud SQL | `RUNNABLE ALWAYS db-f1-micro 10` | 두 번째 값이 `NEVER`. `RUNNABLE`은 꺼져도 그대로 |

## 월 1회 비용 점검
매월 5일쯤 지난달 비용을 봅니다(집계가 늦게 끝나기 때문입니다). **설정은 바꾸지 않습니다.** 이상이 있으면 기록하고 오너에게 알립니다. 결제 보고서와 OpenAI 사용량을 볼 수 있는 계정, 로그인된 `gcloud`가 필요합니다.

> **저장소가 공개입니다.** 실제 금액, 결제 계정 번호, 이메일, 청구서·화면 캡처는 저장소·PR·이슈에 올리지 않고 **비공개 기록**에만 남깁니다.

**1. GCP 비용.** 콘솔 → **결제 → 보고서**에서 프로젝트 `trip-plan-agent`, 기간 **지난달**로 거릅니다. 그룹화 기준을 **서비스**로 두고 적은 뒤, **SKU**로 바꿔 금액이 큰 항목을 봅니다.
- [ ] 고정 비용: Cloud SQL 인스턴스·저장공간, 이미지 저장소(Artifact Registry). 요청이 없어도 나갑니다.
- [ ] 사용량 비용: Cloud Run, Cloud Build, 네트워크. 접속과 배포가 많으면 늘어납니다.
- [ ] 지지난달보다 크게 는 항목이 있으면 SKU 이름을 적었다.

**2. OpenAI 비용.** https://platform.openai.com 에서 이 서비스의 프로젝트를 고릅니다.
- [ ] **Analytics → Spend**의 **Line items**에서 지난달 **모델 토큰 금액**과 **웹 검색 금액**을 나눠 적었다.
- [ ] **Analytics → Usage**에서 요청 수와 토큰 수를 적었다. 이것은 사용량이라 금액과 섞지 않는다.
- [ ] **Limits**에서 월 지출 한도와 **Enforce a hard limit**이 켜져 있는지 적었다. 꺼져 있으면 한도를 넘어도 요청이 계속된다.

웹 검색에는 호출 요금과, 검색해 온 내용을 읽는 토큰 요금이 함께 붙습니다. 두 요금이 화면의 어느 항목에 잡히는지는 확인하지 못했으니, 첫 점검 때 본 항목 이름을 적어 두고 매달 같은 기준으로 비교합니다.

**3. 예산 알림.** 출력에 이메일이 나오니 공개된 곳에 붙이지 않습니다.
```bash
BILLING_ACCOUNT=$(gcloud billing projects describe trip-plan-agent --format="value(billingAccountName.basename())" | tr -d '\r')
gcloud billing budgets list --billing-account="$BILLING_ACCOUNT" --project trip-plan-agent \
  --format="yaml(displayName,amount.specifiedAmount,budgetFilter.projects,budgetFilter.calendarPeriod,thresholdRules,notificationsRule)"
gcloud billing accounts get-iam-policy "$BILLING_ACCOUNT" --flatten="bindings[].members[]" \
  --format="table(bindings.role,bindings.members)"
```
- [ ] `KRW` `30000`, `MONTH`, `projects/23572623744`(`trip-plan-agent`) 하나, `CURRENT_SPEND` `0.5`와 `0.9`다.
- [ ] `notificationsRule`에 `disableDefaultIamRecipients: true`, `enableProjectLevelRecipients: true`, `monitoringNotificationChannels`가 **없다**(기본 수신만 켜진 상태).
- [ ] `roles/billing.admin`과 `roles/billing.user`에 오너만 있다.
- [ ] 지난달 비용이 기준을 넘었다면 알림을 실제로 받았다.

Monitoring 채널로 바꾼 뒤에는 둘째·셋째 항목 대신 `disableDefaultIamRecipients`가 `true`이고, `enableProjectLevelRecipients`가 없고, 채널이 오너 것 하나인지 봅니다.

**4. 리소스 상태.** "상태 조회"를 실행합니다.
- [ ] 표의 "평소" 값과 같다. 비용 때문에 잠시 바꾼 값이나 모르는 환경변수가 없다.
- [ ] Cloud SQL 저장공간과 이미지 용량을 적었다. 저장공간은 늘면 다시 줄지 않고, 이미지는 배포할 때마다 쌓인다. 계속 늘면 오너와 정리 여부를 정한다.

**5. 기록.** 아래를 비공개 기록에 복사해 채웁니다. 확인하지 못한 칸은 "미확인"이라고 적습니다.
```
점검일 / 점검한 사람 / 대상 월:
[GCP 고정]      Cloud SQL 인스턴스:      저장공간:      이미지 저장소:
[GCP 사용량]    Cloud Run:      Cloud Build:      네트워크:      그 밖:
[OpenAI 금액]   모델 토큰:      웹 검색:      월 한도:      hard limit: 켜짐/꺼짐
[OpenAI 사용량] 요청 수:      토큰 수:      웹 검색 호출 수:
[합계]          GCP:      OpenAI:      지지난달 대비:
[예산 알림]     설정 그대로: 예/아니오      수신: 받음(날짜)/대상 아님/미확인
[리소스]        평소 값과 같음: 예/아니오      SQL 저장공간:      이미지 용량:
이상한 점과 할 일:
```

## 비용이 튈 때 끄는 순서
운영 설정을 바꾸는 일이라 **오너가 실행하거나 오너 승인을 받습니다.** 삭제는 데이터를 잃으므로 여기 넣지 않고 맨 아래 "정리(삭제)"에서 따로 다룹니다.

**준비**
1. "상태 조회"를 실행해 결과와 시각을 적어 둡니다. 되돌릴 때 이 값을 씁니다.
2. main 머지와 수동 배포를 멈춥니다. 배포가 돌면 바꾼 값이 풀립니다.
3. 이미 대기·실행 중인 빌드가 없는지 봅니다. 머지를 멈춰도 이 빌드는 계속 돌아 배포까지 합니다.
   ```bash
   gcloud builds list --ongoing --project trip-plan-agent --region=asia-northeast3
   gcloud builds list --ongoing --project trip-plan-agent --region=global
   ```
   있으면 끝나기를 기다리거나 오너가 `gcloud builds cancel`로 취소합니다. 이때 그 빌드가 나온 조회와 같은 `--region`을 씁니다. 기다릴 수 없으면 먼저 막고, 빌드가 끝난 뒤 값을 다시 확인합니다.

**원인을 보고 시작할 단계를 고릅니다.** 뒤로 갈수록 사용자에게 영향이 크니 필요한 만큼만 합니다.

| 늘어난 것 | 시작할 단계 |
|---|---|
| OpenAI 웹 검색 | 1 |
| OpenAI 모델 토큰 | 2 |
| OpenAI만 늘고 `travel-api` 요청 수(콘솔 → Cloud Run → 측정항목)는 그대로 | 3. 키 유출일 수 있음 |
| Cloud Run, 네트워크 | 4, 그다음 5 |
| Cloud Build | 준비 2·3번으로 충분 |
| Cloud SQL | 저장공간이 커졌는지 보고 6을 검토 |

단계를 실행할 때마다 **"상태 조회"로 값이 실제로 바뀌었는지 확인**합니다.

**1단계. 웹 검색 끄기**
```bash
gcloud run services update travel-api --project trip-plan-agent --region asia-northeast3 --update-env-vars WEB_SEARCH_LIMIT_PER_REQUEST=0
```
- 멈추는 것: 관광지 운영시간과 식당 메뉴를 찾는 새 OpenAI 웹 검색. 저장해 둔 결과는 계속 씁니다. 대화용 모델 토큰 비용은 계속 나갑니다.
- 사용자에게: 대화와 계획은 그대로 되고, 저장된 결과가 없는 장소는 운영시간과 메뉴를 확인받지 못합니다.
- 되돌리기: 적어 둔 값(배포 기본값 `12`)으로 다시 넣습니다.
- 완전히 끄지 않고 줄이려면 `0` 대신 작은 값을 넣습니다. 요청 하나가 새로 하는 검색 수의 상한입니다.

**2단계. 새 질문 모두 막기**
```bash
gcloud run services update travel-api --project trip-plan-agent --region asia-northeast3 --update-env-vars SERVICE_RATE_LIMIT_PER_DAY=0
```
- 멈추는 것: 새 질문, 다시 시도, 다시 생성, 맛집 폼과 여기서 나가는 OpenAI·카카오 호출. 이미 답변 중인 요청은 끝까지 갈 수 있습니다.
- 사용자에게: 지난 대화는 보입니다. 질문하면 "오늘 서비스 전체의 이용 횟수가 모두 사용됐어요. 한국 시간 자정 이후에 다시 이용해 주세요."가 나오는데, 자정이 지나도 되돌릴 때까지 막힙니다.
- 되돌리기: 적어 둔 값(배포 기본값 `200`)으로 다시 넣습니다.
- 일부만 받으려면 `0` 대신 작은 값을 넣습니다. 모든 사용자를 합친 하루 상한이고 한국 시간 자정에 초기화됩니다. 오늘 이미 그만큼 썼다면 자정까지 모두 막힙니다.

**3단계. OpenAI에서 막기.** OpenAI 콘솔 → 이 서비스의 프로젝트 → **Limits**에서 지금 값을 적어 둔 뒤, 월 지출 한도를 낮추고 **Enforce a hard limit**을 켭니다.
- 멈추는 것: 한도를 넘은 뒤 그 **프로젝트의 모든 API 요청**(같은 프로젝트를 쓰는 다른 서비스 포함). 적용이 조금 늦어 한도를 약간 넘을 수 있습니다.
- 사용자에게: 질문하면 "요청이 많거나 사용 한도를 초과했습니다. 잠시 후 다시 시도해 주세요."가 나옵니다.
- 되돌리기: 적어 둔 한도와 hard limit 설정으로 돌립니다.
- 키 유출이 의심되면 오너가 키도 바꿉니다. 새 키를 Secret Manager `OPENAI_API_KEY`의 새 버전으로 넣고 백엔드를 재배포해 확인한 뒤 옛 키를 폐기합니다. 재배포하면 1·2단계 값이 풀리니 다시 확인합니다.

**4단계. 백엔드 끄기**
```bash
gcloud run services update travel-api --project trip-plan-agent --region asia-northeast3 --scaling=0
```
- 멈추는 것: 백엔드로 오는 새 요청. 처리 중이던 요청과 트래픽 태그 주소로 오는 요청은 계속됩니다(2026-12-17 조회에서는 태그 없음). Cloud SQL과 이미지 저장 비용도 계속 나갑니다.
- 사용자에게: 화면은 열리지만 지난 대화를 불러오지 못하고, 질문하면 "요청에 실패했어요"가 나옵니다.
- 되돌리기: 적어 둔 `MODE`가 빈칸이나 `automatic`이면(지금 운영) 아래 명령을 씁니다. `--scaling=0`이 서비스 전체 최소·최대값을 지우므로 **함께 복원**합니다. `--max`에는 적어 둔 `SVC_MAX`를, `SVC_MIN`도 값이 있었으면 `--min`에 넣고, 빈칸이었던 것은 뺍니다.
  ```bash
  gcloud run services update travel-api --project trip-plan-agent --region asia-northeast3 --scaling=auto --max=20
  ```
  적어 둔 `MODE`가 `manual`이었으면 `--scaling=auto --max=20` 대신 `--scaling=<적어 둔 MANUAL 값>`만 씁니다.

  "상태 조회"에서 `MODE`·`MANUAL`·`SVC_MIN`·`SVC_MAX`가 **적어 둔 값과 같은지** 본 뒤(`MODE`는 빈칸이었어도 `automatic`으로 나올 수 있고 뜻은 같습니다), DB까지 연결되는지 확인합니다. `{"status":"ok"}`가 나와야 합니다(백엔드를 호출할 권한이 있는 계정 필요).
  ```bash
  URL=$(gcloud run services describe travel-api --project trip-plan-agent --region asia-northeast3 --format="value(status.url)" | tr -d '\r')
  curl -s -H "Authorization: Bearer $(gcloud auth print-identity-token | tr -d '\r')" "$URL/readyz"
  ```

**5단계. 웹 끄기.** 4단계 명령에서 `travel-api`를 `travel-web`으로 바꿔 실행합니다.
- 멈추는 것: 공개 웹으로 오는 새 요청과 그 네트워크 비용. 남는 것은 4단계와 같습니다.
- 사용자에게: 주소를 열면 서비스를 쓸 수 없다는 영어 오류가 나옵니다.
- 되돌리기: `travel-web`의 적어 둔 값으로 4단계처럼 되돌립니다. 상태 조회 값이 적어 둔 값과 같은지, 웹 주소가 열리는지 봅니다.

**6단계. Cloud SQL 중지.** 오래 쓰지 않을 때만, 4단계 다음에 합니다. 갑자기 튄 사용량 비용은 이것으로 줄지 않습니다.
```bash
gcloud sql instances patch travel-db --project trip-plan-agent --activation-policy=never
```
- 멈추는 것: DB 인스턴스 비용. **저장공간과 IP 주소 비용은 남습니다.** 데이터는 지워지지 않습니다.
- 사용자에게: 4단계와 같습니다.
- 되돌리기: 같은 명령을 `--activation-policy=always`로 실행하고 작업 결과를 봅니다.
  ```bash
  gcloud sql operations list --instance travel-db --project trip-plan-agent --limit 5 \
    --format="table(name:label=ID,operationType,startTime,status,error.errors[0].code:label=ERROR)"
  ```
  시작 시각(UTC)으로 **방금 실행한 작업의 ID**를 찾아, 그 줄이 `DONE`이고 `ERROR`가 `-`(오류 없음)인지 봅니다. `DONE`은 끝났다는 뜻일 뿐 성공이라는 뜻이 아닙니다. 상태 조회에서 `ALWAYS`를 확인한 뒤 4단계 되돌리기로 백엔드를 켜고 `/readyz`까지 봅니다.

**여러 단계를 껐다면 6 → 1 순서로 되돌립니다.** 끝나면 웹에서 질문을 한 번 보내 확인합니다(OpenAI 비용이 조금 듭니다).

**다음 배포가 되돌리는 것.** 배포는 `infra/cloudbuild.*.yaml`의 값으로 덮어씁니다. 오래 유지할 값이면 yaml을 고치는 PR로 남깁니다.
- `WEB_SEARCH_LIMIT_PER_REQUEST=0`: 백엔드 배포 때 `12`가 되어 **웹 검색이 다시 켜집니다.**
- `SERVICE_RATE_LIMIT_PER_DAY=0`: 백엔드 배포 때 `200`이 되어 **질문이 다시 열립니다.**
- `--scaling=0`: yaml에 없는 설정입니다. 배포 뒤에도 유지되는지는 **확인하지 못했으니** 상태 조회로 다시 봅니다.
- Cloud SQL 중지: 배포가 바꾸지 않습니다.

참고한 공식 문서: [예산 알림](https://docs.cloud.google.com/billing/docs/how-to/budgets), [알림 수신자](https://docs.cloud.google.com/billing/docs/how-to/budgets-notification-recipients), [결제 보고서](https://docs.cloud.google.com/billing/docs/how-to/reports), [Cloud Run 중지](https://docs.cloud.google.com/run/docs/managing/services), [Cloud Run 수동 스케일링](https://docs.cloud.google.com/run/docs/configuring/services/manual-scaling), [Cloud SQL 시작·중지](https://docs.cloud.google.com/sql/docs/postgres/start-stop-restart-instance), [OpenAI 사용량 화면](https://help.openai.com/en/articles/10478918), [OpenAI 한도](https://help.openai.com/en/articles/9186755), [OpenAI 요금](https://developers.openai.com/api/docs/pricing)

## 정리(삭제)
쓰지 않으면 비용이 나가는 것부터 지웁니다.
```bash
gcloud sql instances delete travel-db
gcloud run services delete travel-web --region asia-northeast3
gcloud run services delete travel-api --region asia-northeast3
```
