"use client";

import { Building2, Search, UserPlus } from "lucide-react";
import { useEffect, useState, type ChangeEvent, type FocusEvent } from "react";

import { CompanyField } from "@/components/companies/company-picker";
import { Button, Field, Input } from "@/components/ui/primitives";
import { useContactSearch, useDebounced } from "@/hooks/use-contacts";
import type { Company } from "@/lib/api/companies-types";
import type { ContactRow } from "@/lib/api/contacts-types";
import { bind, fieldError } from "@/lib/forms";

const NAME_MAX = 120;

type CustomerForm = {
  values: { name: string; email: string };
  errors: unknown;
  touched: unknown;
  submitCount: number;
  handleChange: (e: ChangeEvent<unknown>) => void;
  handleBlur: (e: FocusEvent<unknown>) => void;
  setFieldValue: (f: string, v: unknown, validate?: boolean) => unknown;
  setFieldTouched: (f: string, t?: boolean, validate?: boolean) => unknown;
};

/** The customer a typed email already belongs to (`email` or `other_emails`). */
export function ownerOfEmail(rows: ContactRow[] | undefined, email: string) {
  const e = email.trim().toLowerCase();
  if (!e) return undefined;
  return rows?.find(
    (c) => c.email.toLowerCase() === e || (c.other_emails ?? []).some((o) => o.toLowerCase() === e),
  );
}

/**
 * Step "The customer": search the customers (default), the picked customer, or a new one.
 * The ticket request stays `contact: { name, email, company_id? }`, so the chosen customer is
 * written into the form's `name` and `email`.
 */
export function CustomerStep({
  form,
  company,
  onCompanyChange,
}: {
  form: CustomerForm;
  company: Company | null;
  onCompanyChange: (c: Company | null) => void;
}) {
  const [mode, setMode] = useState<"search" | "picked" | "new">("search");
  const [picked, setPicked] = useState<ContactRow | null>(null);
  const [q, setQ] = useState("");

  const reset = () => {
    void form.setFieldValue("name", "", false);
    void form.setFieldValue("email", "", false);
    void form.setFieldTouched("name", false, false);
    void form.setFieldTouched("email", false, false);
    onCompanyChange(null);
    setPicked(null);
  };
  const backToSearch = () => {
    reset();
    setMode("search");
  };
  const pick = (c: ContactRow) => {
    onCompanyChange(null);
    void form.setFieldValue("name", (c.name || c.email).slice(0, NAME_MAX), false);
    void form.setFieldValue("email", c.email, false);
    void form.setFieldTouched("name", false, false);
    void form.setFieldTouched("email", false, false);
    setPicked(c);
    setMode("picked");
  };
  const startNew = () => {
    onCompanyChange(null);
    const text = q.trim();
    const isEmail = text.includes("@");
    void form.setFieldValue("name", isEmail ? "" : text.slice(0, NAME_MAX), false);
    void form.setFieldValue("email", isEmail ? text : "", false);
    setPicked(null);
    setMode("new");
  };

  if (mode === "picked" && picked) {
    const nameError = fieldError(form, "name");
    const emailError = fieldError(form, "email");
    return (
      <div className="space-y-3">
        <div className="flex items-start gap-3 rounded-lg border border-border px-3 py-2.5">
          <div className="min-w-0 flex-1 text-sm">
            <p className="truncate font-medium">{form.values.name}</p>
            <p className="truncate text-muted-foreground">{picked.email}</p>
            {picked.company && (
              <p className="mt-0.5 inline-flex items-center gap-1.5 text-xs text-muted-foreground">
                <Building2 className="size-3.5" aria-hidden /> {picked.company.name}
              </p>
            )}
          </div>
          <Button type="button" variant="ghost" size="sm" onClick={backToSearch}>
            Change
          </Button>
        </div>
        {(nameError || emailError) && (
          <p role="alert" className="text-sm text-danger">
            {nameError ?? emailError}
          </p>
        )}
        {!picked.company && (
          <div className="space-y-1.5">
            <p className="text-[13px] font-medium text-foreground-2">Company (optional)</p>
            <CompanyField value={company} onChange={onCompanyChange} />
          </div>
        )}
      </div>
    );
  }

  if (mode === "new") {
    return (
      <NewCustomer
        form={form}
        company={company}
        onCompanyChange={onCompanyChange}
        onBack={backToSearch}
        onUseExisting={pick}
      />
    );
  }

  return (
    <SearchCustomer
      q={q}
      setQ={setQ}
      onPick={pick}
      onNew={startNew}
      error={
        form.submitCount > 0 && !form.values.email
          ? "Choose a customer or add a new one."
          : undefined
      }
    />
  );
}

function SearchCustomer({
  q,
  setQ,
  onPick,
  onNew,
  error,
}: {
  q: string;
  setQ: (q: string) => void;
  onPick: (c: ContactRow) => void;
  onNew: () => void;
  error?: string;
}) {
  const search = useDebounced(q, 250);
  const results = useContactSearch(search);
  const active = q.trim().length >= 2;
  return (
    <div className="space-y-3">
      <div className="relative">
        <Search
          aria-hidden
          className="pointer-events-none absolute top-1/2 left-3 size-4 -translate-y-1/2 text-subtle-foreground"
        />
        <Input
          type="search"
          aria-label="Search customers"
          placeholder="Search by name or email"
          autoComplete="off"
          value={q}
          maxLength={200}
          onChange={(e) => setQ(e.target.value)}
          // Enter searches; it must not submit the ticket.
          onKeyDown={(e) => {
            if (e.key === "Enter") e.preventDefault();
          }}
          className="pl-9"
        />
      </div>
      {active && (
        <ul
          aria-label="Customers"
          className="max-h-64 divide-y divide-border overflow-y-auto rounded-lg border border-border"
        >
          {results.isPending && (
            <li className="px-3 py-2 text-sm text-muted-foreground">Searching…</li>
          )}
          {results.isError && (
            <li className="px-3 py-2 text-sm text-danger">Couldn’t search customers.</li>
          )}
          {results.isSuccess && results.data.length === 0 && (
            <li className="px-3 py-2 text-sm text-muted-foreground">No customer found.</li>
          )}
          {results.data?.map((c) => (
            <li key={c.id}>
              <button
                type="button"
                onClick={() => onPick(c)}
                className="flex w-full flex-col items-start gap-0.5 px-3 py-2 text-left text-sm hover:bg-surface-2 focus-visible:bg-surface-2 focus-visible:outline-none"
              >
                <span className="font-medium">{c.name || c.email}</span>
                <span className="text-xs text-muted-foreground">
                  {c.email}
                  {c.company ? ` · ${c.company.name}` : ""}
                </span>
              </button>
            </li>
          ))}
        </ul>
      )}
      {error && (
        <p role="alert" className="text-sm text-danger">
          {error}
        </p>
      )}
      <Button type="button" variant="outline" onClick={onNew}>
        <UserPlus className="size-4" /> Add new customer
      </Button>
    </div>
  );
}

function NewCustomer({
  form,
  company,
  onCompanyChange,
  onBack,
  onUseExisting,
}: {
  form: CustomerForm;
  company: Company | null;
  onCompanyChange: (c: Company | null) => void;
  onBack: () => void;
  onUseExisting: (c: ContactRow) => void;
}) {
  const typed = useDebounced(form.values.email.trim(), 300);
  const lookup = useContactSearch(typed.includes("@") ? typed : "");
  const owner = ownerOfEmail(lookup.data, form.values.email);
  const ownerHasCompany = !!owner?.company;
  // The field is hidden for a customer who has a company, so nothing chosen earlier is sent.
  useEffect(() => {
    if (ownerHasCompany) onCompanyChange(null);
  }, [ownerHasCompany, onCompanyChange]);
  return (
    <div className="space-y-4">
      <div className="grid gap-4 sm:grid-cols-2">
        <Field label="Name" htmlFor="name" error={fieldError(form, "name")}>
          <Input
            id="name"
            autoComplete="off"
            maxLength={NAME_MAX}
            placeholder="Asha Verma"
            {...bind(form, "name")}
          />
        </Field>
        <Field label="Email" htmlFor="email" error={fieldError(form, "email")}>
          <Input
            id="email"
            type="email"
            autoComplete="off"
            placeholder="asha@example.com"
            {...bind(form, "email")}
          />
        </Field>
      </div>
      {owner && (
        <div className="flex flex-wrap items-center gap-2 rounded-lg bg-surface-2 px-3 py-2.5 text-sm">
          <span className="min-w-0 flex-1">
            This email already belongs to <strong>{owner.name || owner.email}</strong>.
          </span>
          <Button type="button" size="sm" variant="outline" onClick={() => onUseExisting(owner)}>
            Use this customer
          </Button>
        </div>
      )}
      {/* A customer who has a company keeps it; otherwise the field stays visible. */}
      {!owner?.company && (
        <div className="space-y-1.5">
          <p className="text-[13px] font-medium text-foreground-2">Company (optional)</p>
          <CompanyField value={company} onChange={onCompanyChange} />
        </div>
      )}
      <Button type="button" variant="ghost" size="sm" onClick={onBack}>
        Back to search
      </Button>
    </div>
  );
}
