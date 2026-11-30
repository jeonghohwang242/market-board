# 마켓 보드

공개 데이터로 매일 자동 갱신되는 주식 시장 정보 사이트예요.

- `build.py` — 데이터를 모아 계산하고 `docs/data/latest.json` 을 만들어요
- `docs/index.html` — 사이트 화면
- `config/sectors.json` — 업종 히트맵에 쓰는 업종과 종목코드 (직접 고칠 수 있어요)
- `config/events.json` — 직접 추가하는 일정
- `.github/workflows/update.yml` — 평일 자동 실행 설정

필요한 비밀값(Settings → Secrets and variables → Actions): `DATA_GO_KR_KEY`, `ECOS_KEY`, `FRED_KEY`(선택)

데이터 출처: 공공데이터포털(금융위원회), 한국은행 ECOS, FRED. 투자 권유가 아니에요.
