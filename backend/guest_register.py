"""Bounded, private, printable stay records. No document copies are retained."""
import io
import tempfile
import threading
import time
from datetime import date
from pathlib import Path
from xml.sax.saxutils import escape

from fastapi import HTTPException
from PIL import Image, ImageOps, UnidentifiedImageError
from reportlab.lib.colors import HexColor
from reportlab.lib.pagesizes import A4, landscape
from reportlab.lib.styles import ParagraphStyle
from reportlab.lib.utils import ImageReader
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.pdfgen.canvas import Canvas
from reportlab.platypus import Paragraph

export_lock = threading.Lock()
ASSETS = Path(__file__).with_name('report_assets')
MAX_STAYS = 100
MAX_DOCUMENTS = 300


def report_image(data):
    """Export-only JPEG: retain the complete ID and pass DCT bytes to ReportLab.

    Passing a decoded PIL image makes ReportLab Flate-encode RGB pixels, which
    can turn a small camera JPEG into several megabytes in the finished PDF.
    Stored documents are never changed by this export conversion.
    """
    try:
        with Image.open(io.BytesIO(data)) as original:
            if original.width * original.height > 20_000_000:
                raise HTTPException(422, 'ID image is too large to export safely')
            ImageOps.exif_transpose(original, in_place=True)
            original.thumbnail((1800, 2600), Image.Resampling.LANCZOS, reducing_gap=3)
            with original.convert('RGB') as image:
                encoded = io.BytesIO()
                image.save(encoded, format='JPEG', quality=82)
                # Camera grain can still produce large JPEGs. Use one bounded
                # extra export-only pass; never loop down to illegible quality.
                if encoded.tell() > 750 * 1024:
                    encoded.close()
                    image.thumbnail((1440, 2100), Image.Resampling.LANCZOS, reducing_gap=3)
                    encoded = io.BytesIO()
                    image.save(encoded, format='JPEG', quality=78)
                dimensions = image.size
                encoded.seek(0)
                return encoded, dimensions
    except (UnidentifiedImageError, OSError, Image.DecompressionBombError):
        raise HTTPException(422, 'An ID image could not be opened for export') from None


def stay_query(property_id, start, end):
    try:
        first, last = date.fromisoformat(start), date.fromisoformat(end)
        if first > last or (last - first).days > 366:
            raise ValueError()
    except (ValueError, TypeError):
        raise HTTPException(422, 'Choose a valid stay date range of up to one year') from None
    return {'property_id': property_id, 'status': 'confirmed',
            'check_in': {'$lte': last.isoformat()}, 'check_out': {'$gt': first.isoformat()}}


def build_register(prop, stays, documents, start, end, generated, read_image, available):
    """Read/render one ID at a time; spool PDF to a private, auto-removed file."""
    if not export_lock.acquire(blocking=False):
        raise HTTPException(429, 'Another guest report is being prepared. Please retry shortly.')
    target = tempfile.TemporaryFile()
    try:
        font = 'GuestRegister'
        if font not in pdfmetrics.getRegisteredFontNames():
            pdfmetrics.registerFont(TTFont(font, str(ASSETS / 'Geist-Regular.ttf')))
        canvas = Canvas(target, pagesize=A4, pageCompression=1)
        canvas.setTitle('Britsmaid Guest Stay Register')
        canvas.setAuthor('Britsmaid Property Management Kerala Private Limited')
        width, height = A4
        margin, y = 42, height - 100
        started = time.monotonic()
        total_bytes = 0
        style = ParagraphStyle('record', fontName=font, fontSize=10, leading=15, textColor=HexColor('#19365c'))

        def page(label):
            nonlocal y
            canvas.setFillColor(HexColor('#19365c'))
            canvas.setFont(font, 17)
            canvas.drawString(margin, height - 46, 'Britsmaid')
            canvas.drawImage(str(ASSETS / 'britsmaid-logo.png'), width - 98, height - 81, 54, 54, mask='auto')
            canvas.setFont(font, 9)
            canvas.drawString(margin, height - 64, 'GUEST STAY REGISTER AND ID RECORDS')
            canvas.setStrokeColor(HexColor('#ccd5e0'))
            canvas.line(margin, height - 88, width - margin, height - 88)
            canvas.setFont(font, 8)
            canvas.drawString(margin, 29, 'Confidential - admin export | ' + label)
            canvas.drawRightString(width - margin, 29, f'Page {canvas.getPageNumber()}')
            y = height - 108

        def line(text, size=10):
            nonlocal y
            paragraph = Paragraph(escape(str(text or 'Not recorded')), ParagraphStyle('row', parent=style, fontSize=size, leading=size + 5))
            _, h = paragraph.wrap(width - margin * 2, height)
            if y - h < 55:
                canvas.showPage()
                page('Continued')
            paragraph.drawOn(canvas, margin, y - h)
            y -= h + 6

        page('Summary')
        line(prop.get('name', 'Property'), 18)
        line(prop.get('location') or prop.get('address') or '')
        line(f'Stay dates: {start} to {end}')
        line(f'Generated: {generated} (India time)')
        line(f'Stays: {len(stays)} | Recorded ID submissions: {len(documents)}')
        line('Includes confirmed bookings overlapping these dates. Check-in is labelled separately; a booking is not proof of arrival.')
        line('Missing or expired IDs are identified. Approval records an admin review, not automated document authentication.')
        for index, stay in enumerate(stays, 1):
            line(f'{index}. {stay.get("guest_name") or "Guest"} | {stay["check_in"]} to {stay["check_out"]} | {stay["_id"]}')

        for index, stay in enumerate(stays, 1):
            if time.monotonic() - started > 90:
                raise HTTPException(503, 'Report took too long. Please select a shorter date range.')
            bid = str(stay['_id'])
            label = 'Stay ' + str(index) + ' | ' + bid
            canvas.showPage()
            width, height = A4
            canvas.setPageSize(A4)
            page(label)
            line(f'STAY {index} - {stay.get("guest_name") or "Guest"}', 16)
            line(f'Booking reference: {bid}')
            line(f'Arrival: {stay["check_in"]} | Departure: {stay["check_out"]}')
            nights = (date.fromisoformat(stay['check_out']) - date.fromisoformat(stay['check_in'])).days
            line(f'Nights: {nights} | Booked guests: {stay.get("guests", 1)} | Channel: {stay.get("ota") or "Not recorded"}')
            line('Check-in: ' + (stay.get('guest_checked_in_at') or 'Not recorded'))
            own = [d for d in documents if d['booking_id'] == bid]
            slots = {d.get('guest_number') for d in own if d.get('active', True)}
            missing = [str(n) for n in range(1, stay.get('guests', 1) + 1) if n not in slots]
            if missing:
                line('No current ID submission for guest slot(s): ' + ', '.join(missing))
            for doc in own:
                encoded = None
                dimensions = None
                if available(doc):
                    if time.monotonic() - started > 90:
                        raise HTTPException(503, 'Report took too long. Please select a shorter date range.')
                    # Fail rather than silently omit a retained ID on storage error.
                    data = read_image(doc)
                    total_bytes += len(data)
                    if total_bytes > 16 * 1024**2:
                        raise HTTPException(422, 'Report contains too many large IDs. Please select a shorter date range.')
                    encoded, dimensions = report_image(data)
                # Each uploaded ID, including a multi-page composite, gets exactly
                # one sheet. Never crop, slice, or continue an ID on another page.
                canvas.showPage()
                page_size = landscape(A4) if dimensions and dimensions[0] > dimensions[1] else A4
                width, height = page_size
                canvas.setPageSize(page_size)
                page(label)
                caption = f'Guest {doc.get("guest_number", "?")} - {doc.get("guest_name") or "Name unavailable"}'
                line(caption, 15)
                line(f'{stay["check_in"]} to {stay["check_out"]} | {stay.get("guest_name") or "Guest"}')
                status = {'verified': 'Approved', 'pending': 'Pending review', 'rejected': 'Rejected / replacement requested'}.get(doc.get('status'), 'Not recorded')
                line(f'Document: {doc.get("document_type", "Not recorded").replace("_", " ")} | Review: {status}')
                if doc.get('active') is False:
                    line('Previous submission - not the current guest ID')
                if doc.get('reviewed_at'):
                    line('Reviewed: ' + str(doc['reviewed_at']))
                if encoded is None:
                    line('ID unavailable - deleted or retention expired.')
                    continue
                try:
                    source_width, source_height = dimensions
                    scale = min((width - margin * 2) / source_width, (y - 60) / source_height)
                    draw_width, draw_height = source_width * scale, source_height * scale
                    canvas.drawImage(ImageReader(encoded), (width - draw_width) / 2,
                                     y - draw_height, draw_width, draw_height)
                finally:
                    encoded.close()
                if target.tell() > 48 * 1024**2:
                    raise HTTPException(422, 'Report is too large. Please select a shorter date range.')
        canvas.save()
        if target.tell() > 48 * 1024**2:
            raise HTTPException(422, 'Report is too large. Please select a shorter date range.')
        target.seek(0)
        return target
    except BaseException:
        target.close()
        raise
    finally:
        export_lock.release()
