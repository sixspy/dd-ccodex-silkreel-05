"""silkreel-05 · 失败测甲：未标定却记络交班产。

复现夹具「未标定却记络交班产」：
独核句——标定章未落，班产禁抬正式栏。
本文件断言：戊班小箴在本班转速标定回执缺失时，班产只许进影子匣，
正式班产区不得增行（失败测甲的反向断言：旧实现会让正式区增行）。
"""
from __future__ import annotations

import pytest

SHIFT = "戊班"
LANE = "戊列"


def _open_spindle(client, auth, code: str = "箴-戊-01") -> int:
    r = client.post(
        "/api/spindles",
        headers=auth,
        json={"spindle_code": code, "shift_code": SHIFT, "lane": LANE},
    )
    assert r.status_code == 200, r.text
    return r.json()["id"]


@pytest.fixture()
def spindle_id(client, auth):
    return _open_spindle(client, auth)


def test_uncalibrated_yield_must_not_touch_formal_board(client, auth, spindle_id):
    """夹具「未标定却记络交班产」：未标定 → 正式班产零增行，全部落影子匣。"""
    before = client.get("/api/spindle-yields/formal", headers=auth).json()
    assert before["rows"] == []

    r = client.post(
        "/api/spindle-yields",
        headers=auth,
        json={
            "yield_code": "产-戊-未标定-01",
            "shift_code": SHIFT,
            "spindle_id": spindle_id,
            "skein_count": 12,
            "net_kg": 8.4,
        },
    )
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["is_shadow"] == 1
    assert body["is_formal"] == 0
    assert body["cal_seal_token"] == ""
    assert body["reason"] == "未标定却记络交班产"

    # 失败测甲核心断言：正式班产区不增行
    formal = client.get("/api/spindle-yields/formal", headers=auth).json()
    assert formal["rows"] == [], "标定章未落，班产禁抬正式栏"

    shadow = client.get("/api/spindle-yields/shadow", headers=auth).json()
    assert len(shadow["rows"]) == 1
    row = shadow["rows"][0]
    assert row["yield_code"] == "产-戊-未标定-01"
    assert row["shift_code"] == SHIFT
    assert row["spindle_id"] == spindle_id


def test_only_current_shift_calibration_receipt_promotes(client, auth, spindle_id):
    """小箴只认本班标定：昨班标定章不得把本班影子班产升正。"""
    # 先产一条本班未标定班产 → 影子匣
    r = client.post(
        "/api/spindle-yields",
        headers=auth,
        json={
            "yield_code": "产-戊-未标定-02",
            "shift_code": SHIFT,
            "spindle_id": spindle_id,
            "skein_count": 9,
            "net_kg": 6.1,
        },
    )
    assert r.status_code == 200, r.text
    shadow_id = r.json()["id"]

    # 戊班禁抄昨班标定章：拿丁班（昨班）标定回执来升正必须被拒
    r = client.post(
        f"/api/spindle-yields/{shadow_id}/promote",
        headers=auth,
        json={"seal_shift_code": "丁班", "seal_lane": LANE},
    )
    assert r.status_code == 400
    assert "本班标定" in r.json()["detail"]

    formal = client.get("/api/spindle-yields/formal", headers=auth).json()
    assert formal["rows"] == []
    still_shadow = client.get("/api/spindle-yields/shadow", headers=auth).json()
    assert len(still_shadow["rows"]) == 1


def test_current_shift_calibration_promotes_shadow_atomically(client, auth, spindle_id):
    """本班标定章落齐后，影子班产原子迁入正式栏，影子匣移除、正式区增行。"""
    r = client.post(
        "/api/spindle-yields",
        headers=auth,
        json={
            "yield_code": "产-戊-待齐套-01",
            "shift_code": SHIFT,
            "spindle_id": spindle_id,
            "skein_count": 15,
            "net_kg": 10.2,
        },
    )
    assert r.status_code == 200, r.text
    shadow_id = r.json()["id"]

    cal = client.post(
        "/api/spindle-calibrations",
        headers=auth,
        json={
            "spindle_id": spindle_id,
            "shift_code": SHIFT,
            "lane": LANE,
            "measured_rpm": 130.4,
            "nominal_rpm": 130.0,
        },
    )
    assert cal.status_code == 200, cal.text
    seal = cal.json()["seal_token"]
    assert seal

    r = client.post(
        f"/api/spindle-yields/{shadow_id}/promote",
        headers=auth,
        json={"seal_shift_code": SHIFT, "seal_lane": LANE},
    )
    assert r.status_code == 200, r.text
    promoted = r.json()
    assert promoted["is_formal"] == 1
    assert promoted["is_shadow"] == 0
    assert promoted["cal_seal_token"] == seal

    formal = client.get("/api/spindle-yields/formal", headers=auth).json()
    assert len(formal["rows"]) == 1
    assert formal["rows"][0]["yield_code"] == "产-戊-待齐套-01"
    shadow = client.get("/api/spindle-yields/shadow", headers=auth).json()
    assert shadow["rows"] == []
