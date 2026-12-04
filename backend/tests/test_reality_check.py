"""The reality-check scorer (suas.eval.reality).

The control that matters most mirrors the mission pack's oracle: flights whose
"measured" energy is the calculator's own prediction must score zero error. If
they do not, the harness is broken before any real flight is compared.
"""

import dataclasses
import math

import pytest

from suas.calculations.battery import DEFAULT_RESERVE_PERCENT
from suas.errors import EvalDataError
from suas.eval.reality import (
    MIN_CALIBRATION_FLIGHTS,
    Calibration,
    FlightScore,
    MeasuredFlight,
    WindInput,
    build_report,
    calibrate,
    fit_exponent,
    maneuver_fit,
    nearest_rank,
    parse_flight,
    predict,
    profile_seconds,
    score_flights,
    site_elevation_m,
    split_flights,
    summarize,
)

SITE_M: float = 270.0
CALIBRATION = Calibration(
    hover_power_w=475.0, cruise_power_w=450.0, hover_flights=4, cruise_flights=6
)


def _flight(number: int = 1, **changes: object) -> MeasuredFlight:
    base = MeasuredFlight(
        flight=number,
        route="R1",
        payload_kg=0.25,
        commanded_speed_mps=8.0,
        commanded_altitude_m=50.0,
        ground_elevation_m=SITE_M,
        motor_on_s=150.0,
        energy_wh=20.0,
        distance_m=460.0,
        hover_s=12.0,
        cruise_power_w=500.0,
        hover_power_w=520.0,
        surface_wind_mps=1.5,
        legs=3,
        horizontal_s=80.0,
    )
    return dataclasses.replace(base, **changes)


def _as_measured(flight: MeasuredFlight, wind: WindInput, factor: float) -> MeasuredFlight:
    """Return the flight with measured energy set to ``factor`` times the prediction."""
    wind_mps = 0.0 if wind is WindInput.CALM else flight.surface_wind_mps or 0.0
    result = predict(flight, CALIBRATION, wind_mps, SITE_M)
    return dataclasses.replace(
        flight,
        energy_wh=result.energy_required_wh * factor,
        motor_on_s=profile_seconds(flight, result),
    )


def _row(**changes: str) -> dict[str, str]:
    row = {
        "flight": "7",
        "route": "R1",
        "payload_g": "500",
        "commanded_speed_mps": "10.0",
        "commanded_altitude_m": "75",
        "ground_elevation_m": "268.1",
        "motor_on_s": "140.2",
        "energy_wh": "21.5",
        "distance_m": "470.0",
        "hover_s": "10.5",
        "cruise_power_w": "560.0",
        "hover_power_w": "575.0",
        "surface_wind_mps": "",
        "legs": "3",
        "cruise_s": "52.5",
        "transition_s": "9.5",
    }
    row.update(changes)
    return row


# --- parsing -------------------------------------------------------------------


def test_a_row_parses_with_empty_cells_as_none() -> None:
    flight = parse_flight(_row())
    assert flight.flight == 7
    assert flight.payload_kg == pytest.approx(0.5)
    assert flight.takeoff_mass_kg == pytest.approx(4.18)
    assert flight.surface_wind_mps is None
    assert flight.legs == 3
    assert flight.horizontal_s == pytest.approx(62.0)


def test_a_flight_missing_a_phase_has_no_horizontal_time() -> None:
    assert parse_flight(_row(transition_s="")).horizontal_s is None
    assert parse_flight(_row(legs="")).legs is None


@pytest.mark.parametrize("bad", ["2.5", "-1"])
def test_a_leg_count_that_is_not_a_count_is_refused(bad: str) -> None:
    with pytest.raises(EvalDataError, match="legs"):
        parse_flight(_row(legs=bad))


@pytest.mark.parametrize("bad", ["nan", "inf", "seven"])
def test_a_bad_cell_is_refused_by_name(bad: str) -> None:
    with pytest.raises(EvalDataError, match="energy_wh"):
        parse_flight(_row(energy_wh=bad))


def test_a_missing_column_is_refused() -> None:
    row = _row()
    del row["hover_s"]
    with pytest.raises(EvalDataError, match="hover_s"):
        parse_flight(row)


def test_a_row_without_its_flight_number_is_refused() -> None:
    with pytest.raises(EvalDataError, match="flight"):
        parse_flight(_row(flight=""))


# --- split and calibration -----------------------------------------------------


def test_split_routes_each_flight_and_says_why_one_is_left_out() -> None:
    flights = [
        _flight(1, route="A1", energy_wh=None),
        _flight(2, route="H", payload_kg=0.0, commanded_altitude_m=3.0),
        _flight(3, payload_kg=0.0),
        _flight(4),
        _flight(5, route="R7", commanded_altitude_m=None),
        _flight(6, route="R2", energy_wh=None),
    ]
    split = split_flights(flights)
    assert [f.flight for f in split.hover_calibration] == [2]
    assert [f.flight for f in split.cruise_calibration] == [3]
    assert [f.flight for f in split.held_out] == [4]
    reasons = dict(split.excluded)
    assert set(reasons) == {1, 5, 6}
    assert "ground test" in reasons[1]
    assert "stepped altitude" in reasons[5]
    assert "motor-on" in reasons[6]


def test_calibration_refuses_a_laden_flight() -> None:
    hover = [_flight(n, route="H", payload_kg=0.0) for n in range(3)]
    cruise = [_flight(n, payload_kg=0.0) for n in range(3, 6)] + [_flight(9)]
    with pytest.raises(EvalDataError, match=r"unladen.*\[9\]"):
        calibrate(hover, cruise, SITE_M)


def test_calibration_needs_enough_flights() -> None:
    hover = [_flight(n, route="H", payload_kg=0.0) for n in range(MIN_CALIBRATION_FLIGHTS - 1)]
    cruise = [_flight(n, payload_kg=0.0) for n in range(10, 14)]
    with pytest.raises(EvalDataError, match="hover calibration"):
        calibrate(hover, cruise, SITE_M)


def test_calibration_at_isa_sea_level_is_the_median_measured_power() -> None:
    def at_sea_level(number: int, hover_w: float, cruise_w: float) -> MeasuredFlight:
        return _flight(
            number,
            payload_kg=0.0,
            ground_elevation_m=0.0,
            commanded_altitude_m=0.0,
            hover_power_w=hover_w,
            cruise_power_w=cruise_w,
        )

    flights = [
        at_sea_level(1, 470.0, 440.0),
        at_sea_level(2, 480.0, 460.0),
        at_sea_level(3, 490.0, 450.0),
    ]
    calibration = calibrate(flights, flights, SITE_M)
    assert calibration.hover_power_w == pytest.approx(480.0)
    assert calibration.cruise_power_w == pytest.approx(450.0)


def test_calibration_corrects_thin_air_back_to_sea_level() -> None:
    flights = [_flight(n, payload_kg=0.0, ground_elevation_m=1500.0) for n in range(3)]
    calibration = calibrate(flights, flights, SITE_M)
    # Thinner air raises measured power; the sea-level reference is lower.
    assert calibration.hover_power_w < 520.0


def test_site_elevation_is_the_median_of_recorded_ones() -> None:
    flights = [
        _flight(1, ground_elevation_m=260.0),
        _flight(2, ground_elevation_m=None),
        _flight(3),
    ]
    assert site_elevation_m(flights) == pytest.approx((260.0 + SITE_M) / 2.0)
    with pytest.raises(EvalDataError):
        site_elevation_m([_flight(1, ground_elevation_m=None)])


# --- scoring -------------------------------------------------------------------


@pytest.mark.parametrize("wind", list(WindInput))
def test_flights_measured_at_the_calculators_own_figure_score_zero(wind: WindInput) -> None:
    flights = [_as_measured(_flight(n, commanded_speed_mps=4.0 + n), wind, 1.0) for n in range(5)]
    scored = score_flights(flights, CALIBRATION, wind, SITE_M)
    summary = summarize(scored.scores)
    assert summary.n == 5
    assert summary.bias_pct == pytest.approx(0.0, abs=1e-9)
    assert summary.required_reserve_max_pct == pytest.approx(0.0, abs=1e-9)
    assert summary.underpredicted.rate == 0.0
    assert all(s.time_ratio == pytest.approx(1.0) for s in scored.scores)


def test_a_planted_under_prediction_is_caught_and_sized() -> None:
    flights = [_as_measured(_flight(n), WindInput.CALM, 1.0 / 0.9) for n in range(4)]
    summary = summarize(score_flights(flights, CALIBRATION, WindInput.CALM, SITE_M).scores)
    assert summary.bias_pct == pytest.approx(-10.0)
    assert summary.required_reserve_p95_pct == pytest.approx(10.0)
    assert summary.underpredicted.rate == 1.0
    assert summary.reserve_exceeded.rate == 0.0


def test_an_under_prediction_beyond_the_reserve_is_counted() -> None:
    factor: float = 1.0 / (1.0 - (DEFAULT_RESERVE_PERCENT + 5.0) / 100.0)
    flights = [
        _as_measured(_flight(1), WindInput.CALM, factor),
        _as_measured(_flight(2), WindInput.CALM, 1.0),
    ]
    summary = summarize(score_flights(flights, CALIBRATION, WindInput.CALM, SITE_M).scores)
    assert summary.reserve_exceeded.rate == pytest.approx(0.5)
    assert summary.required_reserve_max_pct == pytest.approx(DEFAULT_RESERVE_PERCENT + 5.0)


def test_calm_is_the_planners_lowest_energy_figure() -> None:
    for wind_mps in (0.5, 2.0, 5.0):
        flight = _flight(surface_wind_mps=wind_mps)
        calm = predict(flight, CALIBRATION, 0.0, SITE_M).energy_required_wh
        windy = predict(flight, CALIBRATION, wind_mps, SITE_M).energy_required_wh
        assert windy >= calm


def test_a_headwind_at_cruise_speed_is_refused_not_scored() -> None:
    flights = [_flight(1, surface_wind_mps=8.0), _flight(2)]
    scored = score_flights(flights, CALIBRATION, WindInput.SURFACE, SITE_M)
    assert scored.refused == (1,)
    assert [s.flight for s in scored.scores] == [2]


def test_a_flight_with_no_surface_reading_is_unscorable_on_that_input_only() -> None:
    flights = [_flight(1, surface_wind_mps=None)]
    assert score_flights(flights, CALIBRATION, WindInput.SURFACE, SITE_M).unscorable == (1,)
    assert len(score_flights(flights, CALIBRATION, WindInput.CALM, SITE_M).scores) == 1


def test_time_and_power_ratios_multiply_to_the_energy_ratio() -> None:
    score = FlightScore(
        flight=1,
        payload_kg=0.25,
        commanded_speed_mps=8.0,
        commanded_altitude_m=50.0,
        measured_wh=22.0,
        predicted_wh=20.0,
        measured_s=160.0,
        predicted_s=140.0,
    )
    assert score.time_ratio * score.power_ratio == pytest.approx(22.0 / 20.0)
    assert score.error_pct == pytest.approx(-100.0 * 2.0 / 22.0)


def test_summarizing_nothing_is_an_error_not_a_clean_sheet() -> None:
    with pytest.raises(EvalDataError):
        summarize([])


# --- statistics ----------------------------------------------------------------


def test_nearest_rank_quantile() -> None:
    values = [float(v) for v in range(1, 21)]
    assert nearest_rank(values, 0.95) == 19.0
    assert nearest_rank(values, 1.0) == 20.0
    assert nearest_rank([3.0], 0.95) == 3.0
    with pytest.raises(EvalDataError):
        nearest_rank([], 0.95)


def test_fit_exponent_recovers_a_planted_exponent_across_groups() -> None:
    points = [
        (group, mass, scale * mass**1.3)
        for group, scale in (("4.0", 100.0), ("12.0", 140.0))
        for mass in (3.68, 3.93, 4.18)
    ]
    exponent = fit_exponent(points)
    assert exponent is not None
    assert exponent == pytest.approx(1.3)


def test_fit_exponent_needs_two_masses_in_a_group() -> None:
    assert fit_exponent([("4.0", 3.68, 450.0), ("6.0", 3.68, 460.0)]) is None


# --- the whole report ----------------------------------------------------------


def test_the_report_names_its_inputs_and_both_wind_inputs() -> None:
    flights = [
        *(_flight(n, route="H", payload_kg=0.0, commanded_altitude_m=3.0) for n in range(1, 4)),
        *(_flight(n, payload_kg=0.0, commanded_speed_mps=4.0 + n % 3) for n in range(4, 10)),
        *(_flight(n, payload_kg=0.25 * (1 + n % 2)) for n in range(10, 16)),
        _flight(16, route="A1", energy_wh=None),
    ]
    report = build_report(flights, derived_sha256="abc")
    assert report["derived_sha256"] == "abc"
    assert set(report["wind_inputs"]) == {"calm", "surface"}
    split = report["split"]
    assert isinstance(split, dict)
    assert split["held_out"] == 6
    assert split["excluded"] == [
        {"flight": 16, "reason": "ancillary ground test; the aircraft did not take off"}
    ]
    exponent = report["mass_exponent"]
    assert isinstance(exponent, dict)
    assert exponent["model"] == 1.5
    assert not math.isnan(float(str(exponent["cruise_pooled"])))


# --- maneuver ------------------------------------------------------------------


def test_the_planner_is_given_the_measured_legs() -> None:
    one = predict(_flight(legs=1), CALIBRATION, 0.0, SITE_M)
    three = predict(_flight(legs=3), CALIBRATION, 0.0, SITE_M)
    assert three.energy_breakdown.maneuver_wh > one.energy_breakdown.maneuver_wh
    # No measured legs is still a route with a start and an end: one leg.
    none = predict(_flight(legs=None), CALIBRATION, 0.0, SITE_M)
    assert none.energy_breakdown.maneuver_wh == one.energy_breakdown.maneuver_wh


def test_profile_time_includes_each_legs_overhead() -> None:
    flight = _flight(legs=2, commanded_altitude_m=0.0, hover_s=0.0)
    result = predict(flight, CALIBRATION, 0.0, SITE_M)
    # 460 m at 8 m/s, plus two 230 m legs that each reach 8 m/s: 4 s + 1 s.
    assert profile_seconds(flight, result) == pytest.approx(460.0 / 8.0 + 2 * 5.0)


def _timed(number: int, speed: float, legs: int, accel: float, settle: float) -> MeasuredFlight:
    """Return a flight whose horizontal time is exactly what the given term implies."""
    per_leg_s: float = speed / accel + settle
    return _flight(
        number,
        payload_kg=0.0,
        commanded_speed_mps=speed,
        legs=legs,
        horizontal_s=460.0 / speed + legs * per_leg_s,
    )


def test_maneuver_fit_recovers_a_planted_acceleration_and_settle() -> None:
    flights = [_timed(n, 4.0 + 2 * n, 3 + n % 2, accel=2.5, settle=0.8) for n in range(5)]
    fit = maneuver_fit(flights)
    assert fit["flights"] == 5
    assert fit["accel_mps2"] == pytest.approx(2.5)
    assert fit["settle_s"] == pytest.approx(0.8)


def test_maneuver_fit_says_nothing_it_cannot_support() -> None:
    too_few = [_timed(n, 4.0 + n, 3, accel=2.0, settle=1.0) for n in range(2)]
    assert maneuver_fit(too_few)["accel_mps2"] is None
    one_speed = [_timed(n, 8.0, 3, accel=2.0, settle=1.0) for n in range(4)]
    assert maneuver_fit(one_speed)["accel_mps2"] is None
    no_legs = [_flight(n, legs=0) for n in range(4)]
    assert maneuver_fit(no_legs)["flights"] == 0
