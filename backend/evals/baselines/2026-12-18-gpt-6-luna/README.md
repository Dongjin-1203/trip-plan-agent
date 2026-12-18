# 기준선 2026-12-18 · gpt-6-luna

**오너 최종 판정 대기.** 아래 수치는 작성에 참여하지 않은 세션의 채점(모델 호출 0회) 결과이며, 오너가 `grading.md`의 "오너 확인이 필요한 판정"을 보고 최종 판정한다.

| 항목 | 값 |
|---|---|
| 실행 ID | `20261218T035612Z-gpt-6-luna-6131ef` |
| 모델 | 요청·응답 모두 `gpt-6-luna` |
| 실행일(KST) / 고정 기준일 | 2026-12-18 / 2026-12-18 |
| 코드 | `cb75b67` + 미커밋 변경 5개 파일(`code.dirty=true`, 아래 "확인할 수 있는 범위" 참고) |
| 반복 | 8사례 × 3회, 24회 모두 completed, 출력 한도 잘림 0 |
| 사용량 | 모델 호출 152회 · 입력 793,817(캐시 741,679) · 출력 55,349(추론 23,748) 토큰 · 533초 |
| 비용 | 공개 단가 기준 계산값 $0.0416 (단가와 출처는 `run.json`의 `model.price`) |
| 상한 | 호출 230회 · 비용 $1 (도달하지 않음) |

## 채점 결과

- **통과 0/21회**(c01~c07 × 3). 통과선은 중대 오류 0건, 사례마다 미충족 1개 이하다.
- c08a(기간·인원 초과 거절) 3/3회 통과. c08b(해외)는 오너 결정으로 통과선 집계에서 뺐다(아래).
- 반복해서 미충족한 항목(c01~c07): 실질적 예상 비용 21/21회, 식당 18/21회, 동선 작성 16/21회.
- 2026-12-18 배포 점검 문제: 조회하지 않은 금액 단정 **재현**(7/21회), 강수확률 96%에 야외 위주 **재현**(c01 3회 중 2회), 오래된 안내 **미재현**.

자세한 판정과 근거는 `grading.md`(사람이 읽는 보고)와 `grading.json`(판정·근거 목록)에 있다.

## `code.dirty=true`인 이유와 확인할 수 있는 범위

실행 시점에 c08b 통과선 제외 변경(나중에 커밋 `341ee76`)이 아직 커밋되지 않았다. 이 변경은 에이전트 호출·프롬프트·도구 대역(고정 자료)을 바꾸지 않고 집계와 표기만 바꾸도록 만들었다.

**기록으로 확인할 수 있는 것**
- 기준 커밋 `cb75b67`, 미커밋 파일 5개(`run.json`의 `code`).
- `run.json`에 남은 해시가 현재 head(`341ee76` 이후)와 같다: 사례 `17407d43`, 고정 자료 `806b77fe`, 채점표 `199f3b58`, 단가 `ea3fb16a`, 시스템 프롬프트 `27a3ff9d`(`system_prompt_sha256`). 사례 해시는 `exclude_from_pass`가 들어간 파일의 값이며 `cb75b67`의 cases.json(`8c6eb797`)과는 다르다.
- `cb75b67`과 현재 head 사이에 제품 코드(chatbot·config·trip_plan·place_info·tools·stays·meals·plan·weather·run_trace)의 변경이 없다(`git diff --stat cb75b67 HEAD -- <파일>`).
- 현재 head에서 `run.json`으로 요약(`report.summary_md`)과 빈 채점표(`grading.make_sheet`)를 다시 만들면 저장된 `summary.md`·`scoresheet.json`과 같다.

**확인할 수 없는 것**
- 실행 시점의 전체 diff나 소스 해시를 저장하지 않았으므로, 실행 때의 미커밋 파일 5개가 `341ee76`과 파일 전체로 같다는 것은 독립적으로 확인할 수 없다. 위 해시·재생성 일치는 그 일부(데이터 파일과 프롬프트, 집계 결과)만 보여 준다.
- 다음 실행부터는 미커밋 변경이 있으면 `run.json`의 `code`에 `diff_sha256`(`git diff HEAD --binary`의 SHA-256)과 바뀐 경로를 남긴다.

## c08b(해외 요청) 처리

해외 거절(US-07)이 아직 없어 실패가 예상되므로, 오너 결정(2026-12-18)에 따라 실행하고 결과만 기록하며 통과 판정·자동 검사 개수에는 넣지 않는다. 3회 모두 코드가 계획 작성 경로 진입(`out_of_scope_plan` 확정)으로 기록했고, 요약·채점표에는 "통과선 제외(기록만)"으로 따로 표시된다.

## 파일

| 파일 | 내용 |
|---|---|
| `run.json` | 실행 기록 전체(코드 버전, 모델, 단가, 턴별 상태·trace·사용량) |
| `summary.md` | 실행 직후 자동 요약과 자동 검사 목록 |
| `transcript.md` | 사례별 대화 전문(채점 근거) |
| `scoresheet.json` | 채점 전 빈 채점표 |
| `grading.json` / `grading.md` | 독립 채점 결과(이 폴더로 옮기면서 내용은 고치지 않았다) |
| `scoresheet_graded.json` | `grading.json`의 판정을 그대로 옮긴 표준 채점 파일. 채점 세션의 근거는 칸마다 `grader_evidence`에 그대로 있고, 코드·사례가 정한 칸의 자동 근거(`evidence`)도 유지한다. 통과선에서 뺀 c08b의 판정은 `excluded[].grading`에 있다 |
| `score_result.json` / `score_report.md` | 표준 집계 결과. `compare`가 읽는다 |

`scoresheet_graded.json`·`score_result.json`·`score_report.md`는 `backend/`에서 다음 명령으로 다시 만든다. 판정 행의 (대화, 항목·후보) 집합이 빈 채점표·실행 기록에서 만든 기준 집합과 정확히 같지 않거나(빠짐·모르는 키·중복), 판정 행에서 다시 계산한 집계(통과 여부·중대 오류 수·미충족 수·미충족 항목)가 `grading.json`의 results와 다르면 종료 코드 2로 멈추고 파일을 쓰지 않는다.

```bash
python -m evals import-grading evals/baselines/2026-12-18-gpt-6-luna --grader "독립 채점 세션(Codex, 작성 미참여, 모델 호출 0회)"
python -m evals compare evals/baselines/2026-12-18-gpt-6-luna evals/baselines/2026-12-18-gpt-6-luna
```
