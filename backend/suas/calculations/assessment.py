"""Pure mission assessment.

Combines the individual physics and battery calculations into a single
deterministic result. Kept pure so it is trivial to unit test (Principle 7).

The model corrects power for all-up mass and air density, charges energy for
climb and descent and for the time each stop-to-stop leg spends accelerating,
braking and holding position, penalizes cruise for a worst-case headwind, derates battery
capacity when cold, and checks gusts and cold limits as well as steady wind and
heat. An earlier revision did none of these, and every one of those omissions
biased the result toward GO.
"""

import hashlib
import json
from collections.abc import Mapping
from datetime import UTC, datetime
from typing import Any

from suas.blue_list import configured_snapshot_path, load_snapshot
from suas.calculations.battery import DEFAULT_RESERVE_PERCENT, check_battery_viability
from suas.calculations.gate import (
    GateInputs,
    blue_list_snapshot_is_stale,
    configuration_is_lab_operational,
    fields_are_operational_grade,
    operational_blockers,
    power_is_operational_grade,
    provenance_is_complete,
    resolve_mode,
)
from suas.calculations.physics import (
    calculate_air_density_ratio,
    calculate_climb_energy,
    calculate_density_altitude,
    calculate_descent_energy,
    calculate_energy_required,
    calculate_ground_speed,
    calculate_maneuver_energy,
    calculate_maneuver_seconds,
    scale_power_for_conditions,
)
from suas.config import get_settings
from suas.schemas.assessment import (
    AssessmentMode,
    Blocker,
    Decision,
    DeterministicAssessment,
)
from suas.schemas.domain import Aircraft, Payload
from suas.schemas.requests import MissionParams
from suas.schemas.responses import (
    Calculations,
    EnergyBreakdown,
    SafetyFlags,
    WeatherReading,
)

DEFAULT_VERTICAL_SPEED_MPS: float = 3.0
DEFAULT_CLIMB_EFFICIENCY: float = 0.6

# Horizontal acceleration and braking rate, and the hold at each stop, for the
# maneuver term. Fitted on the 66 unladen CMU Matrice 100 route flights with each
# flight's measured leg count (1.95 m/s^2 and 0.47 s per leg; eval/REALITY.md),
# then rounded so the charge is larger than the fit at any speed under 41 m/s.
# One aircraft's figures, applied to every airframe: a heavier one probably
# accelerates more slowly, so this may still undercount it.
DEFAULT_HORIZONTAL_ACCEL_MPS2: float = 2.0
DEFAULT_STOP_SETTLE_S: float = 1.0

# Bump this whenever a formula in this package changes. It is hand-maintained on
# purpose: an automatic hash of the source would churn on a comment edit and
# stop meaning anything. CI fails a change under calculations/ that does not
# bump it, so forgetting is not a quiet failure mode.
CALCULATOR_VERSION: str = "1.10.0"

# Reason text per safety flag, used when that flag is False. Keyed by the field
# name on SafetyFlags so a new flag that is never mapped shows up immediately as
# an unexplained no-go rather than silently producing an empty reason list.
_FLAG_REASONS: dict[str, str] = {
    "battery_viable": "Energy required exceeds usable battery capacity after reserve.",
    "payload_within_limits": "Payload mass exceeds the airframe limit.",
    "wind_within_limits": "Sustained wind exceeds the airframe limit.",
    "gust_within_limits": "Gusts exceed the airframe wind limit.",
    "temperature_within_limits": "Temperature is outside the airframe operating range.",
    "pack_temp_within_takeoff_limits": (
        "Ambient temperature is below the battery pack's documented takeoff minimum."
    ),
    "cruise_achievable": "Headwind meets or exceeds cruise speed; no ground progress.",
}


def _pack_temp_is_acceptable(aircraft: Aircraft, weather: WeatherReading) -> bool:
    """Return whether the pack is warm enough to launch on.

    Pack temperature is not measured, so ambient is used as a proxy. That is
    conservative in the right direction for a cold-soaked aircraft sitting on the
    ground, which is the case the manufacturer's procedure is written for. An
    airframe with no documented pack procedure passes: absence of a limit is not
    a limit of zero.
    """
    if aircraft.pack_min_takeoff_c is None:
        return True
    return weather.temperature_c >= aircraft.pack_min_takeoff_c


def _build_safety_flags(
    *,
    battery_viable: bool,
    payload_margin_kg: float,
    ground_speed_mps: float,
    weather: WeatherReading,
    aircraft: Aircraft,
) -> SafetyFlags:
    """Return the independent safety constraint flags.

    The temperature check is two-sided: cold limits airframe and pack behavior
    just as heat does. Gusts are checked against the same airframe wind limit as
    sustained wind, since it is the gust that actually exceeds control authority.

    The pack takeoff minimum is a separate flag rather than a tighter
    ``min_temp_c``. They are different limits with different owners -- one is what
    the airframe tolerates, the other is what the manufacturer's battery procedure
    requires -- and collapsing them would lose the distinction in the reasons an
    operator is shown.
    """
    return SafetyFlags(
        battery_viable=battery_viable,
        payload_within_limits=payload_margin_kg >= 0.0,
        wind_within_limits=weather.wind_speed_mps <= aircraft.max_wind_mps,
        gust_within_limits=weather.wind_gust_mps <= aircraft.max_wind_mps,
        temperature_within_limits=(
            aircraft.min_temp_c <= weather.temperature_c <= aircraft.max_temp_c
        ),
        pack_temp_within_takeoff_limits=_pack_temp_is_acceptable(aircraft, weather),
        cruise_achievable=ground_speed_mps > 0.0,
    )


def _build_energy_breakdown(
    *,
    payload: Payload,
    params: MissionParams,
    hover_power_w: float,
    cruise_power_w: float,
    ground_speed_mps: float,
    all_up_mass_kg: float,
    vertical_speed_mps: float,
    climb_efficiency: float,
    maneuver_s: float,
) -> EnergyBreakdown:
    """Return the per-phase energy demand for the planned profile."""
    climb_wh: float = calculate_climb_energy(
        height_m=params.target_altitude_m,
        mass_kg=all_up_mass_kg,
        hover_power_w=hover_power_w,
        payload_power_w=payload.power_draw_w,
        vertical_speed_mps=vertical_speed_mps,
        efficiency=climb_efficiency,
    )
    descent_wh: float = calculate_descent_energy(
        height_m=params.target_altitude_m,
        hover_power_w=hover_power_w,
        payload_power_w=payload.power_draw_w,
        vertical_speed_mps=vertical_speed_mps,
    )
    hover_wh: float = calculate_energy_required(
        distance_m=0.0,
        hover_time_s=params.hover_time_s,
        ground_speed_mps=ground_speed_mps,
        hover_power_w=hover_power_w,
        cruise_power_w=cruise_power_w,
        payload_power_w=payload.power_draw_w,
    )
    cruise_wh: float = calculate_energy_required(
        distance_m=params.distance_m,
        hover_time_s=0.0,
        ground_speed_mps=ground_speed_mps,
        hover_power_w=hover_power_w,
        cruise_power_w=cruise_power_w,
        payload_power_w=payload.power_draw_w,
    )
    maneuver_wh: float = calculate_maneuver_energy(
        maneuver_s=maneuver_s,
        hover_power_w=hover_power_w,
        payload_power_w=payload.power_draw_w,
    )
    total: float = round(climb_wh + cruise_wh + hover_wh + descent_wh + maneuver_wh, 2)
    return EnergyBreakdown(
        climb_wh=climb_wh,
        cruise_wh=cruise_wh,
        hover_wh=hover_wh,
        descent_wh=descent_wh,
        maneuver_wh=maneuver_wh,
        total_wh=total,
    )


def assess_mission(
    *,
    aircraft: Aircraft,
    payload: Payload,
    params: MissionParams,
    weather: WeatherReading,
    reserve_percent: float = DEFAULT_RESERVE_PERCENT,
    vertical_speed_mps: float = DEFAULT_VERTICAL_SPEED_MPS,
    climb_efficiency: float = DEFAULT_CLIMB_EFFICIENCY,
    horizontal_accel_mps2: float = DEFAULT_HORIZONTAL_ACCEL_MPS2,
    stop_settle_s: float = DEFAULT_STOP_SETTLE_S,
) -> Calculations:
    """Return the full deterministic assessment for a planned mission.

    Args:
        aircraft: The airframe being flown.
        payload: The mounted payload.
        params: Mission geometry and environment inputs.
        weather: Current conditions at the launch point.
        reserve_percent: Battery reserve withheld from usable capacity.
        vertical_speed_mps: Assumed climb and descent rate.
        climb_efficiency: Propulsive efficiency for the climb energy term.
        horizontal_accel_mps2: Acceleration and braking rate for the maneuver term.
        stop_settle_s: Seconds held at each stop for the maneuver term.
    """
    density_altitude_m: float = calculate_density_altitude(
        params.elevation_m,
        weather.temperature_c,
        params.target_altitude_m,
    )
    density_ratio: float = calculate_air_density_ratio(density_altitude_m)
    all_up_mass_kg: float = round(aircraft.weight_kg + payload.weight_kg, 3)
    mass_ratio: float = all_up_mass_kg / aircraft.weight_kg
    hover_power_w: float = scale_power_for_conditions(
        aircraft.hover_power_w, mass_ratio, density_ratio
    )
    cruise_power_w: float = scale_power_for_conditions(
        aircraft.cruise_power_w, mass_ratio, density_ratio
    )
    ground_speed_mps: float = calculate_ground_speed(
        aircraft.cruise_speed_mps, weather.wind_speed_mps
    )
    payload_margin_kg: float = round(aircraft.max_payload_kg - payload.weight_kg, 2)
    breakdown: EnergyBreakdown = _build_energy_breakdown(
        payload=payload,
        params=params,
        hover_power_w=hover_power_w,
        cruise_power_w=cruise_power_w,
        ground_speed_mps=ground_speed_mps,
        all_up_mass_kg=all_up_mass_kg,
        vertical_speed_mps=vertical_speed_mps,
        climb_efficiency=climb_efficiency,
        maneuver_s=calculate_maneuver_seconds(
            distance_m=params.distance_m,
            legs=params.legs,
            speed_mps=aircraft.cruise_speed_mps,
            accel_mps2=horizontal_accel_mps2,
            settle_s=stop_settle_s,
        ),
    )
    battery_check = check_battery_viability(
        breakdown.total_wh,
        aircraft.battery_wh,
        reserve_percent,
        weather.temperature_c,
    )
    safety_flags = _build_safety_flags(
        battery_viable=battery_check.is_viable,
        payload_margin_kg=payload_margin_kg,
        ground_speed_mps=ground_speed_mps,
        weather=weather,
        aircraft=aircraft,
    )
    return Calculations(
        density_altitude_m=density_altitude_m,
        air_density_ratio=density_ratio,
        energy_required_wh=breakdown.total_wh,
        energy_breakdown=breakdown,
        payload_margin_kg=payload_margin_kg,
        all_up_mass_kg=all_up_mass_kg,
        ground_speed_mps=ground_speed_mps,
        effective_hover_power_w=hover_power_w,
        battery_check=battery_check,
        safety_flags=safety_flags,
    )


def is_mission_viable(calculations: Calculations) -> bool:
    """Return whether every safety constraint passed."""
    flags = calculations.safety_flags
    return (
        flags.battery_viable
        and flags.payload_within_limits
        and flags.wind_within_limits
        and flags.gust_within_limits
        and flags.temperature_within_limits
        and flags.pack_temp_within_takeoff_limits
        and flags.cruise_achievable
    )


def compute_inputs_hash(inputs: Mapping[str, Any]) -> str:
    """Return a stable SHA-256 over the inputs an assessment was computed from.

    Canonical JSON with sorted keys, so the same mission hashes identically
    across processes and restarts. The hash covers inputs rather than results:
    an operator changing the payload and the calculator changing a formula are
    different events, and an acknowledgment needs to tell them apart.
    """
    canonical: str = json.dumps(inputs, sort_keys=True, separators=(",", ":"), default=str)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def _decide(calculations: Calculations) -> tuple[Decision, list[str]]:
    """Return the decision and the reasons for it from the safety flags."""
    flags: dict[str, Any] = calculations.safety_flags.model_dump()
    reasons: list[str] = [
        _FLAG_REASONS.get(name, f"Safety flag {name} failed.")
        for name, passed in sorted(flags.items())
        if passed is False
    ]
    if reasons:
        return Decision.NO_GO, reasons
    return Decision.GO, []


def _blue_list_gate_flags(now: datetime) -> tuple[bool, bool]:
    """Return (available, stale) for the pinned snapshot at `now`."""
    settings = get_settings()
    snapshot = load_snapshot(configured_snapshot_path(settings.blue_list_snapshot))
    fetched_at = None if snapshot is None else snapshot.usable_fetched_at
    available = fetched_at is not None
    stale = blue_list_snapshot_is_stale(
        fetched_at, now=now, max_age_s=settings.blue_list_max_age_s
    )
    return available, stale


def build_assessment(
    *,
    calculations: Calculations,
    inputs: Mapping[str, Any],
    requested_mode: AssessmentMode = AssessmentMode.ADVISORY,
    weather: WeatherReading | None = None,
    aircraft: Aircraft | None = None,
    payload: Payload | None = None,
    corpus_quarantined: bool = False,
    now: datetime | None = None,
) -> DeterministicAssessment:
    """Return the sealed assessment for a completed calculation.

    ``requested_mode`` is what the caller asked for. The mode on the returned
    assessment is what the gate granted, which is never more than was asked for
    and frequently less.
    """
    decision, reasons = _decide(calculations)
    aircraft_provenance = aircraft.provenance if aircraft else {}
    payload_provenance = payload.provenance if payload else {}
    available, stale = _blue_list_gate_flags(now or datetime.now(UTC))
    blockers: list[Blocker] = operational_blockers(
        GateInputs(
            weather_is_live=weather.is_operational_grade if weather else False,
            weather_degraded=weather is None or weather.degraded,
            assessment_is_complete=True,
            provenance_is_complete=provenance_is_complete(aircraft_provenance, payload_provenance),
            power_is_operational_grade=power_is_operational_grade(
                aircraft_provenance, payload_provenance
            ),
            corpus_quarantined=corpus_quarantined,
            blue_list_snapshot_available=available,
            blue_list_snapshot_stale=stale,
            configuration_is_lab_operational=configuration_is_lab_operational(
                None if aircraft is None else aircraft.id,
                None if payload is None else payload.id,
            ),
            fields_are_operational_grade=fields_are_operational_grade(
                aircraft_provenance, payload_provenance
            ),
        )
    )
    return DeterministicAssessment(
        decision=decision,
        reasons=reasons,
        mode=resolve_mode(requested_mode, blockers),
        blockers=blockers,
        inputs_hash=compute_inputs_hash(inputs),
        calculator_version=CALCULATOR_VERSION,
    )


def insufficient_data_assessment(
    *,
    reason: str,
    inputs: Mapping[str, Any],
) -> DeterministicAssessment:
    """Return a sealed assessment for a mission that could not be assessed.

    Used when an input cannot be resolved at all. No calculations were possible,
    so none accompany it on the response, and it is not viable.
    """
    return DeterministicAssessment(
        decision=Decision.INSUFFICIENT_DATA,
        reasons=[reason],
        mode=AssessmentMode.ADVISORY,
        blockers=operational_blockers(
            GateInputs(
                weather_is_live=False,
                weather_degraded=True,
                assessment_is_complete=False,
            )
        ),
        inputs_hash=compute_inputs_hash(inputs),
        calculator_version=CALCULATOR_VERSION,
    )
