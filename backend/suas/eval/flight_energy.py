"""Measured energy and flight phases from recorded multirotor telemetry.

Pure functions over samples already parsed into numbers: no file, network or
database access. The offline reality-check track uses them to turn a public
flight record into the measured side of a comparison with the calculator.

Nothing here can reach the reference data. ``suas.calculations.from_log`` is the
only path by which a measured figure enters ``aircraft.json``, and this module
deliberately does not feed it. It does reuse that module's phase thresholds, so a
"hover" sample here means what it means there.

Three choices decide what "measured" means, and each is stated where it is made:

- Energy is integrated over the motor-on window, arming to disarming. That is
  what the battery pays, including the seconds of spin-up and post-landing idle
  that the calculator does not model. Leaving them out would flatter it.
- A motor-on sample drawing less than half the flight's median power is on the
  ground. Without that rule, post-landing idle reads as hover and inflates the
  hover time handed to the calculator, which would also flatter it.
- Velocity is rotated into the world frame before any phase is decided. The
  public M100 record stores body-frame velocity, so its raw vertical channel
  carries forward speed through pitch and is not a climb rate.
"""

import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from enum import StrEnum
from itertools import pairwise
from statistics import median
from typing import Final

from suas.calculations.from_log import (
    MAX_CRUISE_CLIMB_RATE_MPS,
    MAX_HOVER_CLIMB_RATE_MPS,
    MAX_HOVER_SPEED_MPS,
    MIN_CRUISE_SPEED_MPS,
)

# Motors are spinning above this current. The M100 record's no-propeller ground
# tests never exceed 0.52 A, and every flight crosses 2 A within 0.3 s of
# spin-up, so the threshold separates the two with room on both sides.
MOTOR_ON_CURRENT_A: Final[float] = 2.0

# A motor-on sample below this fraction of the flight's median power is idling
# on the ground. Hover and descent draw roughly 400 to 600 W on the M100; idle
# after landing draws under 100 W.
GROUND_POWER_FRACTION: Final[float] = 0.5

# Fewest intervals of a phase before its mean power is reported. Matches the
# medium-confidence bar in suas.calculations.from_log.
MIN_PHASE_SAMPLES: Final[int] = 15

# Fewest motors-off samples before their median wind counts as a surface reading.
MIN_SURFACE_SAMPLES: Final[int] = 5

_SECONDS_PER_HOUR: Final[float] = 3600.0


class Phase(StrEnum):
    """What the aircraft was doing over one interval between samples."""

    GROUND = "ground"
    CLIMB = "climb"
    DESCENT = "descent"
    HOVER = "hover"
    CRUISE = "cruise"
    TRANSITION = "transition"


@dataclass(frozen=True)
class TelemetrySample:
    """One synchronized reading, with velocity already in the world frame."""

    time_s: float
    voltage_v: float
    current_a: float
    altitude_m: float
    east_mps: float
    north_mps: float
    up_mps: float
    wind_mps: float

    @property
    def power_w(self) -> float:
        """Return electrical power drawn from the pack."""
        return self.voltage_v * self.current_a

    @property
    def horizontal_speed_mps(self) -> float:
        """Return speed over the ground in the horizontal plane."""
        return math.hypot(self.east_mps, self.north_mps)


@dataclass(frozen=True)
class PhaseTotals:
    """Time, energy and interval count accumulated in one phase."""

    seconds: float
    energy_j: float
    intervals: int

    def mean_power_w(self) -> float | None:
        """Return time-weighted mean power, or None below the sample bar."""
        if self.intervals < MIN_PHASE_SAMPLES or self.seconds <= 0.0:
            return None
        return self.energy_j / self.seconds


@dataclass(frozen=True)
class FlightSummary:
    """Measured totals for one flight's motor-on window."""

    motor_on_s: float
    energy_wh: float
    distance_m: float
    phases: Mapping[Phase, PhaseTotals]
    ground_elevation_m: float | None
    surface_wind_mps: float | None
    pre_arm_samples: int
    sample_count: int
    max_gap_s: float
    legs: int


def world_velocity(
    body: tuple[float, float, float],
    orientation: tuple[float, float, float, float],
) -> tuple[float, float, float]:
    """Return a body-frame vector rotated into the world frame.

    Args:
        body: Velocity in the body frame, meters per second.
        orientation: Unit quaternion ``(x, y, z, w)`` rotating body to world.
    """
    vx, vy, vz = body
    qx, qy, qz, qw = orientation
    tx: float = 2.0 * (qy * vz - qz * vy)
    ty: float = 2.0 * (qz * vx - qx * vz)
    tz: float = 2.0 * (qx * vy - qy * vx)
    return (
        vx + qw * tx + (qy * tz - qz * ty),
        vy + qw * ty + (qz * tx - qx * tz),
        vz + qw * tz + (qx * ty - qy * tx),
    )


def motor_on_window(samples: Sequence[TelemetrySample]) -> tuple[int, int] | None:
    """Return the first and last index drawing motor current, or None if never."""
    indices: list[int] = [
        index for index, sample in enumerate(samples) if sample.current_a > MOTOR_ON_CURRENT_A
    ]
    if len(indices) < 2:
        return None
    return indices[0], indices[-1]


def classify(sample: TelemetrySample, ground_power_w: float) -> Phase:
    """Return the phase of the interval that starts at ``sample``.

    Args:
        sample: The reading at the start of the interval.
        ground_power_w: Power below which a motor-on sample is on the ground.
    """
    if sample.power_w < ground_power_w:
        return Phase.GROUND
    if sample.up_mps > MAX_CRUISE_CLIMB_RATE_MPS:
        return Phase.CLIMB
    if sample.up_mps < -MAX_CRUISE_CLIMB_RATE_MPS:
        return Phase.DESCENT
    speed: float = sample.horizontal_speed_mps
    if speed <= MAX_HOVER_SPEED_MPS and abs(sample.up_mps) <= MAX_HOVER_CLIMB_RATE_MPS:
        return Phase.HOVER
    if speed >= MIN_CRUISE_SPEED_MPS:
        return Phase.CRUISE
    return Phase.TRANSITION


def count_legs(window: Sequence[TelemetrySample]) -> int:
    """Return how many stop-to-stop horizontal legs the samples hold.

    A leg starts when horizontal speed reaches cruise speed and ends when it falls
    back to hover speed. The gap between the two thresholds is hysteresis: a slow
    turn that never gets down to hover speed stays one leg, not two. On the M100
    record this reads three legs on every one of the 182 R1 flights, and the
    same count with a stop threshold of 1.0 m/s.
    """
    legs: int = 0
    moving: bool = False
    for sample in window:
        speed: float = sample.horizontal_speed_mps
        if not moving and speed >= MIN_CRUISE_SPEED_MPS:
            moving = True
            legs += 1
        elif moving and speed <= MAX_HOVER_SPEED_MPS:
            moving = False
    return legs


def _accumulate(
    window: Sequence[TelemetrySample], ground_power_w: float
) -> tuple[dict[Phase, PhaseTotals], float, float]:
    """Return per-phase totals, horizontal distance and the largest sample gap."""
    totals: dict[Phase, PhaseTotals] = {phase: PhaseTotals(0.0, 0.0, 0) for phase in Phase}
    distance_m: float = 0.0
    max_gap_s: float = 0.0
    for start, end in pairwise(window):
        dt: float = end.time_s - start.time_s
        if dt <= 0.0:
            continue
        phase: Phase = classify(start, ground_power_w)
        energy_j: float = 0.5 * (start.power_w + end.power_w) * dt
        previous: PhaseTotals = totals[phase]
        totals[phase] = PhaseTotals(
            seconds=previous.seconds + dt,
            energy_j=previous.energy_j + energy_j,
            intervals=previous.intervals + 1,
        )
        distance_m += 0.5 * (start.horizontal_speed_mps + end.horizontal_speed_mps) * dt
        max_gap_s = max(max_gap_s, dt)
    return totals, distance_m, max_gap_s


def _ground_elevation_m(samples: Sequence[TelemetrySample], first: int, last: int) -> float | None:
    """Return the median altitude while the motors were off, before or after flight."""
    before: list[float] = [sample.altitude_m for sample in samples[:first]]
    if before:
        return median(before)
    after: list[float] = [sample.altitude_m for sample in samples[last + 1 :]]
    if after:
        return median(after)
    return None


def _surface_wind_mps(pre_arm: Sequence[TelemetrySample]) -> float | None:
    """Return the median raw wind reading before arming, rotors still."""
    if len(pre_arm) < MIN_SURFACE_SAMPLES:
        return None
    return median(sample.wind_mps for sample in pre_arm)


def summarize_flight(samples: Sequence[TelemetrySample]) -> FlightSummary | None:
    """Return measured totals for a flight, or None if the motors never ran.

    Args:
        samples: Every reading in the record, in time order.
    """
    window_bounds: tuple[int, int] | None = motor_on_window(samples)
    if window_bounds is None:
        return None
    first, last = window_bounds
    window: Sequence[TelemetrySample] = samples[first : last + 1]
    ground_power_w: float = GROUND_POWER_FRACTION * median(s.power_w for s in window)
    totals, distance_m, max_gap_s = _accumulate(window, ground_power_w)
    energy_j: float = sum(phase.energy_j for phase in totals.values())
    return FlightSummary(
        motor_on_s=window[-1].time_s - window[0].time_s,
        energy_wh=energy_j / _SECONDS_PER_HOUR,
        distance_m=distance_m,
        phases=totals,
        ground_elevation_m=_ground_elevation_m(samples, first, last),
        surface_wind_mps=_surface_wind_mps(samples[:first]),
        pre_arm_samples=first,
        sample_count=len(samples),
        max_gap_s=max_gap_s,
        legs=count_legs(window),
    )
