"""silkreel-05 · 争用失败测：标定班产锁双成须红。

争用面「标定班产锁」：同班次同列两请求并发抢标定，
只许一成（200 落标定章），另一须落败（409 且不留标定行、不写正式班产）。
双成即红。
"""
from __future__ import annotations

import threading

import pytest

SHIFT = "戊班"
LANE = "戊列"
LOCK_NAME = f"标定班产锁:{SHIFT}:{LANE}"


def _login(client) -> dict:
    r = client.post(
        "/api/login", json={"login_name": "reeler", "password": "silk-demo"}
    )
    assert r.status_code == 200, r.text
    return {"Authorization": f"Bearer {r.json()['token']}"}


def _open_spindle(client, auth, code: str) -> int:
    r = client.post(
        "/api/spindles",
        headers=auth,
        json={"spindle_code": code, "shift_code": SHIFT, "lane": LANE},
    )
    assert r.status_code == 200, r.text
    return r.json()["id"]


def test_concurrent_calibration_only_one_wins(client, auth, monkeypatch):
    """并发双请求：标定班产锁双成须红——只许一个 200。"""
    # 确定性争用：让标定服务在持锁事务内短暂停留，令两请求真正交叠
    import backend.spindle_cal_flow as cal_flow

    monkeypatch.setattr(cal_flow, "RACE_DELAY_SECONDS", 0.25)

    ids = [
        _open_spindle(client, auth, "箴-戊-争甲"),
        _open_spindle(client, auth, "箴-戊-争乙"),
    ]
    results: list[dict] = []
    barrier = threading.Barrier(2)

    def worker(idx: int, spindle_id: int):
        head = _login(client)
        barrier.wait()
        r = client.post(
            "/api/spindle-calibrations",
            headers=head,
            json={
                "spindle_id": spindle_id,
                "shift_code": SHIFT,
                "lane": LANE,
                "measured_rpm": 130.1 + idx * 0.2,
                "nominal_rpm": 130.0,
            },
        )
        results.append({"idx": idx, "status": r.status_code, "body": r.text})

    t0 = threading.Thread(target=worker, args=(0, ids[0]))
    t1 = threading.Thread(target=worker, args=(1, ids[1]))
    t0.start()
    t1.start()
    t0.join(timeout=15)
    t1.join(timeout=15)

    statuses = sorted(r["status"] for r in results)
    assert statuses == [200, 409], f"标定班产锁双成须红，实际 {statuses}：{results}"

    # 库内只落一枚本班本列标定章
    cals = client.get("/api/spindle-calibrations", headers=auth).json()["rows"]
    live = [c for c in cals if c["shift_code"] == SHIFT and c["lane"] == LANE]
    assert len(live) == 1, "争用落败方不得留标定行"
    winner = live[0]
    assert winner["seal_token"]

    # 争用痕迹：一 won 一 lost，且败方不得继续写正式行
    mutex = client.get("/api/mutex", headers=auth).json()
    traces = [t for t in mutex["traces"] if t["lock_name"] == LOCK_NAME]
    outcomes = {t["outcome"] for t in traces}
    assert "won" in outcomes and "lost" in outcomes

    holders = [h for h in mutex["holders"] if h["lock_name"] == LOCK_NAME]
    assert holders == [], "事务结束后标定班产锁须释放"


def test_loser_cannot_write_formal_yield(client, auth):
    """落败工位只记痕迹，不得继续写正式班产。"""
    sid = _open_spindle(client, auth, "箴-戊-锁迹")
    # 先由本班标定占锁并落章（持锁成功后即释放）
    cal = client.post(
        "/api/spindle-calibrations",
        headers=auth,
        json={
            "spindle_id": sid,
            "shift_code": SHIFT,
            "lane": LANE,
            "measured_rpm": 130.0,
            "nominal_rpm": 130.0,
        },
    )
    assert cal.status_code == 200, cal.text

    # 重复标定同班次同列即争用落败：唯一约束 + 锁双保险
    again = client.post(
        "/api/spindle-calibrations",
        headers=auth,
        json={
            "spindle_id": sid,
            "shift_code": SHIFT,
            "lane": LANE,
            "measured_rpm": 131.0,
            "nominal_rpm": 130.0,
        },
    )
    assert again.status_code in (400, 409)

    rows = client.get("/api/spindle-calibrations", headers=auth).json()["rows"]
    live = [c for c in rows if c["shift_code"] == SHIFT and c["lane"] == LANE]
    assert len(live) == 1
