import React, { useRef, useState } from "react";
import { View } from "react-native";
import { useQuery } from "@tanstack/react-query";
import { api } from "@/src/api";
import { useAuth } from "@/src/auth";
import { Button, Card, Chip, ErrorState, Input, Loading, Txt, useToast } from "@/src/ui";
import { spacing } from "@/src/theme";
import { fmtDate, todayISO } from "@/src/format";

export const payMoney = (v: number) => "₹" + (v ?? 0).toLocaleString("en-IN", { minimumFractionDigits: 2, maximumFractionDigits: 2 });
export const requestKey = () => `staff-${Date.now()}-${Math.random().toString(36).slice(2, 12)}`;
const cleanAmount = (v: string) => /^(0|[1-9]\d{0,7})(\.\d{1,2})?$/.test(v) && Number(v) <= 10000000;

export function StaffPayCard({ task, category, initial, onSaved }: { task?: any; category: "cleaner" | "supervisor"; initial?: any; onSaved?: () => void }) {
  const { user } = useAuth();
  const toast = useToast();
  const [record, setRecord] = useState<any>(initial);
  const [amount, setAmount] = useState(initial ? String(initial.amount) : "");
  const [worker, setWorker] = useState(initial?.worker_id ?? (category === "cleaner" ? task?.assigned_to : ""));
  const [reason, setReason] = useState("");
  const [action, setAction] = useState("payment");
  const [payment, setPayment] = useState("");
  const [paidOn, setPaidOn] = useState(todayISO());
  const [method, setMethod] = useState("Bank transfer");
  const [reference, setReference] = useState("");
  const [paymentId, setPaymentId] = useState("");
  const [busy, setBusy] = useState(false);
  const pending = useRef<{ signature: string; key: string } | null>(null);
  const staff = useQuery({ queryKey: ["cleaning-team"], queryFn: () => api.get<any[]>("/cleaning-team"), enabled: user?.role === "admin" && !!task });
  if (user?.role !== "admin") return null;
  const run = async (url: string, body: any) => {
    if (busy) return;
    const signature = JSON.stringify({ url, ...body });
    if (pending.current?.signature !== signature) pending.current = { signature, key: requestKey() };
    setBusy(true);
    try {
      const next = await api.post(url, { ...body, request_key: pending.current.key });
      setRecord(next); setAmount(String(next.amount)); setWorker(next.worker_id); setReason(""); setPayment("");
      pending.current = null; onSaved?.(); toast("Pay record saved");
    } catch (e: any) { toast(e.message, "error"); } finally { setBusy(false); }
  };
  const submit = (which: string) => run(`/staff-payouts/${record.id}/action`, { action: which, revision: record.revision, reason,
    ...(["payment", "adjust"].includes(which) ? { amount: which === "adjust" ? amount : payment } : {}),
    ...(["payment", "reverse_payment"].includes(which) ? { paid_on: paidOn, method, reference, payment_id: paymentId || null } : {}) });
  return <Card testID={`staff-pay-${category}`} style={{ gap: spacing.md }}>
    <Txt v="subtitle">{category === "cleaner" ? "Cleaner payout" : "Supervisor payout"}</Txt>
    <Txt v="caption">Independent register · no deduction from existing reports</Txt>
    {record ? <>
      <Txt>{record.worker_name} · {record.status}</Txt>
      <Txt>Agreed {payMoney(record.amount)} · Paid {payMoney(record.paid)} · Due {payMoney(record.outstanding)}</Txt>
    </> : <Txt v="caption">Not recorded. No fee is generated automatically.</Txt>}
    {(!record || record.state === "draft") && task ? <>
      <Txt v="label">Worker</Txt>
      {staff.isLoading ? <Loading /> : staff.isError ? <ErrorState onRetry={staff.refetch} /> : <View style={{ flexDirection: "row", flexWrap: "wrap", gap: spacing.sm }}>
        {(staff.data ?? []).filter(u => Array.isArray(u.property_ids) && u.property_ids.includes(task.property_id) && (category === "supervisor" ? u.role === "supervisor" : u.id === task.assigned_to)).map(u =>
          <Chip key={u.id} label={`${u.name} (${u.role})`} selected={worker === u.id} onPress={() => setWorker(u.id)} />)}
      </View>}
      <Input label="Agreed amount ₹ (0.00 for no payment)" value={amount} onChangeText={setAmount} keyboardType="decimal-pad" />
    </> : null}
    <Input label="Description / correction reason" value={reason} onChangeText={setReason} multiline />
    {(!record || record.state === "draft") && task ? <Button title="Save agreed pay" loading={busy} disabled={!worker || !reason.trim() || !cleanAmount(amount)} onPress={() => run("/staff-payouts", { task_id: task.id, worker_id: worker, category, amount, reason, revision: record?.revision ?? 0 })} /> : null}
    {record?.state === "draft" ? <Button title="Approve payable" disabled={busy || !reason.trim() || (task && task.status !== "completed")} onPress={() => submit("approve")} /> : null}
    {record?.state === "draft" && task?.status !== "completed" ? <Txt v="caption">Complete and review the job before approving pay.</Txt> : null}
    {record?.state === "approved" ? <>
      <View style={{ flexDirection: "row", flexWrap: "wrap", gap: spacing.sm }}>
        {[['payment', 'Record payment'], ['adjust', 'Correct agreed fee'], ['reverse_payment', 'Reverse payment']].map(([v, label]) => <Chip key={v} label={label} selected={action === v} onPress={() => setAction(v)} />)}
      </View>
      {action === "adjust" ? <Input label="Corrected agreed amount ₹" value={amount} onChangeText={setAmount} keyboardType="decimal-pad" /> : <>
        {action === "payment" ? <Input label="Payment amount ₹" value={payment} onChangeText={setPayment} keyboardType="decimal-pad" /> : <View style={{ gap: spacing.sm }}>{record.payments.filter((p: any) => p.amount > 0 && !record.payments.some((r: any) => r.reverses === p.id)).map((p: any) => <Chip key={p.id} label={`${fmtDate(p.date)} · ${payMoney(p.amount)}`} selected={paymentId === p.id} onPress={() => setPaymentId(p.id)} />)}</View>}
        <Input label="Payment / reversal date (YYYY-MM-DD)" value={paidOn} onChangeText={setPaidOn} />
        {action === "payment" ? <View style={{ flexDirection: "row", flexWrap: "wrap", gap: spacing.sm }}>{['Bank transfer', 'UPI', 'Cash', 'Other'].map(m => <Chip key={m} label={m} selected={method === m} onPress={() => setMethod(m)} />)}</View> : null}
        <Input label="Payment reference (optional)" value={reference} onChangeText={setReference} />
      </>}
      <Button title={action === "payment" ? "Record payment made" : action === "adjust" ? "Save audited correction" : "Reverse selected payment"} loading={busy} disabled={!reason.trim() || (action === "payment" && (!cleanAmount(payment) || Number(payment) <= 0)) || (action === "adjust" && !cleanAmount(amount)) || (action === "reverse_payment" && !paymentId)} onPress={() => submit(action)} />
      <Txt v="caption">This records payments made externally; it does not transfer money.</Txt>
    </> : null}
    {record && record.state !== "cancelled" && record.paid === 0 ? <Button title="Cancel pay record" variant="danger" disabled={busy || !reason.trim()} onPress={() => submit("cancel")} /> : null}
    {record?.state === "cancelled" ? <Button title="Return to draft" disabled={busy || !reason.trim()} onPress={() => submit("restore")} /> : null}
    {record?.payments?.length ? <View style={{ gap: spacing.sm }}><Txt v="label">Payment history</Txt>{record.payments.map((p: any) => <Txt key={p.id}>{fmtDate(p.date)} · {payMoney(p.amount)} · {p.method} {p.reference}{p.reverses ? " · Reversal" : ""}</Txt>)}</View> : null}
    {record?.history?.length ? <View style={{ gap: spacing.sm }}><Txt v="label">Audit history</Txt>{record.history.slice(-10).reverse().map((h: any, i: number) => <Txt v="caption" key={i}>{fmtDate(h.at)} · {h.action.replaceAll('_', ' ')} · {h.reason}</Txt>)}</View> : null}
    {record ? <Button title="Refresh pay record" variant="secondary" disabled={busy} onPress={async () => {
      try { const next = await api.get(`/staff-payouts/${record.id}`); setRecord(next); setAmount(String(next.amount)); setWorker(next.worker_id); pending.current = null; }
      catch (e: any) { toast(e.message, "error"); }
    }} /> : null}
  </Card>;
}
