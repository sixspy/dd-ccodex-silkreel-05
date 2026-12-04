"""silkreel-05 · 失败测乙：络交页把未标定刷成可记假绿。

络交班产页必须以服务端返回的真实标定状态渲染：
未标定小箴禁止出现「可记正式班产」的假绿。
甲栏（正式班产）与乙栏（影子班产匣）必须分栏，禁止混栏刷绿。
"""
from __future__ import annotations

import pytest

SHIFT = "戊班"
LANE = "戊列"


@pytest.fixture()
def spindle_id(client, auth):
    r = client.post(
        "/api/spindles",
        headers=auth,
        json={"spindle_code": "箴-戊-假绿", "shift_code": SHIFT, "lane": LANE},
    )
    assert r.status_code == 200, r.text
    return r.json()["id"]


def test_mirage_page_never_paints_uncalibrated_formal_green(client, auth, spindle_id):
    """未标定：络交页口径必须是 formal_recordable=0（红），不得假绿。"""
    board = client.get("/api/spindle-yields/board", headers=auth).json()
    rows = [r for r in board["rows"] if r["spindle_id"] == spindle_id]
    assert rows, "络交页必须列出该小箴行"
    row = rows[0]
    assert row["shift_code"] == SHIFT
    assert row["calibrated"] == 0
    assert row["seal_token"] == ""
    # 失败测乙核心断言：未标定不得刷成可记正式班产的假绿
    assert row["formal_recordable"] == 0, "络交页把未标定刷成可记假绿"
    assert row["status_text"] == "未标定·仅影子"

    # 未标定先记一条班产，仍不得翻绿
    r = client.post(
        "/api/spindle-yields",
        headers=auth,
        json={
            "yield_code": "产-戊-假绿-01",
            "shift_code": SHIFT,
            "spindle_id": spindle_id,
            "skein_count": 7,
            "net_kg": 4.8,
        },
    )
    assert r.status_code == 200, r.text
    board = client.get("/api/spindle-yields/board", headers=auth).json()
    row = next(r for r in board["rows"] if r["spindle_id"] == spindle_id)
    assert row["formal_recordable"] == 0
    assert row["calibrated"] == 0


def test_mirage_page_turns_green_only_after_current_shift_seal(client, auth, spindle_id):
    """本班标定章落齐后才许转绿，且回执须为本班本列。"""
    cal = client.post(
        "/api/spindle-calibrations",
        headers=auth,
        json={
            "spindle_id": spindle_id,
            "shift_code": SHIFT,
            "lane": LANE,
            "measured_rpm": 129.8,
            "nominal_rpm": 130.0,
        },
    )
    assert cal.status_code == 200, cal.text
    seal = cal.json()["seal_token"]

    board = client.get("/api/spindle-yields/board", headers=auth).json()
    row = next(r for r in board["rows"] if r["spindle_id"] == spindle_id)
    assert row["calibrated"] == 1
    assert row["formal_recordable"] == 1
    assert row["seal_token"] == seal
    assert row["seal_shift_code"] == SHIFT
    assert row["status_text"] == "本班已标定·可记正式"


def test_formal_and_shadow_columns_are_separated(client, auth, spindle_id):
    """甲栏正式班产、乙栏影子匣分栏：未标定行只计入影子栏。"""
    board = client.get("/api/spindle-yields/board", headers=auth).json()
    assert set(["formal", "shadow"]).issubset(board.keys())
    assert board["formal"] == {"count": 0, "rows": []}
    assert board["shadow"]["count"] == 0

    client.post(
        "/api/spindle-yields",
        headers=auth,
        json={
            "yield_code": "产-戊-分栏-01",
            "shift_code": SHIFT,
            "spindle_id": spindle_id,
            "skein_count": 6,
            "net_kg": 4.0,
        },
    ).raise_for_status()

    board = client.get("/api/spindle-yields/board", headers=auth).json()
    assert board["formal"]["count"] == 0
    assert board["shadow"]["count"] == 1
    assert board["shadow"]["rows"][0]["yield_code"] == "产-戊-分栏-01"
    # 影子行禁止出现在正式栏
    assert all(r["is_shadow"] == 0 for r in board["formal"]["rows"])
    assert all(r["is_shadow"] == 1 for r in board["shadow"]["rows"])
