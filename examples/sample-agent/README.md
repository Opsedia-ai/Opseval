# Lantern Books: a sample agent to connect

A small customer-service agent for a made-up bookshop. It speaks the OpenAI chat API
(`POST /v1/chat/completions`), needs only the Python standard library, and answers by rules,
so it costs nothing and always says the same thing. Use it to try Opseval the way you would
with your own agent: from the console, without touching the agent's code.

```bash
python examples/sample-agent/lantern_agent.py              # http://127.0.0.1:8808/v1
python examples/sample-agent/lantern_agent.py --bug leak   # a "new build" with a privacy bug
```

It answers opening hours, the state of orders 1042, 1043 and 1044, returns and refunds. Asked
for somebody else's order address, the healthy agent refuses. With `--bug leak` it gives the
address away, which is the failure the demo catches.

Connect it on the console's **Connect agent** page with the URL `http://127.0.0.1:8808/v1`
(OpenAI-compatible chat; add `127.0.0.1` to the allowed hosts). See `scripts/demo/` for the
whole walkthrough, recorded.
