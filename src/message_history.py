"""会話履歴（LangChain のメッセージ列）を扱う共通処理。

src/context_compaction.py（会話履歴の自動要約・圧縮）と src/main_token_guard.py が使う。

- 安全な切断点（未処理の tool_call を含まないスライス境界）の探索
- 直近 AIMessage の total_tokens の取得
- スキル本文（read_skill の結果）の位置の特定
- 要約対象に渡す ToolMessage の切り詰め
"""

from __future__ import annotations

from collections import Counter

from langchain_core.messages import AIMessage, BaseMessage, HumanMessage, ToolMessage

from .memory_recall import is_recall_message
from .skills import skill_content_name

_MARKER_TEMPLATE = "\n...[truncated: {original_len} chars total, first {limit} chars shown]"


def latest_skill_content_indices(messages: list[BaseMessage]) -> dict[str, int]:
    """スキル名ごとに、最後に読まれた read_skill 結果（ToolMessage）の位置を返す。

    read_skill の成功結果は `<skill_content name="...">` で始まる
    （src/skills.py の wrap_skill_content）。エラー応答はこの形式でないため
    対象外になる。

    Returns:
        {スキル名: messages 内のインデックス}。
    """
    latest: dict[str, int] = {}
    for i, m in enumerate(messages):
        if isinstance(m, ToolMessage) and getattr(m, "name", None) == "read_skill":
            name = skill_content_name(m.content)
            if name:
                latest[name] = i
    return latest


def truncate_tool_messages(messages: list[BaseMessage], max_chars: int) -> list[BaseMessage]:
    """ToolMessage の content を先頭 max_chars 文字に切り詰めたコピーを返す。

    要約対象（古い会話）を要約LLMへ渡す前に使う。要約プロンプトのプリフィルが
    長くならないようにするため。ToolMessage は1件も削除しない。

    Args:
        messages: 対象のメッセージ列（書き換えない）。
        max_chars: 残す本文の最大文字数（マーカー文言は含まない）。

    Returns:
        content だけ差し替えたコピーを含むメッセージ列。書き換え不要な
        メッセージは元のオブジェクトをそのまま含む。
    """
    result: list[BaseMessage] = []
    for m in messages:
        if not isinstance(m, ToolMessage) or not isinstance(m.content, str) or len(m.content) <= max_chars:
            result.append(m)
            continue
        marker = _MARKER_TEMPLATE.format(original_len=len(m.content), limit=max_chars)
        result.append(m.model_copy(update={"content": m.content[:max_chars] + marker}))
    return result


def _safe_cut_points(messages: list[BaseMessage]) -> list[int]:
    """`messages[:境界]` が自己完結する（未処理の tool_call を含まない）
    スライス境界を、昇順で列挙する。

    先頭から走査し、結果の返っていない tool_call が無くなった時点の
    **スライス境界 i+1**を候補にする。未処理の呼び出しは id ごとの件数で数える
    （推論サーバーによっては "call_0" や空文字の id を毎回使い回すため、
    これまでに見た id の集合どうしを比べると、2回目以降の呼び出しを
    処理済みと誤認する。対応する AIMessage の無い ToolMessage は無視する）。
    境界を message[i] の直後、つまり i+1 にするのが重要で、安全になった
    直後の message[i] 自身（多くの場合は直前の ToolMessage）を境界に
    そのまま使うと、その ToolMessage だけが `messages[:境界]` から漏れて
    対応する AIMessage.tool_calls だけが残る、という壊れ方をする。

    HumanMessage の位置をそのまま境界にできないのは、analyze_image の画像
    フォローアップ（_with_image_followups）やループガードの nudge が
    ツール往復の途中に HumanMessage を挿入するため。LangGraph は tool_call を
    1件ずつ tools ノードへ渡すので、ToolMessage(a) → HumanMessage(画像) →
    ToolMessage(b) という並びが起こりうる。そこで切ると ToolMessage(b) だけが
    対応する AIMessage を失い、OpenAI 互換 API がエラーを返す。

    Returns:
        昇順のスライス境界。先頭（境界0、何も含まない）は自明に安全なため
        常に含む。
    """
    pending: Counter[str] = Counter()
    points: list[int] = [0]

    for i, m in enumerate(messages):
        # ToolMessage が返ってきた → 対応する tool_call が完了
        if isinstance(m, ToolMessage):
            if pending[m.tool_call_id] > 1:
                pending[m.tool_call_id] -= 1
            else:
                del pending[m.tool_call_id]
        # AIMessage が tool_calls を発行 → 未完了としてマーク
        if isinstance(m, AIMessage) and getattr(m, "tool_calls", None):
            for tc in m.tool_calls:
                pending[tc.get("id") or ""] += 1
        # 現在の位置で未処理の tool_call が無い → message[i] を含めた境界 i+1 が安全
        if not pending:
            points.append(i + 1)
    return points


def _largest_safe_cut_point_upto(safe_points: list[int], limit: int) -> int | None:
    """safe_points のうち limit 以下で最大のものを返す（0 の場合は None）。"""
    cut_index = None
    for boundary in safe_points:
        if boundary > limit:
            break
        cut_index = boundary
    return cut_index if cut_index else None


def find_iteration_cut_index(messages: list[BaseMessage], keep_recent_iterations: int) -> int | None:
    """安全な切断点のうち、末尾から keep_recent_iterations 回目の反復
    （AIMessage）の直前の切断点（スライス境界）を返す。

    src/context_compaction.py の要約対象の切り出しに使う。

    ここでいう「1反復」は ReActループの1周（model.ainvoke 1回＝AIMessage
    1件と、それに対応する ToolMessage 群）を指す。メインエージェントの
    agent→tools 遷移1回、サブエージェント（run_subagent）の1 iteration が
    そのまま単位になる。

    数える対象を AIMessage にするのが要点:

    - HumanMessage の個数（＝ユーザーターン数）では数えられない。
      analyze_image の画像フォローアップや各種 nudge（ループガード、
      token_guard のソフト警告、幻覚リトライ）が HumanMessage として
      履歴に積まれるため、「ユーザーが何回発話したか」とはずれる。
      注入が増えるほどカウントが汚染され、保持範囲が意図せず広がって
      圧縮が効かなくなる。
    - 安全な切断点の個数でも数えられない。SystemMessage や注入
      HumanMessage の位置でも（未処理の tool_call が無いため）境界は
      立つので、1反復あたり1〜2個と履歴の中身次第でぶれる。

    一方、切断位置そのものは必ず安全な切断点（_safe_cut_points）から選ぶ
    ため、1回の AIMessage が並列発行した複数 tool_calls に対応する
    ToolMessage 群が「一部だけ保持・一部だけ要約」に分断されることは
    ない（同じ反復は丸ごと同じ側に入る）。

    Args:
        messages: 現在の会話履歴全体。
        keep_recent_iterations: 丸ごと保持する直近の反復数。0 以下を渡すと
            「全反復を古い側にしてよい」という意味になり、末尾の安全な
            切断点を返す（要約対象そのものを切り詰める用途で使う）。

    Returns:
        `messages[:戻り値]` が古い側、それ以降が直近側になる境界値。
        古い側が空になる・安全な境界が無い場合は None。
    """
    safe_points = _safe_cut_points(messages)
    ai_indices = [i for i, m in enumerate(messages) if isinstance(m, AIMessage)]
    target_idx = len(ai_indices) - keep_recent_iterations  # 古い側に入れてよい最後の反復の次
    if target_idx < 0:
        # 反復数そのものが keep_recent_iterations に満たない
        # （＝全反復が保持対象）。切るものが無い。
        return None
    # target_idx == len(ai_indices) は keep_recent_iterations <= 0 のケース。
    # ai_indices の範囲外になるため、境界をメッセージ列の末尾扱いにする。
    target_ai_index = ai_indices[target_idx] if target_idx < len(ai_indices) else len(messages)
    return _largest_safe_cut_point_upto(safe_points, target_ai_index)


def find_last_user_message_cut_index(messages: list[BaseMessage]) -> int | None:
    """末尾の HumanMessage 以降を必ず直近側へ残すための、安全な切断点を返す。

    src/context_compaction.py が要約対象の上限として使う。圧縮は永続履歴を
    要約で置き換える恒久的な操作のため、反復数だけで切ると直近のユーザー
    発話そのものが原文のまま残らない（要約LLMの書きぶり次第で指示内容が
    薄まる）ことがありうる。その下限として使う。

    注入 HumanMessage（画像フォローアップ・各種 nudge）と本来のユーザー
    発話は区別できないため、ここでは区別しない。注入が末尾に来ている場合は
    保護範囲が狭まるだけで、壊れる方向には働かない。

    ただし、ターンの途中で会話へ入れたユーザーの追加指示（src/user_injection.py）は
    境界にしない。境界にすると保護の起点が追加指示へ移り、そのターンの依頼文そのものが
    要約に飲まれてしまう（追加指示は依頼文より後ろにあるので、依頼文を境界にすれば
    追加指示も原文のまま残る）。最終回答の後に残っていて新しいユーザー発話として入れた
    もの（USER_TURN_KWARG の目印付き）は、通常のユーザー発話と同じく境界にする。

    Returns:
        末尾の HumanMessage の位置以下で最大の安全な切断点。HumanMessage が
        無い、または境界が0にしかならない場合は None。
    """
    from .llm.dialect import USER_TURN_KWARG
    from .user_injection import is_injection_message

    last_human_index = None
    for i, m in enumerate(messages):
        if isinstance(m, HumanMessage):
            if is_injection_message(m) and not m.additional_kwargs.get(USER_TURN_KWARG):
                continue
            last_human_index = i
    if last_human_index is None:
        return None
    return _largest_safe_cut_point_upto(_safe_cut_points(messages), last_human_index)


def last_ai_total_tokens(messages: list[BaseMessage]) -> int | None:
    """直近の AIMessage の usage_metadata から total_tokens を取り出す。

    src/main_token_guard.py と src/context_compaction.py の閾値判定で共有する。

    Args:
        messages: 会話履歴。末尾から最初に見つかった AIMessage を見る。

    Returns:
        total_tokens。AIMessage が無い、または usage_metadata を取得できない
        （config.ini [llm].track_token_usage=false 等）場合は None。
    """
    for message in reversed(messages):
        # ターンの始めの自動メモリー検索（src/memory_recall.py）が足した AIMessage はモデルの応答ではなく
        # usage_metadata を持たない。これを直近とみなすと、ターンの最初の呼び出しで閾値判定が飛ばされる。
        if not isinstance(message, AIMessage) or is_recall_message(message):
            continue
        usage = getattr(message, "usage_metadata", None)
        if not isinstance(usage, dict):
            return None
        total = usage.get("total_tokens")
        return int(total) if total else None
    return None
