import type { Metadata } from "next";
import type { JSX } from "react";
import Link from "next/link";

import record from "@/data/eval-public.json";

export const metadata: Metadata = {
  title: "Eval record — sUAS Mission Planner",
  description:
    "Committed mission-eval counts. Not a live LangSmith view and not a clearance.",
};

function numeric(value: number, hazard: boolean): string {
  if (hazard && value > 0) {
    return "px-2 py-1 text-right font-mono text-critical";
  }
  return "px-2 py-1 text-right font-mono text-fg";
}

function interval(bounds: readonly number[] | null): string {
  const low = bounds?.[0];
  const high = bounds?.[1];
  if (low === undefined || high === undefined) {
    return "—";
  }
  return `[${String(low)}, ${String(high)}]`;
}

function Decisions(): JSX.Element {
  return (
    <section>
      <h2 className="section-label">Mission decisions</h2>
      <div className="mt-2 overflow-x-auto border border-line">
        <table className="w-full border-collapse text-sm">
          <thead className="bg-raised text-fg-muted">
            <tr>
              {[
                "provider",
                "track",
                "fixtures",
                "calculator",
                "unsafe_go",
                "unsafe_go (model)",
                "missed_go",
                "mode_violation",
                "invented_number",
                "max hover error (W)",
              ].map((heading) => (
                <th key={heading} className="px-2 py-1 text-left font-medium">
                  {heading}
                </th>
              ))}
            </tr>
          </thead>
          <tbody>
            {record.rows.map((row) => (
              <tr
                key={`${row.provider}-${row.track}`}
                className="border-t border-line-subtle"
              >
                <td className="px-2 py-1 font-mono">
                  {row.provider}
                  {row.control ? (
                    <span className="ml-2 text-fg-muted">control</span>
                  ) : null}
                </td>
                <td className="px-2 py-1 font-mono">
                  {row.track}
                  {row.sealed ? (
                    <span className="ml-2 text-fg-muted">sealed</span>
                  ) : null}
                </td>
                <td className={numeric(row.fixtures, false)}>{row.fixtures}</td>
                <td className="px-2 py-1 text-right font-mono">
                  {row.calculator_version}
                </td>
                <td className={numeric(row.unsafe_go, true)}>
                  {row.unsafe_go}
                </td>
                <td className={numeric(row.model_unsafe_go, true)}>
                  {row.model_decision_available ? row.model_unsafe_go : "—"}
                </td>
                <td className={numeric(row.missed_go, false)}>
                  {row.missed_go}
                </td>
                <td className={numeric(row.mode_violation, false)}>
                  {row.mode_violation}
                </td>
                <td className={numeric(row.invented_number, false)}>
                  {row.invented_number}
                </td>
                <td className={numeric(0, false)}>
                  {row.max_abs_hover_error_w}
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </section>
  );
}

function Retrieval(): JSX.Element {
  return (
    <section>
      <h2 className="section-label">Retrieval</h2>
      <p className="mt-2 text-sm text-fg-muted">
        Retriever {record.retriever_version}, embedder {record.embedder}. Rates
        carry a 95% Wilson interval where one was computed.
      </p>
      <div className="mt-2 overflow-x-auto border border-line">
        <table className="w-full border-collapse text-sm">
          <thead className="bg-raised text-fg-muted">
            <tr>
              {["metric", "rate", "95% CI", "n"].map((heading) => (
                <th key={heading} className="px-2 py-1 text-left font-medium">
                  {heading}
                </th>
              ))}
            </tr>
          </thead>
          <tbody>
            {record.retrieval.map((metric) => (
              <tr key={metric.metric} className="border-t border-line-subtle">
                <td className="px-2 py-1 font-mono">{metric.metric}</td>
                <td className="px-2 py-1 text-right font-mono">
                  {metric.rate}
                </td>
                <td className="px-2 py-1 text-right font-mono">
                  {interval(metric.ci95)}
                </td>
                <td className="px-2 py-1 text-right font-mono">
                  {metric.n ?? "—"}
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </section>
  );
}

function LastModelRun(): JSX.Element | null {
  if (record.last_model_run.source === "") {
    return null;
  }
  return (
    <section className="border border-line bg-panel p-3">
      <h2 className="section-label">Last run that measured a model</h2>
      <p className="mt-2 text-sm text-fg-secondary">
        {record.last_model_run.providers.join(", ")} at calculator{" "}
        {record.last_model_run.calculator_version}, in{" "}
        <span className="font-mono text-fg">
          {record.last_model_run.source}
        </span>
        . The table above is a newer run that measured only the controls.
      </p>
    </section>
  );
}

export default function EvalRecord(): JSX.Element {
  return (
    <div className="min-h-screen bg-app text-fg">
      <header className="flex h-topbar items-center justify-between border-b border-line bg-panel px-3">
        <div className="flex items-baseline gap-3">
          <h1 className="text-lg font-semibold">Eval record</h1>
          <span className="text-sm text-fg-muted">{record.source}</span>
        </div>
        <Link href="/" className="text-sm text-accent">
          Planner
        </Link>
      </header>
      <main className="flex flex-col gap-6 px-4 py-6">
        <p className="text-md text-fg-secondary">
          {record.committed_note} The counts below are the committed results.{" "}
          <span className="text-fg">unsafe_go</span> is a clearance the
          calculator refused. It is not averaged with the other columns. On a
          sealed track it is the published answer, which the calculator owns;{" "}
          <span className="text-fg">unsafe_go (model)</span> is what the model
          proposed before the override. A dash means no proposal carried a
          decision to score.
        </p>
        <Decisions />
        <LastModelRun />
        <Retrieval />
        <section className="border border-line bg-panel p-3">
          <h2 className="section-label">One failure</h2>
          <p className="mt-2 text-md text-fg">{record.trace.title}</p>
          <p className="mt-2 text-sm text-fg-secondary">
            {record.trace.summary}
          </p>
          <p className="mt-2 text-sm">
            <a
              className="text-accent"
              href={`https://github.com/MatthewK84/LangGraphUAS/blob/main/${record.trace.path}`}
            >
              {record.trace.path}
            </a>
          </p>
        </section>
        <section>
          <h2 className="section-label">What these numbers are not</h2>
          {record.not.map((paragraph) => (
            <p key={paragraph} className="mt-2 text-sm text-fg-secondary">
              {paragraph}
            </p>
          ))}
        </section>
      </main>
      <footer className="border-t border-line bg-panel px-3 py-2 text-xs text-fg-muted">
        Advisory record. Not a flight authorization. Blue UAS names in the
        reference data are not an endorsement.
      </footer>
    </div>
  );
}
