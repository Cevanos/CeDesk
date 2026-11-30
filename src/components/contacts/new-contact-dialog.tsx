"use client";

import Link from "next/link";
import { useRouter } from "next/navigation";
import { useState } from "react";
import { toast } from "sonner";

import { DatePicker } from "@/components/ui/date-picker";
import { Dialog } from "@/components/ui/overlay";
import { Button, Field, Input, Select, Textarea } from "@/components/ui/primitives";
import { FormError } from "@/components/workspace/list-shared";
import { useContactFields, useCreateContact } from "@/hooks/use-contacts";
import { ApiError } from "@/lib/api/client";
import type { Attributes, ContactFieldRef } from "@/lib/api/contacts-types";
import { attributeFromText, existingContactId, nameFromEmail } from "@/lib/contacts";
import { bind, fieldError, useFormik, yup } from "@/lib/forms";

/**
 * "New contact": add a customer without a ticket. Email is required (CeDesk finds every
 * customer by email); the name starts as the part of the address before @ until one is
 * typed. Nothing is sent to the customer.
 */
export function NewContactDialog({ open, onClose }: { open: boolean; onClose: () => void }) {
  return (
    <Dialog
      open={open}
      onClose={onClose}
      title="New contact"
      description="Add a customer without a ticket. Nothing is sent to them."
    >
      {open && <NewContactForm onClose={onClose} />}
    </Dialog>
  );
}

const EMAIL = /^[^\s@]+@[^\s@]+\.[^\s@]+$/;

function NewContactForm({ onClose }: { onClose: () => void }) {
  const router = useRouter();
  const create = useCreateContact();
  const fields = useContactFields().data ?? [];
  // The name follows the email until the agent types one.
  const [nameTouched, setNameTouched] = useState(false);
  const [attrs, setAttrs] = useState<Record<string, string | boolean>>({});
  const [existing, setExisting] = useState<string>();
  const [error, setError] = useState<string>();

  const form = useFormik({
    initialValues: { email: "", name: "", phone: "", organization: "", vip: false, note: "" },
    validationSchema: yup.object({
      email: yup
        .string()
        .trim()
        .required("Enter the customer's email.")
        .max(254, "Use at most 254 characters.")
        .matches(EMAIL, "Enter a valid email address."),
      name: yup.string().trim().required("Enter a name.").max(120, "Use at most 120 characters."),
      phone: yup.string().max(50, "Use at most 50 characters."),
      organization: yup.string().max(200, "Use at most 200 characters."),
      note: yup.string().max(5000, "Use at most 5,000 characters."),
    }),
    onSubmit: (v) => {
      setError(undefined);
      setExisting(undefined);
      const attributes: Attributes = {};
      for (const f of fields) {
        const raw = attrs[f.key];
        if (raw === undefined) continue;
        if (typeof raw === "boolean") {
          if (raw) attributes[f.key] = true;
          continue;
        }
        const value = attributeFromText(f.kind, raw);
        if (value === "invalid") {
          setError(`${f.label} must be a number.`);
          return;
        }
        if (value !== null) attributes[f.key] = value;
      }
      create.mutate(
        {
          email: v.email.trim(),
          name: v.name.trim(),
          ...(v.phone.trim() ? { phone: v.phone.trim() } : {}),
          ...(v.organization.trim() ? { organization: v.organization.trim() } : {}),
          vip: v.vip,
          attributes,
          ...(v.note.trim() ? { note: v.note.trim() } : {}),
        },
        {
          onSuccess: (c) => {
            toast.success("Contact added");
            onClose();
            router.push(`/customers/${encodeURIComponent(c.id)}`);
          },
          onError: (e) => {
            if (e instanceof ApiError && e.status === 409) {
              setExisting(existingContactId(e.details));
              setError("A customer with this email already exists.");
              return;
            }
            setError(e instanceof ApiError ? e.userMessage : "Couldn't add the contact.");
          },
        },
      );
    },
  });

  const emailBind = bind(form, "email");
  const nameBind = bind(form, "name");

  return (
    <form noValidate className="space-y-4" onSubmit={form.handleSubmit}>
      <Field label="Email" htmlFor="nc-email" error={fieldError(form, "email")}>
        <Input
          id="nc-email"
          type="email"
          autoComplete="off"
          maxLength={254}
          // The dialog opens to add one customer, so the first box takes focus.
          // eslint-disable-next-line jsx-a11y/no-autofocus
          autoFocus
          {...emailBind}
          onChange={(e) => {
            emailBind.onChange(e);
            if (!nameTouched) void form.setFieldValue("name", nameFromEmail(e.target.value));
          }}
        />
      </Field>
      <Field
        label="Name"
        htmlFor="nc-name"
        error={fieldError(form, "name")}
        hint={nameTouched ? undefined : "Taken from the email until you type one."}
      >
        <Input
          id="nc-name"
          maxLength={120}
          {...nameBind}
          onChange={(e) => {
            setNameTouched(true);
            nameBind.onChange(e);
          }}
        />
      </Field>
      <div className="grid gap-4 sm:grid-cols-2">
        <Field label="Phone (optional)" htmlFor="nc-phone" error={fieldError(form, "phone")}>
          <Input id="nc-phone" type="tel" maxLength={50} {...bind(form, "phone")} />
        </Field>
        <Field
          label="Organization (optional)"
          htmlFor="nc-org"
          error={fieldError(form, "organization")}
        >
          <Input id="nc-org" maxLength={200} {...bind(form, "organization")} />
        </Field>
      </div>
      {fields.map((f) => (
        <AttributeInput
          key={f.key}
          field={f}
          value={attrs[f.key]}
          onChange={(v) => setAttrs((a) => ({ ...a, [f.key]: v }))}
        />
      ))}
      <Field
        label="Note (optional)"
        htmlFor="nc-note"
        error={fieldError(form, "note")}
        hint="Private: customers never see it."
      >
        <Textarea id="nc-note" rows={3} maxLength={5000} {...bind(form, "note")} />
      </Field>
      <label className="flex items-center gap-2 text-sm">
        <input
          type="checkbox"
          className="size-4 accent-primary"
          name="vip"
          checked={form.values.vip}
          onChange={form.handleChange}
        />
        VIP customer
      </label>
      {error && (
        <div>
          <FormError message={error} />
          {existing && (
            <Link
              href={`/customers/${encodeURIComponent(existing)}`}
              className="mt-1 inline-block text-sm font-medium text-primary underline"
              onClick={onClose}
            >
              Open customer
            </Link>
          )}
        </div>
      )}
      <div className="flex justify-end gap-2">
        <Button type="button" variant="ghost" onClick={onClose}>
          Cancel
        </Button>
        <Button type="submit" loading={create.isPending}>
          Add contact
        </Button>
      </div>
    </form>
  );
}

function AttributeInput({
  field,
  value,
  onChange,
}: {
  field: ContactFieldRef;
  value: string | boolean | undefined;
  onChange: (v: string | boolean) => void;
}) {
  const id = `nc-attr-${field.key}`;
  if (field.kind === "checkbox") {
    return (
      <label className="flex items-center gap-2 text-sm">
        <input
          id={id}
          type="checkbox"
          className="size-4 accent-primary"
          checked={value === true}
          onChange={(e) => onChange(e.target.checked)}
        />
        {field.label}
      </label>
    );
  }
  const text = typeof value === "string" ? value : "";
  return (
    <Field label={`${field.label} (optional)`} htmlFor={id}>
      {field.kind === "select" ? (
        <Select id={id} value={text} onChange={(e) => onChange(e.target.value)}>
          <option value="">—</option>
          {(field.options ?? []).map((o) => (
            <option key={o} value={o}>
              {o}
            </option>
          ))}
        </Select>
      ) : field.kind === "date" ? (
        <DatePicker id={id} value={text} onChange={(v) => onChange(v)} />
      ) : (
        <Input
          id={id}
          type={field.kind === "number" ? "number" : "text"}
          maxLength={2000}
          value={text}
          onChange={(e) => onChange(e.target.value)}
        />
      )}
    </Field>
  );
}
