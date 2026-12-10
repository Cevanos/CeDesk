# Bringing Zendesk rules into CeDesk

An Admin can bring rules over from an existing Zendesk import connection without changing
live CeDesk rules:

1. Preview with `POST /api/v1/imports/connections/{connection_id}/rules` (the default is
   `preview=true`). Review every converted, refused, and report-only item.
   A preview is a snapshot. If the Sandbox changes before you save, the saved names or outcomes
   can differ from the preview.
2. Repeat with `?preview=false`. Convertible triggers are added to the Sandbox as disabled
   drafts; live rules are untouched.
3. Review the drafts and enable only the ones you want to test. **Replay** can compare enabled
   `created` drafts with the live rules on past tickets; other events cannot be replayed.
4. Edit or remove drafts as needed, then **Deploy** the Sandbox. A draft left disabled becomes
   a disabled live rule.

## Conversion guide

| Zendesk | CeDesk | When it is refused |
|---|---|---|
| Trigger on ticket creation | `created` rule | The trigger fires on an unsupported update |
| Public requester comment | `customer_replied` rule | The change is not specifically a public requester comment |
| Subject/comment includes words | `text_contains_any` | Negated or exact-text operators |
| Channel, status, requester custom field | Matching CeDesk condition | Unknown channel, `hold`, or missing contact field |
| Set status or priority | Matching CeDesk action | `hold` status |
| Add tags | One `add_tag` action per tag | Replace/remove tags or an invalid tag |
| Set group or ticket type | Team or type matched by name | No matching CeDesk team or type |
| Email the requester | `send_email` | Another recipient, Liquid logic, or an unknown placeholder |

A trigger is converted only when every condition and action maps safely; CeDesk never creates
a partial rule. Priority, tags, group, assignee, organisation, and similar ticket conditions
have no CeDesk equivalent and are refused. Zendesk automations and SLA policies are described
in the report only: rebuild automations with Workflow wait steps and enter SLA targets on the
SLA page.

## Limits and re-run behavior

- Re-run safety is by rule name. If an Admin renames an imported draft in the Sandbox, a
  re-run imports that Zendesk trigger again under its original name.
- Zendesk `closed` and `solved` both become CeDesk `resolved`; Zendesk `new` and `open` both
  become CeDesk `open`. The report notes the lossy `closed` and `new` mappings.
- Double-quoted phrases in word conditions stay together and are matched as written.
- A trigger with both `all` and `any` is accepted when `all` contains only the event tests;
  the `any` list then becomes the rule's only condition set. Other mixtures of `all` and
  `any` are refused.
