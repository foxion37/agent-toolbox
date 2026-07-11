# 자동화 규칙

## 기본 원칙

자동화는 먼저 읽기 전용으로 상태를 확인한다. 자동 update, install, delete, relink, merge는 기본 동작으로 두지 않는다.

## 자동화 단계

1. registry와 lockfile 구문 검증
2. 중복 원본과 중복 링크 검사
3. 원격 HEAD 읽기 전용 조회
4. 마지막 승인 revision과 비교
5. 새 버전, 조회 실패, 링크 이상을 분리해 보고
6. 사람이 요청한 경우에만 lockfile 갱신 PR 생성
7. PR 검토와 merge 뒤 로컬에서 update와 smoke test 실행

## 로컬 Codex 자동화

로컬 자동화는 실제 파일 경로와 런타임 링크를 확인한다. 관리 범위는 다음 두 정본을 합친 allowlist다.

- 외부 패키지: `~/developer/tools/toolbox/registry.json`
- 직접 만든 스킬과 로컬 연결 자산: `~/developer/skills/SKILL_VERSION_INDEX.json`

로컬 자동화는 `toolbox audit --json`을 실행할 수 있지만 `toolbox reconcile --apply`나 `toolbox update`를 실행하지 않는다.

## GitHub Actions

GitHub Actions는 로컬 런타임 경로에 접근할 수 없다. 다음 작업만 맡는다.

- Python 테스트와 JSON 검증
- registry에 등록된 원격 revision 조회
- `versions.lock.json`과 비교
- 새 버전이 있으면 issue 생성 또는 갱신
- 수동 workflow에서 lockfile 갱신 PR 생성

GitHub Actions가 로컬 Mac의 plugin cache, runtime link, 인증 상태를 정상이라고 판단해서는 안 된다.

workflow에서 사용하는 GitHub 공식 Action은 Dependabot이 매주 확인해 PR로 제안한다. 이 PR도 자동 merge하지 않는다.

## 일정

주간 점검은 월요일 09:00 KST를 기본으로 한다. GitHub Actions cron은 UTC이므로 `0 0 * * 1`을 사용한다.

## 실패 처리

- 원격 조회 실패와 새 버전 발견을 같은 상태로 보고하지 않는다.
- 일부 실패가 있어도 확인한 나머지 결과를 버리지 않는다.
- issue와 보고서에는 실패한 URL, 도구 이름, 확인 시각을 남긴다.
- 자동화가 registry 밖의 패키지를 임의로 편입하지 않는다.
- PR 생성 실패는 lockfile을 main에 직접 push하는 방식으로 우회하지 않는다.

## 완료 기준

- CI가 통과한다.
- 주간 workflow가 변경 없이 끝나거나 update issue를 남긴다.
- lockfile 갱신은 PR로만 제안된다.
- 자동화가 로컬 설치나 런타임 상태를 바꾸지 않는다.
