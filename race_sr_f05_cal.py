#!/usr/bin/env python3
"""race_sr_f05_cal · silkreel-05 并发双请求脚本。

争用面「标定班产锁:{班次}:{列}」：同班次同列两请求并发抢标定，
断言只许一成（200 落标定章），另一落败（409 且不留行、不写正式班产）。
双成即红（退出码 1）。

用法：
  python race_sr_f05_cal.py                # 进程内 TestClient，临时库自举
  python race_sr_f05_cal.py --base http://127.0.0.1:13340  # 打真实起栈服务
"""
from __future__ import annotations

import argparse
import json
import sys
import threading
import tempfile
from pathlib import Path

SHIFT = "戊班"
LANE = "戊列"


def _http_session(base: str | None):
    if base:
        import httpx

        client = httpx.Client(base_url=base, timeout=30)

        def call(method: str, path: str, token: str | None = None, body=None):
            headers = {"Authorization": f"Bearer {token}"} if token else {}
            r = client.request(method, path, headers=headers, json=body)
            return r.status_code, r.text
        return call

    # 进程内自举：独立临时库，与开发库隔离
    db_path = Path(tempfile.mkdtemp()) / "race_sr_f05.db"
    import os

    os.environ["SILKREEL_DB"] = str(db_path)
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    from fastapi.testclient import TestClient

    import app as app_mod
    import backend.identity as identity
    import backend.spindle_cal_flow as cal_flow

    app_mod._CONN = None
    identity._TOKENS.clear()
    cal_flow.RACE_DELAY_SECONDS = 0.3
    tc = TestClient(app_mod.app)
    tc.__enter__()

    def call(method: str, path: str, token: str | None = None, body=None):
        headers = {"Authorization": f"Bearer {token}"} if token else {}
        r = tc.request(method, path, headers=headers, json=body)
        return r.status_code, r.text
    return call


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--base", default=None, help="真实服务基址；缺省进程内自举")
    args = ap.parse_args()
    call = _http_session(args.base)

    def login() -> str:
        code, text = call(
            "POST", "/api/login",
            body={"login_name": "reeler", "password": "silk-demo"},
        )
        assert code == 200, text
        return json.loads(text)["token"]

    token = login()

    def open_spindle(code_name: str) -> int:
        code, text = call(
            "POST", "/api/spindles", token,
            {"spindle_code": code_name, "shift_code": SHIFT, "lane": LANE},
        )
        assert code == 200, text
        return json.loads(text)["id"]

    ids = [open_spindle("箴-race-甲"), open_spindle("箴-race-乙")]
    results: list[dict] = []
    barrier = threading.Barrier(2)

    def worker(idx: int, spindle_id: int):
        t = login()  # 每线程独立令牌
        barrier.wait()
        code, text = call(
            "POST", "/api/spindle-calibrations", t,
            {
                "spindle_id": spindle_id,
                "shift_code": SHIFT,
                "lane": LANE,
                "measured_rpm": 130.0 + idx * 0.3,
                "nominal_rpm": 130.0,
            },
        )
        results.append({"idx": idx, "status": code, "body": text[:200]})

    threads = [
        threading.Thread(target=worker, args=(i, ids[i])) for i in range(2)
    ]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=20)

    statuses = sorted(r["status"] for r in results)
    print("并发标定结果：", results)
    print("状态码集合：", statuses)

    ok = statuses == [200, 409]
    code, text = call("GET", "/api/spindle-calibrations", token)
    cals = [
        c for c in json.loads(text)["rows"]
        if c["shift_code"] == SHIFT and c["lane"] == LANE
    ]
    print(f"本班本列标定章落库数：{len(cals)}（须为 1）")
    ok = ok and len(cals) == 1

    code, text = call("GET", "/api/mutex", token)
    traces = [
        x for x in json.loads(text)["traces"]
        if x["lock_name"] == f"标定班产锁:{SHIFT}:{LANE}"
    ]
    outcomes = {x["outcome"] for x in traces}
    print("锁痕迹 outcome：", outcomes, "（须含 won 与 lost）")
    ok = ok and {"won", "lost"}.issubset(outcomes)

    if ok:
        print("GREEN：标定班产锁单成，落败方未写正式行。")
        return 0
    print("RED：标定班产锁双成或痕迹缺失，禁止放行。")
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
