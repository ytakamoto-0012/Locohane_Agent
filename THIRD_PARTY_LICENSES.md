# 第三者ライセンス告知 (THIRD_PARTY_LICENSES)

本ファイルは Locohane が実行時に利用する第三者オープンソース
パッケージとそのライセンスの一覧です（tools/gen_licenses.py で自動生成 / 生成日: 2026-12-27）。
対象は requirements.txt の直接依存から到達する実行時の推移的依存集合です。

再生成:

```cmd
call python_env.bat
python tools/gen_licenses.py
```

## ライセンス種別サマリ

| ライセンス種別 | パッケージ数 |
|---|---:|
| MIT | 65 |
| Apache 2.0 | 39 |
| BSD | 39 |
| PSF | 4 |
| MPL 2.0 | 2 |
| LGPL | 1 |
| **合計** | **150** |

> 寛容ライセンス（MIT / Apache 2.0 / BSD / PSF / ISC）、ファイル単位の弱いコピーレフト（MPL 2.0）、
> ライブラリ単位の弱いコピーレフト（LGPL）だけであれば、改変せず依存として利用する
> 限り本ソフトウェアへの組み込み・商用配布が可能です。
> GPL / AGPL は含まれません。
> LGPL: casadi（3D ビューア用の cadquery の依存）。改変せず、pip で入れた別のライブラリとして
> 使う限り商用利用できます。改変して配布する場合や、1 つの実行ファイルへ静的にまとめる場合は LGPL の条項に従ってください。
> 各パッケージを改変する場合は当該ライセンス条項に従ってください。
>
> **改変禁止**: bidict, casadi, certifi, meteorjson, orjson, tqdm、および cadquery-ocp に同梱の OpenCASCADE 本体（LGPL / MPL 2.0）。
> ファイルの書き換え・パッチ・フォーク版への差し替えをせず、LGPL のものは静的にリンクしないこと
> （README_DETAIL.md「依存パッケージ（商用利用可）」の「改変禁止のパッケージ」参照）。

> `cadquery-ocp`（OCP）はラッパー自体は Apache 2.0 ですが、OpenCASCADE Technology（OCCT）の
> ビルド済みライブラリを同梱しており、OCCT は LGPL-2.1 + Open CASCADE Exception です（上の集計では
> パッケージのメタデータどおり Apache 2.0 に数えています）。

> `pypdfium2` はビルド済みPDFiumバイナリに libpng / LibTIFF / FreeType（FTL） / zlib /
> libjpeg-turbo / ICU 等の第三者コードを同梱しており、パッケージの
> `LicenseRef-PdfiumThirdParty` にその全文が含まれます。確認の結果、いずれも寛容
> ライセンスでGPL等の混入はありません。

## パッケージ一覧

| パッケージ | バージョン | ライセンス | URL |
|---|---|---|---|
| aiohappyeyeballs | 2.7.1 | Python Software Foundation License | https://github.com/aio-libs/aiohappyeyeballs |
| aiohttp | 3.14.1 | Apache-2.0 AND MIT | https://github.com/aio-libs/aiohttp |
| aiosignal | 1.4.0 | Apache Software License | https://github.com/aio-libs/aiosignal |
| aiosqlite | 0.22.1 | MIT License |  |
| annotated-doc | 0.0.4 | MIT | https://github.com/fastapi/annotated-doc |
| annotated-types | 0.7.0 | MIT License | https://github.com/annotated-types/annotated-types |
| anyio | 4.14.1 | MIT | https://github.com/agronholm/anyio |
| attrs | 26.1.0 | MIT | https://tidelift.com/subscription/pkg/pypi-attrs?utm_source=pypi-attrs&utm_medium=pypi |
| bidict | 0.23.1 | Mozilla Public License 2.0 (MPL 2.0) | https://github.com/jab/bidict |
| cadquery | 2.8.0 | Apache Software License | https://github.com/CadQuery/cadquery |
| cadquery-ocp | 7.9.3.1.1 | Apache Software License |  |
| cadquery-ocp-proxy | 7.9.3.1.1 | Apache Software License |  |
| casadi | 3.8.2 | GNU Lesser General Public License v3 or later (LGPLv3+) | http://casadi.org |
| certifi | 2026.11.20 | Mozilla Public License 2.0 (MPL 2.0) | https://github.com/certifi/python-certifi |
| charset-normalizer | 3.4.9 | MIT |  |
| click | 8.4.2 | BSD-3-Clause | https://github.com/pallets/click/ |
| colorama | 0.4.6 | BSD License | https://github.com/tartley/colorama |
| contourpy | 1.3.3 | BSD License | https://github.com/contourpy/contourpy |
| cycler | 0.12.1 | BSD License | https://matplotlib.org/cycler/ |
| distro | 1.9.0 | Apache Software License | https://github.com/python-distro/distro |
| et-xmlfile | 2.0.0 | MIT License | https://foss.heptapod.net/openpyxl/et_xmlfile |
| exceptiongroup | 1.3.1 | MIT License | https://github.com/agronholm/exceptiongroup |
| ezdxf | 1.4.5 | MIT License | https://github.com/mozman/ezdxf |
| fastapi | 0.139.0 | MIT | https://github.com/fastapi/fastapi |
| fastmcp | 4.2.11 | Apache-2.0 | https://gofastmcp.com |
| fastmcp-slim | 4.2.11 | Apache-2.0 | https://gofastmcp.com |
| filelock | 4.0.8 | MIT | https://github.com/tox-dev/py-filelock |
| filetype | 1.2.0 | MIT License | https://github.com/h2non/filetype.py |
| flatbuffers | 25.12.19 | Apache Software License | https://google.github.io/flatbuffers/ |
| fonttools | 4.63.0 | MIT | http://github.com/fonttools/fonttools |
| frozenlist | 1.8.0 | Apache-2.0 | https://github.com/aio-libs/frozenlist |
| fsspec | 2026.9.0 | BSD-3-Clause | https://github.com/fsspec/filesystem_spec |
| h11 | 0.16.0 | MIT License | https://github.com/python-hyper/h11 |
| hf-xet | 1.6.0 | Apache-2.0 | https://github.com/huggingface/xet-core |
| httpcore | 1.0.9 | BSD-3-Clause | https://www.encode.io/httpcore/ |
| httpcore2 | 2.13.1 | BSD-3-Clause | https://github.com/pydantic/httpx2 |
| httpx | 0.28.1 | BSD License | https://github.com/encode/httpx |
| httpx2 | 2.13.1 | BSD-3-Clause | https://github.com/pydantic/httpx2 |
| huggingface-hub | 2.1.1 | Apache Software License | https://github.com/huggingface/huggingface_hub |
| idna | 3.18 | BSD-3-Clause | https://github.com/kjd/idna |
| imageio | 2.38.0 | BSD-2-Clause | https://github.com/imageio/imageio |
| jiter | 0.16.0 | MIT | https://github.com/pydantic/jiter/ |
| jmespath | 1.1.0 | MIT License | https://github.com/jmespath/jmespath.py |
| jsonpatch | 1.33 | BSD License | https://github.com/stefankoegl/python-json-patch |
| jsonpointer | 3.1.1 | BSD License | https://github.com/stefankoegl/python-json-pointer |
| jsonschema | 4.26.0 | MIT | https://github.com/python-jsonschema/jsonschema |
| jsonschema-specifications | 2025.9.1 | MIT | https://github.com/python-jsonschema/jsonschema-specifications |
| kiwisolver | 1.5.1 | BSD License | https://github.com/nucleic/kiwi |
| langchain-core | 1.4.9 | MIT License | https://docs.langchain.com/ |
| langchain-openai | 1.3.5 | MIT License | https://docs.langchain.com/oss/python/integrations/providers/openai |
| langchain-protocol | 0.0.18 | MIT License | https://github.com/langchain-ai/agent-protocol/tree/main/streaming |
| langgraph | 1.2.14 | MIT | https://docs.langchain.com/oss/python/langgraph/overview |
| langgraph-checkpoint | 4.3.1 | MIT | https://github.com/langchain-ai/langgraph/tree/main/libs/checkpoint |
| langgraph-checkpoint-sqlite | 3.1.2 | MIT | https://github.com/langchain-ai/langgraph/tree/main/libs/checkpoint-sqlite |
| langgraph-prebuilt | 1.1.0 | MIT | https://github.com/langchain-ai/langgraph/tree/main/libs/prebuilt |
| langgraph-sdk | 0.4.17 | MIT | https://github.com/langchain-ai/langgraph/tree/main/libs/sdk-py |
| langsmith | 0.10.2 | MIT | https://smith.langchain.com/ |
| lazy-loader | 0.6 | BSD-3-Clause | https://scientific-python.org/specs/spec-0001/ |
| llvmlite | 0.50.0 | BSD-2-Clause; Apache-2.0 WITH LLVM-exception (bundled LLVM) | http://llvmlite.readthedocs.io |
| lxml | 6.1.1 | BSD-3-Clause | https://lxml.de/ |
| manifold3d | 4.0.0 | Apache Software License | https://github.com/elalish/manifold |
| markdown-it-py | 4.2.0 | MIT License | https://github.com/executablebooks/markdown-it-py |
| matplotlib | 3.11.2 | Python Software Foundation License | https://matplotlib.org |
| mcp | 2.4.1 | MIT License | https://modelcontextprotocol.io |
| mcp-types | 2.4.1 | MIT License | https://modelcontextprotocol.io |
| mdurl | 0.1.2 | MIT License | https://github.com/executablebooks/mdurl |
| meteorjson | 3.13.0 | MPL-2.0 AND (Apache-2.0 OR MIT) | https://github.com/trailofbits/meteorjson |
| more-itertools | 11.1.0 | MIT | https://github.com/more-itertools/more-itertools |
| msgpack | 1.2.4 | Apache-2.0 | https://msgpack.org/ |
| multidict | 6.7.1 | Apache License 2.0 | https://github.com/aio-libs/multidict |
| multimethod | 1.12 | Apache Software License | https://github.com/coady/multimethod |
| networkx | 3.6.1 | BSD-3-Clause | https://networkx.org/ |
| nlopt | 2.11.0 | MIT License |  |
| numba | 0.68.1 | BSD License | https://numba.pydata.org |
| numpy | 2.3.5 | BSD License | https://numpy.org |
| onnxruntime | 1.31.1 | MIT License | https://onnxruntime.ai |
| openai | 2.54.0 | Apache Software License | https://github.com/openai/openai-python |
| openpyxl | 3.1.5 | MIT License | https://openpyxl.readthedocs.io |
| opentelemetry-api | 1.46.2 | Apache-2.0 | https://github.com/open-telemetry/opentelemetry-python/tree/main/opentelemetry-api |
| orjson | 3.11.9 | MPL-2.0 AND (Apache-2.0 OR MIT) | https://github.com/ijl/orjson |
| ormsgpack | 1.12.2 | Apache-2.0 OR MIT | https://github.com/ormsgpack/ormsgpack |
| packaging | 26.2 | Apache-2.0 OR BSD-2-Clause | https://github.com/pypa/packaging |
| pillow | 13.0.0 | MIT-CMU | https://python-pillow.org |
| platformdirs | 4.11.5 | MIT | https://github.com/tox-dev/platformdirs |
| propcache | 0.5.2 | Apache Software License | https://github.com/aio-libs/propcache |
| protobuf | 7.35.1 | 3-Clause BSD License | https://developers.google.com/protocol-buffers/ |
| pydantic | 2.13.4 | MIT | https://github.com/pydantic/pydantic |
| pydantic-core | 2.46.4 | MIT | https://github.com/pydantic/pydantic |
| pydantic-settings | 2.14.2 | MIT | https://github.com/pydantic/pydantic-settings |
| pygments | 2.20.0 | BSD-2-Clause | https://pygments.org |
| pyjwt | 2.13.0 | MIT | https://github.com/jpadilla/pyjwt |
| pyparsing | 3.3.2 | MIT | https://github.com/pyparsing/pyparsing/ |
| pypdf | 7.2.0 | BSD-3-Clause | https://github.com/py-pdf/pypdf |
| pypdfium2 | 4.30.0 | (Apache-2.0 OR BSD-3-Clause) AND LicenseRef-PdfiumThirdParty | https://github.com/pypdfium2-team/pypdfium2 |
| python-calamine | 0.9.0 | MIT | https://github.com/dimastbk/python-calamine |
| python-dateutil | 2.9.0.post0 | BSD License; Apache Software License | https://github.com/dateutil/dateutil |
| python-docx | 1.2.0 | MIT License | https://github.com/python-openxml/python-docx |
| python-dotenv | 1.2.2 | BSD-3-Clause | https://github.com/theskumar/python-dotenv |
| python-engineio | 4.13.3 | MIT | https://github.com/miguelgrinberg/python-engineio |
| python-multipart | 0.0.32 | Apache-2.0 | https://github.com/Kludex/python-multipart |
| python-pptx | 1.0.2 | MIT License | https://github.com/scanny/python-pptx |
| python-socketio | 5.16.3 | MIT | https://github.com/miguelgrinberg/python-socketio |
| pywin32 | 311 | Python Software Foundation License | https://github.com/mhammond/pywin32 |
| pyyaml | 6.0.3 | MIT License | https://pyyaml.org/ |
| referencing | 0.37.0 | MIT | https://github.com/python-jsonschema/referencing |
| regex | 2026.7.10 | Apache-2.0 AND CNRI-Python | https://github.com/mrabarnett/mrab-regex |
| reportlab | 4.5.1 | BSD License | https://www.reportlab.com/ |
| requests | 2.34.2 | Apache Software License | https://github.com/psf/requests |
| requests-toolbelt | 1.0.0 | Apache Software License | https://toolbelt.readthedocs.io/ |
| rich | 15.0.0 | MIT License | https://github.com/Textualize/rich |
| rpds-py | 2026.6.3 | MIT | https://github.com/crate-py/rpds |
| runtype | 0.5.3 | MIT License | https://github.com/erezsh/runtype |
| scikit-image | 0.26.0 | BSD License | https://scikit-image.org |
| scipy | 1.17.1 | BSD License | https://scipy.org/ |
| simple-websocket | 1.1.0 | MIT License | https://github.com/miguelgrinberg/simple-websocket |
| six | 1.17.0 | MIT License | https://github.com/benjaminp/six |
| sniffio | 1.3.1 | MIT License; Apache Software License | https://github.com/python-trio/sniffio |
| sqlite-vec | 0.1.9 | MIT License, Apache License, Version 2.0 | https://TODO.com |
| sse-starlette | 3.4.5 | BSD-3-Clause | https://github.com/sysid/sse-starlette |
| starlette | 1.3.1 | BSD-3-Clause | https://github.com/Kludex/starlette |
| tenacity | 9.1.4 | Apache Software License | https://github.com/jd/tenacity |
| tifffile | 2026.3.3 | BSD-3-Clause | https://www.cgohlke.com |
| tiktoken | 0.13.0 | MIT License | https://github.com/openai/tiktoken |
| tokenizers | 0.23.3 | Apache Software License | https://github.com/huggingface/tokenizers |
| tomli | 2.4.1 | MIT | https://github.com/hukkin/tomli |
| tqdm | 4.68.4 | MPL-2.0 AND MIT | https://tqdm.github.io |
| trame | 4.0.0 | Apache Software License |  |
| trame-client | 4.1.4 | MIT License |  |
| trame-common | 1.3.0 | Apache Software License |  |
| trame-components | 2.5.0 | Apache Software License |  |
| trame-server | 4.1.2 | Apache Software License |  |
| trame-vtk | 2.11.17 | BSD License |  |
| trame-vuetify | 3.3.0 | MIT License |  |
| trimesh | 5.2.6 | MIT License | https://github.com/mikedh/trimesh |
| truststore | 0.10.5 | MIT | https://github.com/sethmlarson/truststore |
| typing-extensions | 4.16.0 | PSF-2.0 | https://github.com/python/typing_extensions |
| typing-inspection | 0.4.2 | MIT | https://github.com/pydantic/typing-inspection |
| urllib3 | 2.7.0 | MIT |  |
| uuid-utils | 0.17.0 | BSD-3-Clause | https://github.com/aminalaee/uuid-utils |
| uvicorn | 0.51.0 | BSD-3-Clause | https://uvicorn.dev/ |
| vtk | 9.6.2 | BSD License | https://vtk.org |
| watchfiles | 1.2.0 | MIT License | https://github.com/samuelcolvin/watchfiles |
| websockets | 15.0.1 | BSD License | https://github.com/python-websockets/websockets |
| wslink | 2.6.0 | BSD License |  |
| wsproto | 1.3.2 | MIT | https://github.com/python-hyper/wsproto/ |
| xlrd | 2.0.2 | BSD License | http://www.python-excel.org/ |
| xlsxwriter | 3.2.9 | BSD License | https://github.com/jmcnamara/XlsxWriter |
| xxhash | 3.8.1 | BSD-2-Clause | https://github.com/ifduyue/python-xxhash |
| yarl | 1.24.2 | Apache-2.0 | https://github.com/aio-libs/yarl |
| zstandard | 0.25.0 | BSD-3-Clause | https://github.com/indygreg/python-zstandard |
