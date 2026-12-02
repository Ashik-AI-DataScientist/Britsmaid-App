import React from "react";
import { ScrollView, View } from "react-native";
import { useLocalSearchParams, useRouter } from "expo-router";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { useSafeAreaInsets } from "react-native-safe-area-context";
import { api } from "@/src/api";
import { useAuth } from "@/src/auth";
import { StaffPayCard } from "@/src/components/StaffPayCard";
import { Button, ErrorState, Header, Loading, Txt } from "@/src/ui";
import { spacing } from "@/src/theme";
export default function StaffPayoutDetail() {
  const { id } = useLocalSearchParams<{ id: string }>(); const { user } = useAuth();
  const qc = useQueryClient(); const router = useRouter(); const insets = useSafeAreaInsets();
  const q = useQuery({ queryKey: ["staff-payout", id], queryFn: () => api.get(`/staff-payouts/${id}`), enabled: user?.role === "admin" });
  const task = useQuery({ queryKey: ["cleaning-session", q.data?.task_id], queryFn: () => api.get(`/cleaning/${q.data.task_id}`), enabled: user?.role === "admin" && !!q.data });
  if (user?.role !== "admin") return <ErrorState message="Admin access required" />;
  return <View style={{ flex: 1 }}><Header back title="Staff pay details" />
    <ScrollView contentContainerStyle={{ padding: spacing.lg, gap: spacing.md, paddingBottom: insets.bottom + 40 }}>
      {q.isLoading || task.isLoading ? <Loading /> : q.isError ? <ErrorState onRetry={q.refetch} /> : <>
        <Txt v="subtitle">{q.data.property_name}</Txt>
        {task.isError ? <ErrorState message="Job unavailable; financial history is retained" onRetry={task.refetch} /> : null}
        <StaffPayCard key={`${q.data.id}-${q.data.revision}`} initial={q.data} task={task.data} category={q.data.category} onSaved={() => { q.refetch(); qc.invalidateQueries({ queryKey: ["staff-payouts"] }); }} />
        <Button title="Open cleaning job" variant="secondary" onPress={() => router.push(`/cleaning/${q.data.task_id}`)} />
      </>}
    </ScrollView>
  </View>;
}
