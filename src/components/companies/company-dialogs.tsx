"use client";

import { useState } from "react";
import { toast } from "sonner";

import { Dialog } from "@/components/ui/overlay";
import { Badge, Button, Field, Input } from "@/components/ui/primitives";
import { FormError } from "@/components/workspace/list-shared";
import { useAddCompanyMembers, useCreateCompany, useRenameCompany } from "@/hooks/use-companies";
import { useContactSearch, useDebounced } from "@/hooks/use-contacts";
import { ApiError } from "@/lib/api/client";
import { COMPANY_MEMBERS_MAX, COMPANY_NAME_MAX, type Company } from "@/lib/api/companies-types";
import type { ContactRow } from "@/lib/api/contacts-types";

/** Whether `name` is a usable company name (1-200 characters once trimmed). */
export function nameProblem(name: string): string | undefined {
  const n = name.trim();
  if (!n) return "Enter a company name.";
  if (n.length > COMPANY_NAME_MAX) return `Use at most ${COMPANY_NAME_MAX} characters.`;
  return undefined;
}

/** Create a company (Admin). Shows the server's message for a duplicate name. */
export function NewCompanyDialog({
  open,
  onClose,
  onCreated,
}: {
  open: boolean;
  onClose: () => void;
  onCreated: (c: Company) => void;
}) {
  return (
    <Dialog
      open={open}
      onClose={onClose}
      title="New company"
      description="Group customers who work for the same organisation."
    >
      {open && <NewCompanyForm onClose={onClose} onCreated={onCreated} />}
    </Dialog>
  );
}

function NewCompanyForm({
  onClose,
  onCreated,
}: {
  onClose: () => void;
  onCreated: (c: Company) => void;
}) {
  const create = useCreateCompany();
  const [name, setName] = useState("");
  const [error, setError] = useState<string>();
  return (
    <form
      noValidate
      className="space-y-4"
      onSubmit={(e) => {
        e.preventDefault();
        const problem = nameProblem(name);
        if (problem) return setError(problem);
        setError(undefined);
        create.mutate(name.trim(), {
          onSuccess: (c) => {
            toast.success("Company created");
            onClose();
            onCreated(c);
          },
          onError: (err) =>
            setError(err instanceof ApiError ? err.userMessage : "Couldn’t create the company."),
        });
      }}
    >
      <Field label="Name" htmlFor="co-name">
        <Input
          id="co-name"
          value={name}
          maxLength={COMPANY_NAME_MAX}
          // The dialog opens to add one company, so the box takes focus.
          // eslint-disable-next-line jsx-a11y/no-autofocus
          autoFocus
          onChange={(e) => setName(e.target.value)}
        />
      </Field>
      <FormError message={error} />
      <div className="flex justify-end gap-2">
        <Button variant="ghost" onClick={onClose}>
          Cancel
        </Button>
        <Button type="submit" loading={create.isPending}>
          Create company
        </Button>
      </div>
    </form>
  );
}

/** The company's name as a heading with a pencil for Admins. */
export function CompanyNameEditor({ company, canEdit }: { company: Company; canEdit: boolean }) {
  const [editing, setEditing] = useState(false);
  const [draft, setDraft] = useState(company.name);
  const [error, setError] = useState<string>();
  const rename = useRenameCompany(company.id);

  if (!editing) {
    return (
      <>
        <h1 className="truncate text-2xl font-semibold tracking-tight">{company.name}</h1>
        {canEdit && (
          <Button
            variant="ghost"
            size="sm"
            onClick={() => {
              setDraft(company.name);
              setError(undefined);
              setEditing(true);
            }}
          >
            Rename
          </Button>
        )}
      </>
    );
  }
  return (
    <form
      className="flex flex-wrap items-start gap-2"
      noValidate
      onSubmit={(e) => {
        e.preventDefault();
        const next = draft.trim();
        const problem = nameProblem(draft);
        if (problem) return setError(problem);
        if (next === company.name) return setEditing(false);
        setError(undefined);
        rename.mutate(next, {
          onSuccess: () => {
            toast.success("Company renamed");
            setEditing(false);
          },
          onError: (err) =>
            setError(err instanceof ApiError ? err.userMessage : "Couldn’t rename the company."),
        });
      }}
    >
      <div className="space-y-1">
        <Input
          aria-label="Company name"
          value={draft}
          maxLength={COMPANY_NAME_MAX}
          // The pencil asked to edit, so the box takes focus.
          // eslint-disable-next-line jsx-a11y/no-autofocus
          autoFocus
          onChange={(e) => setDraft(e.target.value)}
          onKeyDown={(e) => e.key === "Escape" && setEditing(false)}
        />
        <FormError message={error} />
      </div>
      <Button type="submit" size="sm" loading={rename.isPending} className="mt-1">
        Save
      </Button>
      <Button
        type="button"
        size="sm"
        variant="ghost"
        className="mt-1"
        onClick={() => setEditing(false)}
      >
        Cancel
      </Button>
    </form>
  );
}

/** Pick up to 100 customers and link them to the company. */
export function AddMembersDialog({
  company,
  open,
  onClose,
}: {
  company: Company;
  open: boolean;
  onClose: () => void;
}) {
  return (
    <Dialog
      open={open}
      onClose={onClose}
      title={`Add contacts to ${company.name}`}
      description="A customer belongs to one company. Adding one that is in another company moves it here."
      className="sm:max-w-lg"
    >
      {open && <AddMembersForm company={company} onClose={onClose} />}
    </Dialog>
  );
}

function AddMembersForm({ company, onClose }: { company: Company; onClose: () => void }) {
  const [q, setQ] = useState("");
  const search = useDebounced(q, 250);
  const results = useContactSearch(search);
  const [picked, setPicked] = useState<Map<string, ContactRow>>(new Map());
  const [error, setError] = useState<string>();
  const add = useAddCompanyMembers(company.id);
  const full = picked.size >= COMPANY_MEMBERS_MAX;

  const toggle = (c: ContactRow) =>
    setPicked((prev) => {
      const next = new Map(prev);
      if (next.has(c.id)) next.delete(c.id);
      else if (next.size < COMPANY_MEMBERS_MAX) next.set(c.id, c);
      return next;
    });

  return (
    <div className="space-y-3">
      <Input
        type="search"
        aria-label="Search contacts"
        placeholder="Search name, email, phone or organization"
        value={q}
        // The dialog opens to pick customers, so the search box takes focus.
        // eslint-disable-next-line jsx-a11y/no-autofocus
        autoFocus
        onChange={(e) => setQ(e.target.value)}
      />
      <ul
        aria-label="Matching contacts"
        className="max-h-56 divide-y divide-border overflow-y-auto rounded-lg border border-border"
      >
        {search.trim().length < 2 && (
          <li className="px-3 py-2 text-sm text-muted-foreground">
            Type at least 2 characters to search.
          </li>
        )}
        {results.isSuccess && results.data.length === 0 && search.trim().length >= 2 && (
          <li className="px-3 py-2 text-sm text-muted-foreground">No contact found.</li>
        )}
        {search.trim().length >= 2 &&
          (results.data ?? []).map((c) => {
            const on = picked.has(c.id);
            const here = c.company_id === company.id;
            return (
              <li key={c.id}>
                <label className="flex cursor-pointer items-center gap-3 px-3 py-2 text-sm hover:bg-surface-2">
                  <input
                    type="checkbox"
                    checked={on || here}
                    disabled={here || (!on && full)}
                    onChange={() => toggle(c)}
                  />
                  <span className="min-w-0 flex-1">
                    <span className="block truncate font-medium">{c.name}</span>
                    <span className="block truncate text-xs text-muted-foreground">{c.email}</span>
                  </span>
                  {here ? (
                    <Badge>Already a member</Badge>
                  ) : c.company ? (
                    <Badge tone="warning" title="Adding moves this customer here">
                      In {c.company.name}
                    </Badge>
                  ) : null}
                </label>
              </li>
            );
          })}
      </ul>
      <p className="text-xs text-muted-foreground" aria-live="polite">
        {picked.size} selected
        {full ? ` (the most you can add at once is ${COMPANY_MEMBERS_MAX})` : ""}
      </p>
      <FormError message={error} />
      <div className="flex justify-end gap-2">
        <Button variant="ghost" onClick={onClose}>
          Cancel
        </Button>
        <Button
          disabled={picked.size === 0}
          loading={add.isPending}
          onClick={() => {
            setError(undefined);
            add.mutate([...picked.keys()], {
              onSuccess: (r) => {
                toast.success(`${r.linked} ${r.linked === 1 ? "contact" : "contacts"} added`);
                onClose();
              },
              onError: (err) =>
                setError(err instanceof ApiError ? err.userMessage : "Couldn’t add the contacts."),
            });
          }}
        >
          Add {picked.size || ""} {picked.size === 1 ? "contact" : "contacts"}
        </Button>
      </div>
    </div>
  );
}
