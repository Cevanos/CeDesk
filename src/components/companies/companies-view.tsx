"use client";

import { Building2, ChevronRight, Plus, Search, Users } from "lucide-react";
import Link from "next/link";
import { useRouter } from "next/navigation";
import { useState } from "react";

import { NewCompanyDialog } from "@/components/companies/company-dialogs";
import { InfiniteScroll } from "@/components/ui/infinite-scroll";
import { PageContainer, PageHeader } from "@/components/ui/page-header";
import { Button, Card, EmptyState, Input, Skeleton } from "@/components/ui/primitives";
import { DataTable, RowTh, TBody, Td, THead, Th, Tr } from "@/components/ui/table";
import { LoadError } from "@/components/workspace/list-shared";
import { useCurrentUser } from "@/hooks/use-auth";
import { useCompanyList } from "@/hooks/use-companies";
import { useDebounced } from "@/hooks/use-contacts";
import { timeAgo } from "@/lib/utils";

export function CompaniesView() {
  const router = useRouter();
  const { perms } = useCurrentUser();
  const [text, setText] = useState("");
  const q = useDebounced(text, 300);
  const [creating, setCreating] = useState(false);
  const list = useCompanyList(q);
  const items = list.data?.pages.flatMap((p) => p.items) ?? [];

  return (
    <PageContainer>
      <PageHeader
        icon={Building2}
        title="Companies"
        description="Group customers who work for the same organisation and see all their tickets together."
        actions={
          perms.manageSettings && (
            <Button onClick={() => setCreating(true)}>
              <Plus className="size-4" /> New company
            </Button>
          )
        }
      />
      <NewCompanyDialog
        open={creating}
        onClose={() => setCreating(false)}
        onCreated={(c) => router.push(`/companies/${encodeURIComponent(c.id)}`)}
      />

      <Card className="mt-4 p-2.5 sm:p-3">
        <div className="relative">
          <Search
            aria-hidden
            className="pointer-events-none absolute top-1/2 left-3 size-4 -translate-y-1/2 text-subtle-foreground"
          />
          <Input
            type="search"
            aria-label="Search companies"
            placeholder="Search by company name"
            value={text}
            onChange={(e) => setText(e.target.value)}
            className="border-transparent bg-surface-2 pl-9 focus:bg-surface"
          />
        </div>
      </Card>

      <Card className="mt-4 overflow-hidden">
        {list.isPending ? (
          <div className="space-y-2 p-4">
            <Skeleton className="h-10" />
            <Skeleton className="h-10" />
            <Skeleton className="h-10" />
          </div>
        ) : list.isError ? (
          <div className="p-4">
            <LoadError error={list.error} />
          </div>
        ) : items.length === 0 ? (
          <EmptyState icon={<Building2 className="size-6" />} title="No companies yet">
            {q.trim()
              ? "No company matches that name."
              : perms.manageSettings
                ? "Create a company, or build them from the organisation text on your contacts in Settings › Companies."
                : "An admin can create companies."}
          </EmptyState>
        ) : (
          <>
            <DataTable minWidth="32rem">
              <THead>
                <tr>
                  <Th>Company</Th>
                  <Th>Members</Th>
                  <Th>Created</Th>
                  <Th className="w-10">
                    <span className="sr-only">Open</span>
                  </Th>
                </tr>
              </THead>
              <TBody>
                {items.map((c) => (
                  <Tr key={c.id}>
                    <RowTh>
                      <Link
                        href={`/companies/${encodeURIComponent(c.id)}`}
                        className="inline-flex items-center gap-2 font-semibold hover:text-primary-ink hover:underline"
                      >
                        <Building2 className="size-4 text-muted-foreground" aria-hidden />
                        {c.name}
                      </Link>
                    </RowTh>
                    <Td className="whitespace-nowrap">
                      <span className="inline-flex items-center gap-1.5 tabular-nums">
                        <Users className="size-3.5 text-muted-foreground" aria-hidden />
                        {c.member_count}
                      </span>
                    </Td>
                    <Td muted className="whitespace-nowrap">
                      {timeAgo(c.created_at)}
                    </Td>
                    <Td className="w-10 text-subtle-foreground">
                      <ChevronRight className="size-4" aria-hidden />
                    </Td>
                  </Tr>
                ))}
              </TBody>
            </DataTable>
            <InfiniteScroll query={list} shown={items.length} noun="companies" />
          </>
        )}
      </Card>
    </PageContainer>
  );
}
