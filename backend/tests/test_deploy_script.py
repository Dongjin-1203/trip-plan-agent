"""infra/cloudbuild.backend.yaml의 deploy 단계를 가짜 gcloud로만 실행해 Langfuse 연결 분기를 확인한다.

실제 gcloud가 실행되지 않게 한다(이전에 PATH 형식 문제로 실제 gcloud가 불린 적이 있다).
- 스크립트 안에서 PATH를 가짜 명령 폴더 하나로 바꾸고, `command -v gcloud`가 가짜인지 먼저 확인한다. 아니면 바로 끝낸다.
- 가짜 폴더에는 gcloud(가짜)와 grep(절대 경로로 넘기는 얇은 포장)만 있다. 그 밖의 외부 실행 파일은 찾지 못한다.
가짜 gcloud는 시크릿 상태·권한 정책·배포 결과를 환경변수로 흉내 낸다. 실제 IAM과 Cloud Run 검사를 대신하지는 않는다.
"""
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[2]
API_MEMBER = "serviceAccount:travel-api-sa@proj.iam.gserviceaccount.com"


def _bash() -> str | None:
    if sys.platform == "win32":  # PowerShell의 bash는 WSL로 연결되므로 Git Bash를 쓴다(AGENTS.md)
        p = Path(r"C:\Program Files\Git\bin\bash.exe")
        return str(p) if p.exists() else None
    return shutil.which("bash")


BASH = _bash()
pytestmark = pytest.mark.skipif(BASH is None, reason="bash가 없다")


def _posix(p: Path) -> str:
    s = str(p)
    if sys.platform == "win32" and re.match(r"^[A-Za-z]:\\", s):
        return "/" + s[0].lower() + s[2:].replace("\\", "/")
    return s


def _deploy_script(commit_sha: str = "abc1234", **subs) -> str:
    """Cloud Build처럼 치환한다: ${_X}와 기본 치환($PROJECT_ID 등)을 값으로, $$를 $로."""
    conf = yaml.safe_load((ROOT / "infra" / "cloudbuild.backend.yaml").read_text(encoding="utf-8"))
    step = next(s for s in conf["steps"] if s["id"] == "deploy")
    script = step["args"][1]
    values = {**conf["substitutions"], **subs, "PROJECT_ID": "proj", "BUILD_ID": "b-123", "COMMIT_SHA": commit_sha}
    script = script.replace("$$", "\0")
    script = re.sub(r"\$\{(_[A-Z_]+)\}", lambda m: str(values[m.group(1)]), script)
    script = re.sub(r"\$(PROJECT_ID|BUILD_ID|COMMIT_SHA)\b", lambda m: str(values[m.group(1)]), script)
    assert "${_" not in script
    return script.replace("\0", "$")


FAKE_GCLOUD = r"""#!/bin/bash
# 가짜 gcloud. 받은 인자를 기록하고 FAKE_* 환경변수에 따라 답한다.
printf '%s\n' "$*" >> "$FAKE_LOG"
args="$*"
case "$args" in
  "secrets versions describe latest --secret "*)
    s="$6"; st="FAKE_${s}_STATE"; ver="FAKE_${s}_VER"
    [ -n "${!st:-}" ] || exit 1
    printf '%s\t%s\n' "${!st}" "${!ver:-1}" ;;
  "secrets get-iam-policy "*)
    s="$3"; iam="FAKE_${s}_IAM"
    case "${!iam:-none}" in
      denied) exit 1 ;;
      member) echo "$FAKE_API_MEMBER" ;;
      conditional)  # 조건 붙은 바인딩만 있다. 조건을 거르는 필터가 없으면 gcloud처럼 그대로 보여 준다
        case "$args" in *"-bindings.condition:*"*) ;; *) echo "$FAKE_API_MEMBER" ;; esac ;;
    esac ;;
  "run deploy "*)
    if [ "${FAKE_DEPLOY_FAIL:-}" = all ]; then exit 1; fi
    if [ "${FAKE_DEPLOY_FAIL:-}" = langfuse ] && [[ "$args" == *LANGFUSE* ]]; then exit 1; fi ;;
  "run services add-iam-policy-binding "*) ;;
  *) echo "unexpected gcloud call: $args" >&2; exit 2 ;;
esac
"""


def run_deploy(tmp_path, *, commit_sha="abc1234", subs=None, **fake) -> tuple[int, str, list[str]]:
    fakebin = tmp_path / "fakebin"
    fakebin.mkdir()
    (fakebin / "gcloud").write_text(FAKE_GCLOUD, encoding="utf-8", newline="\n")
    (fakebin / "grep").write_text('#!/bin/bash\nexec /usr/bin/grep "$@"\n', encoding="utf-8", newline="\n")
    for f in fakebin.iterdir():
        f.chmod(0o755)
    log = tmp_path / "gcloud.log"
    log.write_text("", encoding="utf-8")
    bin_posix = _posix(fakebin)
    guard = (f'export PATH="{bin_posix}"\n'
             f'[ "$(command -v gcloud)" = "{bin_posix}/gcloud" ] || {{ echo "NOT_FAKE_GCLOUD"; exit 99; }}\n'
             '[ -x /usr/bin/grep ] || { echo "NO_GREP"; exit 98; }\n')
    script = guard + _deploy_script(commit_sha, **(subs or {}))
    env = {"PATH": str(fakebin), "FAKE_LOG": _posix(log), "FAKE_API_MEMBER": API_MEMBER, **{k: str(v) for k, v in fake.items()}}
    if sys.platform == "win32":
        env["SYSTEMROOT"] = os.environ.get("SYSTEMROOT", r"C:\Windows")
    p = subprocess.run([BASH, "-c", script], env=env, capture_output=True, text=True, encoding="utf-8", timeout=60)
    assert "NOT_FAKE_GCLOUD" not in p.stdout and p.returncode != 99, "가짜 gcloud가 아니면 실행하지 않는다"
    calls = log.read_text(encoding="utf-8").splitlines()
    return p.returncode, p.stdout + p.stderr, calls


def _deploys(calls):
    return [c for c in calls if c.startswith("run deploy ")]


READY = {"FAKE_LANGFUSE_PUBLIC_KEY_STATE": "ENABLED", "FAKE_LANGFUSE_PUBLIC_KEY_VER": "3", "FAKE_LANGFUSE_PUBLIC_KEY_IAM": "member",
         "FAKE_LANGFUSE_SECRET_KEY_STATE": "ENABLED", "FAKE_LANGFUSE_SECRET_KEY_VER": "5", "FAKE_LANGFUSE_SECRET_KEY_IAM": "member"}


def test_both_keys_ready_pins_versions_and_sets_base_url(tmp_path):
    code, out, calls = run_deploy(tmp_path, **READY)
    assert code == 0, out
    [deploy] = _deploys(calls)
    assert "LANGFUSE_PUBLIC_KEY=LANGFUSE_PUBLIC_KEY:3" in deploy and "LANGFUSE_SECRET_KEY=LANGFUSE_SECRET_KEY:5" in deploy
    assert "LANGFUSE_PUBLIC_KEY:latest" not in deploy and "LANGFUSE_SECRET_KEY:latest" not in deploy
    assert "LANGFUSE_BASE_URL=https://jp.cloud.langfuse.com" in deploy and "APP_VERSION=abc1234" in deploy
    assert "LANGSMITH" not in deploy
    assert "추적을 켜고 배포합니다" in out


@pytest.mark.parametrize("change, reason", [
    ({"FAKE_LANGFUSE_PUBLIC_KEY_STATE": "", "FAKE_LANGFUSE_SECRET_KEY_STATE": ""}, "사용 가능한 값이 없어"),   # 시크릿 없음
    ({"FAKE_LANGFUSE_SECRET_KEY_STATE": ""}, "사용 가능한 값이 없어"),                                         # 하나만 있음
    ({"FAKE_LANGFUSE_SECRET_KEY_STATE": "DISABLED"}, "사용 가능한 값이 없어"),                                 # 최신 버전 비활성
    ({"FAKE_LANGFUSE_PUBLIC_KEY_IAM": "denied"}, "읽기 권한"),                                                  # 정책 조회 거부
    ({"FAKE_LANGFUSE_SECRET_KEY_IAM": "none"}, "읽기 권한"),                                                    # 바인딩 없음
    ({"FAKE_LANGFUSE_SECRET_KEY_IAM": "conditional"}, "읽기 권한"),                                             # 조건 붙은 바인딩만
], ids=["no_secrets", "one_secret", "disabled", "policy_denied", "no_binding", "conditional_only"])
def test_missing_or_unusable_keys_deploy_without_tracing(tmp_path, change, reason):
    code, out, calls = run_deploy(tmp_path, **{**READY, **change})
    assert code == 0, out
    [deploy] = _deploys(calls)
    assert "LANGFUSE" not in deploy and reason in out


def test_tracing_off_substitution_skips_checks(tmp_path):
    code, out, calls = run_deploy(tmp_path, subs={"_LANGFUSE_TRACING": "off"}, **READY)
    assert code == 0 and not any(c.startswith("secrets ") for c in calls)
    assert "LANGFUSE" not in _deploys(calls)[0]


def test_deploy_rejected_with_tracing_retries_without_it(tmp_path):
    """권한 확인을 통과했는데도 Cloud Run이 배포 때 거부하면, 선택 기능인 추적을 빼고 다시 배포한다."""
    code, out, calls = run_deploy(tmp_path, FAKE_DEPLOY_FAIL="langfuse", **READY)
    assert code == 0, out
    first, second = _deploys(calls)
    assert "LANGFUSE" in first and "LANGFUSE" not in second
    assert "추적 없이 다시 배포합니다" in out


def test_deploy_failure_without_tracing_still_fails_the_build(tmp_path):
    code, _, calls = run_deploy(tmp_path, FAKE_DEPLOY_FAIL="all", **READY)
    assert code != 0 and len(_deploys(calls)) == 2


def test_manual_build_uses_build_id_as_version(tmp_path):
    code, _, calls = run_deploy(tmp_path, commit_sha="")
    assert code == 0 and "APP_VERSION=build-b-123" in _deploys(calls)[0]
