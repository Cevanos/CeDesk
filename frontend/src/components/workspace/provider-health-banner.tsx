"use client";

import { TriangleAlert } from "lucide-react";
import Link from "next/link";

import { useCurrentUser } from "@/hooks/use-auth";
import { useProviderCatalog, useProviders } from "@/hooks/use-workspace";
import { providersInError } from "@/lib/email-provider";

/**
 * Admins only: a line when an email provider has `status: error`, linking to it.
 * Silent when the server has providers off.
 */
export function ProviderHealthBanner({ className }: { className?: string }) {
  const { perms } = useCurrentUser();
  const catalog = useProviderCatalog(perms.manageSettings);
  const list = useProviders(perms.manageSettings && catalog.available === true);
  if (!perms.manageSettings || catalog.available !== true) return null;
  const bad = providersInError(list.data);
  if (!bad.length) return null;
  return (
    <ul className={className}>
      {bad.map((p) => (
        <li
          key={p.id}
          role="alert"
          className="flex flex-wrap items-center justify-center gap-2 bg-danger-soft px-4 py-2 text-center text-[13px] font-medium text-danger"
        >
          <TriangleAlert className="size-4 flex-none" aria-hidden />
          <span>
            {p.name} needs attention{p.status_message ? `: ${p.status_message}` : ""}
          </span>
          <Link
            href={`/settings/email?tab=providers&provider=${p.id}`}
            className="underline underline-offset-2"
          >
            Open provider
          </Link>
        </li>
      ))}
    </ul>
  );
}
