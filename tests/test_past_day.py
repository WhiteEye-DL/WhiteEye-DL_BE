"""다음 날을 불러온 뒤 지난 날 거래를 열거나 의견을 저장해도 그날 마감 기준으로 남는지 (#38 리뷰 6)."""
import sqlite3

import pytest

from whiteeye_be.replay import day_end

from .test_api import DAY, client, close_day  # noqa: F401  (client는 fixture)

NEXT = "2022-09-10"
END = day_end(DAY).isoformat()


def _save(c, tx):
    out = c.post("/api/reviews", json={"tx_id": tx, "opinion": "investigate", "reason": "거래 확인"})
    assert out.status_code == 201, out.text
    with sqlite3.connect(c.app.state.store.db_path) as db:      # in_queue · rule_ids는 응답에 없고 DB에만 남는다
        rules, in_queue = db.execute("SELECT rule_ids, in_queue FROM reviews WHERE id=?", (out.json()["id"],)).fetchone()
    return {**out.json(), "rule_ids": rules, "in_queue": bool(in_queue)}


def test_past_day_review_is_recorded_as_of_that_day(client):  # noqa: F811
    close_day(client, DAY)
    inside = client.get(f"/api/days/{DAY}/queue").json()["items"][-1]
    outside = client.get(f"/api/days/{DAY}/rule-outside").json()["items"][0]
    paths = [f"/api/transactions/{r['tx_id']}/{what}" for r in (inside, outside) for what in ("related", "case-facts")]
    same_day = [client.get(p).json() for p in paths]
    same_saved = [_save(client, r["tx_id"]) for r in (inside, outside)]

    close_day(client, NEXT)
    saved = [_save(client, r["tx_id"]) for r in (inside, outside)]
    for got, want in zip(saved, same_saved):
        for key in ("day", "in_queue", "visible_until", "related_tx_ids", "rule_ids"):
            assert got[key] == want[key], key
    assert [r["in_queue"] for r in saved] == [True, False]
    assert {r["visible_until"] for r in saved} == {END}

    for path, want in zip(paths, same_day):                 # 화면 근거도 그날 본 것과 같다
        got = client.get(path).json()
        if path.endswith("related"):
            assert got["anchor"]["review"]["opinion"] == "investigate"
            for key in ("rank", "cluster_id"):              # 순위 · 묶음도 그날 마감 목록 값 (#40 리뷰)
                assert got["anchor"][key] == want["anchor"][key], key
            got, want = ({k: d[k] for k in ("related", "n_more", "visible_until")} for d in (got, want))
        assert got == want, path


@pytest.mark.parametrize("day", [DAY, NEXT])
def test_loaded_day_is_unchanged(client, day):  # noqa: F811
    close_day(client, day)
    tx = client.get(f"/api/days/{day}/queue").json()["items"][0]["tx_id"]
    saved = _save(client, tx)
    assert saved["in_queue"] and saved["visible_until"] == day_end(day).isoformat()
