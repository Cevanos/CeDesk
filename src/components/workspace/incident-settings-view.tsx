"use client";

import { useState } from "react";
import { toast } from "sonner";

import { Button, Card, Field, Input, Skeleton } from "@/components/ui/primitives";
import { LoadError } from "@/components/workspace/list-shared";
import { useIncidentSettings, useSaveIncidentSettings } from "@/hooks/workspace/incidents";
import { ApiError } from "@/lib/api/client";
import type { IncidentSettings } from "@/lib/api/differentiator-types";

export function IncidentSettingsView() {
  const q = useIncidentSettings();
  if (q.isPending) return <Skeleton className="h-48" />;
  if (q.isError) return <LoadError error={q.error} />;
  return <Body key={JSON.stringify(q.data)} saved={q.data} />;
}

function Body({ saved }: { saved: IncidentSettings }) {
  const save = useSaveIncidentSettings();
  const [threshold, setThreshold] = useState(String(saved.threshold));
  const [windowMin, setWindowMin] = useState(String(saved.window_minutes));
  const [errs, setErrs] = useState<{ threshold?: string; window?: string; form?: string }>({});

  const submit = () => {
    const th = Number(threshold);
    const w = Number(windowMin);
    const next: typeof errs = {};
    if (!Number.isInteger(th) || th < 3 || th > 1000)
      next.threshold = "Use a number from 3 to 1000.";
    if (!Number.isInteger(w) || w < 10 || w > 1440)
      next.window = "Use a number from 10 to 1440 minutes.";
    setErrs(next);
    if (next.threshold || next.window) return;
    save.mutate(
      { threshold: th, window_minutes: w },
      {
        onSuccess: () => toast.success("Incident settings saved"),
        onError: (e) => setErrs({ form: e instanceof ApiError ? e.userMessage : "Couldn't save" }),
      },
    );
  };

  return (
    <div className="space-y-6">
      <div>
        <h2 className="hidden text-lg font-semibold tracking-tight lg:block">Incidents</h2>
        <p className="text-sm text-muted-foreground">
          Suggest an incident when this many tickets share a topic or tag within this many minutes.
        </p>
      </div>
      <Card className="max-w-xl space-y-4 p-4 sm:p-5">
        <Field
          label="Tickets"
          htmlFor="inc-threshold"
          error={errs.threshold}
          hint="From 3 to 1000. Default 10."
        >
          <Input
            id="inc-threshold"
            type="number"
            min={3}
            max={1000}
            value={threshold}
            onChange={(e) => setThreshold(e.target.value)}
          />
        </Field>
        <Field
          label="Within (minutes)"
          htmlFor="inc-window"
          error={errs.window}
          hint="From 10 to 1440. Default 60."
        >
          <Input
            id="inc-window"
            type="number"
            min={10}
            max={1440}
            value={windowMin}
            onChange={(e) => setWindowMin(e.target.value)}
          />
        </Field>
        {errs.form && (
          <p role="alert" className="text-sm text-danger">
            {errs.form}
          </p>
        )}
        <div className="flex justify-end">
          <Button
            loading={save.isPending}
            disabled={
              threshold === String(saved.threshold) && windowMin === String(saved.window_minutes)
            }
            onClick={submit}
          >
            Save changes
          </Button>
        </div>
      </Card>
    </div>
  );
}
