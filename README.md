# Toolbox

외부 도구 원본, 런타임 스킬 링크, 안정된 실행 링크를 한 registry에서 관리한다.
원본은 `~/developer/tools/vendor`에 두고, 외부 스킬은
`~/developer/skills/vendor-packages`를 거쳐 런타임에 연결한다. Clone staging은
대상 원본과 같은 파일시스템에, 교체 전 backup은 `~/.local/share/toolbox`에 둔다.
Codex·Claude 플러그인 캐시는 런타임 소유다.

이 저장소는 외부 패키지의 설치 위치뿐 아니라 승인된 원격 revision과 자동화
규칙도 관리한다. 직접 만든 스킬은 `~/developer/skills/mine`이 정본이며,
`~/developer/skills/SKILL_VERSION_INDEX.json`은 로컬 자산 점검에만 사용한다.

## 문서

- [도구와 스킬 관리 규칙](docs/GOVERNANCE.md)
- [자동화 규칙](docs/AUTOMATION.md)
- [Registry와 lockfile](docs/REGISTRY.md)
- [운영 절차](docs/RUNBOOK.md)
- [보안 정책](SECURITY.md)

## Interface

```bash
toolbox audit [--json]
toolbox reconcile --profile native-first [--apply]
toolbox update <tool>
toolbox update --all
toolbox doctor
```

`reconcile`은 기본이 dry-run이다. `--apply`를 붙여야 clone, update, 링크 교체를
수행한다. 링크는 같은 디렉터리에서 원자적으로 교체한다. 일반 파일이나 폴더가 링크 자리를 차지하면 먼저
`~/.local/share/toolbox/backups/<timestamp>`로 옮긴다. dirty Git checkout은
덮어쓰지 않는다. 외부 스킬의 런타임 링크는 등록한 canonical SSOT skill을 정확히 가리켜야 한다.
source checkout, 다른 도구의 SSOT, 패키지 루트, 임의 하위 경로는 `audit`가 보고하고
`reconcile`은 적용 전 중단한다.

플러그인 설치·삭제는 각 런타임의 공식 installer가 담당한다. Toolbox는 그
원본과 결과 경로를 검사하며, 버전이 박힌 플러그인 cache 경로를 정본으로
취급하지 않는다.

## 설치

```bash
ln -s ~/developer/tools/toolbox/toolbox ~/.local/bin/toolbox
toolbox reconcile --profile native-first
toolbox reconcile --profile native-first --apply
toolbox doctor
```

## 버전 관리

`versions.lock.json`에는 마지막으로 승인한 원격 revision을 기록한다.

```bash
python3 scripts/check_versions.py check
python3 scripts/check_versions.py refresh
```

주간 GitHub Actions는 원격 HEAD를 읽기만 하고, 차이가 있으면 issue를 갱신한다.
lockfile 변경은 수동 workflow가 PR로 제안하며 자동 merge하지 않는다.
GitHub 공식 Action 자체의 새 버전은 Dependabot이 별도 PR로 제안한다.

## 테스트

```bash
python3 -m unittest discover -s tests -v
```
