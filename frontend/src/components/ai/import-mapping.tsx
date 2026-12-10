"use client";

import { Sparkles } from "lucide-react";
import { useState } from "react";

import { AiGate } from "@/components/ai/gate";
import { AiBadge } from "@/components/ui/ai";
import { Button, Input } from "@/components/ui/primitives";
import { useAiSuggestMapping } from "@/hooks/ai/content";
import { useCanManageAi } from "@/hooks/ai/feature";
import { aiError } from "@/lib/ai";
import type { AiMappingItem, AiMappingSuggestions } from "@/lib/api/ai-types";
import type { ImportDiscovery } from "@/lib/api/types";
import { cn } from "@/lib/utils";

/** `""` = no choice yet (left out when sending), `null` = drop it. */
export type MapValue = string | null;
export type SourceMap = Record<string, MapValue>;

/** Remove the rows nobody filled in before sending. */
export const cleanMap = (m: SourceMap): SourceMap | undefined => {
  const out = Object.fromEntries(Object.entries(m).filter(([, v]) => v !== ""));
  return Object.keys(out).length ? out : undefined;
};

type Hints = Record<string, Pick<AiMappingItem, "confidence" | "reason" | "check">>;

function MapTable({
  title,
  placeholder,
  map,
  onChange,
  hints,
  sources,
}: {
  title: string;
  placeholder: string;
  map: SourceMap;
  onChange: (m: SourceMap) => void;
  hints: Hints;
  sources: string[];
}) {
  const [draft, setDraft] = useState("");
  const keys = [...new Set([...sources, ...Object.keys(map)])];
  const add = () => {
    const k = draft.trim();
    if (!k) return;
    onChange({ ...map, [k]: map[k] ?? "" });
    setDraft("");
  };
  return (
    <div>
      <h4 className="text-[13px] font-medium text-foreground-2">{title}</h4>
      {keys.length > 0 && (
        <ul className="mt-2 divide-y divide-border rounded-lg border border-border">
          {keys.map((k) => {
            const h = hints[k];
            const v = map[k] ?? "";
            return (
              <li
                key={k}
                className={cn(
                  "flex flex-wrap items-center gap-3 px-3 py-2",
                  h?.check && "bg-warning-soft",
                )}
              >
                <span className="min-w-0 flex-1 basis-40 text-sm">
                  <span className="block truncate">{k}</span>
                  {h && (
                    <span className="block text-xs text-muted-foreground">
                      {h.check ? "Check this one. " : ""}
                      {typeof h.confidence === "number"
                        ? `${Math.round(h.confidence * 100)}% sure. `
                        : ""}
                      {h.reason}
                    </span>
                  )}
                </span>
                <Input
                  className="w-48"
                  aria-label={`${title}: ${k}`}
                  placeholder={placeholder}
                  disabled={v === null}
                  value={v ?? ""}
                  onChange={(e) => onChange({ ...map, [k]: e.target.value })}
                />
                <label className="flex items-center gap-1.5 text-xs">
                  <input
                    type="checkbox"
                    checked={v === null}
                    onChange={(e) => onChange({ ...map, [k]: e.target.checked ? null : "" })}
                  />
                  Drop
                </label>
              </li>
            );
          })}
        </ul>
      )}
      <div className="mt-2 flex gap-2">
        <Input
          className="w-56"
          aria-label={`Add to ${title}`}
          placeholder="Source name"
          value={draft}
          onChange={(e) => setDraft(e.target.value)}
          onKeyDown={(e) => {
            if (e.key === "Enter") {
              e.preventDefault();
              add();
            }
          }}
        />
        <Button size="sm" variant="outline" onClick={add} disabled={!draft.trim()}>
          Add
        </Button>
      </div>
    </div>
  );
}

/**
 * Tag and field mapping for an import. Works by hand without AI; "Suggest with AI" only fills
 * the table in, it never applies anything: the person still runs the import.
 */
export function ImportMapping({
  connectionId,
  discovery,
  tagMap,
  fieldMap,
  onTagMap,
  onFieldMap,
  onGroups,
}: {
  connectionId: string;
  discovery: ImportDiscovery;
  tagMap: SourceMap;
  fieldMap: SourceMap;
  onTagMap: (m: SourceMap) => void;
  onFieldMap: (m: SourceMap) => void;
  /** Team suggestions for groups: {source_id: team_id}. */
  onGroups: (m: Record<string, string | null>) => void;
}) {
  const canManage = useCanManageAi();
  const suggest = useAiSuggestMapping(connectionId);
  const [error, setError] = useState<string>();
  const [tagHints, setTagHints] = useState<Hints>({});
  const [fieldHints, setFieldHints] = useState<Hints>({});
  const ai = discovery.ai;

  const apply = (s: AiMappingSuggestions) => {
    const t: SourceMap = { ...tagMap };
    const th: Hints = {};
    for (const x of s.tags ?? []) {
      t[x.source] = x.cedesk;
      th[x.source] = x;
    }
    const f: SourceMap = { ...fieldMap };
    const fh: Hints = {};
    for (const x of s.fields ?? []) {
      f[x.source] = x.cedesk;
      fh[x.source] = x;
    }
    onTagMap(t);
    onFieldMap(f);
    setTagHints(th);
    setFieldHints(fh);
    onGroups(Object.fromEntries((s.groups ?? []).map((g) => [g.source_id, g.team_id])));
  };

  return (
    <div className="space-y-4">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <p className="text-[13px] font-medium text-foreground-2">
          Tags and fields <span className="font-normal text-muted-foreground">(optional)</span>
        </p>
        {canManage && (
          <AiGate feature="import_mapping" quiet>
            <Button
              size="sm"
              variant="outline"
              loading={suggest.isPending}
              onClick={() => {
                setError(undefined);
                suggest.mutate(undefined, {
                  onSuccess: apply,
                  onError: (e) => setError(aiError(e)),
                });
              }}
            >
              <Sparkles className="size-3.5" /> Suggest with AI <AiBadge>AI</AiBadge>
            </Button>
          </AiGate>
        )}
      </div>
      {ai && ai.state !== "ok" && ai.state !== "available" && (
        <p role="note" className="text-xs text-muted-foreground">
          AI suggestions are not available{ai.reason ? `: ${ai.reason}` : "."} You can still map by
          hand.
        </p>
      )}
      {error && (
        <p role="alert" className="rounded-lg bg-danger-soft px-3 py-2 text-sm text-danger">
          {error}
        </p>
      )}
      {Object.keys(tagHints).length + Object.keys(fieldHints).length > 0 && (
        <p className="text-xs text-muted-foreground">
          These are suggestions. Nothing is applied until you start the import; rows to check are
          highlighted.
        </p>
      )}
      <MapTable
        title="Tag mapping"
        placeholder="CeDesk tag"
        map={tagMap}
        onChange={onTagMap}
        hints={tagHints}
        sources={discovery.source_tags ?? []}
      />
      <MapTable
        title="Field mapping"
        placeholder="CeDesk field key"
        map={fieldMap}
        onChange={onFieldMap}
        hints={fieldHints}
        sources={discovery.source_fields ?? []}
      />
    </div>
  );
}
