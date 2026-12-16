import json
import logging
import os
import shutil
import tempfile
import time
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path

import boto3
from botocore.exceptions import ClientError
from celery.exceptions import SoftTimeLimitExceeded
from sqlalchemy import select

from app import transcode
from app.celery_app import celery_app
from shared.db import SessionLocal, Video
from shared.repositories.video import VideoRepository

log = logging.getLogger(__name__)

SOFT_LIMIT = int(os.getenv("PROCESS_SOFT_TIME_LIMIT", "3300"))
HARD_LIMIT = int(os.getenv("PROCESS_TIME_LIMIT", "3600"))
FFMPEG_TIMEOUT = int(os.getenv("FFMPEG_TIMEOUT_SEC", "1500"))
RAW_RETENTION_DAYS = int(os.getenv("RAW_RETENTION_DAYS", "-1"))

IMMUTABLE = "private, max-age=31536000, immutable"


def get_s3_client():
    return boto3.client(
        "s3",
        endpoint_url=os.environ.get("S3_ENDPOINT", "http://rustfs:9000"),
        aws_access_key_id=os.environ["RUSTFS_ACCESS_KEY"],
        aws_secret_access_key=os.environ["RUSTFS_SECRET_KEY"],
        region_name=os.environ.get("S3_REGION", "us-east-1"),
    )


def ensure_bucket(s3, bucket_name: str) -> None:
    try:
        s3.head_bucket(Bucket=bucket_name)
    except ClientError as exc:
        code = exc.response.get("Error", {}).get("Code", "")
        if code in ("404", "NoSuchBucket", "NotFound"):
            s3.create_bucket(Bucket=bucket_name)
        else:
            raise


def ensure_hls_bucket(s3, bucket: str) -> None:
    ensure_bucket(s3, bucket)
    policy = {
        "Version": "2012-10-17",
        "Statement": [{
            "Effect": "Allow", "Principal": {"AWS": ["*"]},
            "Action": ["s3:GetObject"], "Resource": [f"arn:aws:s3:::{bucket}/hls/*"],
        }],
    }
    try:
        s3.put_bucket_policy(Bucket=bucket, Policy=json.dumps(policy))
    except Exception as exc:
        log.warning("Не удалось выставить bucket policy на %s: %s", bucket, exc)


def _content_type(path: Path) -> str:
    return {".m3u8": "application/vnd.apple.mpegurl", ".ts": "video/mp2t"}.get(path.suffix, "application/octet-stream")


def _db_call(fn):
    db = SessionLocal()
    try:
        result = fn(VideoRepository(db))
        db.commit()
        return result
    except Exception:
        db.rollback()
        raise
    finally:
        db.close()


def delete_prefix(s3, bucket: str, prefix: str, keep_prefix: str | None = None) -> int:
    deleted = 0
    paginator = s3.get_paginator("list_objects_v2")
    for page in paginator.paginate(Bucket=bucket, Prefix=prefix):
        keys = [o["Key"] for o in page.get("Contents", [])
                if not (keep_prefix and o["Key"].startswith(keep_prefix.rstrip("/") + "/"))]
        for i in range(0, len(keys), 1000):
            chunk = keys[i:i + 1000]
            s3.delete_objects(Bucket=bucket, Delete={"Objects": [{"Key": k} for k in chunk], "Quiet": True})
            deleted += len(chunk)
    return deleted


def _delete_raw(s3, video_id: str, bucket: str, key: str) -> None:
    s3.delete_object(Bucket=bucket, Key=key)
    _db_call(lambda r: r.mark_raw_deleted(video_id))


@celery_app.task(name="tasks.put_raw_test_object")
def put_raw_test_object(object_key: str, payload_text: str = "hello from celery"):
    bucket_name = os.getenv("RAW_BUCKET", "raw-videos")
    s3 = get_s3_client()
    ensure_bucket(s3, bucket_name)
    body = payload_text.encode("utf-8")
    s3.put_object(Bucket=bucket_name, Key=object_key, Body=body, ContentType="text/plain; charset=utf-8")
    return {"status": "uploaded", "bucket": bucket_name, "key": object_key, "bytes": len(body)}


@celery_app.task(
    bind=True,
    name="tasks.process_video_hls",
    acks_late=True,
    reject_on_worker_lost=True,
    soft_time_limit=SOFT_LIMIT,
    time_limit=HARD_LIMIT,
)
def process_video_hls(self, video_id: str, raw_bucket: str, raw_key: str):
    task_id = self.request.id
    hls_bucket = os.environ.get("HLS_BUCKET", "hls-streams")

    if not _db_call(lambda r: r.claim_for_processing(video_id, task_id)):
        log.info("video %s: задача %s пропущена (устарела, дубль или видео удалено)", video_id, task_id)
        return {"video_id": video_id, "status": "skipped"}

    revision = uuid.uuid4().hex[:12]
    hls_prefix = f"hls/{video_id}/{revision}"
    s3 = get_s3_client()
    tmp_dir = Path(tempfile.mkdtemp(prefix=f"hls_{video_id}_"))
    started = time.monotonic()
    try:
        ensure_hls_bucket(s3, hls_bucket)
        s3.head_object(Bucket=raw_bucket, Key=raw_key)

        src = tmp_dir / f"source{Path(raw_key).suffix or '.mp4'}"
        s3.download_file(raw_bucket, raw_key, str(src))

        info = transcode.probe(src)
        renditions = transcode.plan_renditions(info.width, info.height)
        out_root = tmp_dir / "out"
        for r in renditions:
            cmd = transcode.build_ffmpeg_cmd(src, out_root / r.name, r, info.has_audio)
            transcode.run_ffmpeg(cmd, timeout=FFMPEG_TIMEOUT)
            if not (out_root / r.name / "index.m3u8").exists():
                raise RuntimeError(f"ffmpeg не создал плейлист для {r.name}")

        (out_root / "master.m3u8").write_text(transcode.build_master_playlist(renditions), encoding="utf-8")

        files = sorted(p for p in out_root.rglob("*") if p.is_file() and p.name != "master.m3u8")
        files.append(out_root / "master.m3u8")
        for f in files:
            s3.upload_file(
                str(f), hls_bucket, f"{hls_prefix}/{f.relative_to(out_root).as_posix()}",
                ExtraArgs={"ContentType": _content_type(f), "CacheControl": IMMUTABLE},
            )

        playlist_key = f"{hls_prefix}/master.m3u8"
        ok = _db_call(lambda r: r.mark_ready(
            video_id, task_id=task_id, hls_prefix=hls_prefix, playlist_key=playlist_key,
            duration_sec=info.duration, width=info.width, height=info.height,
            renditions=[x.height for x in renditions],
        ))
        if not ok:
            delete_prefix(s3, hls_bucket, hls_prefix)
            return {"video_id": video_id, "status": "skipped"}

        try:
            delete_prefix(s3, hls_bucket, f"hls/{video_id}/", keep_prefix=hls_prefix)
            if RAW_RETENTION_DAYS == 0:
                _delete_raw(s3, video_id, raw_bucket, raw_key)
        except Exception:
            log.exception("video %s: post-ready cleanup не удался", video_id)

        return {
            "video_id": video_id, "status": "ready", "hls_prefix": hls_prefix,
            "renditions": [r.height for r in renditions], "duration": info.duration,
            "elapsed_sec": round(time.monotonic() - started, 1),
        }

    except BaseException as exc:
        if isinstance(exc, SoftTimeLimitExceeded):
            reason = f"Превышен лимит времени обработки ({SOFT_LIMIT}s)"
        else:
            reason = f"{type(exc).__name__}: {exc}"
        log.exception("video %s: обработка не удалась", video_id)
        try:
            delete_prefix(s3, hls_bucket, hls_prefix)
        except Exception:
            log.exception("video %s: не удалось очистить %s", video_id, hls_prefix)
        try:
            _db_call(lambda r: r.mark_failed(video_id, task_id=task_id, reason=reason))
        except Exception:
            log.exception("video %s: не удалось записать failed", video_id)
        raise
    finally:
        shutil.rmtree(tmp_dir, ignore_errors=True)


@celery_app.task(name="tasks.delete_video_artifacts")
def delete_video_artifacts(video_id: str, raw_bucket: str, raw_key: str):
    """Вызывается API после удаления строки из MySQL. Идемпотентна."""
    hls_bucket = os.environ.get("HLS_BUCKET", "hls-streams")
    s3 = get_s3_client()
    n = delete_prefix(s3, hls_bucket, f"hls/{video_id}/")
    try:
        s3.delete_object(Bucket=raw_bucket, Key=raw_key)
    except ClientError:
        log.warning("не удалось удалить raw %s/%s", raw_bucket, raw_key)
    return {"video_id": video_id, "hls_objects_deleted": n}


@celery_app.task(name="tasks.cleanup_orphans")
def cleanup_orphans(dry_run: bool = True):
    hls_bucket = os.environ.get("HLS_BUCKET", "hls-streams")
    s3 = get_s3_client()
    report = {"stale_prefixes": [], "raw_deleted": []}

    db = SessionLocal()
    try:
        repo = VideoRepository(db)
        paginator = s3.get_paginator("list_objects_v2")
        video_dirs = set()
        for page in paginator.paginate(Bucket=hls_bucket, Prefix="hls/", Delimiter="/"):
            video_dirs.update(p["Prefix"] for p in page.get("CommonPrefixes", []))
        for vdir in video_dirs:  # "hls/<id>/"
            vid = vdir.split("/")[1]
            current = repo.current_hls_prefix(vid) if repo.exists(vid) else None
            for page in paginator.paginate(Bucket=hls_bucket, Prefix=vdir, Delimiter="/"):
                for rev in page.get("CommonPrefixes", []):
                    rev_prefix = rev["Prefix"].rstrip("/")
                    if rev_prefix != current:
                        report["stale_prefixes"].append(rev_prefix)
                        if not dry_run:
                            delete_prefix(s3, hls_bucket, rev_prefix + "/")

        if RAW_RETENTION_DAYS > 0:
            border = datetime.now(timezone.utc).replace(tzinfo=None) - timedelta(days=RAW_RETENTION_DAYS)
            rows = db.scalars(select(Video).where(
                Video.status == "ready", Video.raw_deleted_at.is_(None), Video.updated_at < border)).all()
            for v in rows:
                report["raw_deleted"].append(v.id)
                if not dry_run:
                    _delete_raw(s3, v.id, v.raw_bucket, v.raw_key)
    finally:
        db.close()
    return report
