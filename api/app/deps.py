from fastapi import Request


def get_current_user(request: Request) -> str | None:
    value = request.cookies.get("session_user")
    return value.strip() if value and value.strip() else None


def can_view(video, user: str | None) -> bool:
    if user is None:
        return False
    if video.visibility == "public":  # public - авторизованный
        return True
    return video.owner is not None and video.owner == user
