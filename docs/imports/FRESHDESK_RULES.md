# Bringing Freshdesk automation rules into CeDesk

Import plan Phase 7. Same route and safety as Zendesk rules (`ZENDESK_RULES.md`):

1. Preview with `POST /api/v1/imports/connections/{connection_id}/rules` on a Freshdesk
   connection (default `preview=true`). Nothing is saved.
2. Repeat with `?preview=false`. Rules that convert are added to the **Sandbox** as
   **disabled** drafts. Live rules are never touched; nothing is switched on.
3. Review each draft (read its notes), enable the ones to test, then **Deploy** the Sandbox.

CeDesk only reads Freshdesk (`GET /api/v2/automations/1|3|4/rules` and `/api/v2/groups`).
Reading automation rules needs an Admin key. When Freshdesk refuses one type to this key,
the other types are still read and `sla_note` says which type was skipped.

## Conversion guide

| Freshdesk | CeDesk | Refused when |
|---|---|---|
| Ticket creation rule (type 1) | `created` rule | — |
| Hourly rule (type 3) with one "hours since created" (`is` / `greater than`) | `time_passed` rule counting from creation (always needs review) | Any other timer (pending, resolved, due ...), no timer, two timers |
| Ticket update rule (type 4): "Reply is sent" by the requester | `customer_replied` rule (needs review) | Any other event or performer |
| Subject / description contains | `text_contains_any` (subject and customer messages together) | Other operators |
| Status in Open / Pending / Resolved / Closed | `status_in` (Closed becomes resolved) | Custom statuses |
| Source in Email / Portal / Phone / Chat | `channel_in` | Other sources |
| Contact custom field is / is not / contains | `contact_field` on a CeDesk contact field with that key | No such CeDesk field |
| One condition set, match all | Every condition must match | Two or more condition sets |
| One condition set, match any | One CeDesk condition with every value, when all test the same thing | Mixed tests |
| Set priority / status | `set_priority` / `set_status` | Unknown values |
| Add tags | One `add_tag` per tag | Invalid tag |
| Assign to group | `set_team`, matched by the group's name | No CeDesk team of that name |
| Set ticket type | `set_type`, matched by name | No CeDesk type of that name |
| Send email to requester | `send_email` (subject not kept) | Unknown placeholders, template logic |
| Trigger webhook | — | Always: rebuild it with a CeDesk webhook. With a credential: "contains a credential", never copied |
| Anything else (agent, priority condition, notes, ...) | — | Always, with the name in the reason |

A rule is converted only when every part maps; otherwise it is refused with every reason.
Each item shows the Freshdesk rule's own conditions and actions (`original`), with any
credential replaced by `[removed]`.

## Limits

- Field and operator names follow Freshdesk's API documentation. They were tested with
  documentation-shaped fixtures only, not a live account (**Cannot verify live**). A name
  CeDesk does not know is refused, never guessed.
- Freshdesk runs ticket creation rules "first matching rule" by default; CeDesk runs every
  enabled rule that matches, in order. Check the order of the drafts before enabling them.
- Hourly rules: Freshdesk checks once an hour; CeDesk runs the draft once per ticket as soon
  as the time has passed, and only for tickets created after the draft is switched on.
- Re-runs are safe by rule name (an existing Sandbox rule of that name is "already exists").
- Intercom workflows are not supported (deferred, D-16): rebuild them by hand.
