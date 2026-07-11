# Agent Toolbox Rules

이 저장소는 외부 도구, 외부 스킬 패키지, 런타임 링크의 관리 정본이다.

## 경계

- 외부 원본 checkout은 `~/developer/tools/vendor/`에 둔다.
- 직접 만든 스킬 원본은 `~/developer/skills/mine/`에 둔다.
- `~/developer/skills/vendor-packages/`는 외부 원본을 가리키는 인덱스 링크다.
- 런타임 skills 폴더에는 활성 링크만 둔다. 정본이나 독립 복사본을 만들지 않는다.
- 플러그인 캐시는 런타임이 소유한다. 버전 정본이나 복구 원본으로 쓰지 않는다.

## 변경 규칙

- 외부 패키지는 `registry.json`에 먼저 등록한다.
- `reconcile`은 기본 dry-run을 유지한다.
- dirty checkout, origin 불일치, 중복 링크는 자동으로 덮어쓰지 않는다.
- 자동화는 기본적으로 읽기 전용이다. 버전 갱신은 PR로 제안하고 자동 merge하지 않는다.
- 토큰, SSH 키, 서비스 계정, 환경 변수 값은 문서나 lockfile에 기록하지 않는다.
- `~/developer/skills/SKILL_VERSION_INDEX.json`과 겹치는 외부 패키지 정보는 이 저장소를 정본으로 삼는다.

## 검증

```bash
python3 -m unittest discover -s tests -v
python3 -m json.tool registry.json >/dev/null
toolbox audit --json
toolbox doctor
```
