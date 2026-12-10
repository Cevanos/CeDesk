"use client";

import { Bot, Check, ChevronDown, Pencil, X } from "lucide-react";
import { useState } from "react";
import { toast } from "sonner";

import { Badge, Button, Card, Textarea } from "@/components/ui/primitives";
import { useCurrentUser } from "@/hooks/use-auth";
import { useDecideProposal, useProposals } from "@/hooks/use-ticket-differentiators";
import { ApiError } from "@/lib/api/client";
import type { Proposal, ProposalState } from "@/lib/api/differentiator-types";
import { formatDateTime } from "@/lib/utils";

const STATE: Record<
  ProposalState,
  { label: string; tone: "info" | "success" | "danger" | "neutral" }
> = {
  proposed: { label: "Waiting for you", tone: "info" },
  approved: { label: "Approved", tone: "success" },
  edited_and_sent: { label: "Edited and sent", tone: "success" },
  rejected: { label: "Rejected", tone: "danger" },
  expired: { label: "Expired", tone: "neutral" },
};

const KIND: Record<Proposal["kind"], string> = {
  reply: "Reply",
  note: "Private note",
  field_change: "Change ticket fields",
};

function Content({ p }: { p: Proposal }) {
  if (p.kind !== "field_change") {
    return <p className="text-sm wrap-break-word whitespace-pre-wrap">{p.body.text ?? ""}</p>;
  }
  const rows: [string, string][] = [];
  if (p.body.priority) rows.push(["Priority", String(p.body.priority)]);
  if (p.body.tags?.length) rows.push(["Tags", p.body.tags.join(", ")]);
  if (p.body.type_id) rows.push(["Type", String(p.body.type_id)]);
  for (const [k, v] of Object.entries(p.body.fields ?? {})) rows.push([k, String(v ?? "–")]);
  return (
    <dl className="grid grid-cols-[auto_1fr] gap-x-3 gap-y-1 text-sm">
      {rows.map(([k, v]) => (
        <div key={k} className="contents">
          <dt className="text-muted-foreground">{k}</dt>
          <dd className="wrap-break-word">{v}</dd>
        </div>
      ))}
    </dl>
  );
}

/** What this person is allowed to approve: reply, private note or change fields. */
function mayDecide(kind: Proposal["kind"], p: ReturnType<typeof useCurrentUser>["perms"]) {
  if (kind === "reply") return p.reply;
  if (kind === "note") return p.note;
  return p.editTicket;
}

function ProposalRow({ p, ticketId }: { p: Proposal; ticketId: string }) {
  const { perms } = useCurrentUser();
  const decide = useDecideProposal(ticketId);
  const [editing, setEditing] = useState(false);
  const [rejecting, setRejecting] = useState(false);
  const [text, setText] = useState(p.body.text ?? "");
  const [reason, setReason] = useState("");
  const open = p.state === "proposed";
  const allowed = mayDecide(p.kind, perms);

  const run = (
    v: { action: "approve"; text?: string } | { action: "reject"; reason?: string },
    ok: string,
  ) =>
    decide.mutate(
      { id: p.id, ...v },
      {
        onSuccess: () => {
          toast.success(ok);
          setEditing(false);
          setRejecting(false);
        },
        onError: (e) =>
          // 409: someone decided first. The hook refreshes the card either way.
          toast.error(e instanceof ApiError ? e.userMessage : "Something went wrong."),
      },
    );

  const st = STATE[p.state] ?? STATE.proposed;
  return (
    <li className="rounded-xl border border-border p-3">
      <div className="mb-1.5 flex flex-wrap items-center gap-2">
        <Badge tone="primary">{KIND[p.kind] ?? p.kind}</Badge>
        <span className="text-xs text-muted-foreground">from {p.key_name ?? "an AI agent"}</span>
        <Badge tone={st.tone} className="ml-auto">
          {st.label}
        </Badge>
      </div>
      {editing ? (
        <Textarea
          aria-label="Edit the reply before it is sent"
          value={text}
          rows={5}
          onChange={(e) => setText(e.target.value)}
        />
      ) : (
        <Content p={p} />
      )}
      {!open && (
        <p className="mt-1.5 text-xs text-muted-foreground">
          {p.decided_by_name ? `By ${p.decided_by_name}` : ""}
          {p.decided_at ? ` · ${formatDateTime(p.decided_at)}` : ""}
          {p.reason ? ` · “${p.reason}”` : ""}
        </p>
      )}
      {open && allowed && (
        <div className="mt-2.5 space-y-2">
          {rejecting && (
            <Textarea
              aria-label="Why are you rejecting this? (optional)"
              placeholder="Why? (optional)"
              maxLength={300}
              rows={2}
              value={reason}
              onChange={(e) => setReason(e.target.value)}
            />
          )}
          <div className="flex flex-wrap gap-1.5">
            {rejecting ? (
              <>
                <Button
                  size="sm"
                  variant="danger"
                  loading={decide.isPending}
                  onClick={() =>
                    run({ action: "reject", reason: reason.trim() || undefined }, "Rejected")
                  }
                >
                  <X className="size-3.5" /> Reject
                </Button>
                <Button size="sm" variant="ghost" onClick={() => setRejecting(false)}>
                  Cancel
                </Button>
              </>
            ) : editing ? (
              <>
                <Button
                  size="sm"
                  loading={decide.isPending}
                  disabled={!text.trim()}
                  onClick={() => run({ action: "approve", text: text.trim() }, "Reply sent")}
                >
                  <Check className="size-3.5" /> Send edited reply
                </Button>
                <Button size="sm" variant="ghost" onClick={() => setEditing(false)}>
                  Cancel
                </Button>
              </>
            ) : (
              <>
                <Button
                  size="sm"
                  loading={decide.isPending}
                  onClick={() =>
                    run({ action: "approve" }, p.kind === "reply" ? "Reply sent" : "Approved")
                  }
                >
                  <Check className="size-3.5" />{" "}
                  {p.kind === "reply" ? "Approve and send" : "Approve"}
                </Button>
                {p.kind === "reply" && (
                  <Button size="sm" variant="outline" onClick={() => setEditing(true)}>
                    <Pencil className="size-3.5" /> Edit and send
                  </Button>
                )}
                <Button size="sm" variant="ghost" onClick={() => setRejecting(true)}>
                  <X className="size-3.5" /> Reject
                </Button>
              </>
            )}
          </div>
        </div>
      )}
    </li>
  );
}

/**
 * Proposals from an outside AI agent. Shown when any is waiting; decided ones are collapsed.
 * Nothing is sent or changed until a person approves it.
 */
export function ProposalsCard({ ticketId }: { ticketId: string }) {
  const q = useProposals(ticketId);
  const [showOld, setShowOld] = useState(false);
  const all = q.data ?? [];
  const waiting = all.filter((p) => p.state === "proposed");
  const old = all.filter((p) => p.state !== "proposed");
  if (!waiting.length) return null;

  return (
    <Card id="ai-proposals" className="rounded-2xl border-primary/30 p-4 sm:p-5">
      <h3 className="mb-3 flex items-center gap-2 text-sm font-semibold">
        <Bot className="size-4 text-primary-ink" aria-hidden /> AI agent proposals
        <Badge tone="info">{waiting.length}</Badge>
      </h3>
      <ul className="space-y-3">
        {waiting.map((p) => (
          <ProposalRow key={p.id} p={p} ticketId={ticketId} />
        ))}
      </ul>
      {old.length > 0 && (
        <div className="mt-3">
          <button
            type="button"
            aria-expanded={showOld}
            onClick={() => setShowOld((v) => !v)}
            className="inline-flex items-center gap-1 text-xs font-medium text-muted-foreground hover:text-foreground"
          >
            <ChevronDown className={showOld ? "size-3.5 rotate-180" : "size-3.5"} aria-hidden />
            {showOld ? "Hide" : "Show"} {old.length} earlier
          </button>
          {showOld && (
            <ul className="mt-2 space-y-2">
              {old.map((p) => (
                <ProposalRow key={p.id} p={p} ticketId={ticketId} />
              ))}
            </ul>
          )}
        </div>
      )}
    </Card>
  );
}
