# Phone calls (preview)

**Opseval never dials a real customer.** It calls only the numbers you list in
`OPSEVAL_TELEPHONY_ALLOWED_NUMBERS`: your agent's own test numbers. There is no wildcard, a
number that is not listed is refused before anything is dialled, and records keep only the last
four digits of every number (ADR-0056).

Use this when your voice agent is reached by phone: a Twilio number in front of an LLM, or a
contact-centre line. Opseval places a real call through Twilio, plays the simulated customer,
presses keys on the keypad when the scenario says so, and scores the call like any other voice
run (see [Voice agents](voice.md)).

## How a call flows

Twilio connects back to whoever placed the call, for the call's status and for its audio. So a
phone run has two parts:

1. **`opseval voice-gateway`**, a small public server that receives Twilio's webhooks and the
   Media Streams WebSocket. It checks every Twilio signature with your auth token (there is no
   switch to skip it) and accepts a stream only for a call it registered.
2. **`opseval run --transport phone`**, which talks to the gateway over a control channel on
   loopback only (`ws://127.0.0.1:<port>`, with its own bearer token), asks Twilio to place each
   call, and hears and speaks through the gateway.

## Set it up

```bash
# .env (or the environment)
OPSEVAL_TWILIO_AUTH_TOKEN=...                     # verifies Twilio's signatures, places calls
OPSEVAL_VOICE_GATEWAY_TOKEN=$(openssl rand -hex 32)
OPSEVAL_VOICE_GATEWAY_URL=ws://127.0.0.1:8767     # the control channel (loopback only)
OPSEVAL_TELEPHONY_ALLOWED_NUMBERS=+15005550006    # your agent's test number(s), comma separated
OPSEVAL_TELEPHONY_MAX_CALLS=20                    # a run that would place more is refused
OPSEVAL_ALLOWED_HOSTS=api.twilio.com,voice.example.com,...
```

The profile names the call (the auth token is never in it):

```yaml
audio: {codec: mulaw, rate: 8000}
telephony:
  to: "+15005550006"            # the agent
  from: "+15005550001"          # a number your Twilio account owns
  account_sid: ACxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxx   # your account SID: AC and 32 hex digits
  ring_timeout_seconds: 30      # ringing out is the agent's fault, like a customer left ringing
  max_call_seconds: 600         # Twilio hangs up after this, whatever happens
```

Start the gateway behind https (your own certificate, or a proxy or tunnel that terminates TLS),
then run:

```bash
opseval voice-gateway --public-url https://voice.example.com --trusted-proxy 10.0.0.0/8
opseval run suites/phone.yaml --transport phone
```

Preflight checks the gateway, the Twilio account and the allowed numbers before the first call,
and refuses the run (exit 3) if any fails. Nothing is dialled then.

## Who is at fault

| What happened | Verdict |
| --- | --- |
| The agent's number is busy, rings out, or declines | The agent's fault (`TIMEOUT`) |
| Twilio refuses the call, the gateway is down, the stream drops | Not judged: a harness problem (exit 3 when nothing was judged) |
| The agent hangs up | Recorded as the agent ending the call |

## Keypad presses (IVR menus)

A scenario can press keys at the start of a caller turn, before it speaks:

```yaml
voice:
  dtmf:
    - {caller_turn: 1, digits: "2", expect: [billing, invoices]}
```

`voice.dtmf_navigation` is added automatically. It passes when the agent answered each press by
voice and the answer contains one of the expected words. A press that was never sent, or an
answer nobody could hear, is **not measured**, never a failure. Keys need a line that can press
them: the phone transport can, `audio-http` cannot (refused at launch).

## Cost

Each call's price from Twilio is recorded as a `telephony` usage event, so it shows on the
Usage page next to the LLM and speech costs.
