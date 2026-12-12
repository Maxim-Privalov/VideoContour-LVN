import logging
import os
import re
import uuid

import boto3
from botocore.exceptions import ClientError
from celery import Celery
from fastapi import APIRouter, Depends, File, Form, HTTPException, Request, Response, UploadFile
from sqlalchemy.orm import Session

from app.deps import can_view, get_current_user
from app.validation import MAX_UPLOAD_BYTES, UploadValidationError, validate_upload
from shared.db import get_db
from shared.repositories.video import VideoRepository

log = logging.getLogger(__name__)
router = APIRouter(tags=["media"])

celery_client = Celery(
    "video_backend",
    broker=os.environ.get("CELERY_BROKER_URL", "redis://redis:6379/0"),
    backend=os.environ.get("CELERY_RESULT_BACKEND", "redis://redis:6379/1"),
)

UUID_RE = r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}"
HLS_URI_RE = re.compile(rf"^/hls/(?P<vid>{UUID_RE})/(?P<rev>[0-9a-f]{{12}})/")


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


def _enqueue(repo: VideoRepository, db: Session, video_id: str, raw_bucket: str, raw_key: str) -> str:
    task_id = str(uuid.uuid4())
    repo.mark_queued(video_id, task_id)
    db.commit()
    try:
        celery_client.send_task(
            "tasks.process_video_hls",
            task_id=task_id,
            kwargs={"video_id": video_id, "raw_bucket": raw_bucket, "raw_key": raw_key},
        )
    except Exception as exc:
        repo.mark_failed(video_id, task_id=task_id, reason=f"Не удалось поставить задачу в очередь: {exc}")
        db.commit()
        raise HTTPException(status_code=503, detail="Очередь обработки недоступна") from exc
    return task_id


def _video_dict(v) -> dict:
    return {
        "video_id": v.id,
        "original_filename": v.original_filename,
        "status": v.status,
        "task_id": v.celery_task_id,
        "duration_sec": v.duration_sec,
        "width": v.width,
        "height": v.height,
        "renditions": [int(x) for x in v.renditions.split(",")] if v.renditions else [],
        "hls_prefix": v.hls_prefix,
        "hls_playlist_key": v.hls_playlist_key,
        "error": v.error_message if v.status == "failed" else None,
        "visibility": v.visibility,
        "created_at": v.created_at,
    }


def _get_accessible_video(video_id: str, db: Session, user: str | None):
    video = VideoRepository(db).get_by_id(video_id)
    if video is None or not can_view(video, user):
        raise HTTPException(status_code=404, detail="Video not found")
    return video


@router.post("/videos/upload", status_code=202)
def upload_video(
    request: Request,
    file: UploadFile = File(...),
    visibility: str = Form("private"),
    db: Session = Depends(get_db),
    user: str | None = Depends(get_current_user),
):
    if user is None:
        raise HTTPException(status_code=401, detail="Требуется вход")
    if visibility not in ("private", "public"):
        raise HTTPException(status_code=400, detail="visibility: private | public")

    declared = request.headers.get("content-length")
    if declared and declared.isdigit() and int(declared) > MAX_UPLOAD_BYTES + 1024 * 1024:
        raise HTTPException(status_code=413, detail="Файл слишком большой")

    file.file.seek(0, os.SEEK_END)
    size = file.file.tell()
    file.file.seek(0)
    head = file.file.read(16)
    file.file.seek(0)
    try:
        v = validate_upload(file.filename, file.content_type, size, head)
    except UploadValidationError as exc:
        raise HTTPException(status_code=exc.status, detail=exc.detail) from exc

    video_id = str(uuid.uuid4())
    raw_bucket = os.environ.get("RAW_BUCKET", "raw-videos")
    raw_key = f"videos/{video_id}/source{v.ext}" 

    s3 = get_s3_client()
    try:
        ensure_bucket(s3, raw_bucket)
        s3.upload_fileobj(file.file, raw_bucket, raw_key, ExtraArgs={"ContentType": v.content_type})
    except Exception as exc:
        log.exception("upload to storage failed")
        raise HTTPException(status_code=502, detail="Не удалось сохранить файл в хранилище") from exc

    repo = VideoRepository(db)
    try:
        repo.create(
            video_id=video_id, original_filename=v.filename, raw_bucket=raw_bucket, raw_key=raw_key,
            status="uploaded", content_type=v.content_type, size_bytes=v.size, owner=user, visibility=visibility,
        )
        db.commit()
    except Exception as exc:
        db.rollback()
        try:
            s3.delete_object(Bucket=raw_bucket, Key=raw_key)
        except Exception:
            log.exception("cleanup raw after db failure failed")
        raise HTTPException(status_code=500, detail="Не удалось сохранить видео в БД") from exc

    task_id = _enqueue(repo, db, video_id, raw_bucket, raw_key)
    return {"video_id": video_id, "status": "queued", "task_id": task_id}


@router.get("/videos/{video_id}")
def get_video_status(video_id: str, db: Session = Depends(get_db), user: str | None = Depends(get_current_user)):
    return _video_dict(_get_accessible_video(video_id, db, user))


@router.get("/videos/{video_id}/playback")
def get_playback(video_id: str, db: Session = Depends(get_db), user: str | None = Depends(get_current_user)):
    video = _get_accessible_video(video_id, db, user)
    if video.status != "ready" or not video.hls_playlist_key:
        raise HTTPException(status_code=409, detail={"status": video.status, "error": video.error_message})
    return {
        "video_id": video.id,
        "playlist_url": "/" + video.hls_playlist_key,
        "duration_sec": video.duration_sec,
        "renditions": [int(x) for x in video.renditions.split(",")] if video.renditions else [],
    }


@router.post("/videos/{video_id}/reprocess", status_code=202)
def reprocess_video(video_id: str, db: Session = Depends(get_db), user: str | None = Depends(get_current_user)):
    video = _get_accessible_video(video_id, db, user)
    if video.owner != user:
        raise HTTPException(status_code=403, detail="Только владелец")
    if video.status in ("queued", "processing"):
        raise HTTPException(status_code=409, detail="Видео уже обрабатывается")
    if video.raw_deleted_at is not None:
        raise HTTPException(status_code=410, detail="Исходник удалён по политике хранения")
    task_id = _enqueue(VideoRepository(db), db, video.id, video.raw_bucket, video.raw_key)
    return {"video_id": video.id, "status": "queued", "task_id": task_id}


@router.delete("/videos/{video_id}", status_code=204)
def delete_video(video_id: str, db: Session = Depends(get_db), user: str | None = Depends(get_current_user)):
    video = _get_accessible_video(video_id, db, user)
    if video.owner != user:
        raise HTTPException(status_code=403, detail="Только владелец")
    raw_bucket, raw_key = video.raw_bucket, video.raw_key
    repo = VideoRepository(db)
    try:
        repo.delete(video_id)
        db.commit()
    except Exception as exc:
        db.rollback()
        raise HTTPException(status_code=500, detail="Не удалось удалить видео") from exc
    try:
        celery_client.send_task("tasks.delete_video_artifacts",
                                kwargs={"video_id": video_id, "raw_bucket": raw_bucket, "raw_key": raw_key})
    except Exception:
        log.exception("не удалось поставить задачу очистки для %s", video_id)
    return Response(status_code=204)


@router.get("/internal/hls-auth", include_in_schema=False)
def hls_auth(request: Request, db: Session = Depends(get_db), user: str | None = Depends(get_current_user)):
    """Subrequest от nginx (auth_request) для каждого /hls/... запроса. 2xx — пропустить."""
    original = request.headers.get("x-original-uri", "")
    m = HLS_URI_RE.match(original)
    if not m:
        raise HTTPException(status_code=403)
    if user is None:
        raise HTTPException(status_code=401)
    video = VideoRepository(db).get_by_id(m["vid"])
    if (video is None or video.status != "ready" or not video.hls_prefix
            or not video.hls_prefix.endswith("/" + m["rev"]) or not can_view(video, user)):
        raise HTTPException(status_code=403)
    return Response(status_code=204)
