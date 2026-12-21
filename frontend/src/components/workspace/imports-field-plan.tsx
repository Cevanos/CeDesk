"use client";

import { Badge, Select } from "@/components/ui/primitives";
import { needsDecision } from "@/hooks/workspace/imports";
import type { FieldChoice, FieldOutcome } from "@/lib/api/import-types";

export const CHOICE_LABEL: Record<FieldChoice, string> = {
  keep: "Bring as is",
  text: "Keep as text",
  select: "Yes/No list",
  tags: "Ticket tags",
  skip: "Skip",
};

/** The answers to send: an `exact` field defaults to keep; the others have no default. */
export function planWithDefaults(
  fields: FieldOutcome[],
  answers: Record<string, FieldChoice>,
): Record<string, FieldChoice> {
  const out: Record<string, FieldChoice> = {};
  for (const f of fields) {
    if (f.status === "builtin") continue;
    const a = answers[f.ref] ?? (f.status === "exact" ? "keep" : undefined);
    if (a) out[f.ref] = a;
  }
  return out;
}

export const openDecisions = (fields: FieldOutcome[], answers: Record<string, FieldChoice>) =>
  fields.filter((f) => needsDecision(f) && !answers[f.ref]).length;

/** The step between the dry run and the run: what happens to each custom field. */
export function ImportFieldPlan({
  fields,
  answers,
  onChange,
}: {
  fields: FieldOutcome[];
  answers: Record<string, FieldChoice>;
  onChange: (next: Record<string, FieldChoice>) => void;
}) {
  if (fields.length === 0) return null;
  const open = openDecisions(fields, answers);
  return (
    <section aria-label="Fields" className="space-y-3 rounded-xl border border-border p-4">
      <div className="flex flex-wrap items-center gap-2">
        <h4 className="text-sm font-semibold">Fields</h4>
        <Badge tone={open ? "warning" : "success"}>
          {open ? `${open} to decide` : "All decided"}
        </Badge>
      </div>
      <p className="text-xs text-muted-foreground">
        Values that don&apos;t fit a field are counted and kept as text, never lost. Your existing
        CeDesk fields are never changed.
      </p>
      <div className="overflow-x-auto">
        <table className="w-full min-w-[40rem] text-left text-sm">
          <thead className="text-xs text-muted-foreground">
            <tr>
              <th className="py-1 pr-3 font-medium">Field</th>
              <th className="py-1 pr-3 font-medium">Source type</th>
              <th className="py-1 pr-3 font-medium">Goes to</th>
              <th className="py-1 pr-3 font-medium">Note</th>
              <th className="py-1 font-medium">Choice</th>
            </tr>
          </thead>
          <tbody className="divide-y divide-border">
            {fields.map((f) => {
              const must = needsDecision(f);
              const value = answers[f.ref] ?? (f.status === "exact" ? "keep" : "");
              return (
                <tr key={f.ref} className="align-top">
                  <td className="py-2 pr-3">
                    <span className="font-medium">{f.label}</span>{" "}
                    <Badge className="capitalize">{f.entity}</Badge>
                  </td>
                  <td className="py-2 pr-3 text-muted-foreground">{f.source_kind}</td>
                  <td className="py-2 pr-3">
                    {f.target_key ? (
                      <>
                        {f.target_key}
                        {f.target_kind ? ` (${f.target_kind})` : ""}
                        {f.reuse && (
                          <span className="block text-xs text-muted-foreground">
                            uses your existing field
                          </span>
                        )}
                      </>
                    ) : (
                      "—"
                    )}
                  </td>
                  <td className="py-2 pr-3 text-xs text-muted-foreground">{f.note ?? ""}</td>
                  <td className="w-44 py-2">
                    {f.status === "builtin" ? (
                      <span className="text-xs text-muted-foreground">Handled for you</span>
                    ) : (
                      <Select
                        aria-label={`What to do with ${f.label}`}
                        value={value}
                        options={[
                          ...(must ? [{ value: "", label: "Choose…" }] : []),
                          ...f.allowed.map((c) => ({ value: c, label: CHOICE_LABEL[c] })),
                        ]}
                        onChange={(e) => {
                          const next = { ...answers };
                          if (e.target.value) next[f.ref] = e.target.value as FieldChoice;
                          else delete next[f.ref];
                          onChange(next);
                        }}
                      />
                    )}
                  </td>
                </tr>
              );
            })}
          </tbody>
        </table>
      </div>
    </section>
  );
}
