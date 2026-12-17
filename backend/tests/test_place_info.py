import json
from datetime import date
from pathlib import Path

import httpx
import openai
import pytest

import place_info
from chatbot import _run_tool

SRC = [{"title": "공식 안내", "url": "https://example.com/info?utm_source=x#top"}]
GOOD = {
    "found": True,
    "weekly_hours": {"mon": "closed", "tue": "9:00-18:00", "wed": "09:00~18:00", "thu": "09:00-18:00", "fri": "09:00-18:00", "sat": "09:00-19:00", "sun": "24시간"},
    "closed_note": "매주 월요일 휴무",
    "menu": [{"name": "국밥", "price": "9,000원"}, {"name": "수육", "price": "싸요"}],
    "notes": "공휴일은 정상 운영",
}


def reply(data) -> str:
    return json.dumps(data, ensure_ascii=False) + "\n출처: 끝"


@pytest.fixture
def web(monkeypatch):
    calls = []

    def fake(name, address, kind):
        calls.append((name, address, kind))
        return reply(GOOD), SRC, 1, True

    monkeypatch.setattr(place_info, "_web_search", fake)
    monkeypatch.setattr(place_info, "_cache_get", None)
    monkeypatch.setattr(place_info, "_cache_put", None)
    return calls


# ── 검증·정리 ──
def test_parse_keeps_only_validated_fields():
    info = place_info.parse(reply(GOOD), SRC, "restaurant")
    assert info["status"] == "found"
    assert info["weekly_hours"]["tue"] == "09:00-18:00" and info["weekly_hours"]["wed"] == "09:00-18:00"
    assert info["weekly_hours"]["mon"] == "closed" and info["weekly_hours"]["sun"] == "24h"
    assert info["menu"] == [{"name": "국밥", "price": "9,000원"}, {"name": "수육", "price": None}]  # 형식이 틀린 가격은 버린다
    assert info["sources"] == [{"title": "공식 안내", "url": "https://example.com/info"}]  # 추적·조각 제거


def test_attractions_ignore_menu_and_bad_hours_become_unknown():
    data = {**GOOD, "weekly_hours": {"mon": "25:00-26:00", "tue": "아침 일찍", "wed": "10:00-17:00"}}
    info = place_info.parse(reply(data), SRC, "attraction")
    assert info["menu"] == [] and info["weekly_hours"]["mon"] is None and info["weekly_hours"]["tue"] is None
    assert info["weekly_hours"]["wed"] == "10:00-17:00"


@pytest.mark.parametrize("text,sources", [
    (reply(GOOD), []),                                  # 출처가 없으면 버린다
    (reply({**GOOD, "found": False}), SRC),             # 못 찾았다고 함
    ("JSON이 아닌 답변입니다.", SRC),
    ("{깨진 json", SRC),
    (reply({"found": True, "weekly_hours": {"mon": "아무말"}, "menu": []}), SRC),  # 쓸 수 있는 값이 하나도 없음
    (reply(GOOD), [{"title": "x", "url": "http://insecure.example/a"}]),           # https가 아닌 출처만 있음
])
def test_unverifiable_results_are_not_found(text, sources):
    info = place_info.parse(text, sources, "restaurant")
    assert info["status"] == "not_found" and info["weekly_hours"] is None and info["menu"] == [] and info["sources"] == []


def test_free_text_is_truncated():
    info = place_info.parse(reply({**GOOD, "notes": "x" * 500}), SRC, "attraction")
    assert len(info["notes"]) == 120


def test_day_state_by_weekday():
    info = place_info.parse(reply(GOOD), SRC, "attraction")
    assert place_info.day_state(info, date(2026, 11, 16)) == "휴무"          # 월
    assert place_info.day_state(info, date(2026, 11, 17)) == "09:00-18:00"   # 화
    assert place_info.day_state(info, date(2026, 11, 22)) == "24시간"        # 일
    assert place_info.day_state({"weekly_hours": None}, date(2026, 11, 17)) == "확인 필요"


# ── 조회 ──
def test_lookup_computes_state_per_date_and_caps_places(web):
    refs = [{"name": f"장소{i}", "address": "서울"} for i in range(9)]
    out = place_info.lookup_places_info(refs, "attraction", ["2026-11-16", "2026-11-17", "2026-11-16"])
    assert len(out["results"]) == place_info.MAX_PLACES == len(web)
    assert out["results"][0]["by_date"] == {"2026-11-16(월)": "휴무", "2026-11-17(화)": "09:00-18:00"}
    assert out["dates"] == ["2026-11-16", "2026-11-17"] and out["source"] == place_info.SOURCE


def test_lookup_requires_places(web):
    with pytest.raises(ValueError):
        place_info.lookup_places_info([], "attraction")


def test_search_failures_are_reported_without_internal_details(monkeypatch):
    monkeypatch.setattr(place_info, "_cache_get", None)
    monkeypatch.setattr(place_info, "_web_search", lambda *a: (_ for _ in ()).throw(RuntimeError("secret-key-123")))
    out = place_info.lookup_places_info([{"name": "경복궁", "address": "서울"}])
    assert out["results"][0]["status"] == "error" and "secret" not in json.dumps(out, ensure_ascii=False)


def test_cache_avoids_repeat_searches_and_keeps_misses_short(monkeypatch, web):
    store, ttl = {}, {}
    monkeypatch.setattr(place_info, "_cache_get", lambda k: store.get(k))
    monkeypatch.setattr(place_info, "_cache_put", lambda k, v, days: (store.__setitem__(k, v), ttl.__setitem__(k, days)))
    ref = [{"name": "경복궁", "address": "서울 종로구"}]
    first = place_info.lookup_places_info(ref)["results"][0]
    second = place_info.lookup_places_info(ref)["results"][0]
    assert len(web) == 1 and first["cached"] is False and second["cached"] is True and second["weekly_hours"] == first["weekly_hours"]
    assert list(ttl.values()) == [place_info.CACHE_DAYS]
    monkeypatch.setattr(place_info, "_web_search", lambda *a: ("모름", [], 1, True))
    place_info.lookup_places_info([{"name": "없는곳", "address": ""}])
    assert sorted(ttl.values()) == [1, place_info.CACHE_DAYS]  # 못 찾은 결과는 하루만


def test_model_view_has_no_invented_values(web):
    out = place_info.lookup_places_info([{"name": "국밥집", "address": "부산"}], "restaurant", ["2026-11-16"])
    view = place_info.compact_for_model(out["results"][0])
    assert view["날짜별 운영"] == {"2026-11-16(월)": "휴무"} and view["메뉴"] == ["국밥 9,000원", "수육"]
    assert view["출처"] == ["https://example.com/info"]
    miss = place_info.compact_for_model({"name": "x", "status": "not_found"})
    assert miss == {"장소": "x", "상태": "확인 못 함"}


# ── 에이전트 도구 경로 ──
def test_run_tool_records_infos_for_trace_and_model(web):
    call = {"name": "get_places_info", "args": {"places": [{"name": "경복궁", "address": "서울"}], "kind": "attraction", "dates": ["2026-11-16"]}, "id": "t1"}
    msg, log = _run_tool(call, set())
    assert log["status"] == "success" and log["count"] == 1 and log["infos"][0]["name"] == "경복궁"
    assert "휴무" in msg.content and "웹 검색 기준" in msg.content
    again, log2 = _run_tool(call, {("get_places_info", json.dumps(call["args"], sort_keys=True, ensure_ascii=False))})
    assert log2["status"] == "skipped"  # 같은 인자는 다시 조회하지 않는다(목록 인자도 비교됨)


def test_run_tool_marks_partial_and_no_data(monkeypatch):
    monkeypatch.setattr(place_info, "_cache_get", None)
    answers = {"a": (reply(GOOD), SRC, 1, True), "b": ("모름", [], 1, True)}
    monkeypatch.setattr(place_info, "_web_search", lambda name, addr, kind: answers[name])
    base = {"kind": "attraction"}
    _, log = _run_tool({"name": "get_places_info", "args": {**base, "places": [{"name": "a"}, {"name": "b"}]}, "id": "1"}, set())
    assert log["status"] == "partial" and log["count"] == 1
    _, log = _run_tool({"name": "get_places_info", "args": {**base, "places": [{"name": "b"}]}, "id": "2"}, set())
    assert log["status"] == "no_data" and log["count"] == 0


# ── 실제 응답 구조를 본뜬 자료(tests/fixtures: 식별자는 빼고 출처 주소는 예시로 바꿈)와 버린 이유 로그 ──
PLACE = {"name": "동궁과월지", "address": "경북 경주시 원화로 102"}


def fixture(name: str) -> dict:
    return json.loads((Path(__file__).parent / "fixtures" / f"{name}.json").read_text(encoding="utf-8"))


def message(resp: dict) -> dict:
    return resp["output"][1]["content"][0]


@pytest.fixture
def api(monkeypatch):
    """실제 SDK에 HTTP 대역을 연결한다. state["response"]가 응답이고 state["bodies"]에 보낸 요청이 쌓인다."""
    state = {"response": fixture("web_search_with_citation"), "status": 200, "bodies": []}

    def handler(request):
        state["bodies"].append(json.loads(request.content))
        return httpx.Response(state["status"], json=state["response"])

    http = httpx.Client(transport=httpx.MockTransport(handler))
    monkeypatch.setattr(place_info, "OpenAI", lambda **kwargs: openai.OpenAI(**{**kwargs, "api_key": "test"}, http_client=http))
    monkeypatch.setattr(place_info, "_cache_get", None)
    monkeypatch.setattr(place_info, "_cache_put", None)
    return state


def lookup(kind="attraction") -> dict:
    return place_info.lookup_places_info([PLACE], kind)["results"][0]


def drops(caplog) -> list[str]:
    """남은 이유 이름. 앱 로그가 정해진 형식만 쓰고 예외 내용을 붙이지 않는지도 함께 본다."""
    records = [r for r in caplog.records if r.name == "travel_api"]
    assert all(r.msg == "place info dropped: %s" and not r.exc_info and r.levelname == "WARNING" for r in records)
    return [r.args[0] for r in records]


def test_cited_response_is_found_and_leaves_no_reason(api, caplog):
    info = lookup()
    assert info["status"] == "found" and info["weekly_hours"] == dict.fromkeys(place_info.DAYS, "09:00-22:00")
    assert info["sources"] == [{"title": "동궁과 월지 안내", "url": "https://example.com/spot/wolji"}]
    assert drops(caplog) == []


def test_complete_values_without_citation_are_dropped_with_their_own_reason(api, caplog):
    api["response"] = fixture("web_search_without_citation")
    assert '"mon": "09:00-22:00"' in message(api["response"])["text"]
    info = lookup()
    assert info["status"] == "not_found" and info["weekly_hours"] is None and info["sources"] == []
    assert drops(caplog) == ["no_citation"]


def test_consulted_sources_do_not_replace_a_citation(api, caplog):
    """검색이 참고한 주소(action.sources)는 값의 근거로 쓰지 않는다."""
    api["response"] = fixture("web_search_without_citation")
    api["response"]["output"][0]["action"]["sources"] = [{"type": "url", "url": "https://example.com/a"}]
    assert lookup()["status"] == "not_found" and drops(caplog) == ["no_citation"]


@pytest.mark.parametrize("kind", ["attraction", "restaurant"])
def test_request_asks_for_citation_after_json(api, kind):
    lookup(kind)
    prompt = api["bodies"][0]["input"]
    assert "JSON 다음 줄에는 근거로 쓴 웹 페이지를 출처로 인용하라." in prompt and "다른 글은 쓰지 않는다" not in prompt


OK = '{"found": true, "weekly_hours": {"mon": "09:00-18:00"}}'
INNER = '{"found": true, "weekly_hours": {"mon": "24h"}}'
MENU = '```json\n{"found":true,"menu":[{"name":"Pizza","price":null}]}\n```'


@pytest.mark.parametrize("before, after", [
    ("", ""),
    ("```json\n", "\n```"),
    ("```\n", "\n```"),
    ("\n  ```JSON  \n", "\n  ```  \n"),
    ("``` json\n", "\n```\n출처: [운영 안내](https://example.com/a)"),
    ("```\tjson\t\n", "\n```"),
    ("", "\n출처: ([example.com](https://example.com/a)) {참고}"),
    ("", " } ] {\"found\": false}"),
    ("```json\n", "\n```\n출처: {\"title\": \"안내\"} }\n```json\n{\"found\": false}\n```"),
    ("", "\n" + json.dumps({"found": False})),
], ids=["plain", "code-block", "bare-code-block", "code-block-with-spaces", "space-before-language", "tabs-around-language", "citation-and-braces-after", "brackets-right-after",
        "code-block-then-citation-and-blocks", "second-json"])
def test_result_at_the_start_is_read(before, after):
    info = place_info.parse(before + json.dumps(GOOD, ensure_ascii=False, indent=2) + after, SRC, "attraction")
    assert info["status"] == "found" and info["weekly_hours"]["tue"] == "09:00-18:00"


@pytest.mark.parametrize("newline", ["\n", "\r\n", "\r"], ids=["lf", "crlf", "cr"])
@pytest.mark.parametrize("fence", ["```json", "``` json", "```\tjson"], ids=["json", "space-json", "tab-json"])
def test_code_block_lines_end_with_any_newline(newline, fence):
    data = {**GOOD, "notes": "줄 구분 기호 \u2028 와 \u0085 포함"}
    body = json.dumps(data, ensure_ascii=False, indent=2).replace("\n", newline)
    info = place_info.parse(newline.join([fence, body, "```", "출처: [운영 안내](https://example.com/a)"]), SRC, "attraction")
    assert info["status"] == "found" and info["weekly_hours"]["tue"] == "09:00-18:00" and info["notes"] == data["notes"]


@pytest.mark.parametrize("text", [
    '{"found":true,"weekly_hours":{"mon":"09:00-18:00"},"weekly_hours":{"mon":"24h"}}',
    '{"found":true,"weekly_hours":{"mon":"09:00-18:00","mon":"24h"}}',
    '{"found":true,"menu":[{"name":"국밥","name":"수육"}],"closed_note":"월요일 휴무"}',
    '{"found":false,"found":true,"weekly_hours":{"mon":"09:00-18:00"}}',
], ids=["top-level", "nested", "in-array", "found-false-then-true"])
@pytest.mark.parametrize("wrap", ["{}", "```json\n{}\n```", "```json\r\n{}\r\n```\r\n출처"], ids=["object", "code-block", "code-block-crlf"])
def test_duplicate_keys_are_dropped(caplog, text, wrap):
    assert place_info.parse(wrap.replace("{}", text), SRC, "restaurant") == place_info._not_found()
    assert drops(caplog) == ["no_json"]


def test_nested_example_in_code_block_is_not_the_result():
    text = f'```json\n{{"example": {INNER}, "found": true, "weekly_hours": {{"mon": "09:00-18:00"}}, "examples": [{INNER}]}}\n```'
    info = place_info.parse(text, SRC, "attraction")
    assert info["status"] == "found" and info["weekly_hours"]["mon"] == "09:00-18:00"


def test_braces_and_quotes_inside_result_strings_are_kept():
    data = {**GOOD, "closed_note": '매주 월요일 } 휴무 "정기" {', "notes": "역슬래시 \\ ``` 표시"}
    for text in (reply(data), "```json\n" + json.dumps(data, ensure_ascii=False, indent=2) + "\n```"):
        info = place_info.parse(text, SRC, "attraction")
        assert info["closed_note"] == data["closed_note"] and info["notes"] == data["notes"]


@pytest.mark.parametrize("text", [
    # 1~3차 검수의 재현 입력: 맨 앞이 결과 JSON이 아니므로 버린다(중첩 값 24h를 쓰지 않는다).
    f'{{"example":{INNER}}}\n{OK}',
    '[12" Pizza menu](https://example.com/menu)\n\n' + MENU,
    f'[1e3, "]", {INNER}]\n{OK}',
    '["Signature", 12" Pizza](https://example.com/menu)\n\n' + MENU,
    f'{{example: // note\n{INNER}\n{OK}',
    # 맨 앞이 결과 JSON이 아닌 응답
    "조회한 결과입니다.\n" + OK,
    "{장소} 정보 {}\n" + OK,
    f"[{OK}]",
    "```python\n" + OK + "\n```",
    "```json " + OK + " ```",
    "```json5\n" + OK + "\n```",
    "``` json js\n" + OK + "\n```",
    "",
    " \n\t",
    # 잘린 응답
    "```json\n" + OK,
    "```json\n" + OK[:-1] + "\n```",
    OK[:-1],
    f'{{"example": {INNER}',
    f'```json\n{{"example": {INNER}\n```\n{OK}',
    # 해석기가 처리하지 못하는 깊은 중첩도 예외 없이 버린다
    '{"a":' * 5000 + INNER + "}" * 5000,
    "```json\n" + "[" * 5000 + INNER + "]" * 5000 + "\n```",
], ids=["review1-nested-example", "review2-link-with-inch-mark", "review3-array-with-bracket-string", "review3-link-title-with-comma",
        "review3-unquoted-key", "text-before", "braces-before", "array", "other-language-block", "one-line-block", "json5-block", "two-words-language", "empty", "blank",
        "cut-code-block", "cut-object-in-closed-block", "cut-object", "cut-outer", "cut-outer-in-block", "too-deep", "too-deep-in-block"])
def test_anything_but_a_result_at_the_start_is_dropped(caplog, text):
    assert place_info.parse(text, SRC, "attraction") == place_info._not_found()
    assert drops(caplog) == ["no_json"]


def test_result_cut_at_any_position_never_exposes_nested_value():
    outer = json.dumps({"note": '괄호 } 와 " 따옴표', "examples": [1, "글", [json.loads(INNER)]], "example": json.loads(INNER), "menu": []}, ensure_ascii=False, indent=2)
    for text in (outer, f"```json\n{outer}\n```"):
        assert all(place_info._first_json(text[:end]) is None for end in range(len(text) + 1))


@pytest.mark.parametrize("before", ['[12" Pizza menu](https://example.com/menu)\n\n', '["Signature", 12" Pizza](https://example.com/menu)\n\n'],
                         ids=["review2", "review3"])
def test_link_before_the_json_is_dropped_through_the_sdk(api, caplog, before):
    """프롬프트를 어기고 JSON 앞에 링크를 쓴 응답은 버리고, 그 이유를 no_json으로 남긴다."""
    part = message(api["response"])
    part["text"] = before + MENU
    part["annotations"][0].update(start_index=0, end_index=len(before.strip()), url="https://example.com/menu")
    info = lookup("restaurant")
    assert info["status"] == "not_found" and info["menu"] == [] and drops(caplog) == ["no_json"]


def test_menu_with_citation_after_the_code_block_is_found_through_the_sdk(api, caplog):
    part = message(api["response"])
    part["text"] = MENU + "\n출처: ([Pizza menu](https://example.com/menu))"
    part["annotations"][0].update(start_index=len(MENU) + 5, end_index=len(part["text"]), url="https://example.com/menu")
    info = lookup("restaurant")
    assert info["status"] == "found" and info["menu"] == [{"name": "Pizza", "price": None}] and drops(caplog) == []


@pytest.mark.parametrize("text, sources, reason", [
    ("", SRC, "no_json"),
    ("확인하지 못했습니다.", SRC, "no_json"),
    ('{"found": true, "weekly_hours": {"mon": "09:00-18:00"}, ', SRC, "no_json"),
    ('{"weekly_hours": {"mon": "09:00-18:00"}}', SRC, "no_json"),
    (reply({**GOOD, "found": False}), SRC, "found_not_true"),
    (reply({**GOOD, "found": "true"}), SRC, "found_not_true"),
    (reply(GOOD), [], "no_citation"),
    (reply(GOOD), [{"title": "x", "url": "http://insecure.example/a"}], "no_https_citation"),
    (reply({"found": True, "weekly_hours": {"mon": "오전 9시"}, "notes": "상시 개방"}), SRC, "no_usable_value"),
])
def test_each_parse_condition_has_its_own_reason(caplog, text, sources, reason):
    assert place_info.parse(text, sources, "attraction") == place_info._not_found()
    assert drops(caplog) == [reason]


def test_lookup_conditions_have_their_own_reasons(monkeypatch, api, caplog):
    api["response"]["output"][0]["status"] = "failed"
    assert lookup()["status"] == "not_found"
    api["status"], api["response"] = 400, {"error": {"message": f"secret {PLACE['name']} https://example.com/a"}}
    assert lookup()["status"] == "error"
    monkeypatch.setenv("WEB_SEARCH_LIMIT_PER_REQUEST", "0")
    assert lookup()["search_limited"] is True
    monkeypatch.setattr(place_info, "_cache_get", lambda key: place_info._not_found())
    assert lookup()["cached"] is True
    assert drops(caplog) == ["no_completed_search", "lookup_error", "search_limit", "cached_miss"]


def test_cached_hit_leaves_no_reason(monkeypatch, api, caplog):
    monkeypatch.setattr(place_info, "_cache_get", lambda key: {**place_info._not_found(), "status": "found"})
    assert lookup()["cached"] is True and drops(caplog) == []


def test_reason_logs_have_no_place_response_or_url(api, caplog):
    for change in ({"annotations": []}, {"text": "깨진 응답 { https://example.com/b"}):
        api["response"] = fixture("web_search_with_citation")
        message(api["response"]).update(change)
        lookup()
    api["status"], api["response"] = 400, {"error": {"message": f"secret {PLACE['name']}"}}
    lookup()
    logged = "\n".join(r.getMessage() for r in caplog.records if r.name == "travel_api")
    assert logged.count("place info dropped") == 3
    for private in (PLACE["name"], PLACE["address"], "example.com", "http", "09:00", "JSON", "깨진", "secret"):
        assert private not in logged
