import os
import uuid
import boto3
from botocore.exceptions import ClientError
from celery import Celery
from fastapi import APIRouter, Depends, File, HTTPException, UploadFile
from sqlalchemy.orm import Session

from shared.db import get_db
from shared.repositories.video import VideoRepository

router = APIRouter(prefix="/videos", tags=["media"])

celery_client = Celery(
    "video_backend",
    broker=os.environ.get("CELERY_BROKER_URL", "redis://redis:6379/0"),
    backend=os.environ.get("CELERY_RESULT_BACKEND", "redis://redis:6379/1"),
)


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


@router.post("/upload")
def upload_video(
    file: UploadFile = File(...),
    db: Session = Depends(get_db),
):
    if not file.filename:
        raise HTTPException(status_code=400, detail="Filename is required")

    video_id = str(uuid.uuid4())
    raw_bucket = os.environ.get("RAW_BUCKET", "raw-videos")
    ext = os.path.splitext(file.filename)[1].lower() or ".mp4"
    raw_key = f"videos/{video_id}/source{ext}"

    s3 = get_s3_client()
    try:
        ensure_bucket(s3, raw_bucket)
        s3.upload_fileobj(
            file.file,
            raw_bucket,
            raw_key,
            ExtraArgs={"ContentType": file.content_type or "video/mp4"},
        )
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"Failed to upload to RustFS: {exc}") from exc

    repo = VideoRepository(db)
    try:
        repo.create(
            video_id=video_id,
            original_filename=file.filename,
            raw_bucket=raw_bucket,
            raw_key=raw_key,
            status="uploaded",
        )
        db.commit()
    except Exception as exc:
        db.rollback()
        raise HTTPException(status_code=500, detail=f"Failed to save video in MySQL: {exc}") from exc

    task = celery_client.send_task(
        "tasks.process_video_hls",
        kwargs={"video_id": video_id, "raw_bucket": raw_bucket, "raw_key": raw_key},
    )

    try:
        repo.mark_queued(video_id, task.id)
        db.commit()
    except Exception:
        db.rollback()

    return {
        "video_id": video_id,
        "raw_bucket": raw_bucket,
        "raw_key": raw_key,
        "status": "queued",
        "task_id": task.id,
    }


@router.get("/{video_id}")
def get_video_status(video_id: str, db: Session = Depends(get_db)):
    repo = VideoRepository(db)
    video = repo.get_by_id(video_id)
    if video is None:
        raise HTTPException(status_code=404, detail="Video not found")

    return {
        "video_id": video.id,
        "original_filename": video.original_filename,
        "raw_bucket": video.raw_bucket,
        "raw_key": video.raw_key,
        "hls_prefix": video.hls_prefix,
        "status": video.status,
        "task_id": video.celery_task_id,
    }