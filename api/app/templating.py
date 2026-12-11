import os
from pathlib import Path
from fastapi.templating import Jinja2Templates

APP_DIR = Path(__file__).resolve().parent
TEMPLATES_DIR = Path(os.environ.get("TEMPLATES_DIR") or (APP_DIR / "templates"))

templates = Jinja2Templates(directory=str(TEMPLATES_DIR))