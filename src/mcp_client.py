"""MCP（Model Context Protocol）サーバーへの接続とツール変換。

仕様: https://modelcontextprotocol.io/specification

対応トランスポート: stdio のみ（SSE / streamable-http は対象外）。

役割:
- .locohane/settings.json の mcpServers を読み込む。
- サーバーごとに専用のバックグラウンドタスクで公式SDK（mcpパッケージ）の
  stdio_client + ClientSession を起動・保持する。stdio_client/ClientSession
  は開いたタスクと同じタスクで閉じる必要がある（cross-task cancel-scope
  破損を避けるため）ため、ready_event/stop_event/result_holder で
  呼び出し側とやり取りする。
- 起動後は src.tools.register_mcp_tools() へ StructuredTool のフラット
  リストを渡すだけで、以降のツール実行は既存の ImageAwareToolNode に委ねる
  （MCP固有のディスパッチ経路は持たない）。

既知の限界（v1スコープ外、将来拡張の余地として残す）:
- 接続後にサーバーがクラッシュした場合の自動再接続は行わない
  （以降の呼び出しは "エラー: ..." 文字列を返すのみで、グラフは壊さない）。
- Windows上でプロセスが異常終了した場合、stdioサブプロセスが孤児化する
  リスクへの対策（Job Object等）は持たない。
- MCPツールの応答はテキストブロックのみ抽出する（image/embedded resource
  は対象外。既存の analyze_image パイプラインとは統合しない）。

使う AI（サーバーごとの "scope"）:
- 省略または "main" : メインの AI（とサブエージェント）のツールにする（src.tools.register_mcp_tools）。
- "cad_viewer"      : 3D ビューアの右のパネルの AI だけのツールにする（src.tools.register_cad_viewer_mcp_tools。
  メインの AI には見せない）。CAD とつなぐ MCP サーバー等、ビューアの操作と一緒に使うもの向け。
- それ以外の値はそのサーバーを不正としてスキップする。

接続状況の公開:
- サーバーごとの状態（接続中・接続済み・失敗・スキップ・切断）とツール一覧・
  呼び出し回数・最後の呼び出しを _STATUS に記録し、get_mcp_status() で返す。
  app.py が runtime_status.json へ書き出し、設定ダッシュボードのモニター画面が表示する。
"""

from __future__ import annotations

import asyncio
import copy
import json
import logging
import os
import re
import traceback
from contextlib import AsyncExitStack
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import anyio
from langchain_core.tools import BaseTool, StructuredTool
from mcp import ClientSession, MCPError, StdioServerParameters
from mcp.client.stdio import get_default_environment, stdio_client
from mcp.types import CONNECTION_CLOSED, PaginatedRequestParams

from . import tools as tools_module
from .config import Config
from .tools.tool_node import MCP_TOOL_NAME_PREFIX

logger = logging.getLogger(__name__)

# settings.json の mcpServers の各サーバーの "scope"（ツールを持たせる AI）に書ける値。
MCP_SCOPES = ("main", "cad_viewer")

_ENV_VAR_PATTERN = re.compile(r"^\$\{([A-Za-z_][A-Za-z0-9_]*)\}$")
_SERVER_NAME_PATTERN = re.compile(r"^[A-Za-z0-9_-]+$")
_TOOL_NAME_MAX_CHARS = 64  # OpenAI互換API / Claude Codeのツール名慣習に合わせる


@dataclass(frozen=True)
class McpServerSpec:
    """.locohane/settings.json の mcpServers 1エントリ分の実行時表現。"""

    name: str
    command: str
    args: list[str]
    env: dict[str, str]
    cwd: str | None
    # ツールを持たせる AI（"main" か "cad_viewer"。モジュールの説明を参照）。
    scope: str = "main"


@dataclass
class _ServerLifecycle:
    """1サーバー分のバックグラウンドタスクの制御ハンドル（shutdown時に使う）。"""

    name: str
    task: asyncio.Task
    stop_event: asyncio.Event


_LIFECYCLES: list[_ServerLifecycle] = []

# --- 接続状況（設定ダッシュボード向け。get_mcp_status() 参照） ---
# state:
#   connecting   : 接続を試みている（起動・initialize・tools/list の途中）
#   connected    : 接続済み（ツールを登録した）
#   failed       : 接続に失敗した（error に理由）
#   skipped      : 接続しなかった（skip_reason: disabled / invalid / env_missing）
#   disconnected : 接続後にサーバーとの接続が切れた（プロセスの終了等。自動再接続はしない）
_STATUS: dict[str, dict[str, Any]] = {}
_STATUS_META: dict[str, Any] = {"initialized": False, "settings_found": False, "settings_error": None}
_ERROR_TEXT_MAX_CHARS = 300


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _error_text(exc: BaseException) -> str:
    text = str(exc) or type(exc).__name__
    return f"{type(exc).__name__}: {text}"[:_ERROR_TEXT_MAX_CHARS]


def _set_status(name: str, **fields: Any) -> None:
    entry = _STATUS.setdefault(
        name,
        {
            "name": name,
            "state": None,
            "skip_reason": None,
            "error": None,
            "tools": [],
            "connected_at": None,
            "calls": 0,
            "failures": 0,
            "last_call": None,
            "scope": "main",
        },
    )
    entry.update(fields)


def _record_call(server_name: str, tool_name: str, *, ok: bool, error: str | None = None, disconnected: bool = False) -> None:
    entry = _STATUS.get(server_name)
    if entry is None:
        return
    entry["calls"] += 1
    if not ok:
        entry["failures"] += 1
    entry["last_call"] = {"at": _now_iso(), "tool": tool_name, "ok": ok, "error": error}
    if disconnected:
        entry["state"] = "disconnected"
        entry["error"] = error


def get_mcp_status() -> dict[str, Any]:
    """MCPサーバーの接続状況のスナップショットを返す（app.py が runtime_status.json へ書き出す）。

    呼び出し側が前回の値と比べて変化を判定するため、内部の辞書は複製して返す。

    Returns:
        {"initialized": init_mcp_tools() が始まったか, "settings_found": settings.json があったか,
         "servers": [サーバーごとの状態（settings.json の記載順）]}
    """
    return {**_STATUS_META, "servers": copy.deepcopy(list(_STATUS.values()))}


def _is_connection_closed(exc: BaseException) -> bool:
    if isinstance(exc, MCPError):
        return exc.code == CONNECTION_CLOSED
    return isinstance(exc, (anyio.ClosedResourceError, anyio.BrokenResourceError, anyio.EndOfStream))


def _resolve_env(server_name: str, env: dict[str, Any]) -> dict[str, str] | None:
    """env の値に含まれる ${ENV_VAR_NAME} を os.environ から展開する。

    settings.json はプロジェクトやインスタンスの設定として共有・バックアップされうるため、APIキー等の機密情報を
    平文で書かせないための緩和策（Claude Codeの .mcp.json と同じ慣習）。

    Args:
        server_name: ログ出力用のサーバー名。
        env: settings.json の env フィールド（文字列値の辞書）。

    Returns:
        展開済みの辞書。未解決の変数参照が1つでもあれば None
        （呼び出し元はそのサーバーの接続をスキップする）。
    """
    resolved: dict[str, str] = {}
    for key, value in env.items():
        text = str(value)
        m = _ENV_VAR_PATTERN.match(text)
        if m is None:
            resolved[key] = text
            continue
        actual = os.environ.get(m.group(1))
        if actual is None:
            logger.warning(
                "MCP server '%s': skipping the connection because environment variable %s is not set",
                server_name,
                m.group(1),
            )
            _set_status(
                server_name,
                state="skipped",
                skip_reason="env_missing",
                error=f"environment variable {m.group(1)} is not set",
            )
            return None
        resolved[key] = actual
    return resolved


def _parse_settings(path: Path) -> list[McpServerSpec]:
    """.locohane/settings.json の mcpServers を McpServerSpec のリストへ変換する。

    ファイル不在は空リスト（MCP機能を単にスキップする）。JSON構文エラーは
    起動時のはっきりした失敗にする（config.ini読み込み同様のfail fast方針）。
    個々のサーバーエントリの構造不正（command欠落・不正なサーバー名等）は
    そのエントリのみ警告してスキップする（1サーバーの不備で他サーバーの
    接続やアプリ起動そのものを止めない、フォールト分離）。

    Args:
        path: settings.json の絶対パス（config.mcp_settings_path）。

    Returns:
        妥当な McpServerSpec のリスト（disabled=true のエントリは除外済み）。
    """
    if not path.is_file():
        logger.info("MCP settings file not found (skipped): %s", path)
        return []

    data = json.loads(path.read_text(encoding="utf-8-sig"))  # 構文エラーは呼び出し元へ伝播
    servers = data.get("mcpServers", {}) if isinstance(data, dict) else {}
    if not isinstance(servers, dict):
        logger.warning("Skipping MCP because mcpServers is malformed: %s", path)
        return []

    specs: list[McpServerSpec] = []
    for name, raw in servers.items():
        if not _SERVER_NAME_PATTERN.match(name):
            logger.warning("Skipping an invalid MCP server name: %r", name)
            _set_status(
                str(name), state="skipped", skip_reason="invalid", error="server names may only use A-Z, a-z, 0-9, _ and -"
            )
            continue
        if not isinstance(raw, dict) or not raw.get("command"):
            logger.warning("Skipping MCP server '%s' because its definition is invalid (command is required)", name)
            _set_status(name, state="skipped", skip_reason="invalid", error="command is required")
            continue
        scope = raw.get("scope") or "main"
        if scope not in MCP_SCOPES:
            logger.warning("Skipping MCP server '%s' because its scope %r is not one of %s", name, scope, MCP_SCOPES)
            _set_status(name, state="skipped", skip_reason="invalid", error=f"scope must be one of {', '.join(MCP_SCOPES)}")
            continue
        if raw.get("disabled"):
            logger.info("Skipping MCP server '%s' because disabled=true", name)
            _set_status(name, state="skipped", skip_reason="disabled", scope=scope)
            continue
        raw_env, raw_args = raw.get("env") or {}, raw.get("args") or []
        if not isinstance(raw_env, dict) or not isinstance(raw_args, list):
            logger.warning("Skipping MCP server '%s' because args must be a list and env an object", name)
            _set_status(name, state="skipped", skip_reason="invalid", error="args must be a list and env an object")
            continue
        env = _resolve_env(name, raw_env)
        if env is None:
            continue
        # 接続は1台ずつ順に行うため、順番を待っているサーバーも「接続中」として見えるよう先に載せる
        # （ここで載せると、スキップしたサーバーと合わせて settings.json の記載順に並ぶ）。
        _set_status(name, state="connecting", scope=scope)
        specs.append(
            McpServerSpec(
                name=name,
                command=str(raw["command"]),
                args=[str(a) for a in raw_args],
                env=env,
                cwd=raw.get("cwd"),
                scope=scope,
            )
        )
    return specs


async def _list_all_tools(session: ClientSession) -> list[Any]:
    """tools/list を最後のページまで読む（ツールの多いサーバーは分けて返す）。"""
    result = await session.list_tools()
    tools, seen = list(result.tools), set()
    # 同じ続きの印を返し続けるサーバーで止まらなくならないようにする
    while (cursor := result.next_cursor) and cursor not in seen:
        seen.add(cursor)
        result = await session.list_tools(params=PaginatedRequestParams(cursor=cursor))
        tools += result.tools
    return tools


async def _run_server_lifecycle(
    spec: McpServerSpec,
    connect_timeout: float,
    ready_event: asyncio.Event,
    stop_event: asyncio.Event,
    result_holder: dict[str, Any],
) -> None:
    """1サーバー分の接続を保持し続けるバックグラウンドタスク本体。

    stdio_client/ClientSession を開いたのと同じタスク内で initialize・
    tools/list を行い、以降は stop_event がセットされるまで待機し続けた上で
    同じタスク内で AsyncExitStack を閉じる（サブプロセスの正常終了）。

    Args:
        spec: 接続先サーバーの定義。
        connect_timeout: 起動（プロセス起動+initialize+tools/list）の
            タイムアウト秒数。
        ready_event: 接続試行が完了した（成功/失敗いずれか）ことを示す。
        stop_event: shutdown_mcp_tools() からの停止指示。
        result_holder: 呼び出し元と結果を受け渡す辞書
            （成功時 "session"/"tools"、失敗時 "error"）。
    """
    exit_stack = AsyncExitStack()
    try:
        try:

            async def _connect() -> ClientSession:
                params = StdioServerParameters(
                    command=spec.command,
                    args=spec.args,
                    env={**get_default_environment(), **spec.env},
                    cwd=spec.cwd,
                )
                read, write = await exit_stack.enter_async_context(stdio_client(params))
                session = await exit_stack.enter_async_context(ClientSession(read, write))
                await session.initialize()
                return session

            # asyncio.wait_for は Python 3.11 では別のタスクで動かすため、閉じるときに「開いたタスクと違う」と
            # 例外になり、サーバーを終わらせる処理が途中で止まる
            async with asyncio.timeout(connect_timeout):
                session = await _connect()
            async with asyncio.timeout(connect_timeout):
                listed = await _list_all_tools(session)
            result_holder["session"] = session
            result_holder["tools"] = listed
        except BaseException as exc:  # noqa: BLE001 - 起動失敗の全経路を握りつぶし呼び出し元へ伝える
            result_holder["error"] = exc
            return
        finally:
            ready_event.set()

        try:
            await stop_event.wait()
        except asyncio.CancelledError:
            pass
    finally:
        try:
            await exit_stack.aclose()
        except BaseException:  # noqa: BLE001 - 終了処理の失敗でアプリ終了自体は止めない
            logger.debug("Error while shutting down MCP server '%s'", spec.name, exc_info=True)


def _sanitize_tool_name(server_name: str, tool_name: str) -> str:
    """mcp__<server>__<tool> 形式のツール名を組み立てる。

    既存の組み込みツールおよびサーバー間でのツール名衝突を防ぐための
    命名規則（Claude CodeのMCPツール命名慣習を踏襲）。OpenAI互換APIの
    ツール名制約（英数字・アンダースコア・ハイフンのみ、64文字以内）に収める。
    プレフィックス（MCP_TOOL_NAME_PREFIX）は src/tools/tool_node.py の
    _is_mcp_tool_name() が同じ値を参照し、[main_agent_tool_guard].mode=
    "tools_skills_only" の判定に使う。
    """
    raw = f"{MCP_TOOL_NAME_PREFIX}{server_name}__{tool_name}"
    sanitized = re.sub(r"[^A-Za-z0-9_-]", "_", raw)
    return sanitized[:_TOOL_NAME_MAX_CHARS]


def _rename_duplicates(tools: list[BaseTool]) -> None:
    """名前が重なったツールの末尾に番号を付ける（"_2" から）。

    日本語など使えない文字の置き換えと 64 文字での切り詰めで、別のツールが同じ名前になることがある。同じ名前の
    ツールが並ぶと、推論サーバーが要求ごと断るか、片方しか呼べない。
    """
    used: set[str] = set()
    for tool in tools:
        base, n = tool.name, 2
        while tool.name in used:
            suffix = f"_{n}"
            tool.name = base[: _TOOL_NAME_MAX_CHARS - len(suffix)] + suffix
            n += 1
        if tool.name != base:
            logger.warning("Renamed an MCP tool because the name was already taken: %s -> %s", base, tool.name)
        used.add(tool.name)


def _wrap_mcp_tool(
    server_name: str,
    session_holder: dict[str, Any],
    mcp_tool: Any,
    call_timeout: float,
) -> BaseTool:
    """MCPツール定義（tools/list の1件）を LangChain の StructuredTool に変換する。

    Args:
        server_name: 接続元サーバー名（ツール名プレフィックス・エラー文言に使う）。
        session_holder: {"session": ClientSession} を保持する辞書。
            サーバー切断時にも同じ辞書を差し替えられるよう間接参照にしている。
        mcp_tool: mcp.types.Tool（name/description/input_schema を持つ）。
        call_timeout: tools/call 1回あたりのタイムアウト秒数。

    Returns:
        LLMにbindできる StructuredTool。エラーは例外を送出せず、既存の
        組み込みツール群と同じ "エラー: ..." 形式の文字列で返す。
    """
    name = _sanitize_tool_name(server_name, mcp_tool.name)
    # 引数の無いツールは {"type": "object"} だけのことがある。LangChain は properties が無いと例外にする
    schema = {**(mcp_tool.input_schema or {})}
    schema["type"] = "object"
    schema["properties"] = schema.get("properties") or {}

    async def _call(**kwargs: Any) -> str:
        session = session_holder.get("session")
        if session is None:
            return f"Error: not connected to MCP server '{server_name}'."
        try:
            result = await asyncio.wait_for(
                session.call_tool(mcp_tool.name, kwargs), timeout=call_timeout
            )
        except asyncio.TimeoutError:
            _record_call(server_name, mcp_tool.name, ok=False, error=f"timed out after {call_timeout} seconds")
            return (
                f"Error: the MCP tool call timed out after {call_timeout} seconds "
                f"(server={server_name}, tool={mcp_tool.name})."
            )
        except MCPError as e:
            _record_call(
                server_name, mcp_tool.name, ok=False, error=_error_text(e), disconnected=_is_connection_closed(e)
            )
            return f"Error: the MCP tool call failed (server={server_name}, tool={mcp_tool.name}): {e}"
        except Exception as e:  # noqa: BLE001 - 予期しない伝送層エラーもグラフを壊さず返す
            _record_call(
                server_name, mcp_tool.name, ok=False, error=_error_text(e), disconnected=_is_connection_closed(e)
            )
            return (
                f"Error: unexpected error during the MCP tool call "
                f"(server={server_name}, tool={mcp_tool.name}): {e}\n{traceback.format_exc()}"
            )
        texts = [b.text for b in result.content if getattr(b, "type", None) == "text"]
        text = "\n".join(texts) if texts else "(non-text or empty response)"
        if result.is_error:
            # ツール側が返したエラー（接続自体は生きている）。
            _record_call(server_name, mcp_tool.name, ok=False, error=text[:_ERROR_TEXT_MAX_CHARS])
            return f"Error (on the MCP tool side): {text}"
        _record_call(server_name, mcp_tool.name, ok=True)
        return text

    return StructuredTool(
        name=name,
        description=mcp_tool.description or f"(no description: {server_name}/{mcp_tool.name})",
        args_schema=schema,
        coroutine=_call,
    )


async def init_mcp_tools(config: Config) -> None:
    """アプリ起動時（@cl.on_app_startup）に1回呼ぶ。

    .locohane/settings.json の mcpServers 全件へ並行接続し、成功したサーバー
    のツールのみを src.tools.register_mcp_tools()（"scope": "cad_viewer" のサーバーは
    src.tools.register_cad_viewer_mcp_tools()）へ登録する。接続に失敗
    したサーバーは警告ログを出すだけでスキップし、アプリ全体の起動は継続する。

    Args:
        config: アプリ設定（mcp_settings_path / mcp_connect_timeout_seconds /
            mcp_call_timeout_seconds を参照する）。
    """
    global _LIFECYCLES
    _STATUS.clear()
    _STATUS_META.update(
        initialized=True, settings_found=Path(config.mcp_settings_path).is_file(), settings_error=None
    )
    try:
        specs = _parse_settings(config.mcp_settings_path)
    except ValueError as exc:  # JSON の構文エラー。ダッシュボードにも出したうえで従来どおり送出する
        _STATUS_META["settings_error"] = _error_text(exc)
        raise
    if not specs:
        tools_module.register_mcp_tools([])
        tools_module.register_cad_viewer_mcp_tools([])
        return

    all_wrapped: list[BaseTool] = []
    viewer_wrapped: list[BaseTool] = []
    lifecycles: list[_ServerLifecycle] = []
    for spec in specs:
        ready_event: asyncio.Event = asyncio.Event()
        stop_event: asyncio.Event = asyncio.Event()
        result_holder: dict[str, Any] = {}
        task = asyncio.create_task(
            _run_server_lifecycle(
                spec, config.mcp_connect_timeout_seconds, ready_event, stop_event, result_holder
            ),
            name=f"mcp-server-{spec.name}",
        )
        await ready_event.wait()
        if "error" in result_holder:
            logger.warning(
                "Failed to connect to MCP server '%s': %s", spec.name, result_holder["error"]
            )
            error = result_holder["error"]
            _set_status(
                spec.name,
                state="failed",
                error=(
                    f"timed out after {config.mcp_connect_timeout_seconds} seconds"
                    if isinstance(error, (asyncio.TimeoutError, TimeoutError))
                    else _error_text(error)
                ),
            )
            stop_event.set()
            continue
        session_holder = {"session": result_holder["session"]}
        mcp_tools = result_holder["tools"]
        _set_status(
            spec.name,
            state="connected",
            error=None,
            tools=[t.name for t in mcp_tools],
            connected_at=_now_iso(),
        )
        dest = viewer_wrapped if spec.scope == "cad_viewer" else all_wrapped
        for mcp_tool in mcp_tools:
            dest.append(
                _wrap_mcp_tool(spec.name, session_holder, mcp_tool, config.mcp_call_timeout_seconds)
            )
        lifecycles.append(_ServerLifecycle(spec.name, task, stop_event))
        logger.info(
            "Connected to MCP server '%s' and registered %d tools", spec.name, len(mcp_tools)
        )

    _LIFECYCLES = lifecycles
    _rename_duplicates(all_wrapped)
    _rename_duplicates(viewer_wrapped)
    tools_module.register_mcp_tools(all_wrapped)
    tools_module.register_cad_viewer_mcp_tools(viewer_wrapped)


async def shutdown_mcp_tools() -> None:
    """アプリ終了時（@cl.on_app_shutdown）に1回呼ぶ。

    全サーバーのバックグラウンドタスクへ停止を通知し、各タスクが
    （開いたタスク自身で）stdioサブプロセスを正常終了させるのを待つ。
    """
    for lc in _LIFECYCLES:
        lc.stop_event.set()
    if _LIFECYCLES:
        await asyncio.gather(*(lc.task for lc in _LIFECYCLES), return_exceptions=True)
    _STATUS.clear()
    _STATUS_META.update(initialized=False, settings_found=False, settings_error=None)
