# ADR-005 조회수·반응 자동 집계: GitHub Actions 매일 1회, 읽기 전용 Graph API, 저장소에 CSV

- 상태: **채택** (2026-12-19)
- 결정자: 대표님(집계 도입 "조회수 자동 집계 붙이자", 2026-12-19 승인), 에이전트(기술 세부)
- 관련: ADR-002(페이지 토큰), ADR-004(릴스)

## 배경

게시물 조회수가 0에 가까운 상태가 이어졌고, 12/14부터 각 편에 릴스(share_to_feed=false)를 붙였다. 12/26에 "릴스 vs 카드뉴스 반응 비교"를 하려면 게시물별 수치가 날짜별로 쌓여 있어야 한다. 토큰은 GitHub Secret 에만 있어 로컬에서는 읽을 수 없다.

## 결정

| 항목 | 내용 |
|---|---|
| 실행 위치 | GitHub Actions `조회수 집계`(`.github/workflows/stats.yml`). 매일 21:07 KST(cron `7 12 * * *`) + 수동 실행 |
| 코드 | `scripts/stats.py`(표준 라이브러리만). 기존 `ig_api.py` 클라이언트에 읽기 전용 메서드(`account_stats`, `all_media`, `media_stat_fields`, `media_insights`) 추가 |
| 대상 게시물 | `GET /{ig-user-id}/media` 전체(페이지 넘김) ∪ `queue/*/posted.json` 의 캐러셀·릴스 media_id. 큐 밖 수동 게시물도 포함. slug 는 posted.json 으로 붙인다 |
| 지표(공식 문서 Instagram Media Insights, v27.0, 2026-12-19 확인) | 공통 `views, reach, saved, likes, comments, shares, total_interactions` / 카드뉴스(FEED) + `follows, profile_visits` / 릴스 + `ig_reels_avg_watch_time, ig_reels_video_view_total_time, reels_skip_rate`. `impressions`·`plays` 는 폐지돼 쓰지 않는다. 캐러셀 안의 개별 장은 인사이트가 없다 |
| 미지원 지표 처리 | 한 번에 요청 → 비일시 오류면 지표별로 다시 요청. 못 읽은 지표는 CSV `note` 에 남기고 나머지는 기록. 일시 오류(5xx 등)는 재시도 후 실행 실패 |
| 계정 | `GET /{ig-user-id}?fields=followers_count,follows_count,media_count`(instagram_basic) |
| 권한 | 인사이트는 `instagram_manage_insights` 필요. 시작할 때 `debug_token` 스코프를 확인해 없으면 인사이트 호출을 건너뛰고 `like_count`·`comments_count`·팔로워만 기록, 종료 코드 3 → "조회수 집계 실패" 이슈(라벨 `stats-failure`) |
| 기록 | `stats/media_daily.csv`(날짜 KST × 게시물 한 줄), `stats/account_daily.csv`(날짜 한 줄), `stats/summary.md`(게시물별 최신 표, 릴스 vs 카드뉴스 평균, 같은 편 짝 비교). 같은 날 다시 돌리면 그날 줄을 바꾼다 |
| 분리 | 게시와 다른 concurrency 그룹(`instagram-stats`). 게시 워크플로·큐 파일은 건드리지 않는다. 실패해도 게시에 영향 없음 |
| 안전 | GET 만 호출(테스트가 POST 를 금지). 토큰은 로그에 가린다(기존 redact) |

## 버린 대안

- **맥 launchd 에서 집계**: 토큰이 로컬에 없고, 맥이 꺼져 있으면 빠진다.
- **Actions 아티팩트·Gist·외부 시트에 저장**: 아티팩트는 90일 뒤 사라지고 비교가 번거롭다. 시트·DB 는 계정·키가 하나 더 늘어난다. 저장소 CSV 는 diff·이력이 남고 에이전트가 바로 읽는다.
- **계정 인사이트(`/{ig-user-id}/insights`) 전체 수집**: 지금 질문(게시물별, 릴스 vs 카드뉴스)에 필요 없다. 팔로워 수만 기본 필드로 읽는다.
- **외부 분석 도구(유료 SaaS)**: 비용·가입이 필요하고 범위에 비해 크다.

## 결과·주의

- **저장소가 공개(PUBLIC)라 stats/ 수치(조회·도달·팔로워)도 공개된다.** 개인 정보(다른 사용자 이름·댓글 내용)는 저장하지 않고 숫자만 저장한다. 공개가 싫으면 저장소를 비공개로 바꾸는 대신 GitHub Pages(이미지 공개 주소)를 다른 방식으로 바꿔야 하므로 별도 결정이 필요하다.
- 매일 커밋 1개가 생기고 Pages 재배포가 한 번 돈다(무료 한도 안).
- 인사이트는 최대 48시간 늦게 반영된다. summary 에 적어 둔다.
- `views`·`total_interactions` 는 문서상 "개발 중" 지표라 정의가 바뀔 수 있다. 바뀌면 `stats.py` 의 지표 목록만 고친다.
