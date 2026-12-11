from fastapi import APIRouter, Form, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from app.templating import templates



router = APIRouter(tags=["pages"])

@router.get("/", response_class=HTMLResponse)
def index(request: Request):
    return templates.TemplateResponse(
        request=request,
        name="index.html",
        context={
            "headline": "VideoContour — главная страница",
        },
    )


@router.get("/login", response_class=HTMLResponse)
def login_page(request: Request):
    return templates.TemplateResponse(
        request=request,
        name="login.html",
        context={"error": None},
    )


@router.post("/login")
def login_submit(request: Request, username: str = Form(...), password: str = Form(...)):
    # Здесь позже подключите проверку пользователя через репозиторий и сессию/токен
    if not username.strip() or not password:
        return templates.TemplateResponse(
            request=request,
            name="login.html",
            context={"error": "Введите логин и пароль"},
            status_code=400,
        )
    response = RedirectResponse(url="/", status_code=303)
    response.set_cookie(key="session_user", value=username.strip(), httponly=True, samesite="lax")
    return response


@router.post("/logout")
def logout():
    response = RedirectResponse(url="/login", status_code=303)
    response.delete_cookie("session_user")
    return response