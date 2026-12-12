"""FastAPI 应用入口。"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from fastapi import FastAPI
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

from app import __version__
from app.api.routes import router as api_router
from app.config import BUNDLE_DIR, get_config, is_mock_mode
from app.db import Database, get_db
from app.engine.profiler import UserProfiler
from app.engine.recommender import MusicRecommender
from app.models import HealthResponse

STATIC_DIR = BUNDLE_DIR / "static"


def create_app(
    db: Database | None = None,
    config: dict[str, Any] | None = None,
    auto_seed: bool = True,
) -> FastAPI:
    config = config or get_config()
    db = db or get_db()
    profiler = UserProfiler(db, config)
    recommender = MusicRecommender(db, config, profiler)

    app = FastAPI(
        title="网易云私人电台",
        description="本地网易云音乐双轨推荐工具：库内唤醒 + 库外发现",
        version=__version__,
    )
    app.state.db = db
    app.state.config = config
    app.state.profiler = profiler
    app.state.recommender = recommender
    app.state.ncm_adapter = None

    app.include_router(api_router)

    if auto_seed and is_mock_mode(config) and db.count_library() == 0:
        try:
            from app.mock_data import seed_mock_data

            seed_mock_data(db, reset=False)
            profiler.build_profile()
        except Exception as exc:  # pragma: no cover - 启动兜底
            print(f"[WARN] 写入模拟数据失败：{exc}")

    if STATIC_DIR.is_dir():
        app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")

    @app.get("/", include_in_schema=False)
    def index() -> FileResponse:
        return FileResponse(STATIC_DIR / "index.html")

    @app.get("/mini", include_in_schema=False)
    def mini() -> FileResponse:
        built = STATIC_DIR / "dist" / "index.html"
        headers = {"Cache-Control": "no-store"}
        if built.is_file():
            return FileResponse(built, headers=headers)
        return FileResponse(STATIC_DIR / "mini.html", headers=headers)

    @app.get("/favicon.ico", include_in_schema=False)
    def favicon():
        icon = STATIC_DIR / "favicon.svg"
        if icon.exists():
            return FileResponse(icon, media_type="image/svg+xml")
        return FileResponse(STATIC_DIR / "index.html", status_code=204)

    @app.get("/api/health", response_model=HealthResponse, tags=["api"])
    def health() -> HealthResponse:
        return HealthResponse(ok=True, version=__version__)

    return app


app = create_app()


if __name__ == "__main__":  # pragma: no cover
    import uvicorn

    cfg = get_config()
    uvicorn.run(app, host=cfg["server"]["host"], port=int(cfg["server"]["port"]))
