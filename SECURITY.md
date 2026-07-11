# Security Policy

- 토큰, SSH 키, 서비스 계정 값, webhook URL을 저장소에 커밋하지 않는다.
- GitHub Actions는 최소 권한의 `GITHUB_TOKEN`을 사용한다.
- 주간 버전 점검은 원격을 읽기만 한다.
- lockfile 변경은 PR로 제안하며 자동 merge하지 않는다.
- 외부 패키지의 설치 스크립트와 hook은 적용 전에 검토한다.
- 의존성 취약점은 원격 정본의 lockfile과 실제 사용 경로를 함께 확인한다.
