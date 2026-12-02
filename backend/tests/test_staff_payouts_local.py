"""Synthetic, isolated staff register and assignment regression checks."""
import asyncio
from copy import deepcopy
from datetime import date, timedelta
from uuid import uuid4
import pytest
from bson import ObjectId
from test_role_security_local import ctx, auth, server


def key():
    return uuid4().hex


async def save(ctx, **extra):
    body = dict(task_id=ctx['cid'], worker_id=str(ctx['users']['cleaner']['_id']), category='cleaner',
                amount='500.25', reason='Agreed per job', request_key=key(), revision=0)
    body.update(extra)
    r = await ctx['client'].post('/api/staff-payouts', headers=auth(ctx), json=body)
    return r, body


async def act(ctx, row, action, **extra):
    body = dict(action=action, revision=row['revision'], request_key=key(), reason='Admin action')
    body.update(extra)
    r = await ctx['client'].post('/api/staff-payouts/' + row['id'] + '/action', headers=auth(ctx), json=body)
    return r, body


async def approved(ctx, **extra):
    await ctx['db'].cleaning.update_one({'_id': ObjectId(ctx['cid'])}, {'$set': {'status': 'completed'}})
    r, _ = await save(ctx, **extra)
    assert r.status_code == 200, r.text
    r, _ = await act(ctx, r.json(), 'approve')
    assert r.status_code == 200, r.text
    return r.json()


@pytest.mark.asyncio
async def test_manual_jobs_preserve_booking_checkout_and_retry_identity(ctx):
    c = ctx['client']; db = ctx['db']
    booking_before = deepcopy(await db.bookings.find_one({'_id': ObjectId(ctx['bid'])}))
    original = deepcopy(await db.cleaning.find_one({'_id': ObjectId(ctx['cid'])}))
    await server.ensure_cleaning(ctx['p1'], ctx['bid'], booking_before['check_out'])
    auto = await db.cleaning.find_one({'booking_id': ctx['bid']})
    body = dict(property_id=ctx['p1'], date=booking_before['check_in'], task_type='in_stay', linked_booking_id=ctx['bid'],
                assigned_to=str(ctx['users']['supervisor']['_id']), request_key=key(), notes='During stay')
    a = await c.post('/api/cleaning', json=body, headers=auth(ctx))
    b = await c.post('/api/cleaning', json=body, headers=auth(ctx))
    assert a.status_code == b.status_code == 200, a.text
    assert a.json()['id'] == b.json()['id'] and a.json()['booking_id'] is None
    assert a.json()['linked_booking_id'] == ctx['bid']
    clash = await c.post('/api/cleaning', json={**body, 'notes': 'Different'}, headers=auth(ctx))
    assert clash.status_code == 409
    second = await c.post('/api/cleaning', json={**body, 'request_key': key()}, headers=auth(ctx))
    assert second.json()['id'] != a.json()['id']
    await server.ensure_cleaning(ctx['p1'], ctx['bid'], booking_before['check_out'])
    assert await db.cleaning.find_one({'_id': auto['_id']}) == auto
    assert await db.cleaning.find_one({'_id': ObjectId(ctx['cid'])}) == original
    assert await db.bookings.find_one({'_id': booking_before['_id']}) == booking_before
    assert await db.staff_payables.count_documents({}) == 0


@pytest.mark.asyncio
@pytest.mark.parametrize('worker', ['cleaner', 'supervisor'])
async def test_assign_both_roles_only_property_members(ctx, worker):
    uid = str(ctx['users'][worker]['_id']); c = ctx['client']
    r = await c.put('/api/cleaning/' + ctx['cid'], json={'assigned_to': uid}, headers=auth(ctx))
    assert r.status_code == 200
    for field in [{'property_ids': [ctx['p2']]}, {'active': False}, {'role': 'owner'}]:
        original = deepcopy(await ctx['db'].users.find_one({'_id': ObjectId(uid)}))
        await ctx['db'].users.update_one({'_id': ObjectId(uid)}, {'$set': field})
        r = await c.put('/api/cleaning/' + ctx['cid'], json={'assigned_to': uid}, headers=auth(ctx))
        assert r.status_code == 422
        r = await c.post('/api/cleaning/' + ctx['cid'] + '/admin-action', json={'assigned_to': uid, 'action': 'reassign', 'note': 'Reassign'}, headers=auth(ctx))
        assert r.status_code == 422
        await ctx['db'].users.replace_one({'_id': ObjectId(uid)}, original)


@pytest.mark.asyncio
async def test_supervisor_work_requires_independent_review(ctx):
    uid = str(ctx['users']['supervisor']['_id'])
    await ctx['db'].cleaning.update_one({'_id': ObjectId(ctx['cid'])}, {'$set': {'assigned_to': uid, 'submitted_by': uid, 'status': 'awaiting_review'}})
    path = '/api/cleaning/' + ctx['cid'] + '/review'
    r = await ctx['client'].post(path, json={'approved': True}, headers=auth(ctx, 'supervisor'))
    assert r.status_code == 403
    r = await ctx['client'].post(path, json={'approved': True}, headers=auth(ctx))
    assert r.status_code == 200
    row = await approved(ctx, worker_id=uid)
    assert row['worker_role'] == 'supervisor' and row['category'] == 'cleaner'
    assert await ctx['db'].staff_payables.count_documents({}) == 1


@pytest.mark.asyncio
async def test_no_automatic_deductions_or_existing_record_changes(ctx):
    db = ctx['db']; c = ctx['client']; month = date.today().isoformat()[:7]
    paths = ['/api/reports/ota?month=' + month, '/api/reports/settlement?property_id=' + ctx['p1'] + '&month=' + month, '/api/dashboard']
    before_reports = [(await c.get(p, headers=auth(ctx))).json() for p in paths]
    await db.cleaning.update_one({'_id': ObjectId(ctx['cid'])}, {'$set': {'status': 'completed'}})
    await db.guest_ids.insert_one({'booking_id': ctx['bid'], 'guest_number': 1, 'active': True, 'storage_key': 'synthetic-private-key'})
    await db.booking_history.insert_one({'booking_id': ctx['bid'], 'note': 'Synthetic retained history'})
    before = {name: deepcopy(await db[name].find({}).to_list(None)) for name in ['bookings', 'cleaning', 'guest_ids', 'booking_history', 'expenses', 'payouts']}
    row = await approved(ctx)
    paid, body = await act(ctx, row, 'payment', amount='500.25', paid_on=date.today().isoformat())
    assert paid.status_code == 200, paid.text
    retry = await c.post('/api/staff-payouts/' + row['id'] + '/action', headers=auth(ctx), json=body)
    assert retry.status_code == 200 and len(retry.json()['payments']) == 1
    for name, saved in before.items():
        assert await db[name].find({}).to_list(None) == saved
    for path, saved in zip(paths, before_reports):
        assert (await c.get(path, headers=auth(ctx))).json() == saved
    for role in ['owner', 'cleaner', 'supervisor']:
        text = (await c.get('/api/cleaning/' + ctx['cid'], headers=auth(ctx, role))).text
        assert 'amount_paise' not in text and 'paid_paise' not in text


@pytest.mark.asyncio
@pytest.mark.parametrize('role', ['owner', 'cleaner', 'supervisor', 'other_owner', 'other_cleaner'])
async def test_register_admin_only(ctx, role):
    row = await approved(ctx)
    for method, path, body in [('GET', '/staff-payouts?month=2026-12', None), ('GET', '/staff-payouts/' + row['id'], None),
        ('GET', '/staff-payouts/task/' + ctx['cid'], None), ('POST', '/staff-payouts', dict(task_id=ctx['cid'], worker_id=row['worker_id'], amount=1, reason='test', request_key=key())),
        ('POST', '/staff-payouts/' + row['id'] + '/action', dict(action='cancel', revision=1, request_key=key(), reason='test'))]:
        r = await ctx['client'].request(method, '/api' + path, headers=auth(ctx, role), json=body)
        assert r.status_code == 403


@pytest.mark.asyncio
@pytest.mark.parametrize('amount', ['-0.01', 'NaN', 'Infinity', '0.001', '10000000.01'])
async def test_invalid_money(ctx, amount):
    r, _ = await save(ctx, amount=amount)
    assert r.status_code == 422


@pytest.mark.asyncio
@pytest.mark.parametrize('amount', ['0.00', '0.01', '500.25', '10000000.00'])
async def test_exact_money_boundaries(ctx, amount):
    row = await approved(ctx, amount=amount)
    assert row['amount'] == float(amount)
    if float(amount):
        r, _ = await act(ctx, row, 'payment', amount=amount, paid_on=date.today().isoformat())
        assert r.status_code == 200 and r.json()['status'] == 'Paid'
    else:
        assert row['status'] == 'Paid'


@pytest.mark.asyncio
async def test_partial_payment_replay_conflicts_overpay_and_reversal(ctx):
    row = await approved(ctx)
    r, body = await act(ctx, row, 'payment', amount='300.10', paid_on=date.today().isoformat())
    assert r.status_code == 200 and r.json()['outstanding'] == 200.15
    current = r.json()
    stale, _ = await act(ctx, row, 'payment', amount='1', paid_on=date.today().isoformat())
    assert stale.status_code == 409
    for amount in ['200.16', '0']:
        r, _ = await act(ctx, current, 'payment', amount=amount, paid_on=date.today().isoformat())
        assert r.status_code == 422
    r = await ctx['client'].post('/api/staff-payouts/' + row['id'] + '/action', json={**body, 'amount': '20'}, headers=auth(ctx))
    assert r.status_code == 409
    for action, extra in [('adjust', {'amount': '200'}), ('cancel', {})]:
        r, _ = await act(ctx, current, action, **extra)
        assert r.status_code in (409, 422)
    r, _ = await act(ctx, current, 'reverse_payment', paid_on=date.today().isoformat(), payment_id=body['request_key'])
    assert r.status_code == 200 and r.json()['paid'] == 0
    reversed_row = r.json()
    r, _ = await act(ctx, reversed_row, 'reverse_payment', paid_on=date.today().isoformat(), payment_id=body['request_key'])
    assert r.status_code == 409
    r, _ = await act(ctx, reversed_row, 'cancel')
    assert r.status_code == 200 and r.json()['status'] == 'Cancelled'
    r, _ = await act(ctx, r.json(), 'restore')
    assert r.status_code == 200 and r.json()['status'] == 'Draft' and len(r.json()['payments']) == 2


@pytest.mark.asyncio
async def test_concurrent_create_and_payment_are_single_effect(ctx):
    body = dict(task_id=ctx['cid'], worker_id=str(ctx['users']['cleaner']['_id']), amount='500.25', reason='Concurrency', request_key=key())
    responses = await asyncio.gather(*[ctx['client'].post('/api/staff-payouts', json=body, headers=auth(ctx)) for _ in range(3)])
    assert all(r.status_code == 200 for r in responses)
    assert len({r.json()['id'] for r in responses}) == 1
    await ctx['db'].cleaning.update_one({'_id': ObjectId(ctx['cid'])}, {'$set': {'status': 'completed'}})
    r, _ = await act(ctx, responses[0].json(), 'approve'); row = r.json()
    payload = dict(action='payment', amount='400', paid_on=date.today().isoformat(), reason='Concurrent', revision=row['revision'])
    a, b = await asyncio.gather(*[ctx['client'].post('/api/staff-payouts/' + row['id'] + '/action', json={**payload, 'request_key': key()}, headers=auth(ctx)) for _ in range(2)])
    assert sorted([a.status_code, b.status_code]) == [200, 409]
    final = (await ctx['client'].get('/api/staff-payouts/' + row['id'], headers=auth(ctx))).json()
    assert final['paid'] == 400 and len(final['payments']) == 1


@pytest.mark.asyncio
async def test_cross_month_reconciliation_filters_and_old_worker_history(ctx):
    old_day = (date.today().replace(day=1) - timedelta(days=1)).isoformat()
    await ctx['db'].cleaning.update_one({'_id': ObjectId(ctx['cid'])}, {'$set': {'date': old_day}})
    row = await approved(ctx)
    r, _ = await act(ctx, row, 'payment', amount='200.15', paid_on=date.today().isoformat())
    assert r.status_code == 200
    month = date.today().isoformat()[:7]
    async def report(suffix=''):
        response = await ctx['client'].get('/api/staff-payouts?month=' + month + suffix, headers=auth(ctx))
        assert response.status_code == 200, response.text
        return response.json()
    current = await report()
    assert [current[k] for k in ['opening_balance', 'approved_work', 'paid_in_month', 'closing_balance']] == [500.25, 0, 200.15, 300.1]
    prior = (await ctx['client'].get('/api/staff-payouts?month=' + old_day[:7], headers=auth(ctx))).json()
    assert prior['approved_work'] == 500.25 and prior['paid_in_month'] == 0 and prior['closing_balance'] == 500.25
    assert (await report('&category=supervisor'))['total'] == 0
    assert (await report('&property_id=' + ctx['p2']))['total'] == 0
    assert (await report('&worker_id=' + str(ctx['users']['supervisor']['_id'])))['total'] == 0
    await ctx['db'].users.update_one({'_id': ObjectId(row['worker_id'])}, {'$set': {'active': False, 'name': 'Changed', 'property_ids': []}})
    current_row = r.json()
    r, _ = await act(ctx, current_row, 'payment', amount='300.10', paid_on=date.today().isoformat())
    assert r.status_code == 200 and r.json()['worker_name'] == 'cleaner'
    assert (await report())['closing_balance'] == 0


@pytest.mark.asyncio
async def test_pay_requires_completion_and_valid_assignee_and_reassignment_preserves_due(ctx):
    r, body = await save(ctx)
    assert r.status_code == 200
    r, _ = await act(ctx, r.json(), 'approve')
    assert r.status_code == 409
    r, _ = await save(ctx, worker_id=str(ctx['users']['supervisor']['_id']))
    assert r.status_code == 422
    row = await approved(ctx)
    await ctx['db'].cleaning.update_one({'_id': ObjectId(ctx['cid'])}, {'$set': {'status': 'pending'}})
    r = await ctx['client'].put('/api/cleaning/' + ctx['cid'], headers=auth(ctx), json={'assigned_to': str(ctx['users']['supervisor']['_id'])})
    assert r.status_code == 409
    r = await ctx['client'].put('/api/cleaning/' + ctx['cid'], headers=auth(ctx), json={'assigned_to': None})
    assert r.status_code == 409
    final = await ctx['db'].staff_payables.find_one({'_id': ObjectId(row['id'])})
    assert final['worker_id'] == body['worker_id'] and final['amount_paise'] == 50025


@pytest.mark.asyncio
async def test_supervision_fee_is_explicit_and_unique(ctx):
    row = await approved(ctx)
    r, body = await save(ctx, category='supervisor', worker_id=str(ctx['users']['supervisor']['_id']), amount='100')
    assert r.status_code == 200 and r.json()['id'] != row['id']
    again = await ctx['client'].post('/api/staff-payouts', json=body, headers=auth(ctx))
    assert again.json()['id'] == r.json()['id']
    assert await ctx['db'].staff_payables.count_documents({}) == 2
    r, _ = await save(ctx, category='supervisor')
    assert r.status_code == 422


@pytest.mark.asyncio
@pytest.mark.parametrize('month', ['2026-13', '2026-00', 'bad', '2026-2'])
async def test_bad_month(ctx, month):
    assert (await ctx['client'].get('/api/staff-payouts?month=' + month, headers=auth(ctx))).status_code == 422


@pytest.mark.asyncio
async def test_invalid_manual_booking_dates_and_no_duplicate_checkout(ctx):
    body = dict(property_id=ctx['p1'], assigned_to=str(ctx['users']['cleaner']['_id']), date=date.today().isoformat(), request_key=key(), task_type='in_stay')
    for changes in [{'date': '2026-02-30'}, {'linked_booking_id': str(ObjectId())}, {'property_id': ctx['p2'], 'linked_booking_id': ctx['bid']},
                    {'linked_booking_id': ctx['bid'], 'date': '2020-01-01'}, {'assigned_to': str(ctx['users']['other_cleaner']['_id'])}]:
        r = await ctx['client'].post('/api/cleaning', json={**body, **changes}, headers=auth(ctx))
        assert r.status_code == 422, r.text


@pytest.mark.asyncio
async def test_adjustments_and_cancellation_keep_cash_history_and_month_balances(ctx):
    old_day = (date.today().replace(day=1) - timedelta(days=1)).isoformat()
    await ctx['db'].cleaning.update_one({'_id': ObjectId(ctx['cid'])}, {'$set': {'date': old_day}})
    row = await approved(ctx)
    r, payment = await act(ctx, row, 'payment', amount='100', paid_on=old_day)
    assert r.status_code == 200
    r, _ = await act(ctx, r.json(), 'reverse_payment', payment_id=payment['request_key'], paid_on=date.today().isoformat())
    assert r.status_code == 200
    r, _ = await act(ctx, r.json(), 'cancel'); assert r.status_code == 200
    prior = (await ctx['client'].get('/api/staff-payouts?month=' + old_day[:7], headers=auth(ctx))).json()
    now = (await ctx['client'].get('/api/staff-payouts?month=' + date.today().isoformat()[:7], headers=auth(ctx))).json()
    assert prior['closing_balance'] == now['opening_balance'] == 400.25
    assert now['paid_in_month'] == -100 and now['approved_work'] == -500.25 and now['closing_balance'] == 0


@pytest.mark.asyncio
async def test_fee_adjustment_is_audited_and_cannot_allow_backdated_overpayment(ctx):
    prior = (date.today().replace(day=1) - timedelta(days=1)).isoformat()
    await ctx['db'].cleaning.update_one({'_id': ObjectId(ctx['cid'])}, {'$set': {'date': prior}})
    row = await approved(ctx, amount='100')
    r, _ = await act(ctx, row, 'adjust', amount='200')
    assert r.status_code == 200 and len(r.json()['charges']) == 2
    assert r.json()['history'][-1]['before']['amount_paise'] == 10000
    adjusted = r.json()
    r, _ = await act(ctx, adjusted, 'payment', amount='150', paid_on=prior)
    assert r.status_code == 422
    r, _ = await act(ctx, adjusted, 'payment', amount='150', paid_on=date.today().isoformat())
    assert r.status_code == 200 and r.json()['outstanding'] == 50


@pytest.mark.asyncio
async def test_pagination_keeps_complete_summary_and_cancelled_reopen_no_loss(ctx):
    row = await approved(ctx)
    source = await ctx['db'].staff_payables.find_one({'_id': ObjectId(row['id'])})
    for n in range(51):
        await ctx['db'].staff_payables.insert_one({**source, '_id': ObjectId(), 'task_id': str(ObjectId())})
    url = '/api/staff-payouts?month=' + date.today().isoformat()[:7]
    first = (await ctx['client'].get(url, headers=auth(ctx))).json()
    second = (await ctx['client'].get(url + '&page=1', headers=auth(ctx))).json()
    assert first['total'] == second['total'] == 52 and len(first['rows']) == 50 and len(second['rows']) == 2
    assert not {r['id'] for r in first['rows']} & {r['id'] for r in second['rows']}
    assert first['approved_work'] == second['approved_work'] == 26013
    await ctx['db'].cleaning.update_one({'_id': ObjectId(ctx['cid'])}, {'$set': {'status': 'cancelled'}})
    retained = (await ctx['client'].get('/api/staff-payouts/' + row['id'], headers=auth(ctx))).json()
    assert retained['outstanding'] == 500.25
    r, _ = await act(ctx, retained, 'payment', amount='50', paid_on=date.today().isoformat())
    assert r.status_code == 200


@pytest.mark.asyncio
async def test_draft_date_change_requires_resave_and_historical_role_change_does_not_move_pay(ctx):
    r, _ = await save(ctx); draft = r.json()
    prior = (date.today() - timedelta(days=1)).isoformat()
    await ctx['db'].cleaning.update_one({'_id': ObjectId(ctx['cid'])}, {'$set': {'date': prior, 'status': 'completed'}})
    r, _ = await act(ctx, draft, 'approve'); assert r.status_code == 409
    r, _ = await save(ctx, revision=draft['revision']); assert r.status_code == 200 and r.json()['service_date'] == prior
    r, _ = await act(ctx, r.json(), 'approve'); assert r.status_code == 200
    approved_row = r.json()
    await ctx['db'].users.update_one({'_id': ObjectId(approved_row['worker_id'])}, {'$set': {'role': 'supervisor'}})
    current = (await ctx['client'].get('/api/staff-payouts/' + approved_row['id'], headers=auth(ctx))).json()
    assert current['category'] == 'cleaner' and current['worker_role'] == 'cleaner'


@pytest.mark.asyncio
@pytest.mark.parametrize('paid_on', ['2020-01-01', '2999-01-01', '2026-02-30'])
async def test_payment_date_validation(ctx, paid_on):
    row = await approved(ctx)
    r, _ = await act(ctx, row, 'payment', amount='1', paid_on=paid_on)
    assert r.status_code == 422


@pytest.mark.asyncio
async def test_case_variants_cannot_create_duplicate_payables_or_hide_task_records(ctx):
    first, body = await save(ctx)
    assert first.status_code == 200
    retry = await ctx['client'].post('/api/staff-payouts', headers=auth(ctx), json={**body,
        'task_id': body['task_id'].upper(), 'worker_id': body['worker_id'].upper()})
    assert retry.status_code == 200 and retry.json()['id'] == first.json()['id']
    assert await ctx['db'].staff_payables.count_documents({}) == 1
    records = await ctx['client'].get('/api/staff-payouts/task/' + ctx['cid'].upper(), headers=auth(ctx))
    assert len(records.json()) == 1 and records.json()[0]['id'] == first.json()['id']
