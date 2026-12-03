"use client";

import { Eye, EyeOff } from "lucide-react";
import { useState } from "react";

import { Field, Input, Select } from "@/components/ui/primitives";
import type { CatalogEntry, InboundMode, ProviderOut } from "@/lib/api/email-provider-types";
import { maskedHint } from "@/lib/email-provider";

/** The form's working state. Config values are strings; numbers are converted on save. */
export interface ProviderDraft {
  name: string;
  config: Record<string, string>;
  secret: string;
  inbound_mode: InboundMode;
  inbound_config: Record<string, string>;
  inbound_secret: string;
  is_default: boolean;
}

export type SetDraft = (patch: Partial<ProviderDraft>) => void;

export const INBOUND_LABEL: Record<InboundMode, string> = {
  forward: "Forward to CeDesk (as now)",
  imap: "CeDesk reads the mailbox (IMAP)",
  webhook: "The provider sends it to CeDesk",
  none: "Send only",
};

const toOptions = (xs: (string | number)[] | undefined) =>
  (xs ?? []).map((x) => ({ value: String(x), label: String(x) }));

/** A password input with a show/hide toggle. Never autofilled, never stored by the browser. */
export function SecretInput({
  id,
  value,
  onChange,
  describedBy,
  placeholder,
}: {
  id: string;
  value: string;
  onChange: (v: string) => void;
  describedBy?: string;
  placeholder?: string;
}) {
  const [shown, setShown] = useState(false);
  return (
    <div className="relative">
      <Input
        id={id}
        type={shown ? "text" : "password"}
        autoComplete="off"
        autoCorrect="off"
        autoCapitalize="off"
        spellCheck={false}
        aria-describedby={describedBy}
        placeholder={placeholder}
        className="pr-10"
        value={value}
        onChange={(e) => onChange(e.target.value)}
      />
      <button
        type="button"
        aria-label={shown ? "Hide" : "Show"}
        aria-pressed={shown}
        onClick={() => setShown((s) => !s)}
        className="absolute top-1/2 right-2 grid size-7 -translate-y-1/2 place-items-center rounded-md text-muted-foreground hover:bg-surface-2 hover:text-foreground"
      >
        {shown ? <EyeOff className="size-4" aria-hidden /> : <Eye className="size-4" aria-hidden />}
      </button>
    </div>
  );
}

/** One labelled text/select field with help text linked through aria-describedby. */
function Row({
  id,
  label,
  hint,
  error,
  children,
}: {
  id: string;
  label: string;
  hint?: string;
  error?: string;
  children: (describedBy: string | undefined) => React.ReactNode;
}) {
  const hintId = hint ? `${id}-hint` : undefined;
  return (
    <div className="space-y-1.5">
      <Field label={label} htmlFor={id} error={error}>
        {children(hintId)}
      </Field>
      {hint && !error && (
        <p id={hintId} className="-mt-0.5 text-xs text-muted-foreground">
          {hint}
        </p>
      )}
    </div>
  );
}

function Text({
  id,
  label,
  value,
  onChange,
  hint,
  error,
  placeholder,
  type,
}: {
  id: string;
  label: string;
  value: string;
  onChange: (v: string) => void;
  hint?: string;
  error?: string;
  placeholder?: string;
  type?: string;
}) {
  return (
    <Row id={id} label={label} hint={hint} error={error}>
      {(d) => (
        <Input
          id={id}
          type={type}
          value={value}
          placeholder={placeholder}
          aria-describedby={d}
          aria-invalid={error ? true : undefined}
          onChange={(e) => onChange(e.target.value)}
        />
      )}
    </Row>
  );
}

function Pick({
  id,
  label,
  value,
  onChange,
  options,
  hint,
  placeholder,
}: {
  id: string;
  label: string;
  value: string;
  onChange: (v: string) => void;
  options: { value: string; label: string }[];
  hint?: string;
  placeholder?: string;
}) {
  return (
    <Row id={id} label={label} hint={hint}>
      {() => (
        <Select
          id={id}
          value={value}
          options={options}
          placeholder={placeholder}
          searchable={options.length > 8}
          onChange={(e) => onChange(e.target.value)}
        />
      )}
    </Row>
  );
}

interface FieldsProps {
  catalog: CatalogEntry | undefined;
  kind: string;
  draft: ProviderDraft;
  set: SetDraft;
  /** Edit mode: an already stored provider, so secrets may stay empty. */
  existing?: ProviderOut | null;
  errors: Record<string, string>;
}

/** Step 2: the sending settings, built per kind. Lists come from the catalog. */
export function SendingFields({ catalog, kind, draft, set, existing, errors }: FieldsProps) {
  const c = draft.config;
  const put = (k: string) => (v: string) => set({ config: { ...c, [k]: v } });
  const secretLabel: Record<string, string> = {
    ses: "Secret access key",
    zoho: "Mailbox password",
    sendgrid: "API key",
    mailgun: "API key or domain sending key",
    postmark: "Server API token",
    smtp: "Password",
  };
  const secretHint: Record<string, string> = {
    zoho: "Use an app-specific password if the mailbox has two-factor sign-in.",
    sendgrid: "Starts with SG.",
    postmark: "The Server API token, not the account token.",
    smtp: "For Gmail, use an app password.",
  };
  const needsSecret = kind !== "ses" || c.auth === "keys";
  const keep = existing?.secret_hint
    ? `Leave empty to keep ${maskedHint(existing.secret_hint)}`
    : undefined;
  const portOpts = (xs: number[]) => toOptions(xs);

  return (
    <div className="space-y-4">
      <Text
        id="pv-name"
        label="Name"
        value={draft.name}
        onChange={(v) => set({ name: v })}
        error={errors.name}
        hint="Shown on cards and in lists, for example “Amazon SES Mumbai”."
      />

      {kind === "ses" && (
        <>
          <Pick
            id="pv-region"
            label="Region"
            value={c.region ?? ""}
            onChange={put("region")}
            options={toOptions(catalog?.regions)}
          />
          <Pick
            id="pv-auth"
            label="How CeDesk signs in to AWS"
            value={c.auth ?? "role"}
            onChange={put("auth")}
            options={[
              { value: "role", label: "IAM role (recommended)" },
              { value: "keys", label: "Access keys" },
            ]}
          />
          {(c.auth ?? "role") === "role" ? (
            <Text
              id="pv-role"
              label="Role ARN"
              value={c.role_arn ?? ""}
              onChange={put("role_arn")}
              error={errors["config.role_arn"]}
              placeholder="arn:aws:iam::123456789012:role/cedesk-ses"
            />
          ) : (
            <Text
              id="pv-akid"
              label="Access key ID"
              value={c.access_key_id ?? ""}
              onChange={put("access_key_id")}
              error={errors["config.access_key_id"]}
            />
          )}
          <Text
            id="pv-cfgset"
            label="Configuration set (optional)"
            value={c.configuration_set ?? ""}
            onChange={put("configuration_set")}
          />
        </>
      )}

      {kind === "zoho" && (
        <>
          <Text
            id="pv-mailbox"
            label="Mailbox"
            type="email"
            value={c.mailbox ?? ""}
            onChange={put("mailbox")}
            error={errors["config.mailbox"]}
          />
          <Pick
            id="pv-account"
            label="Account type"
            value={c.account ?? "organization"}
            onChange={put("account")}
            options={[
              { value: "organization", label: "Organization (paid)" },
              { value: "personal", label: "Personal" },
            ]}
          />
          <Pick
            id="pv-dc"
            label="Data centre"
            value={c.data_centre ?? ""}
            onChange={put("data_centre")}
            options={toOptions(catalog?.data_centres)}
          />
          <Text id="pv-host" label="Host (optional)" value={c.host ?? ""} onChange={put("host")} />
          <Pick
            id="pv-port"
            label="Port (optional)"
            value={c.port ?? ""}
            onChange={put("port")}
            options={[{ value: "", label: "Default" }, ...portOpts([465, 587])]}
          />
        </>
      )}

      {kind === "sendgrid" && (
        <Pick
          id="pv-port"
          label="Port (optional)"
          value={c.port ?? ""}
          onChange={put("port")}
          options={[{ value: "", label: "Default" }, ...portOpts([587, 465, 2525])]}
        />
      )}

      {kind === "mailgun" && (
        <>
          <Text
            id="pv-domain"
            label="Domain"
            value={c.domain ?? ""}
            onChange={put("domain")}
            error={errors["config.domain"]}
            placeholder="mg.yourshop.com"
          />
          <Pick
            id="pv-mgregion"
            label="Region"
            value={c.region ?? "us"}
            onChange={put("region")}
            options={[
              { value: "us", label: "US" },
              { value: "eu", label: "EU" },
            ]}
          />
        </>
      )}

      {kind === "postmark" && (
        <>
          <Text
            id="pv-stream"
            label="Message stream"
            value={c.message_stream ?? "outbound"}
            onChange={put("message_stream")}
          />
          <Pick
            id="pv-port"
            label="Port (optional)"
            value={c.port ?? ""}
            onChange={put("port")}
            options={[{ value: "", label: "Default" }, ...portOpts([587, 2525])]}
          />
        </>
      )}

      {kind === "smtp" && (
        <>
          <Text
            id="pv-smtp-host"
            label="Host"
            value={c.host ?? ""}
            onChange={put("host")}
            error={errors["config.host"]}
            placeholder="smtp.yourshop.com"
          />
          <Pick
            id="pv-smtp-port"
            label="Port"
            value={c.port ?? ""}
            onChange={(v) =>
              set({ config: { ...c, port: v, security: v === "465" ? "ssl" : "starttls" } })
            }
            options={toOptions(catalog?.smtp_ports ?? [465, 587, 25, 2525])}
          />
          <Pick
            id="pv-security"
            label="Security"
            value={c.security ?? "starttls"}
            onChange={put("security")}
            options={[
              { value: "ssl", label: "SSL (port 465)" },
              { value: "starttls", label: "STARTTLS" },
            ]}
          />
          <Text
            id="pv-user"
            label="Username"
            value={c.username ?? ""}
            onChange={put("username")}
            error={errors["config.username"]}
          />
        </>
      )}

      {needsSecret && (
        <Row
          id="pv-secret"
          label={secretLabel[kind] ?? "Secret"}
          hint={[secretHint[kind], keep].filter(Boolean).join(" ") || undefined}
          error={errors.secret}
        >
          {(d) => (
            <SecretInput
              id="pv-secret"
              value={draft.secret}
              onChange={(v) => set({ secret: v })}
              describedBy={d}
              placeholder={existing?.secret_hint ? maskedHint(existing.secret_hint) : undefined}
            />
          )}
        </Row>
      )}

      {catalog?.note && (
        <p className="rounded-lg bg-surface-2 p-3 text-xs text-muted-foreground">{catalog.note}</p>
      )}
    </div>
  );
}

/** Step 3: how email comes in. The choices are the kind's `inbound_modes`. */
export function InboundFields({
  catalog,
  kind,
  draft,
  set,
  existing,
  errors,
  onGenerate,
}: FieldsProps & { onGenerate?: () => void }) {
  const modes = (
    catalog?.inbound_modes?.length ? catalog.inbound_modes : ["forward", "none"]
  ) as InboundMode[];
  const ic = draft.inbound_config;
  const putIc = (k: string) => (v: string) => set({ inbound_config: { ...ic, [k]: v } });
  const mode = draft.inbound_mode;
  const keep = existing?.inbound_secret_hint
    ? `Leave empty to keep ${maskedHint(existing.inbound_secret_hint)}`
    : undefined;

  return (
    <div className="space-y-4">
      <fieldset className="space-y-2">
        <legend className="mb-1 text-[13px] font-medium text-foreground-2">
          How email comes in
        </legend>
        {modes.map((m) => (
          <label key={m} className="flex items-start gap-2 text-sm">
            <input
              type="radio"
              name="pv-inbound"
              className="mt-0.5 size-4 accent-[var(--primary)]"
              checked={mode === m}
              onChange={() => set({ inbound_mode: m })}
            />
            <span>{INBOUND_LABEL[m] ?? m}</span>
          </label>
        ))}
      </fieldset>

      {mode === "imap" && kind === "smtp" && (
        <>
          <Text
            id="pv-imap-host"
            label="IMAP host"
            value={ic.host ?? ""}
            onChange={putIc("host")}
            error={errors["inbound_config.host"]}
          />
          <Text
            id="pv-imap-port"
            label="IMAP port"
            value={ic.port ?? "993"}
            onChange={putIc("port")}
          />
          <Text
            id="pv-imap-user"
            label="IMAP username"
            value={ic.username ?? ""}
            onChange={putIc("username")}
          />
          <Text
            id="pv-imap-folder"
            label="Folder"
            value={ic.folder ?? "INBOX"}
            onChange={putIc("folder")}
          />
          <Row id="pv-imap-secret" label="IMAP password" hint={keep} error={errors.inbound_secret}>
            {(d) => (
              <SecretInput
                id="pv-imap-secret"
                value={draft.inbound_secret}
                onChange={(v) => set({ inbound_secret: v })}
                describedBy={d}
              />
            )}
          </Row>
        </>
      )}
      {mode === "imap" && kind === "zoho" && (
        <p className="text-xs text-muted-foreground">
          CeDesk reads the mailbox with the same password.
        </p>
      )}

      {kind === "ses" && (
        <>
          {mode === "webhook" && (
            <>
              <Text
                id="pv-topic"
                label="SNS topic ARN (receipt rule)"
                value={ic.topic_arn ?? ""}
                onChange={putIc("topic_arn")}
                error={errors["inbound_config.topic_arn"]}
              />
              {!!catalog?.receiving_regions?.length && (
                <p className="text-xs text-muted-foreground">
                  SES receives email only in: {catalog.receiving_regions.join(", ")}.
                </p>
              )}
            </>
          )}
          <Text
            id="pv-events-topic"
            label="Delivery events topic ARN (optional)"
            value={ic.events_topic_arn ?? ""}
            onChange={putIc("events_topic_arn")}
          />
        </>
      )}

      {kind === "sendgrid" && (
        <>
          {mode === "webhook" && (
            <Text
              id="pv-parse-key"
              label="Inbound Parse public key"
              value={ic.parse_key ?? ""}
              onChange={putIc("parse_key")}
              error={errors["inbound_config.parse_key"]}
              hint="The security policy public key of your Inbound Parse setting."
            />
          )}
          <Text
            id="pv-events-key"
            label="Event Webhook verification key (optional)"
            value={ic.events_key ?? ""}
            onChange={putIc("events_key")}
          />
        </>
      )}

      {kind === "mailgun" && (
        <Row
          id="pv-mg-signing"
          label="HTTP webhook signing key"
          hint={[mode === "webhook" ? "Needed for email in." : "Delivery events use it too.", keep]
            .filter(Boolean)
            .join(" ")}
          error={errors.inbound_secret}
        >
          {(d) => (
            <SecretInput
              id="pv-mg-signing"
              value={draft.inbound_secret}
              onChange={(v) => set({ inbound_secret: v })}
              describedBy={d}
            />
          )}
        </Row>
      )}

      {kind === "postmark" && mode === "webhook" && (
        <Row
          id="pv-pm-pass"
          label="Password for the addresses"
          hint={["Choose 16 or more characters, no colon.", keep].filter(Boolean).join(" ")}
          error={errors.inbound_secret}
        >
          {(d) => (
            <div className="flex gap-2">
              <div className="min-w-0 flex-1">
                <SecretInput
                  id="pv-pm-pass"
                  value={draft.inbound_secret}
                  onChange={(v) => set({ inbound_secret: v })}
                  describedBy={d}
                />
              </div>
              <button
                type="button"
                onClick={onGenerate}
                className="h-10 shrink-0 rounded-lg border border-border-strong bg-surface px-3 text-[13px] font-medium hover:bg-surface-2"
              >
                Generate
              </button>
            </div>
          )}
        </Row>
      )}
    </div>
  );
}
