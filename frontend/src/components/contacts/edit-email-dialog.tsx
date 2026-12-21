"use client";

import Link from "next/link";
import { useState } from "react";
import { toast } from "sonner";

import { Dialog } from "@/components/ui/overlay";
import { Button, Field, Input } from "@/components/ui/primitives";
import { FormError } from "@/components/workspace/list-shared";
import { useChangeEmail } from "@/hooks/use-contacts";
import { ApiError } from "@/lib/api/client";
import { existingContactId } from "@/lib/contacts";

type Why = "changed" | "wrong";

const OPTIONS: { value: Why; title: string; hint: string }[] = [
  {
    value: "changed",
    title: "Customer changed their address",
    hint: "The old address stays on this customer.",
  },
  {
    value: "wrong",
    title: "The old address was wrong",
    hint: "It is removed, and rating links already sent stop working.",
  },
];

/** Change a customer's email. The reason decides whether the old address is kept. */
export function EditEmailDialog({
  contactId,
  currentEmail,
  open,
  onClose,
  onMerge,
  onReload,
}: {
  contactId: string;
  currentEmail: string;
  open: boolean;
  onClose: () => void;
  /** Another customer has the address: open the merge dialog searching for it. */
  onMerge: (email: string) => void;
  /** Someone else changed the customer just now. */
  onReload: () => void;
}) {
  return (
    <Dialog
      open={open}
      onClose={onClose}
      title="Edit email"
      description="Change the address this customer is found by."
    >
      {open && (
        <EditEmailForm
          contactId={contactId}
          currentEmail={currentEmail}
          onClose={onClose}
          onMerge={onMerge}
          onReload={onReload}
        />
      )}
    </Dialog>
  );
}

function EditEmailForm({
  contactId,
  currentEmail,
  onClose,
  onMerge,
  onReload,
}: {
  contactId: string;
  currentEmail: string;
  onClose: () => void;
  onMerge: (email: string) => void;
  onReload: () => void;
}) {
  const change = useChangeEmail(contactId);
  const [email, setEmail] = useState(currentEmail);
  const [why, setWhy] = useState<Why | null>(null);
  const [fieldErr, setFieldErr] = useState<string>();
  const [error, setError] = useState<string>();
  const [taken, setTaken] = useState<string>();
  const [stale, setStale] = useState(false);

  const trimmed = email.trim();
  const canSave = trimmed.toLowerCase() !== currentEmail.toLowerCase() && why !== null;

  const submit = () => {
    if (!canSave || !why) return;
    setFieldErr(undefined);
    setError(undefined);
    setTaken(undefined);
    setStale(false);
    change.mutate(
      { email: trimmed, keep_old_address: why === "changed" },
      {
        onSuccess: () => {
          toast.success("Email changed");
          onClose();
        },
        onError: (e) => {
          if (!(e instanceof ApiError)) return setError("Something went wrong.");
          if (e.status === 422) return setFieldErr(e.message || "Enter a valid email address.");
          if (e.status === 409) {
            const other = existingContactId(e.details);
            setError(e.message || "Another customer has this address.");
            if (other) setTaken(other);
            else setStale(true);
            return;
          }
          setError(e.message || e.userMessage);
        },
      },
    );
  };

  return (
    <form
      noValidate
      className="space-y-4"
      onSubmit={(e) => {
        e.preventDefault();
        submit();
      }}
    >
      <Field label="New email" htmlFor="ee-email" error={fieldErr}>
        <Input
          id="ee-email"
          type="email"
          autoComplete="off"
          minLength={3}
          maxLength={254}
          value={email}
          onChange={(e) => setEmail(e.target.value)}
          // The dialog opens to change this one box, so it takes focus.
          // eslint-disable-next-line jsx-a11y/no-autofocus
          autoFocus
        />
      </Field>

      <fieldset className="space-y-2">
        <legend className="mb-1 text-[13px] font-medium text-foreground-2">
          Why is it changing?
        </legend>
        {OPTIONS.map((o) => (
          <div
            key={o.value}
            className="flex items-start gap-2 rounded-lg border border-border px-3 py-2 text-sm has-[:checked]:border-primary"
          >
            <input
              id={`ee-${o.value}`}
              type="radio"
              name="why"
              className="mt-1 size-4 accent-primary"
              checked={why === o.value}
              onChange={() => setWhy(o.value)}
            />
            <label htmlFor={`ee-${o.value}`} className="cursor-pointer">
              <span className="block font-medium">{o.title}</span>
              <span className="block text-xs text-muted-foreground">{o.hint}</span>
            </label>
          </div>
        ))}
      </fieldset>

      {error && (
        <div className="space-y-1">
          <FormError message={error} />
          {taken && (
            <div className="flex flex-wrap items-center gap-3 text-sm">
              <Link
                href={`/customers/${encodeURIComponent(taken)}`}
                className="font-medium text-primary underline"
                onClick={onClose}
              >
                Open that customer
              </Link>
              <button
                type="button"
                className="font-medium text-primary underline"
                onClick={() => onMerge(trimmed)}
              >
                Merge it into this customer
              </button>
            </div>
          )}
          {stale && (
            <button
              type="button"
              className="text-sm font-medium text-primary underline"
              onClick={onReload}
            >
              Reload customer
            </button>
          )}
        </div>
      )}

      <p className="text-xs text-muted-foreground">The customer is signed out of the portal.</p>
      <div className="flex justify-end gap-2">
        <Button type="button" variant="ghost" onClick={onClose}>
          Cancel
        </Button>
        <Button type="submit" disabled={!canSave} loading={change.isPending}>
          Save
        </Button>
      </div>
    </form>
  );
}
