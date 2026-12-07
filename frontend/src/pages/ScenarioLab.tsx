import { Product } from "../api";
import { PageHead, Tabs } from "../components/ui";
import UC1 from "./UC1";
import UC2 from "./UC2";
import UC3 from "./UC3";
import UC4 from "./UC4";
import UC5 from "./UC5";
import { CustomUpload, Fatigue, Replay, Similarity, WhatIf } from "./Advanced";

const EL = [<UC1 />, <UC2 />, <UC3 />, <UC4 />, <UC5 />];

export default function ScenarioLab({ product }: { product: Product | null }) {
  const ucs = product?.use_cases ?? [1, 2, 3, 4, 5].map((id) => ({ id, title: `Use case ${id}`, data: "" }));
  return (
    <>
      <PageHead title="Scenario Lab" sub="The five mandatory scenarios, each runnable with its own parameters. Scenarios 1, 3 and 5 run on real BGL records; 2 and 4 need CPU/memory and response-time metrics that BGL does not contain, so they run on clearly labelled SYNTHETIC data that is never mixed with BGL results." />
      <div className="scen-key">
        {ucs.map((u) => (
          <div key={u.id} className="sk"><span className="n">{u.id}</span><div><b>{u.title}</b>
            <div><span className={`badge ${u.data.startsWith("SYNTHETIC") ? "synthetic" : "real"}`}>{u.data.startsWith("SYNTHETIC") ? "SYNTHETIC" : "REAL · BGL"}</span></div></div></div>
        ))}
      </div>
      <div className="embedded">
        <Tabs tabs={[...ucs.map((u, i) => ({ id: `uc${u.id}`, label: `${u.id} · ${u.title}${u.data.startsWith("SYNTHETIC") ? " (synthetic)" : ""}`, el: EL[i] })),
          { id: "replay", label: "Incident replay", el: <Replay /> },
          { id: "whatif", label: "What-if (simulated)", el: <WhatIf /> },
          { id: "similar", label: "Similar incidents", el: <Similarity /> },
          { id: "fatigue", label: "Alert fatigue", el: <Fatigue /> },
          { id: "custom", label: "Custom log stress test", el: <CustomUpload /> }]} />
      </div>
    </>
  );
}
