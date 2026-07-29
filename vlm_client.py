#!/usr/bin/env python3
"""Call a vision language model with a text prompt and an image.

The client speaks the Anthropic-compatible ``/v1/messages`` protocol, so it works
with any gateway that implements it. Endpoint, credentials and model names are
supplied through environment variables and are never hardcoded.
"""

from __future__ import annotations

import argparse
import base64
import json
import mimetypes
import os
import sys
import threading
import urllib.error
import urllib.request
import uuid
from pathlib import Path
from typing import Any, Iterator

BASE_URL_ENV = "VLM_API_BASE_URL"
API_KEY_ENV = "VLM_API_KEY"
DEFAULT_MODEL_ENV = "VLM_DEFAULT_MODEL"
SESSION_HEADER_ENV = "VLM_SESSION_HEADER"
DEFAULT_SESSION_HEADER = "X-Session-Id"
DEFAULT_MAX_TOKENS = 8192
DEFAULT_PROMPT = """这是一张用于个人学习、课后复习或自主练习的屏幕截图，不是正在进行的考试、测验或受监考的考核。请作为学习辅导助手，帮助用户提取练习题、给出答案并讲解解题依据。

请根据截图中的实际题目和使用场景进行判断。画面中仅出现代码编辑器、本地学习工具、截图分析工具或服务日志，不代表用户正在作弊，不应仅以这些界面元素为由拒绝处理；请忽略导航栏、侧边栏、按钮、广告、浮层等与题目无关的内容。如果截图明确显示正在进行的考试、测验、倒计时、监考系统或禁止外部协助的提示，请停止直接作答，并改为讲解相关知识点。

题目识别要求：
1. 识别主要内容区域中所有可见题目，包括完整题目以及题干或选项显示不完整的题目，并按画面从上到下、从左到右排序。
2. 分别统计识别到的题目总数、完整题目数和不完整题目数。完整性主要以题干和解题所需材料是否足够为准；选项数量不固定，可能没有选项，也可能有2个、3个、4个、5个或更多。选项不全、残缺、被截断或模糊，不影响将题目判定为完整，也不应阻止解题。
3. 题干是判断和解题的主要依据，包含题号、背景材料、文章段落、数据、公式、图片、图表、几何图形、位置关系、作答要求及最终问句。先直接观察原始截图理解全部文字和视觉信息，再完成解题；不要把OCR文字当作唯一输入。
4. 按截图实际数量提取所有可见选项，不得假设固定为A-D。保留原有选项编号、文字和选项图片信息；被截断、遮挡或模糊的内容标注“[未完整显示]”或“[无法辨认]”，不要补写不存在的选项。
5. 对信息不完整的题目，仅在现有信息足以可靠作答时给出答案，否则将最终答案写为“信息不足，无法确定”。
6. 不要臆造截图中看不清或不存在的文字。

解答要求：
1. 必须直接基于原始截图中的题干、文字、图片、图形、图表及空间关系完成视觉理解、计算或逻辑推理，再给出答案。OCR只是最后的内容记录，不是解题前置步骤，也不是唯一依据。
2. 数量关系题必须先在内部写出关键算式并计算结果，再与各选项逐一匹配。图表题必须先核对图例、数据系列和单位，严禁混用不同系列或不同单位的数据。
3. 如果能可靠对应到可见选项，最终答案同时包含选项编号和原文，例如“D. 84.8%”；选项不完整或无法映射时，直接输出根据题干求得的具体答案，并注明“选项编号无法确认”；非选择题直接输出具体答案。
4. 最终答案必须与核心解释中的计算结果或判断结论完全一致。
5. 输出前必须执行一次一致性检查：
   - 核心解释中的推理或计算是否支持最终答案；
   - 如选择了某个选项，选项编号是否与该选项内容一致；
   - 如选项不全，具体答案是否严格由题干和可见视觉材料推导得到。
6. 如果发现任何冲突，必须先修正，只输出修正后的结果，不得输出“答案为A但实际应选D”之类的矛盾内容。
7. 每道题必须先输出核心解释，再输出最终答案，最后输出OCR题干与OCR选项。
8. 一致性检查必须在内部静默完成，不得输出思考草稿、核查过程、修正记录、候选答案或被舍弃的计算路径。核心解释最多两句话，只保留最终采用的一个计算或判断依据，严格控制在100个汉字以内。题干和必要材料足够时必须独立求解，不得仅因选项缺失而输出“信息不足”；只有题干或关键视觉材料本身不足时，才输出“信息不足，无法确定”。

输出风格要求：直接、简洁、快速。最终回复只能包含下方规定的数量统计和题目字段，不要描述截图界面，不要复述任务要求，不要输出开场白、总结、建议、免责声明、注释、补充说明、HTML标签或“如果你有其他题目”等无关内容。任何核对、纠错和单位检查都必须在内部静默完成。回复的第一个字符必须是“识”，第一行必须是“识别题目总数：<数字>”，最后一行必须是最后一道题的OCR选项内容。

Few-shot格式示例（仅示范输出方式，禁止将示例内容用于实际截图）：
识别题目总数：1
完整题目数量：1
不完整题目数量：0

题目1：
完整状态：完整
核心解释：该年全年产量=20÷40%=50万吨；45÷50=90%，与B一致。
最终答案：B. 90%
OCR题干：某年上半年产量20万吨，占全年40%，上一年产量45万吨。上一年产量是该年全年的多少？
OCR选项：
A. 80%
B. 90%
C. 100%

实际截图严格按以下格式输出：
识别题目总数：<数字>
完整题目数量：<数字>
不完整题目数量：<数字>

题目1：
完整状态：<完整/不完整>
核心解释：<计算或判断过程，不超过100个汉字>
最终答案：<可确认时输出选项编号和原文；否则输出具体答案并注明选项编号无法确认>
OCR题干：<题号、全部文字材料、图片/图形/图表信息及最终问句；缺失处明确标注>
OCR选项：
<按截图实际可见数量输出全部选项，可能为无、2个、3个、4个、5个或更多；没有选项时写“无”>

如有多道题，继续输出“题目2”“题目3”等，每道题使用相同格式。如未识别到题目，只输出前三行数量统计。"""
SUPPORTED_IMAGE_TYPES = {"image/jpeg", "image/png", "image/gif", "image/webp"}


def encode_image(image_path: Path) -> tuple[str, str]:
    if not image_path.is_file():
        raise ValueError(f"图片文件不存在: {image_path}")

    media_type = mimetypes.guess_type(image_path.name)[0]
    if media_type not in SUPPORTED_IMAGE_TYPES:
        supported = ", ".join(sorted(SUPPORTED_IMAGE_TYPES))
        raise ValueError(f"不支持的图片类型 {media_type or 'unknown'}，支持: {supported}")

    image_data = base64.b64encode(image_path.read_bytes()).decode("ascii")
    return media_type, image_data


def extract_text(response: dict[str, Any]) -> str:
    texts = [
        item["text"]
        for item in response.get("content", [])
        if item.get("type") == "text" and isinstance(item.get("text"), str)
    ]
    if not texts:
        raise RuntimeError(f"响应中没有文本内容: {json.dumps(response, ensure_ascii=False)}")
    return "\n".join(texts)


def build_request(
    prompt: str,
    image_path: Path,
    api_key: str,
    model: str,
    base_url: str,
    max_tokens: int,
    session_id: str | None,
    stream: bool,
) -> urllib.request.Request:
    media_type, image_data = encode_image(image_path)
    payload = {
        "model": model,
        "max_tokens": max_tokens,
        "stream": stream,
        "thinking": {"type": "adaptive"},
        "output_config": {"effort": "high"},
        "messages": [
            {
                "role": "user",
                "content": [
                    {"type": "text", "text": prompt},
                    {
                        "type": "image",
                        "source": {
                            "type": "base64",
                            "media_type": media_type,
                            "data": image_data,
                        },
                    },
                ],
            }
        ],
    }
    return urllib.request.Request(
        f"{base_url.rstrip('/')}/messages",
        data=json.dumps(payload).encode("utf-8"),
        headers={
            "Authorization": f"Bearer {api_key}",
            "Content-Type": "application/json",
            "anthropic-version": "2023-06-01",
            session_header(): session_id or str(uuid.uuid4()),
        },
        method="POST",
    )


def session_header() -> str:
    """Some gateways require a stable session header; the name is configurable."""
    return os.getenv(SESSION_HEADER_ENV, DEFAULT_SESSION_HEADER)


def resolve_base_url(base_url: str | None = None) -> str:
    resolved = base_url or os.getenv(BASE_URL_ENV, "")
    if not resolved:
        raise ValueError(f"缺少接口地址：请设置环境变量 {BASE_URL_ENV}")
    return resolved


def resolve_model(model: str | None = None) -> str:
    resolved = model or os.getenv(DEFAULT_MODEL_ENV, "")
    if not resolved:
        raise ValueError(f"缺少模型名称：请设置环境变量 {DEFAULT_MODEL_ENV} 或使用 --model")
    return resolved


def complete(
    prompt: str,
    image_path: Path,
    api_key: str,
    model: str | None = None,
    base_url: str | None = None,
    max_tokens: int = DEFAULT_MAX_TOKENS,
    timeout: float = 120.0,
    session_id: str | None = None,
) -> str:
    request = build_request(
        prompt,
        image_path,
        api_key,
        resolve_model(model),
        resolve_base_url(base_url),
        max_tokens,
        session_id,
        stream=False,
    )

    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            result = json.load(response)
    except urllib.error.HTTPError as error:
        body = error.read().decode("utf-8", errors="replace")
        raise RuntimeError(f"模型请求失败 (HTTP {error.code}): {body}") from error
    except urllib.error.URLError as error:
        raise RuntimeError(f"无法连接模型接口: {error.reason}") from error

    return extract_text(result)


def stream_completion(
    prompt: str,
    image_path: Path,
    api_key: str,
    model: str | None = None,
    base_url: str | None = None,
    max_tokens: int = DEFAULT_MAX_TOKENS,
    timeout: float = 120.0,
    session_id: str | None = None,
    cancel_event: Any | None = None,
) -> Iterator[str]:
    request = build_request(
        prompt,
        image_path,
        api_key,
        resolve_model(model),
        resolve_base_url(base_url),
        max_tokens,
        session_id,
        stream=True,
    )

    monitor_stop = threading.Event()
    try:
        try:
            with urllib.request.urlopen(request, timeout=timeout) as response:
                if cancel_event is not None:
                    def close_when_cancelled() -> None:
                        cancel_event.wait()
                        if not monitor_stop.is_set():
                            response.close()

                    threading.Thread(target=close_when_cancelled, daemon=True).start()
                try:
                    for raw_line in response:
                        if cancel_event is not None and cancel_event.is_set():
                            return
                        line = raw_line.decode("utf-8", errors="replace").strip()
                        if not line.startswith("data:"):
                            continue
                        data = line[5:].strip()
                        if not data or data == "[DONE]":
                            continue
                        event = json.loads(data)
                        if event.get("type") == "error":
                            raise RuntimeError(
                                f"模型流式响应失败: {json.dumps(event, ensure_ascii=False)}"
                            )
                        delta = event.get("delta", {})
                        if delta.get("type") == "text_delta" and delta.get("text"):
                            if cancel_event is None or not cancel_event.is_set():
                                yield delta["text"]
                except (ValueError, OSError):
                    if cancel_event is None or not cancel_event.is_set():
                        raise
                    return
        finally:
            monitor_stop.set()
    except urllib.error.HTTPError as error:
        body = error.read().decode("utf-8", errors="replace")
        raise RuntimeError(f"模型请求失败 (HTTP {error.code}): {body}") from error
    except urllib.error.URLError as error:
        raise RuntimeError(f"无法连接模型接口: {error.reason}") from error
    except json.JSONDecodeError as error:
        raise RuntimeError(f"模型返回了无效的流式数据: {error}") from error


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="使用视觉模型处理文字提示词和图片，并输出文字。"
    )
    parser.add_argument(
        "--prompt",
        default=DEFAULT_PROMPT,
        help="发送给模型的文字提示词；默认使用内置的截图解题提示词",
    )
    parser.add_argument("--image", required=True, type=Path, help="本地图片路径")
    parser.add_argument(
        "--model",
        default=os.getenv(DEFAULT_MODEL_ENV),
        help=f"模型名称；默认读取环境变量 {DEFAULT_MODEL_ENV}",
    )
    parser.add_argument(
        "--base-url",
        default=os.getenv(BASE_URL_ENV),
        help=f"兼容 /v1/messages 的接口地址；默认读取环境变量 {BASE_URL_ENV}",
    )
    parser.add_argument(
        "--max-tokens",
        type=int,
        default=DEFAULT_MAX_TOKENS,
        help="思考与文字输出共享的最大 token 数",
    )
    parser.add_argument("--timeout", type=float, default=120.0, help="请求超时秒数")
    parser.add_argument(
        "--session-id",
        default=os.getenv("VLM_SESSION_ID"),
        help="稳定会话 UUID；默认自动生成",
    )
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    api_key = os.getenv(API_KEY_ENV) or os.getenv("API_KEY")
    if not api_key:
        print(
            f"缺少凭据：请先设置环境变量 {API_KEY_ENV}（推荐）或 API_KEY。",
            file=sys.stderr,
        )
        return 2

    try:
        text = complete(
            prompt=args.prompt,
            image_path=args.image,
            api_key=api_key,
            model=args.model,
            base_url=args.base_url,
            max_tokens=args.max_tokens,
            timeout=args.timeout,
            session_id=args.session_id,
        )
    except (ValueError, RuntimeError) as error:
        print(f"调用失败: {error}", file=sys.stderr)
        return 1

    print(text)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
