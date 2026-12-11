import os
from pathlib import Path

from contextlib import asynccontextmanager
from fastapi import FastAPI

from shared.db import Base, engine
from app.routers import media, pages


@asynccontextmanager
async def lifespan(_: FastAPI):
    Base.metadata.create_all(bind=engine)
    yield
    

APP_DIR = Path(__file__).resolve().parent

STATIC_DIR = Path(os.environ.get("STATIC_DIR") or (APP_DIR / "static"))


app = FastAPI(title="Video Platform Backend", lifespan=lifespan)

app.include_router(pages.router)
app.include_router(media.router)


@app.get("/health")
def health():
    return {"status": "ok"}