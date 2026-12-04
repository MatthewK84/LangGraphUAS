"""Measured energy and flight phases from telemetry (suas.eval.flight_energy)."""

import math

import pytest

from suas.eval.flight_energy import (
    GROUND_POWER_FRACTION,
    MIN_PHASE_SAMPLES,
    MOTOR_ON_CURRENT_A,
    Phase,
    PhaseTotals,
    TelemetrySample,
    classify,
    count_legs,
    motor_on_window,
    summarize_flight,
    world_velocity,
)

VOLTS: float = 25.0


def _sample(
    time_s: float,
    current_a: float,
    *,
    east: float = 0.0,
    north: float = 0.0,
    up: float = 0.0,
    altitude: float = 300.0,
    wind: float = 0.0,
) -> TelemetrySample:
    return TelemetrySample(
        time_s=time_s,
        voltage_v=VOLTS,
        current_a=current_a,
        altitude_m=altitude,
        east_mps=east,
        north_mps=north,
        up_mps=up,
        wind_mps=wind,
    )


def _segment(
    start_s: float, count: int, current_a: float, **kwargs: float
) -> list[TelemetrySample]:
    return [_sample(start_s + 0.2 * i, current_a, **kwargs) for i in range(count)]


def _flight() -> list[TelemetrySample]:
    """Motors off, climb, cruise, hover, descent, idle, motors off: 0.2 s apart."""
    samples: list[TelemetrySample] = []
    samples += _segment(0.0, 10, 0.1, wind=2.0, altitude=250.0)  # pre-arm, motors off
    samples += _segment(2.0, 50, 20.0, up=2.5)  # climb
    samples += _segment(12.0, 100, 20.0, north=5.0)  # cruise at 5 m/s
    samples += _segment(32.0, 50, 20.0)  # hover
    samples += _segment(42.0, 50, 20.0, up=-2.0)  # descent
    samples += _segment(52.0, 10, 3.0)  # idle on the ground after landing
    samples += _segment(54.0, 5, 0.1, altitude=251.0)  # disarmed
    return samples


def test_identity_orientation_leaves_velocity_unchanged() -> None:
    assert world_velocity((1.0, 2.0, 3.0), (0.0, 0.0, 0.0, 1.0)) == (1.0, 2.0, 3.0)


def test_a_quarter_turn_about_vertical_rotates_forward_into_the_side_axis() -> None:
    half: float = math.sqrt(0.5)
    east, north, up = world_velocity((1.0, 0.0, 0.0), (0.0, 0.0, half, half))
    assert east == pytest.approx(0.0, abs=1e-12)
    assert north == pytest.approx(1.0)
    assert up == pytest.approx(0.0, abs=1e-12)


def test_pitch_moves_body_forward_speed_into_the_vertical_axis() -> None:
    # The public record stores body-frame velocity; a pitched aircraft flying
    # level reports vertical body speed that is not a climb rate.
    angle: float = math.radians(10.0)
    pitch = (0.0, math.sin(angle / 2.0), 0.0, math.cos(angle / 2.0))
    _, _, up = world_velocity((5.0 * math.cos(angle), 0.0, 5.0 * math.sin(angle)), pitch)
    assert up == pytest.approx(0.0, abs=1e-9)


def test_motor_window_spans_first_to_last_sample_over_threshold() -> None:
    samples = [_sample(t, c) for t, c in enumerate([0.1, 0.1, 5.0, 0.5, 20.0, 3.0, 0.1])]
    assert motor_on_window(samples) == (2, 5)


def test_motors_that_never_spin_give_no_window() -> None:
    samples = [_sample(float(t), MOTOR_ON_CURRENT_A) for t in range(10)]
    assert motor_on_window(samples) is None
    assert summarize_flight(samples) is None


def test_one_spike_is_not_a_window() -> None:
    samples = [_sample(0.0, 0.1), _sample(1.0, 15.0), _sample(2.0, 0.1)]
    assert motor_on_window(samples) is None


@pytest.mark.parametrize(
    ("kwargs", "current", "expected"),
    [
        ({}, 3.0, Phase.GROUND),
        ({"up": 2.0}, 20.0, Phase.CLIMB),
        ({"up": -2.0}, 20.0, Phase.DESCENT),
        ({}, 20.0, Phase.HOVER),
        ({"east": 1.0, "north": 1.0}, 20.0, Phase.HOVER),
        ({"north": 5.0}, 20.0, Phase.CRUISE),
        ({"north": 2.0}, 20.0, Phase.TRANSITION),
        ({"north": 5.0, "up": 0.8}, 20.0, Phase.CRUISE),
        ({"up": 0.8}, 20.0, Phase.TRANSITION),
    ],
)
def test_classify(kwargs: dict[str, float], current: float, expected: Phase) -> None:
    ground_power_w: float = GROUND_POWER_FRACTION * 20.0 * VOLTS
    assert classify(_sample(0.0, current, **kwargs), ground_power_w) is expected


def test_energy_is_the_trapezoid_integral_over_the_motor_window() -> None:
    summary = summarize_flight(_flight())
    assert summary is not None
    # 250 intervals at 500 W, one ramp interval down to idle, 9 at 75 W.
    expected_j: float = 249 * 0.2 * 500.0 + 0.2 * (500.0 + 75.0) / 2.0 + 9 * 0.2 * 75.0
    assert summary.energy_wh == pytest.approx(expected_j / 3600.0)
    assert summary.motor_on_s == pytest.approx(52.0 + 9 * 0.2 - 2.0)


def test_phases_are_timed_and_idle_after_landing_is_not_hover() -> None:
    summary = summarize_flight(_flight())
    assert summary is not None
    phases = summary.phases
    assert phases[Phase.CLIMB].seconds == pytest.approx(10.0)
    assert phases[Phase.CRUISE].seconds == pytest.approx(20.0)
    assert phases[Phase.HOVER].seconds == pytest.approx(10.0)
    assert phases[Phase.DESCENT].seconds == pytest.approx(10.0)
    assert phases[Phase.GROUND].seconds == pytest.approx(9 * 0.2)
    assert phases[Phase.HOVER].mean_power_w() == pytest.approx(500.0)


def test_distance_integrates_horizontal_speed() -> None:
    summary = summarize_flight(_flight())
    assert summary is not None
    # 99 cruise intervals at 5 m/s, plus the half-interval ramps at each end.
    assert summary.distance_m == pytest.approx(99 * 0.2 * 5.0 + 2 * 0.2 * 2.5)


def test_surface_wind_and_elevation_come_from_the_motors_off_samples() -> None:
    summary = summarize_flight(_flight())
    assert summary is not None
    assert summary.pre_arm_samples == 10
    assert summary.surface_wind_mps == pytest.approx(2.0)
    assert summary.ground_elevation_m == pytest.approx(250.0)


def test_a_record_that_starts_airborne_takes_elevation_from_after_landing() -> None:
    samples = _flight()[10:]
    summary = summarize_flight(samples)
    assert summary is not None
    assert summary.pre_arm_samples == 0
    assert summary.surface_wind_mps is None
    assert summary.ground_elevation_m == pytest.approx(251.0)


def test_a_record_with_no_motors_off_samples_has_no_elevation() -> None:
    summary = summarize_flight(_segment(0.0, 40, 20.0))
    assert summary is not None
    assert summary.ground_elevation_m is None


def test_too_few_samples_of_a_phase_report_no_mean_power() -> None:
    assert PhaseTotals(10.0, 5000.0, MIN_PHASE_SAMPLES - 1).mean_power_w() is None
    assert PhaseTotals(10.0, 5000.0, MIN_PHASE_SAMPLES).mean_power_w() == pytest.approx(500.0)


def test_repeated_timestamps_are_skipped_not_divided_by() -> None:
    samples = [_sample(0.0, 20.0), _sample(0.0, 20.0), _sample(0.2, 20.0)]
    summary = summarize_flight(samples)
    assert summary is not None
    assert summary.energy_wh == pytest.approx(0.2 * 500.0 / 3600.0)
    assert summary.max_gap_s == pytest.approx(0.2)


def _speeds(*values: float) -> list[TelemetrySample]:
    return [_sample(0.2 * i, 20.0, north=v) for i, v in enumerate(values)]


@pytest.mark.parametrize(
    ("speeds", "legs"),
    [
        ((0.0, 0.0, 0.0), 0),  # hover only
        ((0.0, 2.9, 2.0, 0.0), 0),  # never reaches cruise speed
        ((0.0, 3.0, 5.0, 0.0), 1),  # exactly cruise speed starts a leg
        ((0.0, 5.0, 0.0, 5.0, 0.0, 5.0, 0.0), 3),  # three stops
        ((0.0, 5.0, 2.0, 5.0, 0.0), 1),  # a slow turn above hover speed is no stop
        ((0.0, 5.0, 1.5, 5.0, 0.0), 2),  # exactly hover speed is a stop
        ((0.0, 5.0, 5.0), 1),  # still moving when the record ends
    ],
)
def test_count_legs(speeds: tuple[float, ...], legs: int) -> None:
    assert count_legs(_speeds(*speeds)) == legs


def test_a_summary_counts_its_legs() -> None:
    summary = summarize_flight(_flight())
    assert summary is not None
    assert summary.legs == 1
