# Bringing Zendesk rules into CeDesk

An Admin can bring rules over from an existing Zendesk import connection without changing
live CeDesk rules:

1. Preview with `POST /api/v1/imports/connections/{connection_id}/rules` (the default is
   `preview=true`). Review every converted, refused, and report-only item.
   A preview is a snapshot. If the Sandbox changes before you save, the saved names or outcomes
   can differ from the preview.
2. Repeat with `?preview=false`. Convertible triggers and automations are added to the Sandbox as disabled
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
have no CeDesk equivalent and are refused. An action holding a credential (a webhook with a
user:password, a token in its address, an auth header) is refused and never copied.

**Automations (import plan Phase 7).** An automation becomes a disabled `time_passed` draft
only when its one timer is "Hours since created" with `is` or `greater than`, in calendar
hours, and every other condition and action maps as above. The draft always needs review:
Zendesk checks automations once an hour, while CeDesk runs the draft once per ticket as soon
as the time has passed, and CeDesk counts only tickets created after the draft is switched
on. Every other automation (other timers, business hours, `less than`, `any` lists,
unmapped parts) stays in the report with a "not converted:" line for each reason. SLA
policies are described in the report only: enter SLA targets on the SLA page.

**From a file.** `POST /api/v1/imports/rule-files/zendesk` takes the JSON that Zendesk's API
returns (`{"triggers": [...]}` and/or `{"automations": [...]}`, up to 5 MB and 2,000 rules)
and converts it exactly like the connection route, preview first. The file is not kept. It
has no group names, so a "set group" action from a file is refused.

**Every item** in the report carries `compatibility` (`full`, `review` or `unsupported`) and
`original`: the source rule's own conditions and actions, credentials replaced by
`[removed]`. `source_total` equals the sum of `totals`: no rule is dropped.

## Limits and re-run behavior

- Re-run safety is by rule name. If an Admin renames an imported draft in the Sandbox, a
  re-run imports that Zendesk trigger again under its original name.
- Zendesk `closed` and `solved` both become CeDesk `resolved`; Zendesk `new` and `open` both
  become CeDesk `open`. The report notes the lossy `closed` and `new` mappings.
- Double-quoted phrases in word conditions stay together and are matched as written.
- A trigger with both `all` and `any` is accepted when `all` contains only the event tests;
  the `any` list then becomes the rule's only condition set. Other mixtures of `all` and
  `any` are refused.
