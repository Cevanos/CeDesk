# Request: AI agent proposals (screens for the front end)

For the front-end developer. The API is done and tested (differentiator #8). Fields:
`docs/api/openapi.json`; the entry "2026-11-25: The AI agent interface" in
`docs/api/CHANGELOG.md`. Regenerate `src/lib/api/schema.d.ts`. Routes are under `/api/v1`.
Show `error.message` as it is.

## 1. API keys (Settings › API keys, Admin)

- The access picker gains **AI agent** (`ai_agent`). With it, a multi-select of teams
  (`team_ids`; none: every team). `team_ids` with any other access answers 422.
- `KeyOut.team_ids` lists them in the key table.
- Link "How to connect an agent" to the developer article `ai-agent-contract-v1`.

## 2. AI proposals on the ticket page

- `GET /tickets/{id}/proposals` → newest first, at most 100. Show a card **AI proposals**
  when any is `proposed`; older ones collapsed.
- Each row: `key_name` (the agent), `kind`, the text (`body.text`) or the change
  (`body.priority`, `body.tags`, `body.fields`, `body.type_id`), `created_at`.
- Buttons by kind: reply: **Approve**, **Edit and send** (an editor with the text, then
  `POST /proposals/{id}/approve` `{"text": "..."}`), **Reject**; note and field change:
  **Approve**, **Reject**. Reject has an optional reason (`{"reason"}`, 300 characters).
- Hide the buttons the person's rights don't allow (reply / private note / change fields);
  the API answers 403 anyway.
- 409 when someone decided first: refresh the card.
- Decided rows show the state (approved, edited and sent, rejected, expired) and who decided.

## 3. Approvals

- An approval request from an agent has no requester or approver (like a Cevanos hold):
  show "Asked by AI agent". It appears in `GET /approvals/waiting` for anyone who approves.

## 4. Webhooks settings

- The event picker gains `proposal.decided` and `approval.decided`.
