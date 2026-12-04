# Reality check: the calculator against measured flights

Every other score in `eval/` is measured against the calculator. The mission
pack's expected values are computed by it (`backend/scripts/generate_eval_fixtures.py`
says so: "The calculator is the oracle"), so the pack can tell whether a model
agrees with the calculator and nothing about whether the calculator agrees with
the world. This track is the second question. It compares the calculator's
energy figure with battery energy measured on real flights.

Every figure below is from `eval/reality/2026-12-04/m100.json`, calculator
1.9.1, and `eval/baselines/reality.json` holds the same report. It is a
measurement of one aircraft on one kind of route. It is not a flight
authorization and not a statement about any airframe in the catalog.

## The data

The CMU DJI Matrice 100 package-delivery record (Rodrigues et al., Scientific
Data 8, 155, 2021; dataset DOI 10.1184/R1/12683453.v1, CC BY 4.0, license read
from the publisher's record on 2026-12-04) has 209 flights. Battery voltage and
current were logged at about 5 Hz alongside position, orientation and an
anemometer. Payloads of 0, 250, 500 and once 750 g flew a triangular route of
about 460 m at commanded ground speeds of 4 to 12 m/s and altitudes of 25 to
100 m. Takeoff mass without payload is 3.68 kg (the paper's Methods).

`eval/datasets/fetch.py` downloads it and checks every byte against
`eval/datasets/manifest.json`. `eval/datasets/derive_m100.py` reduces it to one
row per flight in `eval/datasets/derived/m100_flights.csv`, which is committed
and pinned by SHA-256, so CI runs this track without the download. The
measurement rules are in `backend/suas/eval/flight_energy.py`:

- **Energy** is integrated over the motor-on window, from arming to disarming.
  That is what the battery pays, including spin-up and post-landing idle.
- **Velocity is rotated into the world frame before phases are decided.** The
  record stores body-frame velocity. Rotated by the logged orientation, it
  matches position-derived velocity at r = 1.00 (east, north) and 0.99 (up) on
  flights 18 and 150, the two checked when the rule was written.
  Unrotated, its vertical channel carries forward speed through pitch.
- **Phases** reuse `suas.calculations.from_log`'s hover and cruise thresholds. A
  motor-on sample below half the flight's median power is on the ground, so idle
  after landing is not counted as hover.

## How the comparison is built

`backend/suas/eval/reality.py` does the scoring:

- **Calibrated unladen, scored laden.** Reference hover power is taken from the
  four hover tests (flights 221 to 224). Reference cruise power is taken from
  the 66 unladen route flights. Both are corrected back to ISA sea level, which
  is what the calculator assumes a reference figure means: 475.10 W hover and
  451.46 W cruise. The 128 scored flights all carry a payload, so every scored
  figure goes through the mass correction and none of them was used to fit it.
- **The planner is given the route that was flown.** Distance and hover time are
  the measured ones, so the error measured is the energy model's, not an
  operator's guess at the route. Climb and descent use the planner's defaults
  (3.0 m/s, efficiency 0.6), because that is what the product does when it is
  not told the aircraft's real rates.
- **The real path.** Each prediction is `assess_mission` on an airframe built in
  memory, not a copy of its physics.
- **Two wind inputs.** `calm` tells the planner there is no wind. Calm is the
  planner's lowest energy figure for a route, so it is the hardest case for
  under-prediction. `surface` gives it the median anemometer reading before
  arming, with the rotors still, which the calculator treats as a headwind.
- **The headline is reserve.** `required_reserve_pct` is the reserve a flight
  would have needed so that a plan sitting exactly at the calculator's GO limit
  did not use more energy than the usable battery. The calculator holds back
  20%.

Eleven flights are excluded, each with its reason recorded in the report: nine
ground tests, and the two R7 flights whose stepped altitude profile the planner
cannot express.

## What it found

**The calculator under-predicts this aircraft's energy, and the gap is time, not
power.** On the held-out flights with calm wind input, it under-predicted 127 of
128. The mean error is −13.1% and the 95th percentile absolute error is 25.2%. To
cover the 95th percentile a plan would need a 25.2% reserve, and 29.1% for the
worst flight. 21 of 128 flights needed more than the 20% held back (Wilson 95%:
0.110 to 0.238). The 66 unladen calibration flights, scored in-sample, show the
same −13.3% bias, so the error does not come from the mass correction.

Split the error into time and power and it becomes clear. The median held-out
flight took **1.23×** the time the calculator's profile implies and drew
**0.93×** its predicted mean power. The calculator over-predicts power and
under-predicts time by more. `distance / speed` assumes the aircraft is at
cruise speed for the whole leg. It is not: these routes stop and turn at each
waypoint, which adds acceleration, braking and turning time the model has no
term for.

**It gets worse with speed, and on low, short flights.** Bias by commanded speed,
calm input, held out:

| Speed | 4 m/s | 6 m/s | 8 m/s | 10 m/s | 12 m/s |
|---|---|---|---|---|---|
| Bias | −5.4% | −9.7% | −13.0% | −16.5% | −21.1% |
| Over the 20% reserve | 0/27 | 0/25 | 0/24 | 8/27 | 13/25 |

By altitude it is −16.5% at 25 m and −9.3% at 100 m. The planner's 3 m/s
default is faster than the M100's 2.5 m/s climb and 1.5 m/s descent, so the
model is short on vertical time too. If that were the main cause, the 100 m
flights would be worst. They are best. A fixed per-flight maneuvering overhead fits the pattern:
it is the largest share of the shortest predicted flights, which are the fast
ones and the low ones.

**With a surface wind input the bias reverses but the tail does not.** Held-out
bias is +13.2%, but the mean absolute error is 28.1%. Treating the full reading
as a headwind over-predicts heavily at low speed: +91.9% at 4 m/s, where a 2 m/s
reading halves the modeled ground speed. At 12 m/s, 9 of 23 flights still needed
more than the 20% reserve. Across all held-out flights that is 9 of 125 (Wilson
95%: 0.038 to 0.131). The worst flight needed 23.5%. The headwind penalty is
conservative at low speed and does not cover the maneuvering overhead at high
speed. Flights 59, 60 and 68 have no reading before arming and are not scored
on this input.

**The mass correction is conservative.** Within each speed, ln(power) against
ln(mass) over 3.68 to 4.43 kg fits an exponent of 1.39 for cruise and 1.38 for
waypoint hover, against the model's 1.5. By speed, cruise runs from 1.51 at 4
and 6 m/s down to 1.15 at 12 m/s. Momentum theory's 1.5 is the induced-power
limit, and part of a real rotor's power does not scale with thrust that way.
Over this narrow mass range the calculator over-charges for payload, which is
the safe direction.

## What these numbers are not

- **Not about a catalog airframe.** The Matrice 100 is not in `aircraft.json`.
  Nothing here changes a reference field, and the paper itself warns against
  extrapolating its data to other drones.
- **Not about long legs.** Every route is about 460 m with three stops. On a
  long straight leg the maneuvering overhead is a smaller share, and the bias
  should shrink. This record cannot show that.
- **Not about cold.** The record has no temperature column, and the flying was
  April to October in Pittsburgh. Every flight is given ISA at its launch
  elevation, and the battery's cold derate is not tested at all.
- **Not about battery capacity.** Energy is compared with energy. The 99.9 Wh
  pack figure (4500 mAh at 6S nominal) only feeds safety flags this track does
  not read.
- **Not a fix.** Changing the profile model would bump `CALCULATOR_VERSION` and
  regenerate the mission pack. That is a decision for its own PR, informed by
  this one, not made inside it.

## Running it

```bash
python3 eval/reality_check.py
```

```bash
python3 eval/reality_check.py --write
```

The first prints the summary. The second also rewrites the dated report and
the baseline: commit them with a message that says why the numbers moved.
Report-only: no finding fails it. A table that is missing, differs from its pin,
or has a row that does not parse does fail it, so an empty run cannot pass as a
clean one. Every CI run executes it once, on Python 3.12, and puts the summary
in the job summary.

## Adding a dataset

A dataset enters `eval/datasets/manifest.json` only when:

- its license is open and read from the publisher's own record, with the date
  and where it was read;
- every fetched file is pinned by size, MD5 and SHA-256, and fetched over https
  only;
- it measures battery energy or power on a multirotor whose takeoff mass is
  stated;
- anything committed from it is a reduced table, pinned by SHA-256, with
  attribution and the changes made beside it.

Considered and not yet added: PX4 Flight Review public logs (CC BY 4.0, already
behind the Astro Max hover figure; airframe and payload are rarely labeled, so
they need per-log screening); the University of Cyprus multi-sensor drone
dataset (access and license not verified); the UIUC propeller database (license
not verified, and the calculator has no propeller model); a 2026 Scientific Data
fixed-wing benchmark (the calculator models multirotors only).
