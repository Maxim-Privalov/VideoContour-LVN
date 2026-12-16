import os
import re
from dataclasses import dataclass

MAX_UPLOAD_BYTES = int(os.environ.get("MAX_UPLOAD_BYTES", str(2 * 1024**3)))  # = client_max_body_size в nginx
MIN_UPLOAD_BYTES = 1024
MAX_FILENAME_LEN = 255

ALLOWED = {
    ".mp4": {"video/mp4"},
    ".m4v": {"video/x-m4v", "video/mp4"},
    ".mov": {"video/quicktime"},
    ".mkv": {"video/x-matroska"},
    ".webm": {"video/webm"},
    ".avi": {"video/x-msvideo", "video/avi"},
}
_BAD_NAME = re.compile(r"[\x00-\x1f\x7f/\\]")


class UploadValidationError(Exception):
    def __init__(self, status: int, detail: str):
        self.status, self.detail = status, detail
        super().__init__(detail)


@dataclass
class ValidatedUpload:
    filename: str
    ext: str
    content_type: str
    size: int


def sniff_container(head: bytes) -> set[str]:
    if len(head) >= 12 and head[4:8] == b"ftyp":
        return {".mp4", ".m4v", ".mov"}
    if head[:4] == b"\x1a\x45\xdf\xa3":
        return {".mkv", ".webm"}
    if head[:4] == b"RIFF" and head[8:12] == b"AVI ":
        return {".avi"}
    return set()


def validate_upload(filename: str | None, content_type: str | None, size: int, head: bytes) -> ValidatedUpload:
    if not filename or not filename.strip():
        raise UploadValidationError(400, "Имя файла обязательно")
    filename = filename.strip()
    if len(filename) > MAX_FILENAME_LEN or _BAD_NAME.search(filename):
        raise UploadValidationError(400, "Недопустимое имя файла")

    ext = os.path.splitext(filename)[1].lower()
    if ext not in ALLOWED:
        raise UploadValidationError(415, f"Расширение {ext or '(нет)'} не поддерживается: {', '.join(sorted(ALLOWED))}")

    ctype = (content_type or "").split(";")[0].strip().lower()
    if ctype not in ALLOWED[ext]:
        raise UploadValidationError(415, f"Content-Type {ctype or '(нет)'} не подходит для {ext}")

    if size < MIN_UPLOAD_BYTES:
        raise UploadValidationError(400, "Файл пустой или слишком маленький")
    if size > MAX_UPLOAD_BYTES:
        raise UploadValidationError(413, f"Файл больше {MAX_UPLOAD_BYTES // 1024**2} МБ")

    if ext not in sniff_container(head):
        raise UploadValidationError(415, "Содержимое файла не похоже на заявленный видеоформат")

    return ValidatedUpload(filename=filename, ext=ext, content_type=ctype, size=size)
