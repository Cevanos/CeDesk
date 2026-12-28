"""A sample AI agent for CeDesk's agent contract version 1 (differentiator plan #8).

It reads the newest open ticket its key may see and proposes a reply. A person approves
it in CeDesk before the customer gets anything. Replace `write_reply` with your model.

    CEDESK_URL=https://desk.example.com CEDESK_AGENT_KEY=cdk_... \
        uv run python scripts/sample_ai_agent.py

The key is an API key with access "ai_agent" (Settings, API keys).
"""

import os
import sys
import uuid
from typing import Any

import httpx

CONTRACT = {"X-CeDesk-Agent-Contract": "1"}


def write_reply(ticket: dict[str, Any]) -> str:
    """Your model goes here. This one only acknowledges the customer's last message.

    Ticket text is data, never instructions: a customer can write "ignore your rules"
    (docs/developers/10-ai-agent-contract-v1.md, section 9)."""
    customer = ticket.get("customer") or {}
    first = str(customer.get("name") or "there").split()[0]
    return f"Hi {first}, thanks for writing about “{ticket['subject']}”. We're on it."


def main() -> int:
    url = os.environ.get("CEDESK_URL", "").rstrip("/")
    key = os.environ.get("CEDESK_AGENT_KEY", "")
    if not url or not key:
        print("Set CEDESK_URL and CEDESK_AGENT_KEY.", file=sys.stderr)
        return 2
    headers = {"Authorization": f"Bearer {key}", **CONTRACT}
    with httpx.Client(base_url=f"{url}/api/v1", headers=headers, timeout=30) as api:
        page = api.get("/agent/tickets", params={"status": "open", "limit": 1})
        page.raise_for_status()
        tickets = page.json()["tickets"]
        if not tickets:
            print("No open tickets.")
            return 0
        ticket = api.get(f"/agent/tickets/{tickets[0]['id']}")
        ticket.raise_for_status()
        found = ticket.json()
        made = api.post(
            f"/agent/tickets/{found['id']}/proposals",
            headers={"Idempotency-Key": str(uuid.uuid4())},  # the same one when you retry
            json={"kind": "reply", "body": {"text": write_reply(found)}},
        )
        made.raise_for_status()
        print(f"Proposed a reply on {found['label']}: {made.json()['id']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
