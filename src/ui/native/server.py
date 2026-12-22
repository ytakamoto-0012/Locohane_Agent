"""HTTP のルートと、アプリの起動・終了。"""
# Chainlit 2.12.0（https://github.com/Chainlit/chainlit、Apache License 2.0）の一部を元に、Locohane 用に書き直したもの。

from __future__ import annotations

import asyncio
import fnmatch
import logging
import mimetypes
import os
import re
import webbrowser
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Annotated, Any, Optional, Union

import socketio
from fastapi import APIRouter, Depends, FastAPI, HTTPException, Request, Response, UploadFile
from fastapi.middleware.gzip import GZipMiddleware
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse
from fastapi.security import OAuth2PasswordRequestForm
from pydantic import BaseModel
from starlette.middleware.cors import CORSMiddleware

from .auth import clear_auth_cookie, create_jwt, get_configuration, get_current_user, set_auth_cookie
from .common import is_path_inside, logger, spawn
from .config import APP_ROOT, PUBLIC_DIR, config, load_module
from .context import init_ws_context
from .data import get_data_layer
from .element import Action
from .session import WebsocketSession, ws_sessions_id
from .socket import sio
from .types import PersistedUser, User

SOCKET_IO_PATH = "/ws/socket.io"

# Windows のレジストリの設定次第で text/plain になり、ブラウザがスクリプトを実行しなくなるため固定する
mimetypes.add_type("application/javascript", ".js")
mimetypes.add_type("application/javascript", ".mjs")
mimetypes.add_type("text/css", ".css")


async def _watch_files(stop: asyncio.Event) -> None:
    """--watch: Python のファイルが変わったら app.py を読み直し、画面にも読み込み直させる。"""
    from watchfiles import PythonFilter, awatch

    async for changes in awatch(APP_ROOT, watch_filter=PythonFilter(), stop_event=stop):
        logger.info("Reloading the app: %s", ", ".join(sorted({Path(path).name for _, path in changes})))
        try:
            config.load()
            load_module(config.run.module_name or "app.py", reload=True)
        except Exception:  # noqa: BLE001 - 書きかけのファイルでサーバーごと落とさない
            logger.exception("Could not reload the app")
            continue
        await sio.emit("reload", {})


@asynccontextmanager
async def lifespan(_app: FastAPI):
    run = config.run
    if config.code.on_app_startup:
        await config.code.on_app_startup()
    host = "localhost" if run.host in ("127.0.0.1", "0.0.0.0") else run.host
    url = f"{'https' if run.https else 'http'}://{host}:{run.port}"
    logger.info("Your app is available at %s", url)

    async def open_browser() -> None:
        await asyncio.sleep(1)
        await asyncio.to_thread(webbrowser.open, url)

    if not run.headless:
        spawn(open_browser())
    stop = asyncio.Event()
    watcher = spawn(_watch_files(stop)) if run.watch else None
    try:
        yield
    finally:
        try:
            stop.set()
            if watcher:
                await asyncio.wait([watcher], timeout=2)
            if config.code.on_app_shutdown:
                await config.code.on_app_shutdown()
            if data_layer := get_data_layer():
                await data_layer.close()
            for session in list(ws_sessions_id.values()):
                session.remove_files()
        except asyncio.CancelledError:
            pass
        finally:
            if run.exit_on_shutdown:
                # 残ったスレッド（読み取り・推論の待ち）を待たずに終わる
                logging.shutdown()
                os._exit(0)


app = FastAPI(lifespan=lifespan, title="Locohane")
app.mount(SOCKET_IO_PATH, socketio.ASGIApp(socketio_server=sio, socketio_path=""))


class _GZip(GZipMiddleware):
    """Socket.IO のパスは圧縮しない（Safari で接続できなくなるため）。"""

    async def __call__(self, scope, receive, send) -> None:
        if scope["type"] == "http" and not scope["path"].startswith(SOCKET_IO_PATH):
            await super().__call__(scope, receive, send)
        else:
            await self.app(scope, receive, send)


app.add_middleware(
    CORSMiddleware,
    allow_origins=config.project.allow_origins,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)
app.add_middleware(_GZip)

router = APIRouter()
CurrentUser = Annotated[Union[User, PersistedUser, None], Depends(get_current_user)]


# --- 静的ファイル ---


def _build_dir() -> Path:
    return APP_ROOT / config.ui.custom_build


def _serve_file(base: Path, filename: str) -> FileResponse:
    path = (base / filename).resolve()
    if not is_path_inside(path, base):
        raise HTTPException(status_code=400, detail="Invalid filename")
    if not path.is_file():
        raise HTTPException(status_code=404, detail="File not found")
    return FileResponse(path)


@router.get("/public/{filename:path}")
async def serve_public_file(filename: str):
    return _serve_file(PUBLIC_DIR, filename)


@router.get("/assets/{filename:path}")
async def serve_asset_file(filename: str):
    return _serve_file(_build_dir() / "assets", filename)


# --- ログイン ---


@router.get("/auth/config")
async def auth_config():
    return get_configuration()


@router.post("/login")
async def login(request: Request, form: Annotated[OAuth2PasswordRequestForm, Depends()]):
    if not config.code.password_auth_callback:
        raise HTTPException(status_code=400, detail="No auth_callback defined")
    user = await config.code.password_auth_callback(form.username, form.password)
    if not user:
        raise HTTPException(status_code=401, detail="credentialssignin")
    if data_layer := get_data_layer():
        try:
            await data_layer.create_user(user)
        except Exception:  # noqa: BLE001 - 利用者の表に書けなくてもログインはできる
            logger.exception("Error creating user")
    response = JSONResponse({"success": True})
    set_auth_cookie(request, response, create_jwt(user))
    return response


@router.post("/logout")
async def logout(request: Request, response: Response):
    clear_auth_cookie(request, response)
    return {"success": True}


@router.get("/user")
async def get_user(current_user: CurrentUser) -> Union[User, PersistedUser, None]:
    return current_user


# --- 画面が最初に読む設定 ---


@router.get("/project/settings")
async def project_settings(current_user: CurrentUser):
    return {"dataPersistence": get_data_layer() is not None, "threadResumable": bool(config.code.on_chat_resume)}


@router.post("/set-session-cookie")
async def set_session_cookie():
    """何もしない。@chainlit/react-client が接続のたびに呼ぶため、エラーにしないだけ（段階 3 で無くす）。"""
    return {"message": "Session cookie set"}


# --- セッションへの操作 ---


def _own_session(session_id: str, user: User | PersistedUser | None) -> WebsocketSession:
    """呼び出した利用者自身のセッション。無い・他人のものなら 404（あるかどうかも教えない）。"""
    session = WebsocketSession.get_by_id(session_id)
    if session is None or (user and (not session.user or session.user.identifier != user.identifier)):
        raise HTTPException(status_code=404, detail="Session not found")
    return session


class _ActionRequest(BaseModel):
    action: dict[str, Any]
    sessionId: str


@router.post("/project/action")
async def call_action(payload: _ActionRequest, current_user: CurrentUser):
    session = _own_session(payload.sessionId, current_user)
    action = Action(**payload.action)
    callback = config.code.action_callbacks.get(action.name)
    if callback is None:
        raise HTTPException(status_code=404, detail=f"No callback found for action {action.name}")
    context = init_ws_context(session)
    if not session.has_first_interaction:
        session.has_first_interaction = True
        spawn(context.emitter.init_thread(action.name))
    return JSONResponse({"success": True, "response": await callback(action)})


def _check_upload(file: UploadFile) -> None:
    """.chainlit/config.toml の [features.spontaneous_file_upload] に合わないファイルを断る。"""
    limits = config.upload
    if not limits.enabled:
        raise HTTPException(status_code=400, detail="File upload is not enabled")
    if limits.max_size_mb is not None and (file.size or 0) > limits.max_size_mb * 1024 * 1024:
        raise HTTPException(status_code=400, detail="File size too large")
    if limits.accept is None:
        return
    accept = limits.accept if isinstance(limits.accept, dict) else {pattern: [] for pattern in limits.accept}
    name = (file.filename or "").lower()
    for pattern, extensions in accept.items():
        if fnmatch.fnmatch(file.content_type or "", pattern):
            if not extensions or name.endswith(tuple(ext.lower() for ext in extensions)):
                return
    raise HTTPException(status_code=400, detail="File type not allowed")


@router.post("/project/file")
async def upload_file(current_user: CurrentUser, session_id: str, file: UploadFile):
    session = _own_session(session_id, current_user)
    try:
        if not file.filename or not file.content_type:
            raise HTTPException(status_code=400, detail="The file needs a name and a content type")
        _check_upload(file)
        return await session.persist_file(name=file.filename, content=await file.read(), mime=file.content_type)
    finally:
        await file.close()


@router.get("/project/file/{file_id}")
async def get_file(file_id: str, session_id: str, current_user: CurrentUser):
    file = _own_session(session_id, current_user).files.get(file_id)
    if file is None:
        raise HTTPException(status_code=404, detail="File not found")
    return FileResponse(file["path"], media_type=file["type"])


# --- 画面 ---


@router.get("/health")
def health_check():
    return {"status": "ok"}


@router.head("/")
def status_check():
    return {"message": "Site is operational"}


def _index_html() -> str:
    html = (_build_dir() / "index.html").read_text(encoding="utf-8")
    css = config.ui.custom_css
    link = f'<link rel="stylesheet" type="text/css" href="{css}">' if css else ""
    return re.sub(r"<!-- (TAG|JS) INJECTION PLACEHOLDER -->", "", html).replace(
        "<!-- CSS INJECTION PLACEHOLDER -->", link
    )


# app.py のルートは、この catch-all より前へ並べ替えて登録される
@router.get("/{full_path:path}")
async def serve(full_path: str):
    return HTMLResponse(_index_html())


app.include_router(router)
