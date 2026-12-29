#!/usr/bin/env python3
"""
Antigravity 当前会话导出工具

从当前会话的本地 transcript JSONL 日志解析对话内容，
生成结构化的 Markdown 文件到当前工作目录。
兼容 Antigravity 2.0 App、Antigravity IDE 与 Antigravity CLI (agy)。
"""

from __future__ import annotations

import argparse
import ctypes
import json
import logging
import os
import platform
import re
import subprocess
import sys
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

logging.basicConfig(
    level=logging.INFO,
    format="%(levelname)s: %(message)s",
    stream=sys.stderr,
)
logger = logging.getLogger("export-md")

# NOTE: 匹配系统注入到用户输入中的核心请求块，过滤元数据与模型切换提示
USER_REQUEST_PATTERN = re.compile(
    r"<USER_REQUEST>\s*(.*?)\s*</USER_REQUEST>",
    re.DOTALL,
)
INVALID_FILENAME_CHARS = re.compile(r'[<>:"/\\|?*\x00-\x1f]')
EXPORT_CMD_PATTERN = re.compile(r"^\s*/export-md(?::export-md)?\b", re.IGNORECASE)

# NOTE: 不同客户端（App / CLI / IDE）存放会话日志的根目录名称不同，按常见顺序探测
PRODUCT_DATA_DIRS = ("antigravity", "antigravity-cli", "antigravity-ide")


@dataclass
class ConversationMessage:
    """单条渲染后的对话消息结构"""

    role: str
    content: str
    timestamp: str = ""
    thinking: str = ""
    tool_calls: list[dict[str, Any]] = field(default_factory=list)


def format_local_time(iso_str: str | None) -> str:
    """
    将 UTC ISO8601 时间字符串转换为本地易读时间格式
    """
    if not iso_str:
        return ""
    try:
        normalized = iso_str.replace("Z", "+00:00")
        dt = datetime.fromisoformat(normalized)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone().strftime("%Y-%m-%d %H:%M:%S")
    except ValueError:
        return iso_str


def sanitize_filename(name: str, max_length: int = 60) -> str:
    """
    清理文件名中的非法字符并限制最大长度
    """
    cleaned = INVALID_FILENAME_CHARS.sub("-", name)
    cleaned = re.sub(r"\s+", " ", cleaned).strip(" .-_")
    if len(cleaned) > max_length:
        cleaned = cleaned[:max_length].rstrip(" .-_")
    return cleaned


def fetch_conversation_title(conversation_id: str) -> str:
    """
    通过本地 Language Server 的 ConversationService 获取会话标题
    若服务不可达或未配置环境变量，则静默返回空字符串由调用方降级处理
    """
    ls_address = os.getenv("ANTIGRAVITY_LS_ADDRESS", "").strip()
    csrf_token = os.getenv("ANTIGRAVITY_CSRF_TOKEN", "").strip()
    if not ls_address or not csrf_token:
        return ""

    url = f"http://{ls_address}/product.v1.ConversationService/GetConversation"
    payload = json.dumps({"conversationId": conversation_id}).encode("utf-8")
    req = urllib.request.Request(
        url=url,
        data=payload,
        method="POST",
        headers={
            "Content-Type": "application/json",
            "Connect-Protocol-Version": "1",
            "x-antigravity-csrf-token": csrf_token,
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=3) as resp:
            data = json.loads(resp.read().decode("utf-8"))
        annotations = data.get("annotations") or {}
        state = data.get("state") or {}
        title = (annotations.get("title") or state.get("summary") or "").strip()
        return title
    except (urllib.error.URLError, TimeoutError, json.JSONDecodeError, OSError) as exc:
        logger.debug("Unable to fetch conversation metadata: %s", exc)
        return ""


def resolve_transcript_path(
    conversation_id: str,
    explicit_transcript_path: str | None = None,
) -> Path:
    """
    解析指定会话的 transcript 日志路径，优先使用未截断的 transcript_full.jsonl。
    支持 Hook 传入的精确路径以及 App / CLI / IDE 三个客户端目录的自动探测。
    """
    if explicit_transcript_path:
        given = Path(explicit_transcript_path)
        full_sibling = given.parent / "transcript_full.jsonl"
        if full_sibling.is_file():
            return full_sibling
        if given.is_file():
            return given

    gemini_root = Path.home() / ".gemini"
    searched: list[Path] = []
    for product_dir in PRODUCT_DATA_DIRS:
        logs_dir = gemini_root / product_dir / "brain" / conversation_id / ".system_generated" / "logs"
        searched.append(logs_dir)
        full_path = logs_dir / "transcript_full.jsonl"
        if full_path.is_file():
            return full_path
        compact_path = logs_dir / "transcript.jsonl"
        if compact_path.is_file():
            return compact_path

    searched_text = ", ".join(str(p) for p in searched)
    raise FileNotFoundError(
        f"Transcript file not found for conversation '{conversation_id}'. Searched: {searched_text}"
    )


def extract_user_text(raw_content: str) -> str:
    """
    提取纯净的用户提问文本，剥离系统附加的元数据标签
    """
    match = USER_REQUEST_PATTERN.search(raw_content)
    if match:
        return match.group(1).strip()
    return raw_content.strip()


def parse_transcript(
    transcript_path: Path,
    include_tools: bool = False,
    include_thinking: bool = False,
) -> list[ConversationMessage]:
    """
    解析 transcript JSONL 文件，提取用户提问与助手回复序列
    """
    raw_entries: list[dict[str, Any]] = []
    with transcript_path.open("r", encoding="utf-8") as file_obj:
        for line_number, line in enumerate(file_obj, start=1):
            stripped = line.strip()
            if not stripped:
                continue
            try:
                raw_entries.append(json.loads(stripped))
            except json.JSONDecodeError as exc:
                logger.warning("Skipping malformed JSONL line %d: %s", line_number, exc)

    messages: list[ConversationMessage] = []
    for entry in raw_entries:
        source = entry.get("source")
        entry_type = entry.get("type")
        created_at = format_local_time(entry.get("created_at"))

        if source == "USER_EXPLICIT" and entry_type == "USER_INPUT":
            raw_content = str(entry.get("content") or "")
            user_text = extract_user_text(raw_content)
            if not user_text:
                continue
            messages.append(
                ConversationMessage(
                    role="user",
                    content=user_text,
                    timestamp=created_at,
                )
            )
            continue

        if source == "MODEL" and entry_type == "PLANNER_RESPONSE":
            content = str(entry.get("content") or "").strip()
            thinking = str(entry.get("thinking") or "").strip() if include_thinking else ""
            tool_calls = entry.get("tool_calls") or []
            if not include_tools:
                tool_calls = []

            if not content and not thinking and not tool_calls:
                continue

            # NOTE: 同一轮助手回复中可能包含多次工具调用步骤，合并连续的助手消息以保持阅读连贯
            if messages and messages[-1].role == "assistant":
                prev = messages[-1]
                if thinking:
                    prev.thinking = f"{prev.thinking}\n\n{thinking}".strip()
                if tool_calls:
                    prev.tool_calls.extend(tool_calls)
                if content:
                    prev.content = f"{prev.content}\n\n{content}".strip()
                if created_at:
                    prev.timestamp = created_at
            else:
                messages.append(
                    ConversationMessage(
                        role="assistant",
                        content=content,
                        timestamp=created_at,
                        thinking=thinking,
                        tool_calls=list(tool_calls),
                    )
                )

    # NOTE: 过滤掉末尾触发本次导出的 /Export-md 指令本身，避免污染导出结果
    while messages and messages[-1].role == "user" and EXPORT_CMD_PATTERN.match(messages[-1].content):
        messages.pop()

    # 若触发 /Export-md 后助手已产生中间思考/工具调用但尚未最终回复，也从尾部剔除当前触发轮
    if len(messages) >= 2 and messages[-1].role == "assistant" and not messages[-1].content:
        if messages[-2].role == "user" and EXPORT_CMD_PATTERN.match(messages[-2].content):
            messages.pop()
            messages.pop()

    return messages


def render_markdown(
    title: str,
    conversation_id: str,
    messages: list[ConversationMessage],
) -> str:
    """
    将解析后的消息列表渲染为结构化 Markdown 文本
    """
    export_time = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    lines: list[str] = [
        f"# {title}",
        "",
        f"- **会话 ID**: `{conversation_id}`",
        f"- **导出时间**: {export_time}",
        f"- **消息条数**: {len(messages)}",
        "",
        "---",
        "",
    ]

    for msg in messages:
        time_suffix = f" <sub>({msg.timestamp})</sub>" if msg.timestamp else ""
        if msg.role == "user":
            lines.append(f"## 👤 User{time_suffix}")
            lines.append("")
            lines.append(msg.content)
            lines.append("")
            lines.append("---")
            lines.append("")
        else:
            lines.append(f"## 🤖 Assistant{time_suffix}")
            lines.append("")
            if msg.thinking:
                lines.append("<details>")
                lines.append("<summary>💭 思考过程</summary>")
                lines.append("")
                lines.append(msg.thinking)
                lines.append("")
                lines.append("</details>")
                lines.append("")
            if msg.tool_calls:
                lines.append("<details>")
                lines.append(f"<summary>🔧 工具调用 ({len(msg.tool_calls)})</summary>")
                lines.append("")
                for call in msg.tool_calls:
                    tool_name = call.get("name", "unknown")
                    args = call.get("args") or {}
                    lines.append(f"- `{tool_name}`: `{json.dumps(args, ensure_ascii=False)}`")
                lines.append("")
                lines.append("</details>")
                lines.append("")
            if msg.content:
                lines.append(msg.content)
                lines.append("")
            lines.append("---")
            lines.append("")

    return "\n".join(lines).rstrip() + "\n"


def copy_to_clipboard_windows(text: str) -> bool:
    """
    在 Windows 上直接通过 Win32 CF_UNICODETEXT 写入系统剪贴板，避免中文编码乱码
    """
    cf_unicode_text = 13
    gmem_moveable = 0x0002

    user32 = ctypes.windll.user32
    kernel32 = ctypes.windll.kernel32

    kernel32.GlobalAlloc.argtypes = [ctypes.c_uint, ctypes.c_size_t]
    kernel32.GlobalAlloc.restype = ctypes.c_void_p
    kernel32.GlobalLock.argtypes = [ctypes.c_void_p]
    kernel32.GlobalLock.restype = ctypes.c_void_p
    kernel32.GlobalUnlock.argtypes = [ctypes.c_void_p]
    kernel32.GlobalUnlock.restype = ctypes.c_bool
    kernel32.GlobalFree.argtypes = [ctypes.c_void_p]
    kernel32.GlobalFree.restype = ctypes.c_void_p

    user32.OpenClipboard.argtypes = [ctypes.c_void_p]
    user32.OpenClipboard.restype = ctypes.c_bool
    user32.EmptyClipboard.argtypes = []
    user32.EmptyClipboard.restype = ctypes.c_bool
    user32.SetClipboardData.argtypes = [ctypes.c_uint, ctypes.c_void_p]
    user32.SetClipboardData.restype = ctypes.c_void_p
    user32.CloseClipboard.argtypes = []
    user32.CloseClipboard.restype = ctypes.c_bool

    encoded = text.encode("utf-16-le") + b"\x00\x00"
    h_mem = kernel32.GlobalAlloc(gmem_moveable, len(encoded))
    if not h_mem:
        return False

    ptr = kernel32.GlobalLock(h_mem)
    if not ptr:
        kernel32.GlobalFree(h_mem)
        return False

    ctypes.memmove(ptr, encoded, len(encoded))
    kernel32.GlobalUnlock(h_mem)

    if not user32.OpenClipboard(None):
        kernel32.GlobalFree(h_mem)
        return False

    try:
        user32.EmptyClipboard()
        result = user32.SetClipboardData(cf_unicode_text, h_mem)
        if not result:
            kernel32.GlobalFree(h_mem)
            return False
        # NOTE: SetClipboardData 成功后内存所有权移交系统，禁止再次 GlobalFree
        return True
    finally:
        user32.CloseClipboard()


def copy_to_clipboard(text: str, file_path: Path) -> bool:
    """
    跨平台将 Markdown 文本复制到系统剪贴板
    """
    system_name = platform.system()
    if system_name == "Windows":
        try:
            if copy_to_clipboard_windows(text):
                return True
        except OSError as exc:
            logger.debug("Win32 clipboard copy failed, falling back to PowerShell: %s", exc)
        try:
            subprocess.run(
                [
                    "powershell",
                    "-NoProfile",
                    "-Command",
                    f"Get-Content -Raw -Encoding UTF8 -LiteralPath '{file_path}' | Set-Clipboard",
                ],
                check=True,
                capture_output=True,
            )
            return True
        except (subprocess.SubprocessError, OSError) as exc:
            logger.warning("PowerShell clipboard fallback failed: %s", exc)
            return False

    if system_name == "Darwin":
        try:
            subprocess.run(["pbcopy"], input=text.encode("utf-8"), check=True)
            return True
        except (subprocess.SubprocessError, OSError) as exc:
            logger.warning("pbcopy failed: %s", exc)
            return False

    for cmd in (["xclip", "-selection", "clipboard"], ["xsel", "--clipboard", "--input"]):
        try:
            subprocess.run(cmd, input=text.encode("utf-8"), check=True)
            return True
        except (subprocess.SubprocessError, OSError):
            continue

    return False


def resolve_output_path(
    output_arg: str | None,
    title: str,
    cwd: Path,
) -> Path:
    """
    决定最终导出的 Markdown 文件路径，确保位于目标工作目录且以 .md 结尾。
    同一会话再次导出时直接覆盖更新同名文件，避免产生大量带时间戳的重复副本。
    """
    if output_arg:
        raw_path = Path(output_arg)
        if raw_path.suffix.lower() != ".md":
            raw_path = raw_path.with_suffix(".md")
        return raw_path if raw_path.is_absolute() else (cwd / raw_path)

    safe_title = sanitize_filename(title)
    timestamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    base_name = safe_title if safe_title else f"conversation-{timestamp}"
    return cwd / f"{base_name}.md"


def export_conversation(
    conversation_id: str,
    cwd: str | Path,
    output: str | None = None,
    transcript_path: str | None = None,
    include_tools: bool = False,
    include_thinking: bool = False,
    copy_clipboard: bool = False,
) -> dict[str, Any]:
    """
    执行完整的会话导出流程，供 CLI 与 PreInvocation Hook 共同复用
    """
    resolved_transcript = resolve_transcript_path(
        conversation_id=conversation_id,
        explicit_transcript_path=transcript_path,
    )
    messages = parse_transcript(
        transcript_path=resolved_transcript,
        include_tools=include_tools,
        include_thinking=include_thinking,
    )

    title = fetch_conversation_title(conversation_id)
    if not title:
        first_user = next((m.content for m in messages if m.role == "user"), "")
        first_line = first_user.splitlines()[0].strip() if first_user else ""
        title = first_line[:50] if first_line else f"Antigravity 会话 {conversation_id[:8]}"

    markdown_content = render_markdown(
        title=title,
        conversation_id=conversation_id,
        messages=messages,
    )

    output_dir = Path(cwd).resolve()
    output_path = resolve_output_path(output, title, output_dir)
    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_text(markdown_content, encoding="utf-8")

    copied = False
    if copy_clipboard:
        copied = copy_to_clipboard(markdown_content, output_path)

    return {
        "title": title,
        "conversation_id": conversation_id,
        "output_path": str(output_path),
        "messages_exported": len(messages),
        "clipboard_copied": copied,
        "source_transcript": str(resolved_transcript),
    }


def parse_args(argv: list[str]) -> argparse.Namespace:
    """
    解析命令行参数
    """
    parser = argparse.ArgumentParser(
        description="Export the current Antigravity conversation to Markdown."
    )
    parser.add_argument(
        "output",
        nargs="?",
        default=None,
        help="Optional output markdown filename (relative to current directory).",
    )
    parser.add_argument(
        "--conversation-id",
        default=os.getenv("ANTIGRAVITY_CONVERSATION_ID", "").strip(),
        help="Target conversation ID (defaults to ANTIGRAVITY_CONVERSATION_ID).",
    )
    parser.add_argument(
        "--transcript-path",
        default=None,
        help="Explicit path to transcript.jsonl or transcript_full.jsonl.",
    )
    parser.add_argument(
        "--cwd",
        default=os.getcwd(),
        help="Target output directory (defaults to current working directory).",
    )
    parser.add_argument(
        "--include-tools",
        action="store_true",
        help="Include tool call records inside collapsible <details> blocks.",
    )
    parser.add_argument(
        "--include-thinking",
        action="store_true",
        help="Include model thinking blocks inside collapsible <details> blocks.",
    )
    parser.add_argument(
        "--clipboard",
        action="store_true",
        help="Copy the exported Markdown to the system clipboard.",
    )
    parser.add_argument(
        "--no-clipboard",
        action="store_true",
        help="Deprecated compatibility flag (clipboard copy is disabled by default).",
    )
    return parser.parse_args(argv)


def main(argv: list[str]) -> int:
    """
    脚本主入口
    """
    args = parse_args(argv)
    if not args.conversation_id:
        logger.error("Missing conversation ID. Ensure ANTIGRAVITY_CONVERSATION_ID is set.")
        return 1

    try:
        result = export_conversation(
            conversation_id=args.conversation_id,
            cwd=args.cwd,
            output=args.output,
            transcript_path=args.transcript_path,
            include_tools=args.include_tools,
            include_thinking=args.include_thinking,
            copy_clipboard=args.clipboard and not args.no_clipboard,
        )
    except FileNotFoundError as exc:
        logger.error("%s", exc)
        return 1

    sys.stdout.write(json.dumps(result, ensure_ascii=False, indent=2) + "\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
