# Replay scope for resolved tickets

Apply this change to **Settings → Service → Rules** and **Settings → Security & data → Sandbox → Replay on past tickets**. New runs skip tickets currently marked Resolved by default. Replay still previews outcomes without changing tickets or sending anything.

## UI behavior

- Use the same **Include resolved tickets** toggle in both places. Default it to off when starting a new replay.
- Send the toggle value when starting the run. To change the scope of a completed result, start a new replay.
- Label the result using the response's `include_resolved` value. Use **Unresolved tickets only** for `false` and **Includes resolved tickets** for `true`. Use the response value when reopening an older result too.
- Render the returned counts, examples, and Sandbox team totals directly. The backend filters tickets before applying the limit and calculating results.
- The AI draft's automatic preview uses the default scope. To replay that draft with resolved tickets included, start a new draft replay with the generated rule and the toggle value.

## API contract

| Entry point | Endpoint | Request body |
| --- | --- | --- |
| Saved Service rule | `POST /api/v1/rules/{rule_id}/replay` | `{ "ticket_limit": 100, "include_resolved": true }` |
| Unsaved Service rule | `POST /api/v1/rules/replay` | Same fields plus the existing `rule` object |
| Sandbox comparison | `POST /api/v1/sandbox/replay` | `{ "ticket_limit": 100, "include_resolved": true }` |

`include_resolved` is optional and defaults to `false` on these endpoints. Start responses and `GET /api/v1/replays/{id}` return it as a boolean. Runs created before this change report `true`, which reflects their original scope. Workflow Replay keeps its existing scope and needs no UI change. The generated contract is in [OpenAPI](../api/openapi.json).

## Acceptance checks

1. Use a workspace with matching unresolved and resolved tickets. Start a Replay with the toggle off on each screen. Verify the scope label, counts, and result rows exclude the resolved fixture.
2. Turn the toggle on and start another run. Verify the resolved fixture can appear in the results and contributes to the counts when it falls within the ticket limit. Check Sandbox team totals against the same scope.
3. Reopen both results. Verify their labels reflect the saved run scope and that Replay did not change ticket fields.
