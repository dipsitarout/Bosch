import { useEffect, useState } from "react";
import { NavLink, Route, Routes, useLocation } from "react-router-dom";
import { api, Product } from "./api";
import { PulseMark } from "./components/PulseMark";
import Overview from "./pages/Overview";
import LiveMonitoring from "./pages/LiveMonitoring";
import LogExplorer from "./pages/LogExplorer";
import EventIntelligence from "./pages/EventIntelligence";
import EngineAnomaly from "./pages/EngineAnomaly";
import Predictive from "./pages/Predictive";
import Correlation from "./pages/Correlation";
import RCA from "./pages/RCA";
import Advisor from "./pages/Advisor";
import Recommendations from "./pages/Recommendations";
import ScenarioLab from "./pages/ScenarioLab";
import ModelEvaluation from "./pages/ModelEvaluation";
import Agents from "./pages/Agents";
import Settings from "./pages/Settings";
import ControlRoom from "./pages/ControlRoom";

/* Part 11: exactly these 14 sidebar items, in this order. */
export const NAV: [string, string][] = [
  ["/", "Overview"], ["/live", "Live Monitoring"], ["/logs", "Log Explorer"], ["/events", "Event Intelligence"],
  ["/anomaly", "Anomaly Detection"], ["/predict", "Predictive Intelligence"], ["/correlation", "Incident Correlation"],
  ["/rca", "Root Cause Analysis"], ["/advisor", "AI Advisor"], ["/recommendations", "Recommendations"],
  ["/scenarios", "Scenario Lab"], ["/evaluation", "Model Evaluation"], ["/agents", "Agent Activity"], ["/settings", "System Settings"],
];

export default function App() {
  const [product, setProduct] = useState<Product | null>(null);
  const [st, setSt] = useState<{ loaded: boolean; last?: string } | null>(null);
  const [open, setOpen] = useState(false);
  const loc = useLocation();
  useEffect(() => { api<Product>("/api/product").then(setProduct).catch(() => setProduct(null)); }, []);
  useEffect(() => {
    api("/api/dash/settings").then((s) => setSt({ loaded: true, last: s.benchmark_source.last_timestamp?.utc ?? s.benchmark_source.last_timestamp }))
      .catch(() => setSt({ loaded: false }));
  }, []);
  useEffect(() => setOpen(false), [loc.pathname]);
  const title = loc.pathname.startsWith("/status") ? "Project Status" : NAV.find(([p]) => (p === "/" ? loc.pathname === "/" : loc.pathname.startsWith(p)))?.[1] ?? "";

  return (
    <div className={`app ${open ? "nav-open" : ""}`}>
      <nav className="nav" aria-label="Primary">
        <div className="brand"><PulseMark size={28} /><span className="brand-name">{product?.name ?? "LOGPULSE"}</span></div>
        <p className="brand-tag">Predictive incident intelligence</p>
        <ol className="navlist">
          {NAV.map(([p, l], i) => (
            <li key={p}><NavLink to={p} end={p === "/"}><span className="nn">{i + 1}</span>{l}</NavLink></li>
          ))}
        </ol>
        <div className="nav-foot">
          <NavLink to="/status" className="nav-status">▣ Project status · control room</NavLink>
          <div><span className="dot ok" /> Benchmark source: <b>BGL</b></div>
          parser v{product?.versions.parser} · pipeline v{product?.versions.pipeline}
        </div>
      </nav>
      <div className="shell">
        <header className="topbar">
          <button className="hamb" aria-label="Toggle navigation" onClick={() => setOpen(!open)}>☰</button>
          <div className="crumb">{title}</div>
          <div className="src">
            <span className={`dot ${st?.loaded ? "ok" : "idle"}`} />
            Benchmark source: <b>BGL (BlueGene/L, Loghub)</b> · single dataset
            {st?.loaded && <span className="hint-inline"> · data ends {String(st.last ?? "").slice(0, 16).replace("T", " ")}</span>}
            {st && !st.loaded && <span className="hint-inline"> · not processed yet</span>}
          </div>
        </header>
        <main>
          <Routes>
            <Route path="/" element={<Overview />} />
            <Route path="/live" element={<LiveMonitoring />} />
            <Route path="/logs" element={<LogExplorer />} />
            <Route path="/events" element={<EventIntelligence />} />
            <Route path="/anomaly" element={<EngineAnomaly />} />
            <Route path="/predict" element={<Predictive />} />
            <Route path="/correlation" element={<Correlation />} />
            <Route path="/rca" element={<RCA />} />
            <Route path="/advisor" element={<Advisor />} />
            <Route path="/recommendations" element={<Recommendations />} />
            <Route path="/scenarios" element={<ScenarioLab product={product} />} />
            <Route path="/evaluation" element={<ModelEvaluation />} />
            <Route path="/agents" element={<Agents />} />
            <Route path="/settings" element={<Settings product={product} />} />
            <Route path="/status" element={<ControlRoom />} />
            <Route path="*" element={<Overview />} />
          </Routes>
        </main>
        <footer className="foot">Independent hackathon prototype · not affiliated with or endorsed by Bosch · all figures computed from the BGL dataset unless labelled SYNTHETIC</footer>
      </div>
    </div>
  );
}
