"""Opt-in encrypted daily exports to a separate private bucket.

Business writes are briefly serialized while exporting records. Media is immutable
and copied by content reference. Restore is an explicit offline operation.
"""
import asyncio
import gzip
import hashlib
import io
import logging
import os
import secrets
import tempfile
from datetime import datetime, timezone

from bson import json_util
from fastapi import Depends, HTTPException
from fastapi.concurrency import run_in_threadpool
from backup_crypto import seal, unseal
from service_lease import business_lease

EXCLUDED = {"user_sessions", "revoked_sessions", "maintenance_locks", "media_usage", "media_allocations", "backup_objects", "backup_allocations", "login_attempts"}
EXPORT_BATCH_SIZE = 100
logger = logging.getLogger("britsmaid.backups")


def memory_stage(stage, records=None):
    """Job diagnostics only: no document contents, storage keys or credentials."""
    rss_kib = None
    try:
        with open("/proc/self/status") as status:
            rss_kib = next(int(line.split()[1]) for line in status if line.startswith("VmRSS:"))
    except (OSError, StopIteration, ValueError):
        pass
    logger.info("Backup stage=%s rss_kib=%s records=%s", stage, rss_kib, records)


class Backups:
    def __init__(self, db, store, get_media):
        self.db, self.store, self.get_media = db, store, get_media

    async def expire_media(self, mid):
        """Only the cleaning expiry worker authorizes removal of its recovery copy."""
        from bson import ObjectId
        from cleaning_retention import POLICY, RETENTION_DAYS, aware_stamp
        media = await self.db.media.find_one({"_id": ObjectId(mid), "is_deleted": True, "expiry_reason": POLICY})
        uploaded = aware_stamp((media or {}).get("created_at"))
        if not media or not self.store or uploaded is None or (datetime.now(timezone.utc) - uploaded).total_seconds() < RETENTION_DAYS * 86400:
            raise RuntimeError("Cleaning recovery removal is not ready")
        key = "media/" + mid + ".bmbak"
        # Provider deletion is idempotent, including a lost acknowledgement/retry.
        await run_in_threadpool(self.store.delete, key)
        await self.db.backup_objects.delete_many({"media_id": mid})

    async def verify_media(self, mid):
        row = await self.db.backup_objects.find_one({"media_id": mid, "verified": True, "sha256": {"$exists": True}})
        if not self.store or not row:
            return False
        encrypted = await run_in_threadpool(self.store.read, "media/" + mid + ".bmbak")
        try:
            with tempfile.TemporaryFile() as clear:
                await run_in_threadpool(unseal, encrypted, clear, os.environ["BACKUP_ENCRYPTION_KEY"])
                clear.seek(0)
                if hashlib.file_digest(clear, "sha256").hexdigest() != row["sha256"]:
                    raise RuntimeError("Photo recovery checksum mismatch; original retained")
                return True
        finally:
            encrypted.close()

    async def run(self):
        async with business_lease(self.db, seconds=300, name="backup-job"):
            memory_stage("started")
            try:
                return await self._run()
            except BaseException:
                # Only this lease owner can mark interrupted exports as failed.
                await self.db.backup_runs.update_many({"media_verified": False}, {"$set": {"failed": True}})
                raise
            finally:
                memory_stage("finished")

    async def _run(self):
        if not self.store:
            raise HTTPException(503, "Private backup storage and encryption key are not configured")
        now = datetime.now(timezone.utc)
        identity = now.strftime("%Y%m%dT%H%M%S") + "-" + secrets.token_hex(4)
        # One export per day; a second caller sees the current lease rather than duplicating work.
        with tempfile.TemporaryFile() as plain, tempfile.TemporaryFile() as encrypted:
            async with business_lease(self.db, seconds=300):
                count = 0
                with gzip.GzipFile(fileobj=plain, mode="wb") as zipped:
                    for name in sorted(await self.db.list_collection_names()):
                        if name in EXCLUDED or name.startswith("app_media."):
                            continue
                        cursor = self.db[name].find({}).batch_size(EXPORT_BATCH_SIZE)
                        try:
                            async for document in cursor:
                                zipped.write((json_util.dumps({"collection": name, "document": document}) + "\n").encode())
                                count += 1
                                if plain.tell() > 64 * 1024**2:
                                    raise HTTPException(507, "Backup allowance reached; review storage before retrying")
                        finally:
                            await cursor.close()
            memory_stage("database_exported", count)
            plain.seek(0)
            await run_in_threadpool(seal, plain, encrypted, os.environ["BACKUP_ENCRYPTION_KEY"])
            encrypted.seek(0)
            key = "database/" + identity + ".bmbak"
            await run_in_threadpool(self.store.put, key, encrypted)
            # Verify cloud download, authentication and exact plaintext digest.
            encrypted.seek(0)
            expected = hashlib.file_digest(encrypted, "sha256").hexdigest()
            downloaded = await run_in_threadpool(self.store.read, key)
            try:
                if hashlib.file_digest(downloaded, "sha256").hexdigest() != expected:
                    raise RuntimeError("Backup checksum verification failed")
                downloaded.seek(0)
                with tempfile.TemporaryFile() as restored:
                    await run_in_threadpool(unseal, downloaded, restored, os.environ["BACKUP_ENCRYPTION_KEY"])
            finally:
                downloaded.close()
            snapshot = {"_id": identity, "key": key, "created_at": now.isoformat(), "records": count,
                "database_verified": True, "media_verified": False}
            await self.db.backup_runs.insert_one(snapshot)
        memory_stage("database_verified", count)
        await self._backup_media()
        memory_stage("media_verified", count)
        await self.db.backup_runs.update_one({"_id": identity}, {"$set": {"media_verified": True}})
        # Retain the same seven-snapshot policy without materialising all rows.
        snapshots = self.db.backup_runs.find({"database_verified": True, "media_verified": True}).sort("created_at", -1).skip(7).batch_size(EXPORT_BATCH_SIZE)
        try:
            async for old in snapshots:
                await run_in_threadpool(self.store.delete, old["key"])
                await self.db.backup_runs.delete_one({"_id": old["_id"]})
        finally:
            await snapshots.close()
        return {"backup": identity, "verified": True}

    async def _backup_media(self):
        # Each photo backup is encrypted and addressed by immutable media ID.
        cursor = self.db.media.find({"is_deleted": False}, {"storage_path": 1}).batch_size(EXPORT_BATCH_SIZE)
        try:
            async for media in cursor:
                await self._backup_one_media(media)
        finally:
            await cursor.close()

    async def _backup_one_media(self, media):
        mid = str(media["_id"])
        key = "media/" + mid + ".bmbak"
        if not await self.db.backup_objects.find_one({"_id": key, "verified": True, "sha256": {"$exists": True}}):
            data, _ = await run_in_threadpool(self.get_media, media["storage_path"])
            with io.BytesIO(data) as plain, tempfile.TemporaryFile() as encrypted:
                await run_in_threadpool(seal, plain, encrypted, os.environ["BACKUP_ENCRYPTION_KEY"])
                encrypted.seek(0)
                await run_in_threadpool(self.store.put, key, encrypted)
                downloaded = await run_in_threadpool(self.store.read, key)
                try:
                    with tempfile.TemporaryFile() as restored:
                        await run_in_threadpool(unseal, downloaded, restored, os.environ["BACKUP_ENCRYPTION_KEY"])
                        restored.seek(0)
                        if hashlib.file_digest(restored, "sha256").hexdigest() != hashlib.sha256(data).hexdigest():
                            raise RuntimeError("Photo backup verification failed")
                finally:
                    downloaded.close()
            await self.db.backup_objects.update_one({"_id": key}, {"$set": {"verified": True,
                "media_id": mid, "sha256": hashlib.sha256(data).hexdigest(), "at": datetime.now(timezone.utc).isoformat()}}, upsert=True)

    def register(self, api, admin_user):
        @api.post("/system/backups/run")
        async def run(user=Depends(admin_user)):
            # The background scheduler owns execution; a request need not stay open.
            if not self.store:
                raise HTTPException(503, "Backup storage has not been configured")
            await self.db.settings.update_one({"_id": "backup_requested"}, {"$set": {"requested": True}}, upsert=True)
            return {"queued": True}
