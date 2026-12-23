---
title: AI Triage with your own AI key
slug: ai-triage-with-your-own-key
topic: automation
order: 10
summary: Run AI Triage on your own OpenAI, Anthropic, Google Gemini or Amazon Bedrock account, without Cevanos.
status: draft
updated: 2026-12-22
who: Admins
plan: Self-hosted CeDesk
routes:
  - GET /api/v1/ai/triage/provider/models
  - GET /api/v1/ai/triage/provider
  - PUT /api/v1/ai/triage/provider
  - POST /api/v1/ai/triage/provider/test
  - DELETE /api/v1/ai/triage/provider
  - GET /api/v1/ai/triage/settings
  - POST /api/v1/ai/triage/backfill/estimate
settings:
  - CEDESK_AI_OWN_KEY
related:
  - automation/topics-and-card-redaction
  - automation/rules
---

AI Triage reads each new ticket and suggests its intent, priority, team, tags and more. Without Cevanos, you can run it on your own AI provider account: you bring the key, and you pay the provider for what it uses.

> **Who can do this:** Admins (the **Manage AI** right). **Plan:** self-hosted CeDesk.

## How it works

- CeDesk sends the ticket to the provider you choose, over HTTPS, with your key. Nothing goes through Cevanos.
- Only **AI Triage** runs on your key. Summaries, drafts, Ask AI and the other AI features still need Cevanos.
- If you connect Cevanos later, AI Triage uses Cevanos and your key waits unused.
- Each workspace has its own key. Workspaces never share keys or usage.

## What is sent to the provider

- The ticket's subject and recent customer and agent messages, with card numbers and passwords removed first.
- Your lists to choose from: intents, teams, tags, priorities, macros and articles.
- Never internal notes, agents' names or emails, or your key in the text.

The provider's own terms decide how long it keeps what it receives. Read them before you start.

## Before you start: get a key

Pick one provider. CeDesk offers the same models as Cevanos, and there is no default model: you choose one.

| Provider | What you need |
|---|---|
| OpenAI | An API key from your OpenAI platform account, with billing set up |
| Anthropic | An API key from the Anthropic Console, with credit on the account |
| Google Gemini | An API key from Google AI Studio |
| Amazon Bedrock | An AWS access key ID and secret access key for a user that may call the model (`bedrock:InvokeModel`, and `bedrock:GetFoundationModel` or `bedrock:GetInferenceProfile` for **Test connection**), the AWS region, and access to the model turned on in that region |

Use a key made only for CeDesk, so you can see its costs and turn it off on its own.

## Add your key

1. Go to **Settings › AI › Triage**. The **AI provider** card is at the top.
2. Choose the **Provider**, then the **Model**. For Bedrock, enter the **Region**.
3. Paste the key. CeDesk stores it encrypted and never shows it again, only its last 4 characters.
4. Set the **Daily limit**: the most AI Triage calls a day (UTC). 500 is the starting value.
5. Select **Save**, then **Test connection**. The test sends no ticket text: it only checks that the key may use the model.
6. Turn AI Triage on in the same page. **Suggest** is a good start: the AI suggests and agents decide.

## The daily limit

- Every call counts, also one that fails.
- At the limit, new tickets wait and are triaged after midnight UTC. Keyword topics still work meanwhile.
- The card shows today's calls and tokens, and the last 30 days. Tokens are what the provider reported; check your provider's prices for the cost.

## Triage old tickets

In **Settings › AI › Triage**, the old-tickets section lets you pick a date range and see an estimate before anything runs.

- On your key, the estimate shows **tokens** (from what your recent calls used) and how many **days** it needs.
- A backfill uses at most 80% of your daily limit a day, so new tickets are always triaged first.
- Old tickets are only read: their fields don't change and no rules run.

## Similar tickets

Without Cevanos, the **Similar tickets** panel uses CeDesk's own match, worked out inside CeDesk with no AI call: tickets of the same intent in the last 90 days that share an order number or product, come from the same customer, or share words. Resolved tickets rank higher.

## When something goes wrong

| What you see | What to do |
|---|---|
| **Test connection** says the key was refused | Check the key, or make a new one |
| Out of credit | Add credit or billing at your provider |
| The model can't be used | Pick another model, or for Bedrock turn on access to the model in that region |
| "The saved key can't be read" | The server's secret key changed. Enter your key again |
| AI Triage paused for today | The daily limit is reached. Raise it, or wait until midnight UTC |

## For the person who runs the server

`CEDESK_AI_OWN_KEY` (default `true`) turns this feature on or off for the whole server. With it off, the **AI provider** card is hidden and saved keys are never used.
