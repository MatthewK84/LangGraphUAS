"""The maneuver term: time a route's stops add beyond distance / speed.

Hand-computed figures pin the formula; properties pin its direction. Each
property was run against a calculator with the term reversed and watched fail.
"""

import math

import pytest
from hypothesis import given
from hypothesis import strategies as st

from suas.calculations.assessment import (
    DEFAULT_HORIZONTAL_ACCEL_MPS2,
    DEFAULT_STOP_SETTLE_S,
    assess_mission,
)
from suas.calculations.physics import calculate_maneuver_energy, calculate_maneuver_seconds
from suas.reference_data import AIRCRAFT_FILE, load_rows
from suas.schemas.domain import Aircraft, Payload
from suas.schemas.requests import MissionParams
from suas.schemas.responses import Calculations, WeatherReading

_AIRCRAFT = Aircraft(
    id="TEST",
    name="Test Bird",
    weight_kg=6.0,
    max_payload_kg=2.7,
    battery_wh=588.0,
    max_wind_mps=12.0,
    cruise_speed_mps=15.0,
    hover_power_w=820.0,
    cruise_power_w=690.0,
    max_temp_c=50.0,
    min_temp_c=-20.0,
)
_PAYLOAD = Payload(id="P", name="Sensor", weight_kg=0.9, power_draw_w=28.0)
_PARAMS = MissionParams(
    distance_m=1000.0,
    hover_time_s=60.0,
    target_altitude_m=120.0,
    elevation_m=0.0,
    latitude=34.0,
    longitude=-80.0,
)

_legs = st.integers(min_value=1, max_value=100)
_distance_m = st.floats(min_value=0.0, max_value=20000.0, allow_nan=False)


def _seconds(distance_m: float, legs: int, speed: float = 10.0, settle: float = 1.0) -> float:
    return calculate_maneuver_seconds(
        distance_m=distance_m, legs=legs, speed_mps=speed, accel_mps2=2.0, settle_s=settle
    )


def _assess(*, legs: int = 1, distance_m: float = 1000.0, wind: float = 0.0) -> Calculations:
    return assess_mission(
        aircraft=_AIRCRAFT,
        payload=_PAYLOAD,
        params=_PARAMS.model_copy(update={"legs": legs, "distance_m": distance_m}),
        weather=WeatherReading(
            temperature_c=20.0,
            wind_speed_mps=wind,
            wind_gust_mps=wind,
            wind_direction=90.0,
            humidity_percent=40.0,
            conditions="generated",
        ),
    )


def test_a_leg_that_reaches_cruise_costs_speed_over_accel_plus_the_settle() -> None:
    # 10 m/s at 2 m/s^2 needs 50 m; a 300 m leg has room, so 5 s + 1 s.
    assert _seconds(300.0, 1) == pytest.approx(6.0)


def test_a_leg_too_short_for_cruise_accelerates_half_way_and_brakes_half_way() -> None:
    # 20 m at 2 m/s^2 with no cruise: 2 * sqrt(20 / 2) s, less 20 / 10 s charged.
    assert _seconds(20.0, 1, settle=0.0) == pytest.approx(2.0 * math.sqrt(10.0) - 2.0)


def test_the_two_cases_meet_where_a_leg_just_reaches_cruise() -> None:
    at_boundary: float = 10.0 * 10.0 / 2.0
    assert _seconds(at_boundary, 1, settle=0.0) == pytest.approx(5.0)
    assert _seconds(at_boundary - 1e-6, 1, settle=0.0) == pytest.approx(5.0)


def test_each_leg_pays_its_own_overhead() -> None:
    assert _seconds(900.0, 3) == pytest.approx(3 * 6.0)


@pytest.mark.parametrize(
    ("distance_m", "legs", "speed", "accel"),
    [(0.0, 1, 10.0, 2.0), (300.0, 0, 10.0, 2.0), (300.0, 1, 0.0, 2.0), (300.0, 1, 10.0, 0.0)],
)
def test_no_movement_costs_nothing(
    distance_m: float, legs: int, speed: float, accel: float
) -> None:
    seconds = calculate_maneuver_seconds(
        distance_m=distance_m, legs=legs, speed_mps=speed, accel_mps2=accel, settle_s=1.0
    )
    assert seconds == 0.0


def test_energy_is_hover_plus_payload_power_for_the_time() -> None:
    assert calculate_maneuver_energy(
        maneuver_s=36.0, hover_power_w=900.0, payload_power_w=100.0
    ) == pytest.approx(10.0)
    assert calculate_maneuver_energy(maneuver_s=0.0, hover_power_w=900.0, payload_power_w=0.0) == 0


def test_the_defaults_are_the_fitted_m100_figures_rounded_up() -> None:
    # Unladen M100 fit with measured legs: 1.95 m/s^2, 0.47 s (eval/REALITY.md).
    per_leg_default: float = 12.0 / DEFAULT_HORIZONTAL_ACCEL_MPS2 + DEFAULT_STOP_SETTLE_S
    per_leg_fit: float = 12.0 / 1.95 + 0.47
    assert per_leg_default > per_leg_fit


def test_a_mission_with_no_distance_charges_no_maneuver() -> None:
    assert _assess(distance_m=0.0).energy_breakdown.maneuver_wh == 0.0


def test_a_headwind_does_not_shrink_the_overhead() -> None:
    # Overhead uses airspeed: wind lowers the modeled ground speed, not this.
    calm = _assess(wind=0.0).energy_breakdown.maneuver_wh
    assert _assess(wind=8.0).energy_breakdown.maneuver_wh == calm


def test_more_legs_cost_more_energy_over_the_same_distance() -> None:
    assert _assess(legs=4).energy_required_wh > _assess(legs=1).energy_required_wh


def test_hover_power_is_the_higher_figure_for_every_catalog_airframe() -> None:
    # calculate_maneuver_energy charges hover power on the strength of this.
    for row in load_rows(AIRCRAFT_FILE):
        aircraft = Aircraft.model_validate(row)
        assert aircraft.hover_power_w >= aircraft.cruise_power_w, aircraft.id


@given(_legs, _legs, _distance_m)
def test_overhead_never_falls_as_legs_are_added(a: int, b: int, distance: float) -> None:
    few, many = (a, b) if a <= b else (b, a)
    assert _seconds(distance, many) >= _seconds(distance, few) - 1e-9


@given(_distance_m, _distance_m, _legs)
def test_overhead_never_falls_as_the_route_gets_longer(a: float, b: float, legs: int) -> None:
    short, long = (a, b) if a <= b else (b, a)
    assert _seconds(long, legs) >= _seconds(short, legs) - 1e-9
