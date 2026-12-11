from sqlalchemy.orm import Session
from shared.db import Video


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
    ) -> Video:
        video = Video(
            id=video_id,
            original_filename=original_filename,
            raw_bucket=raw_bucket,
            raw_key=raw_key,
            status=status,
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
        return video

    def set_status(self, video_id: str, status: str, hls_prefix: str | None = None) -> Video | None:
        video = self.session.get(Video, video_id)
        if video is None:
            return None
        video.status = status
        if hls_prefix is not None:
            video.hls_prefix = hls_prefix
        return video