"use client";

import { Plus, X } from "lucide-react";
import { useState } from "react";
import { toast } from "sonner";

import { ErrorLine } from "@/components/ai/settings/shared";
import { Button, Card, Field, Input, Skeleton } from "@/components/ui/primitives";
import { useCanManageAi } from "@/hooks/ai/feature";
import { useAiSettings, useSaveAiSettings } from "@/hooks/ai/settings";
import { aiError } from "@/lib/ai";
import type { AiSettings } from "@/lib/api/ai-types";

export function UsageCaps({ features }: { features: string[] }) {
  const q = useAiSettings();
  if (q.isPending) return <Skeleton className="h-40" />;
  if (q.isError) return <Card className="p-4 text-sm text-danger">{aiError(q.error)}</Card>;
  return <CapsForm key={JSON.stringify(q.data)} data={q.data} features={features} />;
}

function CapsForm({ data, features }: { data: AiSettings; features: string[] }) {
  const manage = useCanManageAi();
  const save = useSaveAiSettings();
  const [daily, setDaily] = useState(String(data.daily_cap ?? 200));
  const [caps, setCaps] = useState<[string, string][]>(
    Object.entries(data.feature_caps ?? {}).map(([k, v]) => [k, String(v)]),
  );
  const [err, setErr] = useState<string | null>(null);

  const suggestions = features.filter((f) => !caps.some(([k]) => k === f));

  const submit = (e: React.FormEvent) => {
    e.preventDefault();
    const d = Number(daily);
    if (!Number.isInteger(d) || d < 0)
      return setErr("Daily cap must be a whole number, 0 or more.");
    const fc: Record<string, number> = {};
    for (const [k, v] of caps) {
      const n = Number(v);
      if (!k.trim() || !Number.isInteger(n) || n < 0) {
        return setErr("Each feature cap needs a name and a whole number, 0 or more.");
      }
      fc[k.trim()] = n;
    }
    setErr(null);
    save.mutate(
      { daily_cap: d, feature_caps: fc },
      { onSuccess: () => toast.success("Limits saved"), onError: (x) => toast.error(aiError(x)) },
    );
  };

  return (
    <Card className="p-5">
      <form noValidate onSubmit={submit} className="space-y-4">
        <Field label="Daily cap (all features)" htmlFor="ai-daily-cap" className="max-w-xs">
          <Input
            id="ai-daily-cap"
            type="number"
            min={0}
            value={daily}
            disabled={!manage}
            onChange={(e) => setDaily(e.target.value)}
          />
        </Field>

        <div className="space-y-2">
          <p className="text-[13px] font-medium text-foreground-2">Caps for single features</p>
          {caps.length === 0 && (
            <p className="text-xs text-muted-foreground">No per-feature caps.</p>
          )}
          {caps.map(([k, v], i) => (
            <div key={i} className="flex items-center gap-2">
              <Input
                aria-label="Feature"
                list="ai-cap-features"
                value={k}
                disabled={!manage}
                placeholder="feature, e.g. draft"
                onChange={(e) =>
                  setCaps(caps.map((c, j) => (j === i ? [e.target.value, c[1]] : c)))
                }
                className="w-48"
              />
              <Input
                aria-label={`Cap for ${k || "feature"}`}
                type="number"
                min={0}
                value={v}
                disabled={!manage}
                onChange={(e) =>
                  setCaps(caps.map((c, j) => (j === i ? [c[0], e.target.value] : c)))
                }
                className="w-28"
              />
              <Button
                variant="ghost"
                size="icon"
                aria-label={`Remove cap for ${k || "feature"}`}
                disabled={!manage}
                onClick={() => setCaps(caps.filter((_, j) => j !== i))}
              >
                <X className="size-4" aria-hidden />
              </Button>
            </div>
          ))}
          <datalist id="ai-cap-features">
            {suggestions.map((f) => (
              <option key={f} value={f} />
            ))}
          </datalist>
          <Button
            variant="secondary"
            size="sm"
            disabled={!manage}
            onClick={() => setCaps([...caps, ["", "50"]])}
          >
            <Plus className="size-4" aria-hidden /> Add a feature cap
          </Button>
        </div>

        {err && (
          <p role="alert" className="text-xs text-danger">
            {err}
          </p>
        )}
        <ErrorLine error={save.error} />
        <Button type="submit" disabled={!manage} loading={save.isPending}>
          Save limits
        </Button>
      </form>
    </Card>
  );
}
