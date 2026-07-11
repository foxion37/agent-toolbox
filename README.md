# Toolbox

외부 도구 원본, 런타임 스킬 링크, 안정된 실행 링크를 한 registry에서 관리한다.
원본은 `~/developer/tools/vendor`에 두고, 외부 스킬은
`~/developer/skills/vendor-packages`를 거쳐 런타임에 연결한다. Clone staging은
대상 원본과 같은 파일시스템에, 교체 전 backup은 `~/.local/share/toolbox`에 둔다.
Codex·Claude 플러그인 캐시는 런타임 소유다.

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
덮어쓰지 않는다.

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

## 테스트

```bash
python3 -m unittest discover -s tests -v
```
