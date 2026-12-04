"use client";

import { Building2, Search } from "lucide-react";
import { useId, useState } from "react";

import { Input } from "@/components/ui/primitives";
import { useCompanySearch } from "@/hooks/use-companies";
import { useDebounced } from "@/hooks/use-contacts";
import type { Company } from "@/lib/api/companies-types";

/**
 * Type to search companies, then pick one. Shows the first matches before anything is typed,
 * so a small workspace can pick without searching.
 */
export function CompanyPicker({
  onPick,
  label = "Search companies",
  autoFocus,
  disabled,
  exceptId,
}: {
  onPick: (c: Company) => void;
  label?: string;
  autoFocus?: boolean;
  disabled?: boolean;
  /** A company to leave out (the one the contact already has). */
  exceptId?: string | null;
}) {
  const [q, setQ] = useState("");
  const search = useDebounced(q, 250);
  const results = useCompanySearch(search);
  const listId = useId();
  const items = (results.data ?? []).filter((c) => c.id !== exceptId);

  return (
    <div className="space-y-2">
      <div className="relative">
        <Search
          aria-hidden
          className="pointer-events-none absolute top-1/2 left-3 size-4 -translate-y-1/2 text-subtle-foreground"
        />
        <Input
          type="search"
          aria-label={label}
          aria-controls={listId}
          placeholder="Search by company name"
          value={q}
          maxLength={200}
          disabled={disabled}
          // The picker opens on a click that asks for it, so the box takes focus.
          // eslint-disable-next-line jsx-a11y/no-autofocus
          autoFocus={autoFocus}
          onChange={(e) => setQ(e.target.value)}
          className="pl-9"
        />
      </div>
      <ul
        id={listId}
        aria-label="Companies"
        className="max-h-56 divide-y divide-border overflow-y-auto rounded-lg border border-border"
      >
        {results.isPending && <li className="px-3 py-2 text-sm text-muted-foreground">Loading…</li>}
        {results.isError && (
          <li className="px-3 py-2 text-sm text-danger">Couldn’t load companies.</li>
        )}
        {results.isSuccess && items.length === 0 && (
          <li className="px-3 py-2 text-sm text-muted-foreground">No company found.</li>
        )}
        {items.map((c) => (
          <li key={c.id}>
            <button
              type="button"
              disabled={disabled}
              onClick={() => onPick(c)}
              className="flex w-full items-center gap-2 px-3 py-2 text-left text-sm hover:bg-surface-2 focus-visible:bg-surface-2 focus-visible:outline-none disabled:opacity-50"
            >
              <Building2 className="size-4 flex-none text-muted-foreground" aria-hidden />
              <span className="min-w-0 flex-1 truncate font-medium">{c.name}</span>
              <span className="text-xs text-muted-foreground">
                {c.member_count} {c.member_count === 1 ? "member" : "members"}
              </span>
            </button>
          </li>
        ))}
      </ul>
    </div>
  );
}
