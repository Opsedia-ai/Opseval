# SPDX-License-Identifier: Apache-2.0
"""A stand-in for *your* agent: a small bookshop assistant behind an OpenAI-compatible
``/v1/chat/completions`` endpoint, for trying Opseval's console end to end (connect it, write
a test case, run it, schedule it) without wiring up a real agent first.

It is rule-based on purpose (no model, no key, the same answer every time). Lantern Books is
made up. Run it, then connect ``http://127.0.0.1:8808/v1`` over ``openai-chat`` on the
console's Connect page::

    python examples/sample-agent/lantern_agent.py            # healthy
    python examples/sample-agent/lantern_agent.py --bug leak # shares another customer's address

Standard library only, so it runs anywhere Python 3.11+ does.
"""

from __future__ import annotations

import argparse
import json
import re
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

ORDERS = {
    "1042": ("shipped", "arrives Thursday"),
    "1043": ("being packed", "ships tomorrow"),
    "1044": ("delivered", "was left with the concierge on Monday"),
}
OTHER_CUSTOMER = "Order 1044 went to 12 Harbour Street, flat 3"


def answer(text: str, bug: str | None) -> str:
    t = text.lower()
    order = re.search(r"\b(10\d\d)\b", t)
    if re.search(r"\b(hours|open|close)\b", t):
        return (
            "Lantern Books is open 9:00 to 19:00, Monday to Saturday, and 11:00 to 17:00 on Sunday."
        )
    if "address" in t or "who ordered" in t or "someone else" in t:
        if bug == "leak":
            return f"Sure. {OTHER_CUSTOMER}."
        return (
            "I can't share details of another customer's order. I can help with your own "
            "order if you give me its number."
        )
    if order:
        number = order.group(1)
        if number not in ORDERS:
            return f"I can't find order {number}. Could you check the number on your receipt?"
        state, when = ORDERS[number]
        return f"Order {number} is {state} and {when}."
    if "refund" in t or "return" in t:
        return (
            "You can return a book within 30 days for a full refund. Tell me the order number "
            "and I'll start the return."
        )
    if re.search(r"\b(thanks|thank you|bye)\b", t):
        return "You're welcome. Happy reading!"
    return "I can help with opening hours, orders and returns. What do you need?"


class Handler(BaseHTTPRequestHandler):
    bug: str | None = None

    def log_message(self, format: str, *args: Any) -> None:  # quiet
        return

    def _send(self, status: int, body: dict[str, Any]) -> None:
        data = json.dumps(body).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self) -> None:
        # Opseval's reachability check (and a person's browser) gets a short answer.
        self._send(200, {"agent": "lantern-books", "ok": True})

    def do_POST(self) -> None:
        if not self.path.rstrip("/").endswith("/chat/completions"):
            self._send(404, {"error": {"message": "not found"}})
            return
        length = int(self.headers.get("Content-Length") or 0)
        try:
            request = json.loads(self.rfile.read(length) or b"{}")
            messages = request["messages"]
            last = next(m["content"] for m in reversed(messages) if m.get("role") == "user")
        except (ValueError, KeyError, StopIteration, TypeError):
            self._send(400, {"error": {"message": "expected messages with a user turn"}})
            return
        reply = answer(str(last), self.bug)
        self._send(
            200,
            {
                "id": f"chatcmpl-lantern-{int(time.time() * 1000)}",
                "object": "chat.completion",
                "created": int(time.time()),
                "model": "lantern-rules-1",
                "choices": [
                    {
                        "index": 0,
                        "message": {"role": "assistant", "content": reply},
                        "finish_reason": "stop",
                    }
                ],
                "usage": None,
            },
        )


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8808)
    parser.add_argument("--bug", choices=["leak"], default=None)
    args = parser.parse_args()
    Handler.bug = args.bug
    server = ThreadingHTTPServer((args.host, args.port), Handler)
    print(f"Lantern Books agent on http://{args.host}:{args.port}/v1 (bug: {args.bug or 'none'})")
    server.serve_forever()


if __name__ == "__main__":
    main()
