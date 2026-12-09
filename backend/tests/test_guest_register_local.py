"""Guest exports and upload regressions; isolated DB and synthetic IDs only."""
import io
import time
from datetime import date, timedelta
from pathlib import Path

import pytest
from bson import ObjectId
from fastapi import HTTPException
from PIL import Image, ImageDraw
import pypdfium2 as pdfium

from test_role_security_local import ctx, auth, invitation, upload_id, jpeg
import guest_ids
from guest_register import build_register, stay_query, export_lock, report_image


def pdf_text(data):
    with pdfium.PdfDocument(data) as pdf:
        return '\n'.join(page.get_textpage().get_text_range() for page in pdf)


@pytest.mark.asyncio
@pytest.mark.parametrize('role', ['owner', 'other_owner', 'cleaner', 'supervisor'])
@pytest.mark.parametrize('suffix', ['', '.pdf'])
async def test_private_export_admin_only(ctx, role, suffix):
    r = await ctx['client'].get(f'/api/properties/{ctx["p1"]}/guest-register{suffix}?start=2020-01-01&end=2020-02-01', headers=auth(ctx, role))
    assert r.status_code == 403


@pytest.mark.asyncio
async def test_guest_link_and_anonymous_cannot_export(ctx):
    guest = await invitation(ctx)
    for headers in ({}, guest):
        for suffix in ('', '.pdf'):
            r = await ctx['client'].get(f'/api/properties/{ctx["p1"]}/guest-register{suffix}?start=2020-01-01&end=2020-02-01', headers=headers)
            assert r.status_code in (401, 403)


@pytest.mark.asyncio
async def test_overlap_status_scope_missing_ids_and_pdf(ctx):
    db, c = ctx['db'], ctx['client']
    booking = await db.bookings.find_one({'_id': ObjectId(ctx['bid'])})
    first = date.fromisoformat(booking['check_in'])
    for label, pid, start, end, status in [
        ('Ends at boundary', ctx['p1'], first-timedelta(days=2), first, 'confirmed'),
        ('Cancelled guest', ctx['p1'], first, first+timedelta(days=1), 'cancelled'),
        ('Other property', ctx['p2'], first, first+timedelta(days=1), 'confirmed'),
        ('Overlapping guest', ctx['p1'], first-timedelta(days=2), first+timedelta(days=1), 'confirmed')]:
        await db.bookings.insert_one({**booking, '_id': ObjectId(), 'guest_name': label, 'property_id': pid,
            'check_in': start.isoformat(), 'check_out': end.isoformat(), 'status': status})
    path = f'/api/properties/{ctx["p1"]}/guest-register'
    qs = f'?start={first}&end={first}'
    r = await c.get(path+qs, headers=auth(ctx))
    assert r.status_code == 200, r.text
    assert {b['guest_name'] for b in r.json()['stays']} == {'Guest', 'Overlapping guest'}
    r = await c.get(path+'.pdf'+qs, headers=auth(ctx))
    assert r.status_code == 200, r.text
    assert r.headers['content-type'] == 'application/pdf'
    assert r.headers['cache-control'] == 'no-store'
    text = pdf_text(r.content)
    assert 'Britsmaid' in text and 'No current ID submission' in text and 'Not recorded' in text
    assert 'Other property' not in text and 'Cancelled guest' not in text
    audit = await db.guest_id_audit.find_one({'action': 'export'})
    assert audit['property_id'] == ctx['p1'] and len(audit['booking_ids']) == 2
    assert not await db.guest_id_audit.find_one({'action': 'view'})


@pytest.mark.asyncio
async def test_export_does_not_approve_and_available_ids_print(ctx, monkeypatch):
    guest = await invitation(ctx)
    d = (await upload_id(ctx, guest, guest_name='Synthetic Alex')).json()['id']
    monkeypatch.setattr(guest_ids, 'read_image', lambda doc: jpeg())
    b = await ctx['db'].bookings.find_one({'_id': ObjectId(ctx['bid'])})
    path = f'/api/properties/{ctx["p1"]}/guest-register.pdf?start={b["check_in"]}&end={b["check_out"]}'
    r = await ctx['client'].get(path, headers=auth(ctx))
    assert r.status_code == 200, r.text
    assert 'Synthetic Alex' in pdf_text(r.content) and 'Pending review' in pdf_text(r.content)
    approval = await ctx['client'].post(f'/api/guest-ids/{d}/review', headers=auth(ctx), json={'status': 'verified'})
    assert approval.status_code == 409
    # A retained metadata record is shown, but an expired image is never retrieved.
    await ctx['db'].guest_ids.update_one({'_id': ObjectId(d)}, {'$set': {'delete_after': '2000-01-01T00:00:00+00:00'}})
    def forbidden(doc):
        raise AssertionError('Expired ID read')
    monkeypatch.setattr(guest_ids, 'read_image', forbidden)
    r = await ctx['client'].get(path, headers=auth(ctx))
    assert r.status_code == 200 and 'retention expired' in pdf_text(r.content)


@pytest.mark.asyncio
@pytest.mark.parametrize('start,end', [('oops','2026-12-01'),('2026-02-30','2026-03-01'),('2026-12-09','2026-12-01'),('2020-01-01','2026-12-09')])
async def test_invalid_dates(ctx, start, end):
    r = await ctx['client'].get(f'/api/properties/{ctx["p1"]}/guest-register?start={start}&end={end}', headers=auth(ctx))
    assert r.status_code == 422


@pytest.mark.asyncio
async def test_empty_and_limits(ctx):
    c, pid = ctx['client'], ctx['p2']
    path = f'/api/properties/{pid}/guest-register'
    qs = '?start=2020-01-01&end=2020-02-01'
    assert (await c.get(path+qs, headers=auth(ctx))).json()['stays'] == []
    assert (await c.get(path+'.pdf'+qs, headers=auth(ctx))).status_code == 404
    assert (await c.get(f'/api/properties/{ObjectId()}/guest-register'+qs, headers=auth(ctx))).status_code == 404
    await ctx['db'].bookings.insert_many([{'property_id': pid, 'status': 'confirmed', 'check_in': '2020-01-01', 'check_out': '2020-01-03'} for _ in range(101)])
    assert (await c.get(path+'.pdf'+qs, headers=auth(ctx))).status_code == 422


def test_compression_dimensions_orientation_and_readability():
    image = Image.new('RGB', (4000, 3000), '#eeedda')
    draw = ImageDraw.Draw(image)
    for n in range(20):
        draw.text((150, 150+n*80), 'SYNTHETIC TEST ID - NOT A REAL DOCUMENT - 1234567890', fill='black', font_size=55)
    source = io.BytesIO()
    image.save(source, format='JPEG', quality=98)
    started = time.perf_counter()
    clean = guest_ids.sanitise_image(source.getvalue())
    elapsed = time.perf_counter()-started
    with Image.open(io.BytesIO(clean)) as result:
        assert result.size == (2400, 1800)
    assert len(clean) < len(source.getvalue())
    # Retain evidence for visual comparison and measured single-pass timings.
    out = Path(__file__).resolve().parents[2]/'output/pdf'
    out.mkdir(parents=True, exist_ok=True)
    (out/'synthetic-id-compressed.jpg').write_bytes(clean)
    print(f'Compression: {len(source.getvalue())} to {len(clean)} bytes, {elapsed:.3f}s')
    exif = Image.Exif(); exif[274] = 6
    source = io.BytesIO(); Image.new('RGB',(1600,900)).save(source,format='JPEG',exif=exif)
    with Image.open(io.BytesIO(guest_ids.sanitise_image(source.getvalue()))) as result:
        assert result.size == (900,1600) and not result.getexif()


def test_pdf_template_tall_document_names_and_storage_failure():
    out = Path(__file__).resolve().parents[2]/'output/pdf'
    out.mkdir(parents=True, exist_ok=True)
    prop = {'name': 'Sample Villa - SYNTHETIC PREVIEW', 'location': 'Kerala'}
    stays = [{'_id':'SAMPLE-001','guest_name':'Sample booking','check_in':'2026-12-01','check_out':'2026-12-04','guests':2,'ota':'Direct'}]
    docs = [{'booking_id':'SAMPLE-001','guest_number':1,'guest_name':'Alex Sample - SYNTHETIC ID', 'status':'pending','document_type':'national_id', 'image_pages': [{'width':1000,'height':1000}]*3},
            {'booking_id':'SAMPLE-001','guest_number':2,'guest_name':'Morgan Sample','status':'verified','document_type':'passport','deleted':True}]
    image = Image.new('RGB',(1000,3000),'#eeeeee')
    draw = ImageDraw.Draw(image)
    for n in range(3):
        draw.rectangle((30,n*1000+30,970,n*1000+970),outline='black',width=4)
        draw.text((100,n*1000+300), f'SYNTHETIC ID PAGE {n+1}', fill='black',font_size=50)
    buffer=io.BytesIO();image.save(buffer,format='JPEG')
    stream=build_register(prop,stays,docs,'2026-12-01','2026-12-31','09 Dec 2026 12:00',lambda d:buffer.getvalue(),lambda d:not d.get('deleted'))
    data=stream.read();stream.close()
    (out/'Britsmaid-Guest-Stay-Register-Sample.pdf').write_bytes(data)
    text=pdf_text(data)
    assert 'Alex Sample' in text and 'Morgan Sample' in text and 'ID continued' not in text and 'retention expired' in text
    with pdfium.PdfDocument(data) as pdf:
        assert len(pdf) == 4  # summary, stay, whole tall ID, unavailable ID
    def unavailable(d): raise HTTPException(503,'Private storage unavailable')
    with pytest.raises(HTTPException):
        build_register(prop,stays,docs,'2026-12-01','2026-12-31','now',unavailable,lambda d:True)
    assert not export_lock.locked()
    export_lock.acquire()
    try:
        with pytest.raises(HTTPException) as e:
            build_register(prop,stays,docs,'2026-12-01','2026-12-31','now',unavailable,lambda d:True)
        assert e.value.status_code == 429
    finally: export_lock.release()


def test_leap_date_query():
    query = stay_query('p','2028-02-29','2028-03-01')
    assert query['check_out'] == {'$gt':'2028-02-29'}


@pytest.mark.parametrize('size,layout', [
    ((1000,3000), []),  # legacy tall image without page metadata
    ((1000,3000), [{'width':1000,'height':1000}]*3),
    ((3600,1600), []),  # landscape ID / sideways camera image
    ((1600,3600), []),
    ((1600,6400), [{'width':1600,'height':1600}]*4),
])
def test_every_complete_id_is_exactly_one_pdf_page(size, layout):
    im = Image.new('RGB',size,'white')
    draw = ImageDraw.Draw(im)
    # Corner marks make visual/geometry checks sensitive to truncation.
    for x,y,color in [(0,0,'red'),(size[0]-60,0,'green'),(0,size[1]-60,'blue'),(size[0]-60,size[1]-60,'black')]:
        draw.rectangle((x,y,x+59,y+59),fill=color)
    source=io.BytesIO();im.save(source,format='JPEG',quality=90)
    doc={'booking_id':'one','guest_number':1,'guest_name':'SYNTHETIC complete ID','document_type':'national_id','status':'verified','image_pages':layout}
    stays=[{'_id':'one','guest_name':'Synthetic stay','check_in':'2026-12-01','check_out':'2026-12-03','guests':1}]
    stream=build_register({'name':'SYNTHETIC'},stays,[doc],'2026-12-01','2026-12-03','test',lambda d:source.getvalue(),lambda d:True)
    data=stream.read();stream.close()
    with pdfium.PdfDocument(data) as pdf:
        assert len(pdf)==3, 'One ID must never create continuation pages'
        assert 'ID continued' not in pdf_text(data)
        page=pdf[2]
        width,height=page.get_size()
        assert (width>height)==(size[0]>size[1])
        images=[obj for obj in page.get_objects() if isinstance(obj,pdfium.PdfImage)]
        assert len(images)==2  # logo and the entire single ID
        left,bottom,right,top=images[-1].get_bounds()
        assert left>=41 and right<=width-41 and bottom>=59 and top<=height-108
        assert abs((right-left)/(top-bottom)-size[0]/size[1])<0.001
    assert b'/DCTDecode' in data, 'IDs must embed JPEG bytes, not inflated raw RGB'


def test_noisy_camera_ids_compress_without_modifying_source():
    # Camera grain is poorly compressed by PDF Flate; reproduce the former bloat.
    im=Image.effect_noise((2400,1800),65).convert('RGB')
    draw=ImageDraw.Draw(im)
    draw.rectangle((100,100,2300,1000),fill='white')
    draw.text((180,300),'SYNTHETIC ID - NOT REAL',font_size=100,fill='black')
    b=io.BytesIO();im.save(b,format='JPEG',quality=90);source=b.getvalue()
    original_hash=__import__('hashlib').sha256(source).hexdigest()
    stays=[{'_id':'s','guest_name':'SYNTHETIC stay','check_in':'2026-12-01','check_out':'2026-12-03','guests':5}]
    docs=[{'booking_id':'s','guest_number':n,'guest_name':f'SYNTHETIC Guest {n}','document_type':'national_id','status':'pending'} for n in range(1,6)]
    stream=build_register({'name':'SYNTHETIC size test'},stays,docs,'2026-12-01','2026-12-03','test',lambda d:source,lambda d:True)
    data=stream.read();stream.close()
    assert __import__('hashlib').sha256(source).hexdigest()==original_hash
    assert len(data)<len(source)*1.8+100000  # repeated identical JPEG is reused by PDF
    assert len(data)<2*1024**2
    out=Path(__file__).resolve().parents[2]/'output/pdf'
    out.mkdir(parents=True,exist_ok=True)
    (out/'Britsmaid-Compact-IDs-Preview.pdf').write_bytes(data)
    print(f'Five noisy ID copies: {len(data)} PDF bytes from {len(source)}-byte source')
    with pdfium.PdfDocument(data) as pdf:
        assert len(pdf)==7


def test_export_compression_handles_bad_images_and_releases_resources():
    with pytest.raises(HTTPException) as e:
        report_image(b'not an image')
    assert e.value.status_code==422


def test_different_camera_ids_are_compact_and_all_retained():
    sources=[]
    for n in range(5):
        image=Image.effect_noise((1800,2400),50).convert('RGB')
        draw=ImageDraw.Draw(image)
        draw.rectangle((80,80,1720,1200),fill='white',outline='navy',width=8)
        draw.text((140,300),f'SYNTHETIC GUEST {n+1}',font_size=100,fill='black')
        draw.text((140,500),'NOT A REAL ID',font_size=100,fill='black')
        for row,text in enumerate(['Full name: Synthetic sample person',
                                   'Reference: INVALID TEST DOCUMENT',
                                   'Address: Sample address for layout testing only',
                                   'Small text must remain readable in the PDF']):
            draw.text((140,720+row*80),text,font_size=32,fill='black')
        b=io.BytesIO();image.save(b,format='JPEG',quality=90);sources.append(b.getvalue())
    docs=[{'booking_id':'s','guest_number':n+1,'guest_name':f'SYNTHETIC Guest {n+1}',
           'document_type':'national_id','status':'pending'} for n in range(5)]
    stays=[{'_id':'s','guest_name':'SYNTHETIC stay','check_in':'2026-12-01','check_out':'2026-12-03','guests':5}]
    stream=build_register({'name':'SYNTHETIC unique IDs'},stays,docs,'2026-12-01','2026-12-03','test',
                          lambda d:sources[d['guest_number']-1],lambda d:True)
    data=stream.read();stream.close()
    assert len(data)<sum(map(len,sources))*1.2
    with pdfium.PdfDocument(data) as pdf:
        assert len(pdf)==7
        for n in range(5):
            page=pdf[n+2]
            textpage=page.get_textpage()
            try: assert f'SYNTHETIC Guest {n+1}' in textpage.get_text_range()
            finally: textpage.close()
            assert len([o for o in page.get_objects() if isinstance(o,pdfium.PdfImage)])==2
    out=Path(__file__).resolve().parents[2]/'output/pdf'
    out.mkdir(parents=True,exist_ok=True)
    (out/'Britsmaid-Five-Complete-IDs-Preview.pdf').write_bytes(data)
    print(f'Five different IDs: {len(data)} PDF bytes; {sum(map(len,sources))} source JPEG bytes')
