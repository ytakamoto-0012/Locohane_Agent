"""スキル研究室の HTTP API（admin/server.py が build_router() で組み込む）。

テーマの操作はすべて対象インスタンスの下（/api/instances/{name}/skill-lab/...）にぶら下げる。
テーマ ID は対象インスタンスのテーマ置き場の中でだけ解決し、theme.json の instance とも照合するため、
他のインスタンスのテーマには触れられない。
"""

from __future__ import annotations

import base64
import difflib
import json
import logging
from pathlib import Path
from typing import Any, Callable

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import BaseModel
import yaml

from evals.config_patch import ConfigPatchError
from .. import audit
from .. import instances as inst
from . import promotion, sources, themes
from admin.i18n import current_lang, t as _t

logger = logging.getLogger(__name__)

# アップロードできる入力ファイル1つの上限（バイト）。
_MAX_UPLOAD_BYTES = 50 * 1024 * 1024
# 差分を表示するテキストファイルの上限（文字）。
_MAX_DIFF_CHARS = 200_000


class CreateThemeBody(BaseModel):
    title: str
    lab: str | None = None


class UpdateThemeBody(BaseModel):
    title: str | None = None
    lab: str | None = None
    # トライアウトの回数（このテーマだけ）。null を送ると設定を外して既定（[skill_lab] tryout_repeats）に戻す。
    # 送らなければ変えない（model_fields_set で見分ける）。
    tryout_repeats: int | None = None
    # ループの上級者向け設定（このテーマだけ。themes.LOOP_SETTINGS のキー）。送ると丸ごと置き換える（無いキー・null は既定）。
    loop_settings: dict[str, Any] | None = None


class AddAssetBody(BaseModel):
    # draft: 利用者のドラフトを取り込む / official: 正式資産を複製 / new: 内容を指定して新規 / ai: AI に下書きさせる
    mode: str
    asset_type: str
    name: str
    origin: str | None = None  # mode=draft のときドラフトのフォルダ
    content: str | None = None  # mode=new
    request: str | None = None  # mode=ai


class WriteFileBody(BaseModel):
    path: str
    content: str


class UploadBody(BaseModel):
    folder: str
    filename: str
    content_base64: str


class CaseBody(BaseModel):
    # evals/case_schema.py の項目（turns・expect・judge・work_dir・scripted_text_answers・auto_approve・timeout_seconds・notes 等）
    data: dict[str, Any]


class TaskBody(BaseModel):
    type: str
    params: dict[str, Any] = {}


class StartBody(BaseModel):
    mode: str = "loop"  # loop（スキル調整ループ）/ tryout（トライアウトだけ）


class PromoteBody(BaseModel):
    distribute_to: list[str] = []
    discard_source_changes: bool = False
    note: str = ""


class ReturnBody(BaseModel):
    reason: str
    apply_fixes: bool = False
    reject: bool = False


class DeleteDraftBody(BaseModel):
    owner: str
    name: str


def build_router(
    *,
    require_login: Callable,
    require_csrf: Callable,
    instances_root: Path,
    supervisor,
    audit_log_path: Path,
    client_ip: Callable[[Request], str],
    backup_keep: int,
) -> APIRouter:
    router = APIRouter()

    def _audit(request: Request, user: str, instance: str, action: str, **extra) -> None:
        audit.append(audit_log_path, {"instance": instance, "actor": user, "remote_addr": client_ip(request), "action": action, **extra})

    def _app_instance(name: str):
        try:
            inst.validate_name(name)
            meta = inst.read_instance(instances_root, name)
        except inst.InstanceError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        if meta.is_skill_lab:
            raise HTTPException(status_code=400, detail=_t("スキル研究室のインスタンスには研究テーマを置けません。"))
        return meta

    def _cfg(name: str):
        try:
            return promotion.instance_config(instances_root, name)
        except Exception as exc:  # noqa: BLE001
            raise HTTPException(status_code=400, detail=_t("インスタンス {0} の設定を読めません: {1}", name, exc)) from exc

    def _root(name: str) -> Path:
        return themes.themes_root(_cfg(name).common_data_dir)

    def _theme(name: str, theme_id: str) -> Path:
        _app_instance(name)
        try:
            directory = themes.theme_dir(_root(name), theme_id)
        except themes.ThemeError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        data = themes.read_or_none(directory)
        if data is None:
            raise HTTPException(status_code=409, detail=_t("テーマ {0} の theme.json を読めません（手で直すか、テーマのフォルダを退避してください）。", theme_id))
        if data.get("instance") != name:
            raise HTTPException(status_code=404, detail=_t("このインスタンスのテーマではありません。"))
        return directory

    def _labs() -> list[dict]:
        result = []
        for meta in inst.readable_instances(instances_root):
            n = meta.name
            if meta.is_skill_lab:
                result.append({"name": n, "display_name": meta.display_name, "state": supervisor.status(n).state.value})
        return result

    def _lab_workload(labs: list[dict]) -> None:
        """各 スキル調整ワーカーの、処理中のテーマ・待ち件数・LLM 接続先を labs に足す（カード表示用）。"""
        sole = labs[0]["name"] if len(labs) == 1 else None
        by_name = {x["name"]: {**x, "running": [], "queued": 0, "tasks": 0} for x in labs}
        for meta in inst.readable_instances(instances_root):
            n = meta.name
            if meta.is_skill_lab:
                continue
            try:
                root = themes.themes_root(promotion.instance_config(instances_root, n).common_data_dir)
            except Exception:  # noqa: BLE001 - 設定エラーのインスタンスは数えない
                continue
            for d in themes.list_theme_dirs(root):
                data = themes.read_or_none(d)
                if data is None:
                    continue
                row = by_name.get(data.get("lab") or sole)
                if row is None:
                    continue
                if data.get("status") == themes.STATUS_RUNNING:
                    row["running"].append({"instance": n, "id": data["id"], "title": data["title"]})
                elif data.get("status") == themes.STATUS_QUEUED:
                    row["queued"] += 1
                row["tasks"] += sum(1 for t in data.get("tasks") or [] if t.get("status") in ("queued", "running"))
        for lab in labs:
            row = by_name[lab["name"]]
            try:
                cfg = promotion.instance_config(instances_root, lab["name"])
                row["endpoint"] = cfg.main_endpoints[0].base_url if cfg.main_endpoints else None
            except Exception as exc:  # noqa: BLE001
                row["endpoint_error"] = str(exc)
            lab.update(row)

    def _loop_setting_specs(name: str, data: dict) -> list[dict]:
        """上級者向け設定の項目（キー・種類・最小値・既定値の出どころ・空欄のときの値）。"""
        lab = data.get("lab")
        if not lab:
            labs = _labs()
            lab = labs[0]["name"] if len(labs) == 1 else None
        lab_cfg = None
        if lab:
            try:
                lab_cfg = promotion.instance_config(instances_root, lab)
            except Exception:  # noqa: BLE001 - ワーカーの設定を読めなければ既定値は対象インスタンスの値で見せる
                lab_cfg = None
        defaults = themes.loop_setting_defaults(_cfg(name), lab_cfg)
        return [
            {"key": key, "kind": kind, "min": minimum, "source": source, "default": defaults.get(key)}
            for key, (kind, minimum, source) in themes.LOOP_SETTINGS.items()
        ]

    def _check_lab(lab: str | None) -> None:
        if lab and lab not in {x["name"] for x in _labs()}:
            raise HTTPException(status_code=400, detail=_t("スキル研究室 {0} が見つかりません。", lab))

    def _guard_editable(directory: Path) -> dict:
        data = themes.read(directory)
        if data.get("status") in themes.CLOSED_STATUSES:
            raise HTTPException(status_code=409, detail=_t("このテーマは終了しています（{0}）。", data.get('status')))
        if data.get("status") in themes.ACTIVE_STATUSES:
            raise HTTPException(status_code=409, detail=_t("ループ・トライアウトの実行中は編集できません。先に停止してください。"))
        return data

    def _reference_problems(name: str, directory: Path) -> dict[str, list[str]]:
        """ケースが確かめる名前のうち、対象インスタンスに無いもの（themes.case_reference_problems）。

        ツール名の一覧は別プロセスで求めるため、まだ求め終わっていなければツール名は確かめない（画面を待たせない）。
        """
        try:
            cfg = _cfg(name)
            assets = themes.list_assets(directory)
            skills = {s["name"] for s in sources.list_official_skills(cfg)} | set(assets["skills"])
            agents = {a["name"] for a in sources.list_official_agents(cfg)} | set(assets["agents"])
            try:
                tools = sources.main_agent_tool_names(timeout=0)
            except RuntimeError:
                tools = None
            return themes.case_reference_problems(directory, skills=skills, agents=agents, tools=set(tools) if tools else None)
        except Exception as exc:  # noqa: BLE001 - 点検できなくても画面・開始は止めない
            logger.warning("Could not check the names referenced by the cases of %s: %s", directory.name, exc)
            return {}

    def _start_missing(name: str, directory: Path) -> list[str]:
        missing = themes.start_missing(directory)
        problems = _reference_problems(name, directory)
        if problems:
            missing.append(_t("③ ケースの直し（存在しない名前を確かめている: {0}）", ", ".join(sorted(problems))))
        return missing

    def _summary(directory: Path) -> dict:
        data = themes.read_or_none(directory)
        if data is None:
            # 壊れた theme.json は一覧に理由付きで出す（開くと 500 にならず、ほかのテーマは見られる）
            return {
                "id": directory.name,
                "title": f"({directory.name}: cannot read theme.json)",
                "status": themes.STATUS_ERROR,
                "lab": None,
                "updated_at": None,
                "created_by": None,
                "assets": {"skills": [], "agents": []},
                "cases": 0,
                "iterations": 0,
                "last": None,
                "message": None,
            }
        iterations = data.get("iterations") or []
        last = iterations[-1] if iterations else None
        return {
            "id": data["id"],
            "title": data["title"],
            "status": data["status"],
            "lab": data.get("lab"),
            "updated_at": data.get("updated_at"),
            "created_by": data.get("created_by"),
            "assets": themes.list_assets(directory),
            "cases": len(list((directory / themes.CASES_DIRNAME).glob("*.yaml"))),
            "iterations": len(iterations),
            "last": {"n": last["n"], "phase": last["phase"], "verdict": last["verdict"], "cases": last["cases"]} if last else None,
            "message": (data.get("loop") or {}).get("message"),
        }

    # --- 一覧 ---------------------------------------------------------------

    @router.get("/api/skill-lab/overview")
    def overview(user: str = Depends(require_login)):
        rows = []
        for meta in inst.readable_instances(instances_root):
            n = meta.name
            if meta.is_skill_lab:
                continue
            row = {"name": n, "display_name": meta.display_name, "state": supervisor.status(n).state.value}
            try:
                cfg = promotion.instance_config(instances_root, n)
                dirs = themes.list_theme_dirs(themes.themes_root(cfg.common_data_dir))
                statuses = [(themes.read_or_none(d) or {}).get("status") for d in dirs]
                row["counts"] = {
                    "drafts": len(sources.list_drafts(cfg)),
                    "open": sum(1 for s in statuses if s not in themes.CLOSED_STATUSES),
                    "active": sum(1 for s in statuses if s in themes.ACTIVE_STATUSES),
                    "review": statuses.count(themes.STATUS_REVIEW),
                }
            except Exception as exc:  # noqa: BLE001 - 1インスタンスの設定エラーで一覧全体を止めない
                row["error"] = str(exc)
            rows.append(row)
        labs = _labs()
        _lab_workload(labs)
        return {"instances": rows, "labs": labs}

    @router.get("/api/instances/{name}/skill-lab/sources")
    def get_sources(name: str, user: str = Depends(require_login)):
        _app_instance(name)
        cfg = _cfg(name)
        imported = sources.imported_drafts(themes.themes_root(cfg.common_data_dir))
        drafts = sources.list_drafts(cfg)
        for d in drafts:
            d["imported_theme"] = imported.get(str(Path(d["path"]).resolve()))
        try:
            tools = list(sources.subagent_tool_names())
        except RuntimeError as exc:
            tools, tools_error = [], str(exc)
        else:
            tools_error = None
        return {
            "drafts": drafts,
            "skills": sources.list_official_skills(cfg),
            "agents": sources.list_official_agents(cfg),
            "tools": tools,
            "tools_error": tools_error,
            "instance_locohane_dir": str(cfg.instance_locohane_dir),
        }

    @router.post("/api/instances/{name}/skill-lab/drafts/delete")
    def delete_draft(name: str, body: DeleteDraftBody, request: Request, user: str = Depends(require_login), _c=Depends(require_csrf)):
        """利用者のドラフト（[skill_creator] draft_dir/<owner>/<name>/）を削除する。

        消さずに [skill_creator] archive_dir/<owner>/<name>_<日時>/ へ作業フォルダ（_workspace）ごと移し、
        来歴（_draft_meta.json）に status = "deleted" を残す（昇格と同じ置き場。手で戻せる）。
        研究テーマに取り込み中のドラフトは、テーマ側の差し戻しが行き先を失うため断る（先にテーマを削除する）。
        """
        _app_instance(name)
        cfg = _cfg(name)
        for part in (body.owner, body.name):
            if not part or part in (".", "..") or part.startswith("_") or any(c in part for c in '\\/:*?"<>|'):
                raise HTTPException(status_code=400, detail=_t("ドラフトの指定が不正です: {0}", f"{body.owner}/{body.name}"))
        draft_root = cfg.skill_draft_dir.resolve()
        draft = (draft_root / body.owner / body.name).resolve()
        if draft.parent.parent != draft_root or not (draft / "SKILL.md").is_file():
            raise HTTPException(status_code=404, detail=_t("ドラフトが見つかりません: {0}", f"{body.owner}/{body.name}"))
        theme_id = sources.imported_drafts(themes.themes_root(cfg.common_data_dir)).get(str(draft))
        if theme_id:
            raise HTTPException(
                status_code=409,
                detail=_t("このドラフトは研究テーマ {0} に取り込まれているため削除できません。先にそのテーマを削除してください。", theme_id),
            )
        try:
            dest = promotion.archive_draft(draft, cfg.skill_archive_dir, status="deleted", extra={"deleted_by": user})
        except OSError as exc:
            raise HTTPException(status_code=409, detail=_t("ドラフトを移せませんでした（ファイルを開いていないか確かめてください）: {0}", exc)) from exc
        _audit(request, user, name, "skill_lab_draft_delete", owner=body.owner, draft=body.name, archived_to=str(dest))
        return {"archived_to": str(dest)}

    @router.get("/api/instances/{name}/skill-lab/themes")
    def list_themes(name: str, user: str = Depends(require_login)):
        _app_instance(name)
        return {"themes": [_summary(d) for d in reversed(themes.list_theme_dirs(_root(name)))], "labs": _labs()}

    @router.post("/api/instances/{name}/skill-lab/themes")
    def create_theme(name: str, body: CreateThemeBody, request: Request, user: str = Depends(require_login), _c=Depends(require_csrf)):
        _app_instance(name)
        _check_lab(body.lab)
        try:
            directory = themes.create_theme(_root(name), instance=name, title=body.title, lab=body.lab, actor=user)
        except themes.ThemeError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        _audit(request, user, name, "skill_lab_theme_create", theme=directory.name, title=body.title)
        return _summary(directory)

    @router.get("/api/instances/{name}/skill-lab/themes/{theme_id}")
    def get_theme(name: str, theme_id: str, user: str = Depends(require_login)):
        directory = _theme(name, theme_id)
        data = themes.read(directory)
        return {
            **data,
            "summary": _summary(directory),
            "files": themes.list_files(directory),
            "cases_list": themes.list_cases(directory),
            "fixtures": themes.list_fixtures(directory),
            "tryout_problems": themes.tryout_matches(directory, data.get("tryout")) if data.get("tryout") else None,
            "labs": _labs(),
            # トライアウトの回数の既定（対象インスタンスの [skill_lab] tryout_repeats）と、このテーマで使う回数
            "tryout_repeats_default": _cfg(name).skill_lab_tryout_repeats,
            "tryout_repeats_effective": themes.tryout_repeats(data, _cfg(name)),
            # 上級者向け設定の項目と、空欄のときに使う値（ループの上限は対象インスタンス、ほかは担当ワーカーの設定）
            "loop_setting_specs": _loop_setting_specs(name, data),
            "start_missing": _start_missing(name, directory),
            "case_reference_problems": _reference_problems(name, directory),
        }

    @router.put("/api/instances/{name}/skill-lab/themes/{theme_id}")
    def update_theme(name: str, theme_id: str, body: UpdateThemeBody, request: Request, user: str = Depends(require_login), _c=Depends(require_csrf)):
        directory = _theme(name, theme_id)
        _check_lab(body.lab)
        if themes.read(directory).get("status") in themes.CLOSED_STATUSES:
            raise HTTPException(status_code=409, detail=_t("このテーマは終了しています。"))
        if body.lab is not None and themes.read(directory).get("status") in themes.ACTIVE_STATUSES:
            # 実行中に担当を替えると、元のワーカーが続けている間に新しいワーカーも同じテーマを拾ってしまう。
            raise HTTPException(status_code=409, detail=_t("ループ・トライアウトの実行中・開始待ちの間は担当のワーカーを変えられません。先に停止してください。"))
        set_repeats = "tryout_repeats" in body.model_fields_set
        if set_repeats:
            if body.tryout_repeats is not None and not 1 <= body.tryout_repeats <= 1000:
                raise HTTPException(status_code=400, detail=_t("トライアウトの回数は 1〜1000 の整数にしてください（空欄なら既定の回数）。"))
            if themes.read(directory).get("status") in themes.ACTIVE_STATUSES and body.tryout_repeats != themes.read(directory).get("tryout_repeats"):
                # 実行中に変えると、ループの途中で合格の基準が変わる。
                raise HTTPException(status_code=409, detail=_t("ループ・トライアウトの実行中・開始待ちの間はトライアウトの回数を変えられません。先に停止してください。"))
        new_loop_settings = None
        if body.loop_settings is not None:
            new_loop_settings, errors = themes.validate_loop_settings(body.loop_settings)
            if errors:
                raise HTTPException(status_code=400, detail=_t("上級者向け設定の値が正しくありません: {0}", " / ".join(errors)))
            current = themes.read(directory)
            if current.get("status") in themes.ACTIVE_STATUSES and new_loop_settings != themes.loop_settings(current):
                # ワーカーはループの開始時に読むため、途中で変えても効かない（効いたように見えて紛らわしい）。
                raise HTTPException(status_code=409, detail=_t("ループ・トライアウトの実行中・開始待ちの間は上級者向け設定を変えられません。先に停止してください。"))

        def _apply(d: dict) -> None:
            if body.title is not None and body.title.strip():
                d["title"] = body.title.strip()
            if body.lab is not None:
                d["lab"] = body.lab or None
            if set_repeats:
                if body.tryout_repeats is None:
                    d.pop("tryout_repeats", None)
                else:
                    d["tryout_repeats"] = body.tryout_repeats
            if new_loop_settings is not None:
                if new_loop_settings:
                    d["loop_settings"] = new_loop_settings
                else:
                    d.pop("loop_settings", None)
            settings = ",".join(f"{k}={v}" for k, v in (d.get("loop_settings") or {}).items()) or "default"
            themes.add_history(
                d, user, "update", f"title={d['title']} lab={d.get('lab')} tryout_repeats={d.get('tryout_repeats') or 'default'} loop_settings={settings}"
            )

        themes.update(directory, _apply)
        _audit(request, user, name, "skill_lab_theme_update", theme=theme_id)
        return _summary(directory)

    @router.delete("/api/instances/{name}/skill-lab/themes/{theme_id}")
    def delete_theme(name: str, theme_id: str, request: Request, user: str = Depends(require_login), _c=Depends(require_csrf)):
        """テーマをフォルダごと削除する（元に戻せない）。実行中・開始待ち・AI への依頼の処理中は拒否する。

        theme.json が壊れて開けないテーマも消せる（_theme() は通さず、このインスタンスの置き場の中だけで解決する）。
        終わっていないテーマなら、取り込み元のドラフトから研究室の印を外してから消す（「外す」と同じ）。
        昇格済みのテーマを消しても、昇格したスキルと instances/<名前>/evals/<テーマID>/ のケースは残る。
        """
        _app_instance(name)
        try:
            directory = themes.theme_dir(_root(name), theme_id)
        except themes.ThemeError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        data = themes.read_or_none(directory)
        if data is not None:
            if data.get("instance") != name:
                raise HTTPException(status_code=404, detail=_t("このインスタンスのテーマではありません。"))
            if data.get("status") in themes.ACTIVE_STATUSES:
                raise HTTPException(status_code=409, detail=_t("ループ・トライアウトの実行中・開始待ちのテーマは削除できません。先に停止してください。"))
            if any(t.get("status") in ("queued", "running") for t in data.get("tasks") or []):
                raise HTTPException(status_code=409, detail=_t("AI への依頼を処理中のテーマは削除できません。終わってから削除してください。"))
        # 先にフォルダを別名へ変えて（＝使用中でなく消せると確かめて）から、取り込み元のドラフトの印を外す。
        # 逆の順だと、使用中で消せなかったときにテーマは残るのに印だけが外れていた。
        # 印を外せなかったときは、理由を問わず（theme.json の中身の崩れ等も含め）フォルダを元の名前に戻す。
        with themes.DELETE_LOCK:
            try:
                staging = themes.stage_theme_for_delete(directory)
            except themes.ThemeError as exc:
                raise HTTPException(status_code=409, detail=str(exc)) from exc
            if data is not None and data.get("status") not in themes.CLOSED_STATUSES:
                try:
                    promotion.unmark_imported(staging)
                except Exception as exc:  # noqa: BLE001 - どの失敗でもテーマを残す
                    try:
                        themes.restore_staged_theme(staging, directory)
                    except OSError:
                        logger.exception("Could not restore the theme folder after a failed delete: %s", staging)
                    raise HTTPException(
                        status_code=409, detail=_t("取り込み元のドラフトから研究室の印を外せませんでした: {0}", exc)
                    ) from exc
            themes.remove_staged_theme(staging)
        _audit(request, user, name, "skill_lab_theme_delete", theme=theme_id, title=(data or {}).get("title"))
        return {"success": True}

    # --- 資産 ---------------------------------------------------------------

    @router.post("/api/instances/{name}/skill-lab/themes/{theme_id}/assets")
    def add_asset(name: str, theme_id: str, body: AddAssetBody, request: Request, user: str = Depends(require_login), _c=Depends(require_csrf)):
        directory = _theme(name, theme_id)
        _guard_editable(directory)
        cfg = _cfg(name)
        try:
            if body.mode == "draft":
                if body.asset_type != "skills" or not body.origin:
                    raise themes.ThemeError(_t("ドラフトの取り込みにはドラフトのフォルダを指定してください。"))
                origin = Path(body.origin).resolve()
                draft_root = cfg.skill_draft_dir.resolve()
                if not origin.is_relative_to(draft_root) or len(origin.relative_to(draft_root).parts) != 2:
                    raise themes.ThemeError(_t("このインスタンスのドラフトではありません。"))
                owner = origin.parent.name
                other = sources.imported_drafts(_root(name)).get(str(origin))
                if other and other != theme_id:
                    # 2つのテーマで同じドラフトを仕上げると、昇格・差し戻しが食い違う。
                    raise themes.ThemeError(_t("このドラフトは別のテーマ（{0}）に取り込み済みです。そのテーマで続けるか、取りやめてから取り込んでください。", other))
                themes.add_asset_copy(
                    directory, "skills", origin.name, origin, source={"kind": "draft", "origin": str(origin), "owner": owner}, actor=user
                )
                promotion.mark_imported(origin, theme_id)
                # ドラフトのケースも取り込む（テーマのケースとして直せる）。
                for case in sorted((origin / "evals").glob("*.yaml")) if (origin / "evals").is_dir() else []:
                    dest = directory / themes.CASES_DIRNAME / f"{origin.name}_{case.name}"
                    if not dest.exists():
                        try:
                            text = case.read_text(encoding="utf-8")
                            data = yaml.safe_load(text)
                            if isinstance(data, dict):
                                data["id"] = dest.stem
                                text = yaml.safe_dump(data, allow_unicode=True, sort_keys=False)
                        except Exception:  # noqa: BLE001 - 読めないケースは写さない
                            continue
                        if themes.validate_case_yaml(text, dest.stem) is None:
                            dest.write_text(text, encoding="utf-8")
            elif body.mode == "official":
                origin = promotion.official_sources(cfg, body.asset_type, body.name)
                if origin is None:
                    raise themes.ThemeError(_t("正式の {0} が見つかりません。", body.name))
                source = {"kind": "official", "origin": str(origin), "origin_label": sources.origin_label(cfg, origin)}
                themes.add_asset_copy(directory, body.asset_type, body.name, origin, source=source, actor=user)
            elif body.mode == "new":
                themes.add_asset_new(directory, body.asset_type, body.name, body.content or "", actor=user)
            elif body.mode == "ai":
                if themes.asset_path(directory, body.asset_type, body.name).exists():
                    raise themes.ThemeError(_t("同じ名前の研究対象が既にあります: {0}", body.name))
                if not (body.request or "").strip():
                    raise themes.ThemeError(_t("何をさせたいかを書いてください。"))
                task_id = themes.add_task(
                    directory,
                    "draft_asset",
                    {"asset_type": body.asset_type, "name": body.name, "request": body.request},
                    actor=user,
                    lang=current_lang(),
                )
                _audit(request, user, name, "skill_lab_task", theme=theme_id, task="draft_asset", asset=body.name)
                return {"task_id": task_id}
            else:
                raise themes.ThemeError(_t("不明な追加方法です: {0}", body.mode))
        except themes.ThemeError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        _audit(request, user, name, "skill_lab_asset_add", theme=theme_id, mode=body.mode, asset=f"{body.asset_type}/{body.name}")
        return {"success": True}

    @router.delete("/api/instances/{name}/skill-lab/themes/{theme_id}/assets/{asset_type}/{asset_name}")
    def remove_asset(
        name: str, theme_id: str, asset_type: str, asset_name: str, request: Request, user: str = Depends(require_login), _c=Depends(require_csrf)
    ):
        directory = _theme(name, theme_id)
        _guard_editable(directory)
        if asset_type == "skills":
            promotion.unmark_imported(directory, only=asset_name)
        try:
            themes.remove_asset(directory, asset_type, asset_name, actor=user)
        except themes.ThemeError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        _audit(request, user, name, "skill_lab_asset_remove", theme=theme_id, asset=f"{asset_type}/{asset_name}")
        return {"success": True}

    # --- ファイル -------------------------------------------------------------

    @router.get("/api/instances/{name}/skill-lab/themes/{theme_id}/files")
    def read_file(name: str, theme_id: str, path: str = Query(...), user: str = Depends(require_login)):
        directory = _theme(name, theme_id)
        try:
            return {"path": path, "content": themes.read_text(directory, path)}
        except themes.ThemeError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @router.put("/api/instances/{name}/skill-lab/themes/{theme_id}/files")
    def write_file(name: str, theme_id: str, body: WriteFileBody, request: Request, user: str = Depends(require_login), _c=Depends(require_csrf)):
        directory = _theme(name, theme_id)
        _guard_editable(directory)
        try:
            themes.write_text(directory, body.path, body.content, actor=user)
        except (themes.ThemeError, ConfigPatchError) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        _audit(request, user, name, "skill_lab_file_write", theme=theme_id, path=body.path)
        return {"success": True}

    @router.delete("/api/instances/{name}/skill-lab/themes/{theme_id}/files")
    def delete_file(name: str, theme_id: str, request: Request, path: str = Query(...), user: str = Depends(require_login), _c=Depends(require_csrf)):
        directory = _theme(name, theme_id)
        _guard_editable(directory)
        try:
            themes.delete_path(directory, path, actor=user)
        except themes.ThemeError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        _audit(request, user, name, "skill_lab_file_delete", theme=theme_id, path=path)
        return {"success": True}

    @router.get("/api/instances/{name}/skill-lab/themes/{theme_id}/cases/{case_id}")
    def read_case(name: str, theme_id: str, case_id: str, user: str = Depends(require_login)):
        """ケース1件をフォーム用の構造（yaml を読んだ dict）で返す。"""
        directory = _theme(name, theme_id)
        try:
            text = themes.read_text(directory, f"{themes.CASES_DIRNAME}/{case_id}.yaml")
            data = yaml.safe_load(text)
        except (themes.ThemeError, yaml.YAMLError) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return {"id": case_id, "data": data if isinstance(data, dict) else {}}

    @router.put("/api/instances/{name}/skill-lab/themes/{theme_id}/cases/{case_id}")
    def write_case(
        name: str,
        theme_id: str,
        case_id: str,
        body: CaseBody,
        request: Request,
        create: bool = Query(default=False),
        user: str = Depends(require_login),
        _c=Depends(require_csrf),
    ):
        """フォームで作ったケースを yaml にして保存する（id・target はここで決める）。

        create=true（新しく作るとき）は、同じ名前のケースがあれば上書きせずに断る。
        """
        directory = _theme(name, theme_id)
        _guard_editable(directory)
        if create and (directory / themes.CASES_DIRNAME / f"{case_id}.yaml").exists():
            raise HTTPException(status_code=409, detail=_t("同じ名前のケース（{0}）が既にあります。別の名前にしてください。", case_id))
        data = {"id": case_id, "target": "skill_lab", **{k: v for k, v in body.data.items() if k not in ("id", "target")}}
        data = {k: v for k, v in data.items() if v not in (None, "", [], {})}
        content = yaml.safe_dump(data, allow_unicode=True, sort_keys=False)
        try:
            themes.write_text(directory, f"{themes.CASES_DIRNAME}/{case_id}.yaml", content, actor=user)
        except themes.ThemeError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        _audit(request, user, name, "skill_lab_case_write", theme=theme_id, case=case_id)
        return {"success": True}

    @router.post("/api/instances/{name}/skill-lab/themes/{theme_id}/fixtures")
    def upload_fixture(name: str, theme_id: str, body: UploadBody, request: Request, user: str = Depends(require_login), _c=Depends(require_csrf)):
        directory = _theme(name, theme_id)
        _guard_editable(directory)
        try:
            content = base64.b64decode(body.content_base64, validate=True)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=_t("ファイルの内容を読めません。")) from exc
        if len(content) > _MAX_UPLOAD_BYTES:
            raise HTTPException(status_code=400, detail=_t("ファイルが大きすぎます（上限 {0}MB）。", _MAX_UPLOAD_BYTES // 1024 // 1024))
        filename = Path(body.filename.replace("\\", "/")).name.strip()
        if not filename or not body.folder.strip():
            raise HTTPException(status_code=400, detail=_t("フォルダ名とファイル名を指定してください。"))
        rel = f"{themes.CASES_DIRNAME}/{themes.FIXTURES_DIRNAME}/{body.folder.strip()}/{filename}"
        try:
            themes.write_bytes(directory, rel, content, actor=user)
        except themes.ThemeError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        _audit(request, user, name, "skill_lab_fixture_upload", theme=theme_id, path=rel, size=len(content))
        return {"path": rel, "work_dir": f"{themes.FIXTURES_DIRNAME}/{body.folder.strip()}"}

    # --- タスク・ループ ---------------------------------------------------------

    @router.post("/api/instances/{name}/skill-lab/themes/{theme_id}/tasks")
    def add_task(name: str, theme_id: str, body: TaskBody, request: Request, user: str = Depends(require_login), _c=Depends(require_csrf)):
        directory = _theme(name, theme_id)
        data = themes.read(directory)
        if data.get("status") in themes.CLOSED_STATUSES:
            raise HTTPException(status_code=409, detail=_t("このテーマは終了しています。"))
        if body.type != "trial" and data.get("status") in themes.ACTIVE_STATUSES:
            raise HTTPException(status_code=409, detail=_t("ループ・トライアウトの実行中は下書きを頼めません。"))
        if body.type == "trial" and body.params.get("case_id") not in {c["id"] for c in themes.list_cases(directory)}:
            raise HTTPException(status_code=400, detail=_t("試すケースを選んでください。"))
        if body.type == "draft_asset":
            try:
                target = themes.asset_path(directory, str(body.params.get("asset_type") or ""), str(body.params.get("name") or ""))
            except themes.ThemeError as exc:
                raise HTTPException(status_code=400, detail=str(exc)) from exc
            if target.exists():
                raise HTTPException(status_code=400, detail=_t("同じ名前の研究対象が既にあります: {0}", body.params.get('name')))
            if not str(body.params.get("request") or "").strip():
                raise HTTPException(status_code=400, detail=_t("何をさせたいかを書いてください。"))
        try:
            task_id = themes.add_task(directory, body.type, body.params, actor=user, lang=current_lang())
        except themes.ThemeError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        _audit(request, user, name, "skill_lab_task", theme=theme_id, task=body.type)
        return {"task_id": task_id, "lab_running": _lab_running(data)}

    def _lab_running(data: dict) -> bool:
        labs = _labs()
        lab = data.get("lab") or (labs[0]["name"] if len(labs) == 1 else None)
        return any(x["name"] == lab and x["state"] in ("running", "external") for x in labs)

    @router.post("/api/instances/{name}/skill-lab/themes/{theme_id}/start")
    def start(name: str, theme_id: str, body: StartBody, request: Request, user: str = Depends(require_login), _c=Depends(require_csrf)):
        directory = _theme(name, theme_id)
        data = _guard_editable(directory)
        if body.mode not in ("loop", "tryout"):
            raise HTTPException(status_code=400, detail=_t("mode は loop か tryout にしてください。"))
        missing = _start_missing(name, directory)
        if missing:
            raise HTTPException(status_code=400, detail=_t("開始するには次を入れてください: {0}", (", " if current_lang() == "en" else "、").join(missing)))
        labs = _labs()
        lab = data.get("lab")
        if lab and lab not in {x["name"] for x in labs}:
            raise HTTPException(status_code=400, detail=_t("担当のスキル調整ワーカー {0} が見つかりません。「テーマの設定」で選び直してください。", lab))
        if not lab and len(labs) != 1:
            raise HTTPException(
                status_code=400,
                detail=_t("担当のスキル調整ワーカーを選んでください（「テーマの設定」）。") if labs else _t("スキル調整ワーカーがありません。先にインスタンス一覧で作成してください。"),
            )
        pending = [t for t in data.get("tasks") or [] if t.get("type") != "trial" and t.get("status") in ("queued", "running")]
        if pending:
            # 下書きがループの途中で仕様・ケースを書き換えると、評価と修正の前提が崩れる。
            raise HTTPException(status_code=409, detail=_t("AI への依頼（下書き）が終わるまで待ってから開始してください。"))
        # 担当が決まっていなければ今の唯一のワーカーに決める（後からワーカーが増えても、どれも拾わなくならないように）。
        lab = lab or labs[0]["name"]
        changed = {"ok": False}

        def _apply(d: dict) -> None:
            if d.get("status") in themes.ACTIVE_STATUSES | themes.CLOSED_STATUSES:
                return  # 確かめてから書き込むまでの間に、別の操作で始まった・終わった
            changed["ok"] = True
            d["status"] = themes.STATUS_QUEUED
            d["lab"] = lab
            # by: 「利用量・料金」でこのループの AI 利用を誰の分として数えるか（worker.py の _usage_owner）。
            # lang: インスタンスの [ui].default_language が auto のとき、AI の判定理由・要因分析をこの言語で書かせる。
            d["loop"] = {"mode": body.mode, "queued_at": themes.now_iso(), "stop_requested": False, "by": user, "lang": current_lang()}
            themes.add_history(d, user, "start", body.mode)

        themes.update(directory, _apply)
        if not changed["ok"]:
            raise HTTPException(status_code=409, detail=_t("テーマの状態が変わったため開始できませんでした。画面を更新してください。"))
        _audit(request, user, name, "skill_lab_start", theme=theme_id, mode=body.mode)
        return {"success": True, "lab_running": _lab_running({**data, "lab": lab})}

    @router.post("/api/instances/{name}/skill-lab/themes/{theme_id}/stop")
    def stop(name: str, theme_id: str, request: Request, user: str = Depends(require_login), _c=Depends(require_csrf)):
        directory = _theme(name, theme_id)
        # 担当のワーカーが動いていなければ、実行中の印が残っていても止める者がいないため、その場で停止にする。
        worker_alive = _lab_running(themes.read(directory))

        def _apply(d: dict) -> None:
            if d.get("status") == themes.STATUS_QUEUED or (d.get("status") == themes.STATUS_RUNNING and not worker_alive):
                d["status"] = themes.STATUS_STOPPED
                if d.get("loop"):
                    d["loop"].update({"active": False, "stop_requested": False, "message": "Stopped"})
                    d["loop"].pop("deadline", None)
            elif d.get("status") == themes.STATUS_RUNNING:
                d["loop"] = {**(d.get("loop") or {}), "stop_requested": True}
            else:
                return
            themes.add_history(d, user, "stop")

        themes.update(directory, _apply)
        _audit(request, user, name, "skill_lab_stop", theme=theme_id)
        return {"success": True}

    @router.post("/api/instances/{name}/skill-lab/themes/{theme_id}/blockers/{index}/apply")
    def apply_blocker_instruction(
        name: str, theme_id: str, index: int, request: Request, user: str = Depends(require_login), _c=Depends(require_csrf)
    ):
        """AI 修正が「ケースの指示が原因」と報告したときの、直した指示の案（new_instruction）を人の承認でケースに書き込む。

        ケースの指示は採点の前提なので AI は自分では変えない（試験に通るだけの直し方を防ぐ）。AI が試しの評価で確かめた案を、
        人がボタン1つで適用し、そのままループを再開できるようにする（2026-11-15 ユーザー指摘「自立してスキルを完成させる」）。
        """
        directory = _theme(name, theme_id)
        data = _guard_editable(directory)
        blockers = (data.get("loop") or {}).get("blockers") or []
        if data.get("status") != themes.STATUS_BLOCKED or not 0 <= index < len(blockers):
            raise HTTPException(status_code=409, detail=_t("適用できる提案がありません。画面を更新してください。"))
        blocker = blockers[index]
        instruction = blocker.get("new_instruction")
        case_id = blocker.get("case_id")
        if not instruction or not case_id:
            raise HTTPException(status_code=400, detail=_t("この指摘には、直した指示の案がありません。"))
        rel = f"{themes.CASES_DIRNAME}/{case_id}.yaml"
        try:
            case = yaml.safe_load(themes.read_text(directory, rel)) or {}
            turns = case.get("turns") or []
            case["turns"] = [instruction, *turns[1:]] if isinstance(turns, list) and turns else [instruction]
            themes.write_text(directory, rel, yaml.safe_dump(case, allow_unicode=True, sort_keys=False), actor=user)
        except (themes.ThemeError, yaml.YAMLError) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

        def _apply(d: dict) -> None:
            for b in ((d.get("loop") or {}).get("blockers") or [])[index : index + 1]:
                b["applied"] = True
            themes.add_history(d, user, "apply_case_instruction", f"{case_id}: {instruction}"[:500])

        themes.update(directory, _apply)
        _audit(request, user, name, "skill_lab_apply_case_instruction", theme=theme_id, case=case_id)
        return {"success": True}

    @router.post("/api/instances/{name}/skill-lab/themes/{theme_id}/cancel")
    def cancel(name: str, theme_id: str, request: Request, user: str = Depends(require_login), _c=Depends(require_csrf)):
        directory = _theme(name, theme_id)
        _guard_editable(directory)
        changed = {"ok": False}

        def _apply(d: dict) -> None:
            if d.get("status") in themes.ACTIVE_STATUSES | themes.CLOSED_STATUSES:
                return
            changed["ok"] = True
            d["status"] = themes.STATUS_CANCELLED
            themes.add_history(d, user, "cancel")

        themes.update(directory, _apply)
        if not changed["ok"]:
            raise HTTPException(status_code=409, detail=_t("テーマの状態が変わったため取りやめられませんでした。画面を更新してください。"))
        promotion.unmark_imported(directory)
        _audit(request, user, name, "skill_lab_cancel", theme=theme_id)
        return {"success": True}

    @router.post("/api/instances/{name}/skill-lab/themes/{theme_id}/reopen")
    def reopen(name: str, theme_id: str, request: Request, user: str = Depends(require_login), _c=Depends(require_csrf)):
        """終わったテーマ（取りやめ・差し戻し・昇格済み）を「準備中」に戻し、編集・ループの再実行をできるようにする。

        - 取り込み元のドラフトが残っていれば、研究室の印を付け直す（別の終わっていないテーマが取り込んでいれば断る）。
        - 昇格済みなら、前の昇格の記録を previous_promotions へ移す。もう一度昇格するときは、このテーマが前に置いた
          スキル・サブエージェントを（その後に変わっていなければ）置き換える（promotion.previously_placed）。
        - 差し戻しの記録は previous_returns へ移す。
        """
        directory = _theme(name, theme_id)
        data = themes.read(directory)
        if data.get("status") not in themes.CLOSED_STATUSES:
            raise HTTPException(status_code=409, detail=_t("このテーマは終わっていないため、再開する必要はありません。"))
        drafts = []
        imported = sources.imported_drafts(_root(name))
        for skill, src in (data.get("sources") or {}).get("skills", {}).items():
            if src.get("kind") != "draft" or not src.get("origin"):
                continue
            origin = Path(src["origin"])
            if not (origin / "SKILL.md").is_file():
                continue  # 昇格でアーカイブ済み・作成者が消した（研究対象のコピーはテーマに残っている）
            other = imported.get(str(origin.resolve()))
            if other and other != theme_id:
                raise HTTPException(
                    status_code=409,
                    detail=_t("取り込み元のドラフト {0}/{1} は別のテーマ（{2}）に取り込まれているため、再開できません。そのテーマで続けるか、そのテーマを取りやめてから再開してください。", src.get("owner"), skill, other),
                )
            drafts.append(origin)
        changed = {"ok": False, "from": data.get("status")}

        def _apply(d: dict) -> None:
            if d.get("status") not in themes.CLOSED_STATUSES:
                return
            changed["ok"] = True
            changed["from"] = d.get("status")
            if d.get("promotion"):
                d.setdefault("previous_promotions", []).append(d.pop("promotion"))
            if d.get("returned"):
                d.setdefault("previous_returns", []).append(d.pop("returned"))
            d["status"] = themes.STATUS_DRAFT
            if d.get("loop"):
                d["loop"].update({"active": False, "stop_requested": False, "message": None})
                d["loop"].pop("deadline", None)
            themes.add_history(d, user, "reopen", changed["from"])

        themes.update(directory, _apply)
        if not changed["ok"]:
            raise HTTPException(status_code=409, detail=_t("テーマの状態が変わったため再開できませんでした。画面を更新してください。"))
        for origin in drafts:
            try:
                promotion.mark_imported(origin, theme_id)
            except (OSError, ValueError):
                logger.warning("Could not mark the source draft as imported: %s", origin, exc_info=True)
        _audit(request, user, name, "skill_lab_reopen", theme=theme_id, previous_status=changed["from"])
        return {"success": True, "previous_status": changed["from"]}

    # --- 実行結果・差分 -----------------------------------------------------------

    @router.get("/api/instances/{name}/skill-lab/themes/{theme_id}/runs/summary")
    def runs_summary(name: str, theme_id: str, user: str = Depends(require_login)):
        """実行の記録をクリアすると消えるもの（件数・容量）と、今クリアできるか（確認画面用）。"""
        return themes.runs_summary(_theme(name, theme_id))

    @router.delete("/api/instances/{name}/skill-lab/themes/{theme_id}/runs")
    def clear_runs(name: str, theme_id: str, request: Request, user: str = Depends(require_login), _c=Depends(require_csrf)):
        """実行の記録（反復・1回試行・改良前の版の評価・ループの総括・トライアウトの合格記録と runs/ の中身）を消す。

        研究対象・仕様・ケース・入力ファイル・設定パッチ・履歴は残す。実行中・開始待ち・1回試行の処理中・終わったテーマは断る
        （確かめるのと消すのはテーマの排他の中で行う。themes.clear_runs）。
        """
        directory = _theme(name, theme_id)
        try:
            result = themes.clear_runs(directory, actor=user)
        except themes.ThemeError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        _audit(
            request, user, name, "skill_lab_runs_clear",
            theme=theme_id, iterations=result["iterations"], trials=result["trials"], files=result["files"], bytes=result["bytes"],
        )
        return {"success": True, **result}

    @router.get("/api/instances/{name}/skill-lab/themes/{theme_id}/iterations/{n}")
    def get_iteration(name: str, theme_id: str, n: int, user: str = Depends(require_login)):
        directory = _theme(name, theme_id)
        data = themes.read(directory)
        it = next((x for x in data.get("iterations") or [] if x["n"] == n), None)
        if it is None:
            raise HTTPException(status_code=404, detail=_t("反復が見つかりません。"))
        return {**it, "runs": _runs(directory, it.get("out_dir"), it.get("verdicts") or [])}

    @router.get("/api/instances/{name}/skill-lab/themes/{theme_id}/trial/{task_id}")
    def get_trial(name: str, theme_id: str, task_id: str, user: str = Depends(require_login)):
        directory = _theme(name, theme_id)
        task = next((t for t in themes.read(directory).get("tasks") or [] if t["id"] == task_id), None)
        if task is None:
            raise HTTPException(status_code=404, detail=_t("タスクが見つかりません。"))
        return task

    def _runs(directory: Path, out_dir: str | None, verdicts: list[dict]) -> list[dict]:
        if not out_dir:
            return []
        path = Path(out_dir).resolve()
        if not path.is_relative_to(directory.resolve()) or not (path / "results.json").is_file():
            return []
        from . import evaluation

        results = json.loads((path / "results.json").read_text(encoding="utf-8"))
        by_key = {(v["case_id"], v["repeat_index"]): v for v in verdicts}
        rows = []
        for r in results:
            v = by_key.get((r.get("case_id"), r.get("repeat_index", 1)), {})
            rows.append(
                {
                    "case_id": r.get("case_id"),
                    "repeat_index": r.get("repeat_index", 1),
                    "outcome": v.get("outcome", evaluation.classify(r)),
                    "ai_judge": v.get("ai_judge"),
                    "rule_review": v.get("rule_review"),
                    "failed_rules": {k: d for k, d in (r.get("rule_results") or {}).items() if not d.get("pass")},
                    "error": r.get("error"),
                    "detail": r.get("detail"),
                    "final_answer": (r.get("final_answer") or "")[:4000],
                    "excerpt": evaluation.transcript_excerpt(r, 12000),
                }
            )
        return rows

    @router.get("/api/instances/{name}/skill-lab/themes/{theme_id}/diff")
    def get_diff(name: str, theme_id: str, user: str = Depends(require_login)):
        """取り込み・複製した時点（新規は空）からの変更。scripts/・ケースの変更には印を付ける。"""
        directory = _theme(name, theme_id)
        files = []
        current = {f["path"]: f for f in themes.list_files(directory) if f["path"].startswith(f"{themes.ASSETS_DIRNAME}/")}
        baseline_root = directory / themes.BASELINE_DIRNAME
        baseline = {}
        if baseline_root.is_dir():
            for p in baseline_root.rglob("*"):
                if p.is_file() and "__pycache__" not in p.parts:
                    baseline[p.relative_to(baseline_root).as_posix()] = p
        for rel in sorted(set(current) | set(baseline)):
            new_path = directory / rel
            old_text = _text_or_none(baseline.get(rel))
            new_text = _text_or_none(new_path if new_path.is_file() else None)
            if old_text == new_text:
                continue
            files.append(
                {
                    "path": rel,
                    "status": "added" if old_text is None else ("deleted" if new_text is None else "modified"),
                    "important": "/scripts/" in rel,
                    "diff": "".join(
                        difflib.unified_diff(
                            (old_text or "").splitlines(keepends=True),
                            (new_text or "").splitlines(keepends=True),
                            fromfile=f"before/{rel}",
                            tofile=f"now/{rel}",
                        )
                    )[:_MAX_DIFF_CHARS],
                }
            )
        data = themes.read(directory)
        case_changes = [h for h in data.get("history") or [] if h.get("action") == "change" and "cases/" in (h.get("detail") or "")]
        ai_case_changes = [h for h in case_changes if str(h.get("actor", "")).startswith("AI")]
        return {"files": files, "case_changes": case_changes[-50:], "ai_changed_cases": bool(ai_case_changes)}

    # --- 昇格・差し戻し ------------------------------------------------------------

    @router.get("/api/instances/{name}/skill-lab/themes/{theme_id}/promote-check")
    def promote_check(name: str, theme_id: str, distribute_to: list[str] = Query(default=[]), user: str = Depends(require_login)):
        directory = _theme(name, theme_id)
        result = promotion.check(instances_root, directory, distribute_to=distribute_to)
        others = [m.name for m in inst.readable_instances(instances_root) if m.name != name and not m.is_skill_lab]
        return {**result.to_json(), "distributable": others}

    @router.post("/api/instances/{name}/skill-lab/themes/{theme_id}/promote")
    def promote(name: str, theme_id: str, body: PromoteBody, request: Request, user: str = Depends(require_login), _c=Depends(require_csrf)):
        directory = _theme(name, theme_id)
        try:
            record = promotion.promote(
                instances_root,
                directory,
                distribute_to=body.distribute_to,
                discard_source_changes=body.discard_source_changes,
                note=body.note,
                actor=user,
                remote_addr=client_ip(request),
                backup_keep=backup_keep,
            )
        except promotion.PromotionError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        _audit(request, user, name, "skill_lab_promote", theme=theme_id, instances=record["instances"], archived=record["archived_drafts"])
        restart = [n for n in record["instances"] if supervisor.status(n).state.value in ("running", "external")]
        return {**record, "restart_needed": restart}

    @router.post("/api/instances/{name}/skill-lab/themes/{theme_id}/return")
    def return_theme(name: str, theme_id: str, body: ReturnBody, request: Request, user: str = Depends(require_login), _c=Depends(require_csrf)):
        directory = _theme(name, theme_id)
        try:
            result = promotion.return_to_creators(directory, reason=body.reason, apply_fixes=body.apply_fixes, reject=body.reject, actor=user)
        except promotion.PromotionError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        _audit(request, user, name, "skill_lab_reject" if body.reject else "skill_lab_return", theme=theme_id, drafts=result["drafts"])
        return result

    return router


def _text_or_none(path: Path | None) -> str | None:
    if path is None:
        return None
    try:
        return path.read_text(encoding="utf-8")
    except UnicodeDecodeError:
        return f"(binary file, {path.stat().st_size} bytes)"
