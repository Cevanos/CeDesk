"use client";

import { useId } from "react";

import { Switch } from "@/components/ui/switch";

/** Replay scope: new runs skip Resolved tickets unless this is on. Shared by every replay dialog. */
export function IncludeResolvedToggle({
  value,
  onChange,
}: {
  value: boolean;
  onChange: (v: boolean) => void;
}) {
  const id = useId();
  return (
    <div className="flex items-start justify-between gap-4">
      <div>
        <p id={`${id}-l`} className="text-sm font-medium">
          Include resolved tickets
        </p>
        <p id={`${id}-d`} className="text-xs text-muted-foreground">
          Off by default: tickets marked Resolved are skipped before the limit is applied.
        </p>
      </div>
      <Switch checked={value} onChange={onChange} labelledBy={`${id}-l`} describedBy={`${id}-d`} />
    </div>
  );
}
