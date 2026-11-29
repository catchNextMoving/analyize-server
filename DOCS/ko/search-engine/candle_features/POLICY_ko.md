# 캔들 특징 인코딩 정책

[문서 안내](../INDEX_ko.md) · [전체 처리 흐름](../PIPELINE_ko.md)

## Fixed Window Feature 생성

DB OHLCV source:

```text
OHLCV candles
-> four-channel feature points
-> fixed-window encoding
```

Image extracted source:

```text
Image candle structure points
-> fixed-window encoding
```

MVP embedding v1은 candle당 4개 값을 사용한다.

```text
price_level
signed_body_ratio
upper_wick_ratio
lower_wick_ratio
```

지원 window size:

```text
12
24
48
72
96
120
144
```

[지원 후보 데이터](../market_data/POLICY_ko.md)


## 인코딩 계약

`chart-window-v1`은 정규화한 log close, 방향 있는 몸통 비율, 윗꼬리 비율, 아랫꼬리 비율을 캔들마다 순서대로 배치한다. 차원은 `window_size * 4`다. 가장 가까운 지원 크기를 선택하며 거리가 같으면 작은 크기를 선택한다. 가격은 min-max 정규화하고 각 채널을 목표 길이로 재표본화한다. 거래량은 임베딩에 포함하지 않는다.

이미지 source의 가격 채널은 정확한 숫자 가격을 모를 수 있으므로 세로 좌표를 선형 정규화한다. 내부 image point의 선택적 `display_price_level`은 실측 표시 좌표 전용이며 embedding과 외부 checkpoint에는 포함하지 않는다. 4채널 차원과 `chart-window-v1` 직렬화는 유지한다.

DB OHLCV의 high-low가 양수일 때:

```text
price_level = log(close)
signed_body_ratio = (close - open) / (high - low)
upper_wick_ratio = (high - max(open, close)) / (high - low)
lower_wick_ratio = (min(open, close) - low) / (high - low)
```

인코딩 구현: [encoding.py](../../../../app/candle_features/encoding.py)

## 오프라인 구간 생성 간격

```text
window size -> stride
12 -> 4
24 -> 8
48 / 72 / 96 / 120 / 144 -> 12
```

[구간·버전 상수](../../../../app/candle_features/models.py)

[영문 문서](../../../eng/search-engine/candle_features/POLICY.md)
