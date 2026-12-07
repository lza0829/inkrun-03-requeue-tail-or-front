import { useCallback, useEffect, useRef, useState } from "react";
import { api } from "../api";

const TAIL = "队尾";
const FRONT = "队首";

export default function Requeue() {
  const [jobs, setJobs] = useState([]);
  const [formation, setFormation] = useState(null);
  // 落点尺本地档位：只在拨尺成功后改写，刷队形不回写，保证连刷两帧不自跳
  const [landing, setLanding] = useState(TAIL);
  const [persisted, setPersisted] = useState(TAIL);
  const [preview, setPreview] = useState(null);
  const [msg, setMsg] = useState("");
  const [err, setErr] = useState("");
  const timer = useRef(null);

  const refreshFormation = useCallback(async () => {
    const f = await api.formation();
    setFormation(f);
    setPersisted(f["落点尺"]);
  }, []);

  const refresh = useCallback(async () => {
    const [j, f] = await Promise.all([api.jobs(), api.formation()]);
    setJobs(j);
    setFormation(f);
    setPersisted(f["落点尺"]);
    setLanding(f["落点尺"]);
  }, []);

  useEffect(() => {
    refresh().catch((e) => setErr(e.message));
    // 连刷队形两帧：只旁读队形，绝不回写落点尺本地档位
    timer.current = setInterval(() => {
      api.formation().then(setFormation).catch(() => {});
    }, 2000);
    return () => clearInterval(timer.current);
  }, [refresh]);

  async function 拨尺(next) {
    setErr("");
    setMsg("");
    if (next === persisted) {
      setLanding(next);
      return;
    }
    try {
      const p = await api.setLanding(next);
      setLanding(p.requeue_landing);
      setPersisted(p.requeue_landing);
      setMsg(`回列落点尺口已拨到${next}`);
      await refreshFormation();
    } catch (ex) {
      setErr(ex.message);
      setLanding(persisted); // 拨尺失败，本地档位退回
    }
  }

  async function 预演(id) {
    setErr("");
    setMsg("");
    try {
      const p = await api.previewRequeue(id, persisted);
      setPreview(p);
    } catch (ex) {
      setErr(ex.message);
    }
  }

  function 放弃预演() {
    // 回列确认未保存就退出：列序退回回列前抄录（后端从未写库，前端收起预演即可）
    setPreview(null);
    setMsg("已放弃预演，列序保持回列前抄录");
  }

  async function 确认回列() {
    if (!preview) return;
    setErr("");
    setMsg("");
    try {
      const r = await api.requeue(preview.job_id, preview["落点尺"]);
      setPreview(null);
      setMsg(
        `作业#${r.job.id} 已回列 · 落点尺=${r["落点尺"]} · 队形首位=#${r["队形首位"] ?? "空"}`,
      );
      await refresh();
    } catch (ex) {
      setErr(ex.message);
    }
  }

  const candidates = jobs.filter((j) => ["挂起", "已取消", "已作废"].includes(j.status));
  const fmt = (ids) => (ids?.length ? ids.map((x) => `#${x}`).join(" → ") : "（空列）");

  return (
    <>
      <h2>挂起区 · 回列落点尺</h2>
      <p className="lead">
        挂起作业回列入列只听本页新开的「回列落点尺口」。它不是开打手的挑活口，也不是列行内撤出排队。
        队尾让先到的 tail-anchor 仍靠前；队首让开打手下一笔先碰到回列作业。
      </p>

      <div className="panel">
        <h3 style={{ marginTop: 0, fontFamily: "var(--display)" }}>回列落点尺口</h3>
        <div className="row">
          <label>
            落点档位（控件名：回列落点尺，区别于挑活口）
            <select
              data-testid="回列落点尺口"
              value={landing}
              onChange={(e) => 拨尺(e.target.value)}
            >
              <option value={TAIL}>{TAIL}：落到队尾，tail-anchor 仍靠前</option>
              <option value={FRONT}>{FRONT}：插到队首，下一笔先碰到它</option>
            </select>
          </label>
          <span className="tag ok">当前已拨：{persisted}</span>
        </div>
      </div>

      <div className="panel">
        <h3 style={{ marginTop: 0, fontFamily: "var(--display)" }}>假脱机列队形旁读（同窗）</h3>
        {formation && (
          <table>
            <tbody>
              <tr>
                <th>当前队形</th>
                <td data-testid="队形">{fmt(formation["队形"])}</td>
              </tr>
              <tr>
                <th>队形第一位 / 开打手下一笔</th>
                <td data-testid="首位作业">
                  {formation["首位作业"] == null ? "（空列）" : `#${formation["首位作业"]}`}
                </td>
              </tr>
              <tr>
                <th>落点尺</th>
                <td data-testid="落点尺">{formation["落点尺"]}</td>
              </tr>
            </tbody>
          </table>
        )}
        <p className="muted">旁读只对队形，不代替落点尺口；合缝旁读也不能改档位。</p>
      </div>

      <div className="panel">
        <h3 style={{ marginTop: 0, fontFamily: "var(--display)" }}>挂起名册</h3>
        <table>
          <thead>
            <tr>
              <th>编号</th>
              <th>标题</th>
              <th>状态</th>
              <th>机头</th>
              <th>操作</th>
            </tr>
          </thead>
          <tbody>
            {candidates.map((j) => (
              <tr key={j.id}>
                <td>{j.id}</td>
                <td>{j.title}</td>
                <td>{j.status}</td>
                <td>{j.head_id}</td>
                <td>
                  <button type="button" className="ghost" onClick={() => 预演(j.id)}>
                    预演回列
                  </button>
                </td>
              </tr>
            ))}
            {!candidates.length && (
              <tr>
                <td colSpan={5}>挂起区或列缺一：暂无可回列作业，先停。</td>
              </tr>
            )}
          </tbody>
        </table>
      </div>

      {preview && (
        <div className="panel" data-testid="回列预演">
          <h3 style={{ marginTop: 0, fontFamily: "var(--display)" }}>
            作业#{preview.job_id} 回列预演（未保存）
          </h3>
          <table>
            <tbody>
              <tr>
                <th>落点尺</th>
                <td>{preview["落点尺"]}</td>
              </tr>
              <tr>
                <th>回列前队形</th>
                <td>{fmt(preview["回列前队形"])}</td>
              </tr>
              <tr>
                <th>预演队形</th>
                <td data-testid="预演队形">{fmt(preview["预演队形"])}</td>
              </tr>
              <tr>
                <th>预演首位</th>
                <td>{preview["预演首位"] == null ? "（空列）" : `#${preview["预演首位"]}`}</td>
              </tr>
            </tbody>
          </table>
          <p className="muted">
            预演只抄队形、不写库、不记事件。未确认就退出，列序退回回列前抄录；队形旁读不会提前变成新落点。
          </p>
          <div className="row">
            <button type="button" onClick={确认回列} data-testid="确认回列">
              确认回列（{preview["落点尺"]}）
            </button>
            <button type="button" className="ghost" onClick={放弃预演}>
              未保存退出
            </button>
          </div>
        </div>
      )}

      {msg && <p className="okmsg">{msg}</p>}
      {err && <p className="msg">{err}</p>}
    </>
  );
}
