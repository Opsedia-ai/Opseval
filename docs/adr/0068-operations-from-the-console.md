# ADR-0068: Re-score, calibrate, retention, members and labels from the console

- Status: Accepted
- Date: 2026-12-16

## Context

The owner's direction is that everything a team does with Opseval can be done from the console,
not only from the CLI. After ADR-0067 (connecting the agent and the models), the operations a
team runs after a run were still CLI-only: `opseval rescore` (ADR-0013), `opseval calibrate`
(ADR-0018) and `opseval prune` (ADR-0037). Members and catalogue labels had API routes
(ADR-0050, ADR-0047) but no pages.

## Decision

`server/operations.py` reaches the **same functions** the commands call, so the console and the
CLI cannot disagree; it only shapes requests and answers.

- `POST /runs/{id}/rescore` (`runs:start`) runs `rescore.rescore_stored` with an optional gate
  preset and scenario source (`snapshot` by default, or `catalogue`). The result is saved beside
  the run, never over it; `GET /runs/{id}/rescores` lists them. A refused re-score is 422
  `RESCORE_REFUSED`; a harness failure is 503 `RESCORE_FAILED`, never a verdict.
- Calibration is **blind**: `GET /runs/{id}/calibration` lists the LLM-graded scorers
  (`judge.*`, `security.*`, rubric criteria as `judge.rubric:<name>`) and, for one, the attempts
  to label, without the judge's verdict, so it cannot anchor the reviewer. The page shows the
  conversation (which carries no score). `POST /runs/{id}/calibrate` (read access: it writes
  nothing) calls `calibrate.calibrate_result`, the function `calibrate_run` now uses too, after
  `check_labels` refuses duplicate labels (422 `INVALID_LABELS`). An agreement with no usable
  labels is "not measured", never 0%; the false-pass rate is shown on its own.
- Retention: `GET /retention` is the plan `opseval prune` prints (runs and call audio);
  `POST /retention/prune` (`manage`) deletes only runs the person ticked **and** a fresh plan
  still marks, so a run that became too new or is still going is kept and named as kept. The page
  asks for a confirmation before sending anything.
- Members (`/members`, `manage`) and Versions & labels (`/labels`; moving needs
  `catalogue:label`, protecting needs `manage`) are pages over the existing routes, shown only in
  accounts mode.

## Consequences

Every route is in `ROUTE_NEEDS`; writes are audited by the generic audit event in accounts mode.
Calibrations are still not stored (the Quality dashboard keeps saying judge agreement is not
measured). Tests: `tests/test_operations.py`, `operations.test.tsx`.
