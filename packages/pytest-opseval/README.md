# pytest-opseval

Run [Opseval](../../README.md) scenarios as pytest tests: one test per scenario.

```bash
pip install pytest-opseval
pytest --opseval-profile opseval/profile.yaml --opseval-target wss://agent.example.com \
  opseval/suites/smoke.yaml
```

Options (or the matching ini keys `opseval_profile`, `opseval_target`, `opseval_transport`, `opseval_reports_dir`): `--opseval-profile`, `--opseval-target`, `--opseval-transport`, `--opseval-repeats`, `--opseval-allow-commit`, `--opseval-reports-dir`.

The mapping keeps Opseval's promise that a harness problem never looks like an agent failure:

| Opseval verdict | pytest outcome |
|---|---|
| passed | passed |
| failed | **FAILED** |
| inconclusive (not judged) | **ERROR**, never a pass |
| skipped_precondition, blocked | skipped (with the reason) |

The plugin does nothing unless `--opseval-profile` is set. Scenario files are collected from any path you give pytest; suite files only when you name them explicitly.

## The release gate and exit codes

After the tests, the plugin prints each run's release gate (an `opseval release gate` section:
what blocks, what was not measured, degraded evidence, flaky scenarios). The gate also decides
the session: when a run's gate blocks, or Opseval would not exit 0 (for example a run that
judged nothing because no simulator key was set on a fork PR), pytest exits non-zero even if
every item passed or was skipped.

pytest's exit codes are its own (`0` passed, `1` tests failed, `2` interrupted, ...), **not**
Opseval's `0` pass / `1` fail / `2` not judged / `3` harness error. When a pipeline must tell an
agent failure from a run that could not be judged, use `opseval run` or the GitHub Action.
