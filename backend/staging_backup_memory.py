"""Real-Mongo/Linux backup soak. Synthetic data only; refuses production endpoints."""
import asyncio
import gzip
import hashlib
import json
import os
from pathlib import Path
import resource
import secrets
import shutil
import sys
import subprocess
import re
import tempfile
import tracemalloc
import urllib.request
from urllib.parse import urlsplit

from bson import json_util
from motor.motor_asyncio import AsyncIOMotorClient
from pymongo import MongoClient
import backups
from backups import Backups
from backup_store import BackupStore
from backup_crypto import unseal


def rss_kib():
    return next(int(line.split()[1]) for line in Path('/proc/self/status').read_text().splitlines()
                if line.startswith('VmRSS:'))


def history_document(number):
    before = {'property_id':'synthetic-property','guest_name':'SYNTHETIC guest', 'ota':'Airbnb',
              'check_in':'2026-12-22','check_out':'2026-12-24','status':'confirmed',
              'amount':1250,'guests':5,'notes':'Synthetic retained history. '*12}
    return {'_id':number,'booking_id':str(number % 84),'actor_id':'calendar-sync',
            'at':'2026-11-27T20:30:00+00:00','before':before,'requested':dict(before)}


def append_history(name, start, count):
    """Isolate the synthetic bulk-data producer from the measured backup process."""
    origin = urlsplit(os.environ.get('MONGO_URL', ''))
    if (os.environ.get('APP_ENV') != 'staging' or origin.hostname != 'mongo'
            or os.environ.get('DB_NAME') != 'britsmaid_staging'
            or not re.fullmatch(r'britsmaid_staging_backup_[a-f0-9]{12}', name)
            or not 50000 <= start <= 56000 or count != 1000):
        raise RuntimeError('Refusing fixture growth outside the isolated staging database')
    with MongoClient(os.environ['MONGO_URL'], maxPoolSize=2) as producer:
        for batch in range(start, start + count, 500):
            producer[name].booking_history.insert_many([history_document(i) for i in range(batch, batch + 500)])


class DiskCloud:
    """Exercise the production BackupStore without network/cloud credentials."""
    def __init__(self, root):
        self.root = Path(root)

    def path(self, key):
        return self.root / hashlib.sha256(key.encode()).hexdigest()

    def put_object(self, Bucket, Key, Body, **kwargs):
        with self.path(Key).open('wb') as target:
            shutil.copyfileobj(Body, target, 1024 * 1024)

    def get_object(self, Bucket, Key):
        return {'Body':self.path(Key).open('rb')}

    def delete_object(self, Bucket, Key):
        self.path(Key).unlink(missing_ok=True)


async def main():
    origin = urlsplit(os.environ.get('MONGO_URL',''))
    if (os.environ.get('APP_ENV') != 'staging' or origin.hostname != 'mongo'
            or os.environ.get('DB_NAME') != 'britsmaid_staging'):
        raise SystemExit('Refusing backup stress outside the isolated compose staging environment')
    baseline = '--unbounded-baseline' in sys.argv
    if baseline:
        backups.EXPORT_BATCH_SIZE = 0
    name = 'britsmaid_staging_backup_' + secrets.token_hex(6)
    client = AsyncIOMotorClient(os.environ['MONGO_URL'], maxPoolSize=8)
    sync_client = MongoClient(os.environ['MONGO_URL'], maxPoolSize=2)
    db = client[name]
    os.environ['BACKUP_BUCKET'] = 'synthetic-memory-backups'
    os.environ['BACKUP_ENCRYPTION_KEY'] = secrets.token_urlsafe(48)
    await db.bookings.insert_many([{'_id':i,'property_id':'synthetic-property','amount':1250} for i in range(84)])
    await db.guest_ids.insert_many([{'_id':i,'booking_id':'0','guest_number':i,
        'storage_key':'synthetic-private-id','deleted':False,'retention_policy':'checkout-90-days'} for i in range(1,8)])
    await db.media.insert_one({'_id':'synthetic-media','is_deleted':False,'storage_path':'synthetic-only'})
    staff_record = {'_id': 'synthetic-staff-pay', 'task_id': 'synthetic-job', 'amount_paise': 65025,
                    'paid_paise': 60010, 'payments': [{'id': 'synthetic-payment', 'amount_paise': 60010}],
                    'history': [{'action': 'approve'}], 'revision': 2}
    await db.staff_payables.insert_one(staff_record)
    await db.booking_history.create_index('booking_id')
    for start in range(0, 50000, 500):
        await db.booking_history.insert_many([history_document(i) for i in range(start,start+500)])
    await asyncio.gather(*(db.bookings.find_one({'_id':i%84}) for i in range(40)))
    immutable = {n:json_util.dumps(await db[n].find({}).sort('_id',1).to_list(100)) for n in ('bookings','guest_ids','staff_payables')}
    samples = []
    stages = []
    original_stage = backups.memory_stage
    def capture(stage, records=None):
        stages.append({'stage':stage,'rss_kib':rss_kib()})
        original_stage(stage, records)
    backups.memory_stage = capture
    tracemalloc.start(1)
    try:
        with tempfile.TemporaryDirectory() as directory:
            store = BackupStore(sync_client[name], client=DiskCloud(directory))
            service = Backups(db, store, lambda path:(b'synthetic photo' * 65536,'image/jpeg'))
            for cycle in range(8):
                if cycle:
                    start = 50000 + (cycle-1)*1000
                    # Bulk-insert fixture allocation is not backup allocation. In the
                    # former combined process, RSS grew before the backup started.
                    # Keep dataset growth, but measure the actual backup/restore worker.
                    subprocess.run([sys.executable, __file__, '--append-history', name, str(start), '1000'], check=True)
                result = await service.run()
                # Stream the full decrypted export and validate every retained history row.
                with store.read('database/'+result['backup']+'.bmbak') as encrypted, tempfile.TemporaryFile() as plain:
                    unseal(encrypted, plain, os.environ['BACKUP_ENCRYPTION_KEY'])
                    plain.seek(0)
                    total = history_count = ids = bookings_count = staff_count = 0
                    with gzip.GzipFile(fileobj=plain, mode='rb') as zipped:
                        for line in zipped:
                            row = json_util.loads(line)
                            total += 1
                            if row['collection']=='booking_history':
                                assert row['document'] == history_document(row['document']['_id'])
                                history_count += 1
                            if row['collection']=='guest_ids': ids += 1
                            if row['collection']=='bookings': bookings_count += 1
                            if row['collection']=='staff_payables':
                                assert row['document'] == staff_record
                                staff_count += 1
                    snapshot = await db.backup_runs.find_one({'_id':result['backup']})
                    assert snapshot['records'] == total and snapshot['media_verified']
                    assert history_count == 50000+cycle*1000 and bookings_count == 84 and ids == 7 and staff_count == 1
                for collection, original in immutable.items():
                    assert json_util.dumps(await db[collection].find({}).sort('_id',1).to_list(100)) == original
                assert await db.booking_history.count_documents({}) == history_count
                assert await service.verify_media('synthetic-media')
                with urllib.request.urlopen('http://127.0.0.1:10000/healthz', timeout=5) as health:
                    assert health.status == 200
                sample = {'cycle':cycle+1,'history_records':history_count,'rss_kib':rss_kib(),
                          'traced_kib':tracemalloc.get_traced_memory()[0]//1024}
                samples.append(sample)
                print('BACKUP_MEMORY_CYCLE '+json.dumps(sample), flush=True)
                if baseline and sample['rss_kib'] > 200*1024:
                    break  # Keep the diagnostic baseline within the shared staging budget.
            verified = await db.backup_runs.count_documents({'database_verified':True,'media_verified':True})
            assert verified == min(len(samples),7)
            peak = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
            report = {'mode':'default-batch-baseline' if baseline else 'bounded-batch',
                      'samples':samples,'peak_rss_kib':peak,'stages':stages,
                      'retained_snapshots':verified,'restoration_verified':True,'business_data_preserved':True}
            if not baseline:
                settled = [s['rss_kib'] for s in samples[2:]]
                assert max(settled)-min(settled) < 16*1024, report
                assert settled[-1]-settled[0] < 8*1024, report
                assert peak < 200*1024, report
            print('BACKUP_MEMORY_REPORT '+json.dumps(report), flush=True)
    finally:
        tracemalloc.stop()
        client.close()
        sync_client.close()


if __name__ == '__main__':
    if len(sys.argv) == 5 and sys.argv[1] == '--append-history':
        append_history(sys.argv[2], int(sys.argv[3]), int(sys.argv[4]))
    else:
        asyncio.run(main())
