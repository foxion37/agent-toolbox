# Registry와 lockfile

## registry.json

`registry.json`은 외부 패키지의 관리 의도를 기록한다.

필수 항목:

- `name`: 안정된 패키지 식별자
- `source.type`: 현재는 `git`
- `source.url`: 원격 정본
- `source.checkout`: 로컬 checkout
- `manager`: 설치와 업데이트 책임자
- `adapter`: 런타임 연결 방식
- `disposition`: 유지, 선별 유지, 비활성화 등의 상태
- `selected_skills`: 노출할 스킬
- `runtime_links`: 추가 외부 스킬 런타임 링크
- `binaries`: 안정된 실행 경로

`runtime_links`의 target은 해당 도구 `selected_skills`의 canonical `skill_ssot_root/<tool>/<skill>` 링크와 정확히 일치해야 한다. source checkout, 다른 도구의 SSOT, 패키지 루트, 임의 하위 경로를 가리키면 `audit`가 문제로 보고하고 `reconcile`이 적용 전 중단한다. 실행 파일은 `binaries`로 등록한다.

`source.managed_by`가 있으면 다른 항목이 같은 원본을 관리한다는 뜻이다. 이 항목은 별도 clone이나 version lock을 만들지 않는다.

## versions.lock.json

lockfile은 마지막으로 승인한 원격 revision을 기록한다. 자동화가 발견한 최신 버전을 곧바로 승인 revision으로 바꾸지 않는다.

```json
{
  "schema_version": 1,
  "sources": {
    "superpowers": {
      "url": "https://github.com/obra/superpowers.git",
      "revision": "<git sha>"
    }
  }
}
```

원격 revision이 lockfile과 다르면 update 후보이다. 원격 조회 실패는 update 후보가 아니라 확인 실패다.

## SKILL_VERSION_INDEX.json과의 관계

`developer/skills/SKILL_VERSION_INDEX.json`은 직접 만든 스킬과 로컬 연결 자산을 점검한다. 외부 패키지 목록은 toolbox registry를 참조하거나 toolbox에서 생성해야 한다.

두 파일에 같은 외부 원격을 수동으로 중복 관리하지 않는다.
