"use client";

import { useState } from "react";

import { Button, Field, Input } from "@/components/ui/primitives";
import { FormError } from "@/components/workspace/list-shared";
import { useImportOAuthSources, useStartImportOAuth } from "@/hooks/use-workspace";
import { ApiError } from "@/lib/api/client";
import { OAUTH_SOURCES } from "@/lib/import-oauth";

/** Whether `source` can be connected with sign-in on this server. */
export function useOAuthAvailable(source: string): boolean {
  const q = useImportOAuthSources();
  return (
    (OAUTH_SOURCES as readonly string[]).includes(source) &&
    !!q.data?.find((s) => s.source === source)?.available
  );
}

/** "Connect with {label}": sends the browser to the vendor, which sends it back to /settings/imports. */
export function OAuthConnect({
  source,
  label,
  askOrg = false,
  askArchived = false,
}: {
  source: string;
  label: string;
  /** Zoho, after `pick_org`. */
  askOrg?: boolean;
  /** Zoho: offer "include archived tickets". */
  askArchived?: boolean;
}) {
  const start = useStartImportOAuth();
  const [orgId, setOrgId] = useState("");
  const [archived, setArchived] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const orgMissing = askOrg && !orgId.trim();

  const go = () => {
    setError(null);
    const settings: Record<string, string | boolean> = {};
    if (source === "zoho") {
      if (askOrg) settings.org_id = orgId.trim();
      if (archived) settings.include_archived = true;
    }
    start.mutate(
      { source, settings },
      {
        onSuccess: (url) => window.location.assign(url),
        onError: (e) =>
          setError(e instanceof ApiError ? e.userMessage : "Couldn't start the sign-in."),
      },
    );
  };

  return (
    <div className="space-y-3">
      {askOrg && (
        <Field
          label="Organisation id"
          htmlFor="imp-oauth-org"
          hint="From your Zoho Desk admin. Digits only."
        >
          <Input
            id="imp-oauth-org"
            inputMode="numeric"
            value={orgId}
            onChange={(e) => setOrgId(e.target.value.replace(/\D/g, ""))}
          />
        </Field>
      )}
      {askArchived && (
        <label className="flex items-center gap-2 text-sm">
          <input
            type="checkbox"
            checked={archived}
            onChange={(e) => setArchived(e.target.checked)}
          />
          Include archived tickets
        </label>
      )}
      <FormError message={error ?? undefined} />
      <Button onClick={go} loading={start.isPending} disabled={orgMissing}>
        Connect with {label}
      </Button>
      <p className="text-xs text-muted-foreground">
        You&apos;ll sign in to {label} and approve read-only access. CeDesk never sees your
        password.
      </p>
    </div>
  );
}

/** Access ended: sign in again to the same account; the connection keeps its id. */
export function ReconnectButton({
  source,
  label,
  connectionId,
}: {
  source: string;
  label: string;
  connectionId: string;
}) {
  const available = useOAuthAvailable(source);
  const start = useStartImportOAuth();
  const [error, setError] = useState<string | null>(null);
  if (!available) return null;
  return (
    <div className="space-y-2">
      <FormError message={error ?? undefined} />
      <Button
        variant="outline"
        loading={start.isPending}
        onClick={() => {
          setError(null);
          start.mutate(
            { source, connection_id: connectionId },
            {
              onSuccess: (url) => window.location.assign(url),
              onError: (e) =>
                setError(
                  e instanceof ApiError
                    ? e.status === 409
                      ? "This connection was closed. Start a new import instead."
                      : e.userMessage
                    : "Couldn't start the sign-in.",
                ),
            },
          );
        }}
      >
        Reconnect {label}
      </Button>
    </div>
  );
}
