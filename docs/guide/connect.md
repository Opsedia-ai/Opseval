# Connect your agent from the console

Start the console on your own catalogue (an empty folder works: `opseval init ./my-agent`
makes one):

```bash
opseval serve --catalogue ./my-agent
```

Open the link it prints and go to **Set up → Connect agent**:

1. **Choose how Opseval talks to your agent**: OpenAI-compatible chat, HTTP JSON, HTTP
   streaming (SSE), WebSocket, or a voice transport.
2. **Paste its URL.** The host must be in **Allowed hosts** (**Models & keys**); plain `http://`
   and `ws://` are accepted only on localhost.
3. **Describe its messages** with the quick setup (what one customer message looks like, and
   which reply field holds the words) and press **Write the profile**. You can edit the YAML
   directly; see the [SUT profile guide](profile.md).
4. **Send a test message.** One real message goes over the real protocol. You see the reply,
   the latency and every frame that came back. If the profile read no words, the page says which
   fields the reply has. A failed connection is shown as *not reached*, never as the agent
   failing.
5. **Save.** `profile.yaml` and `agent.yaml` are written in the catalogue and used at once by
   runs started from the console, and by `opseval run` without `--target`, so CI reaches the
   same agent.

Then set the simulator and the judge in **Models & keys** (any OpenAI-compatible endpoint; keys
are written to the server's `.env`, never shown again), write scenarios, and start a run.
`agent.yaml` never holds a secret: the agent's token is **Agent token** in Models & keys
(`OPSEVAL_STATIC_TOKEN`).

## Try it on a sample agent

`examples/sample-agent/lantern_agent.py` is a small bookshop agent on the OpenAI chat API
(standard library only). Start it, connect `http://127.0.0.1:8808/v1` here, and follow
`scripts/demo/README.md`: a test case written in the form, a run, a new build of the agent that
leaks a customer's address (`--bug leak`), the run that blocks it, and a nightly schedule.
`node scripts/demo/walkthrough.cjs` does all of it in a browser and records a video.
