# 릴스 배경음악 기록 (곡·라이선스)

- 결정: 대표님 2026-12-12 — 저작권 무료 음악을 영상 파일에 직접 넣고 자동 게시는 그대로 둔다 (ADR-004 §4)
- 조사·다운로드: 에이전트, 2026-12-12
- 규칙: **이 표에 없는 곡은 릴스에 넣지 않는다.** 새 곡은 라이선스 페이지를 직접 열어 확인한 뒤 이 표에 먼저 적는다.

## 라이선스 (2026-12-12 원문 직접 확인)

**Mixkit Stock Music Free License** — https://mixkit.co/license/#musicFree
(본문은 `https://mixkit.co/license/modal/musicFree` 에서 내려받아 읽었다. 이용약관: https://mixkit.co/terms/)

원문 핵심(그대로 옮김):

> Items under the Mixkit Stock Music Free License can be used in your commercial and non-commercial projects for free.
> You're permitted to download, copy, modify, distribute and publicly perform the Music Items on any web or social media platform, including internet-based video on demand services, podcasts and advertisements.
> You're not allowed to use them in CDs or DVDs, video games or tv or radio broadcast. You're also not allowed to remix them (or incorporate in a music-only track), claim them as your own or register them on any rights management service.
> \* If you receive a claim, please forward the details to team@mixkit.co for assistance.

허용 목록: Podcasts / **Social Media video posts** / Online marketing ads / Educational Purposes / YouTube videos\*
금지 목록: CDs & DVDs / TV & Radio Broadcasts / Video Games

우리 용도에 대한 판단:

| 항목 | 판단 | 근거 |
|---|---|---|
| 상업적 이용 | 가능 | "commercial and non-commercial projects" |
| 인스타 릴스 | 가능 | "Social Media video posts", "any web or social media platform" |
| 출처 표기 | **필요 없음** | 라이선스·이용약관 어디에도 표기 의무 조항 없음. Mixkit 사이트 설명도 "without attribution" |
| 영상에 넣기(자르기·페이드·음량) | 가능 | "modify" 허용. 음악만 있는 트랙으로 만들거나 리믹스하는 것은 금지 → 우리는 카드 영상의 배경으로만 쓴다 |
| Content ID | **우리가 등록하면 안 됨**("register them on any rights management service" 금지). 곡이 제3자에게 Content ID·Rights Manager 로 등록되어 있지 않다는 **명시적 보증 문구는 없다**. 대신 클레임을 받으면 team@mixkit.co 로 보내라는 안내가 있다(YouTube 항목 각주) | 원문 위 인용 |
| 곡 파일만 따로 배포 | 금지 | 이용약관 9조(Item 을 재판매·재배포·재고처럼 제공 금지). 그래서 곡 파일은 git·GitHub Pages 에 올리지 않는다(`local/music/`, gitignore) |

## 후보 곡 (모두 Mixkit, 보컬 없음으로 분류된 기악곡)

| 샘플 | 분위기 | 제목 | 작곡가 | 길이 | 쓴 구간 | 곡 정보 페이지 | 다운로드 원본 |
|---|---|---|---|---|---|---|---|
| a | 차분한 피아노 | Piano Reflections | Ahjay Stelino | 3:19 | 0~16.5초 | https://mixkit.co/free-stock-music/instrument/piano/ (id 22) | https://assets.mixkit.co/music/22/22.mp3 |
| b | 잔잔한 로파이 | Sweet September | Arulo | 1:39 | 12~28.5초(비트가 들어온 뒤) | https://mixkit.co/free-stock-music/lo-fi-beats/ (id 282) | https://assets.mixkit.co/music/282/282.mp3 |
| c | 가벼운 어쿠스틱 | Chillax | Francisco Alvear | 2:24 | 40~56.5초(앞 40초는 긴 페이드인) | https://mixkit.co/free-stock-music/instrument/acoustic-guitar/ (id 655) | https://assets.mixkit.co/music/655/655.mp3 |

- **곡별 개별 페이지가 없다.** Mixkit 음악은 목록 페이지에서 미리듣기·다운로드한다(`/free-stock-music/<이름>-<id>/` 주소는 검색 페이지로 넘어간다). 위 "곡 정보 페이지"는 그 곡이 실린 목록이고, 각 목록 페이지의 구조화 데이터(JSON-LD)에 곡마다 `"license": "https://mixkit.co/license/#musicFree"`, `"copyrightNotice": "Mixkit Stock Music Free License"` 가 적혀 있는 것을 확인했다. 다운로드 버튼(`/free-stock-music/download/<id>/`)이 가리키는 파일이 위 다운로드 원본과 같다.
- 사이트 분류(태그):
  - a Piano Reflections — Corporate Music, Reflective, Melancholic, Bass, Drums, Love, **Instrumental** / "Piano"·"Calm" 목록에 실림
  - b Sweet September — Hip Hop, Chillout, Relaxed, **Calm**, Bass, Drums, Melodic, Relaxation / "Lo-fi beats"·"Calm" 목록에 실림
  - c Chillax — New Age, Meditative, Reflective, Relaxation, Slow / "Acoustic guitar"·"Calm" 목록에 실림
- **보컬 여부:** 세 곡 모두 사이트 태그에 보컬 표시가 없고, a 는 "Instrumental" 로 명시되어 있다. 다만 Mixkit 에는 보컬 전용 분류가 없어 b·c 는 메타데이터로 "보컬 없음"을 확정할 수 없다. 에이전트는 소리를 들을 수 없으므로 **대표님 청취 확인이 필요하다**(샘플 b 는 로파이 힙합이라 짧은 목소리 샘플이 섞였을 가능성을 특히 확인).

### 받은 파일 (신뢰하지 않는 데이터, git 제외)

`publisher/local/music/` (gitignore 의 `local/`). ffmpeg 입력으로만 쓴다(`file:` 프로토콜 고정, `protocol_whitelist=file`, 메타데이터·표지 그림은 버림).

| 파일 | 크기 | 형식 | sha256 |
|---|---|---|---|
| mixkit-22.mp3 | 6,365,591 B | MP3 256kbps 44.1kHz 스테레오 | 7d58c4255d91f58e29e61520b6011cabd5a54b3e89b54646cebac9d37295bbec |
| mixkit-282.mp3 | 3,160,651 B | MP3 256kbps 44.1kHz 스테레오 | 6ad6db61c4c9018cb9dfc99ed5c3b72f3143d3a5db31920e4f1f6b01d2f1b4a1 |
| mixkit-655.mp3 | 4,610,088 B | MP3 256kbps 44.1kHz 조인트스테레오 | 06afab7e30716dd5e73f9f5caa498c986b31e0e2bd618136372d6a7d8148b611 |

다른 맥에서 다시 받을 때: 위 다운로드 원본 주소에서 받아 sha256 을 대조한다.

### 샘플 영상 (acquisition-1, 2026-12-12)

| 파일 | 곡 | 넣은 뒤 음량 |
|---|---|---|
| design/export/acquisition-1/reel-music-a.mp4 | Piano Reflections @0s | -17.1 LUFS, true peak -6.3 dBTP |
| design/export/acquisition-1/reel-music-b.mp4 | Sweet September @12s | -17.0 LUFS, true peak -4.0 dBTP |
| design/export/acquisition-1/reel-music-c.mp4 | Chillax @40s | -17.0 LUFS, true peak -1.6 dBTP |

만든 명령(publisher 폴더에서):

```
python3 scripts/make_reel.py --cards ../design/export/acquisition-1 --out ../design/export/acquisition-1/reel-music-a.mp4 --music local/music/mixkit-22.mp3
python3 scripts/make_reel.py --cards ../design/export/acquisition-1 --out ../design/export/acquisition-1/reel-music-b.mp4 --music local/music/mixkit-282.mp3 --music-start 12
python3 scripts/make_reel.py --cards ../design/export/acquisition-1 --out ../design/export/acquisition-1/reel-music-c.mp4 --music local/music/mixkit-655.mp3 --music-start 40
```

## 검토했지만 쓰지 않은 출처

| 출처 | 이유 |
|---|---|
| Pixabay Music (Pixabay Content License) | 라이선스 요약(https://pixabay.com/service/license-summary/)과 약관(https://pixabay.com/service/terms/)은 확인: 상업적 이용 가능, 표기 불필요, 단독 배포 금지. 그러나 약관에 Content ID 관련 조항이 없고, 사이트가 Cloudflare 확인으로 자동 접근(목록·다운로드)을 막아 곡별 페이지를 직접 열어 확인하고 받을 수 없었다. 확인 못 한 곡은 쓰지 않는다는 원칙에 따라 이번에는 제외 |

## 게시 뒤 주의

- 인스타가 저작권 알림을 띄우거나 음소거하면: 해당 곡을 이 표에서 "사용 중지"로 표시하고, Mixkit 안내대로 클레임 내용을 team@mixkit.co 로 보낸다(대표님 계정 메일로, 대표님 확인 후).
- 캡션에 곡 출처를 넣을 의무는 없다. 넣고 싶으면 콘텐츠 쪽 결정(`reel.caption`).
