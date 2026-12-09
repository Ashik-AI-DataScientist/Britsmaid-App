import React, { useState } from 'react';
import { Platform, ScrollView, View } from 'react-native';
import { useLocalSearchParams, useRouter } from 'expo-router';
import { useQuery } from '@tanstack/react-query';
import { api, authenticatedBlob } from '@/src/api';
import { useAuth } from '@/src/auth';
import { Button, Card, ErrorState, Header, Loading, Txt, useToast } from '@/src/ui';
import { DateField } from '@/src/components/DateField';
import { fmtDate, todayISO } from '@/src/format';
import { spacing } from '@/src/theme';

export default function GuestRecords() {
  const { property_id } = useLocalSearchParams<{ property_id: string }>();
  const { user } = useAuth();
  const router = useRouter();
  const toast = useToast();
  const today = todayISO();
  const [start, setStart] = useState(today.slice(0, 7) + '-01');
  const [end, setEnd] = useState(today);
  const [range, setRange] = useState<{ start: string; end: string } | null>(null);
  const [downloading, setDownloading] = useState(false);
  const query = range ? `start=${encodeURIComponent(range.start)}&end=${encodeURIComponent(range.end)}` : '';
  const path = `/properties/${encodeURIComponent(property_id || '')}/guest-register`;
  const records = useQuery({ queryKey: ['guest-register', property_id, range],
    queryFn: () => api.get<any>(`${path}?${query}`), enabled: user?.role === 'admin' && !!property_id && !!range });
  const download = async () => {
    setDownloading(true);
    try {
      const blob = await authenticatedBlob(`${path}.pdf?${query}`, 120000);
      const name = `Britsmaid-guest-stays-${range!.start}-${range!.end}.pdf`;
      if (Platform.OS === 'web') {
        const url = URL.createObjectURL(blob);
        const link = document.createElement('a');
        link.href = url; link.download = name; link.click();
        setTimeout(() => URL.revokeObjectURL(url), 60000);
      } else {
        const { File, Paths } = await import('expo-file-system');
        const Sharing = await import('expo-sharing');
        if (!await Sharing.isAvailableAsync()) throw new Error('PDF sharing is unavailable on this device. Please use the web app.');
        const file = new File(Paths.cache, name);
        try {
          file.create({ overwrite: true });
          file.write(new Uint8Array(await blob.arrayBuffer()));
          await Sharing.shareAsync(file.uri, { mimeType: 'application/pdf', UTI: 'com.adobe.pdf' });
        } finally { if (file.exists) file.delete(); }
      }
    } catch (error: any) { toast(error.message, 'error'); }
    finally { setDownloading(false); }
  };
  if (user?.role !== 'admin') return <View><Header back title="Guest stay records" /><Txt>Admin access required.</Txt></View>;
  return <View style={{ flex: 1 }}>
    <Header back title="Guest stay records" subtitle={records.data?.property_name} />
    <ScrollView contentContainerStyle={{ padding: spacing.lg, paddingBottom: 60, gap: spacing.md }}>
      <Card style={{ gap: spacing.sm }}>
        <DateField testID="guest-register-start" label="Stay from" value={start} onChange={setStart} />
        <DateField testID="guest-register-end" label="Stay to" value={end} onChange={setEnd} min={start} />
        <Button title="Find stays" disabled={downloading || !start || !end} onPress={() => {
          if (!/^\d{4}-\d{2}-\d{2}$/.test(start) || !/^\d{4}-\d{2}-\d{2}$/.test(end) || start > end) {
            toast('Enter a valid date range in YYYY-MM-DD format.', 'error'); return;
          }
          if (range?.start === start && range.end === end) void records.refetch();
          else setRange({ start, end });
        }} />
        <Txt v="caption">Includes confirmed stays overlapping the selected dates. Arrival is shown separately.</Txt>
      </Card>
      {range && records.isLoading ? <Loading /> : null}
      {records.isError ? <ErrorState message={records.error.message} onRetry={records.refetch} /> : null}
      {records.data && !records.isError ? <>
        <Txt>{records.data.stays.length} stay(s) · {range!.start} to {range!.end}</Txt>
        {records.data.stays.length ? <Button title={downloading ? 'Preparing PDF…' : 'Download stays and IDs PDF'} disabled={downloading} onPress={download} /> : <Txt>No stays found for these dates.</Txt>}
        {records.data.stays.map((stay: any) => <Card key={stay.id} style={{ gap: spacing.sm }}>
          <Txt v="subtitle">{stay.guest_name || 'Guest'}</Txt>
          <Txt>{fmtDate(stay.check_in)} – {fmtDate(stay.check_out)}</Txt>
          <Txt>{stay.guests} guest(s) · {stay.available_ids} current ID(s) available</Txt>
          <Txt>{stay.guest_checked_in_at ? 'Check-in recorded' : 'Check-in not recorded'}</Txt>
          <Button title="Open stay and IDs" variant="secondary" onPress={() => router.push(`/guests?booking_id=${stay.id}`)} />
        </Card>)}
      </> : null}
    </ScrollView>
  </View>;
}
