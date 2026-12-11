import os
import shutil
import subprocess
import tempfile
from pathlib import Path

import boto3
from botocore.exceptions import ClientError

from app.celery_app import celery_app
from shared.db import SessionLocal
from shared.repositories.video import VideoRepository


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


def _set_video_status(video_id: str, status: str, hls_prefix: str | None = None) -> None:
    db = SessionLocal()
    try:
        repo = VideoRepository(db)
        repo.set_status(video_id, status, hls_prefix=hls_prefix)
        db.commit()
    except Exception:
        db.rollback()
        raise
    finally:
        db.close()


def _content_type_for_file(path: Path) -> str:
    if path.suffix == ".m3u8":
        return "application/vnd.apple.mpegurl"
    if path.suffix == ".ts":
        return "video/mp2t"
    return "application/octet-stream"


@celery_app.task(name="tasks.put_raw_test_object")
def put_raw_test_object(object_key: str, payload_text: str = "hello from celery"):
    bucket_name = os.getenv("RAW_BUCKET", "raw-videos")
    s3 = get_s3_client()
    ensure_bucket(s3, bucket_name)

    body = payload_text.encode("utf-8")
    s3.put_object(
        Bucket=bucket_name,
        Key=object_key,
        Body=body,
        ContentType="text/plain; charset=utf-8",
    )

    return {
        "status": "uploaded",
        "bucket": bucket_name,
        "key": object_key,
        "bytes": len(body),
    }


@celery_app.task(name="tasks.process_video_hls")
def process_video_hls(video_id: str, raw_bucket: str, raw_key: str):
    hls_bucket = os.environ.get("HLS_BUCKET", "hls-streams")
    hls_prefix = f"hls/{video_id}"
    s3 = get_s3_client()

    _set_video_status(video_id, "processing")

    tmp_dir = Path(tempfile.mkdtemp(prefix=f"hls_{video_id}_"))
    try:
        ensure_bucket(s3, hls_bucket)
        s3.head_object(Bucket=raw_bucket, Key=raw_key)

        ext = Path(raw_key).suffix or ".mp4"
        input_path = tmp_dir / f"source{ext}"
        out_dir = tmp_dir / "out"
        out_dir.mkdir(parents=True, exist_ok=True)
        playlist_path = out_dir / "index.m3u8"
        segment_pattern = str(out_dir / "segment_%03d.ts")

        s3.download_file(raw_bucket, raw_key, str(input_path))

        cmd = [
            "ffmpeg",
            "-y",
            "-i",
            str(input_path),
            "-c:v",
            "libx264",
            "-preset",
            "veryfast",
            "-crf",
            "23",
            "-c:a",
            "aac",
            "-b:a",
            "128k",
            "-hls_time",
            "4",
            "-hls_playlist_type",
            "vod",
            "-hls_segment_filename",
            segment_pattern,
            str(playlist_path),
        ]
        subprocess.run(cmd, check=True, capture_output=True, text=True)

        segments = sorted(p for p in out_dir.iterdir() if p.is_file() and p.name != "index.m3u8")
        for seg in segments:
            s3.upload_file(
                str(seg),
                hls_bucket,
                f"{hls_prefix}/{seg.name}",
                ExtraArgs={"ContentType": _content_type_for_file(seg)},
            )

        if not playlist_path.exists():
            raise RuntimeError("FFmpeg did not produce index.m3u8")

        s3.upload_file(
            str(playlist_path),
            hls_bucket,
            f"{hls_prefix}/index.m3u8",
            ExtraArgs={"ContentType": _content_type_for_file(playlist_path)},
        )

        _set_video_status(video_id, "ready", hls_prefix=hls_prefix)
        return {
            "video_id": video_id,
            "status": "ready",
            "hls_bucket": hls_bucket,
            "hls_prefix": hls_prefix,
            "segments_count": len(segments),
        }
    except Exception:
        _set_video_status(video_id, "failed")
        raise
    finally:
        shutil.rmtree(tmp_dir, ignore_errors=True)