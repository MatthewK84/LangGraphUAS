"use client";

// Operator: a sUAS mission planner or safety officer preflighting one mission
// on a 14-inch 1080p laptop in a field vehicle or ops trailer, reading about
// 25 computed figures and a sealed assessment, deciding go or no-go and signing
// within two minutes. Tier 2 (analyst) density, dark theme. See
// docs/ui-standard.md.

import Link from "next/link";
import { useState } from "react";
import type { JSX } from "react";

import { advisoryNotice } from "@/lib/advisory";
import { InspectContext } from "@/lib/inspect";
import { acknowledgePlan, planMission } from "@/lib/api";
import { planFailure } from "@/lib/failure";
import type { PlanFailure } from "@/lib/failure";
import { briefsPayload } from "@/lib/replan";
import type { AckAction, MissionRequest, PlanResult } from "@/lib/types";
import { useCatalog } from "@/lib/useCatalog";
import { useInspector } from "@/lib/useInspector";
import { useReplan } from "@/lib/useReplan";

import { AdvisoryBanner } from "./components/AdvisoryBanner";
import { MissionForm } from "./components/MissionForm";
import { ProvenanceDrawer } from "./components/ProvenanceDrawer";
import { ReplanPanel } from "./components/ReplanPanel";
import { ResultsPanel } from "./components/ResultsPanel";
import { ReviewPanel } from "./components/ReviewPanel";
import { SkipToSignOff } from "./components/SkipToSignOff";
import { LegalFooter } from "./components/LegalFooter";
import { UtcClock } from "./components/UtcClock";

function TopBar(): JSX.Element {
  return (
    <header className="flex h-topbar shrink-0 items-center justify-between border-b border-line bg-panel px-3">
      <div className="flex items-baseline gap-3">
        <h1 className="text-lg font-semibold text-fg">sUAS Mission Planner</h1>
        <span className="text-sm text-fg-muted">
          Deterministic calculator, operator-signed
        </span>
      </div>
      <div className="flex items-center gap-3">
        <Link href="/eval" className="text-sm text-fg-muted">
          Eval record
        </Link>
        <UtcClock />
      </div>
    </header>
  );
}

export default function MissionPlanner(): JSX.Element {
  const [loading, setLoading] = useState(false);
  const [result, setResult] = useState<PlanResult | null>(null);
  const [error, setError] = useState<PlanFailure | null>(null);
  const [threadId, setThreadId] = useState<string | null>(null);
  const [inputsEdited, setInputsEdited] = useState(false);
  const [sentPlan, setSentPlan] = useState<MissionRequest | null>(null);
  const catalog = useCatalog();
  const replan = useReplan();
  const inspector = useInspector();

  async function analyze(request: MissionRequest): Promise<void> {
    setLoading(true);
    setError(null);
    setResult(null);
    setInputsEdited(false);
    setSentPlan(request);
    replan.reset();
    inspector.reset();
    const outcome = await planMission({ ...request, thread_id: threadId });
    if (!outcome.ok) {
      setError(planFailure("plan", outcome.error));
      setLoading(false);
      return;
    }
    setResult(outcome.data);
    setThreadId(outcome.data.thread_id);
    setLoading(false);
  }

  async function decide(action: AckAction): Promise<void> {
    const assessment = result?.assessment;
    if (result === null || !assessment) {
      return;
    }
    setLoading(true);
    setError(null);
    const outcome = await acknowledgePlan(result.thread_id, {
      action,
      actor: "dashboard-operator",
      inputs_hash: assessment.inputs_hash,
    });
    if (!outcome.ok) {
      setError(planFailure("ack", outcome.error));
      setLoading(false);
      return;
    }
    setResult(outcome.data);
    setLoading(false);
  }

  return (
    <div className="flex h-screen min-w-shell flex-col overflow-hidden bg-app text-fg">
      <TopBar />
      <AdvisoryBanner
        notice={advisoryNotice(result, replan.latest?.result ?? null)}
      />
      <div className="flex min-h-0 flex-1">
        <MissionForm
          loading={loading}
          aircraft={catalog.aircraft}
          payloads={catalog.payloads}
          catalogLoading={catalog.loading}
          catalogError={catalog.error}
          onEdit={() => {
            setInputsEdited(true);
          }}
          onAnalyze={(request) => {
            void analyze(request);
          }}
        />
        <main className="flex min-w-0 flex-1 flex-col border-r border-line bg-app">
          <div className="panel-header">
            <h2 className="section-label">Assessment</h2>
            {result !== null && <SkipToSignOff />}
          </div>
          <div className="relative min-h-0 flex-1 overflow-y-auto">
            {result !== null && replan.latest !== null && (
              <ReplanPanel
                plan={result}
                sent={replan.latest.sent}
                replan={replan.latest.result}
              />
            )}
            <InspectContext.Provider value={inspector.open}>
              <ResultsPanel loading={loading} error={error} result={result} />
            </InspectContext.Provider>
          </div>
          {result !== null && inspector.figure !== null && (
            <ProvenanceDrawer
              figure={inspector.figure}
              provenance={result.provenance}
              onClose={inspector.close}
            />
          )}
        </main>
        <ReviewPanel
          result={result}
          busy={loading}
          inputsEdited={inputsEdited}
          onDecide={(action) => {
            void decide(action);
          }}
          replanBusy={replan.busy}
          payloadBriefed={briefsPayload(
            catalog.payloads,
            sentPlan?.payload_id ?? "",
          )}
          replanError={replan.error}
          onReplan={(input) => {
            if (result !== null && sentPlan !== null) {
              void replan.run(result.thread_id, sentPlan.mission_params, input);
            }
          }}
        />
      </div>
      <LegalFooter />
    </div>
  );
}
