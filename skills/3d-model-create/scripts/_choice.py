"""写真から作る前に、CAD とメッシュのどちらにするかを利用者が選んだかを確かめる。

手順書に「先に聞く」と書くだけでは、小さいモデルは自分で決めて作り始めることがあるので、スクリプトでも止める。
"""

from __future__ import annotations

import os
import re

_CAD, _MESH = re.compile(r"(?<![a-z])cad(?![a-z])|キャド", re.I), re.compile(r"(?<![a-z])mesh|メッシュ", re.I)
_STEP, _STL = re.compile(r"(?<![A-Za-z])STEP(?![A-Za-z])|\.(?:step|stp)\b"), re.compile(r"(?<![a-z])stl(?![a-z])", re.I)
_ANY = re.compile(r"任せ|まかせ|どちらでも|どっちでも|両方|おすすめ|either|both|whichever|up to you|you (?:decide|choose)|recommend", re.I)

ASK = (
    "Nothing was made: the user has not chosen between CAD and a mesh yet. Do not choose for the user. "
    "If you are a sub-agent, stop here and return this message to the main agent. The main agent calls ask_user_choice, in the language of the user, "
    'with the question "Which do you want?" and these 2 choices: "Mesh (STL): the shape and colors as in the photos" and '
    '"CAD (STEP): built from measured dimensions, can be edited in CAD software, no colors". Then run the command again'
)


def _answers(line: str) -> list[str]:
    """質問フォームの答え（「- 質問: 答え」）は、答えの方を後に見る。答えが空の行は、選ばなかったものなので見ない。"""
    form = re.match(r"- (.+)[:：](.*)$", line)
    if form is None:
        return [line]
    return [line, form[2]] if form[2].strip() else []


def chosen(text: str) -> str | None:
    """利用者が書いた文（1 発言 1 行以上、古い順）から分かる選択。"cad"・"mesh"・"any"（どちらでもよい）、まだなら None。

    いちばん新しい言及を採る。1 行に両方が出てくるもの（「CAD かメッシュか確認して」など）は、選んだことにしない。
    """
    for line in reversed([part for line in text.splitlines() for part in _answers(line)]):
        for cad, mesh in ((_CAD, _MESH), (_STEP, _STL)):
            a, b = bool(cad.search(line)), bool(mesh.search(line))
            if a != b:
                return "cad" if a else "mesh"
            if a and b:
                break
        if _ANY.search(line):
            return "any"
    return None


def require(kind: str) -> None:
    """kind（"cad" か "mesh"）で作ってよいか。Locohane の外など、利用者の発言が分からないときは確かめない。"""
    text = os.environ.get("AGENT_USER_TEXT")
    if text is None:
        return
    got = chosen(text)
    if got is None:
        raise ValueError(ASK)
    if got not in (kind, "any"):
        raise ValueError(
            "the user chose CAD: make a STEP file (--output must end with .step), not a mesh" if got == "cad"
            else "the user chose a mesh: run create_from_images.py, not a CAD script"
        )
