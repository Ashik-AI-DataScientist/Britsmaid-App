"""Owner privacy and expense reconciliation with synthetic in-memory records."""
from copy import deepcopy
from datetime import date
import json
from bson import ObjectId
import pytest
from test_role_security_local import ctx, auth, server
from owner_finance import owner_statement, owner_allocation


async def seed(ctx):
    day=date.today().isoformat()
    private=dict(id='private-revenue-0001',title='PRIVATE-BRITSMAID-SERVICE',amount=1234,tax=24,fee=10,owner_percent=80,owner_amount=0,service_date=day,status='received',notes='PRIVATE-NOTE')
    shared=dict(id='shared-revenue-0001',title='Owner shared add-on',amount=100,tax=0,fee=0,owner_percent=50,owner_amount=None,service_date=day,status='received',notes='Shared service')
    await ctx['db'].bookings.update_one({'_id':ObjectId(ctx['bid'])},{'$set':{'ota':'Direct','additional_revenue':[private,shared],'revenue_history':[{'before':private,'after':shared}]}})
    return private,shared


@pytest.mark.asyncio
async def test_owner_booking_lists_and_detail_do_not_expose_private_revenue_or_history(ctx):
    await seed(ctx)
    c=ctx['client']
    for path in ['/api/bookings','/api/bookings/'+ctx['bid']]:
        owner=await c.get(path,headers=auth(ctx,'owner'))
        assert owner.status_code==200
        assert 'PRIVATE-' not in owner.text and 'revenue_history' not in owner.text
        assert 'Owner shared add-on' in owner.text
        assert 'PRIVATE-BRITSMAID-SERVICE' in (await c.get(path,headers=auth(ctx))).text


@pytest.mark.asyncio
async def test_owner_totals_insights_and_pdf_audience_exclude_zero_allocation(ctx):
    await seed(ctx)
    c=ctx['client'];month=date.today().isoformat()[:7]
    url='/api/reports/settlement?property_id='+ctx['p1']+'&month='+month
    admin=(await c.get(url,headers=auth(ctx))).json()
    owner=(await c.get(url,headers=auth(ctx,'owner'))).json()
    safe_pdf=(await c.get(url+'&audience=owner',headers=auth(ctx))).json()
    assert admin['gross']==2334 and owner['gross']==1100
    assert owner['net_revenue']==1100 and owner['owner_share']==750
    for key in ['owner_share','owner_before_tds','owner_tds','owner_payout']:
        assert owner[key]==admin[key]
    assert owner['gross']==safe_pdf['gross']
    assert 'PRIVATE-' not in json.dumps(owner) and 'PRIVATE-' not in json.dumps(safe_pdf)
    assert owner['additional_totals']==dict(gross=100,deductions=0,net=100,owner=50,britsmaid=50)
    extra=[r for r in owner['by_ota'] if r['ota']=='Additional revenue'][0]
    assert extra['gross']==100 and extra['net']==100
    day=date.today().isoformat()
    insight='/api/reports/insights?start='+day+'&end='+day+'&interval=day&property_id='+ctx['p1']
    assert (await c.get(insight,headers=auth(ctx,'owner'))).json()['points'][0]['gross']==1100
    assert (await c.get(insight,headers=auth(ctx))).json()['points'][0]['gross']==2334
    dashboard=(await c.get('/api/owner/dashboard',headers=auth(ctx,'owner'))).json()
    assert dashboard['villas'][0]['month_gross']==1100


@pytest.mark.asyncio
async def test_saved_reports_public_links_and_receipts_are_safe_without_rewriting_storage(ctx):
    await seed(ctx)
    c=ctx['client'];month=date.today().isoformat()[:7]
    report=await c.post('/api/owner-reports',headers=auth(ctx),json={'property_id':ctx['p1'],'month':month,'title':'Synthetic owner report','condition_notes':'All good','media_ids':[]})
    assert report.status_code==200,report.text
    r=report.json();stored=await ctx['db'].owner_reports.find_one({'_id':ObjectId(r['id'])})
    assert 'PRIVATE-BRITSMAID-SERVICE' in json.dumps(stored['settlement'])
    original=deepcopy(stored)
    for role in ['admin','owner']:
        for path in ['/api/owner-reports','/api/owner-reports/'+r['id']]:
            value=await c.get(path,headers=auth(ctx,role))
            assert value.status_code==200 and 'PRIVATE-' not in value.text
    public=await c.get('/api/public/reports/'+r['share_token'])
    assert public.status_code==200 and 'PRIVATE-' not in public.text
    assert 'Owner shared add-on' in public.text
    assert await ctx['db'].owner_reports.find_one({'_id':stored['_id']})==original
    payment=await c.post('/api/payouts',headers=auth(ctx),json={'property_id':ctx['p1'],'month':month,'amount':735,'paid_on':date.today().isoformat(),'method':'Bank transfer'})
    assert payment.status_code==200,payment.text
    saved=deepcopy(await ctx['db'].payouts.find_one({'_id':ObjectId(payment.json()['id'])}))
    assert 'PRIVATE-BRITSMAID-SERVICE' in json.dumps(saved['additional_revenue'])
    for role in ['admin','owner']:
        receipt=await c.get('/api/payouts?property_id='+ctx['p1'],headers=auth(ctx,role))
        assert 'PRIVATE-' not in receipt.text and receipt.json()[0]['gross']==1100
    assert await ctx['db'].payouts.find_one({'_id':saved['_id']})==saved


@pytest.mark.parametrize('values',[{'owner_percent':0},{'owner_percent':80,'owner_amount':0},{'amount':.01,'owner_percent':.01},{'tax':100,'owner_percent':70}])
@pytest.mark.parametrize('status',['received','pending','refunded'])
def test_effective_zero_share_and_status_boundaries_are_hidden(values,status):
    item=dict(id='private-entry',title='PRIVATE',amount=100,tax=0,fee=0,owner_percent=0,owner_amount=None,status=status,service_date='2026-11-01',**{})
    item.update(values)
    assert owner_allocation(item)==0
    from additional_revenue import revenue_totals
    total=revenue_totals([item])
    source=dict(additional_revenue=[item],additional_totals=total,gross=total['gross'],net_revenue=total['net'],britsmaid_share=total['britsmaid'],britsmaid_net=total['britsmaid'])
    original=deepcopy(source);visible=owner_statement(source)
    assert visible['additional_revenue']==[] and visible['gross']==0 and visible['net_revenue']==0
    assert source==original and owner_statement(visible)==visible


@pytest.mark.asyncio
@pytest.mark.parametrize('owner_percent',[0,25,100])
async def test_expense_registration_retry_and_owner_deductions_reconcile(ctx,owner_percent):
    await seed(ctx)
    c=ctx['client'];month=date.today().isoformat()[:7]
    url='/api/reports/settlement?property_id='+ctx['p1']+'&month='+month
    before=(await c.get(url,headers=auth(ctx))).json()
    payload=dict(property_id=ctx['p1'],month=month,type='other',treatment='after_split',title='Synthetic expense',amount=200,notes='Expense reconciliation check',allocation={'owner_percent':owner_percent,'britsmaid_percent':100-owner_percent},request_key='expense-retry-synthetic')
    first=await c.post('/api/expenses',headers=auth(ctx),json=payload)
    assert first.status_code==200,first.text
    again=await c.post('/api/expenses',headers=auth(ctx),json=payload)
    assert again.status_code==200 and again.json()['id']==first.json()['id']
    assert await ctx['db'].expenses.count_documents({'property_id':ctx['p1']})==1
    after=(await c.get(url,headers=auth(ctx))).json()
    owner=(await c.get(url,headers=auth(ctx,'owner'))).json()
    owner_cost=200*owner_percent/100
    assert after['owner_before_tds']==before['owner_before_tds']-owner_cost
    assert after['britsmaid_net']==before['britsmaid_net']-(200-owner_cost)
    assert owner['owner_payout']==after['owner_payout']
    assert owner['deduction_items'][0]['amount']==200


@pytest.mark.asyncio
@pytest.mark.parametrize('expense',[0,200,2000])
async def test_admin_dashboard_net_tiles_reconcile_after_expenses_and_tds(ctx,expense):
    await seed(ctx)
    c=ctx['client'];month=date.today().isoformat()[:7]
    if expense:
        await ctx['db'].expenses.insert_one(dict(property_id=ctx['p1'],month=month,type='other',amount=expense,allocation={'owner_amount':expense/4,'britsmaid_amount':expense*3/4,'owner_percent':25,'britsmaid_percent':75},treatment='after_split'))
    d=(await c.get('/api/dashboard',headers=auth(ctx))).json()
    owner_before=750-expense/4
    expected_owner=round(owner_before-round(max(owner_before,0)*.02,2),2)
    assert d['total_owner_payout']==expected_owner
    assert d['total_britsmaid_earnings']==1550-expense*3/4
    assert d['month_gross']==2334
    finance = (await c.get('/api/reports/ota?month='+month, headers=auth(ctx))).json()
    assert finance['total_owner_payout'] == expected_owner
    assert finance['total_britsmaid_earnings'] == 1550-expense*3/4
    assert (await c.get('/api/dashboard',headers=auth(ctx,'owner'))).status_code==403


@pytest.mark.asyncio
async def test_dashboard_net_totals_exclude_deleted_properties_and_include_loss_balances(ctx):
    await ctx['db'].bookings.update_one({'_id':ObjectId(ctx['bid'])},{'$set':{'ota':'Direct'}})
    c=ctx['client'];month=date.today().isoformat()[:7]
    await ctx['db'].expenses.insert_one(dict(property_id=ctx['p1'],month=month,type='other',amount=4000,allocation={'owner_amount':1000,'britsmaid_amount':3000,'owner_percent':25,'britsmaid_percent':75},treatment='after_split'))
    d=(await c.get('/api/dashboard',headers=auth(ctx))).json()
    assert d['total_owner_payout']==-300 and d['total_britsmaid_earnings']==-2700
    await ctx['db'].properties.update_one({'_id':ObjectId(ctx['p1'])},{'$set':{'is_deleted':True}})
    d=(await c.get('/api/dashboard',headers=auth(ctx))).json()
    assert d['total_owner_payout']==0 and d['total_britsmaid_earnings']==0


@pytest.mark.asyncio
async def test_finance_net_tiles_follow_month_and_property_without_changing_data(ctx):
    from copy import deepcopy
    await seed(ctx)
    db, c = ctx['db'], ctx['client']
    month = date.today().isoformat()[:7]
    previous = server.shift_month(month, -1)
    old = await db.bookings.find_one({'_id':ObjectId(ctx['bid'])})
    prior = {**deepcopy(old), '_id':ObjectId(), 'check_in':previous+'-05','check_out':previous+'-07',
             'amount':2000,'additional_revenue':[],'revenue_history':[]}
    await db.bookings.insert_one(prior)
    await db.expenses.insert_one(dict(property_id=ctx['p1'],month=previous,type='other',amount=400,
        allocation={'owner_amount':100,'britsmaid_amount':300,'owner_percent':25,'britsmaid_percent':75},treatment='after_split'))
    before = await db.bookings.find({}).to_list(None)
    current = (await c.get('/api/reports/ota?month='+month,headers=auth(ctx))).json()
    older = (await c.get('/api/reports/ota?month='+previous,headers=auth(ctx))).json()
    assert (current['total_owner_payout'],current['total_britsmaid_earnings']) == (735,1550)
    assert (older['total_owner_payout'],older['total_britsmaid_earnings']) == (1274,300)
    assert older['total_gross'] == 2000 and older['total_bookings'] == 1
    empty_property = (await c.get('/api/reports/ota?month='+previous+'&property_id='+ctx['p2'],headers=auth(ctx))).json()
    assert empty_property['total_owner_payout'] == empty_property['total_britsmaid_earnings'] == 0
    await db.properties.update_one({'_id':ObjectId(ctx['p1'])},{'$set':{'is_deleted':True}})
    deleted = (await c.get('/api/reports/ota?month='+previous,headers=auth(ctx))).json()
    assert deleted['total_owner_payout'] == deleted['total_britsmaid_earnings'] == 0
    assert await db.bookings.find({}).to_list(None) == before


@pytest.mark.asyncio
@pytest.mark.parametrize('month',['2026-00','2026-13','wrong','2026-12-01'])
async def test_finance_net_month_validation(ctx, month):
    assert (await ctx['client'].get('/api/reports/ota',params={'month':month},headers=auth(ctx))).status_code == 422


@pytest.mark.asyncio
@pytest.mark.parametrize('role',['owner','cleaner','supervisor'])
async def test_finance_net_tiles_remain_admin_only(ctx, role):
    assert (await ctx['client'].get('/api/reports/ota?month=2026-11',headers=auth(ctx,role))).status_code == 403
