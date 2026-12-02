"""Independent staff pay register. Never writes bookings, expenses or owner payouts."""
from decimal import Decimal
from datetime import datetime
from zoneinfo import ZoneInfo
import hashlib
import json
from typing import Literal
from bson import ObjectId
from fastapi import Depends, HTTPException, Query
from pydantic import BaseModel, Field, field_validator
from pymongo.errors import DuplicateKeyError
from validation import valid_date, month_bounds
from service_lease import business_lease


class MoneyInput(BaseModel):
    amount: Decimal = Field(ge=0, le=10000000, max_digits=10, decimal_places=2, allow_inf_nan=False)


class PayIn(MoneyInput):
    task_id: str
    worker_id: str
    category: Literal['cleaner', 'supervisor'] = 'cleaner'
    reason: str = Field(min_length=1, max_length=1000)
    revision: int = Field(default=0, ge=0)
    request_key: str = Field(pattern=r'^[A-Za-z0-9_-]{10,100}$')

    @field_validator('task_id', 'worker_id')
    @classmethod
    def canonical_id(cls, value):
        if not ObjectId.is_valid(value):
            raise ValueError('Choose a valid task or worker')
        return str(ObjectId(value))


class ActionIn(BaseModel):
    action: Literal['approve', 'adjust', 'cancel', 'restore', 'payment', 'reverse_payment']
    revision: int = Field(ge=0)
    request_key: str = Field(pattern=r'^[A-Za-z0-9_-]{10,100}$')
    reason: str = Field(min_length=1, max_length=1000)
    amount: Decimal | None = Field(default=None, ge=0, le=10000000, max_digits=10, decimal_places=2, allow_inf_nan=False)
    paid_on: str | None = None
    method: Literal['Bank transfer', 'UPI', 'Cash', 'Other'] = 'Bank transfer'
    reference: str = Field(default='', max_length=200)
    payment_id: str | None = Field(default=None, max_length=100)

    @field_validator('paid_on')
    @classmethod
    def day(cls, value):
        return valid_date(value) if value is not None else None


def paise(amount):
    return int(Decimal(str(amount)) * 100)


def fingerprint(body):
    data = body.model_dump(mode='json', exclude={'revision', 'request_key'})
    return hashlib.sha256(json.dumps(data, sort_keys=True).encode()).hexdigest()


def pay_id(task_id, category):
    return ObjectId(hashlib.sha256((task_id + ':' + category).encode()).hexdigest()[:24])


def view(row):
    result = {k: v for k, v in row.items() if k not in ('_id', 'requests')}
    result['id'] = str(row['_id'])
    paid = row.get('paid_paise', 0)
    amount = row['amount_paise']
    result.update(amount=amount / 100, paid=paid / 100,
                  outstanding=(amount - paid) / 100 if row['state'] == 'approved' else 0,
                  status=('Cancelled' if row['state'] == 'cancelled' else 'Draft' if row['state'] == 'draft'
                          else 'Paid' if paid == amount else 'Part-paid' if paid else 'Due'))
    result['payments'] = [{**p, 'amount': p['amount_paise'] / 100} for p in row.get('payments', [])]
    return result


def register_staff_payouts(api, db, admin_user, oid, now_iso):
    async def writer(user=Depends(admin_user)):
        async with business_lease(db, wait_seconds=2):
            yield user

    async def worker(uid, pid, supervisor=False):
        row = await db.users.find_one({'_id': oid(uid), 'active': True, 'property_ids': pid,
                                      'role': 'supervisor' if supervisor else {'$in': ['cleaner', 'supervisor']}})
        if not row:
            raise HTTPException(422, 'Choose an active worker assigned to this property')
        return row

    async def task(cid):
        row = await db.cleaning.find_one({'_id': oid(cid)})
        if not row:
            raise HTTPException(404, 'Cleaning job not found')
        if row.get('status') == 'cancelled':
            raise HTTPException(409, 'This cleaning job is cancelled')
        return row

    def replay(row, body):
        old = next((r for r in row.get('requests', []) if r['key'] == body.request_key), None)
        if old:
            if old['fingerprint'] != fingerprint(body):
                raise HTTPException(409, 'This request was already used for a different change')
            return True
        if len(row.get('requests', [])) >= 500:
            raise HTTPException(409, 'Record has reached its correction limit; contact support')
        if row.get('revision', 0) != body.revision:
            raise HTTPException(409, 'Pay record changed. Refresh before saving')
        return False

    async def persist(row, body, user, changes, event):
        history = {'action': event, 'reason': body.reason.strip(), 'actor_id': str(user['_id']), 'at': now_iso(),
                   'before': {k: row.get(k) for k in ('amount_paise', 'worker_id', 'state', 'paid_paise')},
                   'after': {k: changes.get(k, row.get(k)) for k in ('amount_paise', 'worker_id', 'state', 'paid_paise')}}
        result = await db.staff_payables.update_one({'_id': row['_id'], 'revision': row['revision']},
            {'$set': changes, '$inc': {'revision': 1}, '$push': {'history': history,
             'requests': {'key': body.request_key, 'fingerprint': fingerprint(body)}}})
        if not result.matched_count:
            raise HTTPException(409, 'Pay record changed. Refresh before saving')
        return view(await db.staff_payables.find_one({'_id': row['_id']}))

    @api.post('/staff-payouts')
    async def save(body: PayIn, user=Depends(writer)):
        if not body.reason.strip():
            raise HTTPException(422, 'Enter a reason or description')
        key = pay_id(body.task_id, body.category)
        old = await db.staff_payables.find_one({'_id': key})
        if old and replay(old, body):
            return view(old)
        c = await task(body.task_id)
        p = await db.properties.find_one({'_id': oid(c['property_id']), 'is_deleted': {'$ne': True}})
        if not p:
            raise HTTPException(422, 'Choose an active property')
        u = await worker(body.worker_id, c['property_id'], body.category == 'supervisor')
        if body.category == 'cleaner' and c.get('assigned_to') != body.worker_id:
            raise HTTPException(422, 'Cleaning pay must belong to the worker assigned to this job')
        if old and old['state'] != 'draft':
            raise HTTPException(409, 'Approved or cancelled pay requires an explicit correction')
        changes = dict(worker_id=body.worker_id, worker_name=u['name'], worker_role=u['role'], amount_paise=paise(body.amount))
        if not old or not old.get('charges'):
            changes['service_date'] = c['date']
        if old:
            return await persist(old, body, user, changes, 'edit_draft')
        if body.revision != 0:
            raise HTTPException(409, 'Pay record not found; refresh')
        row = dict(_id=key, task_id=body.task_id, property_id=c['property_id'], property_name=p['name'],
                   category=body.category, **changes, paid_paise=0, state='draft', revision=0,
                   charges=[], created_at=now_iso(), history=[{'action': 'create', 'actor_id': str(user['_id']),
                   'at': now_iso(), 'reason': body.reason.strip()}], payments=[],
                   requests=[{'key': body.request_key, 'fingerprint': fingerprint(body)}])
        try:
            await db.staff_payables.insert_one(row)
        except DuplicateKeyError:
            current = await db.staff_payables.find_one({'_id': key})
            if not replay(current, body):
                raise HTTPException(409, 'Pay record already exists; refresh')
            return view(current)
        return view(row)

    @api.get('/staff-payouts/task/{cid}')
    async def task_pay(cid: str, user=Depends(admin_user)):
        if not await db.cleaning.find_one({'_id': oid(cid)}):
            raise HTTPException(404, 'Cleaning job not found')
        return [view(r) async for r in db.staff_payables.find({'task_id': str(oid(cid))})]

    @api.get('/staff-payouts/{pid}')
    async def detail(pid: str, user=Depends(admin_user)):
        row = await db.staff_payables.find_one({'_id': oid(pid)})
        if not row:
            raise HTTPException(404, 'Pay record not found')
        return view(row)

    @api.post('/staff-payouts/{pid}/action')
    async def action(pid: str, body: ActionIn, user=Depends(writer)):
        row = await db.staff_payables.find_one({'_id': oid(pid)})
        if not row:
            raise HTTPException(404, 'Pay record not found')
        if not body.reason.strip():
            raise HTTPException(422, 'Enter a reason')
        if replay(row, body):
            return view(row)
        changes = {}
        today = datetime.now(ZoneInfo('Asia/Kolkata')).date().isoformat()
        if body.action == 'approve':
            c = await task(row['task_id'])
            if c['status'] != 'completed' or row['state'] != 'draft':
                raise HTTPException(409, 'Complete and review the job before approving pay')
            await worker(row['worker_id'], row['property_id'], row['category'] == 'supervisor')
            if row['category'] == 'cleaner' and c.get('assigned_to') != row['worker_id']:
                raise HTTPException(409, 'Worker changed. Correct the draft pay first')
            if not row['charges'] and row['service_date'] != c['date']:
                raise HTTPException(409, 'Job date changed. Save the draft again before approving')
            if row['service_date'] > today:
                raise HTTPException(422, 'Cannot approve future work')
            changes.update(state='approved', approved_at=now_iso(), charges=row['charges'] + [dict(
                id=body.request_key, date=max(row['service_date'], row['charges'][-1]['date']) if row['charges'] else row['service_date'], amount_paise=row['amount_paise'])])
        elif body.action == 'adjust':
            if row['state'] != 'approved' or body.amount is None or paise(body.amount) < row['paid_paise']:
                raise HTTPException(422, 'Approved amount cannot be less than payments; reverse incorrect payments first')
            changes['amount_paise'] = paise(body.amount)
            changes['charges'] = row['charges'] + [dict(id=body.request_key, date=today, amount_paise=paise(body.amount) - row['amount_paise'])]
        elif body.action == 'cancel':
            if row['paid_paise'] or row['state'] == 'cancelled':
                raise HTTPException(409, 'Reverse recorded payments before cancelling pay')
            changes['state'] = 'cancelled'
            if row['state'] == 'approved':
                changes['charges'] = row['charges'] + [dict(id=body.request_key, date=today, amount_paise=-row['amount_paise'])]
        elif body.action == 'restore':
            if row['state'] != 'cancelled' or row['paid_paise']:
                raise HTTPException(409, 'Only cancelled unpaid records can return to draft')
            changes['state'] = 'draft'
        else:
            if row['state'] != 'approved' or not body.paid_on:
                raise HTTPException(422, 'Approve pay and enter a payment date first')
            if body.paid_on > today or body.paid_on < row['service_date']:
                raise HTTPException(422, 'Payment date must be between the service date and today')
            if body.action == 'payment':
                amount = paise(body.amount) if body.amount is not None else 0
                if amount <= 0 or amount > row['amount_paise'] - row['paid_paise']:
                    raise HTTPException(422, 'Payment must be positive and no greater than the amount due')
                event = dict(id=body.request_key, amount_paise=amount, date=body.paid_on, method=body.method,
                             reference=body.reference, reason=body.reason.strip(), recorded_at=now_iso())
            else:
                original = next((p for p in row['payments'] if p['id'] == body.payment_id and p['amount_paise'] > 0), None)
                if not original or any(p.get('reverses') == body.payment_id for p in row['payments']):
                    raise HTTPException(409, 'Payment not found or already reversed')
                if body.paid_on < original['date']:
                    raise HTTPException(422, 'Reversal date cannot precede the original payment')
                event = dict(id=body.request_key, amount_paise=-original['amount_paise'], date=body.paid_on,
                             method=original['method'], reference=body.reference, reverses=body.payment_id,
                             reason=body.reason.strip(), recorded_at=now_iso())
            timeline = {}
            for charge in row['charges']:
                timeline[charge['date']] = timeline.get(charge['date'], 0) + charge['amount_paise']
            for payment in row['payments'] + [event]:
                timeline[payment['date']] = timeline.get(payment['date'], 0) - payment['amount_paise']
            balance = 0
            for day in sorted(timeline):
                balance += timeline[day]
                if balance < 0:
                    raise HTTPException(422, 'Payment date would exceed the approved balance on that date')
            changes.update(paid_paise=row['paid_paise'] + event['amount_paise'], payments=row['payments'] + [event])
        return await persist(row, body, user, changes, body.action)

    @api.get('/staff-payouts')
    async def report(month: str, category: Literal['cleaner', 'supervisor'] = 'cleaner',
                     property_id: str | None = None, worker_id: str | None = None,
                     page: int = Query(default=0, ge=0, le=10000), user=Depends(admin_user)):
        start, end = month_bounds(month)
        query = {'category': category, 'service_date': {'$lt': end}}
        for key, value in [('property_id', property_id), ('worker_id', worker_id)]:
            if value:
                query[key] = str(oid(value))
        opening = accrued = payments = 0
        rows, count = [], 0
        async for row in db.staff_payables.find(query).sort([('service_date', -1), ('_id', 1)]):
            before = sum(p['amount_paise'] for p in row['payments'] if p['date'] < start)
            during = sum(p['amount_paise'] for p in row['payments'] if start <= p['date'] < end)
            old_charges = sum(c['amount_paise'] for c in row['charges'] if c['date'] < start)
            new_charges = sum(c['amount_paise'] for c in row['charges'] if start <= c['date'] < end)
            due = old_charges + new_charges - before - during
            opening += old_charges - before
            accrued += new_charges
            payments += during
            # Show work for this month, this month's payments and older unpaid balances.
            if row['service_date'] >= start or during or new_charges or due:
                if page * 50 <= count < (page + 1) * 50:
                    rows.append(view(row))
                count += 1
        return dict(month=month, category=category, rows=rows, page=page, total=count,
                    opening_balance=opening / 100, approved_work=accrued / 100,
                    paid_in_month=payments / 100, closing_balance=(opening + accrued - payments) / 100,
                    note='Independent staff register. Original approved work uses the service date; later fee corrections use the correction date. Payments use the payment date. Existing financial reports are unchanged.')
