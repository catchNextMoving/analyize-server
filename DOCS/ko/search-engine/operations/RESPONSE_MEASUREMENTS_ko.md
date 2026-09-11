# 응답 크기 관찰 기록

2026-08-23 인메모리 fixture의 compact UTF-8 JSON 측정값은 다음과 같다.

| 응답 | 직렬화 크기 | 실제 결과 수 |
|---|---:|---:|
| `/input-pattern` 평균/최대 | 7,270 / 7,270 bytes | - |
| `/results`, limit 10 | 5,695 bytes | 10 |
| `/results`, limit 20 | 11,123 bytes | 20 |
| `/results`, limit 30 | 13,293 bytes | 24 |

이 값은 fixture 측정치이며 운영 데이터의 절대 최대값이 아니다. 임의 크기 제한은 아직 두지 않으며 운영 관측 후 상한을 정한다.

[영문 문서](../../../eng/search-engine/operations/RESPONSE_MEASUREMENTS.md)
