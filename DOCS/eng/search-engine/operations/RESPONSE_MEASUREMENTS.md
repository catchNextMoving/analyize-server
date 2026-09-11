# Response Size Observations

Compact UTF-8 JSON measured on the in-memory fixture on 2026-08-23:

| Response | Serialized size | Actual results |
|---|---:|---:|
| `/input-pattern` average/max | 7,270 / 7,270 bytes | - |
| `/results`, limit 10 | 5,695 bytes | 10 |
| `/results`, limit 20 | 11,123 bytes | 20 |
| `/results`, limit 30 | 13,293 bytes | 24 |

These are fixture measurements, not universal production maxima. No arbitrary response-size cap is set yet; operational measurements should precede that decision.

[Korean counterpart](../../../ko/search-engine/operations/RESPONSE_MEASUREMENTS_ko.md)
