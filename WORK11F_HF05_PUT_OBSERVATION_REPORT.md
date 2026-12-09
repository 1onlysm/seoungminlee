# WORK 11-F HF05 — NVDA PUT 관측 증거 보고서

## 판단

저장소의 파서 계약은 만기/행사가 행 하나에 CALL·PUT 관측 필드를 나란히 보존합니다. `c_Volume`/`c_Openinterest`는 CALL, `p_Volume`/`p_Openinterest`는 PUT 측으로 별도 처리됩니다. 다만 이는 **소스 계약**입니다. HF03 실응답 진단에서 이 네 메트릭 필드가 캡처되지 않았고 원문 응답도 보존되지 않아, 실제 NVDA PUT Volume/OI가 수신됐는지는 확인할 수 없습니다.

## 보존 증거

- HF04 최종 소스: [`aaf63c38f783e2a2b0a106779b56d783539532a1`](https://github.com/1onlysm/seoungminlee/commit/aaf63c38f783e2a2b0a106779b56d783539532a1). 최종 tree에는 `options_collector/`, `work11f/`, `tests/`, workflow가 있습니다.
- WORK 04-R 파서 계약: [`options_collector/parser.py`](https://github.com/1onlysm/seoungminlee/blob/42b75561985e7bb66ab582c62904768ea24f3b56/options_collector/parser.py#L43-L76)는 만기 그룹 아래 strike 행을 복사하여 보존합니다. snapshot [`snapshot.py`](https://github.com/1onlysm/seoungminlee/blob/42b75561985e7bb66ab582c62904768ea24f3b56/options_collector/snapshot.py#L41-L45)와 quality [`quality.py`](https://github.com/1onlysm/seoungminlee/blob/42b75561985e7bb66ab582c62904768ea24f3b56/options_collector/quality.py#L38-L62)는 네 side metric을 분리해 기록·계산합니다.
- HF03 live 진단(run 48259900726): 진단 SHA-256 `3db55346115dea543e9aaba4e1f79affb447daf3b4644c6e3f5b963f4eeaa40e` 일치. HTTP/API 상태는 200이지만 root ticker 필드는 없고 `totalRecord`만 있어 범위 완전성은 불명입니다. 2,390 strike-bearing 행에서 `c_Option`, `p_Option`은 null로 기록됐으며, `drillDownURL`은 CALL 경로 2,390개, PUT 경로 0개였습니다. 네 Volume/OI 필드는 진단에 **기록되지 않았습니다**.
- `tests/fixtures/synthetic_chain.json`은 이름과 테스트 용도대로 합성 fixture이며 SPY 예시입니다. 실제 NVDA 자료로 승격하지 않았습니다. `options_collector/historical_evidence.json`은 과거 API 접근 요약만 보유하고 `raw_responses_included=false`입니다.
- 과거 Actions 결과물에는 응답 크기/hash, 로그, 진단은 있으나 복구 가능한 NVDA raw chain body나 CSV가 없습니다.

## 상태 구분

| 항목 | 증거 상태 |
|---|---|
| `c_Volume` | `FIELD_NOT_CAPTURED` |
| `p_Volume` | `FIELD_NOT_CAPTURED` |
| `c_Openinterest` | `FIELD_NOT_CAPTURED` |
| `p_Openinterest` | `FIELD_NOT_CAPTURED` |
| CALL/PUT 소스 매핑 | 소스 코드에서 확인 |
| NVDA PUT live 관측 | 확인 불가 |
| NVDA ticker provenance | 응답 필드 미확인 |
| pagination 완전성 | 확인 불가 |
| full NVDA CSV | 준비되지 않음 |

`FIELD_NOT_CAPTURED`는 `FIELD_ABSENT`나 `FIELD_NULL`이 아닙니다. 따라서 PUT 관측이 없다고 단정하지도, 존재한다고 가정하지도 않습니다.

## 내부 분석 키

`(underlying_symbol, expiration, strike, option_side)`는 각 구성요소와 중복·조정계약 범위가 확인된 후에만 `INTERNAL_ANALYTICAL_ID`로 사용할 수 있습니다. 현재는 live ticker, side 값 및 pagination 증거가 빠져 있으므로 NVDA 데이터에 대한 사용 자격은 **NO**입니다. 이 키를 provider ID 또는 OCC 심볼로 표시해서는 안 됩니다.

## 다음 캡처에서 필요한 증거

별도 승인된 단일 NVDA 수집에서 원문 payload 대신 네 side-metric의 row별 존재/null/zero/형식 개수, strike·expiration 연계, ticker 출처, identity 경로와 pagination 범위, source timestamp/session-date/EOD 상태만 허용목록으로 기록해야 합니다. 진단 JSON을 원자적으로 저장·검증한 뒤 converter를 실행하고, 변환 실패와 무관하게 artifact를 업로드해야 합니다. 이 HF05에서는 API 호출을 하지 않았습니다.
