"""络交班产服务（silkreel-05）。

乙路径（择定的唯一写路径，禁止双轨）：
- 班产写入闸口先查本班标定回执；标定章未落 → 只进影子班产匣，
  正式班产栏不增行（落库边界可断言：status='shadow'）。
- 本班标定章落齐后，影子匣条目齐套原子迁入正式栏：
  同一事务内删影子行、写正式行、落日志；失败整体回滚，正式区不增行。
- 小箴只认本班标定：升正回执的班次/列必须与班产行一致，昨班章拒入。

连接口径：每次调用开线程独立 SQLite 连接，与全局连接隔离，
并发争用时事务互不踩踏。
"""
from __future__ import annotations

from datetime import datetime, timezone

from backend import spindle_cal_flow, store
from backend.policy import PolicyError

SHADOW = "shadow"
FORMAL = "formal"
MIRAGE_REASON = "未标定却记络交班产"


def _own_conn():
    return store.open_db()


def _row(conn, yield_id: int) -> dict | None:
    return store.fetchone(
        conn,
        """
        SELECT y.*, sp.spindle_code
        FROM spindle_yields y
        JOIN spindles sp ON sp.id=y.spindle_id
        WHERE y.id=?
        """,
        (yield_id,),
    )


def list_formal(conn) -> list[dict]:
    own = _own_conn()
    try:
        return store.fetchall(
            own,
            "SELECT * FROM spindle_yields WHERE status=? ORDER BY id DESC",
            (FORMAL,),
        )
    finally:
        own.close()


def list_shadow(conn) -> list[dict]:
    own = _own_conn()
    try:
        return store.fetchall(
            own,
            "SELECT * FROM spindle_yields WHERE status=? ORDER BY id DESC",
            (SHADOW,),
        )
    finally:
        own.close()


def record_yield(
    conn,
    *,
    yield_code: str,
    shift_code: str,
    spindle_id: int,
    skein_count: int,
    net_kg: float,
    actor: str,
) -> dict:
    """单一写路径：按本班标定状态二选一路由，绝不同时写两处。"""
    own = _own_conn()
    try:
        spindle = spindle_cal_flow.get_spindle(own, spindle_id)
        if not spindle:
            raise LookupError("小箴不存在")
        if spindle["shift_code"] != shift_code:
            raise PolicyError("班产班次与小箴在册班次不符")
        if skein_count <= 0 or net_kg <= 0:
            raise PolicyError("班产数量须为正数")
        lane = spindle["lane"]

        dup = store.fetchone(
            own, "SELECT id FROM spindle_yields WHERE yield_code=?", (yield_code,)
        )
        if dup:
            raise PolicyError("班产编号重复，禁止重复记账")

        cal = spindle_cal_flow.current_shift_cal(own, shift_code, lane)
        now = datetime.now(timezone.utc).isoformat()

        if cal is None:
            # 标定章未落 → 影子匣待命，正式栏不落笔
            cur = own.execute(
                """INSERT INTO spindle_yields(
                     yield_code, shift_code, spindle_id, lane, skein_count, net_kg,
                     status, is_shadow, is_formal, cal_id, cal_seal_token,
                     source_shadow_id, reason, operator, recorded_at)
                   VALUES (?,?,?,?,?, ?, 'shadow',1,0, NULL,'', NULL, ?, ?,?)""",
                (
                    yield_code,
                    shift_code,
                    spindle_id,
                    lane,
                    skein_count,
                    net_kg,
                    MIRAGE_REASON,
                    actor,
                    now,
                ),
            )
            yid = cur.lastrowid
            store.write_journal(
                own,
                actor,
                "spindle_yield.shadow",
                f"yield:{yid}",
                {
                    "yield_code": yield_code,
                    "shift_code": shift_code,
                    "reason": MIRAGE_REASON,
                },
            )
            own.commit()
            return _row(own, yid)

        # 本班标定章已落 → 直接写正式栏（仍只此一处落笔）
        cur = own.execute(
            """INSERT INTO spindle_yields(
                 yield_code, shift_code, spindle_id, lane, skein_count, net_kg,
                 status, is_shadow, is_formal, cal_id, cal_seal_token,
                 source_shadow_id, reason, operator, recorded_at)
               VALUES (?,?,?,?,?, ?, 'formal',0,1, ?,?, NULL, '', ?,?)""",
            (
                yield_code,
                shift_code,
                spindle_id,
                lane,
                skein_count,
                net_kg,
                cal["id"],
                cal["seal_token"],
                actor,
                now,
            ),
        )
        yid = cur.lastrowid
        store.write_journal(
            own,
            actor,
            "spindle_yield.formal",
            f"yield:{yid}",
            {"yield_code": yield_code, "cal_seal_token": cal["seal_token"]},
        )
        own.commit()
        return _row(own, yid)
    finally:
        own.close()


def promote_shadow(
    conn,
    *,
    yield_id: int,
    seal_shift_code: str,
    seal_lane: str,
    actor: str,
) -> dict:
    """影子匣 → 正式栏：齐套原子迁入。失败整体回滚，正式区不增行。"""
    own = _own_conn()
    try:
        shadow = store.fetchone(
            own, "SELECT * FROM spindle_yields WHERE id=?", (yield_id,)
        )
        if not shadow:
            raise LookupError("班产记录不存在")
        if shadow["status"] != SHADOW:
            raise PolicyError("该班产已在正式栏，禁止重复升正")

        # 小箴只认本班标定：回执班次/列须与班产行一致，昨班章拒入
        if seal_shift_code != shadow["shift_code"] or seal_lane != shadow["lane"]:
            raise PolicyError("小箴只认本班标定回执，禁止抄昨班/别列标定章升正")
        cal = spindle_cal_flow.current_shift_cal(
            own, seal_shift_code, seal_lane
        )
        if cal is None:
            raise PolicyError("本班标定章未落，班产禁抬正式栏")

        now = datetime.now(timezone.utc).isoformat()
        # 争用面：升正与标定共用同一把标定班产锁
        lock = spindle_cal_flow.acquire_cal_lock(
            own, seal_shift_code, seal_lane, actor
        )
        try:
            cur = own.execute(
                """INSERT INTO spindle_yields(
                     yield_code, shift_code, spindle_id, lane, skein_count, net_kg,
                     status, is_shadow, is_formal, cal_id, cal_seal_token,
                     source_shadow_id, reason, operator, recorded_at)
                   VALUES (?,?,?,?,?, ?, 'formal',0,1, ?,?, ?, '', ?,?)""",
                (
                    shadow["yield_code"],
                    shadow["shift_code"],
                    shadow["spindle_id"],
                    shadow["lane"],
                    shadow["skein_count"],
                    shadow["net_kg"],
                    cal["id"],
                    cal["seal_token"],
                    shadow["id"],
                    actor,
                    now,
                ),
            )
            new_id = cur.lastrowid
            own.execute("DELETE FROM spindle_yields WHERE id=?", (yield_id,))
            store.write_journal(
                own,
                actor,
                "spindle_yield.promote",
                f"yield:{new_id}",
                {
                    "source_shadow_id": shadow["id"],
                    "shift_code": shadow["shift_code"],
                    "cal_seal_token": cal["seal_token"],
                    "lock_generation": lock["generation"],
                },
            )
            own.commit()
        except Exception:
            own.rollback()
            raise
        finally:
            spindle_cal_flow.release_cal_lock(
                own, seal_shift_code, seal_lane, actor
            )
        return _row(own, new_id)
    finally:
        own.close()


def yield_board(conn) -> dict:
    """络交页口径：逐小箴给真实标定状态，未标定不得刷可记假绿；分栏。"""
    own = _own_conn()
    try:
        spindles = spindle_cal_flow.list_spindles(own)
        rows = []
        for sp in spindles:
            cal = spindle_cal_flow.current_cal_for_spindle(own, sp)
            calibrated = 1 if cal else 0
            rows.append(
                {
                    "spindle_id": sp["id"],
                    "spindle_code": sp["spindle_code"],
                    "shift_code": sp["shift_code"],
                    "lane": sp["lane"],
                    "calibrated": calibrated,
                    "formal_recordable": calibrated,
                    "seal_token": cal["seal_token"] if cal else "",
                    "seal_shift_code": cal["shift_code"] if cal else "",
                    "status_text": (
                        "本班已标定·可记正式" if cal else "未标定·仅影子"
                    ),
                }
            )
        formal_rows = store.fetchall(
            own,
            "SELECT * FROM spindle_yields WHERE status=? ORDER BY id DESC",
            (FORMAL,),
        )
        shadow_rows = store.fetchall(
            own,
            "SELECT * FROM spindle_yields WHERE status=? ORDER BY id DESC",
            (SHADOW,),
        )
        return {
            "rows": rows,
            "formal": {"count": len(formal_rows), "rows": formal_rows},
            "shadow": {"count": len(shadow_rows), "rows": shadow_rows},
        }
    finally:
        own.close()


def yield_summary(conn) -> dict:
    own = _own_conn()
    try:
        formal_rows = store.fetchall(
            own, "SELECT * FROM spindle_yields WHERE status=?", (FORMAL,)
        )
        shadow_rows = store.fetchall(
            own, "SELECT * FROM spindle_yields WHERE status=?", (SHADOW,)
        )
        return {
            "formal_count": len(formal_rows),
            "shadow_count": len(shadow_rows),
            "formal_kg": round(sum(r["net_kg"] for r in formal_rows), 3),
            "shadow_kg": round(sum(r["net_kg"] for r in shadow_rows), 3),
        }
    finally:
        own.close()
