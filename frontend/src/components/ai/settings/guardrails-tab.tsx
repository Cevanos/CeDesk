"use client";

import { ShieldCheck } from "lucide-react";
import { useState } from "react";
import { toast } from "sonner";

import { ErrorLine, ManageNote, ToggleRow } from "@/components/ai/settings/shared";
import { Button, Card, Field, Input, Skeleton } from "@/components/ui/primitives";
import { SectionHeader } from "@/components/ui/section";
import { Switch } from "@/components/ui/switch";
import { TagInput } from "@/components/ui/tag-input";
import { useCanManageAi } from "@/hooks/ai/feature";
import { useAiGuardrails, useSaveGuardrails } from "@/hooks/ai/settings";
import { aiError } from "@/lib/ai";
import type { AiGuardrails } from "@/lib/api/ai-types";

export function GuardrailsTab() {
  const q = useAiGuardrails();
  return (
    <section aria-label="Guardrails">
      <SectionHeader
        icon={ShieldCheck}
        title="Guardrails"
        description="Rules the AI always follows, whatever its autonomy level."
      />
      <ManageNote />
      {q.isPending ? (
        <Skeleton className="h-72" />
      ) : q.isError ? (
        <Card className="p-4 text-sm text-danger">{aiError(q.error)}</Card>
      ) : (
        <GuardrailsForm key={JSON.stringify(q.data)} data={q.data} />
      )}
    </section>
  );
}

function GuardrailsForm({ data }: { data: AiGuardrails }) {
  const manage = useCanManageAi();
  const save = useSaveGuardrails();
  const [v, setV] = useState({
    link_hosts: data.link_hosts ?? [],
    block_words: data.block_words ?? [],
    never_vip: !!data.never_vip,
    never_negative: !!data.never_negative,
    never_first_contact: !!data.never_first_contact,
    never_escalated: data.never_escalated ?? true,
    max_reopens: String(data.max_reopens ?? 2),
    max_amount: data.max_amount == null ? "" : String(data.max_amount),
    currency: data.currency ?? "",
  });
  const [err, setErr] = useState<string | null>(null);
  const set = <K extends keyof typeof v>(k: K, x: (typeof v)[K]) => setV((s) => ({ ...s, [k]: x }));

  const submit = (e: React.FormEvent) => {
    e.preventDefault();
    const reopens = Number(v.max_reopens);
    const amount = v.max_amount.trim() === "" ? null : Number(v.max_amount);
    if (!Number.isInteger(reopens) || reopens < 0) return setErr("Max reopens must be 0 or more.");
    if (amount !== null && (!Number.isFinite(amount) || amount < 0)) {
      return setErr("Max amount must be a number, 0 or more.");
    }
    const currency = v.currency.trim().toUpperCase();
    if (currency && !/^[A-Z]{3}$/.test(currency)) {
      return setErr("Currency is a 3-letter code such as USD.");
    }
    setErr(null);
    save.mutate(
      {
        link_hosts: v.link_hosts,
        block_words: v.block_words,
        never_vip: v.never_vip,
        never_negative: v.never_negative,
        never_first_contact: v.never_first_contact,
        never_escalated: v.never_escalated,
        max_reopens: reopens,
        max_amount: amount,
        currency: currency || null,
      },
      {
        onSuccess: () => toast.success("Guardrails saved"),
        onError: (x) => toast.error(aiError(x)),
      },
    );
  };

  const toggles = [
    ["never_vip", "Never act on VIP customers", "The AI only suggests; a person decides."],
    [
      "never_negative",
      "Never act when the customer is upset",
      "Negative sentiment stops automatic action.",
    ],
    ["never_first_contact", "Never act on a first contact", "New customers always get a person."],
    [
      "never_escalated",
      "Never send an automatic AI reply on an escalated ticket",
      "Escalated tickets always get a person.",
    ],
  ] as const;

  return (
    <Card className="p-5">
      <form noValidate onSubmit={submit} className="space-y-5">
        <div>
          <TagInput
            label="Allowed link hosts"
            tags={v.link_hosts}
            onChange={(t) => set("link_hosts", t)}
            placeholder="help.example.com"
            disabled={!manage}
          />
          <p className="mt-1 text-xs text-muted-foreground">
            Replies may only link to these hosts.
          </p>
        </div>
        <div>
          <TagInput
            label="Blocked words"
            tags={v.block_words}
            onChange={(t) => set("block_words", t)}
            placeholder="Add a word, press Enter"
            disabled={!manage}
          />
          <p className="mt-1 text-xs text-muted-foreground">
            A reply containing one of these is never sent by itself.
          </p>
        </div>

        <div className="space-y-3">
          {toggles.map(([k, title, hint]) => (
            <ToggleRow key={k} title={title} hint={hint}>
              <Switch label={title} checked={v[k]} disabled={!manage} onChange={(x) => set(k, x)} />
            </ToggleRow>
          ))}
        </div>

        <div className="grid gap-4 sm:grid-cols-3">
          <Field label="Max reopens" htmlFor="gr-reopens">
            <Input
              id="gr-reopens"
              type="number"
              min={0}
              value={v.max_reopens}
              disabled={!manage}
              onChange={(e) => set("max_reopens", e.target.value)}
            />
          </Field>
          <Field label="Max amount" htmlFor="gr-amount" hint="Leave empty for no limit.">
            <Input
              id="gr-amount"
              type="number"
              min={0}
              value={v.max_amount}
              disabled={!manage}
              onChange={(e) => set("max_amount", e.target.value)}
            />
          </Field>
          <Field label="Currency" htmlFor="gr-currency">
            <Input
              id="gr-currency"
              maxLength={3}
              value={v.currency}
              disabled={!manage}
              placeholder="USD"
              onChange={(e) => set("currency", e.target.value)}
            />
          </Field>
        </div>

        {err && (
          <p role="alert" className="text-xs text-danger">
            {err}
          </p>
        )}
        <ErrorLine error={save.error} />
        <Button type="submit" disabled={!manage} loading={save.isPending}>
          Save guardrails
        </Button>
      </form>
    </Card>
  );
}
