"use client";

import { Building2, Plus, Search } from "lucide-react";
import { useId, useState } from "react";

import { Input } from "@/components/ui/primitives";
import { useCompanySearch, useCreateCompany } from "@/hooks/use-companies";
import { useDebounced } from "@/hooks/use-contacts";
import { ApiError } from "@/lib/api/client";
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
  allowCreate,
}: {
  onPick: (c: Company) => void;
  label?: string;
  autoFocus?: boolean;
  disabled?: boolean;
  /** A company to leave out (the one the contact already has). */
  exceptId?: string | null;
  /** Offer Create "name" when no listed company has exactly that name. */
  allowCreate?: boolean;
}) {
  const [q, setQ] = useState("");
  const search = useDebounced(q, 250);
  const results = useCompanySearch(search);
  const listId = useId();
  const items = (results.data ?? []).filter((c) => c.id !== exceptId);
  const create = useCreateCompany();
  const [error, setError] = useState<string>();
  const typed = q.trim();
  // Offer Create only once the search for what is typed has finished, so a company that exists
  // is not offered as new. Only the first results are searched; the API answers 409 on a clash.
  const settled = typed === search.trim() && results.isSuccess && !results.isPlaceholderData;
  const canCreate =
    !!allowCreate &&
    !disabled &&
    typed.length > 0 &&
    settled &&
    !(results.data ?? []).some((c) => c.name.trim().toLowerCase() === typed.toLowerCase());

  const createAndPick = () => {
    setError(undefined);
    create.mutate(typed, {
      onSuccess: (c) => onPick(c),
      onError: (e) =>
        setError(e instanceof ApiError ? e.userMessage : "Couldn’t create the company."),
    });
  };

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
          onChange={(e) => {
            setQ(e.target.value);
            setError(undefined);
          }}
          // Enter in the box must not submit a surrounding form.
          onKeyDown={(e) => {
            if (e.key !== "Enter") return;
            e.preventDefault();
            if (canCreate && !create.isPending) createAndPick();
          }}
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
        {canCreate && (
          <li>
            <button
              type="button"
              disabled={create.isPending}
              onClick={createAndPick}
              className="flex w-full items-center gap-2 px-3 py-2 text-left text-sm font-medium text-primary-ink hover:bg-surface-2 focus-visible:bg-surface-2 focus-visible:outline-none disabled:opacity-50"
            >
              <Plus className="size-4 flex-none" aria-hidden />
              <span className="min-w-0 flex-1 truncate">Create “{typed}”</span>
            </button>
          </li>
        )}
      </ul>
      {error && (
        <p role="alert" className="text-sm text-danger">
          {error}
        </p>
      )}
    </div>
  );
}

/** An optional company for a form: the picker, or the chosen company with a way to clear it. */
export function CompanyField({
  value,
  onChange,
  label,
  disabled,
}: {
  value: Company | null;
  onChange: (c: Company | null) => void;
  label?: string;
  disabled?: boolean;
}) {
  if (value) {
    return (
      <div className="flex items-center gap-2 rounded-lg border border-border px-3 py-2 text-sm">
        <Building2 className="size-4 flex-none text-muted-foreground" aria-hidden />
        <span className="min-w-0 flex-1 truncate font-medium">{value.name}</span>
        <button
          type="button"
          disabled={disabled}
          onClick={() => onChange(null)}
          className="text-xs font-medium text-primary-ink hover:underline disabled:opacity-50"
        >
          Change
        </button>
      </div>
    );
  }
  return <CompanyPicker allowCreate label={label} disabled={disabled} onPick={onChange} />;
}
