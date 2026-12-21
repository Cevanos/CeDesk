"use client";

import { Building2, Search, Siren, SlidersHorizontal, Sparkles, X } from "lucide-react";
import { useState } from "react";

import { CompanyPicker } from "@/components/companies/company-picker";
import { PRIORITIES, PRIORITY_LABEL } from "@/components/tickets/badges";
import { MenuItem, Popover } from "@/components/ui/overlay";
import { Button, Card, Input, Select } from "@/components/ui/primitives";
import {
  ATTENTION_FILTER_KEYS,
  IMPORT_SOURCES,
  TRIAGE_FILTER_KEYS,
  type TicketFilters,
} from "@/lib/api/ticket-filters";
import {
  TRIAGE_EMOTIONS,
  TRIAGE_SENTIMENTS,
  TRIAGE_URGENCIES,
  type TriageIntent,
} from "@/lib/api/triage-types";
import type { Priority } from "@/lib/api/types";
import { COMPLEXITY_LABEL, SLA_RISK_LABEL, emotionLabel, intentLabel } from "@/lib/triage";

export const SORTS = [
  ["priority", "Priority"],
  ["newest", "Newest"],
  ["oldest", "Oldest"],
  ["updated", "Recently updated"],
  ["sla", "Time left"],
  ["waiting", "Longest waiting"],
] as const;
export const SCOPES = [
  ["everyone", "Everyone"],
  ["mine", "Mine"],
  ["unassigned", "Unassigned"],
] as const;

type SetFilters = (patch: Record<string, string | null>) => void;

/** What the AI Triage filters need to name things. Passed only when AI Triage is available. */
export interface TriageFilterData {
  intents: TriageIntent[];
  types: { id: string; name: string }[];
}

const TRIAGE_STATE_LABEL = {
  none: "Not triaged",
  pending: "Triaging",
  done: "Triaged",
  failed: "Triage failed",
  held: "Waiting",
} as const;

const cap = (s: string) => s.charAt(0).toUpperCase() + s.slice(1);

const TRIAGE_CHIP_LABEL: Record<string, (v: string, d?: TriageFilterData) => string> = {
  ai_intent: (v, d) => `Intent: ${intentLabel(v, d?.intents)}`,
  topic: (v) => `Topic: ${v}`,
  ai_urgency: (v) => `AI urgency: ${cap(v)}`,
  sentiment: (v) => `Sentiment: ${cap(v)}`,
  emotion: (v) => `Emotion: ${emotionLabel(v)}`,
  language: (v) => `Language: ${v}`,
  triage_state: (v) => TRIAGE_STATE_LABEL[v as keyof typeof TRIAGE_STATE_LABEL] ?? v,
  type_id: (v, d) => `Type: ${d?.types.find((t) => t.id === v)?.name ?? "Type"}`,
  complexity: (v) => `Complexity: ${COMPLEXITY_LABEL[v] ?? v}`,
};

const SPAM_STATE_LABEL: Record<string, string> = {
  none: "Not spam",
  suspected: "Spam?",
  confirmed: "Marked as spam",
  cleared: "Cleared as not spam",
};

const ATTENTION_CHIP_LABEL: Record<string, (v: string) => string> = {
  escalated: () => "Escalated",
  spam_state: (v) => SPAM_STATE_LABEL[v] ?? v,
  sla_risk: (v) => `SLA risk: ${SLA_RISK_LABEL[v] ?? v}`,
};

interface Chip {
  key: string;
  label: string;
  clear: Record<string, string | null>;
}

export function activeChips(
  filters: TicketFilters,
  teamName?: string,
  companyName?: string,
  triage?: TriageFilterData,
): Chip[] {
  const chips: Chip[] = [];
  if (filters.scope && filters.scope !== "everyone") {
    chips.push({
      key: "scope",
      label: SCOPES.find(([v]) => v === filters.scope)?.[1] ?? filters.scope,
      clear: { scope: null },
    });
  }
  if (filters.priority) {
    chips.push({
      key: "priority",
      label: `${PRIORITY_LABEL[filters.priority as Priority]} priority`,
      clear: { priority: null },
    });
  }
  if (filters.imported) {
    chips.push({
      key: "imported",
      label:
        filters.imported === "any"
          ? "Imported"
          : `Imported from ${IMPORT_SOURCES.find(([v]) => v === filters.imported)?.[1] ?? filters.imported}`,
      clear: { imported: null },
    });
  }
  if (filters.team) chips.push({ key: "team", label: teamName ?? "Team", clear: { team: null } });
  if (filters.company_id) {
    chips.push({
      key: "company_id",
      label: companyName ?? "Company",
      clear: { company_id: null },
    });
  }
  for (const k of ATTENTION_FILTER_KEYS) {
    const v = filters[k];
    if (v) chips.push({ key: k, label: ATTENTION_CHIP_LABEL[k]!(v), clear: { [k]: null } });
  }
  for (const k of TRIAGE_FILTER_KEYS) {
    const v = filters[k];
    if (v) chips.push({ key: k, label: TRIAGE_CHIP_LABEL[k]!(v, triage), clear: { [k]: null } });
  }
  if (filters.q) chips.push({ key: "q", label: `“${filters.q}”`, clear: { q: null } });
  return chips;
}

export function FilterBar({
  filters,
  teams,
  chips,
  text,
  onSearch,
  onClearSearch,
  onClearAll,
  set,
  triage,
}: {
  filters: TicketFilters;
  teams?: { id: string; name: string }[];
  chips: Chip[];
  text: string;
  onSearch: (v: string) => void;
  onClearSearch: () => void;
  onClearAll: () => void;
  set: SetFilters;
  /** Present only when AI Triage is available: adds the AI filters. */
  triage?: TriageFilterData;
}) {
  const [showFilters, setShowFilters] = useState(false);

  return (
    <Card className="mt-4 p-2.5 sm:p-3">
      <div className="flex items-center gap-2">
        <div className="relative min-w-0 flex-1">
          <Search
            className="pointer-events-none absolute top-1/2 left-3 size-4 -translate-y-1/2 text-subtle-foreground"
            aria-hidden
          />
          <Input
            value={text}
            onChange={(e) => onSearch(e.target.value)}
            placeholder="Search T-1005, subject, customer, tag…"
            aria-label="Search tickets"
            className="border-transparent bg-surface-2 pr-9 pl-9 hover:border-border-strong focus:bg-surface"
            type="search"
          />
          {text && (
            <button
              onClick={onClearSearch}
              aria-label="Clear search"
              className="absolute top-1/2 right-2 grid size-6 -translate-y-1/2 place-items-center rounded-md text-subtle-foreground hover:bg-surface-3 hover:text-foreground"
            >
              <X className="size-3.5" aria-hidden />
            </button>
          )}
        </div>

        <Button
          variant="outline"
          className="relative lg:hidden"
          onClick={() => setShowFilters((v) => !v)}
          aria-expanded={showFilters}
          aria-controls="ticket-filters"
        >
          <SlidersHorizontal className="size-4" aria-hidden />
          <span className="hidden sm:inline">Filters</span>
          {chips.length > 0 && (
            <span className="absolute -top-1.5 -right-1.5 grid size-[18px] place-items-center rounded-full bg-primary text-[10px] font-semibold text-primary-foreground">
              {chips.length}
            </span>
          )}
        </Button>

        <div className="hidden items-center gap-2 lg:flex">
          <FilterSelects filters={filters} set={set} teams={teams} />
          <AttentionFilters filters={filters} set={set} />
          {triage && <TriageFilters filters={filters} set={set} data={triage} />}
        </div>
      </div>

      {showFilters && (
        <div id="ticket-filters" className="mt-2.5 grid gap-2 sm:grid-cols-2 lg:hidden">
          <FilterSelects filters={filters} set={set} teams={teams} stacked />
          <AttentionFilters filters={filters} set={set} stacked />
          {triage && <TriageFilters filters={filters} set={set} data={triage} stacked />}
        </div>
      )}

      {chips.length > 0 && (
        <div className="mt-2.5 flex flex-wrap items-center gap-1.5 border-t border-border pt-2.5">
          <span className="mr-0.5 text-xs text-muted-foreground">Filtered by</span>
          {chips.map((c) => (
            <button
              key={c.key}
              onClick={() => (c.key === "q" ? onClearSearch() : set(c.clear))}
              className="group inline-flex max-w-[16rem] items-center gap-1 rounded-full bg-primary-soft py-0.5 pr-1.5 pl-2.5 text-xs font-medium text-primary-ink transition-colors hover:bg-primary/20"
              aria-label={`Remove filter ${c.label}`}
            >
              <span className="truncate">{c.label}</span>
              <X className="size-3 flex-none opacity-70 group-hover:opacity-100" aria-hidden />
            </button>
          ))}
          <button
            onClick={onClearAll}
            className="ml-1 text-xs font-medium text-muted-foreground underline-offset-2 hover:text-foreground hover:underline"
          >
            Clear all
          </button>
        </div>
      )}
    </Card>
  );
}

function FilterSelects({
  filters,
  set,
  teams,
  stacked,
}: {
  filters: TicketFilters;
  set: SetFilters;
  teams?: { id: string; name: string }[];
  stacked?: boolean;
}) {
  const cls = stacked ? "" : "w-auto min-w-[8.5rem]";
  return (
    <>
      <Select
        aria-label="Scope"
        className={cls}
        value={filters.scope}
        onChange={(e) => set({ scope: e.target.value === "everyone" ? null : e.target.value })}
      >
        {SCOPES.map(([v, l]) => (
          <option key={v} value={v}>
            {l}
          </option>
        ))}
      </Select>
      <Select
        aria-label="Priority"
        className={cls}
        value={filters.priority}
        onChange={(e) => set({ priority: e.target.value || null })}
      >
        <option value="">All priorities</option>
        {PRIORITIES.map((p) => (
          <option key={p} value={p}>
            {PRIORITY_LABEL[p]}
          </option>
        ))}
      </Select>
      <Select
        aria-label="Team"
        className={cls}
        value={filters.team}
        onChange={(e) => set({ team: e.target.value || null })}
      >
        <option value="">All teams</option>
        {teams?.map((t) => (
          <option key={t.id} value={t.id}>
            {t.name}
          </option>
        ))}
      </Select>
      <Popover
        align="left"
        trigger={({ props }) => (
          <Button
            variant="outline"
            className={stacked ? "w-full justify-start" : undefined}
            aria-label="Company"
            {...props}
          >
            <Building2 className="size-4" aria-hidden />
            {filters.company_id ? "Company: filtered" : "All companies"}
          </Button>
        )}
        className="w-80 p-3"
      >
        {(close) => (
          <div className="space-y-2">
            <CompanyPicker
              label="Filter by company"
              onPick={(c) => {
                set({ company_id: c.id });
                close();
              }}
            />
            {filters.company_id && (
              <MenuItem
                role="menuitem"
                onClick={() => {
                  set({ company_id: null });
                  close();
                }}
              >
                Show all companies
              </MenuItem>
            )}
          </div>
        )}
      </Popover>
      <Select
        aria-label="Imported"
        className={cls}
        value={filters.imported ?? ""}
        onChange={(e) => set({ imported: e.target.value || null })}
      >
        <option value="">All tickets</option>
        <option value="any">Imported (any source)</option>
        {IMPORT_SOURCES.map(([v, l]) => (
          <option key={v} value={v}>
            Imported from {l}
          </option>
        ))}
      </Select>
      <Select
        aria-label="Sort"
        className={cls}
        value={filters.sort}
        onChange={(e) => set({ sort: e.target.value === "priority" ? null : e.target.value })}
      >
        {SORTS.map(([v, l]) => (
          <option key={v} value={v}>
            Sort: {l}
          </option>
        ))}
      </Select>
    </>
  );
}

/**
 * Escalated, spam and SLA risk. They don't need Cevanos, so they are always there. Confirmed spam
 * is hidden from the list unless asked for, so "Marked as spam" is how people find and restore it.
 */
function AttentionFilters({
  filters,
  set,
  stacked,
}: {
  filters: TicketFilters;
  set: SetFilters;
  stacked?: boolean;
}) {
  const active = ATTENTION_FILTER_KEYS.filter((k) => filters[k]).length;
  const pick = (
    key: (typeof ATTENTION_FILTER_KEYS)[number],
    label: string,
    all: string,
    options: [string, string][],
  ) => (
    <Select
      aria-label={label}
      value={filters[key] ?? ""}
      onChange={(e) => set({ [key]: e.target.value || null })}
    >
      <option value="">{all}</option>
      {options.map(([v, l]) => (
        <option key={v} value={v}>
          {l}
        </option>
      ))}
    </Select>
  );
  return (
    <Popover
      align="left"
      trigger={({ props }) => (
        <Button
          variant="outline"
          className={stacked ? "w-full justify-start" : undefined}
          aria-label="Attention filters"
          {...props}
        >
          <Siren className="size-4" aria-hidden />
          Attention{active > 0 ? ` (${active})` : ""}
        </Button>
      )}
      className="w-72 p-3"
    >
      {() => (
        <div className="space-y-2">
          {pick("escalated", "Escalation", "Escalated or not", [["true", "Escalated only"]])}
          {pick("sla_risk", "SLA risk", "Any SLA risk", [
            ["high", "High"],
            ["medium", "Medium"],
            ["low", "Low"],
          ])}
          {pick("spam_state", "Spam", "Hide marked spam", [
            ["suspected", "Spam? (AI suggestion)"],
            ["confirmed", "Marked as spam"],
            ["cleared", "Cleared as not spam"],
          ])}
        </div>
      )}
    </Popover>
  );
}

/** The AI Triage filters, in one popover. Each takes one value; "All" clears it. */
function TriageFilters({
  filters,
  set,
  data,
  stacked,
}: {
  filters: TicketFilters;
  set: SetFilters;
  data: TriageFilterData;
  stacked?: boolean;
}) {
  const active = TRIAGE_FILTER_KEYS.filter((k) => filters[k]).length;
  const one = (
    key: (typeof TRIAGE_FILTER_KEYS)[number],
    label: string,
    all: string,
    options: [string, string][],
  ) => (
    <Select
      aria-label={label}
      value={filters[key] ?? ""}
      onChange={(e) => set({ [key]: e.target.value || null })}
    >
      <option value="">{all}</option>
      {options.map(([v, l]) => (
        <option key={v} value={v}>
          {l}
        </option>
      ))}
    </Select>
  );
  return (
    <Popover
      align="left"
      trigger={({ props }) => (
        <Button
          variant="outline"
          className={stacked ? "w-full justify-start" : undefined}
          aria-label="AI Triage filters"
          {...props}
        >
          <Sparkles className="size-4" aria-hidden />
          AI Triage{active > 0 ? ` (${active})` : ""}
        </Button>
      )}
      className="w-80 p-3"
    >
      {() => (
        <div className="space-y-2">
          {one(
            "ai_intent",
            "Intent",
            "Any intent",
            data.intents.map((i) => [i.key, i.label]),
          )}
          {one(
            "ai_urgency",
            "AI urgency",
            "Any AI urgency",
            TRIAGE_URGENCIES.map((u) => [u, cap(u)]),
          )}
          {one(
            "sentiment",
            "Sentiment",
            "Any sentiment",
            TRIAGE_SENTIMENTS.map((s) => [s, cap(s)]),
          )}
          {one(
            "emotion",
            "Emotion",
            "Any emotion",
            TRIAGE_EMOTIONS.map((e) => [e, emotionLabel(e)]),
          )}
          {one(
            "type_id",
            "Type",
            "Any type",
            data.types.map((t) => [t.id, t.name]),
          )}
          {one("complexity", "Complexity", "Any complexity", Object.entries(COMPLEXITY_LABEL))}
          {one(
            "triage_state",
            "Triage state",
            "Any triage state",
            Object.entries(TRIAGE_STATE_LABEL),
          )}
          <TextFilter
            label="Topic"
            value={filters.topic ?? ""}
            onCommit={(v) => set({ topic: v || null })}
          />
          <TextFilter
            label="Language (e.g. en, pt-BR)"
            value={filters.language ?? ""}
            onCommit={(v) => set({ language: v || null })}
          />
        </div>
      )}
    </Popover>
  );
}

/** A text filter that reaches the URL on Enter or when the box loses focus. */
function TextFilter({
  label,
  value,
  onCommit,
}: {
  label: string;
  value: string;
  onCommit: (v: string) => void;
}) {
  const [text, setText] = useState(value);
  const commit = () => text.trim() !== value && onCommit(text.trim());
  return (
    <Input
      aria-label={label}
      placeholder={label}
      value={text}
      maxLength={100}
      onChange={(e) => setText(e.target.value)}
      onBlur={commit}
      onKeyDown={(e) => {
        if (e.key === "Enter") {
          e.preventDefault();
          commit();
        }
      }}
    />
  );
}
