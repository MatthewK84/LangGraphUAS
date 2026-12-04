"""Score the calculator's energy figure against measured flights.

The mission pack in ``eval/fixtures/missions.jsonl`` is computed by the
calculator, so it can say whether a model agrees with the calculator and nothing
about whether the calculator agrees with the world. This module asks the second
question, using a public record of flights whose battery energy was measured.

How the comparison is built, and why:

- **Calibrate unladen, score laden.** The airframe's reference hover power comes
  from the record's hover tests and its reference cruise power from its unladen
  route flights, the way an operator would derive them from their own logs. The
  scored flights all carry a payload, so every scored figure goes through the
  calculator's mass correction and none was used to fit it.
- **Give the planner the route that was flown.** Distance, hover time and the
  number of stop-to-stop legs are the measured ones, so the error is the energy
  model's, not an operator's guess at the route. Climb and descent use the planner's own defaults, because that is
  what the product does when it is not told the aircraft's real rates.
- **Run the real path.** Each prediction is ``assess_mission`` on an airframe
  built in memory, not a reimplementation of its physics.
- **Two wind inputs.** ``calm`` gives the planner no wind. Ground speed falls as
  wind rises and energy rises with it, so calm is the planner's lowest energy
  figure for the route and the hardest case for under-prediction. ``surface``
  gives it the median anemometer reading before arming, rotors still: a launch
  point observation, which the calculator then treats as a headwind.

The headline is ``required_reserve_pct``: the reserve a flight would have needed
for a plan sitting exactly at the calculator's limit not to run the pack flat.
If its upper tail stays under ``DEFAULT_RESERVE_PERCENT``, the reserve absorbs
this model's error on this aircraft. It says nothing about the cold derate, which
this record cannot test (no temperature column, April to October flying).
"""

import math
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from enum import StrEnum
from statistics import mean, median
from typing import Final

from suas.calculations.assessment import (
    CALCULATOR_VERSION,
    DEFAULT_CLIMB_EFFICIENCY,
    DEFAULT_HORIZONTAL_ACCEL_MPS2,
    DEFAULT_STOP_SETTLE_S,
    DEFAULT_VERTICAL_SPEED_MPS,
    assess_mission,
)
from suas.calculations.battery import DEFAULT_RESERVE_PERCENT
from suas.calculations.physics import (
    calculate_air_density_ratio,
    calculate_density_altitude,
    calculate_maneuver_seconds,
)
from suas.errors import EvalDataError
from suas.eval.stats import Interval, wilson
from suas.schemas.domain import Aircraft, Payload
from suas.schemas.requests import MissionParams
from suas.schemas.responses import Calculations, WeatherReading, WeatherSource

DATASET_ID: Final[str] = "cmu_m100_delivery"

# Rodrigues et al. (2021), Methods: 1831 g airframe, 600 g battery, 136 g
# anemometer and pole, 1113 g computer and wiring.
M100_UNLADEN_MASS_KG: Final[float] = 3.68

# The paper's 4500 mAh pack at the 6S nominal 22.2 V (the record's full-charge
# reading, about 25.5 V, is six cells). Only safety flags read it; no energy
# figure scored here depends on it.
M100_BATTERY_WH: Final[float] = 99.9

# The paper's test site. The calculator does not read position.
SITE_LATITUDE: Final[float] = 40.465690
SITE_LONGITUDE: Final[float] = -79.788281

# The record has no temperature, so every flight is given ISA at its elevation.
ISA_SEA_LEVEL_C: Final[float] = 15.0
ISA_LAPSE_C_PER_M: Final[float] = 0.0065

# Limits that only feed safety flags this track does not read. Set wide so that
# no flag is mistaken for a finding; the energy figure does not depend on them.
_UNREAD_LIMIT: Final[float] = 1000.0

MIN_CALIBRATION_FLIGHTS: Final[int] = 3
MOMENTUM_MASS_EXPONENT: Final[float] = 1.5
_PERCENT: Final[float] = 100.0
_P95: Final[float] = 0.95
_WORST_SHOWN: Final[int] = 5
_PLACES: Final[int] = 4


class WindInput(StrEnum):
    """What the planner is told about wind."""

    CALM = "calm"
    SURFACE = "surface"


@dataclass(frozen=True)
class MeasuredFlight:
    """One row of the derived table, parsed."""

    flight: int
    route: str
    payload_kg: float
    commanded_speed_mps: float
    commanded_altitude_m: float | None
    ground_elevation_m: float | None
    motor_on_s: float | None
    energy_wh: float | None
    distance_m: float | None
    hover_s: float | None
    cruise_power_w: float | None
    hover_power_w: float | None
    surface_wind_mps: float | None
    legs: int | None
    # Seconds moving faster than hover speed: the cruise and transition phases.
    horizontal_s: float | None

    @property
    def takeoff_mass_kg(self) -> float:
        """Return all-up mass at takeoff."""
        return M100_UNLADEN_MASS_KG + self.payload_kg


@dataclass(frozen=True)
class Split:
    """Which flights calibrate, which are scored, and which are left out and why."""

    hover_calibration: tuple[MeasuredFlight, ...]
    cruise_calibration: tuple[MeasuredFlight, ...]
    held_out: tuple[MeasuredFlight, ...]
    excluded: tuple[tuple[int, str], ...]


@dataclass(frozen=True)
class Calibration:
    """Reference power figures, corrected to ISA sea level as the calculator expects."""

    hover_power_w: float
    cruise_power_w: float
    hover_flights: int
    cruise_flights: int


@dataclass(frozen=True)
class FlightScore:
    """One flight's measured and predicted energy."""

    flight: int
    payload_kg: float
    commanded_speed_mps: float
    commanded_altitude_m: float
    measured_wh: float
    predicted_wh: float
    measured_s: float
    predicted_s: float

    @property
    def time_ratio(self) -> float:
        """Return measured over predicted flight time."""
        return self.measured_s / self.predicted_s

    @property
    def power_ratio(self) -> float:
        """Return measured over predicted mean power; times ``time_ratio`` it is the energy ratio."""
        return (self.measured_wh / self.measured_s) / (self.predicted_wh / self.predicted_s)

    @property
    def error_pct(self) -> float:
        """Return signed error; negative means the calculator under-predicted."""
        return (self.predicted_wh - self.measured_wh) / self.measured_wh * _PERCENT

    @property
    def required_reserve_pct(self) -> float:
        """Return the reserve that would have covered this flight's under-prediction."""
        return max(0.0, 1.0 - self.predicted_wh / self.measured_wh) * _PERCENT


@dataclass(frozen=True)
class ErrorSummary:
    """Error statistics over a set of scored flights."""

    n: int
    bias_pct: float
    mean_abs_pct: float
    p95_abs_pct: float
    required_reserve_p95_pct: float
    required_reserve_max_pct: float
    underpredicted: Interval
    reserve_exceeded: Interval


@dataclass(frozen=True)
class ScoredSet:
    """Scores for one set of flights under one wind input."""

    scores: tuple[FlightScore, ...]
    refused: tuple[int, ...]
    unscorable: tuple[int, ...]


def _cell(row: Mapping[str, str], key: str) -> float | None:
    """Return a finite float, None for an empty cell, or raise naming the cell."""
    raw: str | None = row.get(key)
    if raw is None:
        raise EvalDataError(f"derived table has no {key!r} column")
    if raw == "":
        return None
    try:
        value: float = float(raw)
    except ValueError as exc:
        raise EvalDataError(f"bad {key!r} cell: {raw!r}") from exc
    if not math.isfinite(value):
        raise EvalDataError(f"non-finite {key!r} cell: {raw!r}")
    return value


def _required(row: Mapping[str, str], key: str) -> float:
    """Return a cell that every row must carry."""
    value: float | None = _cell(row, key)
    if value is None:
        raise EvalDataError(f"flight {row.get('flight')!r} has no {key!r}")
    return value


def _count(row: Mapping[str, str], key: str) -> int | None:
    """Return a whole-number cell, None for an empty one, or raise naming it."""
    value: float | None = _cell(row, key)
    if value is None:
        return None
    if not value.is_integer() or value < 0.0:
        raise EvalDataError(f"{key!r} is not a count: {row[key]!r}")
    return int(value)


def _horizontal_s(row: Mapping[str, str]) -> float | None:
    """Return cruise plus transition seconds, or None if either is missing."""
    cruise: float | None = _cell(row, "cruise_s")
    transition: float | None = _cell(row, "transition_s")
    if cruise is None or transition is None:
        return None
    return cruise + transition


def parse_flight(row: Mapping[str, str]) -> MeasuredFlight:
    """Return one parsed row of the derived table."""
    return MeasuredFlight(
        flight=int(_required(row, "flight")),
        route=row.get("route", ""),
        payload_kg=_required(row, "payload_g") / 1000.0,
        commanded_speed_mps=_required(row, "commanded_speed_mps"),
        commanded_altitude_m=_cell(row, "commanded_altitude_m"),
        ground_elevation_m=_cell(row, "ground_elevation_m"),
        motor_on_s=_cell(row, "motor_on_s"),
        energy_wh=_cell(row, "energy_wh"),
        distance_m=_cell(row, "distance_m"),
        hover_s=_cell(row, "hover_s"),
        cruise_power_w=_cell(row, "cruise_power_w"),
        hover_power_w=_cell(row, "hover_power_w"),
        surface_wind_mps=_cell(row, "surface_wind_mps"),
        legs=_count(row, "legs"),
        horizontal_s=_horizontal_s(row),
    )


def _exclusion(flight: MeasuredFlight) -> str | None:
    """Return why a flight cannot be used at all, or None if it can."""
    if flight.route.startswith("A"):
        return "ancillary ground test; the aircraft did not take off"
    if flight.energy_wh is None:
        return "no motor-on window in the record"
    if flight.commanded_altitude_m is None:
        return "stepped altitude profile; the planner takes one altitude"
    return None


def split_flights(flights: Iterable[MeasuredFlight]) -> Split:
    """Return the calibration sets, the held-out set, and every exclusion."""
    hover: list[MeasuredFlight] = []
    cruise: list[MeasuredFlight] = []
    held_out: list[MeasuredFlight] = []
    excluded: list[tuple[int, str]] = []
    for flight in sorted(flights, key=lambda f: f.flight):
        reason: str | None = _exclusion(flight)
        if reason is not None:
            excluded.append((flight.flight, reason))
        elif flight.route == "H":
            hover.append(flight)
        elif flight.payload_kg == 0.0:
            cruise.append(flight)
        else:
            held_out.append(flight)
    return Split(tuple(hover), tuple(cruise), tuple(held_out), tuple(excluded))


def site_elevation_m(flights: Iterable[MeasuredFlight]) -> float:
    """Return the median launch elevation, for flights that recorded none."""
    elevations: list[float] = [
        f.ground_elevation_m for f in flights if f.ground_elevation_m is not None
    ]
    if not elevations:
        raise EvalDataError("no flight records a ground elevation")
    return median(elevations)


def isa_temperature_c(elevation_m: float) -> float:
    """Return the ISA temperature at an elevation."""
    return ISA_SEA_LEVEL_C - ISA_LAPSE_C_PER_M * elevation_m


def _elevation(flight: MeasuredFlight, site_m: float) -> float:
    """Return the flight's own launch elevation, or the site's."""
    return flight.ground_elevation_m if flight.ground_elevation_m is not None else site_m


def _density_ratio(flight: MeasuredFlight, site_m: float) -> float:
    """Return the calculator's density ratio for this flight's conditions."""
    elevation: float = _elevation(flight, site_m)
    agl: float = flight.commanded_altitude_m or 0.0
    altitude: float = calculate_density_altitude(elevation, isa_temperature_c(elevation), agl)
    return calculate_air_density_ratio(altitude)


def _sea_level_reference(
    flights: Sequence[MeasuredFlight],
    power: Callable[[MeasuredFlight], float | None],
    site_m: float,
    label: str,
) -> float:
    """Return the median measured power corrected back to ISA sea level."""
    corrected: list[float] = []
    for flight in flights:
        watts: float | None = power(flight)
        if watts is not None:
            corrected.append(watts * math.sqrt(_density_ratio(flight, site_m)))
    if len(corrected) < MIN_CALIBRATION_FLIGHTS:
        raise EvalDataError(
            f"{label} calibration needs {MIN_CALIBRATION_FLIGHTS} flights, has {len(corrected)}"
        )
    return median(corrected)


def calibrate(
    hover: Sequence[MeasuredFlight], cruise: Sequence[MeasuredFlight], site_m: float
) -> Calibration:
    """Return reference powers from unladen flights; refuse any laden one.

    The calculator scales its reference power by mass^1.5 and divides by the
    square root of the density ratio. Measured power is multiplied back by that
    root so the reference means what the calculator assumes it means.
    """
    laden: list[int] = [f.flight for f in (*hover, *cruise) if f.payload_kg != 0.0]
    if laden:
        raise EvalDataError(f"calibration must be unladen; laden flights given: {laden}")
    return Calibration(
        hover_power_w=_sea_level_reference(hover, lambda f: f.hover_power_w, site_m, "hover"),
        cruise_power_w=_sea_level_reference(cruise, lambda f: f.cruise_power_w, site_m, "cruise"),
        hover_flights=len(hover),
        cruise_flights=len(cruise),
    )


def eval_airframe(calibration: Calibration, cruise_speed_mps: float) -> Aircraft:
    """Return the M100 as the calculator sees it, flying at one commanded speed."""
    return Aircraft(
        id="CMU_M100_eval",
        name="DJI Matrice 100 (CMU delivery record, eval only)",
        weight_kg=M100_UNLADEN_MASS_KG,
        max_payload_kg=_UNREAD_LIMIT,
        battery_wh=M100_BATTERY_WH,
        max_wind_mps=_UNREAD_LIMIT,
        cruise_speed_mps=cruise_speed_mps,
        hover_power_w=calibration.hover_power_w,
        cruise_power_w=calibration.cruise_power_w,
        max_temp_c=_UNREAD_LIMIT,
        min_temp_c=-_UNREAD_LIMIT,
    )


def _planner_legs(flight: MeasuredFlight) -> int:
    """Return the legs the planner is told: as measured, and never fewer than one."""
    return max(flight.legs or 0, 1)


def _planner_wind(flight: MeasuredFlight, wind: WindInput) -> float | None:
    """Return the wind the planner is told, or None if this flight has no reading."""
    if wind is WindInput.CALM:
        return 0.0
    return flight.surface_wind_mps


def predict(
    flight: MeasuredFlight, calibration: Calibration, wind_mps: float, site_m: float
) -> Calculations:
    """Return the calculator's assessment of the route this flight actually flew."""
    elevation: float = _elevation(flight, site_m)
    params = MissionParams(
        distance_m=flight.distance_m or 0.0,
        hover_time_s=flight.hover_s or 0.0,
        target_altitude_m=flight.commanded_altitude_m or 0.0,
        elevation_m=elevation,
        latitude=SITE_LATITUDE,
        longitude=SITE_LONGITUDE,
        legs=_planner_legs(flight),
    )
    weather = WeatherReading(
        temperature_c=isa_temperature_c(elevation),
        wind_speed_mps=wind_mps,
        wind_gust_mps=wind_mps,
        wind_direction=0.0,
        humidity_percent=50.0,
        conditions="recorded flight",
        source=WeatherSource.FIXTURE,
    )
    payload = Payload(
        id="CMU_M100_box", name="Delivery box", weight_kg=flight.payload_kg, power_draw_w=0.0
    )
    return assess_mission(
        aircraft=eval_airframe(calibration, flight.commanded_speed_mps),
        payload=payload,
        params=params,
        weather=weather,
    )


def profile_seconds(flight: MeasuredFlight, result: Calculations) -> float:
    """Return the flight time the calculator's profile implies.

    Cruise at the achievable ground speed, the hover time as given, climb and
    descent at the planner's default vertical speed, and the maneuver time for
    the measured legs. Comparing it with the measured motor-on time separates
    "the route took longer than modeled" from "the aircraft drew more power than
    modeled".
    """
    distance_m: float = flight.distance_m or 0.0
    cruise_s: float = distance_m / result.ground_speed_mps
    vertical_s: float = 2.0 * (flight.commanded_altitude_m or 0.0) / DEFAULT_VERTICAL_SPEED_MPS
    maneuver_s: float = calculate_maneuver_seconds(
        distance_m=distance_m,
        legs=_planner_legs(flight),
        speed_mps=flight.commanded_speed_mps,
        accel_mps2=DEFAULT_HORIZONTAL_ACCEL_MPS2,
        settle_s=DEFAULT_STOP_SETTLE_S,
    )
    return cruise_s + (flight.hover_s or 0.0) + vertical_s + maneuver_s


def score_flights(
    flights: Sequence[MeasuredFlight], calibration: Calibration, wind: WindInput, site_m: float
) -> ScoredSet:
    """Return each flight's score, plus those the calculator refused or cannot score."""
    scores: list[FlightScore] = []
    refused: list[int] = []
    unscorable: list[int] = []
    for flight in flights:
        wind_mps: float | None = _planner_wind(flight, wind)
        if wind_mps is None or flight.energy_wh is None or flight.motor_on_s is None:
            unscorable.append(flight.flight)
            continue
        result: Calculations = predict(flight, calibration, wind_mps, site_m)
        if not result.safety_flags.cruise_achievable:
            refused.append(flight.flight)
            continue
        scores.append(
            FlightScore(
                flight=flight.flight,
                payload_kg=flight.payload_kg,
                commanded_speed_mps=flight.commanded_speed_mps,
                commanded_altitude_m=flight.commanded_altitude_m or 0.0,
                measured_wh=flight.energy_wh,
                predicted_wh=result.energy_required_wh,
                measured_s=flight.motor_on_s,
                predicted_s=profile_seconds(flight, result),
            )
        )
    return ScoredSet(tuple(scores), tuple(refused), tuple(unscorable))


def nearest_rank(values: Sequence[float], fraction: float) -> float:
    """Return the nearest-rank quantile: the smallest value at or above ``fraction``."""
    if not values:
        raise EvalDataError("no values to take a quantile of")
    ordered: list[float] = sorted(values)
    rank: int = max(1, math.ceil(fraction * len(ordered)))
    return ordered[rank - 1]


def summarize(
    scores: Sequence[FlightScore], reserve_percent: float = DEFAULT_RESERVE_PERCENT
) -> ErrorSummary:
    """Return error statistics, with Wilson intervals on the two failure rates."""
    if not scores:
        raise EvalDataError("no scored flights to summarize")
    errors: list[float] = [s.error_pct for s in scores]
    reserves: list[float] = [s.required_reserve_pct for s in scores]
    return ErrorSummary(
        n=len(scores),
        bias_pct=mean(errors),
        mean_abs_pct=mean(abs(e) for e in errors),
        p95_abs_pct=nearest_rank([abs(e) for e in errors], _P95),
        required_reserve_p95_pct=nearest_rank(reserves, _P95),
        required_reserve_max_pct=max(reserves),
        underpredicted=wilson(sum(1 for e in errors if e < 0.0), len(scores)),
        reserve_exceeded=wilson(sum(1 for r in reserves if r > reserve_percent), len(scores)),
    )


def fit_exponent(points: Sequence[tuple[str, float, float]]) -> float | None:
    """Return the within-group slope of ln(power) on ln(mass).

    Each point is ``(group, mass_kg, power_w)``. Demeaning within a group removes
    whatever the group shares (here, commanded speed), so the slope reads the
    mass effect alone. None when no group spans two masses.
    """
    groups: dict[str, list[tuple[float, float]]] = {}
    for group, mass_kg, power_w in points:
        groups.setdefault(group, []).append((math.log(mass_kg), math.log(power_w)))
    numerator: float = 0.0
    denominator: float = 0.0
    for members in groups.values():
        x_bar: float = mean(x for x, _ in members)
        y_bar: float = mean(y for _, y in members)
        numerator += sum((x - x_bar) * (y - y_bar) for x, y in members)
        denominator += sum((x - x_bar) ** 2 for x, _ in members)
    if denominator <= 0.0:
        return None
    return numerator / denominator


def _exponent_points(
    flights: Iterable[MeasuredFlight], power: Callable[[MeasuredFlight], float | None]
) -> list[tuple[str, float, float]]:
    """Return ``(speed group, mass, power)`` for every flight carrying the figure."""
    points: list[tuple[str, float, float]] = []
    for flight in flights:
        watts: float | None = power(flight)
        if watts is not None and watts > 0.0:
            points.append((f"{flight.commanded_speed_mps:.1f}", flight.takeoff_mass_kg, watts))
    return points


def mass_exponents(flights: Sequence[MeasuredFlight]) -> dict[str, object]:
    """Return fitted mass exponents for cruise and waypoint hover, beside the model's.

    A diagnostic, not a prediction: it uses every route flight, laden or not,
    because it asks what shape the data has rather than how well a fit predicts.
    """
    cruise_points = _exponent_points(flights, lambda f: f.cruise_power_w)
    hover_points = _exponent_points(flights, lambda f: f.hover_power_w)
    by_speed: dict[str, float | None] = {}
    for speed in sorted({group for group, _, _ in cruise_points}, key=float):
        by_speed[speed] = _rounded(fit_exponent([p for p in cruise_points if p[0] == speed]))
    return {
        "model": MOMENTUM_MASS_EXPONENT,
        "cruise_pooled": _rounded(fit_exponent(cruise_points)),
        "cruise_by_speed_mps": by_speed,
        "hover_pooled": _rounded(fit_exponent(hover_points)),
        "cruise_points": len(cruise_points),
        "hover_points": len(hover_points),
        "mass_range_kg": [
            _rounded(min(f.takeoff_mass_kg for f in flights)),
            _rounded(max(f.takeoff_mass_kg for f in flights)),
        ],
    }


def _line(points: Sequence[tuple[float, float]]) -> tuple[float, float] | None:
    """Return the least-squares ``(slope, intercept)`` of y on x, or None if unsupported.

    Unsupported is fewer than ``MIN_CALIBRATION_FLIGHTS`` points, or x never varying.
    """
    if len(points) < MIN_CALIBRATION_FLIGHTS:
        return None
    x_bar: float = mean(x for x, _ in points)
    y_bar: float = mean(y for _, y in points)
    spread: float = sum((x - x_bar) ** 2 for x, _ in points)
    if spread <= 0.0:
        return None
    slope: float = sum((x - x_bar) * (y - y_bar) for x, y in points) / spread
    return slope, y_bar - slope * x_bar


def _leg_excess_points(flights: Iterable[MeasuredFlight]) -> list[tuple[float, float]]:
    """Return ``(speed, seconds per leg beyond distance / speed)`` per route flight."""
    points: list[tuple[float, float]] = []
    for flight in flights:
        if not flight.legs or flight.horizontal_s is None or flight.distance_m is None:
            continue
        excess_s: float = flight.horizontal_s - flight.distance_m / flight.commanded_speed_mps
        points.append((flight.commanded_speed_mps, excess_s / flight.legs))
    return points


def maneuver_fit(flights: Sequence[MeasuredFlight]) -> dict[str, object]:
    """Return the acceleration and settle these flights imply, beside the calculator's.

    Each leg costs ``speed / accel + settle`` beyond ``distance / speed``, so the
    excess per leg against speed is a line with slope ``1 / accel`` and intercept
    ``settle``. Pass unladen flights only: they fit the calculator's defaults, and
    the laden ones are scored against them.
    """
    points: list[tuple[float, float]] = _leg_excess_points(flights)
    line: tuple[float, float] | None = _line(points)
    accel_mps2: float | None = None
    settle_s: float | None = None
    if line is not None and line[0] > 0.0:
        accel_mps2, settle_s = 1.0 / line[0], line[1]
    return {
        "flights": len(points),
        "accel_mps2": _rounded(accel_mps2),
        "settle_s": _rounded(settle_s),
        "calculator_accel_mps2": DEFAULT_HORIZONTAL_ACCEL_MPS2,
        "calculator_settle_s": DEFAULT_STOP_SETTLE_S,
    }


def _rounded(value: float | None) -> float | None:
    """Return a value rounded for a stable report, keeping None."""
    return None if value is None else round(value, _PLACES)


def _interval_json(interval: Interval) -> dict[str, object]:
    """Return an interval in the shape the retrieval baseline uses, plus its count."""
    return {
        "count": round(interval.rate * interval.n),
        "rate": _rounded(interval.rate),
        "ci95": [_rounded(interval.low), _rounded(interval.high)],
        "n": interval.n,
    }


def summary_json(summary: ErrorSummary) -> dict[str, object]:
    """Return an error summary as report JSON."""
    return {
        "n": summary.n,
        "bias_pct": _rounded(summary.bias_pct),
        "mean_abs_pct": _rounded(summary.mean_abs_pct),
        "p95_abs_pct": _rounded(summary.p95_abs_pct),
        "required_reserve_p95_pct": _rounded(summary.required_reserve_p95_pct),
        "required_reserve_max_pct": _rounded(summary.required_reserve_max_pct),
        "underpredicted": _interval_json(summary.underpredicted),
        "reserve_exceeded": _interval_json(summary.reserve_exceeded),
    }


def _grouped(
    scores: Sequence[FlightScore], key: Callable[[FlightScore], float], fmt: str
) -> dict[str, object]:
    """Return a summary per value of ``key``, in ascending order."""
    return {
        format(value, fmt): summary_json(summarize([s for s in scores if key(s) == value]))
        for value in sorted({key(s) for s in scores})
    }


def _worst(scores: Sequence[FlightScore]) -> list[dict[str, object]]:
    """Return the flights that needed the most reserve."""
    ranked = sorted(scores, key=lambda s: (s.required_reserve_pct, -s.flight), reverse=True)
    return [
        {
            "flight": s.flight,
            "payload_g": round(s.payload_kg * 1000.0),
            "commanded_speed_mps": s.commanded_speed_mps,
            "measured_wh": _rounded(s.measured_wh),
            "predicted_wh": _rounded(s.predicted_wh),
            "required_reserve_pct": _rounded(s.required_reserve_pct),
        }
        for s in ranked[:_WORST_SHOWN]
    ]


def _wind_section(
    split: Split, calibration: Calibration, wind: WindInput, site_m: float
) -> dict[str, object]:
    """Return held-out and in-sample results for one wind input."""
    held_out: ScoredSet = score_flights(split.held_out, calibration, wind, site_m)
    in_sample: ScoredSet = score_flights(split.cruise_calibration, calibration, wind, site_m)
    return {
        "held_out": summary_json(summarize(held_out.scores)),
        "in_sample": summary_json(summarize(in_sample.scores)),
        "held_out_by_payload_g": _grouped(
            held_out.scores, lambda s: round(s.payload_kg * 1000.0), "d"
        ),
        "held_out_by_speed_mps": _grouped(held_out.scores, lambda s: s.commanded_speed_mps, ".1f"),
        "held_out_by_altitude_m": _grouped(
            held_out.scores, lambda s: s.commanded_altitude_m, ".0f"
        ),
        "held_out_time_and_power": {
            "median_time_ratio": _rounded(median(s.time_ratio for s in held_out.scores)),
            "median_power_ratio": _rounded(median(s.power_ratio for s in held_out.scores)),
        },
        "refused": list(held_out.refused),
        "unscorable": list(held_out.unscorable),
        "worst_held_out": _worst(held_out.scores),
    }


def build_report(flights: Sequence[MeasuredFlight], derived_sha256: str) -> dict[str, object]:
    """Return the full reality-check report for the derived table."""
    split: Split = split_flights(flights)
    site_m: float = site_elevation_m(flights)
    calibration: Calibration = calibrate(split.hover_calibration, split.cruise_calibration, site_m)
    return {
        "track": "reality_check",
        "dataset": DATASET_ID,
        "derived_sha256": derived_sha256,
        "calculator_version": CALCULATOR_VERSION,
        "reserve_percent": DEFAULT_RESERVE_PERCENT,
        "planner_defaults": {
            "vertical_speed_mps": DEFAULT_VERTICAL_SPEED_MPS,
            "climb_efficiency": DEFAULT_CLIMB_EFFICIENCY,
            "horizontal_accel_mps2": DEFAULT_HORIZONTAL_ACCEL_MPS2,
            "stop_settle_s": DEFAULT_STOP_SETTLE_S,
            "legs": "measured per flight",
            "temperature": "ISA at each flight's launch elevation",
        },
        "site_elevation_m": _rounded(site_m),
        "calibration": {
            "hover_power_w": _rounded(calibration.hover_power_w),
            "cruise_power_w": _rounded(calibration.cruise_power_w),
            "hover_flights": calibration.hover_flights,
            "cruise_flights": calibration.cruise_flights,
            "reference": "ISA sea level, unladen takeoff mass 3.68 kg",
        },
        "split": {
            "hover_calibration": [f.flight for f in split.hover_calibration],
            "cruise_calibration": len(split.cruise_calibration),
            "held_out": len(split.held_out),
            "excluded": [{"flight": n, "reason": r} for n, r in split.excluded],
        },
        "wind_inputs": {
            wind.value: _wind_section(split, calibration, wind, site_m) for wind in WindInput
        },
        "mass_exponent": mass_exponents([*split.cruise_calibration, *split.held_out]),
        "maneuver": maneuver_fit(split.cruise_calibration),
    }
