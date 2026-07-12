# 외부 도구 버전 확인과 업데이트 PR 자동화 설계

## 배경과 목표

Toolbox는 `registry.json`에 등록한 외부 도구와 스킬 패키지의 원본, 링크, 승인 revision을 관리한다. 현재 `toolbox audit --json`은 로컬 원본과 링크를 확인하고, `scripts/check_versions.py check`는 Git 원격 `HEAD`와 `versions.lock.json`을 비교한다. 주간 GitHub Actions는 차이를 issue로 보고하며, 수동 workflow는 모든 lockfile 변경을 PR 하나로 묶는다.

2026년 7월 12일 기준 독립 원격 13개 중 11개가 승인 revision과 같았다. `lazycodex`와 `stablyai-orca`에는 새 revision이 있었다. 로컬 원본과 runtime link는 정상이었고, 기존 단위 테스트 19개와 JSON 구문 검증도 통과했다.

이번 작업은 Release와 tag를 먼저 확인하고, 안정 업데이트마다 PR을 따로 만드는 기능을 기존 Toolbox에 추가한다.

## 확정한 정책

- 비활성화하지 않은 모든 외부 도구를 점검한다.
- 실제 runtime link나 binary가 연결된 도구만 업데이트 PR 대상으로 삼는다.
- GitHub Release 또는 tag를 먼저 확인한다. 둘 다 쓰지 않는 저장소만 원격 `HEAD`를 비교한다.
- CLI의 `--version` 계열 명령은 로컬 설치 확인과 업데이트 후 검증에 쓴다.
- 시험판, beta, rc는 보고서에 남기되 PR을 만들지 않는다.
- 자동화 범위는 새 버전 탐지와 도구별 PR 생성까지다. 자동 merge와 로컬 설치 변경은 금지한다.
- 매주 일요일 04:00 KST에 실행한다. GitHub Actions cron은 `0 19 * * 6`이다.
- 여러 업데이트가 발견되면 도구마다 브랜치와 PR을 하나씩 만든다.

직접 만든 스킬은 `developer/skills/SKILL_VERSION_INDEX.json`의 기존 책임으로 남긴다. 런타임이 소유하는 plugin cache도 Toolbox가 직접 수정하지 않는다. Renovate와 Dependabot은 이 기능의 주 실행기로 도입하지 않는다.

## 데이터 구조

### Registry

`registry.json`의 각 독립 원본에 다음 정책을 선언한다.

- `version_policy.kind`: `github-release`, `github-tag`, `git-head` 중 하나
- `version_policy.tag_pattern`: 안정 tag 허용 패턴
- `version_policy.version_scheme`: tag 비교 방식, 이번 범위에서는 `semver`만 지원
- `version_policy.include_prerelease_report`: 시험판 보고 여부, 기본값 `true`
- `update_strategy.kind`: `git-checkout`, `source-linked`, `official-installer` 중 하나
- `verification.version_command`: 로컬 CLI 버전 확인 명령
- `verification.smoke_command`: 업데이트 뒤 기본 동작 확인 명령

`source.managed_by`가 있는 항목은 상위 원본 정책을 따른다. 별도 조회나 PR을 만들지 않는다.

### 승인 버전

`versions.lock.json`은 원본마다 `url`, 사람이 읽는 `version`, 설치할 정확한 `revision`, 실제 확인 방식인 `source_kind`를 기록한다. 보고에는 표시 버전을 쓰고 로컬 업데이트에는 고정 revision을 쓴다. PR 검토 중 원격 `HEAD`가 움직여도 승인하지 않은 코드는 설치하지 않는다.

### 활성 상태

GitHub Actions는 로컬 Mac의 상태를 볼 수 없다. 새 `toolbox snapshot-active` 명령이 `toolbox audit --json` 결과로 `active-tools.lock.json`을 만든다. 이 파일에는 schema version, 생성 시각, registry 내용의 digest, 활성 도구 이름만 넣는다. 로컬 경로, 사용자 이름, CLI 출력은 기록하지 않는다.

CI는 전체 관리 범위를 점검하되 활성 상태 파일에 있는 도구만 PR 후보로 삼는다. 스냅샷에 없는 도구는 `inactive`로 보고한다. 스냅샷이 없거나 schema가 맞지 않거나 registry digest가 다르면 PR 생성을 중단한다. 생성 시각은 운영 참고 정보이며 오래됐다는 이유만으로 자동화를 막지 않는다.

## 버전 확인 모듈

새 `scripts/version_resolver.py`는 원격 조회와 버전 판정만 맡는다. 네트워크와 명령 실행 경계를 주입할 수 있게 만들어 단위 테스트가 실제 GitHub 상태에 의존하지 않도록 한다.

- `github-release`: GitHub REST API의 published Release에서 draft를 제외하고 `prerelease=false`인 최신 항목을 안정 버전으로 고른다. 시험판 목록은 따로 보존한다.
- `github-tag`: Repository Tags API에서 tag를 읽고 `tag_pattern`에 맞는 안정 tag를 SemVer로 비교한다. `-alpha`, `-beta`, `-rc` 표식은 안정 후보에서 제외한다. SemVer로 해석할 수 없는 저장소는 `git-head` 정책을 쓴다.
- `git-head`: `git ls-remote <url> HEAD`로 revision을 확인한다.

GitHub 공식 문서에 따르면 Release와 일반 Git tag는 서로 다른 API로 조회한다. Release 조회 결과가 비었다는 이유로 tag나 `HEAD`로 자동 전환하지 않는다. 확인 방식은 저장소마다 registry에 명시한다. Release와 tag가 가리키는 ref는 고정 commit SHA로 해석하며, annotated tag는 commit에 닿을 때까지 tag object를 따라간다.

기존 `scripts/check_versions.py`는 registry, 활성 상태, lockfile을 읽고 resolver 결과를 합쳐 보고서를 만든다. resolver는 조회와 판정을, 기존 스크립트는 상태 집계와 출력을 담당한다.

도구별 상태는 `current`, `update`, `prerelease-only`, `inactive`, `unsupported`, `error` 중 하나다. 한 도구의 오류가 다른 도구의 결과를 없애서는 안 된다. Release API가 실패해도 `HEAD`를 안정 버전으로 간주하지 않는다.

## GitHub Actions

`weekly-version-audit.yml`은 다음 순서로 실행한다.

1. registry와 두 lockfile의 schema 검증
2. 전체 독립 원본의 최신 안정 버전과 시험판 조회
3. Markdown, JSON 보고서 생성과 artifact 업로드
4. `update` 상태만 matrix job으로 전달
5. 도구별 lockfile patch, 브랜치, PR 생성 또는 기존 PR 갱신
6. 오류와 시험판을 주간 issue에 기록

브랜치는 `automation/update-<tool>-<version>` 형식을 쓴다. 같은 도구와 버전의 열린 PR 또는 같은 head branch가 있으면 새 PR을 만들지 않는다. 각 PR은 `versions.lock.json`의 해당 도구 한 항목만 바꾼다. 본문에는 이전 버전, 새 버전, 확인 방식, Release나 비교 링크, 시험판 제외 결과, 로컬 반영 명령, 검증 명령을 넣는다.

기존 `refresh-version-lock.yml`은 수동 재점검과 선택한 도구의 PR 재생성 용도로 좁힌다. 전체 lockfile을 한 PR에서 갱신하는 동작은 제거한다. PR 생성 실패를 main 직접 push나 lockfile 일괄 갱신으로 우회하지 않는다.

## 로컬 업데이트

PR 병합 뒤 `toolbox update <tool>`은 다음 순서로 승인 버전을 반영한다.

1. registry와 승인 lockfile 확인
2. checkout, runtime link, binary 상태 확인
3. dirty checkout이면 변경 파일을 보고하고 중단
4. 승인 revision을 같은 파일시스템의 staging에 준비
5. 도구별 사전 검증
6. `update_strategy`에 따라 원본 또는 공식 installer 갱신
7. runtime link와 binary target 재감사
8. CLI 버전 확인과 smoke test
9. 실패하면 Toolbox가 바꾼 범위만 이전 revision으로 복구

`git-checkout`은 clean checkout을 승인 revision으로 전환한다. `source-linked`는 전환 뒤 SSOT와 runtime link를 확인한다. `official-installer`는 registry에 선언한 공식 installer를 실행하고 설치 결과를 검증한다. `managed_by` 항목은 상위 원본 처리 결과를 따른다. Plugin cache는 직접 편집하거나 복구 원본으로 쓰지 않는다.

## 테스트 우선 개발

구현은 실패하는 테스트를 먼저 추가한 뒤 최소 코드로 통과시킨다. 기존 테스트 19개를 회귀 기준으로 유지한다.

Resolver 테스트는 정식 Release 우선순위, draft 제외, 시험판 분리, 안정 tag 패턴, annotated와 lightweight tag의 commit SHA 해석, `git-head`, Release 오류 시 대체 금지를 확인한다.

비교와 계획 테스트는 `current`, `update`, `prerelease-only`, `inactive` 판정, `managed_by` 중복 제거, 부분 오류 보존, 도구별 독립 patch, 반복 실행의 동일 branch key를 확인한다.

로컬 업데이트 테스트는 dirty checkout 중단, 승인 revision 고정, runtime link 확인, CLI 또는 smoke test 실패 복구, 비활성 도구 건너뛰기를 다룬다.

Workflow 검증은 cron `0 19 * * 6`, 최소 권한, 도구별 lockfile 한 항목 변경, 시험판과 오류의 PR 제외, 자동 merge 금지, 기존 PR 중복 방지를 확인한다.

## 오류 처리

- GitHub API는 workflow가 발급한 `GITHUB_TOKEN`을 쓰고 토큰 값을 출력하지 않는다.
- API rate limit, 인증 실패, 저장소 없음, timeout을 구분해 기록한다.
- 일부 조회가 실패해도 확인한 결과와 보고서를 보존한다.
- 없거나 잘못됐거나 현재 registry digest와 다른 활성 상태 스냅샷은 PR 생성만 막는다.
- 로컬 업데이트 실패는 Toolbox가 만든 변경만 되돌린다. 기존 사용자 변경은 건드리지 않는다.

## 완료 기준

- 기존 테스트 19개와 새 테스트가 모두 통과한다.
- registry와 두 lockfile의 schema, JSON 검증이 통과한다.
- 독립 원격 13개를 읽기 전용으로 확인한다.
- `lazycodex`, `stablyai-orca`가 서로 다른 dry-run PR 계획으로 생성된다.
- 시험판은 보고서에만 있고 PR 계획에는 없다.
- 같은 입력으로 다시 실행해도 중복 PR 계획이 생기지 않는다.
- 원격 하나가 실패해도 다른 도구의 결과와 PR 계획은 유지된다.
- CI는 로컬 checkout, runtime link, plugin cache를 바꾸지 않는다.
- 로컬 업데이트는 승인 revision만 설치하고 dirty checkout에서는 중단한다.
- 업데이트 뒤 CLI 버전과 smoke test 결과가 보고된다.
- workflow와 문서의 일정이 매주 일요일 04:00 KST, cron `0 19 * * 6`으로 일치한다.

## 참고 자료

- [GitHub REST API: Releases](https://docs.github.com/en/rest/releases/releases)
- [GitHub REST API: Repository tags](https://docs.github.com/en/rest/repos/repos#list-repository-tags)
