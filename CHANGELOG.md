# Changelog

Notable changes are listed here. The format follows [Keep a Changelog](https://keepachangelog.com/), and commits follow [Conventional Commits](https://www.conventionalcommits.org).

## [Unreleased]

### Changed (companies replace organizations)

- Deploy with the matching backend (`feat/company-only-customers`): the `organization` field is gone from contacts, tickets, merge preview and CSV import.
- New ticket, step "The customer": search existing customers (from 2 characters), pick one, or add a new customer with an optional company. A typed email that already belongs to a customer offers "Use this customer". The request sends `contact.company_id`.
- Company picker can create a company on the spot (`allowCreate`) in New ticket, New contact and the customer's company dialog, not in the ticket list filter. New contact takes an optional company instead of organization text.
- Contacts table column is now Company; the CSV import maps a `Company` column.
- Agents can create companies and add or remove members; renaming and deleting stay Admin.

### Removed

- Settings › Companies (create companies from organization text) and the `POST /companies/from-organizations` call.
- The Organization row on the ticket sidebar and the organization text on the customer page.

### Added (differentiators)

- Ticket screen: a "Still needed" side panel from `GET /tickets/{id}/context`, the customer's other open tickets, a queue column on wide screens, keyboard shortcuts (`j k r n a e / ?`) and drafts kept per ticket in the browser.
- One customer, one issue: a Possible duplicates card (Link, Merge, Not a duplicate), Undo merge on both tickets, an Issue tab with one timeline and Change owner, and a "Look back for duplicates" setting.
- AI agents: an "AI agent" API key access level with team selection, an AI proposals card (approve, edit and send, reject) and "Asked by AI agent" approvals.
- Incidents: a menu entry with a Suggested badge, list, incident page (update customers with a preview, resolve), a "Part of INC-12" banner on tickets, the bell notification and Settings › Incidents.
- Settings › Server (shown only when the API allows it) with the 12 health checks.
- Webhook events: `incident.created`, `incident.updated`, `incident.resolved`, `proposal.decided`, `approval.decided`.

### Fixed

- The proxy now allows `resolution-receipts`, `replays`, `proposals`, `incidents`, `incident-settings` and `ops`, so those screens no longer get a 404 before reaching the API.

### Added (landing page)

- Public landing page at `/` for signed-out visitors (signed-in agents still go to `/tickets`). It is the only indexable page; `robots.txt` allows `/` and nothing else. SEO: keyword-targeted title, description and headings, canonical URL, Open Graph and Twitter cards with a generated share image, JSON-LD (Organization, WebSite, SoftwareApplication, FAQPage) and `/sitemap.xml`. Set `SITE_URL` in production.

### Security

- Proxy: the 25 MB upload limit is now enforced on the bytes actually read, so chunked uploads with no `Content-Length` can no longer be buffered without bound (413 once exceeded).
- Proxy: the same-origin check also refuses `Sec-Fetch-Site: same-site` (a sibling subdomain) on mutating calls that have no `Origin`.
- Proxy: the SSO start redirect is passed on only when it is an absolute `https:` URL.
- Rate limiter: a flood of unique keys now evicts the oldest windows instead of wiping every counter.
- Links built from API data (Jira, imported-ticket source, governance report) go through `safeHttpUrl`, so only `http(s)` URLs reach an anchor.
- CI: the gitleaks download is verified against a pinned SHA-256 before it runs.
- Dependencies: dev-only `minimatch` advisories (via `typescript-eslint`) fixed; `npm audit` reports 0 vulnerabilities.
- Added `/.well-known/security.txt` (RFC 9116).

### Changed (TypeScript)

- The whole repository is TypeScript: the e2e mock backend is now `e2e/mock-backend.ts` (run with `tsx`), and `allowJs` is off.
- `tsconfig`: target ES2022 and `noImplicitOverride`, `noImplicitReturns`, `noUnusedLocals`, `noUnusedParameters`, `allowUnreachableCode: false`.
- Fixed two stale tests (proxy `X-Forwarded-For`, sign-up 429 banner) that were failing on `main`.

### Added (agent inbox tools)

- Snooze: header button with quick times and a date picker, a "Snoozed until" banner with Unsnooze, a clock chip on list rows, and a Snoozed tab (`snoozed=true`) plus a "Hide snoozed" toggle.
- Saved views: a Views strip above the ticket list (shared first), Save view, and a menu to rename, update filters, share and delete. Sharing is shown only with the `share_views` right.
- Bulk changes: row checkboxes and a select-all box, and an action bar to assign, set team, status or priority, add or remove tags, and snooze or unsnooze up to 100 tickets. Failed tickets are listed with the server message. Needs the `bulk_edit` right.
- Followers: Follow / Following button, a Followers section in the side panel with add and remove.
- Email transcript: "…" menu on the ticket and a dialog to send it to the customer or another address. Needs the `send_transcript` right.
- Settings > Auto-close: switch, days and an optional message.
- The bell shows `snooze_ended` and `following` notifications. A 429 now reads "Too many requests, try again in N seconds".
- Proxy: `views` and `auto-close` are allowed areas.

### Added (self-service sign-up)

- Create a workspace from the sign-in page (`/signup`): workspace name and address (suggested from the name), your name, email and password, then a 6 digit emailed code with resend countdown. Ends on `/login?workspace=<address>` with the address filled in. Everything is hidden when the server has sign-up off (or answers an error).
- Sign-in reads `?workspace=` and prefers it over the remembered workspace.
- Cloudflare Turnstile CAPTCHA when the server gives a site key. The CSP is widened for it on `/signup` only (ADR 0003).
- Proxy: `auth/signup-config`, `auth/signup`, `auth/signup/verify` and `auth/signup/resend` are public; the last three are rate limited. `signup` is a reserved workspace address.

### Fixed

- Settings > Roles: creating or editing a role no longer fails with "Extra inputs are not permitted". The form now offers the five rights the API has (reply, assign to anyone, reports, settings, approve), and the list counts them correctly.
- Settings > Teams: the member picker lists only active members, and a member deactivated after the team was saved is no longer sent back (which the API refused).
- Ticket reply box: shows who the reply will copy ("Cc: ...") before you send, from the server's `reply_cc`. It is read-only and hidden on private notes.
- Settings > Roles, Apps, API keys, Webhooks, Security, Privacy, Audit log and Plan & retention (and Demo data) no longer show "Not found": their API areas were missing from the proxy allow-list.
- Customer portal: a new ticket now sends `message`, `type_id` and the type's own `fields` (the subject is made by the server), and shows the fields the chosen type asks for (for example order ID and amount for a refund). The contact form does the same and no longer sends a subject.
- Customer portal: a resolved ticket keeps its reply box (a reply reopens it) and always offers the 1 to 5 rating.
- Help center: the "Was this helpful?" vote sends a visitor id kept in the browser, which the server requires.
- Settings > Topics: "Reset to built-in lists" sends `topics: null` and keeps the card-redaction switch.
- Ticket list and ticket page show the topic, the language by name and a "Waiting to accept" chip for unaccepted handovers.
- Agents: a light agent shows no availability (and is left out of status filters); channels show their open-ticket counts.
- Customer page: the name can be edited.
- Settings > SLA shows each target's "reads as" sentence.
- Reports: "Open breaching" tile, the share of happy ratings, the API's first-response and SLA-met values, and agent role and status.
- Settings > Cevanos lists the webhook events to subscribe to and explains that the webhook is added in Cevanos.

### Added

- README screenshots (from the e2e mock backend) and more unit tests: rules, ticket types, members, agents, Cevanos and notification hooks.
- MIT `LICENSE` and `license` field in `package.json`.
- Code of Conduct (Contributor Covenant 2.1), GitHub issue forms (bug, feature) and a security contact link.
- `robots.txt` (disallow all, matching the app-wide `noindex`).
- Unit tests for `queryKeys` and the teams, macros and saved-replies hooks.
- README: architecture overview, troubleshooting, roadmap, license and acknowledgements sections; `ALLOW_INSECURE_HTTP` documented.
- Phase 1 backend update: SLA pill on tickets and rows, "Time left" sort, Settings > SLA (targets editable by Admin); files on replies and notes with virus-scan states; saved replies (type `/` in the reply box); rules and macros (Settings screens, Macros menu on a ticket); support email addresses, send test, email delivery status under replies; failed emails / failed events with "Send again"; Settings > Cevanos and the Accept button on handover tickets; message kinds `customer`/`agent`/`ai`/`note`/`system`; `Idempotency-Key` on create, reply, upload, accept and macro actions; 503 `Unavailable` message; reset link now read from `#token=` and cleared from the address bar.
- Test suite: Vitest + Testing Library + MSW (proxy, client, permissions, hooks, components) and Playwright e2e with axe WCAG scans in light and dark.
- CI (format, lint, typecheck, tests with coverage, build, e2e, audit), Dependabot, Husky + lint-staged, Conventional Commit enforcement.
- Route-level `error.tsx`, `global-error.tsx`, `not-found.tsx`, `loading.tsx`; central error/telemetry seam (`src/lib/monitoring.ts`); Web Vitals hook.
- Optimistic updates with rollback for ticket edits; central `queryKeys`; Zod response checks at the API boundary.
- Command palette (Ctrl/⌘ K), offline banner, unsaved-changes guards, virtualised ticket list.
- Per-request CSP nonce, sign-in rate limiting, Zod-validated environment, `/api/health`.
- Dockerfile (standalone output), bundle analyser script, OpenAPI type generation script.
- next-intl scaffolding with `messages/en.json`; development-only component gallery at `/dev/ui`.
- ADRs, CONTRIBUTING, and a longer README.

### Changed

- Internal reference notes (`refDoc/`) are no longer tracked; the ADR and a code comment no longer point at them.
- Removed the `deploy.yml` workflow (auto-deploy to a private server). Deployment is documented in the README (Docker).
- Minor/patch dependency updates in `package-lock.json` (`@hookform/resolvers`, `react-hook-form`, `next-intl`, `lucide-react`, `msw`, `jsdom`, `prettier`, `@testing-library/user-event`).
- Dockerfile uses `node:22-alpine` to match `.nvmrc` and CI; removed a stale `.next-sec` path from `tsconfig.json`.
- Strict TypeScript (`noUncheckedIndexedAccess`), stricter ESLint (jsx-a11y recommended, import order, no `console`, type imports).
- Split the ticket list view and workspace hooks into focused modules; agent drawer is lazy-loaded.
- Overlays trap and restore focus, close on Escape, and support arrow-key menu navigation.
- Design tokens adjusted for WCAG AA contrast (muted text and the primary button).

### Fixed

- e2e: the new-ticket spec used old field labels and an ambiguous "Create ticket" button, so two tests failed against the current form.
- A signed-in user landing on `/login?next=…` is sent to `next` instead of always `/tickets`.
- Message-type tablist contained a non-tab control, which broke the ARIA tab pattern.
- Removed leftover debug logging and all lint suppressions that hid real issues.
