# The console demo: integrate your own agent

`walkthrough.cjs` records what a new user does in the console, with nothing run from the
command line in between:

1. **Connect** the Lantern Books sample agent (`examples/sample-agent/`): its URL, the profile
   Opseval writes, one real test message, save.
2. **Write a test case** in the guided form: a customer asks for a neighbour's order address;
   the check `content.not_contains` forbids the street name; criticality `critical`.
3. **Group** it with the opening-hours case into a suite on the Suites page.
4. **Run** the suite: both pass, safe to release.
5. A new build of the agent (`--bug leak`) gives the address away. **Run again**: the privacy
   case fails and the release is blocked; the conversation shows what the agent said.
6. **Schedule** the suite nightly on the Schedules page, with regression and gap alerts.

No LLM key is needed: the cases are scripted and the checks deterministic.

```bash
uv sync --all-extras
(cd packages/console && npm ci && npm run build)   # once, so serve has a console
node scripts/demo/walkthrough.cjs demo-output
```

It starts the sample agent, `opseval init` into a temporary folder and `opseval serve` on
ports 8808 and 8811, so keep those free. The output folder gets numbered screenshots and
`opseval-ui-demo.webm` (captions are drawn on the page, so the video explains itself). It needs
Node and Playwright's Chromium (`npm i -D playwright` if your machine has neither). Set
`DEMO_VERBOSE=1` to see the server's log.
