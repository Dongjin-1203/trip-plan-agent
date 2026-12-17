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
- **예산 알림**은 월 3만 원, 실제 비용의 50%·90%에서 오너에게 보내도록 정했습니다. 알림은 지출을 막지 않습니다. 만드는 방법은 [예산 알림 설정과 확인](#예산-알림-설정과-확인), 매달 할 일은 [월 1회 비용 점검](#월-1회-비용-점검), 급할 때는 [비용이 튈 때 끄는 순서](#비용이-튈-때-끄는-순서)를 보세요.

## 1단계. 결제 연결 (직접 해야 해요)
지금 프로젝트에는 **결제 계정이 연결되어 있지 않습니다.** 연결 전에는 Cloud Run·Cloud SQL·Cloud Build를 켤 수 없어요.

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

`gcloud`가 아니라 콘솔에서 합니다.

1. 콘솔에서 **결제 → 비용 관리 → 예산 및 알림**을 엽니다. 결제 계정을 고르라고 하면 `trip-plan-agent`에 연결된 계정을 고릅니다.
2. **예산 만들기**를 누릅니다. 같은 예산이 이미 있으면 새로 만들지 말고 열어서 3~6번 값을 확인합니다. 예산 유형을 물으면 알림만 보내는 유형(Alerts only)을 고릅니다.
3. 범위: 기간은 **월별**, 프로젝트는 **`trip-plan-agent`만** 선택합니다. 한 결제 계정에 다른 프로젝트가 함께 있을 수 있어서, 범위를 좁히지 않으면 다른 프로젝트 비용이 섞입니다.
4. 금액: **지정된 금액**에 30,000원을 넣습니다. 결제 계정 통화가 원화가 아니면 오너에게 환산 금액을 확인받습니다.
5. 알림 기준: **50%**와 **90%**, 트리거 기준은 둘 다 **실제**로 둡니다. 기본으로 들어 있는 100% 줄은 지웁니다.
6. 수신 대상: **결제 관리자 및 사용자에게 이메일 알림**을 켭니다. 이 옵션은 결제 계정 관리자와 결제 계정 사용자 **모두**에게 보냅니다. 결제 → 계정 관리의 권한 목록에서 두 역할에 오너만 있는지 확인합니다.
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
2. 기간을 지난달로 맞추고 **Line items** 탭에서 **모델 토큰**과 **웹 검색**을 나눠 적습니다.
3. **Analytics → Usage**에서 모델별 요청 수와 토큰을 봅니다.
4. 프로젝트의 **Limits**에서 월 지출 한도(Monthly spend limit)와 알림 금액을 봅니다. **Enforce a hard limit**이 꺼져 있으면 한도를 넘어도 요청이 계속됩니다.

- [ ] 모델 토큰과 웹 검색 비용을 따로 적었다.
- [ ] 한도가 있는지, hard limit이 켜져 있는지 적었다.

**3. 예산 알림**

결제 → 비용 관리 → **예산 및 알림**에서 예산을 엽니다. 보기만 하고 저장하지 않습니다.
- [ ] 금액 30,000원, 프로젝트 `trip-plan-agent` 하나, 실제 비용 50%·90%, 수신 대상 오너 그대로다.
- [ ] 지난달 알림이 왔어야 하는 금액이었다면 실제로 받았다.

**4. 리소스 상태**

모두 조회만 하는 명령입니다. 실행 중 API를 켜겠냐고(`y/N`) 물으면 **`N`**을 입력하고 기록합니다.
```bash
# Cloud SQL: 상태, 켜짐 설정, 사양, 저장공간(GB)
gcloud sql instances describe travel-db --project trip-plan-agent \
  --format="value(state,settings.activationPolicy,settings.tier,settings.dataDiskSizeGb)"

# Cloud Run: 최대 인스턴스 수
gcloud run services describe travel-api --project trip-plan-agent --region asia-northeast3 \
  --format="value(spec.template.metadata.annotations['autoscaling.knative.dev/maxScale'])"
gcloud run services describe travel-web --project trip-plan-agent --region asia-northeast3 \
  --format="value(spec.template.metadata.annotations['autoscaling.knative.dev/maxScale'])"

# 백엔드 환경변수: 요청 제한 값(비밀 값은 이름만 나옵니다)
gcloud run services describe travel-api --project trip-plan-agent --region asia-northeast3 \
  --format="yaml(spec.template.spec.containers[0].env)"

# 이미지 저장소: 쌓인 용량
gcloud artifacts repositories list --project trip-plan-agent --location asia-northeast3 \
  --format="table(name.basename(),sizeBytes.size())"
```
- [ ] Cloud SQL이 `RUNNABLE ALWAYS db-f1-micro 10`이다. 저장공간은 자동으로 늘어나고 다시 줄지 않으니 10보다 커졌으면 적는다.
- [ ] 최대 인스턴스가 둘 다 `3`이다.
- [ ] 요청 제한 값이 `infra/cloudbuild.backend.yaml`의 substitutions와 같다. 비용 때문에 잠시 바꾼 값이 남아 있지 않다.
- [ ] 이미지 용량을 적었다. 배포할 때마다 이미지가 쌓이므로 계속 늘면 정리 여부를 오너와 정한다.

**5. 기록**

아래 틀을 **비공개 기록**에 복사해 채웁니다. 확인하지 못한 칸은 비우지 말고 "미확인"이라고 적습니다.
```
점검일 / 점검한 사람:
대상 월:
[GCP 고정]   Cloud SQL 인스턴스:      저장공간:      이미지 저장소:
[GCP 사용량] Cloud Run:      Cloud Build:      네트워크:      그 밖:
[OpenAI]     모델 토큰:      웹 검색:      월 한도:      hard limit: 켜짐/꺼짐
[합계]       GCP:      OpenAI:      지지난달 대비:
[예산 알림]  금액·범위·기준·수신 대상 그대로: 예/아니오      알림 수신: 받음(날짜)/대상 아님/미확인
[리소스]     SQL 상태:      SQL 저장공간:      최대 인스턴스(api/web):      이미지 용량:
이상한 점과 할 일:
```

## 비용이 튈 때 끄는 순서
원인을 먼저 보고, **1번부터 필요한 만큼만** 실행합니다. 뒤로 갈수록 사용자에게 영향이 큽니다. 모두 운영 설정을 바꾸는 일이니 오너가 실행하거나 오너 승인을 받고 실행합니다. 여기에는 삭제가 없습니다. 삭제는 데이터를 잃으므로 맨 아래 "정리(삭제)"에서 따로 다룹니다.

**시작 전에**
- 바꾸기 전 값과 시각을 적어 둡니다. 되돌릴 때 필요합니다.
- **main 머지를 멈춥니다.** 배포가 돌면 1·2번 변경이 사라집니다(아래 "다음 배포가 되돌리는 것").

**0. 원인 확인** — 아무것도 바꾸지 않습니다.

| 보이는 것 | 시작할 곳 |
|---|---|
| OpenAI **웹 검색**이 늘었다 | 1번 |
| OpenAI **모델 토큰**이 늘었다 | 2번 |
| OpenAI만 늘고 `travel-api` 요청 수(콘솔 → Cloud Run → `travel-api` → 측정항목)는 그대로다 | 3번. 키 유출일 수 있음 |
| **Cloud Run·네트워크**가 늘었다 | 4번, 그다음 5번 |
| **Cloud Build**가 늘었다 | main 머지를 멈추는 것으로 충분 |
| **Cloud SQL**이 늘었다 | 저장공간이 커졌는지 확인하고 6번을 검토 |

**1. 웹 검색 끄기**
```bash
gcloud run services update travel-api --project trip-plan-agent --region asia-northeast3 \
  --update-env-vars PLACE_INFO_ENABLED=false
```
- 멈추는 것: OpenAI 웹 검색(관광지 운영시간·휴무, 식당 메뉴 조회). 모델 토큰 비용은 계속 나갑니다.
- 사용자에게: 대화와 계획은 그대로 되고, 운영시간과 메뉴를 확인받지 못합니다.
- 되돌리기: 같은 명령에서 마지막 줄을 `--remove-env-vars PLACE_INFO_ENABLED`로 바꿔 실행합니다.

**2. 새 질문 모두 막기**
```bash
gcloud run services update travel-api --project trip-plan-agent --region asia-northeast3 \
  --update-env-vars RATE_LIMIT_PER_DAY=0
```
- 멈추는 것: 새 질문, 다시 시도, 다시 생성, 맛집 폼. 이 서비스가 부르는 OpenAI·카카오 호출이 모두 멈춥니다. 이미 답변 중인 요청은 끝까지 갈 수 있습니다.
- 사용자에게: 화면은 열리고 지난 대화도 보입니다. 질문하면 "요청이 너무 많아요. N초 뒤에 다시 시도해 주세요."가 나옵니다. 안내된 시간이 지나도 되돌리기 전까지는 계속 막힙니다.
- 되돌리기: `--update-env-vars RATE_LIMIT_PER_DAY=150`으로 다시 실행합니다.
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
- 멈추는 것: 백엔드 전체(`travel-api`). Cloud SQL은 계속 과금됩니다.
- 사용자에게: 화면은 열리지만 지난 대화를 불러오지 못하고, 질문하면 "요청에 실패했어요"가 나옵니다.
- 되돌리기: `--scaling=auto`로 다시 실행하고, 월 점검 4번 명령으로 최대 인스턴스가 `3`인지 확인합니다.

**5. 웹 끄기**
```bash
gcloud run services update travel-web --project trip-plan-agent --region asia-northeast3 --scaling=0
```
- 멈추는 것: 공개 웹(`travel-web`)과 그 네트워크 비용.
- 사용자에게: 주소를 열면 서비스를 쓸 수 없다는 영어 오류가 나옵니다.
- 되돌리기: 4번과 같은 방법으로 `travel-web`에 `--scaling=auto`를 실행합니다.

**6. Cloud SQL 중지** — 오래 쓰지 않을 때만 합니다. 갑자기 튄 사용량 비용은 이것으로 줄지 않습니다. 4번을 먼저 실행합니다.
```bash
gcloud sql instances patch travel-db --project trip-plan-agent --activation-policy=never
```
- 멈추는 것: DB 인스턴스 비용. **저장공간 비용은 남고**, IP 주소 비용도 계속 나옵니다. 데이터는 지워지지 않습니다.
- 사용자에게: 4번과 같습니다. 백엔드를 켜 둔 채 중지하면 지난 대화와 새 질문이 모두 오류가 납니다.
- 되돌리기: `--activation-policy=always`로 다시 실행하고, 상태가 `RUNNABLE`이 된 뒤에 백엔드를 켭니다.

**다시 켤 때**는 거꾸로 합니다: Cloud SQL → 백엔드 → 웹 → OpenAI 한도 → 요청 제한 → 웹 검색. 끝나면 웹에서 질문을 한 번 보내 확인합니다(소액의 OpenAI 비용이 듭니다).

**다음 배포가 되돌리는 것**

main에 머지해 Cloud Build가 돌면 `infra/cloudbuild.*.yaml`의 값으로 다시 배포됩니다.

| 손으로 바꾼 것 | 다음 배포 뒤 |
|---|---|
| `PLACE_INFO_ENABLED=false` | 백엔드 배포 때 사라져 **웹 검색이 다시 켜짐**. `--set-env-vars`가 환경변수 목록을 통째로 바꾸는데 yaml에 이 이름이 없음 |
| `RATE_LIMIT_PER_DAY=0` | 백엔드 배포 때 `150`으로 돌아가 **질문이 다시 열림** |
| 최대 인스턴스 수 | 해당 서비스 배포 때 `3`으로 돌아감 |
| `--scaling=0` | yaml에 이 설정이 없음. 배포 뒤에도 꺼져 있는지는 **확인하지 못함**. 배포했다면 꼭 다시 확인 |
| Cloud SQL 중지 | 배포가 바꾸지 않음. 중지된 채 배포하면 백엔드는 DB 오류가 남 |

오래 유지할 값이면 yaml을 고치는 PR로 남깁니다.

**US-03(PR #4)이 머지·배포된 뒤에 쓸 수 있는 방법**

아래 두 설정은 이 문서를 쓰는 시점의 main에 없습니다. 월 점검 4번의 환경변수 조회에 이름이 보일 때만 쓰세요. 그 전에는 넣어도 아무 효과가 없습니다.
- `SERVICE_RATE_LIMIT_PER_DAY`: 모든 사용자를 합친 하루 요청 상한(기본 200). 2번 대신 이 값을 낮추면 일부만 받으면서 줄일 수 있고, `0`이면 모두 막습니다.
- `WEB_SEARCH_LIMIT_PER_REQUEST`: 요청 하나의 새 웹 검색 상한(기본 12). 1번 대신 낮출 수 있고, `0`이면 저장해 둔 결과만 씁니다.
- 바꾸는 명령은 1·2번과 같은 `--update-env-vars`이고, 다음 백엔드 배포 때 yaml 값으로 돌아갑니다.

참고한 공식 문서: [Cloud Run 서비스 중지](https://docs.cloud.google.com/run/docs/managing/services), [Cloud SQL 시작·중지](https://docs.cloud.google.com/sql/docs/postgres/start-stop-restart-instance), [예산 알림](https://docs.cloud.google.com/billing/docs/how-to/budgets), [결제 보고서](https://docs.cloud.google.com/billing/docs/how-to/reports), [OpenAI 프로젝트 한도](https://help.openai.com/en/articles/9186755), [OpenAI 사용량 화면](https://help.openai.com/en/articles/10478918)

## 정리(삭제)
쓰지 않으면 비용이 나가는 것부터 지웁니다.
```bash
gcloud sql instances delete travel-db
gcloud run services delete travel-web --region asia-northeast3
gcloud run services delete travel-api --region asia-northeast3
```
