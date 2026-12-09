import React, { useRef, useState } from "react";
import { ScrollView, View } from "react-native";
import { useRouter } from "expo-router";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { useSafeAreaInsets } from "react-native-safe-area-context";
import { api } from "@/src/api";
import { useAuth } from "@/src/auth";
import { requestKey } from "@/src/components/StaffPayCard";
import { Button, Chip, ErrorState, Header, Input, Loading, Segmented, Txt, useToast } from "@/src/ui";
import { todayISO, fmtDate } from "@/src/format";
import { spacing } from "@/src/theme";
export default function NewCleaning() {
  const { user } = useAuth(); const router = useRouter(); const qc = useQueryClient(); const toast = useToast(); const insets = useSafeAreaInsets();
  const [property, setProperty] = useState(""); const [worker, setWorker] = useState(""); const [booking, setBooking] = useState("");
  const [type, setType] = useState("in_stay"); const [day, setDay] = useState(todayISO()); const [notes, setNotes] = useState(""); const [busy, setBusy] = useState(false);
  const pending = useRef<{ signature: string; key: string } | null>(null);
  const enabled = user?.role === "admin";
  const properties = useQuery({ queryKey: ["properties"], queryFn: () => api.get<any[]>("/properties"), enabled });
  const workers = useQuery({ queryKey: ["cleaning-team"], queryFn: () => api.get<any[]>("/cleaning-team"), enabled });
  const bookings = useQuery({ queryKey: ["manual-cleaning-bookings", property], queryFn: () => api.get<any[]>(`/bookings?property_id=${property}`), enabled: enabled && !!property });
  if (!enabled) return <ErrorState message="Admin access required" />;
  const save = async () => {
    if (busy) return;
    const body = { property_id: property, assigned_to: worker, linked_booking_id: booking || null, task_type: type, date: day, notes };
    const signature = JSON.stringify(body);
    if (pending.current?.signature !== signature) pending.current = { signature, key: requestKey() };
    setBusy(true);
    try { const job = await api.post('/cleaning', { ...body, request_key: pending.current.key }); qc.invalidateQueries({ queryKey: ['cleaning'] }); toast('Cleaning job created. Enter agreed pay in job details.'); router.replace(`/cleaning/${job.id}`); }
    catch (e: any) { toast(e.message, 'error'); } finally { setBusy(false); }
  };
  return <View style={{ flex: 1 }}><Header back title="New cleaning" />
    <ScrollView keyboardShouldPersistTaps="handled" contentContainerStyle={{ padding: spacing.lg, gap: spacing.md, paddingBottom: insets.bottom + 80 }}>
      <Segmented value={type} onChange={v => { setType(v); setBooking(''); }} options={[{ value: "in_stay", label: "In-stay" }, { value: "ad_hoc", label: "Extra cleaning" }]} />
      <Txt v="label">Property</Txt>
      {properties.isLoading || workers.isLoading ? <Loading /> : properties.isError || workers.isError ? <ErrorState onRetry={() => { properties.refetch(); workers.refetch(); }} /> : <View style={{ flexDirection: 'row', flexWrap: 'wrap', gap: spacing.sm }}>{(properties.data ?? []).map(p => <Chip key={p.id} label={p.name} selected={property === p.id} onPress={() => { setProperty(p.id); setWorker(''); setBooking(''); }} />)}</View>}
      <Input label="Service date (YYYY-MM-DD)" value={day} onChangeText={v => { setDay(v); setBooking(''); }} />
      <Txt v="label">Assigned worker</Txt><View style={{ flexDirection: 'row', flexWrap: 'wrap', gap: spacing.sm }}>{(workers.data ?? []).filter(u => Array.isArray(u.property_ids) && u.property_ids.includes(property)).map(u => <Chip key={u.id} label={`${u.name} (${u.role})`} selected={worker === u.id} onPress={() => setWorker(u.id)} />)}</View>
      {property && !(workers.data ?? []).some(u => Array.isArray(u.property_ids) && u.property_ids.includes(property)) ? <Txt>Assign a cleaner or supervisor to this property in Team first.</Txt> : null}
      <Txt v="label">Booking (optional)</Txt>
      {property && bookings.isError ? <ErrorState onRetry={bookings.refetch} /> : null}
      <View style={{ flexDirection: 'row', flexWrap: 'wrap', gap: spacing.sm }}><Chip label="No booking link" selected={!booking} onPress={() => setBooking('')} />{(bookings.data ?? []).filter(b => b.status === 'confirmed' && (type !== 'in_stay' || (b.check_in <= day && day < b.check_out))).map(b => <Chip key={b.id} label={`${b.guest_name} · ${fmtDate(b.check_in)}`} selected={booking === b.id} onPress={() => setBooking(b.id)} />)}</View>
      <Input label="Instructions" value={notes} onChangeText={setNotes} multiline />
      <Txt v="caption">This creates a separate job. Checkout cleaning and booking dates stay unchanged. Enter cleaner or supervisor pay on the next screen.</Txt>
      <Button testID="create-manual-cleaning" title="Create cleaning job" loading={busy} disabled={!property || !worker || !/^\d{4}-\d{2}-\d{2}$/.test(day)} onPress={save} />
    </ScrollView>
  </View>;
}
