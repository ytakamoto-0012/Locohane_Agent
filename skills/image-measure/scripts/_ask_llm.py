"""画像を LLM に見せて JSON で答えさせるヘルパー。Locohane 本体の Python（LOCOHANE_PYTHON）で動かす。

接続先・モデルは会話と同じ config.ini の [llm] を使う。位置を答えるだけなので思考は止め、温度を下げる。

入力ファイル（JSON）: [{"image": 画像の絶対パス, "prompt": 文, "schema": JSON Schema（省略すると答えの形を縛らない）}, ...]
標準出力: 1 件ごとに 1 行の JSON {"i": 番号, "text": "..."} または {"i": 番号, "error": "..."}
"""

from __future__ import annotations

import asyncio
import json
import sys
from dataclasses import replace
from pathlib import Path


async def _run(jobs: list[dict]) -> None:
    sys.path.insert(0, str(Path(__file__).resolve().parents[3]))
    from langchain_core.messages import HumanMessage  # noqa: PLC0415

    from src.config import load_config  # noqa: PLC0415
    from src.images import to_data_url  # noqa: PLC0415
    from src.llm import build_model  # noqa: PLC0415

    config = replace(
        load_config(register_memory_policy=False),
        temperature=0.2,
        max_tokens=900,
        reasoning_effort="none",
        enable_thinking=False,
        reasoning_budget=None,
        repeat_penalty=None,
        frequency_penalty=None,
        presence_penalty=None,
        dry_multiplier=None,
    )
    for i, job in enumerate(jobs):
        try:
            model = await build_model(config)
            content = [
                {"type": "image_url", "image_url": {"url": to_data_url(job["image"])}},
                {"type": "text", "text": job["prompt"]},
            ]
            message = [HumanMessage(content=content)]
            try:
                if not (schema := job.get("schema")):
                    response = await model.ainvoke(message)
                else:
                    fmt = {"type": "json_schema", "json_schema": {"name": "answer", "strict": True, "schema": schema}}
                    response = await model.bind(response_format=fmt).ainvoke(message)
            except Exception as e:  # noqa: BLE001
                # 正しい答えを [{"bbox_2d": ...}] のような別の形で返しただけでも、答えごと捨てるサーバーがある。形を縛らずに聞き直す。
                if "JSON Schema" not in str(e):
                    raise
                response = await model.ainvoke(message)
            out = {"i": i, "text": response.content if isinstance(response.content, str) else str(response.content)}
        except Exception as e:  # noqa: BLE001 - 1 件の失敗で残りを止めず、理由を呼び出し元へ返す
            out = {"i": i, "error": f"{type(e).__name__}: {e}"}
        print(json.dumps(out, ensure_ascii=False), flush=True)


if __name__ == "__main__":
    asyncio.run(_run(json.loads(Path(sys.argv[1]).read_text(encoding="utf-8"))))
