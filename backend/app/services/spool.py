from __future__ import annotations
from app.db import db, rows, one, log

LANDING_TAIL = "队尾"
LANDING_FRONT = "队首"
LANDINGS = (LANDING_TAIL, LANDING_FRONT)
REQUEUEABLE = ("挂起", "已取消", "已作废")


def _resolve_landing(con, landing: str | None) -> str:
    if landing is None:
        policy = one(con, "SELECT * FROM policy WHERE id=1")
        landing = (policy or {}).get("requeue_landing") or LANDING_TAIL
    if landing not in LANDINGS:
        raise ValueError(f"回列落点尺只认{LANDING_TAIL}/{LANDING_FRONT}，收到{landing!r}")
    return landing


def _queue_snapshot(con):
    """抄录当前假脱机列队形：排队作业按位次排好的作业号名册。"""
    return [
        r["id"]
        for r in con.execute(
            "SELECT id FROM jobs WHERE status='排队' ORDER BY queue_pos, id"
        ).fetchall()
    ]


def list_heads():
    with db() as con:
        return rows(con, "SELECT * FROM heads ORDER BY id")


def list_jobs():
    with db() as con:
        return rows(con, "SELECT * FROM jobs ORDER BY queue_pos, id")


def list_locks():
    with db() as con:
        return rows(
            con,
            """SELECT l.head_id, l.job_id, l.held, l.since, h.name AS head_name, h.state AS head_state
               FROM locks l JOIN heads h ON h.id = l.head_id ORDER BY l.head_id""",
        )


def get_paper():
    with db() as con:
        return one(con, "SELECT * FROM paper_path WHERE id = 1")


def get_policy():
    with db() as con:
        return one(con, "SELECT * FROM policy WHERE id = 1")


def save_policy(body: dict):
    with db() as con:
        current = one(con, "SELECT * FROM policy WHERE id = 1") or {}
        # None/缺省都视为“本次不拨落点尺”，保持现值，避免保存其它策略时带翻档位
        landing = body.get("requeue_landing") or current.get("requeue_landing", LANDING_TAIL)
        if landing not in LANDINGS:
            raise ValueError(f"回列落点尺只认{LANDING_TAIL}/{LANDING_FRONT}")
        con.execute(
            """UPDATE policy SET exclusive_mode=?, jam_fate=?, cancel_releases=?, requeue_front=?, requeue_landing=?
               WHERE id=1""",
            (
                body.get("exclusive_mode", "独占开打"),
                body.get("jam_fate", "卡纸挂起"),
                1 if body.get("cancel_releases", True) else 0,
                1 if body.get("requeue_front", False) else 0,
                landing,
            ),
        )
        log(con, "策略", "假脱机策略已保存")
        return one(con, "SELECT * FROM policy WHERE id = 1")


def set_requeue_landing(landing: str):
    """挂起区新开的回列落点尺口。与挑活口/撤出排队无关，两档不得串。"""
    if landing not in LANDINGS:
        raise ValueError(f"回列落点尺只认{LANDING_TAIL}/{LANDING_FRONT}")
    with db() as con:
        policy = one(con, "SELECT * FROM policy WHERE id = 1")
        before = (policy or {}).get("requeue_landing") or LANDING_TAIL
        if before != landing:
            con.execute("UPDATE policy SET requeue_landing=? WHERE id = 1", (landing,))
            log(con, "落点尺", f"回列落点尺口拨到{landing}（原{before}）")
        return one(con, "SELECT * FROM policy WHERE id = 1")


def enqueue(title: str, head_id: str, pages: int):
    with db() as con:
        head = one(con, "SELECT * FROM heads WHERE id=?", (head_id,))
        if not head:
            raise ValueError("机头不存在")
        mx = one(con, "SELECT COALESCE(MAX(queue_pos),0) AS m FROM jobs WHERE status IN ('排队','挂起')")
        pos = int(mx["m"]) + 1
        cur = con.execute(
            "INSERT INTO jobs(title, head_id, pages, status, queue_pos) VALUES (?,?,?,?,?)",
            (title, head_id, max(1, pages), "排队", pos),
        )
        jid = cur.lastrowid
        log(con, "入队", f"作业#{jid}《{title}》进假脱机，位次 {pos}")
        return one(con, "SELECT * FROM jobs WHERE id=?", (jid,))


def start_print(job_id: int):
    with db() as con:
        job = one(con, "SELECT * FROM jobs WHERE id=?", (job_id,))
        if not job:
            raise ValueError("作业不存在")
        if job["status"] not in ("排队", "挂起"):
            raise ValueError(f"作业状态为{job['status']}，不能开打")
        paper = one(con, "SELECT * FROM paper_path WHERE id=1")
        if paper and paper["jammed"]:
            raise ValueError("纸道卡纸，禁止开打")
        lock = one(con, "SELECT * FROM locks WHERE head_id=?", (job["head_id"],))
        if lock and lock["held"] and lock["job_id"] not in (None, job_id):
            raise ValueError("机头已被其它作业独占")
        con.execute(
            "UPDATE locks SET job_id=?, held=1, since=datetime('now') WHERE head_id=?",
            (job_id, job["head_id"]),
        )
        con.execute("UPDATE heads SET state=? WHERE id=?", ("开打中", job["head_id"]))
        con.execute(
            "UPDATE jobs SET status=?, queue_pos=0, note=? WHERE id=?",
            ("开打中", "机头独占已落闩", job_id),
        )
        con.execute(
            "UPDATE paper_path SET sheet_in_path=1, note=? WHERE id=1",
            ("纸道有张在途",),
        )
        log(con, "开打", f"作业#{job_id} 独占机头 {job['head_id']}")
        return one(con, "SELECT * FROM jobs WHERE id=?", (job_id,))


def finish_print(job_id: int):
    with db() as con:
        job = one(con, "SELECT * FROM jobs WHERE id=?", (job_id,))
        if not job:
            raise ValueError("作业不存在")
        if job["status"] != "开打中":
            raise ValueError("仅开打中作业可收口")
        paper = one(con, "SELECT * FROM paper_path WHERE id=1")
        if paper and paper["jammed"]:
            raise ValueError("卡纸未清，不能收口成功")
        con.execute(
            "UPDATE jobs SET status=?, note=? WHERE id=?",
            ("已完成", "假脱机收口", job_id),
        )
        con.execute(
            "UPDATE heads SET state=?, pages_done=pages_done+? WHERE id=?",
            ("空闲", job["pages"], job["head_id"]),
        )
        con.execute(
            "UPDATE locks SET job_id=NULL, held=0, since=NULL WHERE head_id=?",
            (job["head_id"],),
        )
        con.execute(
            "UPDATE paper_path SET sheet_in_path=0, note=? WHERE id=1",
            ("纸道清空",),
        )
        log(con, "收口", f"作业#{job_id} 完成，释放独占")
        return one(con, "SELECT * FROM jobs WHERE id=?", (job_id,))


def set_jam(jammed: bool, note: str = ""):
    with db() as con:
        policy = one(con, "SELECT * FROM policy WHERE id=1")
        con.execute(
            "UPDATE paper_path SET jammed=?, note=? WHERE id=1",
            (1 if jammed else 0, note or ("卡纸检出" if jammed else "卡纸已清")),
        )
        if jammed:
            active = rows(con, "SELECT * FROM jobs WHERE status='开打中'")
            fate = (policy or {}).get("jam_fate") or "卡纸挂起"
            for j in active:
                if fate == "卡纸作废":
                    con.execute(
                        "UPDATE jobs SET status=?, note=? WHERE id=?",
                        ("已作废", "卡纸作废", j["id"]),
                    )
                    con.execute(
                        "UPDATE locks SET job_id=NULL, held=0, since=NULL WHERE head_id=?",
                        (j["head_id"],),
                    )
                    con.execute("UPDATE heads SET state=? WHERE id=?", ("空闲", j["head_id"]))
                else:
                    con.execute(
                        "UPDATE jobs SET status=?, note=? WHERE id=?",
                        ("挂起", "卡纸挂起待清", j["id"]),
                    )
                    con.execute("UPDATE heads SET state=? WHERE id=?", ("卡纸", j["head_id"]))
            log(con, "卡纸", f"纸道卡纸 · 命运={fate}")
        else:
            for h in rows(con, "SELECT * FROM heads WHERE state='卡纸'"):
                lock = one(con, "SELECT * FROM locks WHERE head_id=?", (h["id"],))
                if lock and lock["held"]:
                    con.execute("UPDATE heads SET state=? WHERE id=?", ("开打中", h["id"]))
                else:
                    con.execute("UPDATE heads SET state=? WHERE id=?", ("空闲", h["id"]))
            log(con, "清卡", "纸道卡纸已清除")
        return one(con, "SELECT * FROM paper_path WHERE id=1")


def cancel_job(job_id: int):
    with db() as con:
        job = one(con, "SELECT * FROM jobs WHERE id=?", (job_id,))
        if not job:
            raise ValueError("作业不存在")
        if job["status"] in ("已完成", "已取消", "已作废"):
            raise ValueError("终态作业不能取消")
        policy = one(con, "SELECT * FROM policy WHERE id=1")
        release = bool((policy or {}).get("cancel_releases", 1))
        con.execute(
            "UPDATE jobs SET status=?, note=? WHERE id=?",
            ("已取消", "操作员取消", job_id),
        )
        if release or job["status"] == "开打中":
            con.execute(
                "UPDATE locks SET job_id=NULL, held=0, since=NULL WHERE head_id=? AND (job_id=? OR held=1)",
                (job["head_id"], job_id),
            )
            con.execute("UPDATE heads SET state=? WHERE id=?", ("空闲", job["head_id"]))
            con.execute(
                "UPDATE paper_path SET sheet_in_path=0, note=? WHERE id=1",
                ("取消后纸道清空",),
            )
        log(con, "取消", f"作业#{job_id} 已取消 · 释放独占={1 if release else 0}")
        return one(con, "SELECT * FROM jobs WHERE id=?", (job_id,))


def preview_requeue(job_id: int, landing: str | None = None):
    """回列确认前的队形预演：只抄队形、不写库、不记事件。
    回列确认未保存就退出，列序必须退回这里抄录的旧队形。"""
    with db() as con:
        job = one(con, "SELECT * FROM jobs WHERE id=?", (job_id,))
        if not job:
            raise ValueError("作业不存在")
        if job["status"] not in REQUEUEABLE:
            raise ValueError(f"作业状态为{job['status']}，不在挂起区，不能回列")
        landing = _resolve_landing(con, landing)
        before = _queue_snapshot(con)
        planned = _plan_for(before, job_id, landing)
        return {
            "job_id": job_id,
            "落点尺": landing,
            "回列前队形": before,
            "预演队形": planned,
            "预演首位": planned[0] if planned else None,
        }


def _plan_for(before: list[int], job_id: int, landing: str) -> list[int]:
    if landing == LANDING_FRONT:
        return [job_id, *before]
    return [*before, job_id]


def requeue_job(job_id: int, landing: str | None = None):
    with db() as con:
        job = one(con, "SELECT * FROM jobs WHERE id=?", (job_id,))
        if not job:
            raise ValueError("作业不存在")
        if job["status"] not in REQUEUEABLE:
            raise ValueError(f"作业状态为{job['status']}，不在挂起区，不能回列")
        landing = _resolve_landing(con, landing)
        before = _queue_snapshot(con)
        planned = _plan_for(before, job_id, landing)
        # 先把作业放回排队，再按落点尺预演名册重排位次：回列后队形必唯一、连续
        con.execute(
            "UPDATE jobs SET status=?, queue_pos=?, note=? WHERE id=?",
            ("排队", 0, f"回列入列·{landing}", job_id),
        )
        for idx, jid in enumerate(planned, start=1):
            con.execute("UPDATE jobs SET queue_pos=? WHERE id=? AND status='排队'", (idx, jid))
        pos = planned.index(job_id) + 1
        # 位次裁决守卫：实际队形必须与落点尺账一致，声称队尾/队首都不能串
        after = _queue_snapshot(con)
        if after != planned:
            raise ValueError("回列落点账错：实际队形与落点尺预演不符")
        positions = [
            r["queue_pos"]
            for r in con.execute(
                "SELECT queue_pos FROM jobs WHERE status='排队' ORDER BY queue_pos"
            ).fetchall()
        ]
        if sorted(set(positions)) != list(range(1, len(positions) + 1)):
            raise ValueError("回列位次裁决出错：排队位次不唯一或不连续")
        lock = one(con, "SELECT * FROM locks WHERE head_id=? AND job_id=?", (job["head_id"], job_id))
        if lock and lock["held"]:
            con.execute(
                "UPDATE locks SET job_id=NULL, held=0, since=NULL WHERE head_id=?",
                (job["head_id"],),
            )
            con.execute("UPDATE heads SET state=? WHERE id=?", ("空闲", job["head_id"]))
        log(
            con,
            "回列",
            f"作业#{job_id} 回列入列 · 落点尺={landing} · 位次={pos} · "
            f"队形首位=#{after[0] if after else '空'}",
        )
        return {
            "job": one(con, "SELECT * FROM jobs WHERE id=?", (job_id,)),
            "落点尺": landing,
            "回列前队形": before,
            "回列后队形": after,
            "队形首位": after[0] if after else None,
        }


def verify_seam():
    with db() as con:
        jobs = rows(con, "SELECT * FROM jobs ORDER BY id")
        locks = list_locks() if False else rows(
            con,
            """SELECT l.head_id, l.job_id, l.held, h.state AS head_state
               FROM locks l JOIN heads h ON h.id = l.head_id""",
        )
        paper = one(con, "SELECT * FROM paper_path WHERE id=1")
        issues = []
        for lk in locks:
            if lk["held"] and lk["job_id"]:
                j = one(con, "SELECT * FROM jobs WHERE id=?", (lk["job_id"],))
                if not j:
                    issues.append(f"独占闩挂着不存在的作业#{lk['job_id']}")
                elif j["status"] not in ("开打中", "挂起"):
                    issues.append(f"机头 {lk['head_id']} 仍占作业#{lk['job_id']}，但作业已是{j['status']}")
                if lk["head_state"] == "空闲":
                    issues.append(f"机头 {lk['head_id']} 闩仍占，态却是空闲")
            if not lk["held"] and lk["head_state"] == "开打中":
                issues.append(f"机头 {lk['head_id']} 无闩却显示开打中")
        printing = [j for j in jobs if j["status"] == "开打中"]
        if printing and paper and not paper["sheet_in_path"] and not paper["jammed"]:
            issues.append("有开打中作业，纸道却无在途张")
        queued = [j for j in jobs if j["status"] == "排队"]
        positions = [j["queue_pos"] for j in queued]
        if len(set(positions)) != len(positions):
            issues.append("假脱机列排队位次有撞号，回列位次裁决撕裂")
        listed = [
            r["id"]
            for r in con.execute(
                "SELECT id FROM jobs WHERE status='排队' ORDER BY queue_pos, id"
            ).fetchall()
        ]
        ordered = [j["id"] for j in sorted(queued, key=lambda x: (x["queue_pos"], x["id"]))]
        if ordered != listed:
            issues.append("假脱机列队形读取与位次排序不一致")
        policy = one(con, "SELECT * FROM policy WHERE id = 1")
        landing = (policy or {}).get("requeue_landing")
        if landing not in LANDINGS:
            issues.append(f"回列落点尺口值非法：{landing!r}，队尾队首两档串了")
        return {
            "一致": len(issues) == 0,
            "问题": issues,
            "作业数": len(jobs),
            "开打中": len(printing),
            "纸道卡纸": bool(paper and paper["jammed"]),
        }


def list_events(limit: int = 80):
    with db() as con:
        return rows(con, "SELECT * FROM events ORDER BY id DESC LIMIT ?", (limit,))


def queue_formation():
    """假脱机列队形旁读：队形名册、首位作业（开打手下一笔）、当前落点尺同窗返回。"""
    with db() as con:
        ids = _queue_snapshot(con)
        policy = one(con, "SELECT * FROM policy WHERE id = 1")
        return {
            "队形": ids,
            "首位作业": ids[0] if ids else None,
            "落点尺": (policy or {}).get("requeue_landing", LANDING_TAIL),
        }
