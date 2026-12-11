"""設定ダッシュボードの「メモリー」（インスタンスの永続メモリーの閲覧・編集）。

対象はそのインスタンスの実効設定（config.ini＋上書き）の [paths] memory_dir。メモリーはユーザー別
（memory_dir/users/<ユーザー>/）と共通（memory_dir 直下。ユーザー別になる前からあるもの）があり、
管理者は公開範囲（private / shared）に関係なくすべて見られる。読み書きは src/memory.py に任せ
（索引 MEMORY.md の再構築・公開範囲の規則も含む）、ここでは入力の検証と画面向けのエラーメッセージ、
書き換え前のバックアップ、変更履歴への記録だけを行う。

API では所有者をクエリ owner で指定する（省略・空なら共通）。書き換え・削除の前に、元のファイルを
instances/<name>/backups/memory/<所有者（共通は _common）>/<メモリー名>/ へ写す（[admin] backup_keep 世代まで）。
本体インスタンスは会話の開始（グラフの組み立て）ごとに索引を組み立て直すため、稼働中でも再起動せずに
次の会話から反映される。

編集画面の「AIで翻訳」は、説明と本文を LLM にダッシュボードの表示言語（日本語 / English。リクエストの
X-Locohane-Lang）へ訳させて返すだけで、保存はしない（管理者が確かめてから
保存する）。LLM は管理アシスタントと同じく [admin] assistant_llm_instance のインスタンス（空なら対象インスタンス
自身）の [llm] 接続先を使う。

設定画面の [memory] shared_criteria / private_criteria の「AIで清書」も同じ LLM で、管理者の下書きを
ダッシュボードの表示言語の箇条書きへ整えて返すだけ（保存は設定画面の「保存」で行う）。表示設定の「AI の人物設定」の
「AIで下書き」（性格・話し方の文案。/api/instances/{name}/persona/draft-personality）も同じ LLM・同じ扱い。

一覧で選んだメモリー（複数可）から、同じ LLM にドラフトスキル（SKILL.md）を下書きさせ、指定したユーザーの
ドラフト置き場 [skill_creator] draft_dir/<ユーザー>/<スキル名>/ へ保存することもできる（既定のユーザーは
anonymous。skill-creator の scaffold_skill.py と同じ構成・_draft_meta.json で作る）。作ったドラフトは
そのユーザーの次のメッセージから使え、昇格はほかのドラフトと同じくスキル研究室で行う。
"""

from __future__ import annotations

import json
import logging
import re
from datetime import datetime
from pathlib import Path
from typing import Any, Callable

import yaml
from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel

from src import memory as mem_store
from src import memory_reference
from src import skill_drafts
from src.config import Config

from . import audit, settings_files
from . import instances as inst
from .assistant import ThinkFilter
from admin.i18n import current_lang, output_language, output_language_rule
from admin.i18n import t as _t

logger = logging.getLogger(__name__)

_NAME_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
# バックアップ先で共通のメモリーを表すフォルダ名（ユーザーのフォルダ名は _ で始まらない。skill_drafts.draft_owner_name）。
_COMMON_BACKUP_DIRNAME = "_common"


class MemoryCreateBody(BaseModel):
    name: str
    description: str
    type: str
    content: str
    owner: str | None = None
    visibility: str | None = None


class MemoryTranslateBody(BaseModel):
    description: str
    content: str


# ダッシュボードの表示言語 → LLM へ伝える言語名。
TRANSLATE_LANGUAGES = {"ja": "Japanese", "en": "English"}

_TRANSLATE_SYSTEM = (
    "You translate a memory note of an AI assistant into {language}. Output only the translated text, with no "
    "preface, explanation or code fence around it. Keep the Markdown structure (headings, lists, tables, bold, "
    "links) as it is. Do not translate code, commands, file paths, URLs, config keys, tool names, memory names "
    "(ASCII slugs) or numbers, and keep the labels **Why:** and **How to apply:** as they are. If the text is "
    "already in {language}, output it unchanged."
)


class TextsTranslateBody(BaseModel):
    texts: list[str]
    target: str


# 設定の「チャットスターター」（[chat_starters] prompts / prompts_en）で、片方の言語にしか無い定型文を訳す。
_STARTERS_SYSTEM = (
    "You translate chat starter prompts into {language}. Each one is the text of a button that is sent as the user's first "
    "message to an AI assistant, so keep it short and natural, in the voice of a user asking the assistant. The input is a "
    "JSON array of strings. Output only a JSON array of strings of the same length, with the translations in the same "
    "order, and nothing else (no preface, no code fence). Do not translate product names, file extensions, code or "
    "abbreviations such as VBA, PDF or Excel."
)


def parse_json_string_list(text: str, expected: int) -> list[str] | None:
    """LLM の答えから文字列の JSON 配列（expected 件）を取り出す。前後の文・コードフェンスは読み飛ばす。取れなければ None。"""
    start, end = text.find("["), text.rfind("]")
    if start < 0 or end <= start:
        return None
    try:
        value = json.loads(text[start : end + 1])
    except ValueError:
        return None
    if not isinstance(value, list) or len(value) != expected or not all(isinstance(v, str) for v in value):
        return None
    return [" ".join(v.split()) for v in value]


class CriteriaPolishBody(BaseModel):
    kind: str
    text: str


# [memory] shared_criteria / private_criteria の清書。結果はシステムプロンプトの「- "shared" for:」の下に
# そのまま字下げして入る（src/memory.py の render_visibility_block）。言語はダッシュボードの表示言語。
_POLISH_CRITERIA_SYSTEM = (
    "An AI assistant runs on an in-house system shared by the members of one organization. When it saves a memory "
    "it decides whether the memory is \"shared\" (every member can find and read it) or \"private\" (only the "
    "current user). The administrator wrote a rough note of which memories should be {kind}. Rewrite it in "
    "{language} as clear, concise criteria the assistant can apply to a memory's content. Keep every condition and "
    "example in the note and add none of your own. One condition per line, each starting with \"- \"; put examples "
    "in parentheses. Output only the criteria: no heading, no preface, no explanation, no code fence."
)


class PersonaDraftBody(BaseModel):
    name: str = ""
    gender: str = ""
    # 入力欄の今の内容（空でもよい）。あれば、その方向性を活かして書き直させる。
    personality: str = ""


# 表示設定の「AI の人物設定」の「AIで下書き」。結果は [persona] personality としてシステムプロンプトの Persona 節
# （src/config.py の render_persona_block）にそのまま入る。言語はダッシュボードの表示言語。
_DRAFT_PERSONALITY_SYSTEM = (
    "You write the personality and speaking style of an AI assistant character for an in-house chat assistant. "
    "The administrator gives the character's name and gender (either may be empty) and, optionally, a rough note "
    "about the personality. Write it in {language}: 3 to 6 short lines, each starting with \"- \", covering the "
    "attitude toward the user, the tone and typical sentence endings or wording, and one or two distinctive habits. "
    "If there is a note, keep its direction and every point in it, and make it concrete; if there is none, invent "
    "a likeable character that fits the name and gender. Describe only how the character talks and behaves, not "
    "work procedures or abilities. Output only the lines: no heading, no preface, no explanation, no code fence."
)


def _clean_criteria(text: str) -> str:
    """清書の結果から、LLM が付けがちなコードフェンス・空行・行末の空白を外す（改行は残す）。"""
    lines = [line.rstrip() for line in text.strip().splitlines()]
    lines = [line for line in lines if line.strip() and not line.strip().startswith("```")]
    return "\n".join(lines)


class MemoryRef(BaseModel):
    name: str
    owner: str | None = None


class MemoriesDeleteBody(BaseModel):
    items: list[MemoryRef]


class MemoryReferenceBody(BaseModel):
    # 参照元のインスタンス名（空なら参照しない）。
    instance: str = ""


class MemoriesDeleteByTypeBody(BaseModel):
    type: str
    # 対象の所有者。"*" なら全員（共通を含む）、空文字なら共通だけ、それ以外ならそのユーザーだけ。
    owner: str = "*"
    # 確認ダイアログで見せたメモリー。渡すと、この中にあるものだけ消す（見せた後に AI が作ったものは消さず、
    # not_shown で件数を返す）。省くと、その時点の該当するものをすべて消す。
    expected: list[MemoryRef] | None = None


class MemoriesChangeBody(BaseModel):
    items: list[MemoryRef]
    # None（省略）なら変えない。少なくともどれか1つを指定する。
    type: str | None = None
    visibility: str | None = None
    # 「システムプロンプトに表示」（src/memory.py の Memory.in_system_prompt）の付け外し。
    in_system_prompt: bool | None = None


class MemoriesCopyBody(BaseModel):
    items: list[MemoryRef]
    # コピー先のインスタンス（コピー元と別のインスタンス）。
    target_instance: str
    # コピー先の所有者。None（省略）ならメモリーごとにコピー元と同じ所有者（共通は共通）、空文字なら共通、
    # それ以外ならそのユーザーのメモリーとして全件を置く。個人用のメモリーは同じ所有者へしかコピーしない。
    # 同じ名前のメモリーがコピー先にあれば飛ばす（置き換えはしない。置き換えたいなら先に削除する）。
    target_owner: str | None = None


class MemoryEditBody(BaseModel):
    description: str
    type: str
    content: str
    visibility: str | None = None


class DraftSkillBody(BaseModel):
    items: list[MemoryRef]
    # 作成先のユーザー（ドラフト置き場のユーザーフォルダ名へ整える）。空なら anonymous。
    owner: str | None = None
    # スキル名（空なら LLM に決めさせる）。
    skill_name: str | None = None
    # LLM への補足（どんなスキルにしたいか等。任意）。
    request: str | None = None


# 1回に選べるメモリーの数と、LLM へ渡すメモリー本文の合計文字数の上限（ローカル LLM の文脈長に収めるため）。
DRAFT_SKILL_MAX_MEMORIES = 20
DRAFT_SKILL_MAX_CHARS = 30000

_DRAFT_SKILL_SYSTEM = """You turn memory notes of a business AI assistant into a skill (SKILL.md) for that assistant.
The memories record facts, corrections and confirmed procedures learned in past conversations. Combine them into one
reusable skill that tells the assistant how to do that kind of work from the start.
A SKILL.md starts with frontmatter (name, description) and the body describes the procedure.
- name: {name_rule}
- description: the only trigger clue. Write concretely "what it does" and "for what kind of instructions it is used",
  on one line, 1024 characters or fewer.
- Keep the body short (a draft; it is evaluated and grown later): 1-2 sentences of purpose, numbered steps, and a few
  notes. Do not add background, examples or rules that are not in the memories, and do not write the same thing twice.
  Keep every concrete fact, value, rule and reason in the memories that the procedure needs; do not invent features,
  commands, file paths or values that are not in the memories. Do not write tool names (run_script, etc.) in the body.
- Do not copy personal information (e-mail addresses, phone numbers, passwords, account numbers) into the skill.
- Write the description and the body in {language}.
Output only the full text of SKILL.md starting with the "---" line (no preamble, no code fences)."""

# スキル名（src/skills.py の _NAME_RE と同じ規則。文字数・区切りの連続は _validate で確かめる）。
_SKILL_NAME_RULE_GIVEN = "use exactly {name!r}."
_SKILL_NAME_RULE_FREE = (
    "choose a short name in English: lowercase letters, digits and single hyphens only (e.g. monthly-report-check), "
    "64 characters or fewer."
)


def _dashboard_editor(user: str) -> str:
    """設定ダッシュボードで作成・編集した人として frontmatter（author / updated_by）に残す名前。

    チャットのユーザー名と区別できるよう、ダッシュボードでの操作であることを添える。
    """
    return f"{user} (dashboard)"


def _validate_fields(description: str, memory_type: str, content: str, visibility: str | None) -> None:
    if memory_type not in mem_store.MEMORY_TYPES:
        raise HTTPException(status_code=400, detail=_t("種類が不正です: {0!r}", memory_type))
    if visibility is not None and visibility not in mem_store.VISIBILITIES:
        raise HTTPException(status_code=400, detail=_t("公開範囲が不正です: {0!r}", visibility))
    if not description.strip():
        raise HTTPException(status_code=400, detail=_t("説明を入力してください。"))
    if not content.strip():
        raise HTTPException(status_code=400, detail=_t("本文を入力してください。"))


def _validate_name(name: str) -> None:
    if not _NAME_RE.match(name):
        raise HTTPException(
            status_code=400, detail=_t("名前は半角英数字・-・_ の64文字以内で指定してください: {0!r}", name)
        )


def _owner_scope(owner: str | None) -> str | None:
    """クエリ・入力の所有者を、メモリーのフォルダ名へ整える（空なら共通 = None）。

    ログインユーザー名のまま渡されてもよいよう、本体と同じ規則（skill_drafts.draft_owner_name）で整える。
    """
    if owner is None or not owner.strip():
        return None
    return skill_drafts.draft_owner_name(owner.strip())


def _draft_owner(owner: str | None) -> str:
    """ドラフトの作成先ユーザーを、ドラフト置き場のユーザーフォルダ名へ整える（空なら anonymous）。"""
    return skill_drafts.draft_owner_name((owner or "").strip() or None)


def _strip_fence(text: str) -> str:
    """LLM が付けがちな前後のコードフェンスを外す（スキル研究室の下書きと同じ処理）。"""
    from admin.skill_lab.drafting import _strip_fence as strip_fence

    return strip_fence(text).strip()


def _official_skill_dir(cfg: Any, skill_name: str) -> Path | None:
    """そのインスタンスが走査する正式スキルに同じ名前があればそのフォルダ（スキル研究室と同じ探し方）。"""
    from admin.skill_lab.sources import find_official_skill_dir

    return find_official_skill_dir(cfg, skill_name)


def _memories_material(memories: list[mem_store.Memory]) -> str:
    """LLM へ渡すメモリーの一覧（所有者・種類・名前・説明・本文）。"""
    blocks = []
    for m in memories:
        blocks.append(
            f"## Memory: {m.name}\n- owner: {m.owner or 'common'}\n- type: {m.memory_type}\n"
            f"- description: {m.description}\n\n{m.content.strip()}"
        )
    return "\n\n".join(blocks)


def _build_skill_md(text: str, skill_name: str | None) -> tuple[str, str, str]:
    """LLM の出力から SKILL.md を組み立て直す。(名前, 説明, 全文) を返す。

    frontmatter は name / description だけにして書き直す（LLM の YAML の崩れ・余計なキーを残さない）。
    skill_name を指定していればその名前に揃える。形式に合わなければ ValueError。
    """
    from src.skills import _parse_frontmatter, strip_frontmatter

    text = _strip_fence(text)
    # 前置きの文（とその後のコードフェンス）が付いていたら、最初の "---" 行から使い、閉じのフェンスも外す。
    first_rule = re.search(r"^---[ \t]*$", text, re.MULTILINE)
    start = first_rule.start() if first_rule else -1
    if start > 0:
        text = text[start:].rstrip()
        if text.endswith("```"):
            text = text[:-3]
    fm = _parse_frontmatter(text)
    if fm is None:
        raise ValueError("the response has no frontmatter (--- block at the top)")
    name = skill_name or str(fm.get("name") or "").strip()
    description = " ".join(str(fm.get("description") or "").split())
    body = strip_frontmatter(text)
    if not body:
        raise ValueError("the response has no body")
    frontmatter = yaml.safe_dump(
        {"name": name, "description": description}, allow_unicode=True, sort_keys=False, width=100000
    )
    return name, description, f"---\n{frontmatter}---\n\n{body}\n"


def _normalize_skill_name(raw: str) -> str:
    """LLM が付けた名前を、スキル名の規則（小文字英数字と区切り1文字、最大64文字）に整える。整えられなければ空文字。"""
    name = re.sub(r"[^a-z0-9_-]+", "-", raw.strip().lower())
    name = re.sub(r"[-_]{2,}", "-", name).strip("-_")
    return name[:64].rstrip("-_")


def _unused_skill_name(name: str, taken: Callable[[str], bool]) -> str:
    """name が使われていれば -2, -3, ... を付けて空いている名前を返す（64文字に収める）。"""
    if not taken(name):
        return name
    for n in range(2, 1000):
        suffix = f"-{n}"
        candidate = name[: 64 - len(suffix)].rstrip("-_") + suffix
        if not taken(candidate):
            return candidate
    return name


def _replace_frontmatter_name(skill_md: str, name: str, description: str) -> str:
    """_build_skill_md が組み立てた SKILL.md の frontmatter を、name を差し替えて書き直す。"""
    from src.skills import strip_frontmatter

    frontmatter = yaml.safe_dump({"name": name, "description": description}, allow_unicode=True, sort_keys=False, width=100000)
    return f"---\n{frontmatter}---\n\n{strip_frontmatter(skill_md)}\n"


# 一覧の「本文」列に出す先頭の文字数（空白・改行は1つの空白に詰める）。
_PREVIEW_CHARS = 120


# 一覧の絞り込み（名前・説明・本文）で本文を探す文字数。先頭 _PREVIEW_CHARS だけだと後ろの語で見つからないため、
# 本文全体を渡す（大きすぎる本文だけ切る）。
_SEARCH_TEXT_CHARS = 20000


def _flat(content: str) -> str:
    return " ".join(content.split())


def _preview(content: str) -> str:
    flat = _flat(content)
    return flat if len(flat) <= _PREVIEW_CHARS else flat[:_PREVIEW_CHARS] + "…"


def _summary(m: mem_store.Memory, mtime: float | None = None) -> dict:
    return {
        "name": m.name,
        "description": m.description,
        "preview": _preview(m.content),
        "search_text": _flat(m.content)[:_SEARCH_TEXT_CHARS],
        "type": m.memory_type,
        "owner": m.owner,
        "visibility": m.visibility,
        # 人が個人用にした印（AI の更新では共有に戻らない。src/memory.py の Memory.visibility_pinned）。
        "visibility_pinned": m.visibility_pinned,
        # 本文をシステムプロンプトに載せるもの（src/memory.py の Memory.in_system_prompt）。
        "in_system_prompt": m.in_system_prompt,
        "mtime": mtime if mtime is not None else m.path.stat().st_mtime,
        "sources": len(m.sources),
    }


# 一覧用の要約キャッシュ。キー: メモリーのルート → {ファイルパス: (Memory, 更新時刻, 要約)}。
# メモリーはカタログ（src/memory.py の catalog_memories）から引き、同じ Memory・同じ更新時刻なら要約を作り直さない
# （数万件でも一覧を開くたびに全ファイルを読まない）。
_SUMMARY_CACHE: dict[str, dict[Path, tuple[mem_store.Memory, float, dict]]] = {}


def _memory_summaries(root: Path) -> list[dict]:
    """mem_store.all_memories(root) と同じ順序で、各メモリーの要約（_summary）を返す（変わったものだけ作り直す）。"""
    cache = _SUMMARY_CACHE.get(str(root), {})
    fresh: dict[Path, tuple[mem_store.Memory, float, dict]] = {}
    stamps = mem_store.memory_stamps(root)
    summaries: list[dict] = []
    for mem in mem_store.all_memories(root):
        mtime = stamps.get(mem.path, 0.0)
        hit = cache.get(mem.path)
        if hit is not None and hit[1] == mtime and (hit[0] is mem or hit[0] == mem):
            summary = hit[2]
        else:
            summary = _summary(mem, mtime)
        fresh[mem.path] = (mem, mtime, summary)
        summaries.append(summary)
    _SUMMARY_CACHE[str(root)] = fresh
    return summaries


def build_router(
    *,
    require_login: Callable,
    require_csrf: Callable,
    instances_root: Path,
    audit_log_path: Path,
    client_ip: Callable[[Request], str],
    config_loader: Callable[[str], Config],
    backup_keep: int,
    llm_instance: Callable[[str], str] = lambda name: name,
    model_factory: Callable[[Config], Any] | None = None,
    user_candidates: Callable[[str], list[str]] = lambda name: [],
) -> APIRouter:
    """メモリーの API の router を作る。

    Args:
        llm_instance: 対象インスタンス名 → 翻訳に使う LLM のインスタンス名（翻訳のたびに呼ぶ）。
        model_factory: 設定 → チャットモデル（awaitable 可。テスト用の差し替え口。既定は src.llm.build_model）。
        user_candidates: 対象インスタンス名 → ログインユーザー名の一覧（ドラフトスキルの作成先の候補）。
    """
    router = APIRouter()

    async def _translate(config: Config, language: str, text: str) -> str:
        return await _complete(config, _TRANSLATE_SYSTEM.format(language=language), text)

    async def _complete(config: Config, system: str, text: str) -> str:
        from langchain_core.messages import HumanMessage, SystemMessage

        if model_factory is not None:
            model = model_factory(config)
        else:
            from src.llm import build_model

            model = build_model(config)
        if hasattr(model, "__await__"):
            model = await model
        reply = await model.ainvoke([SystemMessage(content=system), HumanMessage(content=text)])
        content = reply.content
        if isinstance(content, list):
            content = "".join(p.get("text", "") if isinstance(p, dict) else str(p) for p in content)
        think = ThinkFilter()
        return (think.feed(str(content or "")) + think.flush()).strip()

    def _config(name: str) -> Config:
        try:
            inst.validate_name(name)
            inst.read_instance(instances_root, name)
        except inst.InstanceError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        try:
            return config_loader(name)
        except Exception as exc:  # noqa: BLE001 - 設定の誤りは画面に出す
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    def _memory_root(name: str) -> Path:
        return _config(name).memory_dir

    def _draft_dir(cfg: Config) -> Path:
        draft_dir = getattr(cfg, "skill_draft_dir", None)
        if draft_dir is None:
            raise HTTPException(status_code=400, detail=_t("このインスタンスにはドラフトスキルの置き場（[skill_creator] draft_dir）がありません。"))
        return Path(draft_dir)

    def _llm_error(llm_name: str, exc: Exception) -> HTTPException:
        return HTTPException(
            status_code=502,
            detail=_t("LLM（インスタンス {0!r} の [llm] 接続先）から応答を得られませんでした: {1}", llm_name, exc)
            + _t("（「管理者設定」の「回答に使う LLM」で、LLM に接続できるインスタンスを選べます）"),
        )

    def _find(root: Path, memory_name: str, owner: str | None) -> mem_store.Memory:
        _validate_name(memory_name)
        try:
            mem = mem_store.find_memory(root, memory_name, owner)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        if mem is None:
            raise HTTPException(status_code=404, detail=_t("メモリーが見つかりません: {0}", memory_name))
        return mem

    def _backup(name: str, m: mem_store.Memory) -> None:
        backup_dir = inst.backups_dir(instances_root, name) / "memory" / (m.owner or _COMMON_BACKUP_DIRNAME) / m.name
        settings_files.backup_file(m.path, backup_dir, backup_keep, prefix=m.memory_type)

    def _private_reasons(root: Path, memory_name: str, owner: str | None) -> list[str]:
        """保存後に個人用になったユーザーのメモリーの理由（private の種類・当たった目印。英語のラベル）。"""
        m = mem_store.find_memory(root, memory_name, owner)
        if m is None or m.owner is None or m.visibility != "private":
            return []
        return mem_store.resolve_visibility(
            m.memory_type, None, m.description, m.content, m.sources, mem_store.policy_for(root)
        )[1]

    def _resolve_refs(root: Path, items: list[MemoryRef]) -> list[mem_store.Memory]:
        """選んだメモリーを探す。1件でも見つからなければ 404（何も変えない）。"""
        targets = list(dict.fromkeys((item.name, _owner_scope(item.owner)) for item in items))
        found: list[mem_store.Memory] = []
        missing: list[str] = []
        for memory_name, owner in targets:
            _validate_name(memory_name)
            try:
                mem = mem_store.find_memory(root, memory_name, owner)
            except ValueError as exc:
                raise HTTPException(status_code=400, detail=str(exc)) from exc
            if mem is None:
                missing.append(f"{owner or _t('（共通）')} / {memory_name}")
            else:
                found.append(mem)
        if missing:
            shown = ", ".join(missing[:20]) + (f" …(+{len(missing) - 20})" if len(missing) > 20 else "")
            raise HTTPException(status_code=404, detail=_t("メモリーが見つかりません: {0}", shown))
        return found

    def _delete_all(request: Request, user: str, name: str, root: Path, found: list[mem_store.Memory]) -> dict:
        """バックアップを取ってからまとめて削除する（索引の作り直しは所有者ごとに1回。変更履歴は1件にまとめる）。"""
        for mem in found:
            _backup(name, mem)
        result = mem_store.delete_memories(root, found)
        if result.done:
            audit.append(
                audit_log_path,
                {
                    "instance": name,
                    "actor": user,
                    "remote_addr": client_ip(request),
                    "action": "memory_delete",
                    "count": len(result.done),
                    "memories": [f"{m.owner or _COMMON_BACKUP_DIRNAME}/{m.name}" for m in result.done],
                },
            )
        return {
            "deleted": len(result.done),
            "failed": len(result.failed),
            "failed_items": [f"{o or _t('（共通）')} / {n}: {why}" for o, n, why in result.failed],
        }

    def _audit(request: Request, user: str, name: str, action: str, memory_name: str, owner: str | None) -> None:
        audit.append(
            audit_log_path,
            {
                "instance": name,
                "actor": user,
                "remote_addr": client_ip(request),
                "action": action,
                "memory": memory_name,
                "memory_owner": owner,
            },
        )

    @router.get("/api/instances/{name}/memories")
    def list_memories(name: str, user: str = Depends(require_login)):
        cfg = _config(name)
        root = cfg.memory_dir
        return {
            "memory_dir": str(root),
            # 別のインスタンスのメモリーの参照（テスト用。src/memory_reference.py）の設定と、参照元に選べるインスタンス。
            "reference": memory_reference.reference_info(cfg),
            "reference_candidates": [n for n in inst.list_instance_names(instances_root) if n != name],
            "types": list(mem_store.MEMORY_TYPES),
            "visibilities": list(mem_store.VISIBILITIES),
            "owners": mem_store.list_owners(root),
            "memories": _memory_summaries(root),
        }

    # /memories/{memory_name} より前に登録する（同じ形のパスとして取られないように）。
    @router.get("/api/instances/{name}/memories/draft-skill-owners")
    def draft_skill_owners(name: str, user: str = Depends(require_login)):
        """ドラフトスキルの作成先ユーザーの候補（anonymous・ログインユーザー・既存のドラフト／メモリーの所有者）。"""
        cfg = _config(name)
        draft_dir = _draft_dir(cfg)
        default = _draft_owner(None)
        owners: list[str] = [default]
        try:
            owners += [_draft_owner(u) for u in user_candidates(name)]
        except Exception as exc:  # noqa: BLE001 - .env が読めなくても既存の所有者からは選べるようにする
            logger.warning("Failed to list the users of %s: %s", name, exc)
        if draft_dir.is_dir():
            owners += sorted(p.name for p in draft_dir.iterdir() if p.is_dir() and not p.name.startswith("_"))
        owners += mem_store.list_owners(cfg.memory_dir)
        return {
            "owners": list(dict.fromkeys(owners)),
            "default": default,
            "draft_dir": str(draft_dir),
            "other_users_drafts": getattr(cfg, "skill_other_users_drafts", None),
        }

    @router.post("/api/instances/{name}/memories/draft-skill")
    async def create_draft_skill(
        name: str,
        body: DraftSkillBody,
        request: Request,
        user: str = Depends(require_login),
        _csrf: None = Depends(require_csrf),
    ):
        """選んだメモリーから LLM にドラフトスキルを下書きさせ、指定ユーザーのドラフト置き場へ保存する。"""
        from src.skills import _validate as validate_skill

        cfg = _config(name)
        root = cfg.memory_dir
        draft_dir = _draft_dir(cfg)
        targets = list(dict.fromkeys((item.name, _owner_scope(item.owner)) for item in body.items))
        if not targets:
            raise HTTPException(status_code=400, detail=_t("ドラフトスキルにするメモリーを選択してください。"))
        if len(targets) > DRAFT_SKILL_MAX_MEMORIES:
            raise HTTPException(
                status_code=400, detail=_t("一度に選べるメモリーは {0} 件までです（{1} 件選択されています）。", DRAFT_SKILL_MAX_MEMORIES, len(targets))
            )
        found = [_find(root, memory_name, owner) for memory_name, owner in targets]
        owner = _draft_owner(body.owner)
        skill_name = (body.skill_name or "").strip() or None

        def _check_name(candidate: str) -> Path:
            error = validate_skill(candidate, "-", candidate)
            if error:
                raise HTTPException(status_code=400, detail=_t("スキル名が不正です（{0}）: {1!r}", error, candidate))
            if _official_skill_dir(cfg, candidate) is not None:
                raise HTTPException(
                    status_code=409, detail=_t("正式スキルと同じ名前は使えません: {0}（別の名前を指定してください）", candidate)
                )
            target = draft_dir / owner / candidate
            if target.exists():
                raise HTTPException(status_code=409, detail=_t("同じ名前のドラフトスキルが既にあります: {0}/{1}", owner, candidate))
            return target

        if skill_name:
            _check_name(skill_name)  # LLM を呼ぶ前に分かる誤りは先に返す
        material = _memories_material(found)
        if len(material) > DRAFT_SKILL_MAX_CHARS:
            raise HTTPException(
                status_code=400,
                detail=_t("選択したメモリーの本文が長すぎます（{0} 文字。上限 {1} 文字）。選ぶメモリーを減らしてください。", len(material), DRAFT_SKILL_MAX_CHARS),
            )
        # スキルを使うのはそのインスタンスの利用者なので、インスタンスの [ui].default_language で書かせる
        # （auto ならダッシュボードの表示言語）。以前は指示が英語のプロンプトの途中に1行あるだけで、
        # メモリーが英語だとそのまま英語の SKILL.md になっていた。
        lang = output_language(getattr(cfg, "ui_default_language", None), current_lang())
        language = TRANSLATE_LANGUAGES[lang]
        system = _DRAFT_SKILL_SYSTEM.format(
            name_rule=_SKILL_NAME_RULE_GIVEN.format(name=skill_name) if skill_name else _SKILL_NAME_RULE_FREE,
            language=language,
        ) + output_language_rule(lang)
        prompt = f"# Memories\n\n{material}"
        if (body.request or "").strip():
            prompt += f"\n\n# Note from the administrator\n{body.request.strip()}"
        prompt += f"\n\nWrite the description and the body of the SKILL.md in {language}, even if the memories are in another language."
        llm_name = llm_instance(name) or name
        try:
            text = await _complete(config_loader(llm_name), system, prompt)
        except Exception as exc:  # noqa: BLE001 - 接続失敗等は画面に出す
            logger.warning("Draft skill generation failed (llm=%s): %s", llm_name, exc)
            raise _llm_error(llm_name, exc) from exc
        try:
            final_name, description, skill_md = _build_skill_md(text, skill_name)
        except ValueError as exc:
            raise HTTPException(status_code=502, detail=_t("LLM の応答を SKILL.md として読めませんでした: {0}", exc)) from exc
        if not skill_name:
            # 名前を LLM に任せたときは、形式の崩れ・既存との重複で下書きを捨てない（管理者が入力していない
            # 欄のエラーで、数分かけた生成結果を失わせないため）。整えて、重複すれば番号を付ける。
            chosen = _normalize_skill_name(final_name)
            if not chosen:
                raise HTTPException(status_code=502, detail=_t("LLM の応答を SKILL.md として読めませんでした: {0}", f"name {final_name!r}"))
            final_name = _unused_skill_name(chosen, lambda n: _official_skill_dir(cfg, n) is not None or (draft_dir / owner / n).exists())
            skill_md = _replace_frontmatter_name(skill_md, final_name, description)
        target = _check_name(final_name)
        error = validate_skill(final_name, description, final_name)
        if error:
            raise HTTPException(status_code=502, detail=_t("LLM の応答を SKILL.md として読めませんでした: {0}", error))
        target.mkdir(parents=True)
        (target / "SKILL.md").write_text(skill_md, encoding="utf-8")
        (target / "evals").mkdir()
        now = datetime.now().astimezone().isoformat(timespec="seconds")
        editor = _dashboard_editor(user)
        meta = {
            "kind": "new",
            "author": editor,
            "last_editor": editor,
            "thread_id": None,
            "created_at": now,
            "updated_at": now,
            "status": "draft",
            "tryouts": [],
            "source_memories": [{"name": m.name, "owner": m.owner} for m in found],
        }
        (target / skill_drafts.DRAFT_META_FILENAME).write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
        audit.append(
            audit_log_path,
            {
                "instance": name,
                "actor": user,
                "remote_addr": client_ip(request),
                "action": "memory_draft_skill",
                "draft": f"{owner}/{final_name}",
                "memories": [f"{m.owner or _COMMON_BACKUP_DIRNAME}/{m.name}" for m in found],
            },
        )
        # 作成先ユーザーが見られない個人用のメモリー（他のユーザーの private）を材料にしたか。
        private_others = [f"{m.owner}/{m.name}" for m in found if m.owner and m.owner != owner and m.visibility == "private"]
        return {
            "success": True,
            "owner": owner,
            "skill_name": final_name,
            "description": description,
            "path": str(target),
            "content": skill_md,
            "private_memories_of_others": private_others,
            "llm_instance": llm_name,
        }

    @router.get("/api/instances/{name}/memories/{memory_name}")
    def get_memory(name: str, memory_name: str, owner: str | None = None, user: str = Depends(require_login)):
        m = _find(_memory_root(name), memory_name, _owner_scope(owner))
        return {
            **_summary(m),
            "content": m.content,
            "sources": [{"path": c.source.path, "state": c.state} for c in mem_store.check_sources(m)],
        }

    @router.post("/api/instances/{name}/memories/translate")
    async def translate_memory(
        name: str,
        body: MemoryTranslateBody,
        user: str = Depends(require_login),
        _csrf: None = Depends(require_csrf),
    ):
        """説明と本文をダッシュボードの表示言語へ訳して返す（保存はしない）。"""
        _memory_root(name)
        language = TRANSLATE_LANGUAGES[current_lang()]
        if not body.description.strip() and not body.content.strip():
            raise HTTPException(status_code=400, detail=_t("翻訳する説明・本文がありません。"))
        llm_name = llm_instance(name) or name
        try:
            config = config_loader(llm_name)
            description = await _translate(config, language, body.description) if body.description.strip() else ""
            content = await _translate(config, language, body.content) if body.content.strip() else ""
        except Exception as exc:  # noqa: BLE001 - 接続失敗等は画面に出す
            logger.warning("Memory translation failed (llm=%s): %s", llm_name, exc)
            raise HTTPException(
                status_code=502,
                detail=_t("LLM（インスタンス {0!r} の [llm] 接続先）から応答を得られませんでした: {1}", llm_name, exc)
                + _t("（「管理者設定」の「回答に使う LLM」で、LLM に接続できるインスタンスを選べます）"),
            ) from exc
        if (body.description.strip() and not description) or (body.content.strip() and not content):
            raise HTTPException(status_code=502, detail=_t("LLM の応答が空でした。"))
        # 説明は索引に1行で載るため、訳で改行が入っても1行に戻す。
        return {"description": " ".join(description.split()), "content": content, "language": current_lang(), "llm_instance": llm_name}

    @router.post("/api/instances/{name}/config/translate-starters")
    async def translate_starters(
        name: str,
        body: TextsTranslateBody,
        user: str = Depends(require_login),
        _csrf: None = Depends(require_csrf),
    ):
        """設定の「チャットスターター」の定型文を、日本語（target=ja）か英語（en）へ訳して返す（保存はしない）。

        [chat_starters] prompts（日本語）と prompts_en（英語）の片方にしか無い定型文を、もう片方へ足すのに使う
        （admin/static/admin.js の buildStarterPairPanel）。
        """
        _config(name)
        if body.target not in TRANSLATE_LANGUAGES:
            raise HTTPException(status_code=400, detail=_t("翻訳先の言語が不正です: {0!r}", body.target))
        texts = [t.strip() for t in body.texts]
        if not texts or not all(texts):
            raise HTTPException(status_code=400, detail=_t("翻訳する定型文がありません。"))
        llm_name = llm_instance(name) or name
        try:
            system = _STARTERS_SYSTEM.format(language=TRANSLATE_LANGUAGES[body.target])
            reply = await _complete(config_loader(llm_name), system, json.dumps(texts, ensure_ascii=False))
        except Exception as exc:  # noqa: BLE001 - 接続失敗等は画面に出す
            logger.warning("Starter translation failed (llm=%s): %s", llm_name, exc)
            raise HTTPException(
                status_code=502,
                detail=_t("LLM（インスタンス {0!r} の [llm] 接続先）から応答を得られませんでした: {1}", llm_name, exc)
                + _t("（「管理者設定」の「回答に使う LLM」で、LLM に接続できるインスタンスを選べます）"),
            ) from exc
        translated = parse_json_string_list(reply, len(texts))
        if translated is None or not all(translated):
            raise HTTPException(status_code=502, detail=_t("LLM の応答を読み取れませんでした。もう一度試してください。"))
        return {"texts": translated, "llm_instance": llm_name}

    @router.post("/api/instances/{name}/persona/draft-personality")
    async def draft_personality(
        name: str,
        body: PersonaDraftBody,
        user: str = Depends(require_login),
        _csrf: None = Depends(require_csrf),
    ):
        """[persona] personality（性格・話し方）の文案を、名前・性別・入力中のメモから作って返す（保存はしない）。"""
        _config(name)
        llm_name = llm_instance(name) or name
        prompt = (
            f"Name: {body.name.strip() or '(none)'}\n"
            f"Gender: {body.gender.strip() or '(none)'}\n"
            f"Note about the personality:\n{body.personality.strip() or '(none)'}"
        )
        try:
            system = _DRAFT_PERSONALITY_SYSTEM.format(language=TRANSLATE_LANGUAGES[current_lang()])
            text = await _complete(config_loader(llm_name), system, prompt)
        except Exception as exc:  # noqa: BLE001 - 接続失敗等は画面に出す
            logger.warning("Personality drafting failed (llm=%s): %s", llm_name, exc)
            raise HTTPException(
                status_code=502,
                detail=_t("LLM（インスタンス {0!r} の [llm] 接続先）から応答を得られませんでした: {1}", llm_name, exc)
                + _t("（「管理者設定」の「回答に使う LLM」で、LLM に接続できるインスタンスを選べます）"),
            ) from exc
        drafted = _clean_criteria(text)
        if not drafted:
            raise HTTPException(status_code=502, detail=_t("LLM の応答が空でした。"))
        return {"text": drafted, "language": current_lang(), "llm_instance": llm_name}

    @router.post("/api/instances/{name}/memories/polish-criteria")
    async def polish_criteria(
        name: str,
        body: CriteriaPolishBody,
        user: str = Depends(require_login),
        _csrf: None = Depends(require_csrf),
    ):
        """[memory] shared_criteria / private_criteria の下書きを、ダッシュボードの表示言語で清書して返す（保存はしない）。"""
        _memory_root(name)
        if body.kind not in mem_store.VISIBILITIES:
            raise HTTPException(status_code=400, detail=_t("公開範囲が不正です: {0!r}", body.kind))
        if not body.text.strip():
            raise HTTPException(status_code=400, detail=_t("清書する文章がありません。"))
        llm_name = llm_instance(name) or name
        try:
            system = _POLISH_CRITERIA_SYSTEM.format(kind=body.kind, language=TRANSLATE_LANGUAGES[current_lang()])
            text = await _complete(config_loader(llm_name), system, body.text)
        except Exception as exc:  # noqa: BLE001 - 接続失敗等は画面に出す
            logger.warning("Criteria polishing failed (llm=%s): %s", llm_name, exc)
            raise HTTPException(
                status_code=502,
                detail=_t("LLM（インスタンス {0!r} の [llm] 接続先）から応答を得られませんでした: {1}", llm_name, exc)
                + _t("（「管理者設定」の「回答に使う LLM」で、LLM に接続できるインスタンスを選べます）"),
            ) from exc
        polished = _clean_criteria(text)
        if not polished:
            raise HTTPException(status_code=502, detail=_t("LLM の応答が空でした。"))
        return {"text": polished, "language": current_lang(), "llm_instance": llm_name}

    @router.post("/api/instances/{name}/memories")
    def create_memory(
        name: str,
        body: MemoryCreateBody,
        request: Request,
        user: str = Depends(require_login),
        _csrf: None = Depends(require_csrf),
    ):
        root = _memory_root(name)
        owner = _owner_scope(body.owner)
        _validate_name(body.name)
        _validate_fields(body.description, body.type, body.content, body.visibility)
        if mem_store.find_memory(root, body.name, owner) is not None:
            raise HTTPException(status_code=409, detail=_t("同じ名前のメモリーが既にあります: {0}", body.name))
        try:
            mem_store.create_memory(
                root,
                body.name,
                body.description,
                body.type,
                body.content,
                owner=owner,
                visibility=body.visibility,
                author=_dashboard_editor(user),
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        _audit(request, user, name, "memory_create", body.name, owner)
        return {
            "success": True,
            "owner": owner,
            "visibility": mem_store.find_memory(root, body.name, owner).visibility,
            "private_reasons": _private_reasons(root, body.name, owner),
        }

    @router.put("/api/instances/{name}/memory-reference")
    def set_memory_reference(
        name: str,
        body: MemoryReferenceBody,
        request: Request,
        user: str = Depends(require_login),
        _csrf: None = Depends(require_csrf),
    ):
        """別のインスタンスのメモリーを参照する（テスト用）。空で参照をやめる。本体の再起動は要らない（次の会話から効く）。

        参照元を変えた・やめたときは、スレッドごとの写しをすべて消す。参照中はスレッドの保持期間が 1 日になる。
        """
        cfg = _config(name)
        target = body.instance.strip()
        try:
            memory_reference.write_setting(cfg, target)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=_t("参照元にできません: {0}", exc)) from exc
        audit.append(
            audit_log_path,
            {
                "instance": name,
                "actor": user,
                "remote_addr": client_ip(request),
                "action": "memory_reference_set",
                "reference_instance": target or None,
            },
        )
        return {"reference": memory_reference.reference_info(cfg)}

    @router.post("/api/instances/{name}/memory-reference/clear-copies")
    def clear_memory_reference_copies(
        name: str,
        request: Request,
        user: str = Depends(require_login),
        _csrf: None = Depends(require_csrf),
    ):
        """スレッドごとのメモリーの写しをすべて消す（そのスレッドで次にメモリーを使うと、参照元の今の内容で作り直す）。"""
        cfg = _config(name)
        removed = memory_reference.remove_all_sandboxes(cfg)
        audit.append(
            audit_log_path,
            {"instance": name, "actor": user, "remote_addr": client_ip(request), "action": "memory_reference_clear_copies", "count": removed},
        )
        return {"removed": removed, "reference": memory_reference.reference_info(cfg)}

    @router.post("/api/instances/{name}/memories/delete")
    def delete_memories(
        name: str,
        body: MemoriesDeleteBody,
        request: Request,
        user: str = Depends(require_login),
        _csrf: None = Depends(require_csrf),
    ):
        """複数のメモリーをまとめて削除する。1件でも見つからなければ何も削除しない。

        件数に上限は無い（索引の作り直しは所有者ごとに最後の1回だけなので、数千件でも待たされない）。
        """
        root = _memory_root(name)
        if not body.items:
            raise HTTPException(status_code=400, detail=_t("削除するメモリーを選択してください。"))
        return _delete_all(request, user, name, root, _resolve_refs(root, body.items))

    @router.post("/api/instances/{name}/memories/delete-by-type")
    def delete_memories_by_type(
        name: str,
        body: MemoriesDeleteByTypeBody,
        request: Request,
        user: str = Depends(require_login),
        _csrf: None = Depends(require_csrf),
    ):
        """指定した種類のメモリーをすべて削除する（owner で所有者を絞れる。"*" なら全員・共通を含む）。"""
        root = _memory_root(name)
        if body.type not in mem_store.MEMORY_TYPES:
            raise HTTPException(status_code=400, detail=_t("種類が不正です: {0!r}", body.type))
        found = mem_store.all_memories(root, body.type)
        if body.owner != "*":
            scope = _owner_scope(body.owner)
            found = [m for m in found if m.owner == scope]
        not_shown = 0
        if body.expected is not None:
            shown = {(item.name, _owner_scope(item.owner)) for item in body.expected}
            kept = [m for m in found if (m.name, m.owner) in shown]
            not_shown = len(found) - len(kept)
            found = kept
        return {**_delete_all(request, user, name, root, found), "not_shown": not_shown}

    @router.post("/api/instances/{name}/memories/change")
    def change_memories(
        name: str,
        body: MemoriesChangeBody,
        request: Request,
        user: str = Depends(require_login),
        _csrf: None = Depends(require_csrf),
    ):
        """選んだメモリーの種類・公開範囲・「システムプロンプトに表示」をまとめて変える（説明・本文はそのまま。変更前はバックアップに残る）。

        公開範囲は共通のメモリーには効かない。private の種類・個人情報の目印に当たるユーザーのメモリーは、
        共有を選んでも個人用のまま（forced_private_items に理由を付けて返す）。
        「システムプロンプトに表示」にしたメモリーは、見えるユーザーの会話でシステムプロンプトに本文が載る
        （公開範囲はそのまま守る。次の会話から）。
        """
        root = _memory_root(name)
        if body.type is None and body.visibility is None and body.in_system_prompt is None:
            raise HTTPException(status_code=400, detail=_t("変更する種類・公開範囲・「システムプロンプトに表示」のどれかを指定してください。"))
        if body.type is not None and body.type not in mem_store.MEMORY_TYPES:
            raise HTTPException(status_code=400, detail=_t("種類が不正です: {0!r}", body.type))
        if body.visibility is not None and body.visibility not in mem_store.VISIBILITIES:
            raise HTTPException(status_code=400, detail=_t("公開範囲が不正です: {0!r}", body.visibility))
        if not body.items:
            raise HTTPException(status_code=400, detail=_t("変更するメモリーを選択してください。"))
        found = _resolve_refs(root, body.items)
        for mem in found:
            _backup(name, mem)
        if body.type is not None or body.visibility is not None:
            result = mem_store.change_memories(
                root, found, memory_type=body.type, visibility=body.visibility, updated_by=_dashboard_editor(user)
            )
        else:
            result = mem_store.BulkResult(tuple(found))
        if body.in_system_prompt is not None and result.done:
            # 種類を変えるとファイルが移るため、書き換えた後のものを探し直してから付け外しする
            # （先に付けると、change_memories が読み込み済みの古い値で書き戻してしまう）。
            current: list[tuple] = []
            missing: list[tuple[str | None, str, str]] = []
            for d in result.done:
                m = mem_store.find_memory(root, d.name, d.owner)
                if m is None:
                    missing.append((d.owner, d.name, "not found"))
                else:
                    current.append((d, m))
            pinned = mem_store.set_in_system_prompt(root, [m for _, m in current], body.in_system_prompt)
            pinned_keys = {(m.owner, m.name) for m in pinned.done}
            if body.type is None and body.visibility is None:
                # 「システムプロンプトに表示」だけの変更なら、付け外しできたものだけを変更したものとして数える
                # （失敗したものを changed と監査ログに入れない）。
                done = tuple(d for d, m in current if (m.owner, m.name) in pinned_keys)
            else:
                done = result.done
            result = mem_store.BulkResult(done, result.failed + tuple(missing) + pinned.failed)
        forced: list[str] = []
        if body.visibility == "shared":
            for m in result.done:
                if m.owner is None:
                    continue
                reasons = _private_reasons(root, m.name, m.owner)
                if reasons:
                    forced.append(f"{m.owner} / {m.name}: {', '.join(reasons)}")
        if result.done:
            audit.append(
                audit_log_path,
                {
                    "instance": name,
                    "actor": user,
                    "remote_addr": client_ip(request),
                    "action": "memory_change",
                    "count": len(result.done),
                    "type": body.type,
                    "visibility": body.visibility,
                    "in_system_prompt": body.in_system_prompt,
                    "memories": [f"{m.owner or _COMMON_BACKUP_DIRNAME}/{m.name}" for m in result.done],
                },
            )
        return {
            "changed": len(result.done),
            "failed": len(result.failed),
            "failed_items": [f"{o or _t('（共通）')} / {n}: {why}" for o, n, why in result.failed],
            "forced_private_items": forced,
        }

    @router.post("/api/instances/{name}/memories/copy")
    def copy_memories(
        name: str,
        body: MemoriesCopyBody,
        request: Request,
        user: str = Depends(require_login),
        _csrf: None = Depends(require_csrf),
    ):
        """選んだメモリーを別のインスタンスへコピーする。

        1件ずつ処理し、コピー先に同じ名前があるものは飛ばし（skipped_items）、コピーできなかったもの
        （コピー元に無い・個人用を別の所有者へ・書き込み失敗等）は理由を付けて failed_items に入れて続ける。
        """
        if body.target_instance == name:
            raise HTTPException(status_code=400, detail=_t("コピー先にはコピー元と別のインスタンスを指定してください。"))
        root = _memory_root(name)
        target_root = _memory_root(body.target_instance)
        targets = list(dict.fromkeys((item.name, _owner_scope(item.owner)) for item in body.items))
        if not targets:
            raise HTTPException(status_code=400, detail=_t("コピーするメモリーを選択してください。"))
        source_policy = mem_store.policy_for(root)
        fixed_owner = None if body.target_owner is None else _owner_scope(body.target_owner)
        copied = 0
        copied_owners: set[str | None] = set()
        skipped: list[str] = []
        failed: list[str] = []
        for memory_name, owner in targets:
            label = f"{owner or _t('（共通）')} / {memory_name}"
            try:
                _validate_name(memory_name)
                mem = mem_store.find_memory(root, memory_name, owner)
                if mem is None:
                    failed.append(_t("{0}: コピー元に見つかりません", label))
                    continue
                dest_owner = mem.owner if body.target_owner is None else fixed_owner
                if dest_owner != mem.owner and mem_store.is_private_to_owner(mem, source_policy):
                    failed.append(_t("{0}: 個人用のメモリーは同じ所有者へしかコピーできません", label))
                    continue
                outcome = mem_store.copy_memory(
                    target_root,
                    mem,
                    owner=dest_owner,
                    copied_by=_dashboard_editor(user),
                    source_policy=source_policy,
                    rebuild=False,
                )
            except HTTPException as exc:
                failed.append(f"{label}: {exc.detail}")
                continue
            except (ValueError, OSError) as exc:
                logger.warning("Memory copy failed (%s -> %s): %s: %s", name, body.target_instance, label, exc)
                failed.append(f"{label}: {exc}")
                continue
            if outcome == "skipped":
                skipped.append(f"{dest_owner or _t('（共通）')} / {mem.name}")
            else:
                copied += 1
                copied_owners.add(dest_owner)
                audit.append(
                    audit_log_path,
                    {
                        "instance": body.target_instance,
                        "actor": user,
                        "remote_addr": client_ip(request),
                        "action": "memory_copy",
                        "memory": mem.name,
                        "memory_owner": dest_owner,
                        "source_instance": name,
                        "source_owner": mem.owner,
                    },
                )
        # 索引はコピー先の所有者ごとに最後に1回だけ作り直す（1件ごとだと数百件で O(n²) になる）。
        for dest in copied_owners:
            mem_store.rebuild_index(target_root, dest)
        return {
            "copied": copied,
            "skipped": len(skipped),
            "failed": len(failed),
            "skipped_items": skipped,
            "failed_items": failed,
        }

    @router.put("/api/instances/{name}/memories/{memory_name}")
    def edit_memory(
        name: str,
        memory_name: str,
        body: MemoryEditBody,
        request: Request,
        owner: str | None = None,
        user: str = Depends(require_login),
        _csrf: None = Depends(require_csrf),
    ):
        root = _memory_root(name)
        scope = _owner_scope(owner)
        m = _find(root, memory_name, scope)
        _validate_fields(body.description, body.type, body.content, body.visibility)
        _backup(name, m)
        try:
            mem_store.edit_memory(
                root,
                memory_name,
                description=body.description,
                memory_type=body.type,
                content=body.content,
                owner=scope,
                visibility=body.visibility,
                updated_by=_dashboard_editor(user),
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        _audit(request, user, name, "memory_update", memory_name, scope)
        return {
            "success": True,
            "visibility": mem_store.find_memory(root, memory_name, scope).visibility,
            "private_reasons": _private_reasons(root, memory_name, scope),
        }

    @router.delete("/api/instances/{name}/memories/{memory_name}")
    def delete_memory(
        name: str,
        memory_name: str,
        request: Request,
        owner: str | None = None,
        user: str = Depends(require_login),
        _csrf: None = Depends(require_csrf),
    ):
        root = _memory_root(name)
        scope = _owner_scope(owner)
        m = _find(root, memory_name, scope)
        _backup(name, m)
        mem_store.delete_memory(root, memory_name, scope)
        _audit(request, user, name, "memory_delete", memory_name, scope)
        return {"success": True}

    return router
