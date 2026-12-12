from sqlalchemy import delete, select, update
from sqlalchemy.orm import Session

from shared.db import Video

ERROR_MAX_LEN = 4000


class VideoRepository:
    def __init__(self, session: Session):
        self.session = session

    def create(
        self,
        *,
        video_id: str,
        original_filename: str,
        raw_bucket: str,
        raw_key: str,
        status: str = "uploaded",
        content_type: str | None = None,
        size_bytes: int | None = None,
        owner: str | None = None,
        visibility: str = "private",
    ) -> Video:
        video = Video(
            id=video_id,
            original_filename=original_filename,
            raw_bucket=raw_bucket,
            raw_key=raw_key,
            status=status,
            content_type=content_type,
            size_bytes=size_bytes,
            owner=owner,
            visibility=visibility,
        )
        self.session.add(video)
        return video

    def get_by_id(self, video_id: str) -> Video | None:
        return self.session.get(Video, video_id)

    def mark_queued(self, video_id: str, celery_task_id: str) -> Video | None:
        video = self.session.get(Video, video_id)
        if video is None:
            return None
        video.status = "queued"
        video.celery_task_id = celery_task_id
        video.error_message = None
        return video

    def delete(self, video_id: str) -> bool:
        res = self.session.execute(delete(Video).where(Video.id == video_id))
        return res.rowcount == 1

    def claim_for_processing(self, video_id: str, task_id: str) -> bool:
        res = self.session.execute(
            update(Video)
            .where(
                Video.id == video_id,
                Video.celery_task_id == task_id,
                Video.status.in_(("queued", "processing")),
            )
            .values(status="processing", error_message=None)
        )
        return res.rowcount == 1

    def mark_ready(
        self,
        video_id: str,
        *,
        task_id: str,
        hls_prefix: str,
        playlist_key: str,
        duration_sec: float,
        width: int,
        height: int,
        renditions: list[int],
    ) -> bool:
        res = self.session.execute(
            update(Video)
            .where(Video.id == video_id, Video.celery_task_id == task_id)
            .values(
                status="ready",
                hls_prefix=hls_prefix,
                hls_playlist_key=playlist_key,
                duration_sec=duration_sec,
                width=width,
                height=height,
                renditions=",".join(str(r) for r in renditions),
                error_message=None,
            )
        )
        return res.rowcount == 1

    def mark_failed(self, video_id: str, *, task_id: str, reason: str) -> bool:
        res = self.session.execute(
            update(Video)
            .where(Video.id == video_id, Video.celery_task_id == task_id)
            .values(status="failed", error_message=reason[-ERROR_MAX_LEN:])
        )
        return res.rowcount == 1

    def mark_raw_deleted(self, video_id: str) -> None:
        from sqlalchemy import func
        self.session.execute(
            update(Video).where(Video.id == video_id).values(raw_deleted_at=func.now())
        )

    def exists(self, video_id: str) -> bool:
        return self.session.scalar(select(Video.id).where(Video.id == video_id)) is not None

    def current_hls_prefix(self, video_id: str) -> str | None:
        return self.session.scalar(select(Video.hls_prefix).where(Video.id == video_id))
