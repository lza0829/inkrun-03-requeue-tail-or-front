import { useEffect, useState } from "react";
import { api } from "../api";

export default function StartPrint() {
  const [jobs, setJobs] = useState([]);
  const [policy, setPolicy] = useState(null);
  const [formation, setFormation] = useState(null);
  const [msg, setMsg] = useState("");
  const [err, setErr] = useState("");

  async function refresh() {
    const [j, p, f] = await Promise.all([api.jobs(), api.policy(), api.formation()]);
    setJobs(j);
    setPolicy(p);
    setFormation(f);
  }

  useEffect(() => {
    refresh().catch((e) => setErr(e.message));
  }, []);

  async function start(id) {
    setErr("");
    setMsg("");
    try {
      await api.start(id);
      setMsg(`作业#${id} 已开打并落独占闩`);
      await refresh();
    } catch (ex) {
      setErr(ex.message);
    }
  }

  async function finish(id) {
    setErr("");
    setMsg("");
    try {
      await api.finish(id);
      setMsg(`作业#${id} 已收口，释放机头`);
      await refresh();
    } catch (ex) {
      setErr(ex.message);
    }
  }

  const ready = jobs
    .filter((j) => j.status === "排队" || j.status === "挂起")
    .sort((a, b) => {
      // 队形第一位（下一笔）置顶，其余按位次排
      if (a.id === formation?.["首位作业"]) return -1;
      if (b.id === formation?.["首位作业"]) return 1;
      return a.queue_pos - b.queue_pos;
    });
  const active = jobs.filter((j) => j.status === "开打中");

  return (
    <>
      <h2>开打手</h2>
      <p className="lead">
        当前独占模式：{policy ? policy.exclusive_mode : "…"}。开打会占住机头，收口才释放。
      </p>
      <div className="panel">
        <h3 style={{ marginTop: 0, fontFamily: "var(--display)" }}>队形同窗 · 下一笔</h3>
        <p data-testid="开打手队形">
          队形：
          {formation?.["队形"]?.length
            ? formation["队形"].map((x) => `#${x}`).join(" → ")
            : "（空列）"}
          {" · "}下一笔（队形第一位）：
          {formation?.["首位作业"] == null ? "无" : `#${formation["首位作业"]}`}
        </p>
        <p className="muted">
          这里的下一笔只读队形旁读；落点档位由挂起区的「回列落点尺口」决定，本页不设落点控件。
        </p>
      </div>
      <div className="panel">
        <h3 style={{ marginTop: 0, fontFamily: "var(--display)" }}>可开打</h3>
        <table>
          <thead>
            <tr>
              <th>编号</th>
              <th>标题</th>
              <th>机头</th>
              <th>状态</th>
              <th>下一笔</th>
              <th />
            </tr>
          </thead>
          <tbody>
            {ready.map((j) => (
              <tr key={j.id}>
                <td>{j.id}</td>
                <td>{j.title}</td>
                <td>{j.head_id}</td>
                <td>{j.status}</td>
                <td>
                  {j.status === "排队" && formation?.["首位作业"] === j.id && (
                    <span className="tag ok">队形第一位 · 取此笔</span>
                  )}
                </td>
                <td>
                  <button type="button" onClick={() => start(j.id)}>
                    开打
                  </button>
                </td>
              </tr>
            ))}
            {!ready.length && (
              <tr>
                <td colSpan={6}>没有排队或挂起作业</td>
              </tr>
            )}
          </tbody>
        </table>
      </div>
      <div className="panel">
        <h3 style={{ marginTop: 0, fontFamily: "var(--display)" }}>开打中</h3>
        <table>
          <thead>
            <tr>
              <th>编号</th>
              <th>标题</th>
              <th>机头</th>
              <th />
            </tr>
          </thead>
          <tbody>
            {active.map((j) => (
              <tr key={j.id}>
                <td>{j.id}</td>
                <td>{j.title}</td>
                <td>{j.head_id}</td>
                <td>
                  <button type="button" className="ghost" onClick={() => finish(j.id)}>
                    收口
                  </button>
                </td>
              </tr>
            ))}
            {!active.length && (
              <tr>
                <td colSpan={4}>当前没有开打中作业</td>
              </tr>
            )}
          </tbody>
        </table>
        {msg && <p className="okmsg">{msg}</p>}
        {err && <p className="msg">{err}</p>}
      </div>
    </>
  );
}
