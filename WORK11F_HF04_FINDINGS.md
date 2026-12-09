# WORK 11-F HF04 — PUT 구조 조사 결과

## 결과

**WORK11F_HF04_PARTIAL** — WORK 04-R의 파서 계약은 CALL/PUT 짝행 구조를 명확히 사용하지만, HF03 진단은 원본 응답을 보존하지 않았고 `c_Volume`, `p_Volume`, `c_Openinterest`, `p_Openinterest`의 실제 NVDA 응답 필드 존재 여부를 캡처하지 않았습니다. 따라서 라이브 PUT 관측값과 완전한 CSV 변환 가능성은 확인되지 않았습니다. 이번 HF04에서는 시장 API를 호출하지 않았고 Android 코드는 수정하지 않았습니다.

## 실제 HF03 진단 아티팩트

Actions run [48259900726](https://github.com/1onlysm/seoungminlee/actions/runs/48259900726)의 artifact `WORK11F_HF03_NVDA_LIVE_SCHEMA_DIAGNOSTIC` (ID `16262501771`)를 내려받아 확인했습니다. ZIP SHA-256은 `3ee36999075aa93ff55b5a5a27e86e66ee83ca0200f350517a2a7c9d911e521f`; 그 안의 진단 JSON SHA-256은 `3db55346115dea543e9aaba4e1f79affb447daf3b4644c6e3f5b963f4eeaa40e`로, 지정된 값과 일치합니다.

진단은 `$.data.table.rows`에서 2,416개 객체, strike가 있는 2,390개 행 형태를 기록했습니다. 해당 2,390개에서 `c_Option`과 `p_Option`은 모두 null이었고, `drillDownURL`은 2,390개 문자열 중 인식된 경로가 CALL 2,390개, PUT 0개였습니다. 응답 티커 필드는 없고 `$.data.totalRecord`만 존재해 페이지 완전성은 확인되지 않았습니다. 세션 날짜 및 EOD도 확인되지 않았습니다.

진단에 `c_/p_` 거래량·미결제약정 필드의 라이브 존재 여부가 없으므로 “라이브 응답에 PUT이 0개”라고 결론 내릴 수 없습니다. 2,390은 계약 수가 아니라 strike를 가진 응답 행 수로 취급해야 합니다.

## 원본 파서의 구조

원본 WORK 04-R 커밋 `42b75561985e7bb66ab582c62904768ea24f3b56`의 [`options_collector/parser.py`](https://github.com/1onlysm/seoungminlee/blob/42b75561985e7bb66ab582c62904768ea24f3b56/options_collector/parser.py#L43-L76)는 각 strike 행을 `dict(source)`로 복사해 하나의 parsed row로 보존하고, 만기 그룹과 strike를 붙입니다. 즉 파서 모델은 **한 strike/만기 행 안에 CALL 및 PUT 측 데이터가 함께 있는 형태**입니다.

같은 커밋의 [`options_collector/snapshot.py`](https://github.com/1onlysm/seoungminlee/blob/42b75561985e7bb66ab582c62904768ea24f3b56/options_collector/snapshot.py#L7-L45)는 `call_option`, `put_option`, `c_volume`, `p_volume`, `c_openinterest`, `p_openinterest`를 같은 스냅샷 행에 기록합니다. [`options_collector/quality.py`](https://github.com/1onlysm/seoungminlee/blob/42b75561985e7bb66ab582c62904768ea24f3b56/options_collector/quality.py#L9-L62)는 네 개의 c/p 관측 필드를 parsed row 수를 분모로 각각 계산하고, 명시적 0과 누락을 별도 분류합니다. 이는 WORK 04-R의 짝행 데이터 계약을 증명하지만, 손실된 HF03 원본 응답의 실제 필드 값까지 증명하지는 않습니다.

## HF03 변환 실패 원인

HF03의 [`work11f/revalidate.py`](https://github.com/1onlysm/seoungminlee/blob/bfaa8b06187c33d0df45b4788506cbe01bffceac/work11f/revalidate.py#L126-L188)는 짝행 하나에서 CALL 레코드와 PUT 레코드를 각각 생성합니다. 식별자가 없으면 해당 side와 ticker·만기·strike가 모두 일치하는 `drillDownURL`만 fallback으로 허용합니다. 실응답 진단에서 확인된 URL 경로는 CALL 인코딩뿐이므로 그것을 PUT 식별자로 재사용할 수 없습니다. 그 결과 PUT은 `CONTRACT_IDENTITY_UNAVAILABLE:PUT`로 막혀야 하며, 현재까지 변환기가 이 기준을 지킨 것은 안전한 동작입니다.

`c_Option`과 `p_Option`은 파서가 만들어내는 값이 아니라 source row에서 그대로 보존하는 필드입니다. `drillDownURL` 역시 행의 CALL route로 확인되며 PUT 식별자로 간주하지 않습니다.

## 분석용 복합 키 판단

`(요청 ticker, 만기, strike, side)`는 side별 분석 관측을 구분하는 **조건부 내부 analytical key**로는 쓸 수 있습니다. 다만 실제 해당 행의 `p_*` 관측값이 있고, 조정 계약/root 충돌이 없음을 확인해야 합니다. 이 키는 공급자가 제공한 계약 ID나 OCC 심볼이 아니며, HF04에서 기존 CSV의 식별자 의미를 바꾸거나 이를 이용해 CSV를 만들지 않았습니다.

## 오프라인 검증

81개 HF03 이전 테스트를 유지하고 paired-row 테스트 8개를 추가했습니다. **89/89 통과**, skip 0, 외부 요청 0입니다. 테스트는 paired row 확장, side별 값 분리, 만기별 키 구분, CALL route를 PUT에 재사용하지 않음, 누락/0 구분, duplicate 제거 감사 기록을 다룹니다. 모두 deterministic fixture 기반이며 HF03 raw payload 재현 테스트는 아닙니다.

테스트 리포트: [`WORK11F_HF04_OFFLINE_TEST_REPORT.json`](WORK11F_HF04_OFFLINE_TEST_REPORT.json)

## 다음 단계

새 API 요청 없이 진행할 수 있는 최선의 다음 조치는 WORK 04-R의 기존 raw snapshot artifact 또는 Nasdaq 응답 fixture에서 해당 NVDA strike 행의 허용된 네 필드 존재 여부와 PUT별 식별 필드를 확보하는 것입니다. HF03 진단 아티팩트만으로는 그것을 복구할 수 없습니다. 새 수집이 필요해지면 별도 승인 후, 원본을 저장하지 않으면서 c/p 필드 presence/type 및 side mapping만 허용목록으로 캡처해야 합니다.

## CI 실행 및 저장소 트리 복구

허용된 Actions 1회(run [48263287286](https://github.com/1onlysm/seoungminlee/actions/runs/48263287286))는 실패했습니다. 원인은 테스트 assertion이 아니라 첫 HF04 커밋의 tree가 HF03 원본 tree를 상속하지 않아 checkout에 `options_collector/`가 없었던 것입니다. 로그는 `Can't list 'options_collector'`와 `ModuleNotFoundError: No module named 'options_collector'`를 기록합니다. 아티팩트 업로드 단계는 완료됐습니다. 기준 tree를 복구한 후속 커밋은 로컬에서 89개 테스트를 통과했지만 Actions 재실행은 한도 때문에 하지 않았고, 따라서 최종 커밋의 CI 검증은 미완료입니다.
