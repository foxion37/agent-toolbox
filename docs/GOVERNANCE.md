# 도구와 스킬 관리 규칙

## 목적

이 문서는 외부 도구, 외부 스킬 패키지, 직접 만든 스킬, 런타임 플러그인과 캐시의 관리 위치를 정한다. 목표는 원본이 여러 런타임에 흩어지지 않게 하고, 업데이트와 복구 경로를 한곳에서 확인할 수 있게 만드는 것이다.

## 저장 위치

| 대상 | 정본 또는 역할 | 위치 |
|---|---|---|
| 외부 도구와 외부 스킬 패키지 | 로컬 정본 | `~/developer/tools/vendor/<package>` |
| 직접 만든 스킬 | 작성 정본 | `~/developer/skills/mine/<skill>` |
| 외부 스킬 인덱스 | 안정된 이름의 링크 계층 | `~/developer/skills/vendor-packages/<package>/<skill>` |
| 공용 런타임 스킬 | 활성 링크 | `~/.agents/skills/<skill>` |
| Codex 전용 스킬 | 활성 링크 | `~/.codex/skills/<skill>` |
| Claude 전용 스킬 | 활성 링크 | `~/.claude/skills/<skill>` |
| 플러그인 캐시 | 런타임 생성물 | 각 런타임의 cache 디렉터리 |

런타임 폴더와 플러그인 캐시는 정본이 아니다. 프로그램을 다시 설치하거나 캐시를 지워도 `tools/vendor`, `skills/mine`, registry와 lockfile로 복구할 수 있어야 한다.

## 설치 규칙

### 외부 패키지

1. 원격 URL, 라이선스, 실제 `SKILL.md` 위치를 확인한다.
2. `tools/.toolbox-staging/<timestamp>`에서 먼저 검증한다.
3. `registry.json`에 원격, checkout, adapter, 노출할 스킬, 런타임 링크를 등록한다.
4. `toolbox reconcile --profile native-first`로 변경 계획을 확인한다.
5. `--apply`로 원본과 링크를 배치한다.
6. `toolbox doctor`와 실제 런타임 smoke test를 실행한다.

`npx skills add -g`, 런타임 폴더 직접 복사, 특정 캐시 버전을 가리키는 실행 링크는 일반 설치 경로로 사용하지 않는다.

### 직접 만든 스킬

직접 만든 스킬은 `skill-add <dir> --mine`으로 `developer/skills/mine`에 넣는다. 외부 원격 패키지를 `mine`에 넣지 않는다.

### 플러그인

플러그인은 각 런타임의 공식 installer로 등록한다. 로컬 원본을 지원하면 `tools/vendor`의 checkout을 marketplace나 plugin source로 등록한다. 캐시는 런타임이 다시 만들 수 있는 결과물로 취급한다.

## 업데이트 규칙

- 원격 조회와 상태 보고는 자동으로 실행할 수 있다.
- dirty checkout은 자동 업데이트하지 않는다.
- 원격 HEAD 변경은 issue 또는 PR로 제안한다.
- lockfile 갱신 PR은 사람이 검토한 뒤 merge한다.
- 로컬 설치 업데이트는 `toolbox update <tool>`과 `toolbox reconcile`로 실행한다.
- 프로젝트 내부 `.omo`, 사용자 데이터, 런타임 상태 원장은 외부 패키지 업데이트와 함께 삭제하지 않는다.

## 삭제와 비활성화

삭제보다 비활성화를 우선한다.

- 비활성화: 정본은 유지하고 런타임 링크나 plugin enabled 상태만 끈다.
- 격리: 원본은 유지하되 기본 load profile에서 제외한다.
- 삭제: 원격 정본과 복구 경로가 확인되고 사용하지 않는다는 판단이 끝난 뒤 실행한다.

모델의 기본 능력과 겹친다는 이유만으로 실행 규칙, 상태 원장, hook, 실제 adapter를 제거하지 않는다.

## 스킬 로딩

스킬 본문은 호출될 때 읽히지만, 이름과 설명은 자동 선택용 색인에 들어간다. 같은 스킬을 `~/.agents/skills`와 `~/.codex/skills`에 동시에 노출하면 중복 색인이 생길 수 있다.

- 공용 스킬은 한 공용 발견 경로에만 노출한다.
- 런타임 전용 스킬만 전용 폴더에 둔다.
- 자주 쓰지 않는 대형 묶음은 profile로 비활성화한다.
- `core`, `design`, `engineering`, `office`, `business`, `research`처럼 목적별 활성 집합을 사용한다.
- source checkout과 인덱스는 항상 보존하고, profile은 런타임 링크만 바꾼다.

## 비밀 정보

registry, lockfile, workflow와 보고서에는 토큰, SSH 키, 서비스 계정 값, webhook URL을 기록하지 않는다. GitHub Actions는 repository secret 또는 GitHub가 발급한 `GITHUB_TOKEN`만 사용한다.

## 책임 경계

- `toolbox/registry.json`: 외부 패키지와 외부 도구의 정본 registry
- `toolbox/versions.lock.json`: 마지막으로 승인한 원격 revision
- `developer/skills/SKILL_VERSION_INDEX.json`: 직접 만든 스킬과 로컬 연결 자산의 점검 인덱스
- 런타임 설정: 활성 상태와 캐시

같은 외부 패키지의 원격 URL과 version policy를 두 registry에서 따로 수정하지 않는다.
