# Derived tables

Small tables computed from public datasets, committed so the reality-check track
(`eval/REALITY.md`) runs offline and in CI without downloading anything. Each
one is pinned by SHA-256 in `eval/datasets/manifest.json`; `eval/reality_check.py`
refuses a table that does not match its pin.

## `m100_flights.csv`

One row per flight of the CMU DJI Matrice 100 package-delivery record: 209
flights, of which 200 ran their motors.

**Source.** Rodrigues, Thiago A.; Patrikar, Jay; Choudhry, Arnav; Feldgoise,
Jacob; Arcot, Vaibhav; Gahlaut, Aradhana; et al. (2020). *Data Collected with
Package Delivery Quadcopter Drone.* Carnegie Mellon University. Dataset.
<https://doi.org/10.1184/R1/12683453.v1>. Described in Rodrigues et al., *In-flight
positional and energy use data set of a DJI Matrice 100 quadcopter for small
package delivery*, Scientific Data 8, 155 (2021),
<https://doi.org/10.1038/s41597-021-00930-x>.

**License.** The source is licensed
[CC BY 4.0](https://creativecommons.org/licenses/by/4.0/), read from the
publisher's own record on 2026-12-04. This table is an adaptation of it: the
per-sample telemetry is reduced to per-flight totals, and it is provided under
the same license. Changes made: energy integrated from voltage and current over
the motor-on window; flight phases classified after rotating the record's
body-frame velocity into the world frame; surface wind taken as the median
anemometer reading before arming. No sample-level data is reproduced.

**Reproduce.**

```bash
python3 -I eval/datasets/fetch.py cmu_m100_delivery
```

```bash
python3 -I eval/datasets/derive_m100.py
```

The second command prints the SHA-256 that belongs in the manifest.

**Columns.** `flight`, `route`, `payload_g`, `commanded_speed_mps`,
`commanded_altitude_m` (empty for the stepped R7 profile), `date` and
`local_time` come from the record's `parameters.csv` unchanged. Everything else
is measured over the motor-on window by `suas.eval.flight_energy`:
`ground_elevation_m` (median altitude with motors off), `motor_on_s`,
`energy_wh`, `distance_m` (horizontal), `legs` (stop-to-stop horizontal legs:
each starts at cruise speed, 3 m/s, and ends at hover speed, 1.5 m/s), seconds
per phase (`climb_s`,
`cruise_s`, `hover_s`, `descent_s`, `transition_s`, `ground_s`), time-weighted
`cruise_power_w` and `hover_power_w` with their interval counts (empty below 15),
`surface_wind_mps` (empty below 5 motors-off samples), `pre_arm_samples`,
`sample_count` and `max_gap_s`. Ground tests whose motors never ran have every
measured cell empty.
