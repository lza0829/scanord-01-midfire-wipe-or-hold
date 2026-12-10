import React, { useCallback, useEffect, useState } from "react";
import { NavLink, Route, Routes } from "react-router-dom";

async function api(path, opts) {
  const res = await fetch(path, {
    headers: { "Content-Type": "application/json" },
    ...opts,
  });
  const data = await res.json();
  if (!res.ok) throw new Error(data.summary || data.detail || res.statusText);
  return data;
}

// 右侧索引：避开纹深左栏 / 热格顶栏步骤条句式
const NAV = [
  ["/", "时序总册"],
  ["/hline", "行距刻度"],
  ["/vline", "场距刻度"],
  ["/sync", "同步脉宽"],
  ["/porch", "消隐肩宽"],
  ["/window", "有效窗格"],
  ["/coords", "坐标校尺"],
  ["/edge", "清场听边"],
  ["/synth", "综合净室"],
  ["/dual", "双册对读"],
  ["/neighbor", "邻签禁串"],
  ["/suite", "通关总页"],
  ["/guide", "使用须知"],
];

function Panel({ title, data, err, busy, onRefresh, extra }) {
  return (
    <section className="panel">
      <div className="panel-tools">
        {onRefresh && (
          <button type="button" disabled={busy} onClick={onRefresh}>
            {busy ? "处理中…" : "刷新"}
          </button>
        )}
        {extra}
      </div>
      {err && <p className="err">{err}</p>}
      {data?.ok === true && <span className="chip ok">本项过关</span>}
      {data?.ok === false && <span className="chip bad">本项未过</span>}
      <h2>{data?.title || title}</h2>
      <p className="summary">{data?.summary || (busy ? "读取中…" : "暂无数据")}</p>
      {!!data?.lines?.length && (
        <ol className="facts">
          {data.lines.map((line, i) => (
            <li key={i}>{line}</li>
          ))}
        </ol>
      )}
      {data?.report && <pre className="memo">{data.report}</pre>}
      {data?.table?.headers && (
        <table>
          <thead>
            <tr>
              {data.table.headers.map((h) => (
                <th key={h}>{h}</th>
              ))}
            </tr>
          </thead>
          <tbody>
            {(data.table.rows || []).map((row, i) => (
              <tr key={i}>
                {row.map((cell, j) => (
                  <td key={j}>{cell}</td>
                ))}
              </tr>
            ))}
          </tbody>
        </table>
      )}
    </section>
  );
}

function useUi(path, method = "GET") {
  const [data, setData] = useState(null);
  const [err, setErr] = useState("");
  const [busy, setBusy] = useState(false);
  const load = useCallback(async () => {
    setBusy(true);
    setErr("");
    try {
      const d = await api(path, method === "POST" ? { method: "POST", body: "{}" } : undefined);
      setData(d);
    } catch (e) {
      setErr(String(e.message || e));
    } finally {
      setBusy(false);
    }
  }, [path, method]);
  useEffect(() => {
    if (method === "GET") load();
  }, [load, method]);
  // 听边翻到对面后，所有观测页必须跟随同一听边重新取数。
  useEffect(() => {
    const onEdge = () => load();
    window.addEventListener("scanord:edge", onEdge);
    return () => window.removeEventListener("scanord:edge", onEdge);
  }, [load]);
  return { data, err, busy, load };
}

// 听边开关：净零重开(rst_wipe) <-> 留位续扫(rst_hold)。
function EdgeSwitch({ edge, onChanged }) {
  const [busy, setBusy] = useState(false);
  const choose = async (next) => {
    if (next === edge || busy) return;
    setBusy(true);
    try {
      await api("/api/edge", { method: "POST", body: JSON.stringify({ edge: next }) });
      await onChanged?.();
      window.dispatchEvent(new Event("scanord:edge"));
    } catch (e) {
      window.alert(String(e.message || e));
    } finally {
      setBusy(false);
    }
  };
  return (
    <div className="edge-switch" role="group" aria-label="清场听边">
      <button
        type="button"
        className={edge === "wipe" ? "on" : ""}
        disabled={busy}
        onClick={() => choose("wipe")}
        title="脉冲之后行距/场距只回开场原点，边界原点空窗（policies/rst_wipe）"
      >
        净零重开 · wipe
      </button>
      <button
        type="button"
        className={edge === "hold" ? "on" : ""}
        disabled={busy}
        onClick={() => choose("hold")}
        title="脉冲之后刻度停在脉冲前那一格，窗内集合接上旧点（policies/rst_hold）"
      >
        留位续扫 · hold
      </button>
    </div>
  );
}

function EdgeBar() {
  const [edge, setEdge] = useState(null);
  const refresh = useCallback(async () => {
    try {
      const d = await api("/api/edge");
      setEdge(d.edge || null);
    } catch {
      /* 观测面其余页面仍可用 */
    }
  }, []);
  useEffect(() => {
    refresh();
    const onEdge = () => refresh();
    window.addEventListener("scanord:edge", onEdge);
    return () => window.removeEventListener("scanord:edge", onEdge);
  }, [refresh]);
  return (
    <div className="mast-edge">
      <span className="edge-label">清场听边</span>
      <EdgeSwitch edge={edge} onChanged={refresh} />
      <span className="edge-hint">翻边后场中/更早场位的行场窗集合整份对调，坐标校尺与通关总页同边。</span>
    </div>
  );
}

function EdgePage() {
  const { data, err, busy, load } = useUi("/api/edge");
  return (
    <Panel
      title="清场听边"
      data={data}
      err={err}
      busy={busy}
      onRefresh={load}
      extra={<EdgeSwitch edge={data?.edge} onChanged={load} />}
    />
  );
}

function Page({ title, path, method = "GET", runLabel }) {
  const { data, err, busy, load } = useUi(path, method);
  return (
    <Panel
      title={title}
      data={data}
      err={err}
      busy={busy}
      onRefresh={method === "GET" ? load : undefined}
      extra={
        method === "POST" ? (
          <button type="button" disabled={busy} onClick={load}>
            {busy ? "执行中…" : runLabel || "执行"}
          </button>
        ) : null
      }
    />
  );
}

function Shell({ children }) {
  return (
    <div className="frame">
      <header className="mast">
        <div>
          <p className="eyebrow">扫描线时序工作台</p>
          <h1>场序</h1>
        </div>
        <p className="blurb">
          把行场同步、消隐肩、有效窗和综合净室摊在可核对的杂志栏里。不是队列水位台，也不是温度格网台。
        </p>
        <EdgeBar />
      </header>
      <div className="body">
        <main className="stage">{children}</main>
        <aside className="index">
          <p className="index-label">索引</p>
          <nav>
            {NAV.map(([to, label]) => (
              <NavLink key={to} to={to} end={to === "/"} className={({ isActive }) => (isActive ? "on" : "")}>
                {label}
              </NavLink>
            ))}
          </nav>
        </aside>
      </div>
      <footer className="chrono">
        <span>行拍</span>
        <i />
        <span>场拍</span>
        <i />
        <span>有效窗</span>
        <i />
        <span>综合</span>
      </footer>
    </div>
  );
}

export default function App() {
  return (
    <Shell>
      <Routes>
        <Route path="/" element={<Page title="时序总册" path="/api/catalog" />} />
        <Route path="/hline" element={<Page title="行距刻度" path="/api/hline" method="POST" runLabel="跑行距" />} />
        <Route path="/vline" element={<Page title="场距刻度" path="/api/vline" />} />
        <Route path="/sync" element={<Page title="同步脉宽" path="/api/sync" />} />
        <Route path="/porch" element={<Page title="消隐肩宽" path="/api/porch" method="POST" runLabel="跑肩宽" />} />
        <Route path="/window" element={<Page title="有效窗格" path="/api/window" />} />
        <Route path="/coords" element={<Page title="坐标校尺" path="/api/coords" />} />
        <Route path="/edge" element={<EdgePage />} />
        <Route path="/synth" element={<Page title="综合净室" path="/api/synth" method="POST" runLabel="跑综合" />} />
        <Route path="/dual" element={<Page title="双册对读" path="/api/dual" />} />
        <Route path="/neighbor" element={<Page title="邻签禁串" path="/api/neighbor" method="POST" runLabel="跑邻签" />} />
        <Route path="/suite" element={<Page title="通关总页" path="/api/suite" method="POST" runLabel="跑通关" />} />
        <Route path="/guide" element={<Page title="使用须知" path="/api/guide" />} />
      </Routes>
    </Shell>
  );
}
