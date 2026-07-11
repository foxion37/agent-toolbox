# 운영 절차

## 새 외부 패키지

새 항목은 먼저 `registry.json`에 등록하고 staging에서 구조를 검증한다.

```bash
toolbox reconcile --profile native-first
toolbox reconcile --profile native-first --apply
toolbox doctor
```

## 버전 확인

```bash
python3 scripts/check_versions.py check
```

종료 코드:

- `0`: 승인 revision과 원격 revision이 같음
- `2`: 원격 조회 또는 registry 오류
- `3`: 새 revision 발견

## lockfile 갱신

```bash
python3 scripts/check_versions.py refresh
git diff -- versions.lock.json
```

변경 내용을 검토한 뒤 PR로 제출한다.

## 로컬 업데이트

```bash
toolbox update <tool>
toolbox reconcile --profile native-first --apply
toolbox doctor
```

## 복구

1. `registry.json`과 `versions.lock.json`을 checkout한다.
2. `toolbox reconcile` dry-run을 확인한다.
3. `--apply`로 원본과 링크를 복구한다.
4. 공식 installer가 필요한 플러그인을 다시 등록한다.
5. `toolbox doctor`와 도구별 smoke test를 실행한다.

런타임 캐시를 복구 원본으로 사용하지 않는다.
