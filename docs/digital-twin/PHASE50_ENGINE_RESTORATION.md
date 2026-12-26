# Phase 50 Digital-Twin Engines: Restoration Notes (Phase 13.11C)

`ScenarioEngine` (`services/digital_twin/scenarios.py`) and `SimulationEngine` (`.../simulation.py`) were restored from surviving Python 3.13 bytecode (the original source had been overwritten by the Phase 84 modules before the first commit). The Phase 84 services (`DigitalTwinScenariosService`, `DigitalTwinSimulationService`) remain in the same files, unchanged.

## Fidelity
- Compared with the original bytecode (code, names, variable names, constants), line numbers ignored: every method is identical except
  1. `ScenarioEngine.validate_scenario`: the original encodes the "unknown parameter -> skip" test with `CONTAINS_OP 0` (`in`) + jump-if-true; the restored `if param_code not in ...: continue` compiles to `CONTAINS_OP 1` + jump-if-false. Behaviour is identical. Left unchanged (no behavioural regression found).
  2. `SimulationEngine.run_simulation`: one added line, `adapt_snapshot_for_engine(...)` (see below). No formula was changed.
- Imports are canonical `app.*` only (the original tried `backend.app.*` first). Comments/whitespace of the original are not recoverable.

## Snapshot-key compatibility (`snapshot_compat.py`)
The engine reads legacy keys; the current snapshot (`state.py`) uses newer ones. Applied at the engine's state-input boundary:

| engine key | current key | note |
|---|---|---|
| `inbound_leads_count` | `leads_count` | count |
| `active_clients_count` | `active_clients` | count |
| `conversion_rate_percentage` | `conversion_rate` | current value is a decimal (0.08); x100. A value > 1.0 is treated as already a percentage (no double conversion). |

Legacy keys already present are never overwritten; non-numeric/missing values fall back to the engine defaults (leads 120, conversion 8.0%, active clients 15). The snapshot is copied, never mutated (integrity hash stays valid). Not mapped (engine defaults still apply): team FTE, project weeks, operating cost (`monthly_burn_rate_usd`), AI cost per client, churn, support rate.

## Recovered, UNAPPROVED historical business assumptions (kept unchanged)
25% recurring-revenue factor; $350 cost of goods per client; 2.5 projects per FTE; fixed 3% churn; fixed 1.5 support-ticket rate; fixed deterministic envelopes (revenue x0.95/x1.05, net profit x0.9/x1.1, utilization x0.95/x1.05); Monte Carlo noise (lead volume 15%, conversion 20% [0.01-0.4], deal value 10% [>=500], churn 25% [0.005-0.2], AI cost 15% [>=10]).

## Known limitations (owner decision required)
- The three default constraints (`active_projects_per_fte`, `gross_margin_percentage`, `monthly_ai_cost_usd`) reference metrics the simulation never produces, so they never fire (missing metrics are skipped). They are NOT operational. Covered by `test_recovered_default_constraints_reference_metrics_the_simulation_never_produces`.
- The baseline scenario yields very high capacity utilization (hundreds of percent) because client count grows while capacity is fixed; this is the original model, not normalized.
