// Plan responses as the backend sends them, for component tests and the local
// screenshot loop. Figures are taken from a real demo-mode run, so they carry
// the calculator's own precision rather than round placeholders.
import type {
  FigureProvenance,
  PlanResult,
  ReplanResult,
  TelemetrySnapshotRequest,
} from "@/lib/types";

/** A catalog record cited to the manufacturer, as the drawer (#96) links it. */
export const CITED_BATTERY = {
  field: "aircraft.battery_wh",
  value: 1420,
  unit: "Wh",
  source: "datasheet",
  confidence: "high",
  source_url: "https://freeflysystems.com/alta-x/specs",
  retrieved_at: "2026-01-05",
  notes: "Manufacturer spec page, battery pair.",
} as const;

const ESTIMATE = {
  source: "estimate",
  confidence: "low",
  operational_grade: false,
  inputs: ["aircraft.hover_power_w", "payload.weight_kg"],
  basis: [
    {
      field: "aircraft.hover_power_w",
      value: 4260,
      unit: "W",
      source: "estimate",
      confidence: "low",
      source_url: null,
      retrieved_at: null,
      notes: "Scaled from all-up mass; no measured hover draw.",
    },
    {
      field: "payload.weight_kg",
      value: null,
      unit: null,
      source: "unknown",
      confidence: "low",
      source_url: null,
      retrieved_at: null,
      notes: "",
    },
  ],
} as const;

export const PROVENANCE: FigureProvenance = {
  effective_hover_power_w: ESTIMATE,
  energy_required_wh: ESTIMATE,
  "energy_breakdown.climb_wh": ESTIMATE,
  "energy_breakdown.cruise_wh": ESTIMATE,
  "energy_breakdown.hover_wh": ESTIMATE,
  "energy_breakdown.descent_wh": ESTIMATE,
  "energy_breakdown.maneuver_wh": ESTIMATE,
  "battery_check.usable_capacity_wh": {
    source: "datasheet",
    confidence: "high",
    operational_grade: true,
    inputs: ["aircraft.battery_wh"],
    basis: [CITED_BATTERY],
  },
  "battery_check.margin_wh": ESTIMATE,
};

export const ADVISORY_PLAN: PlanResult = {
  is_viable: true,
  assessment: {
    decision: "go",
    reasons: ["Energy margin 41.7 Wh above the 20% reserve"],
    mode: "advisory",
    blockers: [
      "weather source is fixture, not live or cached_fresh",
      "hover_power_w is estimate (low confidence)",
    ],
    inputs_hash:
      "9f3c27a1d0b84e6f5a2c9e71b3d4f6a8c0e2b4d6f8a1c3e5b7d9f0a2c4e6b8d1",
    calculator_version: "2.4.1",
  },
  awaiting_ack: true,
  aborted: false,
  weather: {
    temperature_c: 18.3,
    wind_speed_mps: 4.6,
    wind_gust_mps: 7.2,
    wind_direction: 245,
    humidity_percent: 61,
    conditions: "Scattered clouds",
    source: "fallback",
  },
  calculations: {
    density_altitude_m: 412.7,
    air_density_ratio: 0.9617,
    energy_required_wh: 118.43,
    energy_breakdown: {
      climb_wh: 6.12,
      cruise_wh: 70.41,
      hover_wh: 37.94,
      descent_wh: 2.51,
      maneuver_wh: 1.45,
      total_wh: 118.43,
    },
    payload_margin_kg: 0.83,
    all_up_mass_kg: 2.27,
    ground_speed_mps: 11.4,
    effective_hover_power_w: 227.6,
    battery_check: {
      energy_required_wh: 118.43,
      usable_capacity_wh: 160.13,
      margin_wh: 41.7,
      reserve_percent: 20,
      temperature_factor: 1,
      is_viable: true,
    },
    safety_flags: {
      battery_viable: true,
      payload_within_limits: true,
      wind_within_limits: true,
      gust_within_limits: true,
      temperature_within_limits: true,
      pack_temp_within_takeoff_limits: true,
      cruise_achievable: true,
    },
  },
  provenance: PROVENANCE,
  report: "",
  report_source: "deterministic",
  narrative_source: "deterministic",
  ungrounded_numerics: [],
  narrative_reason: "",
  thread_id: "msn-7f2c41b9",
  degraded: true,
  warnings: ["Weather provider unreachable; using fallback defaults"],
};

const DATASHEET = {
  source: "datasheet",
  confidence: "high",
  operational_grade: true,
  inputs: ["aircraft.battery_wh"],
  basis: [CITED_BATTERY],
} as const;

export const OPERATIONAL_PLAN: PlanResult = {
  ...ADVISORY_PLAN,
  assessment: {
    decision: "go",
    reasons: ["Energy margin 41.7 Wh above the 20% reserve"],
    mode: "operational",
    blockers: [],
    inputs_hash:
      "4b1e8d7c2a9f03e6d5c8b7a1f4e2d9c6b3a0f8e7d1c4b2a9e6f3d0c8b5a7e2f1",
    calculator_version: "2.4.1",
  },
  weather: {
    temperature_c: 16.8,
    wind_speed_mps: 3.9,
    wind_gust_mps: 6.1,
    wind_direction: 230,
    humidity_percent: 58,
    conditions: "Clear",
    source: "live",
  },
  provenance: Object.fromEntries(
    Object.keys(PROVENANCE).map((path) => [path, DATASHEET]),
  ),
  thread_id: "msn-3d90e6a4",
  degraded: false,
  warnings: [],
};

/** What the operator sent for the replan below. */
export const REPLAN_SNAPSHOT: TelemetrySnapshotRequest = {
  thread_id: "msn-3d90e6a4",
  ts: "2026-10-27T14:03:11.000Z",
  latitude: 38.87114,
  longitude: -77.05581,
  alt_m: 120,
  soc_fraction: 0.42,
  remaining_leg_m: 1800,
  remaining_hover_s: 60,
  oat_c: 4,
  wind_mps: 6.1,
  payload_attached: true,
};

/** A replan whose only finding is a watch, which still withdraws clearance. */
export const REPLAN: ReplanResult = {
  thread_id: "msn-3d90e6a4:1",
  parent_thread_id: "msn-3d90e6a4",
  severity: "watch",
  recommended_action: "advisory_only",
  operational_ok: false,
  live_energy: {
    available_wh: 96.42,
    reserve_wh: 26.4,
    required_wh: 51.88,
    residual_wh: 44.54,
    temperature_factor: 0.97,
  },
  briefed_margin_wh: 41.7,
  snapshot_age_s: 47.3,
  alerts: [
    {
      severity: "watch",
      code: "SOC_STALE",
      message:
        "Snapshot is 47.3 s old, beyond the 30.0 s limit for operational use.",
      briefed: {},
      live: { age_s: 47.3, ts: "2026-10-27T14:03:11+00:00" },
      delta: {},
      recommended_action: "advisory_only",
    },
  ],
};

/** The same plan after the operator signed it: the brief now exists. */
export const BRIEFED_PLAN: PlanResult = {
  ...ADVISORY_PLAN,
  awaiting_ack: false,
  report:
    "Mission status: GO. Deterministic assessment only; model narrative unavailable.",
};
