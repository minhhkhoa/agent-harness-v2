#//- trả giao diện /playground bản gọn để kiểm thử nhanh chat sync/stream nội bộ
from pathlib import Path

from fastapi import APIRouter
from fastapi.responses import HTMLResponse

WEB_DIR = Path(__file__).resolve().parent.parent / "web"

router = APIRouter(tags=["playground"])


@router.get("/playground", response_class=HTMLResponse)
async def playground_page() -> HTMLResponse:
    #//- phục vụ trang html playground tĩnh, không chứa sẵn api key hay cấu hình nội bộ
    html_path = WEB_DIR / "playground.html"
    return HTMLResponse(content=html_path.read_text(encoding="utf-8"))
