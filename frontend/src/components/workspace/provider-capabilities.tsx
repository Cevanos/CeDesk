"use client";

import { Check, X } from "lucide-react";

import type { ProviderOut, ProviderTestResult } from "@/lib/api/email-provider-types";
import { errorLabel } from "@/lib/email-provider";

const yes = (v: unknown) => v === true || v === "verified" || v === "success" || v === "pass";

function Tick({ ok, label }: { ok: boolean; label: string }) {
  return ok ? (
    <span className="inline-flex items-center gap-1 text-success">
      <Check className="size-3.5" aria-hidden /> {label}
    </span>
  ) : (
    <span className="inline-flex items-center gap-1 text-danger">
      <X className="size-3.5" aria-hidden /> {label}
    </span>
  );
}

/** What the last test learned about the provider, per kind. */
export function Capabilities({ provider }: { provider: ProviderOut }) {
  const c = provider.capabilities;
  if (!c) return null;
  const notes: React.ReactNode[] = [];

  if (provider.kind === "ses") {
    if (c.sandbox)
      notes.push(
        <p key="sb" className="rounded-lg bg-warning-soft p-2.5 text-warning">
          Sandbox: only sends to verified addresses. Ask AWS for production access.
        </p>,
      );
    if (c.max_24_hour_send != null)
      notes.push(
        <p key="q">
          Quota: {(c.sent_last_24_hours ?? 0).toLocaleString()} of{" "}
          {c.max_24_hour_send.toLocaleString()} today
          {c.max_send_rate != null ? ` · ${c.max_send_rate}/s` : ""}
        </p>,
      );
    const ids = Object.entries(c.identities ?? {});
    if (ids.length)
      notes.push(
        <table key="id" className="w-full text-left">
          <caption className="sr-only">Sending domains</caption>
          <thead className="text-muted-foreground">
            <tr>
              <th scope="col" className="py-1 pr-3 font-medium">
                Domain
              </th>
              <th scope="col" className="py-1 pr-3 font-medium">
                Verified
              </th>
              <th scope="col" className="py-1 pr-3 font-medium">
                DKIM
              </th>
              <th scope="col" className="py-1 font-medium">
                Mail from
              </th>
            </tr>
          </thead>
          <tbody>
            {ids.map(([domain, i]) => (
              <tr key={domain} className="border-t border-border">
                <td className="py-1 pr-3 font-mono">{domain}</td>
                <td className="py-1 pr-3">
                  <Tick ok={yes(i.verified)} label={yes(i.verified) ? "Yes" : "No"} />
                </td>
                <td className="py-1 pr-3">
                  {i.dkim == null ? (
                    "–"
                  ) : (
                    <Tick
                      ok={yes(i.dkim)}
                      label={String(
                        i.dkim === true ? "Verified" : i.dkim === false ? "Not verified" : i.dkim,
                      )}
                    />
                  )}
                </td>
                <td className="py-1">
                  {i.mail_from == null ? (
                    "–"
                  ) : (
                    <Tick
                      ok={yes(i.mail_from)}
                      label={String(
                        i.mail_from === true
                          ? "Verified"
                          : i.mail_from === false
                            ? "Not set"
                            : i.mail_from,
                      )}
                    />
                  )}
                </td>
              </tr>
            ))}
          </tbody>
        </table>,
      );
  }

  if (provider.kind === "zoho" && c.aliases_needed?.length)
    notes.push(
      <div key="al" className="rounded-lg bg-warning-soft p-2.5 text-warning">
        <p>
          These support addresses must be aliases of the mailbox in Zoho, or their emails are
          refused:
        </p>
        <ul className="mt-1 list-disc pl-5">
          {c.aliases_needed.map((a) => (
            <li key={a} className="font-mono">
              {a}
            </li>
          ))}
        </ul>
      </div>,
    );

  if (provider.kind === "mailgun") {
    if (c.sandbox)
      notes.push(
        <p key="sb" className="rounded-lg bg-warning-soft p-2.5 text-warning">
          Sandbox domain: only sends to authorized recipients.
        </p>,
      );
    if (c.domain_checked === false)
      notes.push(
        <p key="dc">The key can&apos;t read the domain; sending will show any problem.</p>,
      );
  }

  if (c.imap !== undefined && (provider.kind === "smtp" || provider.kind === "zoho"))
    notes.push(
      <p key="imap">
        Mailbox reading: <Tick ok={c.imap} label={c.imap ? "OK" : "failed"} />
      </p>,
    );

  if (!notes.length) return null;
  return <div className="space-y-2 text-xs">{notes}</div>;
}

/** The outcome of a test: a green "Connected" or a red box with the API's sentence. */
export function TestOutcome({ result }: { result: ProviderTestResult }) {
  return result.ok ? (
    <p
      role="status"
      className="inline-flex items-center gap-1.5 rounded-lg bg-success-soft px-3 py-2 text-sm font-medium text-success"
    >
      <Check className="size-4" aria-hidden /> Connected
    </p>
  ) : (
    <div
      role="alert"
      className="rounded-lg border border-danger/25 bg-danger-soft px-3 py-2 text-sm text-danger"
    >
      <p>{result.message || "The test failed."}</p>
      {result.code && (
        <p className="mt-0.5 text-[11px] opacity-80">
          {result.code}
          {errorLabel(result.code) !== result.code.replace(/_/g, " ")
            ? ` · ${errorLabel(result.code)}`
            : ""}
        </p>
      )}
    </div>
  );
}
