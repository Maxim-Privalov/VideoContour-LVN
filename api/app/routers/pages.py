from fastapi import APIRouter, Depends, Form, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from sqlalchemy.orm import Session

from app.deps import can_view, get_current_user
from app.templating import templates
from shared.db import get_db
from shared.repositories.video import VideoRepository

router = APIRouter(tags=["pages"])


@router.get("/", response_class=HTMLResponse)
def index(request: Request):
    return templates.TemplateResponse(
        request=request,
        name="index.html",
        context={"headline": "VideoContour — главная страница"},
    )


@router.get("/watch/{video_id}", response_class=HTMLResponse)
def watch_page(video_id: str, request: Request, db: Session = Depends(get_db),
               user: str | None = Depends(get_current_user)):
    if user is None:
        return RedirectResponse(url="/login", status_code=303)
    video = VideoRepository(db).get_by_id(video_id)
    if video is None or not can_view(video, user):
        raise HTTPException(status_code=404, detail="Video not found")
    return templates.TemplateResponse(
        request=request, name="watch.html",
        context={"video_id": video.id, "title": video.original_filename},
    )


@router.get("/login", response_class=HTMLResponse)
def login_page(request: Request):
    return templates.TemplateResponse(request=request, name="login.html", context={"error": None})


@router.post("/login")
def login_submit(request: Request, username: str = Form(...), password: str = Form(...)):
    if not username.strip() or not password:
        return templates.TemplateResponse(
            request=request, name="login.html",
            context={"error": "Введите логин и пароль"}, status_code=400,
        )
    response = RedirectResponse(url="/", status_code=303)
    response.set_cookie(key="session_user", value=username.strip(), httponly=True, samesite="lax")
    return response


@router.post("/logout")
def logout():
    response = RedirectResponse(url="/login", status_code=303)
    response.delete_cookie("session_user")
    return response
