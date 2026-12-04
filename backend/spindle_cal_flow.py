"""小箴转速标定服务（silkreel-05）。

独核句：标定章未落，班产禁抬正式栏。小箴只认本班标定回执，
戊班禁抄昨班标定章。

争用面「标定班产锁:{班次}:{列}」经 cal_lock 服务化封装，
标定章与正式班产写入共用同一把锁，双成即红。

并发口径：每次调用开线程独立 SQLite 连接，临界区由进程内不可重入锁
串行化，DB mutex 表同步留痕；落败方 409 且不留标定行。
"""
from __future__ import annotations

import secrets
import threading
import time
from datetime import datetime, timezone

from fastapi import HTTPException

from backend import mutex, store
from backend.policy import LockConflict, PolicyError

# 争用测试夹具注入的持锁停留时长，生产默认 0（不额外睡眠）。
RACE_DELAY_SECONDS = 0.0

LOCK_PREFIX = "标定班产锁"

# 争用面权威闸门：进程内每把标定班产锁一个不可重入锁。
# 同岗并发双请求在临界区入口即被串行化，落败方立即 409，杜绝双成。
_thread_locks: dict[str, threading.Lock] = {}
_locks_guard = threading.Lock()


def cal_lock_name(shift_code: str, lane: str) -> str:
    return f"{LOCK_PREFIX}:{shift_code}:{lane}"


def _thread_lock(name: str) -> threading.Lock:
    with _locks_guard:
        lk = _thread_locks.get(name)
        if lk is None:
            lk = threading.Lock()
            _thread_locks[name] = lk
        return lk


def _own_conn():
    """线程/调用独立连接：与全局连接隔离，事务互不踩踏。"""
    return store.open_db()


# ---------- 锁争用服务（争用面唯一入口，禁止绕开） ----------
def acquire_cal_lock(conn, shift_code: str, lane: str, actor: str) -> dict:
    """非阻塞抢锁：落败统一抛 LockConflict（HTTP 409），并留 lost 痕迹。"""
    name = cal_lock_name(shift_code, lane)
    now = datetime.now(timezone.utc).isoformat()
    if not _thread_lock(name).acquire(blocking=False):
        conn.execute(
            "INSERT INTO mutex_traces(lock_name, actor, outcome, created_at) VALUES (?,?,?,?)",
            (name, actor, "lost", now),
        )
        conn.commit()
        raise LockConflict(
            f"标定班产锁被并发请求占用，{actor} 落败，禁止继续写正式行"
        )
    try:
        token = mutex.acquire(conn, name, actor)
    except HTTPException as exc:
        _thread_lock(name).release()
        raise LockConflict(
            f"标定班产锁被占用，{actor} 落败，禁止继续写正式行"
        ) from exc
    return token


def release_cal_lock(conn, shift_code: str, lane: str, actor: str) -> None:
    name = cal_lock_name(shift_code, lane)
    try:
        mutex.release(conn, name, actor)
    except HTTPException:
        pass
    try:
        _thread_lock(name).release()
    except RuntimeError:
        # 落败方本未取得进程锁，释放为无操作，不掩盖主异常
        pass


# ---------- 小箴台账 ----------
def list_spindles(conn) -> list[dict]:
    return store.fetchall(conn, "SELECT * FROM spindles ORDER BY id DESC")


def get_spindle(conn, spindle_id: int) -> dict | None:
    return store.fetchone(conn, "SELECT * FROM spindles WHERE id=?", (spindle_id,))


def open_spindle(
    conn,
    *,
    spindle_code: str,
    shift_code: str,
    lane: str,
    actor: str,
) -> dict:
    own = _own_conn()
    try:
        now = datetime.now(timezone.utc).isoformat()
        try:
            cur = own.execute(
                """INSERT INTO spindles(spindle_code, shift_code, lane, status, operator, created_at)
                   VALUES (?,?,?, '在册', ?, ?)""",
                (spindle_code, shift_code, lane, actor, now),
            )
        except Exception as exc:
            raise PolicyError(f"小箴编号重复或非法：{exc}") from exc
        sid = cur.lastrowid
        store.write_journal(
            own,
            actor,
            "spindle.open",
            f"spindle:{sid}",
            {"spindle_code": spindle_code, "shift_code": shift_code, "lane": lane},
        )
        own.commit()
        return get_spindle(own, sid)
    finally:
        own.close()


# ---------- 标定回执 ----------
def list_calibrations(conn) -> list[dict]:
    own = _own_conn()
    try:
        return store.fetchall(
            own,
            """
            SELECT k.*, sp.spindle_code
            FROM spindle_calibrations k
            JOIN spindles sp ON sp.id=k.spindle_id
            ORDER BY k.id DESC
            """,
        )
    finally:
        own.close()


def current_shift_cal(conn, shift_code: str, lane: str) -> dict | None:
    """本班本列有效标定章。只认本班，昨班章查不到即无效。"""
    own = _own_conn()
    try:
        return store.fetchone(
            own,
            """
            SELECT * FROM spindle_calibrations
            WHERE shift_code=? AND lane=? AND sealed=1
            ORDER BY id DESC LIMIT 1
            """,
            (shift_code, lane),
        )
    finally:
        own.close()


def current_cal_for_spindle(conn, spindle: dict) -> dict | None:
    return current_shift_cal(conn, spindle["shift_code"], spindle["lane"])


def calibrate(
    conn,
    *,
    spindle_id: int,
    shift_code: str,
    lane: str,
    measured_rpm: float,
    nominal_rpm: float,
    actor: str,
) -> dict:
    own = _own_conn()
    try:
        spindle = get_spindle(own, spindle_id)
        if not spindle:
            raise LookupError("小箴不存在")
        if spindle["shift_code"] != shift_code or spindle["lane"] != lane:
            raise PolicyError("标定班次/列与小箴在册不符，禁止借列标定")
        if measured_rpm <= 0 or nominal_rpm <= 0:
            raise PolicyError("转速读数非法，禁止落标定章")

        # 争用面：同班同列并发标定，进程锁串行化 + 唯一约束兜底
        lock = acquire_cal_lock(own, shift_code, lane, actor)
        try:
            existing = current_shift_cal(own, shift_code, lane)
            if existing:
                raise PolicyError("本班本列标定章已落，禁止重复标定")
            if RACE_DELAY_SECONDS:
                time.sleep(RACE_DELAY_SECONDS)

            deviation = round(
                abs(measured_rpm - nominal_rpm) / nominal_rpm * 100.0, 3
            )
            now = datetime.now(timezone.utc).isoformat()
            token = secrets.token_hex(10)
            try:
                cur = own.execute(
                    """INSERT INTO spindle_calibrations(
                         spindle_id, shift_code, lane, measured_rpm, nominal_rpm,
                         deviation_pct, sealed, seal_token, sealed_at, operator, created_at)
                       VALUES (?,?,?,?,?, ?, 1,?, ?, ?,?)""",
                    (
                        spindle_id,
                        shift_code,
                        lane,
                        measured_rpm,
                        nominal_rpm,
                        deviation,
                        token,
                        now,
                        actor,
                        now,
                    ),
                )
            except Exception as exc:
                raise PolicyError(f"本班本列标定章冲突：{exc}") from exc
            cid = cur.lastrowid
            store.write_journal(
                own,
                actor,
                "spindle.calibrate",
                f"calibration:{cid}",
                {
                    "shift_code": shift_code,
                    "lane": lane,
                    "seal_token": token,
                    "deviation_pct": deviation,
                    "lock_generation": lock["generation"],
                },
            )
            own.commit()
        except Exception:
            own.rollback()
            raise
        finally:
            release_cal_lock(own, shift_code, lane, actor)
        return store.fetchone(
            own, "SELECT * FROM spindle_calibrations WHERE id=?", (cid,)
        )
    finally:
        own.close()
