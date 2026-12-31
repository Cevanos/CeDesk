"""Configuration, read once from the environment (prefix `CEDESK_`)."""

from enum import StrEnum
from functools import lru_cache

from pydantic import Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict


class Edition(StrEnum):
    cloud = "cloud"
    self_hosted = "self_hosted"


class Env(StrEnum):
    dev = "dev"  # a developer's machine: the dev passwords and secret key are fine
    staging = "staging"  # a shared test server, e.g. for the frontend team
    production = "production"


DEV_SECRET_KEY = "dev-only-change-me"  # noqa: S105  (the value refused outside dev)


class StorageDriver(StrEnum):
    local = "local"  # a folder on this server's disk
    s3 = "s3"  # AWS S3, or any S3-compatible service (MinIO, R2, ...) through an endpoint URL
    gcs = "gcs"  # Google Cloud Storage, through its S3-compatible API with HMAC keys
    azure = "azure"  # Azure Blob Storage, with the storage account's name and key


class ScanBackend(StrEnum):
    none = "none"  # files are not checked (downloads work at once)
    clamd = "clamd"  # ClamAV's daemon over TCP; the worker checks every new file


class MailBackend(StrEnum):
    # Send nothing; each email is written as a .eml file to `mail_outbox_dir` (a developer's
    # machine only: the files hold sign-in codes and reset links). The log gets the file
    # name, never the email. Refused anywhere but CEDESK_ENV=dev.
    log = "log"
    smtp = "smtp"  # any SMTP server: Amazon SES, Gmail, Zoho, Mailgun, ...
    none = "none"  # drop every email


class ImportLifecycle(StrEnum):
    """What the import lifecycle sweep does (import plan Phase 2)."""

    off = "off"
    report = "report"  # logs and audits what it would close; deletes nothing
    enforce = "enforce"  # closes due connections: credentials and uploaded files deleted


class SmtpSecurity(StrEnum):
    starttls = "starttls"  # usually port 587
    ssl = "ssl"  # usually port 465
    none = "none"  # only for a local test server


class Settings(BaseSettings):
    # An empty variable counts as not set: docker-compose passes `${CEDESK_X:-}` as "".
    model_config = SettingsConfigDict(
        env_prefix="CEDESK_", env_file=".env", extra="ignore", env_ignore_empty=True
    )

    # The app connects as `cedesk_app`: it owns nothing and cannot bypass row-level security.
    database_url: str = "postgresql+asyncpg://cedesk_app:cedesk_app_dev@localhost:5447/cedesk"
    # Migrations run as `cedesk_owner`, which owns the tables.
    migration_database_url: str = (
        "postgresql+asyncpg://cedesk_owner:cedesk_owner_dev@localhost:5447/cedesk"
    )
    edition: Edition = Edition.cloud
    env: Env = Field(
        default=Env.dev,
        description="Anything but dev refuses to start with the dev passwords or secret key.",
    )
    secret_key: SecretStr = Field(default=SecretStr(DEV_SECRET_KEY))
    cors_origins: str = Field(
        default="",
        description="Comma-separated sites whose pages may call the API from a browser, "
        "e.g. 'https://app.cedesk.in,http://localhost:3000'. Empty: none.",
    )
    sign_in_limit: int = Field(
        default=20, ge=1, description="Sign-in or password-change attempts per IP per window."
    )
    sign_in_window_seconds: int = Field(default=300, ge=1)
    redis_url: SecretStr | None = Field(
        default=None,
        description="A Redis-compatible store that several API processes share the sign-in "
        "limit through, e.g. redis://:password@redis:6379/0. Empty: each counts in memory.",
    )
    form_limit: int = Field(
        default=10, ge=1, description="Public web form posts per IP per window (md C2)."
    )
    form_window_seconds: int = Field(default=600, ge=1)
    vote_limit: int = Field(
        default=60, ge=1, description="Help article votes per IP per window (md P6)."
    )
    vote_window_seconds: int = Field(default=600, ge=1)
    public_limit: int = Field(
        default=120,
        ge=1,
        description="Requests per IP per window to public pages with no sign-in: the CSAT "
        "rating page and the help center (votes and the web form have their own).",
    )
    public_window_seconds: int = Field(default=600, ge=1)
    # Email campaigns (feature-gap plan phase 6). The caps are the same for every workspace.
    campaign_max_recipients: int = Field(
        default=5000, ge=1, le=1_000_000, description="The most recipients one campaign has."
    )
    campaign_daily_cap: int = Field(
        default=10_000,
        ge=1,
        description="Campaign emails one workspace may send in 24 hours, all campaigns "
        "together (test emails and ticket replies are not counted).",
    )
    campaign_per_minute: int = Field(
        default=60,
        ge=1,
        le=10_000,
        description="Campaign emails one workspace sends a minute at most (stay under the "
        "mail provider's rate; ticket replies go first).",
    )
    unsubscribe_limit: int = Field(
        default=600,
        ge=1,
        description="Unsubscribe and open-image requests per IP per window. High on "
        "purpose: mail providers send many people's one-click unsubscribes and image "
        "fetches from a few addresses.",
    )
    unsubscribe_window_seconds: int = Field(default=600, ge=1)
    plans: str = Field(
        default="",
        description="Cloud plan limits as JSON (md O4), e.g. "
        '{"free": {"agents": 3, "tickets_month": 1000, "storage_gb": 1, "history_days": 365}}. '
        "Empty: the md D6 proposal. Only on the cloud edition, and only for a workspace "
        "given a plan (cedesk set-plan).",
    )
    api_key_limit: int = Field(
        default=700,
        ge=1,
        description="Requests a minute per workspace with API keys, all its keys together "
        "(md PL2). Over it: 429 with Retry-After. Counted in each API process.",
    )
    demo_enabled: bool = Field(
        default=False,
        description="Turns on the demo data routes (`/demo/seed`, `/demo/samples`, "
        "`/demo/reset`, md D1-D3) for this server. Never on a production server, even "
        "when set.",
    )
    log_level: str = "INFO"

    # The self-hosting control center (differentiator plan #10, `GET /ops/status`).
    ops_admin_workspace: str = Field(
        default="",
        description="The id of the workspace whose Admins see the server's control center. "
        "Empty: the page is off (404 for everyone), as on a hosted CeDesk.",
    )
    ops_monthly_cost: str = Field(
        default="",
        description='What this server costs a month, as you pay it, e.g. "45 USD". Shown '
        "per month and per year. Empty: not shown.",
    )
    ops_backup_status_path: str = Field(
        default="/ops/last-backup.json",
        description="Where deploy/backup.sh writes its last result (mounted read-only into "
        "the api container).",
    )
    ops_update_url: str = Field(
        default="",
        description='A URL that answers the newest version (JSON {"version": "x.y.z"} or '
        "plain text). Empty (the default): no update check; CeDesk never calls home.",
    )
    ops_db_data_path: str = Field(
        default="",
        description="A path on the database's disk visible to the api container, for its "
        "free space. Empty: that check is skipped.",
    )
    git_commit: str = Field(
        default="",
        description="The commit the server runs, shown in the control center (set at build).",
    )

    # Uploaded files. One setting picks where they live; the rest belongs to that driver.
    storage_driver: StorageDriver = StorageDriver.local
    storage_local_path: str = "storage"
    storage_s3_bucket: str = ""
    storage_s3_region: str | None = None
    storage_s3_endpoint_url: str | None = Field(
        default=None, description="Leave empty for AWS; e.g. http://localhost:9000 for MinIO."
    )
    # Unset keys fall back to boto3's own chain (instance role, AWS_* variables).
    storage_s3_access_key_id: str | None = None
    storage_s3_secret_access_key: SecretStr | None = None
    storage_s3_path_style: bool = Field(
        default=False, description="MinIO and some other services need path-style URLs."
    )
    # GCS: a bucket and an HMAC key (Cloud Storage > Settings > Interoperability), signed
    # like S3 against storage.googleapis.com.
    storage_gcs_bucket: str = ""
    storage_gcs_hmac_access_id: str | None = None
    storage_gcs_hmac_secret: SecretStr | None = None
    # Azure: the storage account, its key and a container that already exists.
    storage_azure_account_name: str = ""
    storage_azure_account_key: SecretStr | None = None
    storage_azure_container: str = ""
    storage_azure_endpoint: str | None = Field(
        default=None,
        description="Leave empty for Azure; e.g. http://127.0.0.1:10000/devstoreaccount1 for "
        "Azurite.",
    )
    attachment_max_bytes: int = Field(default=25 * 1024 * 1024, ge=1)
    # S3 caps a presigned link at 7 days.
    download_link_seconds: int = Field(default=300, ge=10, le=7 * 24 * 3600)

    app_url: str = Field(
        default="http://localhost:3000",
        description="The agent app's address, for links in emails (password reset).",
    )
    api_url: str = Field(
        default="",
        description="This API's public address (https://...), for single sign-on: the "
        "identity provider sends people back to `<api_url>/api/v1/sso/<workspace>/acs`. "
        "Empty: the address the request came in on.",
    )
    portal_url: str = Field(
        default="",
        description="The customer portal's address, for links in emails (the CSAT survey "
        "opens `<portal_url>/rate`). Empty: the same as app_url.",
    )
    tls_ask_key: SecretStr | None = Field(
        default=None,
        description="Turns on custom help-center domains (feature-gap plan 4.2). Caddy's "
        "on-demand TLS asks `GET /api/v1/internal/tls-ask?domain=...&key=<this>` before it "
        "gets a certificate for a domain; the route answers 200 only for a verified one. "
        "Empty: the route does not exist and no certificate is ever requested. 24+ random "
        "characters.",
    )
    help_cname_target: str = Field(
        default="",
        description="The host name customers point their help-center domain at (a CNAME), "
        "shown to the Admin on the domain screen. Empty: no target is shown.",
    )
    # Sender of account emails (password reset) when the workspace has no support
    # address yet, e.g. no-reply@cedesk.in. Empty: such emails can't be sent.
    mail_from_address: str = ""
    mail_from_name: str = "CeDesk"
    mail_backend: MailBackend = MailBackend.log
    mail_outbox_dir: str = Field(
        default="mail-outbox",
        description="With CEDESK_MAIL_BACKEND=log (dev only): the folder emails are written to.",
    )
    smtp_host: str = ""
    smtp_port: int = Field(default=587, ge=1, le=65535)
    smtp_security: SmtpSecurity = SmtpSecurity.starttls
    smtp_username: str | None = None
    smtp_password: SecretStr | None = None
    smtp_timeout_seconds: float = Field(default=30, gt=0, le=300)
    # Email in. Webhook: mail services (Mailgun, SendGrid, ...) post raw emails to
    # POST /api/v1/inbound/email with this token; unset, the route answers 404.
    inbound_email_token: SecretStr | None = None
    inbound_email_max_bytes: int = Field(default=30 * 1024 * 1024, ge=1024)
    # Or a mailbox the worker reads (Gmail / Zoho with an app password, any IMAP server).
    imap_host: str = ""
    imap_port: int = Field(default=993, ge=1, le=65535)
    imap_username: str | None = None
    imap_password: SecretStr | None = None
    imap_folder: str = "INBOX"
    # Microsoft 365 email connect: CeDesk's own app in Microsoft Entra (multi-tenant). A
    # customer's admin approves it for their company, and CeDesk then reads and sends the
    # connected support address through Microsoft Graph. Empty client id: the feature is off.
    microsoft_client_id: str = Field(
        default="",
        description="The Entra app's application (client) ID. Empty: Connect Microsoft 365 "
        "is not offered.",
    )
    microsoft_client_secret: SecretStr | None = Field(
        default=None,
        description="The Entra app's client secret (24 months at most: renew it before it "
        "expires, or every connected mailbox stops). Needed with the client ID.",
    )
    microsoft_poll_seconds: int = Field(
        default=30,
        ge=10,
        le=300,
        description="How often the worker looks for new email in a connected mailbox.",
    )
    # A workspace's own email provider (email provider plan): Amazon SES, any SMTP/IMAP
    # server. Off: the API's provider routes answer 404 and the worker sends nothing through
    # a provider (emails queued for one wait, then fail; none goes another way).
    email_providers_enabled: bool = False
    email_provider_imap_seconds: int = Field(
        default=60,
        ge=30,
        le=3600,
        description="How often the worker reads a workspace's own IMAP mailbox.",
    )
    # A developer's machine only (a local test mail server): lets a provider's SMTP/IMAP
    # host be localhost or a private address. Refused anywhere else.
    email_provider_allow_private_hosts: bool = False
    # Checking support addresses (md C10), shown in Settings > Email. Where each support
    # address should forward to (the mail service's inbound address, e.g. the Mailgun
    # route's); and the mail service's SPF name (e.g. amazonses.com, mailgun.org,
    # _spf.google.com), which the DNS check looks for. Empty: not shown / not checked.
    mail_forward_to: str = ""
    mail_spf_include: str = ""
    # Virus scan (md T18): with clamd, a file can be downloaded or emailed only after the
    # worker found it clean.
    scan_backend: ScanBackend = ScanBackend.none
    clamd_host: str = ""
    clamd_port: int = Field(default=3310, ge=1, le=65535)
    clamd_timeout_seconds: float = Field(default=60, gt=0, le=600)
    # clamd's StreamMaxLength (100 MB unless changed in clamd.conf). A bigger file is marked
    # scan_failed without sending it: clamd would cut the connection mid-file, which looks
    # like "scanner down" and would be retried forever.
    clamd_max_bytes: int = Field(default=100 * 1024 * 1024, ge=1024)
    # Cevanos connector (md 7.1). One Cevanos per deployment; each workspace enters its own
    # API key and webhook secret (Settings, stored encrypted). Without a key it is off.
    cevanos_url: str = Field(
        default="https://api.cevanos.ai",
        description="Cevanos's API address. https, except on a developer's machine.",
    )
    cevanos_app_url: str = Field(
        default="https://cevanos.ai",
        description="Cevanos's web app, for links into it (the Governance report, md R5). "
        "https, except on a developer's machine.",
    )
    cevanos_poll_batch: int = Field(
        default=20, ge=1, le=60, description="Chats read per worker pass, per workspace."
    )
    worker_interval_seconds: float = Field(
        default=10, gt=0, le=3600, description="How often `cedesk worker` looks for work."
    )
    # Imports (audit P0-2): how long a run keeps retrying a page that fails with a temporary
    # error (a 5xx, a timeout) before it sets aside the record that keeps failing. The wait
    # doubles from the base up to the cap, with jitter, never under the source's Retry-After.
    # The defaults (8 tries, 30 s doubling to 1 h: about 1-2 h in all) ride out a typical
    # help desk outage without holding a run for good. A 429 never counts as a try.
    import_retry_attempts: int = Field(
        default=8, ge=1, le=50,
        description="Failed tries of an import page before its failing records are set aside.",
    )  # fmt: skip
    import_retry_base_seconds: float = Field(
        default=30, gt=0, le=3600, description="The first wait after a failed import page."
    )
    import_retry_max_seconds: float = Field(
        default=3600, gt=0, le=3600, description="The longest wait between import page tries."
    )
    # Imports from uploaded export files (import plan Phase 1). Off by default: with it off,
    # the upload routes answer 404 and nothing new is reachable. The numbers bound what one
    # upload and the reading of its files may use; a bad combination stops the start.
    import_file_uploads: bool = Field(
        default=False,
        description="Uploading export files to import (on/off). No format is offered yet.",
    )
    import_upload_part_bytes: int = Field(
        default=8 * 1024 * 1024, ge=1024 * 1024, le=64 * 1024 * 1024,
        description="Bytes in each uploaded part (the last part of a file is smaller).",
    )  # fmt: skip
    import_upload_max_bytes: int = Field(
        default=20 * 1024**3, ge=1024 * 1024, le=1024**4,
        description="All the files of one upload together.",
    )  # fmt: skip
    import_zip_max_members: int = Field(
        default=250_000, ge=1, le=10_000_000, description="Members in one uploaded ZIP file."
    )
    import_zip_max_ratio: int = Field(
        default=100, ge=1, le=10_000,
        description="How much one ZIP member may expand (uncompressed / compressed).",
    )  # fmt: skip
    import_zip_max_uncompressed: int = Field(
        default=50 * 1024**3, ge=1024 * 1024, le=10 * 1024**4,
        description="What an upload's ZIP files may expand to, together.",
    )  # fmt: skip
    # How long import connections keep credentials and uploaded files (import plan Phase 2,
    # L-2..L-6). `report` (the default) deletes nothing: switching to `enforce` is a separate
    # operations decision. The sync warning must come before the sync maximum.
    import_lifecycle: ImportLifecycle = Field(
        default=ImportLifecycle.report,
        description="off | report (log and audit what would be closed) | enforce (close it).",
    )
    import_unused_days: int = Field(
        default=7, ge=1, le=365, description="A connection never run is closed after this."
    )
    import_upload_abandon_hours: int = Field(
        default=48, ge=1, le=24 * 90,
        description="An upload never completed is deleted this long after its last part.",
    )  # fmt: skip
    import_failed_keep_days: int = Field(
        default=14, ge=1, le=365,
        description="A failed run can be resumed this long; then its connection is closed.",
    )  # fmt: skip
    import_sync_stale_days: int = Field(
        default=7, ge=1, le=365,
        description="A sync with no successful look for this long is stopped.",
    )  # fmt: skip
    import_sync_warn_days: int = Field(
        default=60, ge=1, le=3650, description="A sync is flagged this long after it started."
    )
    import_sync_max_days: int = Field(
        default=90, ge=2, le=3650,
        description="A sync is stopped this long after it started, unless an Admin extends it.",
    )  # fmt: skip
    # The Zendesk export importer (import plan Phase 3): imports a Zendesk full JSON export an
    # Admin uploads, with no Zendesk credential. Off: its format can't be uploaded; the
    # Zendesk API importer is unchanged either way.
    import_zendesk_export: bool = Field(
        default=False,
        description="Offer the Zendesk export importer (uploaded Zendesk full JSON export).",
    )
    # The Intercom export importer (Intercom plan I-3): imports the conversation export an
    # Admin downloads from Intercom's cloud-storage export, with no Intercom credential. Off:
    # its format can't be uploaded; the Intercom API importer is unchanged either way.
    import_intercom_export: bool = Field(
        default=False,
        description="Offer the Intercom export importer (uploaded Intercom cloud-storage export).",
    )
    # Gorgias plan G-4: the Gorgias export importer, ticket exports (CSV) a Gorgias Admin
    # downloads, with no Gorgias credential. Off: its format can't be uploaded; the Gorgias API
    # importer is unchanged either way.
    import_gorgias_export: bool = Field(
        default=False,
        description="Offer the Gorgias export importer (uploaded Gorgias ticket export CSVs).",
    )
    # AI Triage (Phase 1): whether a workspace may choose the Automatic mode. Off until the
    # release gates are met (CEDESK_AI_TRIAGE_IMPLEMENTATION_PLAN.md 15.6: measured accuracy on
    # the golden set, credits over HTTP); while off, Automatic is refused and Observe/Suggest
    # work as usual.
    ai_triage_automatic: bool = Field(
        default=False,
        description="Let workspaces turn AI Triage to Automatic (off until the release gates).",
    )
    # AI Triage with the business's own AI key (own-key plan): offered in open-source CeDesk.
    # A deployment that brings its own AI (Cevanos's built-in help desk) turns it off; then
    # the own-key settings answer 404 and AI Triage needs Cevanos as before.
    ai_own_key: bool = Field(
        default=True,
        description="Let workspaces use their own AI provider key for AI Triage.",
    )
    # Help Scout import connect (remaining importers plan): CeDesk's own OAuth app at Help Scout,
    # Your Profile > My apps; its redirect URL is
    # <CEDESK_API_URL>/api/v1/imports/oauth/helpscout/callback. Both empty: an Admin connects
    # Help Scout only the legacy way.
    import_helpscout_client_id: str = Field(
        default="",
        description="CeDesk's Help Scout OAuth app's client id. Empty: Connect Help Scout with its "
        "sign-in page is not offered.",
    )
    import_helpscout_client_secret: SecretStr | None = Field(
        default=None,
        description="CeDesk's Help Scout OAuth app's client secret. Needed with the client id.",
    )
    # HubSpot import connect (remaining importers plan): CeDesk's own OAuth app at HubSpot,
    # a multi-account (public) app in a HubSpot developer account; redirect URL
    # <CEDESK_API_URL>/api/v1/imports/oauth/hubspot/callback. Both empty: an Admin connects
    # HubSpot only the legacy way.
    import_hubspot_client_id: str = Field(
        default="",
        description="CeDesk's HubSpot OAuth app's client id. Empty: Connect HubSpot with its "
        "sign-in page is not offered.",
    )
    import_hubspot_client_secret: SecretStr | None = Field(
        default=None,
        description="CeDesk's HubSpot OAuth app's client secret. Needed with the client id.",
    )
    # Zoho Desk import connect (remaining importers plan): CeDesk's own OAuth app at Zoho Desk,
    # a server-based client in the Zoho API console with multi-DC on; redirect URI
    # <CEDESK_API_URL>/api/v1/imports/oauth/zoho/callback. Both empty: an Admin connects Zoho
    # Desk only the legacy way.
    import_zoho_client_id: str = Field(
        default="",
        description="CeDesk's Zoho Desk OAuth app's client id. Empty: Connect Zoho Desk with its "
        "sign-in page is not offered.",
    )
    import_zoho_client_secret: SecretStr | None = Field(
        default=None,
        description="CeDesk's Zoho Desk OAuth app's client secret. Needed with the client id.",
    )
    # Push notifications to the mobile app (md P8), through Firebase Cloud Messaging (it
    # delivers to iPhones too, with the app's Apple key uploaded to Firebase). Both empty:
    # push is off, and nothing else changes.
    push_fcm_project_id: str = Field(
        default="", description="The Firebase project's id, e.g. 'cedesk-mobile'."
    )
    push_fcm_service_account: SecretStr | None = Field(
        default=None,
        description="The Firebase service account's JSON key (the whole file's content), "
        "with the 'Firebase Cloud Messaging API' role. Never logged.",
    )
    # Self-service sign-up: anyone can create a workspace from the sign-in page, after
    # proving their email with a code. Off unless turned on, so no install opens by accident.
    signup_enabled: bool = Field(
        default=False,
        description="Lets anyone create a workspace from the sign-in page (email code first). "
        "Off: the sign-up routes answer 404.",
    )
    signup_default_plan: str = Field(
        default="free",
        description="The cloud plan a workspace made by sign-up starts on (one of "
        "CEDESK_PLANS). Ignored on self_hosted. Empty: no plan (no limits).",
    )
    signup_captcha_site_key: str = Field(
        default="", description="Cloudflare Turnstile site key the sign-up page shows."
    )
    signup_captcha_secret: SecretStr | None = Field(
        default=None,
        description="Cloudflare Turnstile secret the API checks each sign-up with. Unset: no "
        "CAPTCHA (refused on the cloud edition outside dev).",
    )
    signup_per_ip_hour: int = Field(
        default=5, ge=1, description="Sign-ups started per IP per hour (kept in the database)."
    )
    signup_workspaces_per_ip_day: int = Field(
        default=3, ge=1, description="Workspaces created by sign-up per IP per day."
    )
    signup_mail_concurrency: int = Field(
        default=10,
        ge=1,
        le=50,
        description="Sign-up code emails the worker sends at once (stay under the mail "
        "provider's rate).",
    )
    signup_hash_slots: int = Field(
        default=4,
        ge=1,
        le=64,
        description="Sign-up passwords hashed at once per API process (each Argon2 hash "
        "uses about 64 MB of memory).",
    )
    report_timeout_seconds: int = Field(
        default=10,
        ge=1,
        le=120,
        description="A custom or built-in report query that runs longer than this is "
        "cancelled (the answer says to narrow the range). Scheduled reports use "
        "`report_schedule_timeout_seconds` instead.",
    )
    report_schedule_timeout_seconds: int = Field(
        default=5,
        ge=1,
        le=60,
        description="A scheduled report's query that runs longer than this is cancelled and "
        "the schedule says why. Lower than the interactive limit: the worker's one loop also "
        "sends ticket email, SLA alerts and pushes, and waits for it.",
    )
    report_schedule_budget_seconds: int = Field(
        default=20,
        ge=1,
        le=300,
        description="The most time one worker pass spends on scheduled reports. Once it is "
        "spent no new schedule is started (one already running finishes); the rest stay due "
        "and go out on the next pass, a minute later.",
    )
    report_concurrency: int = Field(
        default=4,
        ge=1,
        le=50,
        description="Report queries one API process runs at once; more wait a few seconds, "
        "then answer 429.",
    )

    def push_on(self) -> bool:
        return bool(self.push_fcm_project_id and self.push_fcm_service_account)

    def allowed_origins(self) -> list[str]:
        return [o.strip().rstrip("/") for o in self.cors_origins.split(",") if o.strip()]

    def unsafe(self) -> list[str]:
        """What must change before this runs anywhere but a developer's machine."""
        if self.env is Env.dev:
            return []
        problems = []
        key = self.secret_key.get_secret_value()
        if key == DEV_SECRET_KEY or len(key) < 32:
            problems.append("CEDESK_SECRET_KEY: set a random value of 32+ characters")
        if "_dev@" in self.database_url:
            problems.append("CEDESK_DATABASE_URL: uses the dev password")
        if "*" in self.allowed_origins():
            problems.append("CEDESK_CORS_ORIGINS: list the sites, not *")
        if not self.cevanos_url.startswith("https://"):
            problems.append("CEDESK_CEVANOS_URL: use https")
        if not self.cevanos_app_url.startswith("https://"):
            problems.append("CEDESK_CEVANOS_APP_URL: use https")
        ask = self.tls_ask_key
        if ask is not None and len(ask.get_secret_value()) < 24:
            problems.append("CEDESK_TLS_ASK_KEY: use a random value of 24+ characters")
        token = self.inbound_email_token
        if token is not None and len(token.get_secret_value()) < 32:
            problems.append("CEDESK_INBOUND_EMAIL_TOKEN: use a random value of 32+ characters")
        if self.email_provider_allow_private_hosts:
            problems.append(
                "CEDESK_EMAIL_PROVIDER_ALLOW_PRIVATE_HOSTS: a developer's machine only; turn it off"
            )
        return problems

    def signup_problems(self) -> list[str]:
        """The API's check, with sign-up on (outside dev): what lets bots in, or leaves the
        codes with no sender. The worker checks the mail server (`mail_problems`)."""
        if not self.signup_enabled or self.env is Env.dev:
            return []
        problems = []
        if not self.mail_from_address:
            problems.append("CEDESK_MAIL_FROM_ADDRESS: sign-up codes need a sender")
        captcha = bool(self.signup_captcha_site_key) + bool(self.signup_captcha_secret)
        if captcha == 1:
            problems.append(
                "CEDESK_SIGNUP_CAPTCHA_SITE_KEY and CEDESK_SIGNUP_CAPTCHA_SECRET: set both"
            )
        elif captcha == 0 and self.edition is Edition.cloud:
            problems.append("CEDESK_SIGNUP_CAPTCHA_SECRET: the cloud edition needs a CAPTCHA")
        return problems

    def mail_problems(self) -> list[str]:
        """What stops the worker sending email (the API itself sends none) or scanning."""
        problems = []
        if self.scan_backend is ScanBackend.clamd and not self.clamd_host:
            problems.append("CEDESK_CLAMD_HOST: set it, or CEDESK_SCAN_BACKEND=none")
        if self.mail_backend is MailBackend.smtp and not self.smtp_host:
            problems.append("CEDESK_SMTP_HOST: set it, or choose another CEDESK_MAIL_BACKEND")
        if self.imap_host and not (self.imap_username and self.imap_password):
            problems.append("CEDESK_IMAP_USERNAME and CEDESK_IMAP_PASSWORD: set both")
        if bool(self.microsoft_client_id) != bool(self.microsoft_client_secret):
            problems.append(
                "CEDESK_MICROSOFT_CLIENT_ID and CEDESK_MICROSOFT_CLIENT_SECRET: set both, "
                "or neither (Microsoft 365 off)"
            )
        for source in ("helpscout", "hubspot", "zoho"):
            client_id = getattr(self, f"import_{source}_client_id")
            if bool(client_id) != bool(getattr(self, f"import_{source}_client_secret")):
                name = f"CEDESK_IMPORT_{source.upper()}"
                problems.append(
                    f"{name}_CLIENT_ID and {name}_CLIENT_SECRET: set both, or neither "
                    "(connect with its sign-in page off)"
                )
        if bool(self.push_fcm_project_id) != bool(self.push_fcm_service_account):
            problems.append(
                "CEDESK_PUSH_FCM_PROJECT_ID and CEDESK_PUSH_FCM_SERVICE_ACCOUNT: set both, "
                "or neither (push off)"
            )
        if self.signup_enabled and self.env is not Env.dev:
            if self.mail_backend is not MailBackend.smtp:
                problems.append("CEDESK_MAIL_BACKEND: sign-up codes need smtp")
            if not self.mail_from_address:
                problems.append("CEDESK_MAIL_FROM_ADDRESS: sign-up codes need a sender")
        if self.env is not Env.dev and self.mail_backend is MailBackend.log:
            problems.append(
                "CEDESK_MAIL_BACKEND: `log` keeps every email (with sign-in codes and reset "
                "links) on this machine and is for a developer's machine only; use smtp, or "
                "none until a mail server is set up"
            )
        return problems


@lru_cache
def get_settings() -> Settings:
    return Settings()
