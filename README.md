<p align="center">
  <a href="https://cevanos.ai">
    <picture>
      <source media="(prefers-color-scheme: dark)" srcset=".github/assets/banner-dark.svg">
      <img src=".github/assets/banner-light.svg" alt="CeDesk: customer support you own, open source" width="100%">
    </picture>
  </a>
</p>

<h1 align="center">CeDesk</h1>

<p align="center">
  <b>The open-source help desk by <a href="https://cevanos.ai">Cevanos</a>.</b><br>
  Tickets, email, routing, SLAs, macros, rules, campaigns, a customer portal and one-click imports, on your own server.<br>
  An open-source alternative to Zendesk, Freshdesk, Help Scout, Gorgias, Zoho Desk and HubSpot Service Hub.
</p>

<p align="center">
  <b>What is Cevanos?</b> <a href="https://cevanos.ai">Cevanos</a> makes AI agents for customer service. Self-host CeDesk for free, or use <b>CeDesk Cloud</b> with Cevanos.
</p>

<p align="center">
  <a href="https://github.com/Cevanos/CeDesk/actions/workflows/ci.yml"><img src="https://github.com/Cevanos/CeDesk/actions/workflows/ci.yml/badge.svg?branch=main" alt="Backend CI"></a>
  <a href="https://github.com/Cevanos/CeDesk/actions/workflows/docker.yml"><img src="https://github.com/Cevanos/CeDesk/actions/workflows/docker.yml/badge.svg?branch=main" alt="Docker"></a>
  <br>
  <a href="LICENSE"><img src="https://img.shields.io/badge/license-MIT-6c55f6" alt="MIT License"></a>
  <img src="https://img.shields.io/badge/python-3.12-6c55f6?logo=python&logoColor=white" alt="Python 3.12">
  <img src="https://img.shields.io/badge/Next.js-16-6c55f6?logo=nextdotjs&logoColor=white" alt="Next.js 16">
  <img src="https://img.shields.io/badge/PostgreSQL-17-6c55f6?logo=postgresql&logoColor=white" alt="PostgreSQL 17">
  <a href="CONTRIBUTING.md"><img src="https://img.shields.io/badge/PRs-welcome-6c55f6" alt="PRs welcome"></a>
</p>

<p align="center">
  <a href="docs/SELF_HOSTING.md"><img src="https://img.shields.io/badge/Self--host%20CeDesk-6c55f6?style=for-the-badge&logo=docker&logoColor=white" alt="Self-host CeDesk"></a>
  &nbsp;
  <a href="https://cevanos.ai"><img src="https://img.shields.io/badge/Add%20AI%20with%20Cevanos-0b1b36?style=for-the-badge&logoColor=white" alt="Add AI with Cevanos"></a>
</p>

<p align="center">
  <a href="docs/SELF_HOSTING.md">Self-hosting</a> ·
  <a href="docs/SETTINGS.md">Settings</a> ·
  <a href="docs/user-guide/en">User guide</a> ·
  <a href="docs/api">API</a> ·
  <a href="docs/DEVELOPMENT.md">Developing</a> ·
  <a href="CONTRIBUTING.md">Contributing</a> ·
  <a href="https://cevanos.ai">Cevanos</a>
</p>

<!--
  TODO before Show HN: a 30-second demo GIF goes here, above the inbox screenshot
  (a ticket arrives, is routed, the agent uses a macro and replies, then Reports).
  Once a public demo exists, add a "Try the live demo" badge next to "Self-host CeDesk" above.

<p align="center">
  <img src=".github/assets/screenshots/demo.gif" alt="CeDesk in 30 seconds: a ticket arrives, is routed, answered with a macro, and shows up in Reports" width="100%">
</p>
-->

<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset=".github/assets/screenshots/inbox-dark.png">
    <img src=".github/assets/screenshots/inbox-light.png" alt="The CeDesk ticket inbox: open, pending and resolved counts, filters, and tickets with priority, SLA countdown, channel, team and assignee" width="100%">
  </picture>
</p>

---

## Why CeDesk

- **Yours.** Your server, your database, your customers' data. Self-hosted CeDesk has every feature in this repository and no plan limits.
- **Complete.** A real help desk out of the box: queues, routing, SLAs, automations, email campaigns, a customer portal and reports.
- **Easy to move to.** Bring your tickets over from Zendesk, Freshdesk, Intercom, Help Scout, Gorgias, Zoho Desk, HubSpot or a CSV file.
- **AI when you want it.** Works fully on its own. Add your own AI key to sort new tickets with [AI Triage](#ai-triage) (coming soon), or connect a [Cevanos](https://cevanos.ai) workspace to add an AI agent, live chat on your website and clean AI-to-human handover.

## Features

<table>
  <tr>
    <td width="50%" valign="top">
      <h3>📥 Shared inbox</h3>
      Status tabs, search, filters and sorting, live updates, private notes, saved replies, side conversations and a command palette (<kbd>Ctrl</kbd>/<kbd>⌘</kbd> <kbd>K</kbd>).
    </td>
    <td width="50%" valign="top">
      <h3>🧭 Routing and SLA</h3>
      Teams, skills, capacity and agent availability decide who gets each ticket. SLA policies with business hours and holidays track first reply and resolution times.
    </td>
  </tr>
  <tr>
    <td valign="top">
      <h3>⚡ Macros and rules</h3>
      One-click macros, automation rules, multi-step workflows you can test first, auto-close and custom ticket types and fields, so repeat work does itself.
    </td>
    <td valign="top">
      <h3>🌐 Customer portal</h3>
      A help center in several languages, a contact form, a ticket view customers can share with colleagues, and CSAT ratings, with no agent sign-in needed.
    </td>
  </tr>
  <tr>
    <td valign="top">
      <h3>📊 Reports</h3>
      Team reports, a live queue, backlog history, dashboards, saved and scheduled reports, help-article votes, and a reporting database for your BI tools.
    </td>
    <td valign="top">
      <h3>🔁 Imports</h3>
      Move from Zendesk, Freshdesk, Intercom, Help Scout, Gorgias, Zoho Desk, HubSpot or CSV, with resume and retries for large accounts.
    </td>
  </tr>
  <tr>
    <td valign="top">
      <h3>✉️ Email</h3>
      Support addresses with forwarding and DNS checks, Microsoft 365, or your own provider (SMTP, Amazon SES, Mailgun, IMAP), and a screen to retry failed emails.
    </td>
    <td valign="top">
      <h3>📣 Email campaigns</h3>
      Write, test, schedule and send campaigns to a customer segment, with unsubscribe links, a suppression list and open tracking.
    </td>
  </tr>
  <tr>
    <td valign="top">
      <h3>👥 Customers and companies</h3>
      Customer pages, companies, segments, custom contact fields, CSV import and merging duplicates.
    </td>
    <td valign="top">
      <h3>🧰 Ticket tools</h3>
      Tasks, time logging, approvals, incidents, linked, merged, split and child tickets, snooze, saved views, scheduled replies and an archive.
    </td>
  </tr>
  <tr>
    <td valign="top">
      <h3>🔐 Secure by design</h3>
      Four roles plus custom roles, single sign-on, two-factor sign-in, an audit log, virus scanning of uploads, and row-level security that keeps every workspace's data apart in the database.
    </td>
    <td valign="top">
      <h3>🛡️ Privacy and data</h3>
      Export or erase a customer's data, retention rules that delete old tickets, and a sandbox workspace to try changes safely.
    </td>
  </tr>
  <tr>
    <td valign="top">
      <h3>🔌 Open and connected</h3>
      A documented REST API, webhooks, API keys, Jira, Slack, Shopify and Stripe on the ticket, Calendly, and file storage on disk, S3, Google Cloud or Azure.
    </td>
    <td valign="top">
      <h3>🙋 Team</h3>
      Agent availability, planned leave with ticket cover, a free light-agent seat for read-and-note access, and push notifications for the mobile app.
    </td>
  </tr>
</table>

<table>
  <tr>
    <td width="50%"><img src=".github/assets/screenshots/agents.png" alt="Agents: who is available, on break or offline, with workload, channels and skills"></td>
    <td width="50%"><img src=".github/assets/screenshots/reports.png" alt="Reports: tickets created and resolved, SLA met, first reply and resolution time, CSAT"></td>
  </tr>
  <tr>
    <td align="center"><sub><b>Agents.</b> Availability, workload, channels and skills at a glance.</sub></td>
    <td align="center"><sub><b>Reports.</b> Volume, speed, SLA and customer satisfaction.</sub></td>
  </tr>
</table>

<table>
  <tr>
    <td width="50%"><img src=".github/assets/screenshots/help-center.jpg" alt="The customer portal's help center: a search box, topics and popular articles"></td>
    <td width="50%"><img src=".github/assets/screenshots/campaigns.jpg" alt="Campaigns: each campaign with its state, segment, and sent, opened and unsubscribed counts"></td>
  </tr>
  <tr>
    <td align="center"><sub><b>Customer portal.</b> A help center where customers find answers themselves.</sub></td>
    <td align="center"><sub><b>Campaigns.</b> Email a segment and see what lands.</sub></td>
  </tr>
</table>

## AI Triage

> **Coming soon.** AI Triage is on its way to this repository.

<table>
  <tr>
    <td width="36%" valign="top"><img src=".github/assets/screenshots/ai-triage-card.png" alt="The AI Triage card on a ticket: category, urgency, sentiment, type, team, tags and order number, with confidence scores and buttons to accept, reject or correct each result"></td>
    <td width="64%" valign="top">
      AI Triage reads each new ticket, so your team starts with a sorted queue.
      <ul>
        <li><b>Sorts it:</b> intent, urgency, type, team, tags and a short summary.</li>
        <li><b>Flags it:</b> upset customers, escalations, spam and missing information.</li>
        <li><b>Moves it on:</b> a next step, macros, help articles and similar tickets.</li>
        <li><b>You stay in control:</b> choose Off, Observe, Suggest or Automatic (the server must allow Automatic). The AI doesn't overwrite what a person has set.</li>
        <li><b>Your own AI key, or Cevanos:</b> use OpenAI, Anthropic, Google Gemini or Amazon Bedrock and pay the provider directly, or connect Cevanos.</li>
      </ul>
      Ticket text goes to the AI you choose, with card numbers and passwords removed first. Set it up in <b>Settings &gt; AI &gt; Triage</b>.
    </td>
  </tr>
</table>

## Better with Cevanos

CeDesk is a complete help desk on its own. Connect a [Cevanos](https://cevanos.ai) workspace and it gains:

| | |
|---|---|
| 🤖 **AI agent** | Cevanos answers customers first, around the clock. |
| 💬 **Live chat on your website** | The Cevanos chat widget. When the AI hands over, an agent accepts the ticket in CeDesk and replies live in the same chat. |
| 🤝 **AI-to-human handover** | When the AI escalates, the conversation lands in CeDesk as a ticket with the full chat, the reason and a summary. |
| ✍️ **AI writing help** | Summaries, reply drafts, tone fixes and translation for your agents. |
| 🧠 **AI that works with you** | A daily briefing, replies drafted ahead, rules written in plain words, AI import mapping, and AI autonomy you can test on last week's tickets before turning it on. |
| 🛒 **Orders and payments** | The customer's orders and payments from your stores, on the ticket. |

<p align="center">
  <img src=".github/assets/screenshots/ticket.png" alt="A ticket handed over by the Cevanos AI: the handover reason and summary, the customer's message, routing, a private note and the reply composer" width="100%">
  <br>
  <sub>A ticket handed over by the Cevanos AI, with the reason, a summary and the full conversation.</sub>
</p>

CeDesk ships no AI model of its own. [AI Triage](#ai-triage) (coming soon) can run on your own AI key; every other AI feature is a call to a connected Cevanos workspace. The link is one module over Cevanos's public API. With no key set, CeDesk never calls Cevanos, and those AI features show as "Available with Cevanos" instead of working. Setup: [Self-hosting > Cevanos](docs/SELF_HOSTING.md#cevanos-optional).

## Get started

### Self-host with Docker

All you need is a Linux server with Docker and a domain name (2 CPUs and 4 GB of memory to start, plus 1.5 GB for the virus scanner). One command runs Postgres, the API, a worker, the web app, ClamAV (which scans uploaded files) and Caddy (which gets your HTTPS certificate on its own).

```bash
git clone https://github.com/Cevanos/CeDesk.git && cd CeDesk/deploy
cp env.example .env        # fill in passwords, your domain and SMTP
docker compose up -d --build
```

The full guide, with email, backups, updates and single sign-on: **[docs/SELF_HOSTING.md](docs/SELF_HOSTING.md)**. Every setting: [docs/SETTINGS.md](docs/SETTINGS.md).

### Run it locally for development

```bash
uv sync && docker compose up -d db && cp .env.example .env
uv run cedesk migrate
uv run cedesk create-workspace --name "Acme" --slug acme \
    --admin-email you@example.com --admin-name "Your Name"   # asks for a password
uv run cedesk seed-demo               # optional: a demo workspace (acme-store) with agents and tickets
uv run cedesk serve --reload          # API on http://127.0.0.1:8100, docs at /docs
cd frontend && cp .env.example .env.local && npm install && npm run dev   # web app on :3000
```

Step by step, with tests and the rules every change keeps: [docs/DEVELOPMENT.md](docs/DEVELOPMENT.md) and [frontend/README.md](frontend/README.md).

## Built with

- **Backend:** Python 3.12, FastAPI, SQLAlchemy, Alembic, PostgreSQL 17 with row-level security.
- **Web app:** Next.js 16, React 19, TypeScript, Tailwind CSS 4, TanStack Query.
- **Deploy:** Docker Compose and Caddy on one server.

## Contributing

We'd love your help, whether that's a bug report, a fix, a translation or a new feature.

- Read the [contributing guide](CONTRIBUTING.md) and the [code of conduct](CODE_OF_CONDUCT.md).
- Found a bug or have an idea? [Open an issue](https://github.com/Cevanos/CeDesk/issues/new/choose).
- Found a security problem? Please follow [SECURITY.md](SECURITY.md) instead of opening a public issue.

<a href="https://github.com/Cevanos/CeDesk/graphs/contributors">
  <img src="https://contrib.rocks/image?repo=Cevanos/CeDesk" alt="Contributors">
</a>

## License

CeDesk is open source under the [MIT License](LICENSE), copyright © 2026 Cevanos.

Everything in this repository is MIT and runs without Cevanos. Cevanos AI and CeDesk Cloud (managed hosting) are separate paid services from Cevanos: they add to CeDesk, they don't unlock parts of it.

<p align="center">
  <br>
  <a href="https://cevanos.ai"><img src=".github/assets/logo.png" alt="Cevanos" width="40"></a><br>
  <sub>Made with 💜 by the <a href="https://cevanos.ai">Cevanos</a> team</sub>
</p>
