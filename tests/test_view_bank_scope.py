"""070 고정 빌드 — 담당자 화면 · CaseFacts · 관련 거래 · RAG 입력에 070 이 관여하지 않은 정보가 섞이는지.

출처: WhiteEye-DL_AI `exp/bank070-weekend` 88fe77d `docs/result_contract/be_tests/` (양대천 초안).
BE에 옮기며 serve_070()을 은행 빌드 `build(..., view_bank="070")` 호출로 바꾸고, 고친 항목의 xfail을 지웠다.

A. 새는 경로 재현 — 전체 시야 입력을 그대로 넣으면 새는 것을 보인다(전체 시야 빌드는 그대로 둠).
B. 지켜야 할 조건 — 은행 빌드면 070이 관여하지 않은 거래가 어디에도 0건.
C. 은행 시야 판정 — ③ · ⑤ 판단 불가(D-F6), 관측 범위 문장, 전체 순위 거부. 아직 안 된 것은 xfail(strict).
"""
import json
import sqlite3
from contextlib import contextmanager

import pandas as pd
import pytest
from prometheus_client import CollectorRegistry

from whiteeye_be.build import build
from whiteeye_be.case_facts import CaseFactsIndex
from whiteeye_be.config import Settings
from whiteeye_be.contracts import load_serving
from whiteeye_be.metrics import ComplianceCollector
from whiteeye_be.prepare_model_sample import prepare_model_sample
from whiteeye_be.related import RelatedIndex
from whiteeye_be.reports import draft_from
from whiteeye_be.review_assist import AssistStore, StoredGenerator, TemplateGenerator, assist, template_opinion
from whiteeye_be.reviews import ReviewIn, ReviewStore
from whiteeye_be.seed_reviews import seed_reviews

VIEW, DAY, TX = "070", "2022-09-07", "100"
AS_OF = pd.Timestamp("2022-09-07 23:59:59")
S = Settings(k=20)

# tx, 시각, 보낸 은행(원본 문자열), 보낸 계좌(정수 은행:계좌), 받은 은행, 받은 계좌, USD
ROWS = [
    ("1", "09-05 10:00", "070", "70:A", "011", "11:P", 100), ("2", "09-05 11:00", "070", "70:A", "011", "11:Q", 100),
    ("3", "09-06 09:00", "070", "70:A", "011", "11:R", 100),
    (TX, "09-07 13:05", "070", "70:A", "011", "11:B", 1000),                   # 기준 거래
    ("101", "09-07 15:00", "070", "70:A", "011", "11:B", 10),                  # 070 의 다른 거래
    ("400", "09-07 12:00", "012", "12:X", "070", "70:A", 50),                  # 070 이 받은 거래(보임)
    # ---- 아래는 070 이 관여하지 않은 거래 ----
    ("401", "09-07 11:00", "016", "16:V", "012", "12:X", 900),                 # ③ 연쇄 2단계
    ("402", "09-07 10:00", "017", "17:W", "016", "16:V", 900),                 # ③ 연쇄 3단계
    ("200", "09-07 08:00", "012", "12:M", "011", "11:B", 700),                 # ⑤ 받는 계좌로 모임
    ("201", "09-07 08:10", "013", "13:N", "011", "11:B", 700),
    ("202", "09-07 08:20", "014", "14:O", "011", "11:B", 700),
    ("300", "09-07 14:00", "011", "11:B", "015", "15:Z", 5000),                # 받은 계좌가 다시 보냄
]
VISIBLE = {r[0] for r in ROWS if VIEW in (r[2], r[4])}
OUTSIDE = {r[0] for r in ROWS} - VISIBLE


def raw_all() -> pd.DataFrame:
    return pd.DataFrame([{
        "tx_id": t, "timestamp": pd.Timestamp("2022-" + ts), "from_bank": fb, "to_bank": tb, "sender": s, "receiver": r,
        "amount_paid": float(a), "payment_currency": "US Dollar", "amount_received": float(a),
        "receiving_currency": "US Dollar", "payment_format": "Cheque", "amount_usd": float(a),
    } for t, ts, fb, s, tb, r, a in ROWS])


def scores_for(raw: pd.DataFrame) -> pd.DataFrame:
    d = raw[raw["timestamp"] >= DAY].sort_values("tx_id", key=lambda c: c.astype(int))
    return pd.DataFrame({"tx_id": d["tx_id"], "day": DAY, "score": range(len(d), 0, -1),
                         "rank_in_day": range(1, len(d) + 1), "model_run_id": "m"}).astype({"score": float})


NO_RULES = pd.DataFrame({c: pd.Series(dtype=str) for c in ("tx_id", "rule_id", "reason_text")})


def serve(raw, out, scores=None, rules=NO_RULES):
    build(raw, scores_for(raw) if scores is None else scores, rules, S, out)
    return load_serving(out)


def serve_070(out, scores=None, rules=NO_RULES):
    """BE 은행 빌드. 원본 문자열(DATA §9-6)로 거래를 먼저 거르고, 그 뒤 색인 · 기준 · 관련 거래를 만든다.
    점수는 전체 시야 순위를 그대로 넘겨도 빌드가 070 안에서 1부터 다시 매긴다."""
    raw = raw_all()
    build(raw, scores_for(raw) if scores is None else scores, rules, S, out, view_bank=VIEW)
    return load_serving(out)


def facts_of(sv, tx=TX):
    return CaseFactsIndex(sv.txns, sv.scores, S, view_bank=sv.view_bank).build(tx, AS_OF)


def tx_ids(facts) -> set[str]:
    return ({facts["target"]["tx_id"]} | {r["tx"]["tx_id"] for r in facts["related"]}
            | {t for c in facts["criteria"] for t in c["evidence_tx_ids"]})


def met(facts) -> dict:
    return {c["id"]: c["met"] for c in facts["criteria"]}


@pytest.fixture
def full(tmp_path):
    return serve(raw_all(), tmp_path / "full")


@pytest.fixture
def bank(tmp_path):
    return serve_070(tmp_path / "bank")


# ---------------------------------------------------------------- A. 새는 경로 재현
def test_A1_full_input_leaks_into_case_facts_and_related(full):
    f = facts_of(full)
    assert {"200", "201", "202", "300", "401", "402"} <= tx_ids(f)       # 관련 거래 + ③ · ⑤ 근거
    assert met(f)[3] is True and met(f)[5] is True
    assert f["aggregates"]["receiver_in_24h_count"] == 3                 # 타행 입금만 센 값
    assert {"300", "200"} <= {i.tx_id for i in RelatedIndex(full.txns).related(TX, AS_OF, S).items}


def test_A2_subsetting_only_scores_still_leaks(tmp_path):
    """점수 파일만 070 으로 자르고 거래(raw)를 그대로 두면, 목록은 070 인데 근거는 전체 시야다."""
    raw = raw_all()
    sv = serve(raw, tmp_path / "o", scores=scores_for(raw[raw["tx_id"].isin(VISIBLE)]))
    assert set(sv.scores["tx_id"]) <= VISIBLE
    assert set(";".join(sv.close_queue["related_tx_ids"]).split(";")) & OUTSIDE
    assert tx_ids(facts_of(sv)) & OUTSIDE


def test_A3_rule_text_from_full_view_passes_the_build(tmp_path):
    """모의 규칙은 BE 밖에서 계산돼 온다. 전체 시야로 센 규칙이면 거래를 걸러도 사유 문구로 C 정보가 남는다."""
    rules = pd.DataFrame({"tx_id": [TX], "rule_id": ["R-03"], "reason_text": ["24시간 안에 여러 번 받은 계좌"]})
    sv = serve_070(tmp_path / "o", rules=rules)
    assert facts_of(sv)["aggregates"]["receiver_in_24h_count"] == 0      # 070 에서는 입금이 한 건도 안 보임
    assert sv.rule_hits["rule_id"].tolist() == ["R-03"]                  # 그래도 경보는 남음


def test_A4_old_full_view_assist_is_not_served_after_switch(full, bank, tmp_path):
    """전체 시야 때 만든 의견은 같은 DB로 070 빌드를 띄워도 나오지 않는다(양대천 #32 리뷰)."""
    db = tmp_path / "reviews.sqlite"
    AssistStore(db).add(TX, assist(facts_of(full), TemplateGenerator()), full.view_bank)
    assert AssistStore(db).latest(TX, bank.view_bank) is None
    assert "연쇄 이동" in json.dumps(AssistStore(db).latest(TX, full.view_bank)["ai_assist"], ensure_ascii=False)


# ---------------------------------------------------------------- B. 지켜야 할 조건
def test_B1_no_outside_transaction_anywhere(bank):
    assert set(bank.txns["tx_id"]) == VISIBLE
    assert set(";".join(bank.close_queue["related_tx_ids"]).split(";")) - {""} <= VISIBLE
    assert bank.minutes["n_transactions"].sum() == len(VISIBLE)
    for tx in bank.scores["tx_id"]:
        assert tx_ids(facts_of(bank, tx)) <= VISIBLE


def test_B2_rag_input_and_template_text_have_no_outside_account(bank):
    outside = {a for r in ROWS if r[0] in OUTSIDE for a in (r[3], r[5])} - {a for r in ROWS if r[0] in VISIBLE for a in (r[3], r[5])}
    f = facts_of(bank)
    body = json.dumps([f, template_opinion(f)], ensure_ascii=False)
    assert outside and not [a for a in outside if a in body]


def test_B3_filter_must_use_original_bank_string():
    """계좌 앞자리는 정수라 012 와 0012 가 섞인다. 070 은 우연히 같은 결과지만 규칙은 원본 문자열이다."""
    raw = pd.DataFrame({"from_bank": ["012", "0012"], "sender": ["12:A", "12:B"]})
    assert raw["sender"].str.startswith("12:").sum() == 2 and (raw["from_bank"] == "012").sum() == 1
    assert not raw_all()["sender"].str.startswith(VIEW + ":").any()      # "070:" 로 찾으면 0건


def test_B4_history_before_the_first_score_day_is_kept(bank):
    """점수는 9/7~8 만, 거래는 9/1 부터. 하루치만 넣으면 ④ 가 이력 부족으로 null 이 된다."""
    assert met(facts_of(bank))[4] is True
    assert facts_of(bank)["criteria"][3]["values"]["n_prior_sends"] == 3


# ---------------------------------------------------------------- C. 아직 안 된 것
def test_C1_fan_in_at_external_receiver_is_undetermined(bank):
    assert met(facts_of(bank))[5] is None


def test_C2_chain_cut_at_external_account_is_undetermined(bank):
    assert met(facts_of(bank))[3] is None


def test_C3_unknowns_say_other_banks_are_not_visible(bank):
    assert any("다른 은행" in u or "타행" in u for u in facts_of(bank)["unknowns"])


@pytest.mark.xfail(strict=True, reason="검증기(AI vendor)가 '070' · '③'을 근거 없는 숫자(UNBOUND_NUMBER)로 막음 — 템플릿에 넣어도 숨겨짐. BE는 숫자 없는 시야 문장(_VIEW_UNKNOWN)으로 대신함. 검증기가 view_bank를 알게 되면 풀 것")
def test_C4_view_limit_sentence_survives_in_template(bank):
    f = facts_of(bank)
    f["unknowns"].append("③ 연쇄 이동: 070 은행에서 상대 계좌의 앞 거래를 확인할 수 없음")
    assert any("070" in u for u in template_opinion(f)["missing_info"])


def test_C5_receiver_count_sentence_states_the_scope(bank):
    [s] = [x["text"] for x in template_opinion(facts_of(bank))["facts"] if x["text"].startswith("받는 계좌는")]
    assert "은행" in s


def test_C6_global_rank_is_rejected(tmp_path):
    sc = scores_for(raw_all()[lambda d: d["tx_id"].isin(VISIBLE)]).assign(rank_in_day=lambda d: d["rank_in_day"] + 2950)
    try:
        sv = serve_070(tmp_path / "o", scores=sc)
    except ValueError:
        return                                                          # 거부하면 좋음
    assert len(sv.close_queue), "순위가 1부터가 아닌 점수인데 오류 없이 빈 목록"


def test_C7_model_card_keeps_reference_label(tmp_path):
    src = tmp_path / "src"
    src.mkdir()
    pd.DataFrame({"tx_id": [10], "event_time": [f"{DAY} 09:10:00"], "from_bank_id": [70], "from_account": ["A"],
                  "to_bank_id": [11], "to_account": ["B"], "amount_paid": [1.0], "payment_currency": ["US Dollar"],
                  "amount_received": [1.0], "receiving_currency": ["US Dollar"], "payment_format": ["Cash"],
                  "amount_usd_est": [1.0]}).to_parquet(src / "transactions.parquet")
    pd.DataFrame({"tx_id": [10], "day": [DAY], "model_run_id": ["m"], "score_raw": [0.1],
                  "rank_in_day": [1]}).to_parquet(src / "scores.parquet")
    NO_RULES.to_parquet(src / "rule_hits.parquet")
    (src / "model_card.json").write_text(json.dumps({
        "model_run_id": "m", "model_name": "lgbm", "data_version": "v", "scenario": "C-ref", "status": "reference",
        "view_bank": VIEW}), "utf-8")
    prepare_model_sample(src, tmp_path / "in")
    card = json.loads((tmp_path / "in" / "model_card_m.json").read_text("utf-8"))
    assert (card.get("scenario"), card.get("status"), card.get("view_bank")) == ("C-ref", "reference", VIEW)


def test_C8_full_view_stored_opinion_is_not_shown(full, bank, tmp_path):
    """전체 시야 CaseFacts 로 만든 저장본. 숫자 · 거래 ID 문장은 검증기가 막지만 숫자 없는 문장은 통과한다."""
    op = template_opinion(facts_of(full))
    leak = "받는 계좌가 받은 돈을 다른 은행 계좌로 다시 보낸 흐름을 확인하세요."
    op["additional_checks"] = [leak]
    f = facts_of(bank)
    (tmp_path / f"{f['case_id']}.json").write_text(json.dumps(op, ensure_ascii=False), "utf-8")
    out = assist(f, StoredGenerator(tmp_path))
    assert leak not in json.dumps(out["ai_assist"], ensure_ascii=False)


# ---------------------------------------------------------------- D. 은행 빌드 (BE 추가)
def test_D1_view_bank_is_recorded_and_shown_in_case_facts(full, bank):
    assert bank.view_bank == VIEW and full.view_bank is None
    assert facts_of(bank)["view_bank"] == VIEW
    assert facts_of(full)["view_bank"] is None                          # 전체 시야는 null(공통 명세 §7-2)


def test_D2_rank_is_renumbered_inside_the_view(bank):
    """전체 시야 순위(1..12)를 넘겨도 070 거래만 남겨 그날 1부터 다시 매긴다. 순서는 원래 순위 그대로."""
    sc = scores_for(raw_all())
    expect = sc[sc["tx_id"].isin(VISIBLE)].sort_values("rank_in_day")["tx_id"].tolist()
    got = bank.scores[bank.scores["day"] == DAY].sort_values("rank_in_day")
    assert got["tx_id"].tolist() == expect
    assert got["rank_in_day"].tolist() == list(range(1, len(expect) + 1))


@pytest.mark.parametrize("card_view, view_bank", [(VIEW, None), (None, VIEW), ("012", VIEW)])
def test_D2b_build_stops_when_model_card_is_for_another_view(tmp_path, card_view, view_bank):
    """--view-bank를 빠뜨리면 070 모델 점수로 전체 시야 화면이 만들어진다. 카드와 다르면 멈추고 파일을 남기지 않는다."""
    raw, out = raw_all(), tmp_path / "o"
    with pytest.raises(ValueError, match="view_bank"):
        build(raw, scores_for(raw), NO_RULES, S, out, [{"model_run_id": "m", "view_bank": card_view}], view_bank=view_bank)
    assert not out.exists()


@pytest.mark.parametrize("card, view_bank", [({"view_bank": VIEW}, VIEW), ({"view_bank": None}, None), ({}, VIEW), ({}, None)])
def test_D2c_matching_or_unmarked_card_builds(tmp_path, card, view_bank):
    """시야를 적지 않은 예전 카드는 비교할 값이 없어 그대로 빌드한다."""
    raw = raw_all()
    build(raw, scores_for(raw), NO_RULES, S, tmp_path / "o", [{"model_run_id": "m", **card}], view_bank=view_bank)
    assert load_serving(tmp_path / "o").view_bank == view_bank


def test_D3_usd_rates_come_from_all_rows_when_amount_usd_is_missing(tmp_path):
    """070은 통화가 다른 거래가 없다. 환율은 거르기 전 전체 거래로 정해야 환산이 멈추지 않는다."""
    raw = raw_all().drop(columns="amount_usd")
    raw.loc[raw["tx_id"] == TX, ["payment_currency", "receiving_currency"]] = "Euro"
    fx = raw[raw["tx_id"] == "402"].index                               # 070 밖의 거래가 유일한 환율 근거
    raw.loc[fx, ["payment_currency", "amount_paid"]] = ["Euro", 450.0]
    build(raw, scores_for(raw), NO_RULES, S, tmp_path / "o", view_bank=VIEW)
    sv = load_serving(tmp_path / "o")
    assert sv.txns.set_index("tx_id").loc[TX, "amount_usd"] == 2000.0   # 1000 EUR × 2.0
    assert "402" not in set(sv.txns["tx_id"])


def test_D4_view_needs_original_bank_strings(tmp_path):
    raw = raw_all()
    with pytest.raises(ValueError, match="from_bank"):
        build(raw.drop(columns=["from_bank", "to_bank"]), scores_for(raw), NO_RULES, S, tmp_path / "a", view_bank=VIEW)
    with pytest.raises(ValueError, match="원본 문자열"):
        build(raw, scores_for(raw), NO_RULES, S, tmp_path / "b", view_bank=70)
    ints = raw.assign(from_bank=raw["from_bank"].astype(int), to_bank=raw["to_bank"].astype(int))
    with pytest.raises(ValueError, match="원본 문자열"):
        build(ints, scores_for(raw), NO_RULES, S, tmp_path / "c", view_bank=VIEW)


def test_D5_unknown_sentences_have_no_digits_so_template_keeps_them(bank):
    """판단 불가 이유는 템플릿 의견의 확인 못 한 정보로도 나가야 한다(숫자 든 문장은 템플릿이 뺀다)."""
    f = facts_of(bank)
    view_lines = [u for u in f["unknowns"] if "은행" in u]
    assert len(view_lines) >= 3                                        # 관측 범위 · ③ · ⑤
    assert set(view_lines) <= set(template_opinion(f)["missing_info"])


def _criteria_rows(rows):
    """(tx, 시각, 보낸 은행, 보낸 계좌, 받은 은행, 받은 계좌) — 070 시야 판정 단위 시험용."""
    return pd.DataFrame([{
        "tx_id": t, "timestamp": pd.Timestamp("2022-09-07 " + ts), "from_bank": fb, "sender": s,
        "to_bank": tb, "receiver": r, "amount_paid": 100.0, "amount_usd": 100.0,
    } for t, ts, fb, s, tb, r in rows])


def _met(rows, tx="T"):
    from whiteeye_be.criteria import CriteriaIndex
    return {c["id"]: c["met"] for c in CriteriaIndex(_criteria_rows(rows), view_bank=VIEW).explain(tx)}


def test_D6_chain_and_fan_in_are_false_when_every_account_is_visible():
    """070 계좌끼리만 오가면 앞 거래 · 입금이 다 보이므로 미충족은 false."""
    met_ = _met([("T", "12:00", "070", "70:A", "070", "70:B"),
                 ("1", "11:00", "070", "70:C", "070", "70:A"),           # 앞 거래 1단계, 70:C 앞은 없음
                 ("2", "10:00", "070", "70:D", "070", "70:B")])          # 받는 계좌로 모인 곳 2곳
    assert met_[3] is False and met_[5] is False


def test_D7_visible_evidence_is_true_even_through_other_banks():
    """보이는 거래만으로 조건을 채우면 true. 타행 계좌도 070과 주고받은 거래는 보인다."""
    met_ = _met([("T", "12:00", "070", "70:A", "011", "11:B"),
                 ("1", "11:00", "012", "12:X", "070", "70:A"),
                 ("2", "10:00", "070", "70:C", "012", "12:X"),
                 ("3", "09:00", "013", "13:Y", "070", "70:C"),
                 ("4", "08:00", "070", "70:D", "011", "11:B"),
                 ("5", "08:30", "070", "70:E", "011", "11:B")])
    assert met_[3] is True and met_[5] is True


def test_D8_full_view_keeps_false():
    """view_bank 없이 만든 색인(전체 시야)은 지금처럼 true/false만 낸다."""
    from whiteeye_be.criteria import CriteriaIndex
    rows = _criteria_rows([("T", "12:00", "070", "70:A", "011", "11:B"),
                           ("1", "11:00", "012", "12:X", "070", "70:A")])
    met_ = {c["id"]: c["met"] for c in CriteriaIndex(rows).explain("T")}
    assert met_[3] is False and met_[5] is False


def test_D9_api_serves_bank_view_case_facts(tmp_path):
    """서빙 폴더의 view.json이 API CaseFacts까지 이어진다. 마감 목록 · 관련 거래에도 070 밖 거래가 없다."""
    from fastapi.testclient import TestClient

    from whiteeye_be.api import create_app
    from whiteeye_be.bus import MemoryBus

    from .pipeline import Pump

    out = tmp_path / "bank"
    serve_070(out)
    app = create_app(Settings(k=20, data_dir=out, db_path=tmp_path / "r.sqlite"), bus=MemoryBus(),
                     start_ticker=False, start_consumers=False)
    with TestClient(app) as c:
        st = c.app.state
        flush = lambda: Pump(st.engine, st.serving, st.bus, run_id="whiteeye", apply=st.handle).flush()  # noqa: E731
        c.post("/api/replay/load", json={"day": DAY})
        flush()
        c.post("/api/replay/play")
        st.engine.step(86_400)
        assert flush() == ["closed"]
        f = c.get(f"/api/transactions/{TX}/case-facts").json()
        assert f["view_bank"] == VIEW and met(f)[3] is None and met(f)[5] is None
        assert tx_ids(f) <= VISIBLE
        items = c.get(f"/api/days/{DAY}/queue").json()["items"]
        assert {r["tx_id"] for r in items} <= VISIBLE and items[0]["rank"] == 1
        related = c.get(f"/api/transactions/{TX}/related").json()["related"]
        assert related and {r["row"]["tx_id"] for r in related} <= VISIBLE


# ---------------------------------------------------------------- E. 은행 시야 의견 (BE 추가, #30 남은 일)
def test_E1_bank_view_stored_opinion_is_read_from_view_folder(bank, tmp_path):
    """은행 시야 저장본은 `<폴더>/view-070/<case_id>.json`에서만 읽는다(전체 시야 저장본과 섞이지 않게)."""
    f = facts_of(bank)
    (tmp_path / "view-070").mkdir()
    (tmp_path / "view-070" / f"{f['case_id']}.json").write_text(
        json.dumps(template_opinion(f), ensure_ascii=False), "utf-8")
    assert assist(f, StoredGenerator(tmp_path))["status"] == "ready"


def test_E2_full_view_stored_opinion_stays_at_root(full, tmp_path):
    f = facts_of(full)
    (tmp_path / f"{f['case_id']}.json").write_text(json.dumps(template_opinion(f), ensure_ascii=False), "utf-8")
    assert assist(f, StoredGenerator(tmp_path))["status"] == "ready"


def test_E3_sender_and_receiver_counts_state_the_scope_and_pass_validation(bank):
    out = assist(facts_of(bank), TemplateGenerator())
    texts = [x["text"] for x in out["ai_assist"]["facts"]]
    assert any(t.startswith("보내는 계좌는 이 은행에서 보이는") for t in texts)
    assert any(t.startswith("받는 계좌는 이 은행에서 보이는") for t in texts)
    assert out["status"] == "ready"


def test_E4_full_view_count_sentences_unchanged(full):
    texts = [x["text"] for x in template_opinion(facts_of(full))["facts"]]
    assert any(t.startswith("받는 계좌는 직전 하루 동안") for t in texts)


# ---------------------------------------------------------------- F. 두 시야가 같은 DB를 쓸 때 (양대천 #32 리뷰)
def test_F1_each_view_reads_its_own_latest_opinion(full, bank, tmp_path):
    """나중에 저장한 다른 시야 의견이 먼저 저장한 내 시야 의견을 가리지 않는다."""
    store = AssistStore(tmp_path / "r.sqlite")
    of_bank, of_full = (assist(facts_of(sv), TemplateGenerator()) for sv in (bank, full))
    store.add(TX, of_bank, VIEW)
    store.add(TX, of_full, None)
    assert store.latest(TX, VIEW) == of_bank
    assert store.latest(TX, None) == of_full
    assert store.latest(TX, "012") is None


def test_F2_rows_saved_before_the_view_column_count_as_full_view(tmp_path):
    """시야 칸이 없던 DB를 열면 칸을 더하고, 예전 행은 전체 시야로 본다. 두 번 열어도 된다."""
    db = tmp_path / "old.sqlite"
    with sqlite3.connect(db) as c:
        c.execute("CREATE TABLE review_assist (id INTEGER PRIMARY KEY AUTOINCREMENT,"
                  " tx_id TEXT NOT NULL, body TEXT NOT NULL, created_at TEXT NOT NULL)")
        c.execute("INSERT INTO review_assist (tx_id, body, created_at) VALUES (?,?,?)", (TX, '{"old": true}', "t"))
    AssistStore(db)
    store = AssistStore(db)
    assert store.latest(TX, None) == {"old": True}
    assert store.latest(TX, VIEW) is None


def test_F3_full_view_opinion_is_not_in_bank_screen_or_report(full, tmp_path):
    """전체 시야 의견이 든 DB로 070을 띄워도 조회는 404, 새 보고서에는 ③ · ⑤ 문장이 없다."""
    from fastapi.testclient import TestClient

    from whiteeye_be.api import create_app
    from whiteeye_be.bus import MemoryBus

    from .pipeline import Pump

    out, db = tmp_path / "bank", tmp_path / "r.sqlite"
    serve_070(out)
    leaked = assist(facts_of(full), TemplateGenerator())
    AssistStore(db).add(TX, leaked, None)
    app = create_app(Settings(k=20, data_dir=out, db_path=db), bus=MemoryBus(),
                     start_ticker=False, start_consumers=False)
    with TestClient(app) as c:
        st = c.app.state
        flush = lambda: Pump(st.engine, st.serving, st.bus, run_id="whiteeye", apply=st.handle).flush()  # noqa: E731
        c.post("/api/replay/load", json={"day": DAY})
        flush()
        c.post("/api/replay/play")
        st.engine.step(86_400)
        assert flush() == ["closed"]
        path = f"/api/transactions/{TX}/review-assist"
        assert c.get(path).status_code == 404
        assert c.post("/api/reviews", json={"tx_id": TX, "opinion": "investigate", "reason": "확인"}).status_code == 201
        report = c.post("/api/reports", json={"tx_id": TX})
        assert report.status_code == 201
        basis = report.json()["sections"]["5_suspicion_basis"]
        assert basis["ai_generator"] is None                            # 다른 시야 의견을 쓰지 않음
        leaked_texts = [s["text"] for s in leaked["ai_assist"]["criteria"]]
        assert leaked_texts and not [s for s in leaked_texts if s in basis["narrative"]]
        # 070 시야로 새로 만들면 그 의견이 나온다
        assert c.post(path).status_code == 200
        assert c.get(path).status_code == 200
        assert st.assists.latest(TX, VIEW) is not None and st.assists.latest(TX, None) == leaked


# ---------------------------------------------------------------- G. 모의 보고서도 시야별로 (#32 남은 일)
@contextmanager
def _served(data_dir, db, reason="확인 필요"):
    """서빙 폴더를 띄워 하루를 마감하고 TX에 담당자 의견(reason)까지 저장한 API. reason=None이면 의견은 안 남긴다."""
    from fastapi.testclient import TestClient

    from whiteeye_be.api import create_app
    from whiteeye_be.bus import MemoryBus

    from .pipeline import Pump

    app = create_app(Settings(k=20, data_dir=data_dir, db_path=db), bus=MemoryBus(),
                     start_ticker=False, start_consumers=False)
    with TestClient(app) as c:
        st = c.app.state
        flush = lambda: Pump(st.engine, st.serving, st.bus, run_id="whiteeye", apply=st.handle).flush()  # noqa: E731
        c.post("/api/replay/load", json={"day": DAY})
        flush()
        c.post("/api/replay/play")
        st.engine.step(86_400)
        assert flush() == ["closed"]
        if reason is not None:
            assert _review(c, reason).status_code == 201
        yield c


def _review(c, reason):
    return c.post("/api/reviews", json={"tx_id": TX, "opinion": "investigate", "reason": reason})


def _edit(c, rid, base, text):
    return c.put(f"/api/reports/{rid}", json={"author": "담당자A", "reviewer_narrative": text,
                                              "edit_reason": "보충", "base_version": base})


def _new_report(c):
    res = c.post("/api/reports", json={"tx_id": TX})
    assert res.status_code == 201, res.text
    return res.json()


def _basis(report):
    return report["sections"]["5_suspicion_basis"]


def test_G1_bank_view_does_not_find_full_view_report(full, bank, tmp_path):
    """전체 시야 보고서가 든 DB로 070을 띄우면 거래 조회 · 버전 조회 · 수정 모두 404이고, 원래 보고서는 그대로다."""
    db = tmp_path / "r.sqlite"
    with _served(tmp_path / "full", db) as c:
        of_full = _new_report(c)
    rid = of_full["report_id"]
    with _served(tmp_path / "bank", db) as c:
        assert c.get(f"/api/transactions/{TX}/report").status_code == 404
        assert c.get(f"/api/reports/{rid}/versions").status_code == 404
        assert _edit(c, rid, 1, "070에서 고침").status_code == 404
    with _served(tmp_path / "full", db) as c:
        assert c.get(f"/api/reports/{rid}/versions").json() == [of_full]


def test_G2_both_views_keep_their_own_report_in_one_db(full, bank, tmp_path):
    """같은 거래라도 시야마다 보고서를 만들고 고칠 수 있고, 버전이 서로 섞이지 않는다."""
    db = tmp_path / "r.sqlite"
    with _served(tmp_path / "full", db) as c:
        full_v1 = _new_report(c)
    with _served(tmp_path / "bank", db) as c:
        bank_v1 = _new_report(c)
        assert {3, 5}.isdisjoint(x["id"] for x in _basis(bank_v1)["criteria"])
        again = c.post("/api/reports", json={"tx_id": TX})
        assert again.status_code == 409 and bank_v1["report_id"] in again.json()["detail"]
        bank_v2 = _edit(c, bank_v1["report_id"], 1, "070에서 고침").json()
        assert bank_v2["version"] == 2
    with _served(tmp_path / "full", db) as c:
        assert c.get(f"/api/transactions/{TX}/report").json() == full_v1
        assert c.get(f"/api/reports/{bank_v1['report_id']}/versions").status_code == 404
        full_v2 = _edit(c, full_v1["report_id"], 1, "전체에서 고침").json()
        assert c.get(f"/api/reports/{full_v1['report_id']}/versions").json() == [full_v1, full_v2]
    with _served(tmp_path / "bank", db) as c:
        assert c.get(f"/api/transactions/{TX}/report").json() == bank_v2
        assert c.get(f"/api/reports/{bank_v1['report_id']}/versions").json() == [bank_v1, bank_v2]


def test_G3_report_ids_differ_by_view_and_full_view_id_is_unchanged(full, bank):
    review = {"opinion": "investigate", "reason": "확인", "created_at": "t", "by": None}
    ids = [draft_from(facts_of(sv), review, "t")["report_id"] for sv in (full, bank)]
    assert ids == ["R-C-20220907-100", "R-view-070-C-20220907-100"]


def test_G4_reports_saved_before_the_view_column_count_as_full_view(full, bank, tmp_path):
    """시야 칸이 없던 DB를 열어도 예전 보고서는 전체 시야에서 그대로 읽고 고치며, 070에서는 안 보인다."""
    db = tmp_path / "old.sqlite"
    review = {"opinion": "investigate", "reason": "확인", "created_at": "t", "by": None}
    old = draft_from(facts_of(full), review, "2026-12-10T10:00:00")
    with sqlite3.connect(db) as c:
        c.execute("CREATE TABLE reports (report_id TEXT NOT NULL, version INTEGER NOT NULL, tx_id TEXT NOT NULL,"
                  " body TEXT NOT NULL, created_at TEXT NOT NULL, PRIMARY KEY (report_id, version))")
        c.execute("INSERT INTO reports VALUES (?,?,?,?,?)",
                  (old["report_id"], 1, TX, json.dumps(old, ensure_ascii=False), old["created_at"]))
    with _served(tmp_path / "bank", db) as c:
        assert c.get(f"/api/transactions/{TX}/report").status_code == 404
        _new_report(c)
    with _served(tmp_path / "full", db) as c:      # 두 번째로 열어도 칸을 또 더하지 않는다
        assert c.get(f"/api/transactions/{TX}/report").json() == old
        assert c.post("/api/reports", json={"tx_id": TX}).status_code == 409
        v2 = _edit(c, old["report_id"], 1, "이어서 고침").json()
        assert c.get(f"/api/reports/{old['report_id']}/versions").json() == [old, v2]


# ---------------------------------------------------------------- H. 담당자 의견 · 마감 기록도 시야별로 (#33 남은 일)
def _review_in_queue(c):
    items = c.get(f"/api/days/{DAY}/queue").json()["items"]
    return next(r["review"] for r in items if r["tx_id"] == TX)


def _reasons(rows):
    return [r["reason"] for r in rows]


def test_H1_full_view_opinion_is_not_in_bank_screen_or_report(full, bank, tmp_path):
    """전체 시야 의견은 070 목록 · 의견 목록 · 이력 · 보고서에 안 나오고, 070 의견도 전체 시야에 안 나온다."""
    db = tmp_path / "r.sqlite"
    with _served(tmp_path / "full", db, "전체에서 본 사유"):
        pass
    with _served(tmp_path / "bank", db, None) as c:
        assert _review_in_queue(c) is None
        assert c.get("/api/reviews", params={"day": DAY}).json() == []
        assert c.get(f"/api/reviews/{TX}/history").json() == []
        assert c.post("/api/reports", json={"tx_id": TX}).status_code == 409    # 070 담당자 의견이 먼저
        assert _review(c, "070에서 본 사유").status_code == 201
        assert _basis(_new_report(c))["reviewer_opinion"]["reason"] == "070에서 본 사유"
    with _served(tmp_path / "full", db, None) as c:
        assert _review_in_queue(c) is not None
        assert _reasons(c.get("/api/reviews").json()) == ["전체에서 본 사유"]
        assert _reasons(c.get(f"/api/reviews/{TX}/history").json()) == ["전체에서 본 사유"]
        assert _basis(_new_report(c))["reviewer_opinion"]["reason"] == "전체에서 본 사유"


def _metric(store, name, **labels):
    registry = CollectorRegistry()
    registry.register(ComplianceCollector(store))
    return registry.get_sample_value(f"whiteeye_{name}", {"sample": "false", **labels})


def _opinion(store, tx):
    store.add(ReviewIn(tx_id=tx, opinion="exclude", reason="정상 거래로 확인"), DAY, [], f"{DAY}T23:59:59", None)


def test_H2_closing_one_view_keeps_the_other_views_review_metrics(tmp_path):
    """070을 마감해도 전체 시야 마감 기록이 지워지지 않고, 미검토 건수는 자기 시야 의견만 센다."""
    db = tmp_path / "r.sqlite"
    of_full, of_bank = ReviewStore(db), ReviewStore(db, VIEW)
    of_full.capture_day(DAY, [(str(i), [], True) for i in range(5)] + [("9", ["R-02"], False)])
    _opinion(of_full, "0")
    of_bank.capture_day(DAY, [(str(i), [], True) for i in range(3)])
    of_bank.capture_day(DAY, [(str(i), [], True) for i in range(3)])      # 다시 마감해도 두 번 세지 않음
    assert _metric(of_bank, "queue_pending", day=DAY) == 3
    assert _metric(of_bank, "rule_outside", day=DAY) == 0
    assert _metric(of_full, "queue_pending", day=DAY) == 4
    assert _metric(of_full, "rule_outside", day=DAY) == 1


def test_H3_sample_rows_are_shown_in_every_view(tmp_path):
    """예시 데이터(sample=true)는 시야와 무관한 대시보드 예시라 어느 시야로 띄워도 보인다."""
    db = tmp_path / "r.sqlite"
    seed_reviews(ReviewStore(db), days=2, seed=7)
    assert [len(x) for x in ReviewStore(db, VIEW).compliance_snapshot()] == \
           [len(x) for x in ReviewStore(db).compliance_snapshot()] != [0, 0, 0]


def test_H4_opinions_and_closes_saved_before_the_view_column_count_as_full_view(tmp_path):
    """시야 칸이 없던 DB를 열어도 예전 의견 · 마감 기록은 전체 시야에 그대로 남는다. 두 번 열어도 된다."""
    db = tmp_path / "old.sqlite"
    with sqlite3.connect(db) as c:
        c.executescript(f"""
            CREATE TABLE reviews (id INTEGER PRIMARY KEY AUTOINCREMENT, tx_id TEXT NOT NULL, day TEXT NOT NULL,
              opinion TEXT NOT NULL, reason TEXT NOT NULL, related_tx_ids TEXT NOT NULL, visible_until TEXT NOT NULL,
              alert_received_at TEXT, created_at TEXT NOT NULL);
            CREATE TABLE compliance_days (day TEXT NOT NULL, is_sample INTEGER NOT NULL, closed_at REAL NOT NULL,
              PRIMARY KEY (day, is_sample));
            CREATE TABLE compliance_alerts (day TEXT NOT NULL, is_sample INTEGER NOT NULL, tx_id TEXT NOT NULL,
              rule_ids TEXT NOT NULL, in_queue INTEGER NOT NULL, PRIMARY KEY (day, is_sample, tx_id));
            INSERT INTO reviews VALUES (1, '{TX}', '{DAY}', 'exclude', '예전 사유', '[]', 't', NULL, '2026-12-10T10:00:00');
            INSERT INTO compliance_days VALUES ('{DAY}', 0, 123.0);
            INSERT INTO compliance_alerts VALUES ('{DAY}', 0, '{TX}', '[]', 1), ('{DAY}', 0, '101', '[]', 1);
        """)
    of_bank = ReviewStore(db, VIEW)
    assert of_bank.history(TX) == [] and _metric(of_bank, "queue_pending", day=DAY) is None
    of_bank.capture_day(DAY, [(TX, [], True)])
    of_full = ReviewStore(db)
    assert _reasons(of_full.history(TX)) == ["예전 사유"]
    assert _metric(of_full, "queue_pending", day=DAY) == 1
    assert _metric(of_full, "review_day_closed_timestamp_seconds", day=DAY) == 123.0
