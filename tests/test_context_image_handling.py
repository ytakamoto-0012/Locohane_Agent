"""画像付きメッセージ（analyze_image の画像フォローアップ）のコンテキスト削減の回帰テスト。

2026-10-01、006 レシピ画像ケースで発覚:
- 要約・thread note 強制書き出しの入力テキスト化で base64 画像をそのまま str() し、
  1回のリクエストが1000万トークン規模になってコンテキスト長超過で必ず失敗していた。
  画像は元画像の参照（`@N 絶対パス`）に置き換える。
"""

from langchain_core.messages import HumanMessage
from langchain_openai.chat_models.base import _convert_message_to_dict

from src.context_compaction import _messages_to_text
from src.images import IMAGE_REFS_KEY, image_followup_message

_DATA_URL = "data:image/jpeg;base64," + "A" * 100_000


def test_messages_to_text_replaces_images_with_refs() -> None:
    text = _messages_to_text(
        [
            HumanMessage(
                content=[
                    {"type": "text", "text": "説明"},
                    {"type": "image_url", "image_url": {"url": _DATA_URL}},
                    {"type": "image_url", "image_url": {"url": _DATA_URL}},
                ],
                additional_kwargs={IMAGE_REFS_KEY: [r"@3 C:\img\a.jpg", r"C:\img\b.jpg"]},
            ),
            # 参照を持たない古い履歴の画像
            HumanMessage(content=[{"type": "image_url", "image_url": {"url": _DATA_URL}}]),
        ]
    )

    assert "base64" not in text
    assert "説明" in text
    assert r"[image: @3 C:\img\a.jpg]" in text and r"[image: C:\img\b.jpg]" in text
    assert "[image]" in text


def test_image_followup_carries_ref_but_does_not_send_it_to_llm() -> None:
    message = image_followup_message({"image_url": _DATA_URL, "ref": r"@3 C:\img\a.jpg"})

    assert message.additional_kwargs[IMAGE_REFS_KEY] == [r"@3 C:\img\a.jpg"]
    # 参照は要約用のメタデータで、LLMへのリクエストには含めない
    assert "a.jpg" not in str(_convert_message_to_dict(message))
