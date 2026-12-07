import os
import tempfile
from pathlib import Path

import pytest
from fastapi.testclient import TestClient


@pytest.fixture()
def client(monkeypatch):
    tmp = tempfile.TemporaryDirectory()
    db_path = Path(tmp.name) / "test_inkrun.db"
    monkeypatch.setenv("INKRUN_DB", str(db_path))
    # 确保配置在导入应用前读到临时库路径
    import importlib

    import app.config as config
    importlib.reload(config)
    import app.db as db
    importlib.reload(db)
    import app.seed as seed
    importlib.reload(seed)
    import app.services.spool as spool
    importlib.reload(spool)
    import app.routers.api as api
    importlib.reload(api)
    import app.main as main
    importlib.reload(main)
    seed.seed_if_empty()
    with TestClient(main.app) as c:
        yield c
    tmp.cleanup()


def enqueue(client, title, head="head-a", pages=1):
    r = client.post("/api/作业", json={"title": title, "head_id": head, "pages": pages})
    assert r.status_code == 200, r.text
    return r.json()["id"]


def jam_suspend(client, job_id):
    # 开打 → 报卡纸（卡纸挂起），作业进挂起区，机头可恢复空闲
    r = client.post(f"/api/作业/{job_id}/开打")
    assert r.status_code == 200, r.text
    r = client.post("/api/纸道/卡纸", json={"jammed": True, "note": "测试卡纸"})
    assert r.status_code == 200, r.text
    r = client.post("/api/纸道/卡纸", json={"jammed": False, "note": "测试清卡"})
    assert r.status_code == 200, r.text


def queue_ids(client):
    return client.get("/api/队形").json()["队形"]


def first_id(client):
    return client.get("/api/队形").json()["首位作业"]


def set_landing(client, landing):
    r = client.put("/api/回列落点尺", json={"landing": landing})
    assert r.status_code == 200, r.text
    assert r.json()["requeue_landing"] == landing


def test_main_path_tail_keeps_anchor_first(client):
    # 主路径：入两笔（tail-anchor 先到），后笔挂起，队尾档回列
    anchor = enqueue(client, "tail-anchor")
    yi = enqueue(client, "requeue-yi")
    jam_suspend(client, yi)
    assert queue_ids(client) == [anchor]  # 挂起后队形只剩 anchor

    set_landing(client, "队尾")
    preview = client.post(f"/api/作业/{yi}/回列预演", json={}).json()
    assert preview["回列前队形"] == [anchor]
    assert preview["预演队形"] == [anchor, yi]
    assert preview["落点尺"] == "队尾"

    r = client.post(f"/api/作业/{yi}/回列", json={})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["落点尺"] == "队尾"
    assert body["回列后队形"] == [anchor, yi]
    assert body["队形首位"] == anchor
    # 队尾档：tail-anchor 仍靠前，开打手“下一笔”必须是 anchor
    assert queue_ids(client) == [anchor, yi]
    assert first_id(client) == anchor
    assert client.get("/api/队形").json()["落点尺"] == "队尾"


def test_front_landing_makes_requeue_first(client):
    anchor = enqueue(client, "tail-anchor")
    yi = enqueue(client, "requeue-yi")
    jam_suspend(client, yi)
    set_landing(client, "队首")

    preview = client.post(f"/api/作业/{yi}/回列预演", json={}).json()
    assert preview["预演队形"] == [yi, anchor]
    assert preview["预演首位"] == yi

    r = client.post(f"/api/作业/{yi}/回列", json={})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["落点尺"] == "队首"
    assert body["回列后队形"] == [yi, anchor]
    assert body["队形首位"] == yi
    # 队首档：第一位必须是 requeue-yi，开打手下一笔先碰到它
    assert queue_ids(client) == [yi, anchor]
    assert first_id(client) == yi


def test_landing_flip_reverses_order_for_bing(client):
    anchor = enqueue(client, "tail-anchor")
    bing = enqueue(client, "requeue-bing")
    jam_suspend(client, bing)

    set_landing(client, "队尾")
    client.post(f"/api/作业/{bing}/回列", json={})
    assert queue_ids(client) == [anchor, bing]

    # 口拨到对面，再挂 requeue-bing 再回列，队尾队首必须反过来
    jam_suspend(client, bing)
    set_landing(client, "队首")
    r = client.post(f"/api/作业/{bing}/回列", json={})
    assert r.status_code == 200
    assert r.json()["回列后队形"] == [bing, anchor]
    assert first_id(client) == bing


def test_flip_cancels_the_whole_ticket_if_silent(client):
    # 口翻面整单废：错误落点的回列必须被拒，队形不得被改写
    anchor = enqueue(client, "tail-anchor")
    yi = enqueue(client, "requeue-yi")
    jam_suspend(client, yi)
    set_landing(client, "队尾")
    # 传一个不在两档内的落点
    r = client.post(f"/api/作业/{yi}/回列", json={"landing": "插队中间"})
    assert r.status_code == 400
    assert queue_ids(client) == [anchor]  # 未被污染
    r = client.put("/api/回列落点尺", json={"landing": "乱档"})
    assert r.status_code == 400
    assert client.get("/api/队形").json()["落点尺"] == "队尾"


def test_preview_does_not_persist(client):
    anchor = enqueue(client, "tail-anchor")
    yi = enqueue(client, "requeue-yi")
    jam_suspend(client, yi)
    set_landing(client, "队首")
    before = queue_ids(client)
    client.post(f"/api/作业/{yi}/回列预演", json={})
    # 回列确认未保存就退出：列序退回回列前抄录，队形旁读不得提前变成新落点
    assert queue_ids(client) == before
    job = next(j for j in client.get("/api/作业").json() if j["id"] == yi)
    assert job["status"] == "挂起"
    events = client.get("/api/事记").json()
    assert not any("回列" in e["kind"] for e in events)


def test_empty_queue_single_requeue_both_landings(client):
    yi = enqueue(client, "requeue-yi")
    jam_suspend(client, yi)
    assert queue_ids(client) == []
    for landing in ("队尾", "队首"):
        jam_suspend(client, yi)  # 再次挂起
        set_landing(client, landing)
        r = client.post(f"/api/作业/{yi}/回列", json={})
        assert r.status_code == 200
        assert queue_ids(client) == [yi]
        assert first_id(client) == yi  # 空列单笔回列，两档都能入列可开


def test_other_queue_formation_untouched(client):
    # 乙列（head-b）队形在甲（head-a）回列前后各抄，不得插队误伤
    b1 = enqueue(client, "乙列-1", head="head-b")
    b2 = enqueue(client, "乙列-2", head="head-b")
    anchor = enqueue(client, "tail-anchor", head="head-a")
    yi = enqueue(client, "requeue-yi", head="head-a")
    jam_suspend(client, yi)

    def b_queue():
        jobs = client.get("/api/作业").json()
        return [j["id"] for j in jobs if j["head_id"] == "head-b" and j["status"] == "排队"]

    before_b = b_queue()
    assert before_b == [b1, b2]
    set_landing(client, "队首")
    client.post(f"/api/作业/{yi}/回列", json={})
    # 乙列相对队形（b1→b2）前后各抄，甲回列不得改写乙列内部次序
    assert b_queue() == [b1, b2]
    # 全局假脱机列：yi 插到队首，其余作业相对次序不变
    assert queue_ids(client) == [yi, b1, b2, anchor]
    assert first_id(client) == yi


def test_repeat_requeue_same_mouth_no_flip(client):
    anchor = enqueue(client, "tail-anchor")
    yi = enqueue(client, "requeue-yi")
    jam_suspend(client, yi)
    set_landing(client, "队首")
    client.post(f"/api/作业/{yi}/回列", json={})
    assert first_id(client) == yi
    # 回列后立刻再挂起同一笔再回列一次，落点口径不得翻面
    jam_suspend(client, yi)
    r = client.post(f"/api/作业/{yi}/回列", json={})
    assert r.status_code == 200
    assert r.json()["落点尺"] == "队首"
    assert first_id(client) == yi
    assert queue_ids(client) == [yi, anchor]


def test_bing2_same_mouth_stays(client):
    anchor = enqueue(client, "tail-anchor")
    bing2 = enqueue(client, "requeue-bing2")
    jam_suspend(client, bing2)
    set_landing(client, "队尾")
    client.post(f"/api/作业/{bing2}/回列", json={})
    assert queue_ids(client) == [anchor, bing2]
    jam_suspend(client, bing2)
    r = client.post(f"/api/作业/{bing2}/回列", json={})
    assert r.json()["落点尺"] == "队尾"
    assert queue_ids(client) == [anchor, bing2]


def test_starter_pick_matches_formation_same_window(client):
    # 开打手取笔与队形同窗：队首档取笔号==队形第一位；队尾档仍为 tail-anchor
    anchor = enqueue(client, "tail-anchor")
    yi = enqueue(client, "requeue-yi")
    jam_suspend(client, yi)

    set_landing(client, "队首")
    client.post(f"/api/作业/{yi}/回列", json={})
    win = client.get("/api/队形").json()
    assert win["首位作业"] == win["队形"][0] == yi
    r = client.post(f"/api/作业/{win['首位作业']}/开打")
    assert r.status_code == 200
    assert r.json()["id"] == yi

    # 收口后再来一轮队尾档
    client.post(f"/api/作业/{yi}/收口")
    jam_suspend(client, anchor)  # anchor 挂起后列空
    set_landing(client, "队尾")
    client.post(f"/api/作业/{anchor}/回列", json={})
    win = client.get("/api/队形").json()
    assert win["首位作业"] == win["队形"][0] == anchor
    r = client.post(f"/api/作业/{win['首位作业']}/开打")
    assert r.status_code == 200
    assert r.json()["id"] == anchor


def test_requeue_positions_unique_and_continuous(client):
    anchor = enqueue(client, "tail-anchor")
    mid = enqueue(client, "mid")
    yi = enqueue(client, "requeue-yi")
    jam_suspend(client, yi)
    set_landing(client, "队首")
    client.post(f"/api/作业/{yi}/回列", json={})
    jobs = {j["id"]: j for j in client.get("/api/作业").json()}
    queued = sorted((j for j in jobs.values() if j["status"] == "排队"), key=lambda j: j["queue_pos"])
    assert [j["id"] for j in queued] == [yi, anchor, mid]
    assert [j["queue_pos"] for j in queued] == [1, 2, 3]


def test_seam_clean_after_requeue(client):
    anchor = enqueue(client, "tail-anchor")
    yi = enqueue(client, "requeue-yi")
    jam_suspend(client, yi)
    set_landing(client, "队首")
    client.post(f"/api/作业/{yi}/回列", json={})
    seam = client.get("/api/合缝").json()
    assert seam["一致"] is True, seam["问题"]


def test_events_record_landing_and_requeue(client):
    yi = enqueue(client, "requeue-yi")
    jam_suspend(client, yi)
    set_landing(client, "队首")
    client.post(f"/api/作业/{yi}/回列", json={})
    events = client.get("/api/事记").json()
    kinds = [e["kind"] for e in events]
    assert "落点尺" in kinds
    assert "回列" in kinds
    requeue_event = next(e for e in events if e["kind"] == "回列")
    assert "落点尺=队首" in requeue_event["detail"]


def test_cold_reload_keeps_landing_and_formation(client, monkeypatch):
    anchor = enqueue(client, "tail-anchor")
    yi = enqueue(client, "requeue-yi")
    jam_suspend(client, yi)
    set_landing(client, "队首")
    client.post(f"/api/作业/{yi}/回列", json={})
    db_path = os.environ["INKRUN_DB"]

    # 冷加载：新进程视角重新建连接，落点尺口与队形仍在（含旧库迁移列）
    import importlib
    import app.config as config
    import app.db as db
    import app.services.spool as spool
    importlib.reload(config)
    importlib.reload(db)
    importlib.reload(spool)
    assert Path(db_path).exists()
    formation = spool.queue_formation()
    assert formation["落点尺"] == "队首"
    assert formation["队形"] == [yi, anchor]
    assert formation["首位作业"] == yi


def test_landing_control_distinct_from_pick_control(client):
    # 地狱加码：落点尺口与挑活口控件名必须不同（路由层面即不同端点）
    paths = {route.path for route in client.app.routes}
    assert "/api/回列落点尺" in paths
    assert "/api/队形" in paths
    assert f"/api/作业/{{job_id}}/开打" in paths
    assert "/api/回列落点尺" != f"/api/作业/{{job_id}}/开打"


def test_missing_suspend_or_queue_stops(client):
    # 挂起区或列缺一先停：非挂起区作业回列必须被拒
    live = enqueue(client, "still-queued")
    r = client.post(f"/api/作业/{live}/回列", json={})
    assert r.status_code == 400
    r = client.post("/api/作业/9999/回列", json={})
    assert r.status_code == 400


def test_saving_other_policy_does_not_flip_landing(client):
    # 取消栏/卡纸灯保存各自策略时不带落点字段，落点尺口径必须原样保留
    set_landing(client, "队首")
    r = client.put(
        "/api/策略",
        json={
            "exclusive_mode": "独占开打",
            "jam_fate": "卡纸挂起",
            "cancel_releases": False,
            "requeue_front": False,
        },
    )
    assert r.status_code == 200, r.text
    assert r.json()["requeue_landing"] == "队首"
    assert client.get("/api/队形").json()["落点尺"] == "队首"
    # 显式带合法落点仍可改
    r = client.put("/api/策略", json={"requeue_landing": "队尾"})
    assert r.status_code == 200
    assert r.json()["requeue_landing"] == "队尾"
