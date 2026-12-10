"use client";

import { CopyButton } from "@/components/ui/copy-button";
import type { ProviderOut } from "@/lib/api/email-provider-types";
import { postmarkUrl } from "@/lib/email-provider";

function UrlRow({ label, url, copyLabel }: { label: string; url: string; copyLabel: string }) {
  return (
    <div>
      <p className="text-[13px] font-medium text-foreground-2">{label}</p>
      <div className="mt-1 flex items-start gap-1 rounded-lg bg-surface-2 py-1.5 pr-1 pl-3">
        <code className="min-w-0 flex-1 font-mono text-xs leading-5 break-all">{url}</code>
        <CopyButton text={url} label={copyLabel} />
      </div>
    </div>
  );
}

const HOW: Record<string, { inbound?: string; events?: string }> = {
  ses: {
    inbound: "Subscribe your SNS topic(s) to this address (HTTPS).",
    events: "Subscribe your events SNS topic to this address (HTTPS).",
  },
  sendgrid: {
    inbound: "Use it as the Inbound Parse URL, and tick “POST the raw, full MIME message”.",
    events: "Use it in the Event Webhook.",
  },
  mailgun: {
    inbound: "Create a Route that forwards to this address.",
    events: "Add it as a webhook.",
  },
  postmark: {
    inbound: "Use it as the inbound webhook URL, with your password in it.",
    events: "Use it as the webhook URL, with your password in it.",
  },
};

/**
 * Step 4: where to connect the provider back to CeDesk. For Postmark the full address
 * with the password is built here while the Admin still has the password on screen.
 */
export function ConnectInfo({
  provider,
  password,
}: {
  provider: ProviderOut;
  /** The Postmark email-in password, only while it is still in the form. */
  password?: string;
}) {
  const { webhook_url, events_url, kind } = provider;
  if (!webhook_url && !events_url) {
    return (
      <p className="text-sm text-muted-foreground">
        This server has no public address, so there is nothing to connect at the provider.
      </p>
    );
  }
  const pm = kind === "postmark";
  const inbound = pm ? (postmarkUrl(webhook_url, password ?? "") ?? webhook_url) : webhook_url;
  const events = pm ? (postmarkUrl(events_url, password ?? "") ?? events_url) : events_url;
  const how = HOW[kind] ?? {};

  return (
    <div className="space-y-4">
      {webhook_url && inbound && (
        <div className="space-y-1">
          <UrlRow label="Email-in address" url={inbound} copyLabel="Copy email-in address" />
          {how.inbound && <p className="text-xs text-muted-foreground">{how.inbound}</p>}
        </div>
      )}
      {events_url && events && (
        <div className="space-y-1">
          <UrlRow label="Events address" url={events} copyLabel="Copy events address" />
          {how.events && <p className="text-xs text-muted-foreground">{how.events}</p>}
        </div>
      )}
      {pm && !password && (
        <p className="text-xs text-warning">
          The addresses need your password: <code>https://postmark:PASSWORD@…</code>. It can&apos;t
          be shown again, so enter a new one in the email-in step if you lost it.
        </p>
      )}
      {pm && password && (
        <p className="text-xs text-muted-foreground">
          These contain your password. Copy them now: they can&apos;t be shown again.
        </p>
      )}
    </div>
  );
}
