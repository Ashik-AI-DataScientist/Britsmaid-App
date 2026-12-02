import React, { useState } from "react";
import { ScrollView, View } from "react-native";
import { useRouter } from "expo-router";
import { useQuery } from "@tanstack/react-query";
import { useSafeAreaInsets } from "react-native-safe-area-context";
import { api } from "@/src/api";
import { useAuth } from "@/src/auth";
import { Button, Card, Chip, Empty, ErrorState, Header, IconButton, Loading, Segmented, Txt } from "@/src/ui";
import { monthLabel, shiftMonth, thisMonth, fmtDate } from "@/src/format";
import { payMoney } from "@/src/components/StaffPayCard";
import { spacing } from "@/src/theme";

export default function StaffPayouts() {
  const { user } = useAuth(); const router = useRouter(); const insets = useSafeAreaInsets();
  const [month, setMonth] = useState(thisMonth()); const [category, setCategory] = useState("cleaner");
  const [property, setProperty] = useState(""); const [worker, setWorker] = useState(""); const [page, setPage] = useState(0);
  const enabled = user?.role === "admin";
  const properties = useQuery({ queryKey: ["properties"], queryFn: () => api.get<any[]>("/properties"), enabled });
  const workers = useQuery({ queryKey: ["users"], queryFn: () => api.get<any[]>("/users"), enabled });
  const q = useQuery({ queryKey: ["staff-payouts", month, category, property, worker, page], queryFn: () => api.get(`/staff-payouts?month=${month}&category=${category}&page=${page}${property ? `&property_id=${property}` : ""}${worker ? `&worker_id=${worker}` : ""}`), enabled });
  if (!enabled) return <ErrorState message="Admin access required" />;
  const reset = (change: () => void) => { change(); setPage(0); };
  return <View style={{ flex: 1 }}><Header back title="Staff payouts" subtitle="Independent payment register" />
    <ScrollView contentContainerStyle={{ padding: spacing.lg, gap: spacing.md, paddingBottom: insets.bottom + 40 }}>
      <Segmented testID="payout-category" value={category} onChange={v => reset(() => setCategory(v))} options={[{ value: "cleaner", label: "Cleaner payouts" }, { value: "supervisor", label: "Supervisor payouts" }]} />
      <View style={{ flexDirection: "row", justifyContent: "space-between", alignItems: "center" }}>
        <IconButton name="chevron-back" onPress={() => reset(() => setMonth(shiftMonth(month, -1)))} /><Txt v="subtitle">{monthLabel(month)}</Txt><IconButton name="chevron-forward" onPress={() => reset(() => setMonth(shiftMonth(month, 1)))} />
      </View>
      {properties.isError || workers.isError ? <ErrorState message="Could not load filters" onRetry={() => { properties.refetch(); workers.refetch(); }} /> : null}
      <Txt v="label">Property</Txt><ScrollView horizontal><View style={{ flexDirection: "row", gap: spacing.sm }}>
        <Chip label="All properties" selected={!property} onPress={() => reset(() => { setProperty(""); setWorker(""); })} />
        {(properties.data ?? []).map(p => <Chip key={p.id} label={p.name} selected={property === p.id} onPress={() => reset(() => { setProperty(p.id); setWorker(""); })} />)}
      </View></ScrollView>
      <Txt v="label">Worker</Txt><ScrollView horizontal><View style={{ flexDirection: "row", gap: spacing.sm }}>
        <Chip label="All workers" selected={!worker} onPress={() => reset(() => setWorker(""))} />
        {(workers.data ?? []).filter(u => ['cleaner', 'supervisor'].includes(u.role)).map(u => <Chip key={u.id} label={u.name} selected={worker === u.id} onPress={() => reset(() => setWorker(u.id))} />)}
      </View></ScrollView>
      {q.isLoading ? <Loading /> : q.isError ? <ErrorState onRetry={q.refetch} /> : <>
        <Card style={{ gap: spacing.sm }}><Txt v="subtitle">Monthly reconciliation</Txt>
          <Txt>Opening balance: {payMoney(q.data.opening_balance)}</Txt><Txt>Approved work / adjustments: {payMoney(q.data.approved_work)}</Txt>
          <Txt>Payments this month: {payMoney(q.data.paid_in_month)}</Txt><Txt v="subtitle">Closing balance: {payMoney(q.data.closing_balance)}</Txt>
          <Txt v="caption">{q.data.note}</Txt>
        </Card>
        {!q.data.rows.length ? <Empty icon="wallet-outline" title="No staff pay records" subtitle="Open a cleaning job to enter and approve pay." /> : null}
        {q.data.rows.map((r: any) => <Card key={r.id} testID={`payable-${r.id}`} onPress={() => router.push(`/staff/payouts/${r.id}`)} style={{ gap: spacing.sm }}>
          <Txt v="subtitle">{r.worker_name}</Txt><Txt>{r.property_name} · {fmtDate(r.service_date)}</Txt>
          <Txt>{r.status} · Agreed {payMoney(r.amount)} · Paid {payMoney(r.paid)}</Txt><Txt>Current outstanding: {payMoney(r.outstanding)}</Txt>
        </Card>)}
        <Txt v="caption">{q.data.total} records · Page {page + 1}</Txt>
        <Button title="Previous page" variant="secondary" disabled={!page} onPress={() => setPage(page - 1)} /><Button title="Next page" variant="secondary" disabled={(page + 1) * 50 >= q.data.total} onPress={() => setPage(page + 1)} />
      </>}
      <Button title="Refresh register" variant="secondary" onPress={() => q.refetch()} />
    </ScrollView>
  </View>;
}
