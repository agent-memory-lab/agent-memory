"""记忆交付实验 | 可信进程内的请求绑定和幂等登记 · Python 3.10+

运行 python3 Memory_Delivery_Lab.py。可加 --race 运行 100 轮双连接竞争。临时库在结束时清理。
只处理“项目当前的推理池”这一确定性问题。读取时在同一快照保存凭据，
中间不占用数据库事务，交付时在同一短事务内核对并登记。

假设宿主提供可信用户、请求号、时间和受控写接口。每个请求号只签发一次，
重试沿用原票据。新请求必须重新读取。每次调用只返回状态，不重发正文。
逻辑时钟仅用于可重复地模拟时间推进，断开连接后继续保留。生产中需选择
可靠时源，协调恢复后的数据库代际，并治理摘要和交付记录的保留与擦除。
本例没有网络发送、授权委托、签名或抗数据库篡改能力。
"""

import argparse
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
import hashlib
import json
import sqlite3
from contextlib import closing, contextmanager
from dataclasses import dataclass, replace
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import uuid4


SCHEMA = """
CREATE TABLE instance (
    singleton INTEGER PRIMARY KEY CHECK(singleton = 1),
    store_id TEXT NOT NULL, tick INTEGER NOT NULL
);
CREATE TABLE scope (
    project TEXT PRIMARY KEY, pool TEXT NOT NULL, revision INTEGER NOT NULL,
    reader TEXT NOT NULL, allowed INTEGER NOT NULL, epoch INTEGER NOT NULL
);
CREATE TABLE attempt (
    id TEXT PRIMARY KEY, request_id TEXT UNIQUE NOT NULL, reader TEXT NOT NULL,
    project TEXT NOT NULL REFERENCES scope(project),
    query_hash TEXT NOT NULL, result_hash TEXT NOT NULL,
    revision INTEGER NOT NULL, epoch INTEGER NOT NULL,
    expires INTEGER NOT NULL, registered_at INTEGER
);
"""


@dataclass(frozen=True)
class Query:
    project: str = "Orion"
    field: str = "inference_pool"


@dataclass(frozen=True)
class Ticket:
    store_id: str
    attempt_id: str
    query: Query
    value: str


def digest(parts):
    return hashlib.sha256(json.dumps(parts, separators=(",", ":")).encode()).hexdigest()


def query_hash(query):
    return digest(["query/v1", query.project, query.field])


def result_hash(value):
    return digest(["answer/v1", value])


def connect(path):
    db = sqlite3.connect(path, isolation_level=None)
    db.row_factory = sqlite3.Row
    db.execute("PRAGMA foreign_keys=ON")
    return db


def initialize(db, pool):
    db.executescript(SCHEMA)
    db.execute("INSERT INTO instance VALUES(1, ?, 0)", (uuid4().hex,))
    db.executemany("INSERT INTO scope VALUES(?, ?, 1, 'Lin', 1, 0)",
                   [("Orion", pool), ("Lyra", "C")])


@contextmanager
def transaction(db):
    db.execute("BEGIN IMMEDIATE")
    try:
        yield
        db.commit()
    except BaseException:
        db.rollback()
        raise


def issue(db, reader, request_id, query=Query()):
    """从当前状态计算值。凭据只保存请求、结果摘要和服务端约束。"""
    with transaction(db):
        if query.field != "inference_pool":
            raise ValueError("仅支持查询推理池")
        s = db.execute("SELECT * FROM scope WHERE project=?", (query.project,)).fetchone()
        if s is None or reader != s["reader"] or not s["allowed"]:
            raise PermissionError("当前请求无权读取")
        if db.execute("SELECT 1 FROM attempt WHERE request_id=?", (request_id,)).fetchone():
            raise ValueError("请求号已使用，请重试原票据或发送新请求")
        store, now = db.execute("SELECT store_id, tick FROM instance").fetchone()
        ticket = Ticket(store, uuid4().hex, query, s["pool"])
        db.execute("""INSERT INTO attempt VALUES(?,?,?,?,?,?,?,?,?,NULL)""",
                   (ticket.attempt_id, request_id, reader, query.project,
                    query_hash(query), result_hash(ticket.value),
                    s["revision"], s["epoch"], now + 10))
        return ticket


def register(db, reader, request_id, ticket):
    """可信请求上下文独立传入。过期或撤权的重试也须重新读取。"""
    with transaction(db):
        store, now = db.execute("SELECT store_id, tick FROM instance").fetchone()
        if ticket.store_id != store:
            return "wrong_store"
        a = db.execute("SELECT * FROM attempt WHERE id=?", (ticket.attempt_id,)).fetchone()
        if a is None or a["request_id"] != request_id or a["reader"] != reader:
            return "wrong_request"
        if query_hash(ticket.query) != a["query_hash"]:
            return "query_changed"
        if result_hash(ticket.value) != a["result_hash"]:
            return "result_changed"

        s = db.execute("SELECT * FROM scope WHERE project=?", (a["project"],)).fetchone()
        if s is None or not s["allowed"] or reader != s["reader"] or s["epoch"] != a["epoch"]:
            return "auth_changed"
        if s["revision"] != a["revision"]:
            return "range_changed"
        if now >= a["expires"]:  # 有效区间是左闭右开
            return "expired"
        if a["registered_at"] is not None:
            return "already_registered"
        db.execute("UPDATE attempt SET registered_at=? WHERE id=?", (now, a["id"]))
        return "accepted"


# 每条写语句通过 SQLite 自动提交，变动和版本递增不可分割。
def set_access(db, allowed):
    db.execute("UPDATE scope SET allowed=?, epoch=epoch+1 WHERE project='Orion'", (allowed,))


def set_pool(db, project, value):
    db.execute("UPDATE scope SET pool=?, revision=revision+1 WHERE project=?", (value, project))


def advance(db, ticks):
    if type(ticks) is not int or ticks <= 0:
        raise ValueError("逻辑钟只能前进")
    db.execute("UPDATE instance SET tick=tick+?", (ticks,))


def check(label, actual, expected):
    if actual != expected:
        raise AssertionError(f"{label}，预期 {expected!r}，实际 {actual!r}")
    print(f"✓ {label}  →  {actual}")


def demo(folder):
    path = folder / "orion.db"
    with closing(connect(path)) as db:
        initialize(db, "A")
        first = issue(db, "Lin", "R1")
        check("读取后没有事务跨越后续处理", db.in_transaction, False)

    # 关闭并重新打开数据库，证明校验所需的凭据在进程内对象之外。
    with closing(connect(path)) as db, closing(connect(path)) as writer, \
            closing(connect(folder / "other.db")) as other:
        initialize(other, "B")
        check("项目和版本相同的其他数据库", register(other, "Lin", "R1", first), "wrong_store")
        check("请求号变化", register(db, "Lin", "R2", first), "wrong_request")
        check("读取主体变化", register(db, "Bo", "R1", first), "wrong_request")
        q2 = replace(first, query=Query(project="Lyra"))
        check("查询范围被替换", register(db, "Lin", "R1", q2), "query_changed")
        check("结果被替换", register(db, "Lin", "R1", replace(first, value="X")), "result_changed")
        set_pool(writer, "Lyra", "D")
        check("无关范围更新，重连后仍可登记", register(db, "Lin", "R1", first), "accepted")
        check("另一连接重试同一请求", register(writer, "Lin", "R1", first), "already_registered")
        n = db.execute("SELECT COUNT(registered_at) FROM attempt").fetchone()[0]
        check("重试后有效登记条数", n, 1)
        try:
            issue(db, "Lin", "R1")
        except ValueError:
            print("✓ 同一请求号不可重复签发")
        else:
            raise AssertionError("已用请求号被重复签发")

        second = issue(db, "Lin", "R2")
        advance(writer, 10)
        check("到达期限即失效", register(db, "Lin", "R2", second), "expired")
        third = issue(db, "Lin", "R3")
        set_access(writer, False)
        try:
            issue(db, "Lin", "R4")
        except PermissionError:
            print("✓ 新请求重新核权，撤权期间拒绝读取")
        else:
            raise AssertionError("撤权后仍允许签发")
        set_access(writer, True)
        check("撤销后恢复，旧授权代际失效", register(db, "Lin", "R3", third), "auth_changed")
        fourth = issue(db, "Lin", "R4")
        set_pool(writer, "Orion", "B")
        set_pool(writer, "Orion", "A")
        check("A → B → A，原范围版本已旧", register(db, "Lin", "R4", fourth), "range_changed")
        fresh = issue(db, "Lin", "R5")
        check("重新读取并产生独立凭据", register(db, "Lin", "R5", fresh), "accepted")
        check("只有 R1、R5 成功登记", [row[0] for row in db.execute(
            "SELECT request_id FROM attempt WHERE registered_at IS NOT NULL ORDER BY request_id"
        )], ["R1", "R5"])



def race(folder, rounds=100):
    """两个独立连接在屏障处等待，争取登记同一份结果。仅统计已提交的登记。"""
    path = folder / "race.db"

    def compete(start, req, ticket):
        with closing(connect(path)) as peer:
            start.wait(timeout=10)
            return register(peer, "Lin", req, ticket)

    with closing(connect(path)) as db, ThreadPoolExecutor(max_workers=2) as workers:
        initialize(db, "A")
        for n in range(rounds):
            request = f"race-{n}"
            ticket = issue(db, "Lin", request)
            start = Barrier(2)
            futures = [workers.submit(compete, start, request, ticket) for _ in range(2)]
            outcome = sorted(f.result(timeout=20) for f in futures)
            if outcome != ["accepted", "already_registered"]:
                raise AssertionError((request, outcome))
        total = db.execute("SELECT COUNT(registered_at) FROM attempt").fetchone()[0]
        check(f"并发 {rounds} 轮，每轮两次请求，最终登记总数", total, rounds)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="智能体记忆的 SQLite 交付登记实验")
    parser.add_argument("--race", action="store_true", help="运行额外的双连接竞争实验")
    args = parser.parse_args()
    with TemporaryDirectory() as work:
        demo(Path(work))
        if args.race:
            race(Path(work))
