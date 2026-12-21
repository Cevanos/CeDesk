"use client";

import { Pencil, Plus, Trash2 } from "lucide-react";
import { useState } from "react";
import { toast } from "sonner";

import { Badge, Button, Card, Field, Input, Skeleton } from "@/components/ui/primitives";
import { Switch } from "@/components/ui/switch";
import { useCanManageAi } from "@/hooks/ai/feature";
import {
  useCreateIntent,
  useDeleteIntent,
  useTriageIntents,
  useUpdateIntent,
} from "@/hooks/ai/triage";
import { aiError } from "@/lib/ai";
import type { TriageIntent } from "@/lib/api/triage-types";
import { INTENT_KEY } from "@/lib/triage";

const MAX_INTENTS = 100;

interface Draft {
  key: string;
  label: string;
  description: string;
  category: string;
  /** Comma separated keys such as `order_id, invoice_number`. */
  needs?: string;
}
const EMPTY: Draft = { key: "", label: "", description: "", category: "", needs: "" };

/** `Order ID, invoice_number` → ["order_id", "invoice_number"] (at most 10). */
export const parseNeeds = (text: string): string[] =>
  text
    .split(",")
    .map((x) =>
      x
        .trim()
        .toLowerCase()
        .replace(/[^a-z0-9]+/g, "_")
        .replace(/^_+|_+$/g, ""),
    )
    .filter(Boolean);

/** The message for a draft, or null when it is fine to send. Mirrors the server's rules. */
export function intentProblem(d: Draft, editing: boolean): string | null {
  if (!editing && !INTENT_KEY.test(d.key)) {
    return "The key is 2 to 40 characters: lowercase letters, numbers and _ (e.g. refund_request).";
  }
  const label = d.label.trim();
  if (label.length < 1 || label.length > 60) return "The label is 1 to 60 characters.";
  if (d.description.length > 300) return "The description is at most 300 characters.";
  if (parseNeeds(d.needs ?? "").length > 10) return "A request can need at most 10 items.";
  return null;
}

export function TriageIntentsCard() {
  const manage = useCanManageAi();
  const q = useTriageIntents();
  const [adding, setAdding] = useState(false);
  const items = q.data ?? [];

  return (
    <Card className="p-5">
      <div className="mb-3 flex flex-wrap items-center gap-2">
        <div className="min-w-0 flex-1">
          <h3 className="text-sm font-semibold">Intents</h3>
          <p className="text-xs text-muted-foreground">
            What your customers want, in your words. The AI picks one for each ticket.
          </p>
        </div>
        {manage && !adding && (
          <Button
            size="sm"
            variant="outline"
            disabled={items.length >= MAX_INTENTS}
            onClick={() => setAdding(true)}
          >
            <Plus className="size-3.5" aria-hidden /> Add intent
          </Button>
        )}
      </div>
      {adding && <IntentForm onDone={() => setAdding(false)} />}
      {q.isPending ? (
        <Skeleton className="h-24" />
      ) : q.isError ? (
        <p role="alert" className="text-sm text-danger">
          {aiError(q.error)}
        </p>
      ) : items.length === 0 ? (
        <p className="text-sm text-muted-foreground">No intents yet.</p>
      ) : (
        <ul className="divide-y divide-border">
          {items.map((i) => (
            <IntentRow key={i.id} intent={i} canEdit={manage} />
          ))}
        </ul>
      )}
      {items.length >= MAX_INTENTS && (
        <p className="mt-2 text-xs text-muted-foreground">
          You have {MAX_INTENTS} intents, the most there can be.
        </p>
      )}
    </Card>
  );
}

function IntentRow({ intent, canEdit }: { intent: TriageIntent; canEdit: boolean }) {
  const [editing, setEditing] = useState(false);
  const update = useUpdateIntent();
  const del = useDeleteIntent();

  if (editing) {
    return (
      <li className="py-3">
        <IntentForm intent={intent} onDone={() => setEditing(false)} />
      </li>
    );
  }
  return (
    <li className="flex flex-wrap items-center gap-3 py-2.5">
      <div className="min-w-0 flex-1">
        <p className="flex flex-wrap items-center gap-2 text-sm font-medium">
          {intent.label}
          <code className="rounded bg-surface-2 px-1.5 py-0.5 text-[11px] font-normal">
            {intent.key}
          </code>
          {intent.category && <Badge tone="primary">{intent.category}</Badge>}
          {!intent.active && <Badge>Inactive</Badge>}
        </p>
        {intent.description && (
          <p className="text-xs text-muted-foreground">{intent.description}</p>
        )}
        {intent.required_info?.length ? (
          <p className="text-xs text-muted-foreground">Needs: {intent.required_info.join(", ")}</p>
        ) : null}
      </div>
      {canEdit && (
        <div className="flex items-center gap-2">
          <Switch
            label={`${intent.label} active`}
            checked={intent.active}
            disabled={update.isPending}
            onChange={(active) =>
              update.mutate({ id: intent.id, active }, { onError: (e) => toast.error(aiError(e)) })
            }
          />
          <Button
            size="icon"
            variant="ghost"
            aria-label={`Edit ${intent.label}`}
            onClick={() => setEditing(true)}
          >
            <Pencil className="size-4" aria-hidden />
          </Button>
          <Button
            size="icon"
            variant="ghost"
            aria-label={`Delete ${intent.label}`}
            loading={del.isPending}
            onClick={() =>
              del.mutate(intent.id, {
                onSuccess: (r) =>
                  r.deleted
                    ? toast.success("Intent deleted")
                    : toast.message("Made inactive because tickets use it"),
                onError: (e) => toast.error(aiError(e)),
              })
            }
          >
            <Trash2 className="size-4" aria-hidden />
          </Button>
        </div>
      )}
    </li>
  );
}

function IntentForm({ intent, onDone }: { intent?: TriageIntent; onDone: () => void }) {
  const create = useCreateIntent();
  const update = useUpdateIntent();
  const [d, setD] = useState<Draft>(
    intent
      ? {
          key: intent.key,
          label: intent.label,
          description: intent.description ?? "",
          category: intent.category ?? "",
          needs: (intent.required_info ?? []).join(", "),
        }
      : EMPTY,
  );
  const [err, setErr] = useState<string | null>(null);
  const set = (k: keyof Draft, v: string) => setD((s) => ({ ...s, [k]: v }));
  const pending = create.isPending || update.isPending;

  const submit = (e: React.FormEvent) => {
    e.preventDefault();
    const bad = intentProblem(d, !!intent);
    if (bad) return setErr(bad);
    setErr(null);
    const body = {
      label: d.label.trim(),
      description: d.description.trim(),
      category: d.category.trim() || null,
      required_info: parseNeeds(d.needs ?? ""),
    };
    const opts = {
      onSuccess: () => {
        toast.success(intent ? "Intent saved" : "Intent added");
        onDone();
      },
      // 409: that key is taken, or there are already 100 intents.
      onError: (x: unknown) => setErr(aiError(x)),
    };
    if (intent) update.mutate({ id: intent.id, ...body }, opts);
    else create.mutate({ key: d.key, ...body }, opts);
  };

  return (
    <form
      noValidate
      onSubmit={submit}
      aria-label={intent ? `Edit ${intent.label}` : "New intent"}
      className="mb-3 grid gap-3 rounded-lg border border-border p-3 sm:grid-cols-2"
    >
      <Field
        label="Key"
        htmlFor="intent-key"
        hint="Lowercase, e.g. refund_request. Can't change later."
      >
        <Input
          id="intent-key"
          value={d.key}
          disabled={!!intent}
          maxLength={40}
          onChange={(e) => set("key", e.target.value)}
        />
      </Field>
      <Field label="Label" htmlFor="intent-label">
        <Input
          id="intent-label"
          value={d.label}
          maxLength={60}
          onChange={(e) => set("label", e.target.value)}
        />
      </Field>
      <Field label="Description" htmlFor="intent-description" className="sm:col-span-2">
        <Input
          id="intent-description"
          value={d.description}
          maxLength={300}
          onChange={(e) => set("description", e.target.value)}
        />
      </Field>
      <Field label="Category (optional)" htmlFor="intent-category">
        <Input
          id="intent-category"
          value={d.category}
          onChange={(e) => set("category", e.target.value)}
        />
      </Field>
      <Field
        label="Needs (optional)"
        htmlFor="intent-needs"
        hint="What the customer must tell us, e.g. order_id, invoice_number. Drives the checklist and AI reply drafts."
      >
        <Input
          id="intent-needs"
          value={d.needs ?? ""}
          placeholder="order_id, invoice_number"
          onChange={(e) => set("needs", e.target.value)}
        />
      </Field>
      <div className="flex items-end gap-2 sm:col-span-2">
        <Button type="submit" size="sm" loading={pending}>
          {intent ? "Save" : "Add"}
        </Button>
        <Button type="button" size="sm" variant="ghost" onClick={onDone}>
          Cancel
        </Button>
        {err && (
          <p role="alert" className="text-xs text-danger">
            {err}
          </p>
        )}
      </div>
    </form>
  );
}
