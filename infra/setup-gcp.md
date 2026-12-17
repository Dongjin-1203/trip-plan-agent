# GCP 배포 가이드

GitHub 저장소 `Dongjin-1203/trip-plan-agent`에 push하면 Cloud Build가 자동으로 Cloud Run에 배포하도록 설정합니다.

| 항목 | 값 |
|---|---|
| GCP 프로젝트 | `trip-plan-agent` (번호 `23572623744`) |
| 리전 | `asia-northeast3` (서울) |
| 웹 | Cloud Run `travel-web` — 공개 |
| 백엔드 | Cloud Run `travel-api` — **비공개**(웹 서비스 계정만 호출 가능) |
| DB | Cloud SQL PostgreSQL 16 `travel-db` (`db-f1-micro`) |
| 비밀 값 | Secret Manager (`OPENAI_API_KEY`, `KAKAO_REST_API_KEY`, `LANGSMITH_API_KEY`, `DATABASE_URL`) |

```
브라우저 → travel-web(공개) ──ID 토큰──▶ travel-api(비공개) → Cloud SQL / OpenAI / 카카오 / Open-Meteo
```

## 비용 주의
- **Cloud SQL은 요청이 없어도 켜져 있는 동안 계속 과금**됩니다(가장 작은 사양이지만 0원이 아니에요). 쓰지 않을 때는 인스턴스를 중지(`gcloud sql instances patch travel-db --activation-policy=NEVER`)하거나 삭제하세요.
- Cloud Run은 요청이 없으면 0으로 줄지만, 요청이 많으면 OpenAI·카카오 사용량이 늘어납니다. 그래서 **요청 횟수 제한**(사용자별 분당 8회·일 150회, IP별 분당 30회)과 `--max-instances 3`을 걸어 두었습니다.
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
- 중간에 **OpenAI·카카오·LangSmith 키를 물어봅니다.** 터미널에 직접 붙여넣으세요(화면에 표시되지 않고 어디에도 기록되지 않습니다). LangSmith는 없으면 Enter.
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

## 문제가 생겼을 때
| 증상 | 확인 |
|---|---|
| 빌드가 `pytest`에서 실패 | 빌드 로그의 실패한 테스트 이름 확인 |
| 백엔드 배포 후 `502/503` | `gcloud run services logs read travel-api --region asia-northeast3 --limit 50` |
| DB 오류 | `DATABASE_URL` 시크릿 값 존재 여부, 서비스 계정의 `roles/cloudsql.client` |
| 웹이 "백엔드에 연결할 수 없음" | 백엔드 `roles/run.invoker`에 `travel-web-sa`가 있는지: `gcloud run services get-iam-policy travel-api --region asia-northeast3` |
| 키 오류 | Secret Manager에 해당 시크릿의 **버전**이 있는지 (값을 바꾸면 새 버전을 추가하고 재배포) |
| LangSmith에 트레이스가 없음 | `LANGSMITH_API_KEY` 시크릿에 값이 있었는지(없으면 트레이싱이 꺼진 채 배포됨) |

## 예산 알림 설정과 확인
오너가 정한 값입니다(2026-12-17). 예산 알림은 **지출을 막지 않고 이메일만 보냅니다.** 실제로 막으려면 아래 "비용이 튈 때 끄는 순서"를 따르세요.

| 항목 | 값 |
|---|---|
| 금액 | 월 30,000원 |
| 범위 | 프로젝트 `trip-plan-agent` 하나 |
| 기준 | **실제 비용**의 50%, 90% |
| 수신 대상 | 오너(결제 계정 관리자) |

이 값으로 2026-12-17에 만들었고 조회로 확인했습니다. **지금 있는지 확인**할 때는 [월 점검 3번](#월-1회-비용-점검)을, **새로 만들거나 고칠 때**는 아래 순서를 따릅니다.

1. 콘솔에서 **결제 → 비용 관리 → 예산 및 알림**을 엽니다. 결제 계정을 고르라고 하면 `trip-plan-agent`에 연결된 계정을 고릅니다.
2. **예산 만들기**를 누릅니다. 같은 예산이 이미 있으면 새로 만들지 말고 열어서 3~6번 값을 확인합니다. 예산 유형을 물으면 알림만 보내는 유형(Alerts only)을 고릅니다.
3. 범위: 기간은 **월별**, 프로젝트는 **`trip-plan-agent`만** 선택합니다. 한 결제 계정에 다른 프로젝트가 함께 있을 수 있어서, 범위를 좁히지 않으면 다른 프로젝트 비용이 섞입니다.
4. 금액: **지정된 금액**에 30,000원을 넣습니다. 결제 계정 통화가 원화가 아니면 오너에게 환산 금액을 확인받습니다.
5. 알림 기준: 50%와 90%, 트리거 기준은 둘 다 **실제**로 둡니다. 기본으로 들어 있는 100% 줄은 지웁니다.
6. 수신 대상: 먼저 결제 → **계정 관리**의 권한 목록에서 **결제 계정 관리자**와 **결제 계정 사용자**가 누구인지 봅니다. 기본 이메일 알림은 이 두 역할 **모두**에게 갑니다.
   - **오너만 있을 때**(2026-12-17 기준): **결제 관리자 및 사용자에게 이메일 알림**만 켭니다. 프로젝트 소유자에게 보내는 옵션과 Monitoring 채널은 꺼 둡니다.
   - **다른 사람도 있을 때**: Cloud Monitoring에 오너의 **이메일** 알림 채널을 만들고, 예산에서 **이 예산에 Monitoring 이메일 알림 연결**을 켜 그 채널만 선택합니다. 같은 화면에서 역할 기반 알림(결제 관리자 및 사용자, 프로젝트 소유자)은 모두 끕니다.
   - 이미 있던 예산이면 다른 역할 기반 알림이나 예전 Monitoring 채널이 남아 있지 않은지도 봅니다.
7. 저장한 뒤 목록에서 다시 열어 금액·범위·기준·수신 대상이 표와 같은지 확인합니다.

- 기본 설정(**절감** 모두 선택)에서는 할인과 크레딧을 **뺀** 금액으로 비교합니다. 크레딧이 비용을 덮는 동안에는 알림이 오지 않습니다.
- 이 예산은 **GCP 비용만** 셉니다. OpenAI 비용은 OpenAI에서 따로 청구되므로 OpenAI 쪽 한도와 알림을 따로 봐야 합니다.
- 비용 집계가 늦게 들어와서 알림도 늦을 수 있습니다.
- **실제 알림 수신은 미확인**입니다. 첫 알림이 왔을 때 받은 사람, 날짜, 기준(50% 또는 90%)을 비공개 기록에 남깁니다.

## 월 1회 비용 점검
매월 5일쯤 지난달 비용을 봅니다(늦게 집계되는 비용을 기다리기 위해서입니다). **이 절차에서는 아무 설정도 바꾸지 않습니다.** 이상이 있으면 기록하고 오너에게 알립니다.

> **저장소가 공개입니다.** 실제 금액, 결제 계정 번호, 이메일, 청구서·화면 캡처는 저장소·PR·이슈에 올리지 않고 **비공개 기록**에만 남깁니다.

필요한 것: 결제 보고서를 볼 수 있는 구글 계정, OpenAI 사용량을 볼 수 있는 계정, 로그인된 `gcloud`.

**1. GCP 비용**
1. 콘솔 → **결제 → 보고서**를 엽니다.
2. 필터를 프로젝트 `trip-plan-agent`, 기간 **지난달**로 맞춥니다.
3. 그룹화 기준을 **서비스**로 두고 금액을 적습니다. 그다음 **SKU**로 바꿔 금액이 큰 항목을 봅니다.
4. 두 종류로 나눠 적습니다.

   | 구분 | 항목 | 늘어나는 이유 |
   |---|---|---|
   | 고정 비용 | Cloud SQL 인스턴스·저장공간, 이미지 저장소(Artifact Registry) | 요청이 없어도 나감. 저장공간과 이미지는 쌓일수록 늘어남 |
   | 사용량 비용 | Cloud Run, Cloud Build, 네트워크 | 접속과 배포가 많을수록 늘어남 |

- [ ] 지지난달과 비교해 크게 늘어난 항목이 없다. 있으면 SKU 이름을 적었다.

**2. OpenAI 비용**
1. https://platform.openai.com 에서 이 서비스가 쓰는 프로젝트를 고르고 **Analytics → Spend**를 엽니다.
2. 기간을 지난달로 맞추고 **Line items** 탭에서 **모델 토큰**과 **웹 검색**을 나눠 적습니다. 여기 숫자는 달러 **금액**입니다.
3. **Analytics → Usage**에서 모델별 요청 수와 토큰을 봅니다. 여기 숫자는 **사용량**이라 금액과 섞어 적지 않습니다.
4. 프로젝트의 **Limits**에서 월 지출 한도(Monthly spend limit)와 알림 금액을 봅니다. **Enforce a hard limit**이 꺼져 있으면 한도를 넘어도 요청이 계속됩니다.

웹 검색에는 요금이 두 가지 붙습니다. **검색 호출 요금**과, 검색해 온 내용을 모델이 읽는 **토큰 요금**(모델 단가)입니다. 그래서 검색이 늘면 모델 토큰도 함께 늘 수 있습니다. 화면에서 두 요금이 어느 줄에 잡히는지는 확인하지 못했으니, 첫 점검 때 본 항목 이름을 적어 두고 매달 같은 기준으로 비교합니다.

- [ ] 모델 토큰과 웹 검색 비용을 따로 적었다.
- [ ] 한도가 있는지, hard limit이 켜져 있는지 적었다.

**3. 예산 알림**

콘솔의 결제 → 비용 관리 → **예산 및 알림**에서 보거나(저장하지 않습니다) 아래 조회 명령을 씁니다. `<결제 계정 번호>`는 콘솔의 결제 → 계정 관리에서 보고 넣습니다. 번호와 출력은 공개된 곳에 붙이지 않습니다.
```bash
gcloud billing budgets list --billing-account=<결제 계정 번호> --project trip-plan-agent \
  --format="yaml(displayName,amount.specifiedAmount,budgetFilter.projects,thresholdRules,notificationsRule)"
```
- [ ] 금액이 `KRW` `30000`, 프로젝트가 `projects/23572623744`(`trip-plan-agent`) 하나, 기준이 `CURRENT_SPEND` `0.5`와 `0.9`다.
- [ ] `notificationsRule`이 `{}`다(기본 수신만 켜져 있고 다른 채널이 없다는 뜻). Monitoring 채널로 바꿨다면 오너 채널 하나만 있다.
- [ ] 결제 계정 관리자와 사용자가 여전히 오너뿐이다. 아니면 "예산 알림 설정과 확인" 6번대로 오너가 바꾼다.
- [ ] 지난달 알림이 왔어야 하는 금액이었다면 실제로 받았다.

**4. 리소스 상태**

모두 조회만 하는 명령이고 Git Bash에서 실행합니다. 두 번째 환경변수 명령은 값이 나오지 않게 이름만 봅니다. `grep` 부분을 빼면 다른 값까지 화면에 나올 수 있으니 그대로 씁니다. 실행 중 API를 켜겠냐고(`y/N`) 물으면 `N`을 입력하고 기록합니다.
```bash
# Cloud SQL: 상태, 켜짐 설정, 사양, 저장공간(GB)
gcloud sql instances describe travel-db --project trip-plan-agent \
  --format="value(state,settings.activationPolicy,settings.tier,settings.dataDiskSizeGb)"

# Cloud Run: 켜짐 상태(MODE, MANUAL)와 최대 인스턴스 수(MAX)
gcloud run services list --project trip-plan-agent --region asia-northeast3 \
  --format="table(metadata.name,metadata.annotations['run.googleapis.com/scalingMode']:label=MODE,metadata.annotations['run.googleapis.com/manualInstanceCount']:label=MANUAL,spec.template.metadata.annotations['autoscaling.knative.dev/maxScale']:label=MAX)"

# 백엔드 환경변수: 비용과 관련된 값만
gcloud run services describe travel-api --project trip-plan-agent --region asia-northeast3 \
  --format="yaml(spec.template.spec.containers[0].env)" \
  | grep -A1 -E "name: (RATE_LIMIT|IP_RATE_LIMIT|SERVICE_RATE_LIMIT|PLACE_INFO_ENABLED|WEB_SEARCH_LIMIT)"

# 백엔드 환경변수: 나머지는 이름만
gcloud run services describe travel-api --project trip-plan-agent --region asia-northeast3 \
  --format="value(spec.template.spec.containers[0].env[].name)"

# 이미지 저장소: 쌓인 용량
gcloud artifacts repositories list --project trip-plan-agent --location asia-northeast3 \
  --format="table(name.basename(),sizeBytes.size())"
```
- [ ] Cloud SQL이 `RUNNABLE ALWAYS db-f1-micro 10`이다. 저장공간은 자동으로 늘어나고 다시 줄지 않으니 10보다 커졌으면 적는다.
- [ ] 두 서비스 모두 `MAX`가 `3`이고, `MODE`가 비어 있거나 `automatic`이며 `MANUAL`이 비어 있다. `manual`과 `0`이면 **꺼져 있는 것**이다. 이때도 `MAX`는 `3`으로 보인다.
- [ ] 요청 제한 값이 `infra/cloudbuild.backend.yaml`의 substitutions와 같고, 비용 때문에 잠시 바꾼 값이 남아 있지 않다. 이름 목록에 모르는 변수가 없다.
- [ ] 이미지 용량을 적었다. 배포할 때마다 이미지가 쌓이므로 계속 늘면 정리 여부를 오너와 정한다.

**5. 기록**

아래 틀을 **비공개 기록**에 복사해 채웁니다. 확인하지 못한 칸은 비우지 말고 "미확인"이라고 적습니다.
```
점검일 / 점검한 사람:
대상 월:
[GCP 고정]   Cloud SQL 인스턴스:      저장공간:      이미지 저장소:
[GCP 사용량] Cloud Run:      Cloud Build:      네트워크:      그 밖:
[OpenAI 금액]   모델 토큰($):      웹 검색($):      월 한도($):      hard limit: 켜짐/꺼짐
[OpenAI 사용량] 요청 수:      입력·출력 토큰 수:      웹 검색 호출 수:
[합계]       GCP:      OpenAI:      지지난달 대비:
[예산 알림]  금액·범위·기준·수신 대상 그대로: 예/아니오      알림 수신: 받음(날짜)/대상 아님/미확인
[리소스]     SQL 상태·켜짐 설정:      SQL 저장공간:      Cloud Run MODE/MANUAL/MAX(api, web):      이미지 용량:
이상한 점과 할 일:
```

## 비용이 튈 때 끄는 순서
원인을 먼저 보고, **1번부터 필요한 만큼만** 실행합니다. 뒤로 갈수록 사용자에게 영향이 큽니다. 모두 운영 설정을 바꾸는 일이니 오너가 실행하거나 오너 승인을 받고 실행합니다. 여기에는 삭제가 없습니다. 삭제는 데이터를 잃으므로 맨 아래 "정리(삭제)"에서 따로 다룹니다.

**시작 전에**
1. **바꾸기 전 값과 시각을 적습니다.** 월 점검 4번 명령의 결과면 충분합니다. 되돌릴 때 이 값으로 돌립니다.
2. **main 머지와 수동 배포를 멈춥니다.** 배포가 돌면 1·2번 변경이 사라집니다(아래 "다음 배포가 되돌리는 것").
3. **이미 대기 중이거나 실행 중인 빌드를 확인합니다.** 머지를 멈춰도 이 빌드는 계속 돌아 나중에 배포합니다. 수동 빌드는 리전 없이 돌 수 있어 두 번 조회합니다.
   ```bash
   gcloud builds list --ongoing --project trip-plan-agent --region asia-northeast3
   gcloud builds list --ongoing --project trip-plan-agent
   ```
   결과가 있으면 끝날 때까지 기다리거나 오너가 취소합니다(`gcloud builds cancel <빌드 ID> --project trip-plan-agent --region <빌드 리전>`, 리전 없이 조회된 빌드는 `--region` 생략). **둘 다 비어 있는 것을 확인한 뒤** 아래로 갑니다. 기다릴 수 없을 만큼 급하면 먼저 막고, 빌드가 끝난 뒤 다시 확인합니다.
4. **바꾼 뒤에는 매번 월 점검 4번 명령으로 실제 값이 바뀌었는지 봅니다.** 그사이 배포가 돌았다면 한 번 더 봅니다.

**0. 원인 확인** — 아무것도 바꾸지 않습니다.

| 보이는 것 | 시작할 곳 |
|---|---|
| OpenAI **웹 검색**이 늘었다 | 1번 |
| OpenAI **모델 토큰**이 늘었다 | 2번 |
| OpenAI만 늘고 `travel-api` 요청 수(콘솔 → Cloud Run → `travel-api` → 측정항목)는 그대로다 | 3번. 키 유출일 수 있음 |
| **Cloud Run·네트워크**가 늘었다 | 4번, 그다음 5번 |
| **Cloud Build**가 늘었다 | 머지와 수동 배포를 멈추고 남은 빌드를 확인(위 2·3번) |
| **Cloud SQL**이 늘었다 | 저장공간이 커졌는지 확인하고 6번을 검토 |

**1. 웹 검색 끄기**
```bash
gcloud run services update travel-api --project trip-plan-agent --region asia-northeast3 \
  --update-env-vars PLACE_INFO_ENABLED=false
```
- 멈추는 것: OpenAI 웹 검색(관광지 운영시간·휴무, 식당 메뉴 조회). 모델 토큰 비용은 계속 나갑니다.
- 사용자에게: 대화와 계획은 그대로 되고, 운영시간과 메뉴를 확인받지 못합니다.
- 되돌리기: 적어 둔 값이 있으면 그 값으로 다시 넣고, 원래 없던 이름이면 `--remove-env-vars PLACE_INFO_ENABLED`로 지웁니다.

**2. 새 질문 모두 막기**
```bash
gcloud run services update travel-api --project trip-plan-agent --region asia-northeast3 \
  --update-env-vars RATE_LIMIT_PER_DAY=0
```
- 멈추는 것: 새 질문, 다시 시도, 다시 생성, 맛집 폼. 이 서비스가 부르는 OpenAI·카카오 호출이 모두 멈춥니다. 이미 답변 중인 요청은 끝까지 갈 수 있습니다.
- 사용자에게: 화면은 열리고 지난 대화도 보입니다. 질문하면 "요청이 너무 많아요. N초 뒤에 다시 시도해 주세요."가 나옵니다. 안내된 시간이 지나도 되돌리기 전까지는 계속 막힙니다.
- 되돌리기: `--update-env-vars RATE_LIMIT_PER_DAY=<적어 둔 값>`으로 다시 실행합니다(배포 기본값은 `150`).
- `0`이 아니라 작은 값으로 줄이는 것은 상한이 되지 못합니다. 이 제한은 브라우저별이라 쿠키를 지우면 새로 셉니다.

**3. OpenAI 쪽에서 막기**

OpenAI 콘솔 → 이 서비스의 프로젝트 → **Limits**에서 월 지출 한도를 낮추고 **Enforce a hard limit**을 켭니다.
- 멈추는 것: 한도를 넘은 뒤 그 **프로젝트의 모든 API 요청**. 같은 프로젝트를 쓰는 다른 서비스도 함께 멈춥니다. 바로 적용되지 않아 한도를 조금 넘을 수 있습니다.
- 사용자에게: 질문하면 "요청이 많거나 사용 한도를 초과했습니다. 잠시 후 다시 시도해 주세요."가 나옵니다.
- 되돌리기: 적어 둔 한도와 hard limit 설정으로 돌립니다.
- 키 유출이 의심되면 한도와 별개로 키를 교체해야 합니다. 새 키를 Secret Manager `OPENAI_API_KEY`의 새 버전으로 넣고 백엔드를 재배포해 동작을 확인한 뒤 옛 키를 폐기합니다. 폐기한 키는 되살릴 수 없다고 보고 오너가 직접 합니다.

**4. 백엔드 끄기**
```bash
gcloud run services update travel-api --project trip-plan-agent --region asia-northeast3 --scaling=0
```
- 꺼졌는지 확인: 월 점검 4번의 Cloud Run 명령에서 `MODE`가 `manual`, `MANUAL`이 `0`이어야 합니다. `MAX`는 꺼져도 `3`으로 남으니 이것으로 판단하지 않습니다.
- 멈추는 것: `travel-api`로 오는 새 요청. 처리 중이던 요청은 끝까지 갑니다. 트래픽 태그가 붙은 주소가 있으면 그 주소로 오는 요청도 계속됩니다(2026-12-17 조회에서는 두 서비스 모두 태그 없음). Cloud SQL과 이미지 저장 비용은 계속 나갑니다.
- 사용자에게: 화면은 열리지만 지난 대화를 불러오지 못하고, 질문하면 "요청에 실패했어요"가 나옵니다.
- 되돌리기: 적어 둔 `MODE`가 비어 있거나 `automatic`이었으면 `--scaling=auto`로, `manual`이었으면 `--scaling=<적어 둔 MANUAL>`로 실행합니다. `--scaling=0`은 서비스 수준 최대값(2026-12-17 조회에서 `20`)도 지우지만, 실제 상한은 더 작은 `MAX` `3`이라 따로 넣지 않아도 됩니다. 그다음 `MODE`와 `MANUAL`이 돌아왔는지 보고, **DB까지 연결되는지** 확인합니다. `{"status":"ok"}`가 나와야 합니다(호출 권한이 있는 계정으로 로그인해야 합니다).
  ```bash
  URL=$(gcloud run services describe travel-api --project trip-plan-agent --region asia-northeast3 --format="value(status.url)" | tr -d '\r')
  curl -s -H "Authorization: Bearer $(gcloud auth print-identity-token | tr -d '\r')" "$URL/readyz"
  ```

**5. 웹 끄기**
```bash
gcloud run services update travel-web --project trip-plan-agent --region asia-northeast3 --scaling=0
```
- 꺼졌는지 확인: 4번과 같이 `travel-web`의 `MODE`와 `MANUAL`을 봅니다.
- 멈추는 것: 공개 웹(`travel-web`)으로 오는 새 요청과 그 네트워크 비용. 처리 중이던 요청, 태그 주소, 이미지 저장 비용은 4번과 같습니다.
- 사용자에게: 주소를 열면 서비스를 쓸 수 없다는 영어 오류가 나옵니다.
- 되돌리기: 4번과 같은 방법으로 `travel-web`을 되돌리고, 웹 주소가 열리는지 봅니다.

**6. Cloud SQL 중지** — 오래 쓰지 않을 때만 합니다. 갑자기 튄 사용량 비용은 이것으로 줄지 않습니다. 4번을 먼저 실행합니다.
```bash
gcloud sql instances patch travel-db --project trip-plan-agent --activation-policy=never
```
- 꺼졌는지 확인: 월 점검 4번의 Cloud SQL 명령에서 두 번째 값이 `NEVER`여야 합니다. 첫 번째 값 `RUNNABLE`은 **중지한 상태에서도 그대로 나오므로** 켜짐·꺼짐을 알 수 없습니다.
- 멈추는 것: DB 인스턴스 비용. **저장공간 비용은 남고**, IP 주소 비용도 계속 나옵니다. 데이터는 지워지지 않습니다.
- 사용자에게: 4번과 같습니다. 백엔드를 켜 둔 채 중지하면 지난 대화와 새 질문이 모두 오류가 납니다.
- 되돌리기: `--activation-policy=always`로 다시 실행합니다. 아래 명령에서 맨 위 작업이 `DONE`이고 Cloud SQL 명령의 두 번째 값이 `ALWAYS`인지 본 뒤, 백엔드를 켜고 4번의 `/readyz`로 실제 연결을 확인합니다.
  ```bash
  gcloud sql operations list --instance travel-db --project trip-plan-agent --limit 3
  ```

**다시 켤 때**는 거꾸로 합니다: Cloud SQL → 백엔드(`/readyz` 확인) → 웹 → OpenAI 한도 → 요청 제한 → 웹 검색. 끝나면 웹에서 질문을 한 번 보내 확인합니다(소액의 OpenAI 비용이 듭니다).

**다음 배포가 되돌리는 것**

main에 머지하거나 수동으로 빌드해 Cloud Build가 돌면 `infra/cloudbuild.*.yaml`의 값으로 다시 배포됩니다.

| 손으로 바꾼 것 | 다음 배포 뒤 |
|---|---|
| `PLACE_INFO_ENABLED=false` | 백엔드 배포 때 사라져 **웹 검색이 다시 켜짐**. `--set-env-vars`가 환경변수 목록을 통째로 바꾸는데 yaml에 이 이름이 없음 |
| `RATE_LIMIT_PER_DAY=0` | 백엔드 배포 때 `150`으로 돌아가 **질문이 다시 열림** |
| 최대 인스턴스 수 | 해당 서비스 배포 때 `3`으로 돌아감 |
| `--scaling=0` | yaml에 이 설정이 없음. 배포 뒤에도 꺼져 있는지는 **확인하지 못함**. 배포했다면 `MODE`와 `MANUAL`을 꼭 다시 확인 |
| Cloud SQL 중지 | 배포가 바꾸지 않음. 중지된 채 배포하면 백엔드는 DB 오류가 남 |

오래 유지할 값이면 yaml을 고치는 PR로 남깁니다.

**US-03(PR #4)이 머지·배포된 뒤에 쓸 수 있는 방법**

아래 두 설정은 이 문서를 쓰는 시점의 main에 없습니다. 월 점검 4번의 환경변수 조회에 이름이 보일 때만 쓰세요. 그 전에는 넣어도 아무 효과가 없습니다.
- `SERVICE_RATE_LIMIT_PER_DAY`: 모든 사용자를 합친 하루 요청 상한(기본 200). 2번 대신 이 값을 낮추면 일부만 받으면서 줄일 수 있고, `0`이면 모두 막습니다.
- `WEB_SEARCH_LIMIT_PER_REQUEST`: 요청 하나의 새 웹 검색 상한(기본 12). 1번 대신 낮출 수 있고, `0`이면 저장해 둔 결과만 씁니다.
- 바꾸는 명령은 1·2번과 같은 `--update-env-vars`이고, 다음 백엔드 배포 때 yaml 값으로 돌아갑니다.

참고한 공식 문서: [Cloud Run 서비스 중지](https://docs.cloud.google.com/run/docs/managing/services), [Cloud Run 수동 스케일링](https://docs.cloud.google.com/run/docs/configuring/services/manual-scaling), [Cloud SQL 시작·중지](https://docs.cloud.google.com/sql/docs/postgres/start-stop-restart-instance), [예산 알림](https://docs.cloud.google.com/billing/docs/how-to/budgets), [예산 알림 수신자](https://docs.cloud.google.com/billing/docs/how-to/budgets-notification-recipients), [결제 보고서](https://docs.cloud.google.com/billing/docs/how-to/reports), [OpenAI 프로젝트 한도](https://help.openai.com/en/articles/9186755), [OpenAI 사용량 화면](https://help.openai.com/en/articles/10478918), [OpenAI 요금](https://developers.openai.com/api/docs/pricing)

## 정리(삭제)
쓰지 않으면 비용이 나가는 것부터 지웁니다.
```bash
gcloud sql instances delete travel-db
gcloud run services delete travel-web --region asia-northeast3
gcloud run services delete travel-api --region asia-northeast3
```
