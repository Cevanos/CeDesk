"""`uv run cedesk <command>`: serve the API, run migrations, run the background worker,
create a workspace or a demo workspace, prune sessions, or write the OpenAPI file."""

import argparse
import asyncio
import getpass
import os
import sys
import time
from pathlib import Path
from uuid import UUID

ROOT = Path(__file__).resolve().parents[2]


def _migrate() -> int:
    from alembic import command
    from alembic.config import Config

    from cedesk.settings import get_settings

    settings = get_settings()
    url = settings.migration_database_url
    if settings.env.value != "dev" and "_dev@" in url:
        print("CEDESK_MIGRATION_DATABASE_URL uses the dev password.", file=sys.stderr)
        return 1
    print(f"Migrating {url.rsplit('@', 1)[-1]}", file=sys.stderr)
    cfg = Config(str(ROOT / "alembic.ini"))
    cfg.set_main_option("sqlalchemy.url", url)
    command.upgrade(cfg, "head")
    return 0


def _create_workspace(args: argparse.Namespace) -> int:
    from cedesk.db import make_engine, make_sessionmaker
    from cedesk.helpdesk.service.auth import create_workspace
    from cedesk.helpdesk.service.errors import ServiceError
    from cedesk.settings import get_settings

    # Asked at a prompt, never taken from the command line, so it stays out of shell history.
    password = getpass.getpass("First Admin's password: ")
    if password != getpass.getpass("Again: "):
        print("The passwords differ.", file=sys.stderr)
        return 1

    async def run() -> None:
        engine = make_engine(get_settings().database_url)
        try:
            workspace_id = await create_workspace(
                make_sessionmaker(engine),
                name=args.name,
                slug=args.slug,
                admin_email=args.admin_email,
                admin_name=args.admin_name,
                admin_password=password,
                seed=not args.no_seed,
            )
        finally:
            await engine.dispose()
        print(f"Created workspace {args.slug} ({workspace_id}). Sign in as {args.admin_email}.")

    try:
        asyncio.run(run())
    except ServiceError as exc:
        print(exc.message, file=sys.stderr)
        return 1
    return 0


SWEEP_EVERY_SECONDS = 600  # expired idempotency keys
SLA_ALERT_EVERY_SECONDS = 60  # SLA breach alerts (md W14)
# New tickets join active incidents, then spikes become suggested incidents (plan #6).
INCIDENTS_EVERY_SECONDS = 120
SLA_RISK_EVERY_SECONDS = 300  # SLA breach risk (AI Triage C20; no AI call)
AI_PROBE_EVERY_SECONDS = 60  # a paused Cevanos is checked once a minute
AI_JOBS_EVERY_SECONDS = 10  # background AI work: each pass looks at every workspace
RETENTION_EVERY_SECONDS = 24 * 3600  # deleting old resolved tickets (md O2): at start, then daily


def _seed_workflow(slug: str) -> int:
    """Safe to run again: defaults already there, and an Admin's own changes, are kept."""
    from cedesk.db import make_engine, make_sessionmaker
    from cedesk.helpdesk.service.errors import ServiceError
    from cedesk.helpdesk.service.seeds import add_workflow_defaults
    from cedesk.settings import get_settings

    async def run() -> int:
        engine = make_engine(get_settings().database_url)
        try:
            return await add_workflow_defaults(make_sessionmaker(engine), slug)
        finally:
            await engine.dispose()

    try:
        added = asyncio.run(run())
    except ServiceError as exc:
        print(exc.message, file=sys.stderr)
        return 1
    print(f"Added {added} default(s) to {slug}; anything already there was kept.")
    return 0


ADMIN_URL_ENV = "CEDESK_ADMIN_DATABASE_URL"


def _admin_url() -> str | None:
    """The database superuser's URL, for reporting logins only (making a login needs it).
    Read from the environment at the moment, never kept in the app's settings."""
    url = os.environ.get(ADMIN_URL_ENV, "").strip()
    if not url:
        return None
    if url.startswith("postgresql://") or url.startswith("postgres://"):
        url = "postgresql+asyncpg://" + url.split("://", 1)[1]
    return url


def _reporting_user(args: argparse.Namespace) -> int:
    """Logins for BI tools that read the `reporting` views (differentiator plan #7)."""
    from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

    from cedesk.db import make_engine
    from cedesk.helpdesk.service import reporting_users
    from cedesk.helpdesk.service.errors import ServiceError

    url = _admin_url()
    if url is None:
        print(
            f"Set {ADMIN_URL_ENV} to the database superuser's URL (the postgres user), "
            "for this command only.",
            file=sys.stderr,
        )
        return 1
    if args.action != "list" and not args.name:
        print("Give the login's name, e.g. report_bi.", file=sys.stderr)
        return 1
    password = ""
    if args.action == "create":
        if not args.all and not args.workspace:
            print("Give --workspace <address>, or --all for every workspace.", file=sys.stderr)
            return 1
        password = getpass.getpass("Password for the login (16+ characters): ")
        if password != getpass.getpass("Again: "):
            print("The passwords differ.", file=sys.stderr)
            return 1

    async def run() -> object:
        engine = make_engine(url)
        admin = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)
        try:
            if args.action == "create":
                slug = None if args.all else args.workspace
                return await reporting_users.create(admin, args.name, password, slug)
            if args.action == "drop":
                await reporting_users.drop(admin, args.name)
                return None
            return await reporting_users.list_logins(admin)
        finally:
            await engine.dispose()

    try:
        found = asyncio.run(run())
    except ServiceError as exc:
        print(exc.message, file=sys.stderr)
        return 1
    if args.action == "create":
        scope = "every workspace" if args.all else f"workspace {args.workspace}"
        print(f"Created {args.name}: reads the reporting views of {scope}, read-only.")
    elif args.action == "drop":
        print(f"Dropped {args.name}.")
    else:
        rows = list(found)  # type: ignore[call-overload]
        if not rows:
            print("No reporting logins.")
        for row in rows:
            print(f"{row['role_name']:<32} {row['slug'] or '(every workspace)':<24} "
                  f"{row['created_at']:%Y-%m-%d}")  # fmt: skip
    return 0


def _clear_ip_allowlist(slug: str) -> int:
    """When the IP allowlist locks every Admin out; the Admins are emailed."""
    from cedesk.db import make_engine, make_sessionmaker
    from cedesk.helpdesk.service.errors import ServiceError
    from cedesk.helpdesk.service.security import clear_ip_allowlist
    from cedesk.settings import get_settings

    async def run() -> bool:
        engine = make_engine(get_settings().database_url)
        try:
            return await clear_ip_allowlist(make_sessionmaker(engine), slug)
        finally:
            await engine.dispose()

    try:
        cleared = asyncio.run(run())
    except ServiceError as exc:
        print(exc.message, file=sys.stderr)
        return 1
    print(
        f"IP allowlist of {slug} cleared; every address can sign in again."
        if cleared
        else f"{slug} has no IP allowlist; nothing changed."
    )
    return 0


def _set_plan(slug: str, plan: str) -> int:
    """Our cloud's operators give a workspace its plan (md O4); `none` takes it off."""
    from cedesk.db import make_engine, make_sessionmaker
    from cedesk.helpdesk.domain.limits import parse_plans
    from cedesk.helpdesk.service import limits
    from cedesk.helpdesk.service.errors import ServiceError
    from cedesk.settings import Edition, get_settings

    settings = get_settings()
    limits.configure(cloud=settings.edition is Edition.cloud, plans=parse_plans(settings.plans))

    async def run() -> None:
        engine = make_engine(settings.database_url)
        try:
            await limits.set_plan(make_sessionmaker(engine), slug, None if plan == "none" else plan)
        finally:
            await engine.dispose()

    try:
        asyncio.run(run())
    except ServiceError as exc:
        print(exc.message, file=sys.stderr)
        return 1
    note = "" if settings.edition is Edition.cloud else " (self-hosted: limits stay off)"
    print(f"{slug}: plan {plan}{note}.")
    return 0


def _sla_refresh() -> int:
    from cedesk.db import make_engine, make_sessionmaker
    from cedesk.helpdesk.service.sla import refresh_everywhere
    from cedesk.settings import get_settings

    async def run() -> int:
        engine = make_engine(get_settings().database_url)
        try:
            return await refresh_everywhere(make_sessionmaker(engine))
        finally:
            await engine.dispose()

    print(f"SLA worked out again for the open tickets of {asyncio.run(run())} workspace(s).")
    return 0


def _articles_markdown() -> int:
    from cedesk.db import make_engine, make_sessionmaker
    from cedesk.helpdesk.service.articles import markdown_everywhere
    from cedesk.settings import get_settings

    async def run() -> int:
        engine = make_engine(get_settings().database_url)
        try:
            return await markdown_everywhere(make_sessionmaker(engine))
        finally:
            await engine.dispose()

    print(f"Imported articles written as Markdown: {asyncio.run(run())}.")
    return 0


def _seed_demo(args: argparse.Namespace) -> int:
    from cedesk.db import make_engine, make_sessionmaker
    from cedesk.demo import seed_demo
    from cedesk.helpdesk.service.errors import ServiceError
    from cedesk.settings import get_settings

    # One password for every demo account, asked at a prompt (never in the code or argv).
    password = getpass.getpass("Password for all demo accounts (10+ characters): ")
    if password != getpass.getpass("Again: "):
        print("The passwords differ.", file=sys.stderr)
        return 1

    async def run() -> list[tuple[str, str, str]]:
        engine = make_engine(get_settings().database_url)
        try:
            return await seed_demo(
                make_sessionmaker(engine), slug=args.slug, name=args.name, password=password
            )
        finally:
            await engine.dispose()

    try:
        accounts = asyncio.run(run())
    except ServiceError as exc:
        print(exc.message, file=sys.stderr)
        return 1
    print(f"Created workspace {args.slug} with 6 tickets. Sign in with workspace '{args.slug}':")
    for name, email, role in accounts:
        print(f"  {role:<12} {name:<14} {email}")
    return 0


def _prune_sessions() -> int:
    from cedesk.db import make_engine, make_sessionmaker
    from cedesk.helpdesk.service.auth import prune_ended_sessions
    from cedesk.settings import get_settings

    async def run() -> int:
        engine = make_engine(get_settings().database_url)
        try:
            return await prune_ended_sessions(make_sessionmaker(engine))
        finally:
            await engine.dispose()

    print(f"Deleted {asyncio.run(run())} ended sign-in sessions.")
    return 0


def _worker(once: bool) -> int:
    """Every few seconds: reads new emails from the IMAP mailbox (when one is set), reads
    connected Cevanos chats for new customer messages, sends queued emails, delivers
    outbox events (Cevanos take-overs and replies), alerts SLA breaches and overdue tasks,
    sends email campaigns within each workspace's limits (after the ticket emails),
    wakes snoozed tickets (once a minute), resumes waiting workflow runs, auto-closes
    inactive tickets (daily, before the archive pass), and drops expired idempotency keys.
    Run one next to the API (sending and delivering are safe with several; reading a
    mailbox is meant for one)."""
    import contextlib
    import logging

    from cedesk import logs
    from cedesk.cevanos_client import make_cevanos
    from cedesk.crypto import Sealer
    from cedesk.db import make_engine, make_sessionmaker, notifications
    from cedesk.dnscheck import DnsLookup
    from cedesk.helpdesk.api.campaigns import config_of as campaign_config
    from cedesk.helpdesk.domain import signup as signup_rules
    from cedesk.helpdesk.domain.import_lifecycle import Mode as ImportMode
    from cedesk.helpdesk.domain.limits import parse_plans
    from cedesk.helpdesk.repo.auth import all_workspace_ids
    from cedesk.helpdesk.service import limits as plan_limits
    from cedesk.helpdesk.service.agent import expire_everywhere as expire_proposals
    from cedesk.helpdesk.service.ai_autonomy import expire_everywhere as expire_ai_suggestions
    from cedesk.helpdesk.service.ai_cross_language import HANDLERS as cross_language_handlers
    from cedesk.helpdesk.service.ai_drafts import HANDLERS as ai_draft_handlers
    from cedesk.helpdesk.service.ai_jobs import Handler as AiHandler
    from cedesk.helpdesk.service.ai_jobs import prune_everywhere as prune_ai_jobs
    from cedesk.helpdesk.service.ai_jobs import run_due as run_ai_jobs
    from cedesk.helpdesk.service.ai_learning import prune_everywhere as prune_edit_examples
    from cedesk.helpdesk.service.ai_simulation import prune_everywhere as prune_simulations
    from cedesk.helpdesk.service.ai_simulation import run_due as run_simulations
    from cedesk.helpdesk.service.ai_state import probe_due as probe_cevanos
    from cedesk.helpdesk.service.ai_summary import HANDLERS as summary_handlers
    from cedesk.helpdesk.service.ai_summary import run_due as run_summaries
    from cedesk.helpdesk.service.ai_triage import HANDLERS as triage_handlers
    from cedesk.helpdesk.service.ai_triage import prune_everywhere as prune_triage_runs
    from cedesk.helpdesk.service.apps import slack_bound
    from cedesk.helpdesk.service.archive import run_archive
    from cedesk.helpdesk.service.ask import prune_everywhere as prune_asks
    from cedesk.helpdesk.service.auto_close import run_auto_close
    from cedesk.helpdesk.service.automation import prune_everywhere as prune_runs
    from cedesk.helpdesk.service.automation import resume_due
    from cedesk.helpdesk.service.backlog import prune_everywhere as prune_backlog
    from cedesk.helpdesk.service.backlog import run_snapshots
    from cedesk.helpdesk.service.briefing import HANDLERS as briefing_handlers
    from cedesk.helpdesk.service.bulk import prune_everywhere as prune_bulk
    from cedesk.helpdesk.service.campaigns import run_due as send_campaigns
    from cedesk.helpdesk.service.cevanos import CevanosHandler, ChatPoller
    from cedesk.helpdesk.service.csat import CsatHandler
    from cedesk.helpdesk.service.delivery import Handler, deliver_due
    from cedesk.helpdesk.service.email import send_due, send_provider_mail
    from cedesk.helpdesk.service.email_in import poll
    from cedesk.helpdesk.service.handover_insights import HANDLERS as handover_handlers
    from cedesk.helpdesk.service.handover_insights import run_due as run_handover_insights
    from cedesk.helpdesk.service.help_domain import recheck_everywhere
    from cedesk.helpdesk.service.help_gaps import HANDLERS as gap_handlers
    from cedesk.helpdesk.service.help_gaps import prune_everywhere as prune_search_misses
    from cedesk.helpdesk.service.help_gaps import run_due as run_help_gaps
    from cedesk.helpdesk.service.idempotency import sweep_everywhere
    from cedesk.helpdesk.service.imports.framework import (
        file_limits,
        lifecycle_policy,
        make_importers,
        retry_policy,
    )
    from cedesk.helpdesk.service.imports.framework import oauth_apps as import_oauth_apps
    from cedesk.helpdesk.service.imports.framework import run_due as run_imports
    from cedesk.helpdesk.service.imports.lifecycle import sweep as import_lifecycle_sweep
    from cedesk.helpdesk.service.imports.uploads import check_due as check_uploads
    from cedesk.helpdesk.service.incidents import detect_everywhere as detect_incidents
    from cedesk.helpdesk.service.jira import make_post
    from cedesk.helpdesk.service.leave import prune_everywhere as prune_leaves
    from cedesk.helpdesk.service.leave import run_everywhere as run_leave
    from cedesk.helpdesk.service.limits import remove_expired_retention_exports, run_retention
    from cedesk.helpdesk.service.microsoft_mail import MicrosoftMailer, poll_microsoft
    from cedesk.helpdesk.service.ops import beat as worker_beat
    from cedesk.helpdesk.service.password_reset import Sender
    from cedesk.helpdesk.service.portal_notice import PortalNoticeHandler
    from cedesk.helpdesk.service.privacy import remove_expired_exports
    from cedesk.helpdesk.service.push import push_due
    from cedesk.helpdesk.service.replay import prune_everywhere as prune_replays
    from cedesk.helpdesk.service.replay import run_due as run_replays
    from cedesk.helpdesk.service.report_schedules import run_scheduled_reports
    from cedesk.helpdesk.service.rule_suggestions import mine_everywhere as mine_rule_suggestions
    from cedesk.helpdesk.service.scanning import scan_due
    from cedesk.helpdesk.service.scheduled_replies import (
        prune_everywhere as prune_scheduled_replies,
    )
    from cedesk.helpdesk.service.scheduled_replies import run_everywhere as run_scheduled_replies
    from cedesk.helpdesk.service.security_alerts import SecurityAlertHandler
    from cedesk.helpdesk.service.signup_mail import run_lane
    from cedesk.helpdesk.service.similar_tickets import HANDLERS as similar_handlers
    from cedesk.helpdesk.service.similar_tickets import plan_everywhere as plan_similar_index
    from cedesk.helpdesk.service.sla import refresh_everywhere
    from cedesk.helpdesk.service.sla_alerts import alert_everywhere
    from cedesk.helpdesk.service.sla_outcomes import record_everywhere as record_sla
    from cedesk.helpdesk.service.sla_risk import score_everywhere as score_sla_risk
    from cedesk.helpdesk.service.slack_alerts import SlackAlertHandler
    from cedesk.helpdesk.service.snooze import wake_everywhere
    from cedesk.helpdesk.service.stream import prune_everywhere as prune_stream
    from cedesk.helpdesk.service.task_alerts import alert_everywhere as alert_tasks
    from cedesk.helpdesk.service.timers import run_everywhere as run_timer_rules
    from cedesk.helpdesk.service.triage_backfill import run_everywhere as run_triage_backfills
    from cedesk.helpdesk.service.webhooks import WebhookFanout
    from cedesk.helpdesk.service.webhooks import prune_everywhere as prune_webhooks
    from cedesk.helpdesk.service.webhooks import send_workspace as send_webhooks
    from cedesk.lanes import WorkspaceLane
    from cedesk.mail import MailboxError, make_mailbox, make_mailer
    from cedesk.microsoft_client import make_microsoft
    from cedesk.push_client import FcmClient, PushConfigError
    from cedesk.scanning import make_scanner
    from cedesk.settings import Env, ScanBackend, get_settings
    from cedesk.storage import make_store
    from cedesk.webhook_client import WebhookClient

    settings = get_settings()
    logs.configure(settings.log_level)
    # The worker deletes per the plans too (retention capped by a plan's history, md O2).
    plan_limits.configure(
        cloud=settings.edition.value == "cloud", plans=parse_plans(settings.plans)
    )
    problems = settings.unsafe() + settings.mail_problems()
    # Push banners to the mobile app (md P8): off without the Firebase settings; a key
    # that can't be read stops the worker here, with the reason (never the key).
    pusher = None
    if not problems and settings.push_on():
        assert settings.push_fcm_service_account is not None
        try:
            pusher = FcmClient(
                settings.push_fcm_project_id, settings.push_fcm_service_account.get_secret_value()
            )
        except PushConfigError as exc:
            problems.append(str(exc))
    if problems:
        print("Refusing to start:\n  " + "\n  ".join(problems), file=sys.stderr)
        return 1
    logger = logging.getLogger("cedesk.worker")
    if settings.env is not Env.dev and settings.scan_backend is ScanBackend.none:
        logger.warning(
            "virus scan is off: files customers send are not checked "
            "(set CEDESK_SCAN_BACKEND=clamd, deploy/README.md)"
        )

    async def run() -> None:
        engine = make_engine(settings.database_url)
        sm = make_sessionmaker(engine)
        mailer = make_mailer(settings)
        mailbox = make_mailbox(settings)
        microsoft = make_microsoft(settings)
        microsoft_mailer = MicrosoftMailer(sm, microsoft) if microsoft is not None else None
        microsoft_poll: asyncio.Task[int] | None = None
        poll_from = 0  # where the next Microsoft pass starts in the workspace list
        send_from = 0  # the same for the email sending pass
        poll_started = float("-inf")
        # A mailbox is only due every `microsoft_poll_seconds`, so a pass on every worker tick
        # would just ask the database about every workspace for nothing.
        poll_gap = max(2.0, settings.microsoft_poll_seconds / 6)
        store = make_store(settings)  # files on replies out, files in customer emails
        scanner = make_scanner(settings)
        # Outbox handlers. The Cevanos one does nothing for a
        # workspace that has not connected Cevanos; the CSAT one emails the survey; the portal
        # one tells portal customers an agent replied.
        cevanos = make_cevanos(settings, store=store)  # files customers send in chats too
        fallback = (
            Sender(settings.mail_from_address, settings.mail_from_name)
            if settings.mail_from_address
            else None
        )
        portal_url = settings.portal_url or settings.app_url
        handlers: list[Handler] = [
            CevanosHandler(sm, cevanos),
            CsatHandler(sm, base_url=portal_url, fallback=fallback),
            PortalNoticeHandler(sm, base_url=portal_url, fallback=fallback),
            SecurityAlertHandler(sm, fallback=fallback),
            WebhookFanout(sm),  # queues one delivery per webhook; send_webhooks sends them
        ]
        sealer = Sealer(settings.secret_key.get_secret_value())
        # AI Triage on a workspace's own AI key (own-key plan); None: CEDESK_AI_OWN_KEY off.
        from cedesk.helpdesk.service.ai_provider import make_own_keys

        own_keys = make_own_keys(settings)
        # A workspace's own email providers (email provider plan): off, emails queued for a
        # provider wait and then fail; they never go another way.
        from cedesk.helpdesk.service import email_providers as providers_service

        provider_options = providers_service.Options(
            allow_private=settings.email_provider_allow_private_hosts
        )
        providers = (
            providers_service.ProviderSenders(sm, sealer, provider_options)
            if settings.email_providers_enabled
            else None
        )
        # Slack alerts for Urgent and High tickets, when the workspace installed the app.
        handlers.append(
            SlackAlertHandler(sm, sealer, make_post, slack_bound, app_url=settings.app_url)
        )
        webhook_client = WebhookClient()

        # Work that waits on a server a workspace named (its webhooks, its mail server) runs in
        # lanes beside this loop, each workspace on its own: a slow one holds nobody up.
        async def workspaces() -> list[UUID]:
            async with sm() as s, s.begin():
                return list(await all_workspace_ids(s))

        async def webhooks_of(workspace_id: UUID) -> None:
            hooks = await send_webhooks(sm, sealer, webhook_client, workspace_id)
            if hooks.delivered or hooks.retrying or hooks.failed:
                logger.info(
                    f"webhooks: {hooks.delivered} delivered, {hooks.retrying} "
                    f"retrying, {hooks.failed} failed",
                    extra={"event": "webhook", "workspace_id": workspace_id},
                )

        async def provider_mail_of(workspace_id: UUID) -> None:
            assert providers is not None
            sent = await send_provider_mail(
                sm, mailer, providers, workspace_id, store=store, scanning=scanner is not None
            )
            if sent.by_provider:  # sent, and failures by code
                counts = ", ".join(f"{n} {k}" for k, n in sorted(sent.by_provider.items()))
                logger.info(f"email providers: {counts}",
                            extra={"event": "email_provider", "workspace_id": workspace_id,
                                   "outcomes": sent.by_provider})  # fmt: skip

        async def mailboxes_of(workspace_id: UUID) -> None:
            read = await providers_service.poll_workspace(
                sm, sealer, provider_options, workspace_id,
                every_seconds=settings.email_provider_imap_seconds,
                max_bytes=settings.inbound_email_max_bytes, store=store,
                file_max_bytes=settings.attachment_max_bytes,
            )  # fmt: skip
            if read.received or read.failed or read.skipped:
                logger.info(
                    f"provider mailboxes: {read.received} emails in, "
                    f"{read.skipped} too large, {read.failed} not read",
                    extra={"event": "email_in", "workspace_id": workspace_id},
                )

        every = settings.worker_interval_seconds
        lanes = [WorkspaceLane("webhooks", workspaces, webhooks_of, every=every)]
        if providers is not None:
            lanes += [
                WorkspaceLane("provider mail", workspaces, provider_mail_of, every=every),
                WorkspaceLane("provider mailboxes", workspaces, mailboxes_of, every=10),
            ]
        chats = ChatPoller(sm, cevanos, batch=settings.cevanos_poll_batch)
        importers = make_importers(
            settings.secret_key.get_secret_value(),
            store,
            retry=retry_policy(settings),
            limits=file_limits(settings),
            lifecycle=lifecycle_policy(settings),
            zendesk_export=settings.import_zendesk_export,
            intercom_export=settings.import_intercom_export,
            gorgias_export=settings.import_gorgias_export,
            oauth_apps=import_oauth_apps(settings),
        )
        swept_at = 0.0
        alerted_at = 0.0
        detected_at = 0.0
        risk_scored_at = 0.0
        probed_at = 0.0
        ai_jobs_at = 0.0
        ai_handlers: dict[str, AiHandler] = {
            **ai_draft_handlers,
            **briefing_handlers,
            **summary_handlers,
            **cross_language_handlers,
            **gap_handlers,
            **handover_handlers,
            **triage_handlers,
            **similar_handlers,
        }  # one per AI work kind
        retained_at = -float(RETENTION_EVERY_SECONDS)  # due at the first pass
        logger.info("worker started", extra={"event": settings.mail_backend.value})
        # Self-service sign-up codes go out on their own lane, beside this loop, so no job
        # below can hold a code back. Only with sign-up on; off, nothing here changes.
        lane: asyncio.Task[None] | None = None
        upload_check: asyncio.Task[int] | None = None  # big uploads (import plan 1.F1)
        listening = contextlib.AsyncExitStack()
        if settings.signup_enabled:
            wake = None
            try:
                wake = await listening.enter_async_context(
                    notifications(engine, signup_rules.NOTIFY_CHANNEL)
                )
            except Exception:
                logger.warning("sign-up lane: no LISTEN connection, checking every second")
            sign_up_codes = run_lane(
                sm,
                mailer,
                Sender(
                    settings.mail_from_address or "no-reply@cedesk.local",
                    settings.mail_from_name,
                ),
                concurrency=settings.signup_mail_concurrency,
                wake=wake,
                once=once,
            )
            if once:
                await sign_up_codes
            else:
                lane = asyncio.create_task(sign_up_codes, name="signup-mail")
        # Tickets made before SLA was wired (or while the SLA code had a bug) get their
        # stored due time, so `sort=sla` is right after every deploy without a manual step.
        side_lanes = [] if once else [asyncio.create_task(x.run(), name=x.name) for x in lanes]
        try:
            await refresh_everywhere(sm)
        except Exception:
            logger.exception("SLA refresh at start failed")
        try:
            while True:
                if (
                    microsoft is not None
                    and (microsoft_poll is None or microsoft_poll.done())
                    and time.monotonic() - poll_started >= poll_gap
                ):
                    if microsoft_poll is not None:
                        poll_from = await microsoft_poll
                    poll_started = time.monotonic()
                    if once:
                        poll_from = await poll_microsoft(
                            sm, microsoft, store, settings, start=poll_from
                        )
                    else:
                        microsoft_poll = asyncio.create_task(
                            poll_microsoft(sm, microsoft, store, settings, start=poll_from),
                            name="microsoft-mail",
                        )
                if mailbox is not None:
                    try:
                        received = await poll(
                            sm, mailbox, store, settings.attachment_max_bytes,
                            require_proof=settings.signup_enabled,
                        )  # fmt: skip
                    except MailboxError as exc:
                        received = []
                        logger.warning("mailbox not read", extra={"error": str(exc)})
                    if received:
                        outcomes = ", ".join(sorted(r.outcome.value for r in received))
                        logger.info(f"emails in: {outcomes}", extra={"event": "email_in"})
                if scanner is not None:  # before sending: emailed files must be clean
                    scanned = await scan_due(sm, store, scanner)
                    if scanned.infected or scanned.failed:
                        logger.warning(
                            f"virus scan: {scanned.infected} infected, {scanned.failed} "
                            "could not be checked",
                            extra={"event": "scan"},
                        )
                polled = await chats.poll()
                if polled.added or polled.failed:
                    logger.info(
                        f"cevanos chats: {polled.read} read, {polled.added} new customer "
                        f"messages, {polled.failed} not read",
                        extra={"event": "cevanos"},
                    )
                # Imports from other help desks work in slices of about 20 seconds, so the
                # email, outbox and SLA work below is never held up by a big import.
                # Big uploads are checked here, not in the request (import plan 1.F1), in a
                # task of their own: a 20 GiB check never holds up email, SLA or imports.
                if upload_check is None or upload_check.done():
                    if upload_check is not None:
                        if upload_check.exception() is not None:
                            logger.error("upload check pass failed",
                                         exc_info=upload_check.exception())  # fmt: skip
                        elif upload_check.result():
                            logger.info(f"uploads checked: {upload_check.result()}",
                                        extra={"event": "import"})  # fmt: skip
                    upload_check = asyncio.create_task(check_uploads(sm, importers))
                try:
                    importing = await run_imports(sm, importers)
                except Exception:
                    importing = 0
                    logger.exception("import pass failed")
                if importing:
                    logger.info(f"imports worked on: {importing}", extra={"event": "import"})
                # Before sending: a handler may queue an email (the CSAT survey).
                outbox = await deliver_due(sm, handlers)
                if outbox.retrying or outbox.failed:
                    logger.info(
                        f"outbox: {outbox.delivered} delivered, {outbox.retrying} retrying, "
                        f"{outbox.failed} failed",
                        extra={"event": "outbox"},
                    )
                result = await send_due(
                    sm,
                    mailer,
                    store=store,
                    scanning=scanner is not None,
                    microsoft_send=microsoft_mailer.send if microsoft_mailer else None,
                    start=send_from,
                    providers=providers,
                    # In their own lane; with providers off they fail here, at once.
                    provider_only=False if providers is not None else None,
                )
                send_from = result.next_start
                if result.sent or result.retrying or result.failed:
                    logger.info(
                        f"emails: {result.sent} sent, {result.retrying} retrying, "
                        f"{result.failed} failed, {result.deferred} deferred",
                        extra={"event": "email"},
                    )
                if once:  # what waits on the workspaces' own servers, one pass each
                    for side in lanes:
                        await side.once()
                # Campaign emails (plan phase 6) after the ticket emails, so a reply never
                # waits behind a campaign; each workspace within its per-minute limit.
                try:
                    sent = await send_campaigns(sm, mailer, campaign_config(settings))
                except Exception:
                    logger.exception("campaign pass failed")
                else:
                    if sent.sent or sent.failed or sent.started or sent.finished:
                        logger.info(
                            f"campaigns: {sent.started} started, {sent.sent} sent, "
                            f"{sent.retrying} retrying, {sent.failed} failed, "
                            f"{sent.skipped} skipped, {sent.finished} finished",
                            extra={"event": "campaign"},
                        )
                # After the outbox (its handlers make notifications) and the emails: one
                # pass sends for at most 20 s, the rest waits for the next.
                try:
                    banners = await push_due(sm, pusher)
                except Exception:
                    banners = 0
                    logger.exception("push pass failed")
                if banners:
                    logger.info(f"push: {banners} banners", extra={"event": "push"})
                # Workflow runs whose wait is over (feature-gap plan 5.3). Every tick, not every
                # minute, so a wait ends within seconds of its time; the query is indexed.
                try:
                    resumed = await resume_due(sm)
                except Exception:
                    resumed = 0
                    logger.exception("Resuming workflow runs failed")
                if resumed:
                    logger.info(f"Workflow runs resumed: {resumed}",
                                extra={"event": "automation"})  # fmt: skip
                try:  # rule and workflow replays on past tickets (differentiator #3)
                    replayed = await run_replays(sm)
                except Exception:
                    replayed = 0
                    logger.exception("Replays failed")
                if replayed:
                    logger.info(f"Replay pages: {replayed}", extra={"event": "automation"})
                try:  # autonomy tests on stored AI actions (AI-native plan W2)
                    simulated = await run_simulations(sm)
                except Exception:
                    simulated = 0
                    logger.exception("Autonomy tests failed")
                if simulated:
                    logger.info(f"Autonomy test pages: {simulated}", extra={"event": "ai"})
                if time.monotonic() - alerted_at > SLA_ALERT_EVERY_SECONDS:
                    try:
                        breached = await alert_everywhere(sm)
                    except Exception:
                        breached = 0
                        logger.exception("SLA breach alerts failed")
                    if breached:
                        logger.info(f"SLA breaches alerted: {breached}", extra={"event": "sla"})
                    try:  # SLA results as they happen, for "Why this SLA?" (whitespace task 5)
                        recorded = await record_sla(sm)
                    except Exception:
                        recorded = 0
                        logger.exception("Recording SLA outcomes failed")
                    if recorded:
                        logger.info(f"SLA outcomes recorded: {recorded}", extra={"event": "sla"})
                    try:
                        overdue = await alert_tasks(sm)
                    except Exception:
                        overdue = 0
                        logger.exception("Overdue task alerts failed")
                    if overdue:
                        logger.info(f"Overdue tasks alerted: {overdue}", extra={"event": "tasks"})
                    try:  # snoozed tickets whose time came (feature-gap plan 1.1)
                        woke = await wake_everywhere(sm)
                    except Exception:
                        woke = 0
                        logger.exception("Waking snoozed tickets failed")
                    if woke:
                        logger.info(f"Snoozed tickets woke: {woke}", extra={"event": "snooze"})
                    try:  # time-passed rules whose time came (once a minute)
                        timed = await run_timer_rules(sm)
                    except Exception:
                        timed = 0
                        logger.exception("Time-passed rules failed")
                    if timed:
                        logger.info(f"Time-passed rules ran: {timed}",
                                    extra={"event": "automation"})  # fmt: skip
                    try:
                        scheduled_sent = await run_scheduled_replies(sm)
                    except Exception:
                        scheduled_sent = 0
                        logger.exception("Sending scheduled replies failed")
                    if scheduled_sent:
                        logger.info(
                            f"Scheduled replies handled: {scheduled_sent}",
                            extra={"event": "scheduled_reply"},
                        )
                    try:  # planned leave: start, hand tickets over, end (item 23)
                        leave_done = await run_leave(sm)
                    except Exception:
                        leave_done = 0
                        logger.exception("Running planned leave failed")
                    if leave_done:
                        logger.info(f"Leave steps done: {leave_done}", extra={"event": "leave"})
                    try:  # scheduled report emails that are due (feature-gap plan 3.5)
                        reports_sent = await run_scheduled_reports(
                            sm,
                            base_url=settings.app_url,
                            fallback=fallback,
                            timeout_ms=settings.report_schedule_timeout_seconds * 1000,
                            budget_ms=settings.report_schedule_budget_seconds * 1000,
                        )
                    except Exception:
                        reports_sent = 0
                        logger.exception("Scheduled reports failed")
                    if reports_sent:
                        logger.info(
                            f"Report emails queued: {reports_sent}", extra={"event": "reports"}
                        )
                    alerted_at = time.monotonic()
                if time.monotonic() - detected_at > INCIDENTS_EVERY_SECONDS:
                    try:  # spikes of tickets about one problem (differentiator #6)
                        suggested = await detect_incidents(sm)
                    except Exception:
                        suggested = 0
                        logger.exception("Incident detection failed")
                    if suggested:
                        logger.info(f"Incidents suggested: {suggested}",
                                    extra={"event": "incidents"})  # fmt: skip
                if time.monotonic() - risk_scored_at > SLA_RISK_EVERY_SECONDS:
                    try:
                        await score_sla_risk(sm)
                    except Exception:
                        logger.exception("SLA risk pass failed")
                    # AI Triage Phase 3, every 5 minutes too: old tickets for a confirmed
                    # backfill (C33), the similar-ticket index (C26), suggested rules (C32,
                    # each workspace once a week). Each checks what is due itself.
                    try:
                        await run_triage_backfills(sm, cevanos, own_keys=own_keys)
                    except Exception:
                        logger.exception("AI Triage backfill pass failed")
                    try:
                        await plan_similar_index(sm)
                    except Exception:
                        logger.exception("AI Triage similar-ticket index pass failed")
                    try:
                        await mine_rule_suggestions(sm)
                    except Exception:
                        logger.exception("AI Triage suggested rules pass failed")
                    risk_scored_at = time.monotonic()
                    try:  # AI agents' proposals nobody decided in 24 hours (plan #8)
                        expired = await expire_proposals(sm)
                    except Exception:
                        expired = 0
                        logger.exception("Expiring AI proposals failed")
                    if expired:
                        logger.info(f"AI proposals expired: {expired}",
                                    extra={"event": "ai_agent"})  # fmt: skip
                    detected_at = time.monotonic()
                if time.monotonic() - swept_at > SWEEP_EVERY_SECONDS:
                    await sweep_everywhere(sm)
                    try:  # credentials and uploaded files kept too long (import plan Phase 2)
                        await import_lifecycle_sweep(
                            sm, store, importers.lifecycle, ImportMode(settings.import_lifecycle)
                        )
                    except Exception:
                        logger.exception("Import lifecycle sweep failed")
                    try:  # customer exports past their 7 days (S11)
                        await remove_expired_exports(sm, store)
                    except Exception:
                        logger.exception("Removing old privacy exports failed")
                    try:  # retention exports past their 30 days (O2)
                        await remove_expired_retention_exports(sm, store)
                    except Exception:
                        logger.exception("Removing old retention exports failed")
                    try:  # live-update events past their 24 hours, and old stream tickets (C11)
                        await prune_stream(sm)
                    except Exception:
                        logger.exception("Pruning the live-update events failed")
                    try:  # webhook deliveries past their 30 days (md PL6)
                        await prune_webhooks(sm)
                    except Exception:
                        logger.exception("Pruning the webhook log failed")
                    try:  # yesterday's backlog snapshot, once per workspace (plan 3.1)
                        written = await run_snapshots(sm)
                        if written:
                            logger.info(f"backlog snapshots: {written}", extra={"event": "backlog"})
                        await prune_backlog(sm)
                    except Exception:
                        logger.exception("Backlog snapshots failed")
                    try:  # automation runs past their 30 days (plan 5.5)
                        await prune_runs(sm)
                    except Exception:
                        logger.exception("Pruning the automation run log failed")
                    try:  # replays past their 30 days (differentiator #3)
                        await prune_replays(sm)
                    except Exception:
                        logger.exception("Pruning old replays failed")
                    try:  # "ask or tell" sentences past their 30 days (AI-native plan 6)
                        await prune_asks(sm)
                    except Exception:
                        logger.exception("Pruning old asks failed")
                    try:  # autonomy tests past their 30 days (AI-native plan W2)
                        await prune_simulations(sm)
                    except Exception:
                        logger.exception("Pruning old autonomy tests failed")
                    try:  # AI learning examples past their 180 days (AI-native plan 12)
                        await prune_edit_examples(sm)
                    except Exception:
                        logger.exception("Pruning old AI learning examples failed")
                    try:  # help-center searches past their 90 days (AI-native plan 9)
                        await prune_search_misses(sm)
                    except Exception:
                        logger.exception("Pruning old help-center searches failed")
                    try:  # ended AI jobs past their 30 days (AI-native plan 3.2)
                        await prune_ai_jobs(sm)
                    except Exception:
                        logger.exception("Pruning old AI jobs failed")
                    try:  # AI Triage runs past each workspace's retention (plan 13.3)
                        await prune_triage_runs(sm)
                    except Exception:
                        logger.exception("Pruning old AI Triage runs failed")
                    try:  # AI suggestions nobody acted on within 24 hours (plan G6)
                        await expire_ai_suggestions(sm)
                    except Exception:
                        logger.exception("Expiring AI suggestions failed")
                    try:  # bulk edits past their 7 days (whitespace task 4)
                        await prune_bulk(sm)
                    except Exception:
                        logger.exception("Pruning old bulk edits failed")
                    try:  # email provider delivery events past their 90 days
                        await providers_service.prune_events_everywhere(sm)
                    except Exception:
                        logger.exception("Pruning old email provider events failed")
                    swept_at = time.monotonic()
                if time.monotonic() - retained_at > RETENTION_EVERY_SECONDS:
                    try:
                        await prune_scheduled_replies(sm)
                    except Exception:
                        logger.exception("Pruning scheduled replies failed")
                    try:
                        await prune_leaves(sm)
                    except Exception:
                        logger.exception("Pruning old leaves failed")
                    try:  # resolved tickets past the archive age to the archive (md O3)
                        moved = await run_archive(sm)
                        if moved:
                            logger.info(f"archive: {moved} tickets", extra={"event": "archive"})
                    except Exception:
                        logger.exception("Archiving failed")
                    try:  # Pending tickets with no customer reply for too long (plan 1.4)
                        closed = await run_auto_close(sm)
                        if closed:
                            logger.info(f"auto-close: {closed} tickets",
                                        extra={"event": "auto_close"})  # fmt: skip
                    except Exception:
                        logger.exception("Auto-close failed")
                    try:  # resolved tickets past the workspace's retention (md O2)
                        gone = await run_retention(sm, store)
                        if gone:
                            logger.info(f"retention: {gone} tickets", extra={"event": "retention"})
                    except Exception:
                        logger.exception("Retention failed")
                    try:  # verified help center domains still hold their TXT record (plan 4.2)
                        rechecked = await recheck_everywhere(sm, DnsLookup())
                        if rechecked:
                            logger.info(f"help center domains checked: {rechecked}",
                                        extra={"event": "help_domain"})  # fmt: skip
                    except Exception:
                        logger.exception("Checking help center domains failed")
                    retained_at = time.monotonic()
                if time.monotonic() - probed_at > AI_PROBE_EVERY_SECONDS:
                    try:  # is a paused Cevanos back? (AI-native plan 3.7)
                        await probe_cevanos(sm, cevanos)
                    except Exception:
                        logger.exception("Probing Cevanos failed")
                    probed_at = time.monotonic()
                if time.monotonic() - ai_jobs_at > AI_JOBS_EVERY_SECONDS:
                    try:  # last week's summary, when its day and hour came (AI-native plan 7)
                        await run_summaries(sm, cevanos)
                    except Exception:
                        logger.exception("Weekly summaries failed")
                    try:  # last week's handovers grouped, once a week (AI-native plan W1)
                        await run_handover_insights(sm, cevanos)
                    except Exception:
                        logger.exception("Handover insights failed")
                    try:  # help-center gaps, once a day per connected workspace (plan 9)
                        await run_help_gaps(sm, cevanos)
                    except Exception:
                        logger.exception("Help-center gaps failed")
                    try:  # background AI work (AI-native plan 3.2); waits while AI is paused
                        ran = await run_ai_jobs(sm, cevanos, ai_handlers, own_keys=own_keys)
                        if ran:
                            logger.info(f"AI jobs: {ran}", extra={"event": "ai_job"})
                    except Exception:
                        logger.exception("Running AI jobs failed")
                    ai_jobs_at = time.monotonic()
                try:  # the control center tells a stopped worker by this (plan #10)
                    await worker_beat(sm)
                except Exception:
                    logger.exception("Worker heartbeat failed")
                if once:
                    return
                await asyncio.sleep(settings.worker_interval_seconds)
        finally:
            if upload_check is not None:
                if not once:  # a cut check is taken again when its lease runs out
                    upload_check.cancel()
                with contextlib.suppress(Exception, asyncio.CancelledError):
                    await upload_check
            for side_lane in side_lanes:
                side_lane.cancel()
            for side_lane in side_lanes:
                with contextlib.suppress(Exception, asyncio.CancelledError):
                    await side_lane
            if lane is not None:
                lane.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await lane
            if microsoft_poll is not None:
                microsoft_poll.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await microsoft_poll
            await listening.aclose()
            await engine.dispose()

    try:
        asyncio.run(run())
    except KeyboardInterrupt:
        pass
    return 0


def _openapi(out: Path, check: bool) -> int:
    """Writes the API description to docs/api/ for the frontend and integrators. With
    --check, fails when the file is out of date (CI and the test suite run that)."""
    import json

    from cedesk.main import create_app

    text = json.dumps(create_app().openapi(), indent=2, ensure_ascii=False) + "\n"
    if check:
        if not out.exists() or out.read_text(encoding="utf-8") != text:
            print(f"{out} is out of date: run `uv run cedesk openapi`.", file=sys.stderr)
            return 1
        return 0
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(text, encoding="utf-8")
    print(f"Wrote {out}")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="cedesk")
    sub = parser.add_subparsers(dest="command", required=True)
    serve = sub.add_parser("serve", help="Run the API on :8100")
    serve.add_argument("--port", type=int, default=8100)
    serve.add_argument("--reload", action="store_true")
    sub.add_parser("migrate", help="Apply all migrations (as the owner role)")
    sub.add_parser(
        "prune-sessions", help="Delete sign-in sessions that ended over 7 days ago (run daily)"
    )
    worker = sub.add_parser(
        "worker", help="Read the support mailbox and send queued emails; runs until stopped"
    )
    worker.add_argument("--once", action="store_true", help="One pass, then stop")
    create = sub.add_parser("create-workspace", help="A new workspace and its first Admin")
    create.add_argument("--name", required=True, help="Shown name, e.g. 'Acme Support'")
    create.add_argument("--slug", required=True, help="Sign-in address, e.g. 'acme'")
    create.add_argument("--admin-email", required=True)
    create.add_argument("--admin-name", required=True)
    create.add_argument(
        "--no-seed",
        action="store_true",
        help="Start empty, without the default teams and ticket types",
    )
    demo = sub.add_parser(
        "seed-demo", help="A demo workspace like the mock: an Admin (Alex), agents, tickets"
    )
    demo.add_argument("--slug", default="acme-store")
    demo.add_argument("--name", default="Acme Store")
    workflow = sub.add_parser(
        "seed-workflow",
        help="Add the default saved replies, rules and macros to an existing workspace",
    )
    workflow.add_argument("--workspace", required=True, help="Sign-in address, e.g. 'acme-store'")
    clear_ips = sub.add_parser(
        "clear-ip-allowlist",
        help="Empty a workspace's IP allowlist when it locks every Admin out",
    )
    clear_ips.add_argument("--workspace", required=True, help="Sign-in address, e.g. 'acme-store'")
    sub.add_parser(
        "sla-refresh",
        help="Work out the SLA of every open ticket again (once, after migration 0019)",
    )
    sub.add_parser(
        "articles-markdown",
        help="Write imported help center articles that still hold HTML as Markdown (once)",
    )
    plan = sub.add_parser("set-plan", help="Give a workspace its cloud plan (limits, md O4)")
    plan.add_argument("--workspace", required=True, help="Sign-in address, e.g. 'acme-store'")
    plan.add_argument("--plan", required=True, help="free, growth, enterprise, or none")
    reporting = sub.add_parser(
        "reporting-user",
        help="Logins for BI tools (Metabase, Power BI) that read the reporting views only",
    )
    reporting.add_argument("action", choices=["create", "drop", "list"])
    reporting.add_argument("name", nargs="?", default="", help="report_<name>, e.g. report_bi")
    reporting.add_argument("--workspace", help="Sign-in address, e.g. 'acme-store'")
    reporting.add_argument("--all", action="store_true", help="Every workspace (self-hosted)")
    spec = sub.add_parser("openapi", help="Write the API description to docs/api/openapi.json")
    spec.add_argument("--out", type=Path, default=ROOT / "docs" / "api" / "openapi.json")
    spec.add_argument("--check", action="store_true", help="Fail if the file is out of date")
    args = parser.parse_args(argv)

    if args.command == "serve":
        import uvicorn

        from cedesk import logs
        from cedesk.settings import get_settings

        logs.configure(get_settings().log_level)
        uvicorn.run(
            "cedesk.main:app",
            host="127.0.0.1",
            port=args.port,
            reload=args.reload,
            log_config=None,  # keep the JSON logging set up above
        )
        return 0
    if args.command == "migrate":
        return _migrate()
    if args.command == "worker":
        return _worker(args.once)
    if args.command == "prune-sessions":
        return _prune_sessions()
    if args.command == "seed-demo":
        return _seed_demo(args)
    if args.command == "seed-workflow":
        return _seed_workflow(args.workspace)
    if args.command == "clear-ip-allowlist":
        return _clear_ip_allowlist(args.workspace)
    if args.command == "sla-refresh":
        return _sla_refresh()
    if args.command == "articles-markdown":
        return _articles_markdown()
    if args.command == "set-plan":
        return _set_plan(args.workspace, args.plan)
    if args.command == "reporting-user":
        return _reporting_user(args)
    if args.command == "openapi":
        return _openapi(args.out, args.check)
    return _create_workspace(args)


if __name__ == "__main__":
    raise SystemExit(main())
