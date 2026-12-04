"use client";

import { Building2 } from "lucide-react";
import { useRef, useState } from "react";

import { Button, Card } from "@/components/ui/primitives";
import { FormError } from "@/components/workspace/list-shared";
import { useCompanyBackfill } from "@/hooks/use-companies";
import { ApiError } from "@/lib/api/client";

interface Totals {
  created: number;
  linked: number;
  skipped: number;
  remaining: number;
}

/** Safety stop: the server works in batches, so this only matters if it never says "done". */
const MAX_BATCHES = 500;

/** Settings (Admin): build companies from the organisation text on contacts, batch by batch. */
export function CompaniesSettings() {
  const run = useCompanyBackfill();
  const [totals, setTotals] = useState<Totals | null>(null);
  const [running, setRunning] = useState(false);
  const [error, setError] = useState<string>();
  const stop = useRef(false);

  async function start() {
    setError(undefined);
    setRunning(true);
    stop.current = false;
    let acc: Totals = { created: 0, linked: 0, skipped: 0, remaining: 0 };
    try {
      for (let i = 0; i < MAX_BATCHES && !stop.current; i++) {
        let r;
        try {
          r = await run.mutateAsync();
        } catch (e) {
          // A rare race with another change: just go again.
          if (
            e instanceof ApiError &&
            e.status === 409 &&
            /changed while this ran/i.test(e.message)
          ) {
            continue;
          }
          throw e;
        }
        acc = {
          created: acc.created + r.created,
          linked: acc.linked + r.linked,
          skipped: acc.skipped + r.skipped_over_cap,
          remaining: r.remaining,
        };
        setTotals(acc);
        if (r.remaining <= 0) break;
      }
    } catch (e) {
      setError(e instanceof ApiError ? e.userMessage : "Couldn’t create the companies.");
    } finally {
      setRunning(false);
    }
  }

  const done = totals !== null && !running && !error && totals.remaining <= 0;

  return (
    <div className="space-y-5">
      <div>
        <h2 className="hidden text-lg font-semibold tracking-tight lg:block">Companies</h2>
        <p className="text-sm text-muted-foreground">
          Group customers by the organisation they work for.
        </p>
      </div>
      <Card className="max-w-2xl space-y-4 p-5">
        <div className="flex items-start gap-3">
          <span
            aria-hidden
            className="grid size-10 flex-none place-items-center rounded-xl bg-primary-soft text-primary-ink"
          >
            <Building2 className="size-5" />
          </span>
          <div>
            <h3 className="text-sm font-semibold">Create companies from organisation text</h3>
            <p className="mt-1 text-sm text-muted-foreground">
              Makes one company for each organisation name on your contacts and links those contacts
              to it. It works in batches and is safe to run again. A workspace can have up to 10,000
              companies.
            </p>
          </div>
        </div>

        {totals && (
          <dl className="grid grid-cols-2 gap-3 sm:grid-cols-4" aria-live="polite">
            {(
              [
                ["Companies created", totals.created],
                ["Contacts linked", totals.linked],
                ["Left to do", totals.remaining],
                ["Left out (limit)", totals.skipped],
              ] as const
            ).map(([k, n]) => (
              <div key={k} className="rounded-lg bg-surface-2 p-3">
                <dt className="text-xs text-muted-foreground">{k}</dt>
                <dd className="text-lg font-semibold tabular-nums">{n.toLocaleString()}</dd>
              </div>
            ))}
          </dl>
        )}
        {done && (
          <p role="status" className="text-sm text-success">
            All done.
            {totals.skipped > 0 &&
              " Some contacts were left out because the workspace reached the limit of 10,000 companies."}
          </p>
        )}
        <FormError message={error} />
        <div className="flex gap-2">
          <Button onClick={() => void start()} loading={running}>
            {totals && totals.remaining > 0 && !running ? "Continue" : "Create companies"}
          </Button>
          {running && (
            <Button variant="ghost" onClick={() => (stop.current = true)}>
              Pause
            </Button>
          )}
        </div>
      </Card>
    </div>
  );
}
