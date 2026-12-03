"use client";

import { Languages } from "lucide-react";
import { toast } from "sonner";

import { languageName } from "@/components/tickets/badges";
import { Popover, MenuItem } from "@/components/ui/overlay";
import { useReplyLanguage } from "@/hooks/ai/ticket-extra";
import { useTranslateMessage } from "@/hooks/ai/work";
import { LANGUAGES } from "@/hooks/use-assist";
import { aiError } from "@/lib/ai";

/** "Show original / Show translation" for a message that has a stored translation. */
export function TranslationToggle({
  from,
  language,
  showing,
  onToggle,
}: {
  from?: string | null;
  language: string;
  showing: boolean;
  onToggle: () => void;
}) {
  return (
    <p className="mt-1 flex flex-wrap items-center gap-2 text-[11px] text-muted-foreground">
      <Languages className="size-3" aria-hidden />
      {showing
        ? `Translated${from ? ` from ${languageName(from)}` : ""} to ${languageName(language)}`
        : "Original"}
      <button type="button" className="underline" onClick={onToggle}>
        {showing ? "Show original" : "Show translation"}
      </button>
    </p>
  );
}

/** Translate one message (saved on the ticket): to the team language, or a language you pick. */
export function TranslateAction({ ticketId, messageId }: { ticketId: string; messageId: string }) {
  const translate = useTranslateMessage(ticketId);
  const run = (to?: string) =>
    translate.mutate({ messageId, to }, { onError: (e) => toast.error(aiError(e)) });
  return (
    <Popover
      align="left"
      className="max-h-64 overflow-y-auto"
      trigger={({ props }) => (
        <button
          type="button"
          disabled={translate.isPending}
          className="inline-flex items-center gap-1 text-[11px] font-medium text-muted-foreground hover:text-foreground disabled:opacity-60"
          {...props}
        >
          <Languages className="size-3" aria-hidden />
          {translate.isPending ? "Translating…" : "Translate"}
        </button>
      )}
    >
      {(close) => (
        <>
          <MenuItem
            onClick={() => {
              close();
              run();
            }}
          >
            Team language
          </MenuItem>
          {LANGUAGES.map((l) => (
            <MenuItem
              key={l.value}
              onClick={() => {
                close();
                run(l.value);
              }}
            >
              {l.label}
            </MenuItem>
          ))}
        </>
      )}
    </Popover>
  );
}

/** The ticket's reply language, next to the reply box (`PATCH /tickets/{id} { language }`). */
export function ReplyLanguagePicker({
  ticketId,
  etag,
  language,
  disabled,
}: {
  ticketId: string;
  etag: string | null;
  language?: string | null;
  disabled?: boolean;
}) {
  const reply = useReplyLanguage(ticketId, etag);
  return (
    <label className="flex items-center gap-1.5 px-1 pb-1.5 text-xs text-muted-foreground">
      <Languages className="size-3.5" aria-hidden />
      Reply language
      <select
        aria-label="Reply language"
        value={language ?? ""}
        disabled={disabled || reply.isPending}
        onChange={(e) =>
          reply.set(e.target.value || null, {
            onError: () => toast.error("Couldn't change the reply language."),
          })
        }
        className="h-7 rounded-md border border-input bg-surface px-1.5 text-xs text-foreground"
      >
        <option value="">Same as customer</option>
        {language && !LANGUAGES.some((l) => l.value === language) && (
          <option value={language}>{languageName(language)}</option>
        )}
        {LANGUAGES.map((l) => (
          <option key={l.value} value={l.value}>
            {l.label}
          </option>
        ))}
      </select>
    </label>
  );
}
