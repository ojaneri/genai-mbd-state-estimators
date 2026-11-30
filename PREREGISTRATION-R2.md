# Preregistration — revision runs R2 (OJVT resubmission)

Written 2026-11-24, **before any R2 run**, and committed to the article repository (branch
`revision-r2`) so that the commit time precedes the first result file. Answers reviewer points R1.2-R1.5,
R2.2-R2.4 of OJVT-2026-10-0916. Code: `experiments/r2/run_r2.py` (hash recorded in each results.json).

## Changes to the protocol relative to the submitted version
1. **Scaling** bounds (0.1/99.9 % quantiles) from the training pool only; the test segments never enter.
2. **Audit thresholds** from the training part (first 80 %) of the sampled fraction only, percentile 99.9
   (idle band 1-99 %), with the physical floors of the submitted version.
3. **Seeds** 0-9 for every main cell; a seed fixes the trip/chunk subset, the generator initialisation and
   the regressors' `random_state`. Vehicle 2 and BESS temperature get seeds 10-19 in addition if time allows.
4. **All candidates on the same 80 % part**; the last 20 % of each sampled trip/chunk is the internal
   validation set of the gate. `real_full` (real only on 100 % of the fraction) is reported as the cost of
   holding validation data out.
5. Generator configuration unchanged (DDPM, 50k iterations, 128 channels, dequantization + requantization),
   frozen since the submitted version; no retuning.

## Hypotheses and decision rules
- **H1 (utility, R1.4).** Per target, family = {DDPM vs real, gate vs real, DDPM vs bootstrap} × 4 fractions;
  paired one-sample t-test on per-seed relative change, Holm within the family; Wilcoxon reported alongside.
  Smallest effect size of interest **SESOI = 5 % relative MAE**, and at least half the reference resolution
  where one exists (MAF 0.1 mL/min, BMS SOC 1 %, BESS temperature 1 °C). Each cell is classified
  "relevant" (Holm p < 0.05 and above SESOI), "significant, below SESOI", "equivalent" (TOST p < 0.05 against
  ±SESOI), or "inconclusive".
- **H2 (gate reliability, R1.3/R2.2).** Reliability curve by subsampling whole validation trips
  k ∈ {1, 2, 3, 5, 8, 12, 20, 50}, 50 draws each. **Minimum-validation rule:** N_min = the smallest k at which
  P(gate worse than real-only on test) ≤ 5 % in every domain where the gate is evaluated; below N_min the gate
  abstains (returns real-only). Selectors compared: 7-candidate gate, 2-candidate gate (real vs DDPM),
  one-standard-error rule, conservative trip-bootstrap gate (accept only if P(better) ≥ 0.9).
- **H3 (equivalence, R2.4).** Dense real-only curves (fractions 0.01, 0.015, 0.02, 0.025, 0.03, 0.04, 0.05,
  0.06, 0.08, 0.10, 0.15, 0.20, 0.30; seeds 0-9). Equivalent fraction by log-linear interpolation between
  measured neighbours of the monotone envelope; 95 % bootstrap CI over seeds; leave-one-point-out
  interpolation error reported. A factor is claimed only if its CI excludes 1.
- **H4 (audit, R1.2).** (a) Detection rate of injected violations in real held-out windows (time reversal,
  time shuffle, target drift 2 % and 10 % of range, target scale ×1.2, input spike 3× slew limit, input sign
  flip, target decoupled from inputs; benign controls: 5-point smoothing, 1-step noise). (b) Ablation:
  audit off, and percentile 0.99 / 0.9999, on vehicle 1, cell and BESS SOC at 1-2 %, seeds 0-4.
  (c) Dynamics check: distribution of the physics-model residual on accepted synthetic vs real windows
  (Wasserstein distance, share inside the real 95 % band).
- **H5 (shift, R2.3).** Cell leave-one-temperature-out (train on five temperatures, test on the sixth,
  for the coldest and the hottest); BESS cross-rack (train racks 1 and 5, test rack 9, test months 7-8).
  Fractions 0.02 and 0.05, seeds 0-4. Reported as is; no claim of generalization beyond what they show.

## What would change the paper's conclusions
Any H1 cell that changes class relative to the submitted version is reported in the response letter with
its old and new value.

## Amendment 1 — 2026-11-24 23:10, before any gate analysis was run
While runs were in progress, one vehicle-2 run (seed 1, 1 %) showed real-only training on the 80 % part
far worse than on 100 % of the drawn sessions (59.7 vs 39.8 cm³/min, 5 validation windows). The fallback
of an abstaining gate should therefore be real-only training on **all** drawn sessions (`real_full`), and
N_min is defined against that fallback: the smallest number of validation sessions k such that, for k and
every larger k measured, P(gate choice worse than `real_full` on test) ≤ 5 % in every domain. Reliability
against real-only on the 80 % part is still reported. When this was written, the only gate output seen was the mean test change of the gate's choice in a pipeline test on six vehicle-1 runs (analysis dry run, 22:07); no reliability curve or N_min had been computed.
*Implementation note, 2026-11-28:* a draw with no validation window (vehicle 2, seed 11, 1 %) crashed the runner; such a draw is now an abstention (refit = `real_full`), as this amendment specifies. No result had been read from the extra-seed runs.

## Amendment 2 — 2026-11-24 23:35, select then refit
A dry run of the analysis on the completed jobs veh1_main_s0 and veh2_main_s0 (seeds 0-1; outputs seen:
the mean change of each candidate and the gate's reliability against `real_full`) showed that holding 20 % of
the drawn sessions out of training costs more than the DDPM gains at several fractions, because every
candidate was trained on the 80 % part only. The protocol is changed to the standard select-then-refit:
the gate selects on the 80/20 split, and the selected configuration is **refitted on all drawn sessions**
(physics coefficients and regressors; the generator, trained on the 80 % part, is not retrained). All
candidates are refitted, so any selector can be evaluated. The main comparisons (H1) use the refitted
estimators, with real-only training on all drawn sessions as the reference; the dense learning curves (H3)
use the same reference. The jobs veh1_main_s0, veh2_main_s0 and cell_main_s0 (interrupted) were run before
this change and are rerun; their outputs are archived in out_r2_pre_amendment2/ and not used.

## Amendment 3 — 2026-11-28 13:05, extra seeds for ablations, vehicle 1 and shifts
Decided after reading the five-seed ablation and shift results and the ten-seed vehicle-1 results. Paired against the default audit (same seed = same drawn sessions),
the vehicle-1 ablation effects lie within ±0.7 % and are not extended; the cell intervals span about -18 % to +15 % and the BESS SOC no-audit and p99 intervals reach ±7-9 %.
Added, all reported whatever the outcome: seeds 5-9 for the four cell ablations and the BESS SOC no-audit and p99 ablations; seeds 10-19 for vehicle 1 (so both vehicles have twenty);
seeds 5-9 for the three shift experiments. No further seeds will be added. The paired ablation effect (DDPM test error relative to the default audit, bootstrap over seeds)
is added as an exploratory measure; the preregistered comparison remains each setting against real-only training.

## Amendment 4 — 2026-11-29 10:30, fuel-level case on public data (per-tank volume against the pump)
The OEM fuel-level logs of Section IV are not available for a DDPM + gate run. As a public substitute, vehicle 1 (Opel, Kaggle) records
the litres refuelled at the pump for every tank, and its test set (tanks 18-22) consists of complete tanks. Decided before any such run: for
seeds 0-9 and fractions 1, 2, 5, 10 %, every candidate's predicted fuel flow is integrated over each test tank (`--tank-totals`), and the
per-tank volume error against the pump is reported for the ECU estimate (FUEL_USAGE_ML_MIN), real-only training on all drawn sessions, the
DDPM, and the gate (refitted). Primary measure: mean absolute per-tank volume error, % of the pump volume. The integration covers only rows
with valid inputs (gaps > 5 s clipped), so the reference target integrated on the same rows is reported as the coverage floor. Exploratory;
no new hypothesis test is added to the preregistered families.

## Amendment 5 — 2026-11-30 07:10, sensitivity to the regressor's early stopping
Found in a pre-submission review of the code, not in any result: scikit-learn's HistGradientBoostingRegressor enables early stopping
by default (`early_stopping='auto'`) only when a fit has more than 10 000 rows. Every candidate that fills the training set with
synthetic or recombined windows crosses that threshold, while real-only training at small fractions does not, so part of the gain
of the fill candidates could be regularization. Decided before any such run: vehicle 1, seeds 0-4, fractions 1 and 2 %, rerun with
early stopping disabled for every regressor (`--es off`); the same runs also fit real-only training with early stopping forced on
(`real_es`, `real_full_es`). Reported: the DDPM's change against real-only training under `--es off`, paired with the main runs of
the same seeds, and the change of `real_full_es` against `real_full`. Exploratory sensitivity analysis; no new hypothesis test is
added to the preregistered families. If time allows, the same for the BESS SOC.
