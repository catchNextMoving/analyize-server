# 검색엔진 남은 작업

확정 정책과 계약은 기능별 문서에서 관리한다. 이 문서는 남은 작업과 유보 범위를 다룬다.

[현행 문서](INDEX_ko.md)

## 남은 작업

지원 표현을 확장하기 전에 대표 한국어·영어 요청으로 불필요한 로컬 의도 경고 발생률을 측정한다.

1. 대표 live market data로 fixed-window feature table을 생성하고 검증한다.
2. production 유사 dataset으로 응답 크기, latency, 후보 제외·보충 빈도, 검색 품질을 측정한다.
3. 추가 거래소, light theme, 저해상도·crop layout과 대표 비차트 사진·문서에 대한 로컬 이미지 검증/OCR/shape regression coverage를 확장하고 운영 반영 전에 비차트 통과율과 정상 차트의 이미지 교체 요청 비율을 측정한다.
4. price, candle, wick, volume, volatility 동작을 위한 ranking 품질 regression dataset을 구축한다.
5. 미래 feature, context schema, ranking, market data version의 명시적 migration 정책을 정한다.
6. 운영 이미지/provider/search latency가 동기 60초 budget에 더 이상 들어오지 않을 때만 내구성 있는 job flow를 도입한다.

7. 대상 환경의 공통 메트릭·로그 연결을 검증한 뒤 Spring/Python 분산 추적, 데이터 최신성, 이벤트 루프·DB 풀 포화와 실측 운영 알림 기준을 추가한다.


## 보류 범위

- `MULTI_SCALE` feature table과 API profile
- 현재 활성 L2 계약 외 새 distance metric
- Spring 소유 사용자, billing, chat, attachment, 최종 결과 상태의 직접 변경
- 자동화 테스트의 유료 provider 호출


## 추가로 측정할 품질 기준

라벨링한 실제 후보로 재정렬을 평가하고 무관한 결과 비율을 측정한다. 이미지 배치·색상·테마 fixture를 늘리고 정상 이미지 거절과 오인식 비율을 측정한다. Feature 생성 후 BTCUSDT 1h, GUAUSDT 1d 등 대표 쿼리의 시장 필터, 거리 순서와 거래량 동작을 확인한다. 이는 앞으로 수행할 수용 기준이며 측정된 운영 보장이 아니다.

[영문 문서](../../eng/search-engine/ROADMAP.md)
