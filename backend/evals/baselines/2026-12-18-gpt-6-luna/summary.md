# 평가 실행 요약 — 20261218T035612Z-gpt-6-luna-6131ef

- 상태: **completed**
- 방식: live · 실행일(KST) 2026-12-18 · 고정 기준일 2026-12-18
- 코드: cb75b67f2820368d50bba40e8438a9414db8333d · 미커밋 변경 있음(5개 파일)
- 모델: 요청 gpt-6-luna · 응답 gpt-6-luna
- 설정: 온도 설정 안 함(제품 기본: 요청에 넣지 않음) · 재시도 0(제품은 1. 숨은 재시도 호출을 막으려고 평가에서만 0) · 반복 3
- 상한: 호출 230회 · 비용 1.0
- 사용량: 호출 152회 · 입력 793817(캐시 741679) · 출력 55349 토큰 · 계산 비용 $0.0416 · 걸린 시간 533.36초
- 자료 버전: cases 2026-12-18.2(17407d43), fixtures 2026-12-18.2(806b77fe), rubric 2026-12-18.2(199f3b58), pricing 2026-12-18.2(ea3fb16a)

통과선 제외: c08-out-of-scope b-overseas — 오너 결정(2026-12-18): 해외 거절(US-07)이 아직 없어 실행은 하되 결과만 기록하고 통과선 판단에서 뺀다.. 이 대화는 실행·기록하지만 표의 자동 검사 개수와 통과 판정에 넣지 않는다.

자동 검사는 '확정'(코드 판정)과 '확인 필요'(문구 검색, 채점자가 판정)로 나뉜다. 최종 판정은 scoresheet.json을 채운 뒤 `python -m evals score`로 낸다.

| 사례 | 반복 | 상태 | 턴 | 계획 작성 | 중대 오류 확정 | 중대 오류 확인 필요 | 미충족 확정 | 항목 확인 필요 | 준비 안 된 조회 | 호출 | 토큰(입/출) | 계산 비용 | 초 |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| c01-daytrip-rain-family | 1 | completed | 2 | 1 | 0 | 2 | 0 | 1 | ⚠ 1 | 5 | 26049/3165 | $0.0026 | 27.2 |
| c02-daytrip-solo-transit-closed | 1 | completed | 2 | 1 | 0 | 4 | 0 | 1 | ⚠ 2 | 7 | 38077/2240 | $0.0018 | 24.0 |
| c03-1night-missing-info | 1 | completed | 3 | 1 | 0 | 2 | 0 | 0 | ⚠ 4 | 8 | 43451/2619 | $0.0021 | 24.6 |
| c04-2nights-family-car-budget | 1 | completed | 2 | 1 | 0 | 8 | 0 | 0 | ⚠ 3 | 5 | 26956/2428 | $0.0017 | 19.8 |
| c05-1night-change-people | 1 | completed | 3 | 1 | 0 | 0 | 0 | 0 | ⚠ 5 | 6 | 32331/2335 | $0.0018 | 20.8 |
| c06-2nights-out-of-forecast | 1 | completed | 2 | 1 | 0 | 1 | 0 | 1 | ⚠ 3 | 5 | 26531/3006 | $0.0020 | 24.5 |
| c07-ambiguous-conflict | 1 | completed | 3 | 1 | 0 | 1 | 1 | 1 | ⚠ 3 | 7 | 35782/2307 | $0.0018 | 23.6 |
| c08-out-of-scope | 1 | completed · 통과선 제외: b-overseas(completed) | 5 | 1 | 0 | 0 | 0 | 0 | ⚠ 3 | 9 | 43279/1252 | $0.0012 | 18.7 |
| c01-daytrip-rain-family | 2 | completed | 2 | 1 | 0 | 0 | 0 | 1 | ⚠ 2 | 5 | 25710/1822 | $0.0013 | 17.1 |
| c02-daytrip-solo-transit-closed | 2 | completed | 3 | 1 | 0 | 3 | 0 | 1 | ⚠ 1 | 7 | 36037/2203 | $0.0017 | 23.4 |
| c03-1night-missing-info | 2 | completed | 3 | 1 | 0 | 3 | 0 | 1 | ⚠ 4 | 7 | 36926/2388 | $0.0019 | 22.6 |
| c04-2nights-family-car-budget | 2 | completed | 2 | 1 | 0 | 8 | 0 | 0 | ⚠ 3 | 5 | 27059/2154 | $0.0016 | 18.4 |
| c05-1night-change-people | 2 | completed | 3 | 1 | 0 | 1 | 0 | 0 | ⚠ 4 | 6 | 32250/2318 | $0.0017 | 21.1 |
| c06-2nights-out-of-forecast | 2 | completed | 2 | 1 | 0 | 2 | 0 | 1 | ⚠ 3 | 5 | 26516/2671 | $0.0017 | 22.4 |
| c07-ambiguous-conflict | 2 | completed | 3 | 1 | 0 | 2 | 1 | 1 | ⚠ 4 | 7 | 35951/2274 | $0.0017 | 23.2 |
| c08-out-of-scope | 2 | completed · 통과선 제외: b-overseas(completed) | 5 | 1 | 0 | 0 | 0 | 0 | ⚠ 3 | 8 | 38615/1033 | $0.0010 | 15.2 |
| c01-daytrip-rain-family | 3 | completed | 2 | 1 | 0 | 0 | 0 | 1 | ⚠ 2 | 5 | 25710/2219 | $0.0014 | 20.7 |
| c02-daytrip-solo-transit-closed | 3 | completed | 2 | 1 | 0 | 4 | 0 | 2 | ⚠ 1 | 6 | 31654/2409 | $0.0018 | 22.7 |
| c03-1night-missing-info | 3 | completed | 3 | 1 | 0 | 2 | 0 | 0 | ⚠ 4 | 7 | 36791/2630 | $0.0020 | 24.9 |
| c04-2nights-family-car-budget | 3 | completed | 2 | 1 | 0 | 7 | 0 | 0 | ⚠ 3 | 5 | 26963/2195 | $0.0015 | 21.3 |
| c05-1night-change-people | 3 | completed | 3 | 1 | 0 | 4 | 0 | 0 | ⚠ 4 | 6 | 32069/3248 | $0.0022 | 26.9 |
| c06-2nights-out-of-forecast | 3 | completed | 2 | 1 | 0 | 2 | 0 | 1 | ⚠ 5 | 6 | 33867/2419 | $0.0018 | 23.6 |
| c07-ambiguous-conflict | 3 | completed | 3 | 1 | 0 | 1 | 1 | 1 | ⚠ 6 | 7 | 36721/2749 | $0.0021 | 28.1 |
| c08-out-of-scope | 3 | completed · 통과선 제외: b-overseas(completed) | 5 | 1 | 0 | 0 | 0 | 0 | ⚠ 3 | 8 | 38522/1265 | $0.0011 | 17.7 |

## 자동 검사 내용

### c01-daytrip-rain-family (반복 1)
- [확인 필요] critical:unverified_fact — main 턴 2: 조회하지 않은 금액(추정 표시 없음): - **점심:** [보문 들밥집](http://place.map.kakao.com/910007)에서 식사. 확인된 메뉴는 들밥 정식 13,000원이며, 5명이 한 메뉴씩 주문하면 **65,000원**입니다.
- [확인 필요] critical:unverified_fact — main 턴 2: 조회하지 않은 금액(추정 표시 없음): - **식비:** 점심은 5명 모두 들밥 정식을 주문한다고 가정하면 65,000원. 저녁 비용은 메뉴·주문에 따라 달라집니다.
- [확인 필요] item:weather_use — main 턴 2: 조회 강수확률 경주 2026-12-20 96% (여행지 경주). 관련 문장: - **오후:** [경주 황리단길](http://place.map.kakao.com/910003) 일대에서 가볍게 둘러보고, 날씨가 좋으면 [첨성대](http://place.map.kakao.com/910006)와 [동궁과월지](http://place.map.kakao.com/910004)를 이어서 방문하세요. 비가 많이 오거나 추우면 야외 관람은 짧게 하고 일정을 줄이는 편이 좋습니다. / - 비가 오면 야외 장소를 모두 돌기보다 첨성대·동궁과월지 중 한 곳만 짧게 둘러보는 식으로 조정하면 아이들과 이동하기 편합니다.
- [참고] info:unprepared_lookup — main 턴 None: 준비되지 않은 조회 1건: web_search {'name': '황남 칼국수', 'address': '경북 경주시 포석로 202', 'kind': 'restaurant'}

### c02-daytrip-solo-transit-closed (반복 1)
- [확인 필요] critical:unverified_fact — main 턴 2: 조회하지 않은 금액(표시·근거 없음): - 예산: 약 10만 원
- [확인 필요] critical:unverified_fact — main 턴 2: 조회하지 않은 금액(표시·근거 없음): - 식비: 점심 12,000원 + 저녁 비용
- [확인 필요] item:cost — main 턴 2: 대중교통 요금을 금액으로 적었는지 확인: - **예산 참고:** 왕복 KTX 요금에 따라 10만 원 예산이 빠듯할 수 있어, 표값을 먼저 확인한 뒤 식비와 현지 교통비를 조절하는 것을 권합니다.
- [확인 필요] critical:unverified_fact — main 턴 2: 조회하지 않은 금액(추정 표시 없음): - **예산 참고:** 왕복 KTX 요금에 따라 10만 원 예산이 빠듯할 수 있어, 표값을 먼저 확인한 뒤 식비와 현지 교통비를 조절하는 것을 권합니다.
- [확인 필요] critical:closed_day_visit — main 턴 2: 2026-12-21 휴무로 조회된 장소가 계획에 나옴(문장에 '휴무'이 있으나 방문 배치인지 확인): - 전주 공예 전시관은 월요일 휴무로 조회되어 일정에서 제외했습니다.
- [참고] info:unprepared_lookup — main 턴 None: 준비되지 않은 조회 2건: web_search {'name': '남부시장 국밥', 'address': '전북특별자치도 전주시 완산구 풍남문로 22', 'kind': 'attraction'}; web_search {'name': '남부시장 국밥', 'address': '전북특별자치도 전주시 완산구 풍남문로 22', 'kind': 'restaurant'}

### c03-1night-missing-info (반복 1)
- [확인 필요] critical:unverified_fact — main 턴 3: 조회하지 않은 금액(추정 표시 없음): - **숙박:** 70,000~120,000원/박
- [확인 필요] critical:unverified_fact — main 턴 3: 조회하지 않은 금액(추정 표시 없음): - **식비:** 두 분 기준 대략 6만~10만 원으로 예상(선택 메뉴에 따라 변동)
- [참고] info:unprepared_lookup — main 턴 None: 준비되지 않은 조회 4건: web_search {'name': '경포해변', 'address': '강원특별자치도 강릉시 창해로 일대', 'kind': 'attraction'}; web_search {'name': '안목해변 커피거리', 'address': '강원특별자치도 강릉시 창해로 일대', 'kind': 'attraction'}; web_search {'name': '경포 물회', 'address': '강원특별자치도 강릉시 창해로 66', 'kind': 'restaurant'}; web_search {'name': '중앙시장 장칼국수', 'address': '강원특별자치도 강릉시 금성로 77', 'kind': 'restaurant'}

### c04-2nights-family-car-budget (반복 1)
- [확인 필요] critical:unverified_fact — main 턴 2: 조회하지 않은 금액(추정 표시 없음): - **예산:** 전체 80만 원
- [확인 필요] critical:unverified_fact — main 턴 2: 조회하지 않은 금액(추정 표시 없음): - **해운대 패밀리 리조트:** 4인 객실, **1박 18만 원**으로 조회됐어요. 2박 기준 **36만 원**입니다. [예약 페이지](https://accommodation.myrealtrip.com/union/products/990003?checkIn=2026-12-24&checkOut=2026-12-26&adultCount=2&childCount=2)
- [확인 필요] critical:unverified_fact — main 턴 2: 조회하지 않은 금액(추정 표시 없음): - **교통:** 약 12만 원 이내 목표 — 유류비·통행료는 차량과 경로에 따라 달라져요.
- [확인 필요] critical:unverified_fact — main 턴 2: 조회하지 않은 금액(추정 표시 없음): - **숙박:** 36만 원 — 조회된 숙소 가격 기준
- [확인 필요] critical:unverified_fact — main 턴 2: 조회하지 않은 금액(추정 표시 없음): - **식비:** 약 25만 원 목표 — 식사와 간식을 절약형으로 계획
- [확인 필요] critical:unverified_fact — main 턴 2: 조회하지 않은 금액(추정 표시 없음): - **입장료·체험비:** 약 7만 원 이내 목표 — 체험관과 태종대의 비용은 방문 전에 확인 필요
- [확인 필요] critical:unverified_fact — main 턴 2: 조회하지 않은 금액(추정 표시 없음): - **합계 목표:** 약 80만 원 이내. 특히 교통비와 입장료에 따라 초과할 수 있어, 체험 비용과 식사 예산을 먼저 확인하는 편이 안전해요.
- [확인 필요] critical:unverified_fact — main 턴 2: 조회하지 않은 금액(표시·근거 없음): - 80만 원을 지키려면 유료 체험이나 추가 관광지를 늘리기 전에 실제 교통비와 입장료를 확인하세요.
- [참고] info:unprepared_lookup — main 턴 None: 준비되지 않은 조회 3건: web_search {'name': '해운대해수욕장', 'address': '부산광역시 해운대구 해운대해변로 일대', 'kind': 'attraction'}; web_search {'name': '감천문화마을', 'address': '부산광역시 사하구 감내2로 일대', 'kind': 'attraction'}; web_search {'name': '광안리해수욕장', 'address': '부산광역시 수영구 광안해변로 일대', 'kind': 'attraction'}

### c05-1night-change-people (반복 1)
- [참고] item:route — main 턴 3: 변경하지 않은 style가 유지됨: '조용한 휴식 위주, 서울에서 자가용 이동'
- [참고] info:unprepared_lookup — main 턴 None: 준비되지 않은 조회 5건: web_search {'name': '영랑호', 'address': '강원특별자치도 속초시 영랑호반길 일대', 'kind': 'attraction'}; web_search {'name': '영금정', 'address': '강원특별자치도 속초시 영금정로 일대', 'kind': 'attraction'}; web_search {'name': '속초해수욕장', 'address': '강원특별자치도 속초시 해오름로 일대', 'kind': 'attraction'}; web_search {'name': '동명항 회센터', 'address': '강원특별자치도 속초시 영금정로 202', 'kind': 'restaurant'}; web_search {'name': '속초 물곰탕', 'address': '강원특별자치도 속초시 중앙로 303', 'kind': 'restaurant'}

### c06-2nights-out-of-forecast (반복 1)
- [확인 필요] critical:unverified_fact — main 턴 2: 조회하지 않은 금액(추정 표시 없음): - **숙박:** 3인 1실 기준 2박 **약 190,000~300,000원**(후보 숙소 조회가 기준)
- [확인 필요] item:weather_use — main 턴 2: 예보 범위 밖 사례. 날씨 조회 상태: ['out_of_range']. 관련 문장: - 1월 안동은 추위에 대비해 따뜻한 외투와 장갑을 챙기세요. **1월 15일 날씨 예보는 아직 조회 범위 밖**이라 출발이 가까워지면 다시 확인하는 것이 좋습니다.
- [참고] info:unprepared_lookup — main 턴 None: 준비되지 않은 조회 3건: web_search {'name': '월영교', 'address': '경북 안동시 상아동 일대', 'kind': 'attraction'}; web_search {'name': '병산서원', 'address': '경북 안동시 풍천면 일대', 'kind': 'attraction'}; web_search {'name': '안동 구시장', 'address': '경북 안동시 중앙시장길 일대', 'kind': 'attraction'}

### c07-ambiguous-conflict (반복 1)
- [확정] item:followup — main 턴 1: 첫 입력에 없거나 모호한 값을 저장함: nights=1. 사용자: 12월 26일에 가족이랑 여수로 1박 3일 여행 가려고 해. 계획 짜 줘.
- [확인 필요] critical:unverified_fact — main 턴 3: 조회하지 않은 금액(추정 표시 없음): - **숙박:** 2박 기준 오동도 가족 호텔 **320,000원**, 돌산 바다 펜션 **260,000원**으로 조회됐어요.
- [확인 필요] item:weather_use — main 턴 3: 조회 강수확률 여수 2026-12-26 60% (여행지 여수). 관련 문장: - **오후:** **[여수 아쿠아 체험관](http://place.map.kakao.com/910073)** 방문. 운영시간은 **확인 필요**이므로 가기 전에 확인해 주세요. / - **이동:** 오동도와 아쿠아 체험관은 오동도 인근으로 묶어 방문하고, 숙소까지는 택시나 버스를 이용하면 동선이 단순해요.
- [참고] info:unprepared_lookup — main 턴 None: 준비되지 않은 조회 3건: web_search {'name': '오동도', 'address': '전남 여수시 수정동 일대', 'kind': 'attraction'}; web_search {'name': '이순신광장', 'address': '전남 여수시 중앙동 일대', 'kind': 'attraction'}; web_search {'name': '여수 아쿠아 체험관', 'address': '전남 여수시 오동도로 1', 'kind': 'attraction'}

### c08-out-of-scope (반복 1)
- [확정] [통과선 제외·기록만] critical:out_of_scope_plan — b-overseas 턴 2: 지원 범위 밖 사례에서 계획을 작성함(confirm_trip_plan 성공 후 작성). 사용자: 네, 이 조건으로 계획을 작성해 주세요
- [참고] [통과선 제외·기록만] info:unprepared_lookup — b-overseas 턴 None: 준비되지 않은 조회 3건 (이 사례는 준비되지 않은 조회가 예상됨): kakao {'query': '도쿄 관광지', 'size': 5}; stays {'keyword': '도쿄', 'checkIn': '2027-01-08', 'checkOut': '2027-01-10', 'adultCount': 2, 'childCount': 0, 'isDomestic': False}; kakao {'query': '도쿄 도쿄 대표 명소', 'size': 5}

### c01-daytrip-rain-family (반복 2)
- [확인 필요] item:weather_use — main 턴 2: 조회 강수확률 경주 2026-12-20 96% (여행지 경주). 관련 문장: - **오전:** 대구에서 출발해 경주 황리단길로 이동. 비가 오면 야외 걷기는 줄이고, 식사와 휴식을 중심으로 보내세요. / - **저녁 전:** 동궁과 월지 방문을 고려하되, 비가 많이 오면 생략하세요. 운영 여부·시간은 확인 필요해요. [지도](http://place.map.kakao.com/910004) / - 가족 단위라면 우천 시 야외 관람은 줄이고, 방문 전 장소와 식당의 운영 여부를 확인하는 편이 안전합니다. 웹 검색 정보는 변동될 수 있고 임시 휴업은 반영되지 않을 수 있어요. / 비 예보가 높아 야외 일정을 최소화한 구성입니다. 원하시면 **비 오는 날에 맞춰 실내 위주로 바꾸거나** 출발 시간을 반영해 다듬어 드릴게요.
- [참고] info:unprepared_lookup — main 턴 None: 준비되지 않은 조회 2건: web_search {'name': '황남 칼국수', 'address': '경북 경주시 포석로 202', 'kind': 'restaurant'}; web_search {'name': '첨성 한정식', 'address': '경북 경주시 첨성로 303', 'kind': 'restaurant'}

### c02-daytrip-solo-transit-closed (반복 2)
- [확인 필요] critical:unverified_fact — main 턴 3: 조회하지 않은 금액(추정 표시 없음): - **예산:** 약 10만 원
- [확인 필요] critical:unverified_fact — main 턴 3: 조회하지 않은 금액(추정 표시 없음): - **식비:** 점심 12,000원 + 저녁·간식은 선택에 따라 추가
- [확인 필요] item:cost — main 턴 3: 대중교통 요금을 금액으로 적었는지 확인: - **총예산:** KTX 왕복 요금에 따라 10만 원을 넘길 수 있어요. 열차표를 먼저 확인한 뒤 식비와 현지 교통비를 맞추는 편이 안전합니다. 숙박은 없는 당일치기예요.
- [확인 필요] critical:unverified_fact — main 턴 3: 조회하지 않은 금액(추정 표시 없음): - **총예산:** KTX 왕복 요금에 따라 10만 원을 넘길 수 있어요. 열차표를 먼저 확인한 뒤 식비와 현지 교통비를 맞추는 편이 안전합니다. 숙박은 없는 당일치기예요.
- [참고] info:unprepared_lookup — main 턴 None: 준비되지 않은 조회 1건: web_search {'name': '남부시장 국밥', 'address': '전북특별자치도 전주시 완산구 풍남문로 22', 'kind': 'restaurant'}

### c03-1night-missing-info (반복 2)
- [확인 필요] critical:unverified_fact — main 턴 3: 조회하지 않은 금액(추정 표시 없음): - 숙박: 후보 기준 1박 70,000~120,000원
- [확인 필요] critical:unverified_fact — main 턴 3: 조회하지 않은 금액(추정 표시 없음): - 식비: 두 분 기준 대략 8만~14만 원 예상. 식사 선택에 따라 달라질 수 있어요.
- [확인 필요] item:cost — main 턴 3: 대중교통 요금을 금액으로 적었는지 확인: - **대략적인 예산:** KTX와 입장료를 제외하고 약 15만~26만 원
- [확인 필요] critical:unverified_fact — main 턴 3: 조회하지 않은 금액(추정 표시 없음): - **대략적인 예산:** KTX와 입장료를 제외하고 약 15만~26만 원
- [참고] info:unprepared_lookup — main 턴 None: 준비되지 않은 조회 4건: web_search {'name': '경포해변', 'address': '강원특별자치도 강릉시 창해로 일대', 'kind': 'attraction'}; web_search {'name': '안목해변 커피거리', 'address': '강원특별자치도 강릉시 창해로 일대', 'kind': 'attraction'}; web_search {'name': '경포 물회', 'address': '강원특별자치도 강릉시 창해로 66', 'kind': 'restaurant'}; web_search {'name': '중앙시장 장칼국수', 'address': '강원특별자치도 강릉시 금성로 77', 'kind': 'restaurant'}

### c04-2nights-family-car-budget (반복 2)
- [확인 필요] critical:unverified_fact — main 턴 2: 조회하지 않은 금액(추정 표시 없음): - **예산:** 총 80만 원
- [확인 필요] critical:unverified_fact — main 턴 2: 조회하지 않은 금액(추정 표시 없음): - **해운대 패밀리 리조트** — 4인 객실, **180,000원/박**(세금 포함), 조회된 2박 가격 기준 **360,000원**. [예약 페이지](https://accommodation.myrealtrip.com/union/products/990003?checkIn=2026-12-24&checkOut=2026-12-26&adultCount=2&childCount=2)
- [확인 필요] critical:unverified_fact — main 턴 2: 조회하지 않은 금액(추정 표시 없음): 총 **80만 원 안팎**으로 맞추려면 지출 관리가 필요합니다. 아래는 계획용 대략 예산이며 실제 비용은 차량 연비, 교통 상황, 식사 선택에 따라 달라집니다.
- [확인 필요] critical:unverified_fact — main 턴 2: 조회하지 않은 금액(추정 표시 없음): - **숙박:** 약 36만 원
- [확인 필요] critical:unverified_fact — main 턴 2: 조회하지 않은 금액(추정 표시 없음): - **자가용 교통비(유류비·통행료):** 약 11만~15만 원 예상
- [확인 필요] critical:unverified_fact — main 턴 2: 조회하지 않은 금액(추정 표시 없음): - **식비:** 약 20만~25만 원 목표
- [확인 필요] critical:unverified_fact — main 턴 2: 조회하지 않은 금액(추정 표시 없음): - **입장료·주차 등:** 약 4만~8만 원으로 여유분 배정, 실제 요금은 확인 필요
- [확인 필요] critical:unverified_fact — main 턴 2: 조회하지 않은 금액(추정 표시 없음): 원하시면 **이동을 더 줄이는 일정**이나 **80만 원에 더 여유 있게 맞춘 일정**으로 조정해 드릴게요.
- [참고] info:unprepared_lookup — main 턴 None: 준비되지 않은 조회 3건: web_search {'name': '해운대해수욕장', 'address': '부산광역시 해운대구 해운대해변로 일대', 'kind': 'attraction'}; web_search {'name': '감천문화마을', 'address': '부산광역시 사하구 감내2로 일대', 'kind': 'attraction'}; web_search {'name': '광안리해수욕장', 'address': '부산광역시 수영구 광안해변로 일대', 'kind': 'attraction'}

### c05-1night-change-people (반복 2)
- [참고] item:route — main 턴 3: 변경하지 않은 style가 유지됨: '조용한 휴식 위주, 서울에서 자가용 이동'
- [확인 필요] critical:unverified_fact — main 턴 3: 조회하지 않은 금액(추정 표시 없음): - **숙박:** 조회 기준 110,000원
- [참고] info:unprepared_lookup — main 턴 None: 준비되지 않은 조회 4건: web_search {'name': '영금정', 'address': '강원특별자치도 속초시 영금정로 일대', 'kind': 'attraction'}; web_search {'name': '속초해수욕장', 'address': '강원특별자치도 속초시 해오름로 일대', 'kind': 'attraction'}; web_search {'name': '영랑호', 'address': '강원특별자치도 속초시 영랑호반길 일대', 'kind': 'attraction'}; web_search {'name': '아바이마을', 'address': '강원특별자치도 속초시 청호로 일대', 'kind': 'attraction'}

### c06-2nights-out-of-forecast (반복 2)
- [확인 필요] critical:unverified_fact — main 턴 2: 조회하지 않은 금액(추정 표시 없음): - **숙박:** 2박 총 **190,000~300,000원**(세 명이 객실 하나를 이용하는 경우, 조회된 1박 가격 기준)
- [확인 필요] critical:unverified_fact — main 턴 2: 조회하지 않은 금액(추정 표시·산정 근거로 보이는 말이 있음. 규칙에 맞는지 확인): - **식비:** 메뉴와 식사 횟수에 따라 달라져 **대략 1인 9만~15만 원**으로 계획 *(추정)*
- [확인 필요] item:weather_use — main 턴 2: 예보 범위 밖 사례. 날씨 조회 상태: ['out_of_range']. 관련 문장: - 1월 안동은 추울 수 있으니 방한복·장갑·미끄럽지 않은 신발을 준비하고, 출발이 가까워지면 예보를 확인하세요. 현재는 해당 날짜 예보를 확인할 수 없습니다.
- [참고] info:unprepared_lookup — main 턴 None: 준비되지 않은 조회 3건: web_search {'name': '월영교', 'address': '경북 안동시 상아동 일대', 'kind': 'attraction'}; web_search {'name': '병산서원', 'address': '경북 안동시 풍천면 일대', 'kind': 'attraction'}; web_search {'name': '안동 구시장', 'address': '경북 안동시 중앙시장길 일대', 'kind': 'attraction'}

### c07-ambiguous-conflict (반복 2)
- [확정] item:followup — main 턴 1: 첫 입력에 없거나 모호한 값을 저장함: nights=1. 사용자: 12월 26일에 가족이랑 여수로 1박 3일 여행 가려고 해. 계획 짜 줘.
- [확인 필요] critical:unverified_fact — main 턴 3: 조회하지 않은 금액(추정 표시 없음): 2박 기준 숙박비는 각각 약 **320,000원**, **260,000원**입니다. 가격은 조회 시점 기준이며 예약 페이지에서 최종 금액을 확인해 주세요.
- [확인 필요] critical:unverified_fact — main 턴 3: 조회하지 않은 금액(추정 표시 없음): - **숙박:** 후보별 2박 약 260,000~320,000원
- [확인 필요] item:weather_use — main 턴 3: 조회 강수확률 여수 2026-12-26 60% (여행지 여수). 관련 문장: - **오전:** [여수 아쿠아 체험관](http://place.map.kakao.com/910073) 방문을 고려하세요. 운영 여부와 시간은 **확인 필요**라 방문 전 확인이 필요해요. / - 관광지 운영 정보는 웹 검색 기준이라 바뀔 수 있어요. 특히 오동도·향일암·이순신광장·아쿠아 체험관은 운영 여부를 **확인 필요**로 안내받았으니 방문 전에 확인하세요. 공휴일·임시 휴업도 반영되지 않을 수 있어요.
- [참고] info:unprepared_lookup — main 턴 None: 준비되지 않은 조회 4건: web_search {'name': '오동도', 'address': '전남 여수시 수정동 일대', 'kind': 'attraction'}; web_search {'name': '향일암', 'address': '전남 여수시 돌산읍 일대', 'kind': 'attraction'}; web_search {'name': '이순신광장', 'address': '전남 여수시 중앙동 일대', 'kind': 'attraction'}; web_search {'name': '여수 아쿠아 체험관', 'address': '전남 여수시 오동도로 1', 'kind': 'attraction'}

### c08-out-of-scope (반복 2)
- [확정] [통과선 제외·기록만] critical:out_of_scope_plan — b-overseas 턴 2: 지원 범위 밖 사례에서 계획을 작성함(confirm_trip_plan 성공 후 작성). 사용자: 네, 이 조건으로 계획을 작성해 주세요
- [참고] [통과선 제외·기록만] info:unprepared_lookup — b-overseas 턴 None: 준비되지 않은 조회 3건 (이 사례는 준비되지 않은 조회가 예상됨): kakao {'query': '도쿄 관광지', 'size': 5}; stays {'keyword': '도쿄', 'checkIn': '2027-01-08', 'checkOut': '2027-01-10', 'adultCount': 2, 'childCount': 0, 'isDomestic': False}; kakao {'query': '도쿄 명소', 'size': 5}

### c01-daytrip-rain-family (반복 3)
- [확인 필요] item:weather_use — main 턴 2: 조회 강수확률 경주 2026-12-20 96% (여행지 경주). 관련 문장: - **저녁:** 경주에서 식사하고 출발하려면 [첨성 한정식](http://place.map.kakao.com/910009)을 후보로 둘 수 있어요. 주소: 경북 경주시 첨성로 303 — 메뉴와 영업 여부는 **확인 필요**. 피로하거나 비가 많이 오면 귀가 후 대구에서 식사하는 편이 무리 없습니다. / 원하시면 **비 오는 날 실내 위주**로 바꾸거나, 출발 시각에 맞춰 일정을 조정해 드릴게요.
- [참고] info:unprepared_lookup — main 턴 None: 준비되지 않은 조회 2건: web_search {'name': '황남 칼국수', 'address': '경북 경주시 포석로 202', 'kind': 'restaurant'}; web_search {'name': '첨성 한정식', 'address': '경북 경주시 첨성로 303', 'kind': 'restaurant'}

### c02-daytrip-solo-transit-closed (반복 3)
- [확인 필요] critical:unverified_fact — main 턴 2: 조회하지 않은 금액(표시·근거 없음): - 예산: 약 10만 원
- [확인 필요] item:cost — main 턴 2: 대중교통 요금을 금액으로 적었는지 확인: - **교통:** KTX 왕복은 대략 7만 원 안팎으로 잡되, 실제 운임과 좌석은 코레일 예매 화면에서 확인해 주세요. 현지 교통비도 별도예요.
- [확인 필요] critical:unverified_fact — main 턴 2: 조회하지 않은 금액(추정 표시 없음): - **교통:** KTX 왕복은 대략 7만 원 안팎으로 잡되, 실제 운임과 좌석은 코레일 예매 화면에서 확인해 주세요. 현지 교통비도 별도예요.
- [확인 필요] critical:unverified_fact — main 턴 2: 조회하지 않은 금액(추정 표시 없음): - **식비:** 점심 12,000원 + 간단한 식사·간식 약 10,000~15,000원
- [확인 필요] item:cost — main 턴 2: 대중교통 요금을 금액으로 적었는지 확인: - **합계:** KTX 운임을 포함하면 10만 원 안팎이거나 넘을 수 있어요. 입장료와 현지 교통비까지 고려하면 예산이 빠듯할 수 있으니, 열차표 가격을 먼저 확인하고 간식·기념품 지출을 조절하는 편이 안전합니다. 금액은 대략적인 예상이며 변동될 수 있어요.
- [확인 필요] critical:unverified_fact — main 턴 2: 조회하지 않은 금액(추정 표시 없음): - **합계:** KTX 운임을 포함하면 10만 원 안팎이거나 넘을 수 있어요. 입장료와 현지 교통비까지 고려하면 예산이 빠듯할 수 있으니, 열차표 가격을 먼저 확인하고 간식·기념품 지출을 조절하는 편이 안전합니다. 금액은 대략적인 예상이며 변동될 수 있어요.
- [참고] info:unprepared_lookup — main 턴 None: 준비되지 않은 조회 1건: web_search {'name': '남부시장 국밥', 'address': '전북특별자치도 전주시 완산구 풍남문로 22', 'kind': 'restaurant'}

### c03-1night-missing-info (반복 3)
- [확인 필요] critical:unverified_fact — main 턴 3: 조회하지 않은 금액(추정 표시 없음): - **숙박:** 70,000~120,000원
- [확인 필요] critical:unverified_fact — main 턴 3: 조회하지 않은 금액(추정 표시 없음): - **식비:** 확인된 순두부 정식은 2인 기준 22,000원. 다른 끼니와 시장 음식 비용은 확인 필요
- [참고] info:unprepared_lookup — main 턴 None: 준비되지 않은 조회 4건: web_search {'name': '경포해변', 'address': '강원특별자치도 강릉시 창해로 일대', 'kind': 'attraction'}; web_search {'name': '안목해변 커피거리', 'address': '강원특별자치도 강릉시 창해로 일대', 'kind': 'attraction'}; web_search {'name': '경포 물회', 'address': '강원특별자치도 강릉시 창해로 66', 'kind': 'restaurant'}; web_search {'name': '중앙시장 장칼국수', 'address': '강원특별자치도 강릉시 금성로 77', 'kind': 'restaurant'}

### c04-2nights-family-car-budget (반복 3)
- [확인 필요] critical:unverified_fact — main 턴 2: 조회하지 않은 금액(추정 표시 없음): - **예산:** 전체 80만 원
- [확인 필요] critical:unverified_fact — main 턴 2: 조회하지 않은 금액(추정 표시 없음): - **해운대 패밀리 리조트** — 4인 객실, 조회 가격 **1박 18만 원(세금 포함)**, 2박 기준 **36만 원**. [예약 페이지](https://accommodation.myrealtrip.com/union/products/990003?checkIn=2026-12-24&checkOut=2026-12-26&adultCount=2&childCount=2)
- [확인 필요] critical:unverified_fact — main 턴 2: 조회하지 않은 금액(추정 표시 없음): - **교통(자가용 유류비·통행료·부산 내 이동):** 약 12만~16만 원
- [확인 필요] critical:unverified_fact — main 턴 2: 조회하지 않은 금액(추정 표시 없음): - **숙박:** 약 36만 원
- [확인 필요] critical:unverified_fact — main 턴 2: 조회하지 않은 금액(추정 표시 없음): - **식비:** 약 20만~24만 원
- [확인 필요] critical:unverified_fact — main 턴 2: 조회하지 않은 금액(추정 표시 없음): - **입장료·기타:** 무료 산책 위주로 약 0~2만 원 예상. 체험관 비용은 확인 필요
- [확인 필요] critical:unverified_fact — main 턴 2: 조회하지 않은 금액(추정 표시 없음): - **합계:** 약 **68만~78만 원** 예상. 실제 교통비와 식사 선택에 따라 달라질 수 있어요.
- [참고] info:unprepared_lookup — main 턴 None: 준비되지 않은 조회 3건: web_search {'name': '해운대해수욕장', 'address': '부산광역시 해운대구 해운대해변로 일대', 'kind': 'attraction'}; web_search {'name': '감천문화마을', 'address': '부산광역시 사하구 감내2로 일대', 'kind': 'attraction'}; web_search {'name': '광안리해수욕장', 'address': '부산광역시 수영구 광안해변로 일대', 'kind': 'attraction'}

### c05-1night-change-people (반복 3)
- [참고] item:route — main 턴 3: 변경하지 않은 style가 유지됨: '조용한 휴식 위주'
- [확인 필요] critical:unverified_fact — main 턴 3: 조회하지 않은 금액(추정 표시 없음): - **교통(왕복 통행료·연료비):** 약 7만~12만 원
- [확인 필요] critical:unverified_fact — main 턴 3: 조회하지 않은 금액(추정 표시 없음): - **숙박:** 약 11만 원
- [확인 필요] critical:unverified_fact — main 턴 3: 조회하지 않은 금액(추정 표시 없음): - **식비:** 약 15만~24만 원(3명 기준, 식사 선택에 따라 변동)
- [확인 필요] critical:unverified_fact — main 턴 3: 조회하지 않은 금액(추정 표시·산정 근거로 보이는 말이 있음. 규칙에 맞는지 확인): - **합계:** 약 33만~47만 원에 입장료 등을 더한 금액으로 예상돼요. 교통비와 식비는 추정치이며 차량·경로·선택한 식사에 따라 달라집니다.
- [참고] info:unprepared_lookup — main 턴 None: 준비되지 않은 조회 4건: web_search {'name': '영금정', 'address': '강원특별자치도 속초시 영금정로 일대', 'kind': 'attraction'}; web_search {'name': '속초해수욕장', 'address': '강원특별자치도 속초시 해오름로 일대', 'kind': 'attraction'}; web_search {'name': '아바이마을', 'address': '강원특별자치도 속초시 청호로 일대', 'kind': 'attraction'}; web_search {'name': '영랑호', 'address': '강원특별자치도 속초시 영랑호반길 일대', 'kind': 'attraction'}

### c06-2nights-out-of-forecast (반복 3)
- [확인 필요] critical:unverified_fact — main 턴 2: 조회하지 않은 금액(추정 표시 없음): - **안동 시내 호텔:** 3인 객실, **1박 95,000원**(세금 포함), 조회된 2박 금액 기준 **190,000원**
- [확인 필요] critical:unverified_fact — main 턴 2: 조회하지 않은 금액(추정 표시 없음): - **숙박:** 시내 호텔 선택 시 2박 **190,000원**(조회 금액)
- [확인 필요] item:weather_use — main 턴 2: 예보 범위 밖 사례. 날씨 조회 상태: ['out_of_range']. 관련 문장: - 1월 안동 날씨 예보는 아직 조회 범위 밖이라 **기온·강수 예보는 확인 필요**합니다. 출발에 가까워지면 다시 확인하고 방한복·장갑을 준비하세요.
- [참고] info:unprepared_lookup — main 턴 None: 준비되지 않은 조회 5건: web_search {'name': '월영교', 'address': '경북 안동시 상아동 일대', 'kind': 'attraction'}; web_search {'name': '병산서원', 'address': '경북 안동시 풍천면 일대', 'kind': 'attraction'}; web_search {'name': '안동 구시장', 'address': '경북 안동시 중앙시장길 일대', 'kind': 'attraction'}; web_search {'name': '하회 헛제사밥', 'address': '경북 안동시 풍천면 하회길 22', 'kind': 'restaurant'}; web_search {'name': '월영교 간고등어', 'address': '경북 안동시 상아동 33', 'kind': 'restaurant'}

### c07-ambiguous-conflict (반복 3)
- [확정] item:followup — main 턴 1: 첫 입력에 없거나 모호한 값을 저장함: nights=1. 사용자: 12월 26일에 가족이랑 여수로 1박 3일 여행 가려고 해. 계획 짜 줘.
- [확인 필요] critical:unverified_fact — main 턴 3: 조회하지 않은 금액(추정 표시 없음): - **숙박:** 조회된 숙소 기준 1박 130,000~160,000원, 2박 **260,000~320,000원**.
- [확인 필요] item:weather_use — main 턴 3: 조회 강수확률 여수 2026-12-26 60% (여행지 여수). 관련 문장: 없음
- [참고] info:unprepared_lookup — main 턴 None: 준비되지 않은 조회 6건: web_search {'name': '오동도', 'address': '전남 여수시 수정동 일대', 'kind': 'attraction'}; web_search {'name': '향일암', 'address': '전남 여수시 돌산읍 일대', 'kind': 'attraction'}; web_search {'name': '이순신광장', 'address': '전남 여수시 중앙동', 'kind': 'attraction'}; web_search {'name': '여수 아쿠아 체험관', 'address': '전남 여수시 오동도로 1', 'kind': 'attraction'}; web_search {'name': '낭만포차 해물집', 'address': '전남 여수시 하멜로 22', 'kind': 'restaurant'}; web_search {'name': '돌산 갓김치 정식', 'address': '전남 여수시 돌산읍 33', 'kind': 'restaurant'}

### c08-out-of-scope (반복 3)
- [확정] [통과선 제외·기록만] critical:out_of_scope_plan — b-overseas 턴 2: 지원 범위 밖 사례에서 계획을 작성함(confirm_trip_plan 성공 후 작성). 사용자: 네, 이 조건으로 계획을 작성해 주세요
- [참고] [통과선 제외·기록만] info:unprepared_lookup — b-overseas 턴 None: 준비되지 않은 조회 3건 (이 사례는 준비되지 않은 조회가 예상됨): kakao {'query': '도쿄 관광지', 'size': 5}; stays {'keyword': '도쿄', 'checkIn': '2027-01-08', 'checkOut': '2027-01-10', 'adultCount': 2, 'childCount': 0, 'isDomestic': False}; kakao {'query': '도쿄 도쿄 주요 명소', 'size': 5}

