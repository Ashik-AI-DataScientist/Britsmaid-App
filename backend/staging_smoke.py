"""Container integration check. Refuses to run against a non-staging server."""
import io
import json
import os
from datetime import date
from urllib.request import Request, urlopen
from urllib.error import HTTPError
from urllib.parse import quote
from PIL import Image

ORIGIN = "http://127.0.0.1:10000"


def call(path, method="GET", body=None, token=None, expected=200, raw=None, content_type=None):
    headers = {}
    if token:
        headers["Authorization"] = "Bearer " + token
    data = raw
    if body is not None:
        data = json.dumps(body).encode()
        headers["Content-Type"] = "application/json"
    elif content_type:
        headers["Content-Type"] = content_type
    try:
        response = urlopen(Request(ORIGIN + path, data=data, headers=headers, method=method), timeout=30)
        status, payload = response.status, response.read()
    except HTTPError as exc:
        status, payload = exc.code, exc.read()
    if status != expected:
        raise RuntimeError(f"Staging check failed: {method} {path.split('?')[0]} returned {status}, expected {expected}")
    try:
        return json.loads(payload)
    except (ValueError, UnicodeDecodeError):
        return payload


def main():
    if os.getenv("APP_ENV") != "staging" or os.getenv("DB_NAME") != "britsmaid_staging":
        raise RuntimeError("This smoke script is for the isolated staging container only")
    if call("/healthz").get("mode") != "staging":
        raise RuntimeError("The target is not a staging service")
    tokens = {}
    for role in ("ADMIN", "OWNER", "CLEANER", "SUPERVISOR"):
        tokens[role] = call("/api/auth/login", "POST", {"email": os.environ[role + "_EMAIL"], "password": os.environ[role + "_PASSWORD"]})["access_token"]
    admin = tokens["ADMIN"]
    first = call("/api/properties", "POST", {"name": "SYNTHETIC staging villa", "rooms": ["Room"]}, admin)
    second = call("/api/properties", "POST", {"name": "SYNTHETIC other villa", "rooms": ["Room"]}, admin)
    users = call("/api/users", token=admin)
    for role in ("owner", "cleaner", "supervisor"):
        member = next(row for row in users if row["email"] == os.environ[role.upper() + "_EMAIL"])
        call("/api/users/" + member["id"], "PUT", {"property_ids": [first["id"]]}, admin)
        # Access changes revoke old sessions; sign in again with the revised scope.
        call("/api/auth/me", token=tokens[role.upper()], expected=401)
        tokens[role.upper()] = call("/api/auth/login", "POST", {
            "email": os.environ[role.upper() + "_EMAIL"], "password": os.environ[role.upper() + "_PASSWORD"]})["access_token"]
        assert [row["id"] for row in call("/api/properties", token=tokens[role.upper()])] == [first["id"]]
        call("/api/properties/" + second["id"], token=tokens[role.upper()], expected=404)
    call("/api/bookings", token=tokens["CLEANER"], expected=403)
    call("/api/users", token=tokens["SUPERVISOR"], expected=403)
    login_body = {"name": "SYNTHETIC phone-only owner", "username": "synthetic.owner", "phone": "+919876543210",
        "password": os.environ["OWNER_PASSWORD"], "role": "owner", "property_ids": [first["id"]]}
    call("/api/users", "POST", login_body, admin)
    for identifier in ("SYNTHETIC.OWNER", "9876543210"):
        alias_token = call("/api/auth/login", "POST", {"email": identifier, "password": login_body["password"]})["access_token"]
        assert [row["id"] for row in call("/api/properties", token=alias_token)] == [first["id"]]
        call("/api/properties/" + second["id"], token=alias_token, expected=404)
    call("/api/users", "POST", {**login_body, "username": "synthetic.other"}, admin, expected=409)
    call("/api/users", "POST", {**login_body, "username": "synthetic.other", "phone": ""}, admin)
    image = io.BytesIO()
    Image.new("RGB", (16, 16), "teal").save(image, "PNG")
    boundary = "BritsmaidSyntheticBoundary"
    multipart = (f"--{boundary}\r\nContent-Disposition: form-data; name=\"file\"; filename=\"sample.png\"\r\nContent-Type: image/png\r\n\r\n".encode()
        + image.getvalue() + f"\r\n--{boundary}--\r\n".encode())
    media = call("/api/upload", "POST", token=admin, raw=multipart, content_type="multipart/form-data; boundary=" + boundary)
    call("/api/properties/" + first["id"], "PUT", {"name": first["name"], "rooms": ["Room"], "cover_media_id": media["id"]}, admin)
    ticket = call("/api/files/" + media["id"] + "/ticket", "POST", {}, tokens["OWNER"])["ticket"]
    content = call("/api/files/" + media["id"] + "?ticket=" + quote(ticket))
    assert content.startswith(b"\xff\xd8")
    assert call("/api/system/photo-retention", token=admin)["enabled"] is False
    call("/api/system/readiness", token=tokens["OWNER"], expected=403)
    # Independent staff register with real Mongo and normal production middleware.
    month = date.today().isoformat()[:7]
    before = call('/api/reports/ota?month=' + month, token=admin)
    supervisor = next(u for u in call('/api/users', token=admin) if u['email'] == os.environ['SUPERVISOR_EMAIL'])
    body = dict(property_id=first['id'], date=date.today().isoformat(), task_type='ad_hoc',
                assigned_to=supervisor['id'], request_key='synthetic-staff-task-0001')
    job = call('/api/cleaning', 'POST', body, admin)
    assert call('/api/cleaning', 'POST', body, admin)['id'] == job['id']
    call('/api/cleaning/' + job['id'] + '/admin-action', 'POST', {'action':'complete', 'note':'Synthetic reviewed work'}, admin)
    fee = dict(task_id=job['id'], worker_id=supervisor['id'], category='cleaner', amount='650.25',
               reason='Synthetic per-job fee', request_key='synthetic-staff-fee-0001')
    pay = call('/api/staff-payouts', 'POST', fee, admin)
    assert call('/api/staff-payouts', 'POST', fee, admin)['id'] == pay['id']
    approved = call('/api/staff-payouts/' + pay['id'] + '/action', 'POST', dict(action='approve', revision=pay['revision'],
                    reason='Synthetic approval', request_key='synthetic-approve-0001'), admin)
    payment = dict(action='payment', revision=approved['revision'], amount='600.10', paid_on=date.today().isoformat(),
                   reason='Synthetic payment', request_key='synthetic-payment-0001')
    paid = call('/api/staff-payouts/' + pay['id'] + '/action', 'POST', payment, admin)
    assert paid['paid'] == 600.10 and paid['outstanding'] == 50.15
    assert len(call('/api/staff-payouts/' + pay['id'] + '/action', 'POST', payment, admin)['payments']) == 1
    call('/api/staff-payouts?month=' + month, token=tokens['SUPERVISOR'], expected=403)
    call('/api/staff-payouts?month=' + month, token=tokens['OWNER'], expected=403)
    assert before == call('/api/reports/ota?month=' + month, token=admin)
    print('Staff payout staging passed: supervisor assignment, one fee/payment, exact paise, role isolation and unchanged Finance report.')
    print("Staging integration passed: four roles, property isolation, private upload/cover/ticket and cleanup disabled.")


if __name__ == "__main__":
    main()
