"use client";

import { Building2 } from "lucide-react";
import Link from "next/link";
import { useState } from "react";
import { toast } from "sonner";

import { CompanyPicker } from "@/components/companies/company-picker";
import { Dialog } from "@/components/ui/overlay";
import { Button } from "@/components/ui/primitives";
import { FormError } from "@/components/workspace/list-shared";
import { useSetContactCompany } from "@/hooks/use-companies";
import { ApiError } from "@/lib/api/client";
import type { CompanyRef } from "@/lib/api/contacts-types";

/**
 * The customer's company (a link to its page) or, with no company, the organisation text.
 * Admins get a picker to set, change or clear the company: a linked contact's organisation is
 * the company's name, so it is changed through the company, never as free text.
 */
export function ContactCompany({
  contactId,
  company,
  organization,
  canEdit,
  disabled,
}: {
  contactId: string;
  company?: CompanyRef | null;
  organization?: string | null;
  canEdit: boolean;
  /** An erased customer can't belong to a company. */
  disabled?: boolean;
}) {
  const [open, setOpen] = useState(false);
  const [error, setError] = useState<string>();
  const set = useSetContactCompany(contactId);
  const editable = canEdit && !disabled;

  const change = (id: string | null) => {
    setError(undefined);
    set.mutate(id, {
      onSuccess: () => {
        toast.success(id ? "Company changed" : "Removed from company");
        setOpen(false);
      },
      onError: (e) =>
        setError(e instanceof ApiError ? e.userMessage : "Couldn’t change the company."),
    });
  };

  return (
    <>
      {company ? (
        <span className="inline-flex items-center gap-1.5">
          <Building2 className="size-3.5" aria-hidden />
          <Link
            href={`/companies/${encodeURIComponent(company.id)}`}
            className="hover:text-primary-ink hover:underline"
          >
            {company.name}
          </Link>
        </span>
      ) : organization ? (
        <span className="inline-flex items-center gap-1.5">
          <Building2 className="size-3.5" aria-hidden /> {organization}
        </span>
      ) : null}
      {editable && (
        <button
          type="button"
          onClick={() => {
            setError(undefined);
            setOpen(true);
          }}
          className="text-xs font-medium text-primary-ink hover:underline"
        >
          {company ? "Change company" : "Set company"}
        </button>
      )}
      <Dialog
        open={open}
        onClose={() => setOpen(false)}
        title={company ? "Change company" : "Set company"}
        description="The customer’s organisation then shows the company’s name."
      >
        {open && (
          <div className="space-y-3">
            <CompanyPicker
              exceptId={company?.id}
              disabled={set.isPending}
              onPick={(c) => change(c.id)}
            />
            <FormError message={error} />
            <div className="flex justify-between gap-2">
              {company ? (
                <Button variant="outline" loading={set.isPending} onClick={() => change(null)}>
                  Remove from {company.name}
                </Button>
              ) : (
                <span />
              )}
              <Button variant="ghost" onClick={() => setOpen(false)}>
                Cancel
              </Button>
            </div>
          </div>
        )}
      </Dialog>
    </>
  );
}
