#!/usr/bin/env python3
"""Capture macOS or Windows screens and stream VLM answers locally."""

from __future__ import annotations

import argparse
import csv
import io
import ipaddress
import json
import os
import platform
import secrets
import socket
import subprocess
import sys
import threading
import time
import uuid
import webbrowser
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlparse

import qrcode

from vlm_client import (
    API_KEY_ENV,
    BASE_URL_ENV,
    DEFAULT_MAX_TOKENS,
    DEFAULT_PROMPT,
    stream_completion,
)

APP_DIR = Path(__file__).resolve().parent
INDEX_FILE = APP_DIR / "screen_solver.html"
LOG_DIR = APP_DIR / "log"
ACCESS_KEY_FILE = APP_DIR / ".access_key"
DEFAULT_PORT = 48721
DEFAULT_WORKERS = 4
LEFT_DOUBLE_CLICK_INTERVAL = 0.3
LEFT_DOUBLE_CLICK_DISTANCE = 32
MODELS_FILE = APP_DIR / "models.json"
MODELS_ENV = "VLM_MODELS"
RECOMMENDED_MODELS_ENV = "VLM_RECOMMENDED_MODELS"
DEFAULT_MODEL_ENV = "VLM_DEFAULT_MODEL"
CROP_TOP_PX = 90
CROP_RIGHT_PX = 420
CROP_BOTTOM_PX = 150
TRIGGER_MODES = {
    "right_click": "鼠标右键单击",
    "left_double_click": "鼠标左键 0.3 秒内近距离双击",
    "paused": "暂停服务（不接收新截屏）",
}
PAUSED_MODE = "paused"

def load_model_config() -> tuple[tuple[str, ...], str, tuple[str, ...]]:
    """Read the model list from models.json or environment variables.

    Model names are deployment specific, so they are never hardcoded here.
    """
    models: list[str] = []
    recommended: list[str] = []
    default_model = ""

    if MODELS_FILE.is_file():
        config = json.loads(MODELS_FILE.read_text(encoding="utf-8"))
        models = [str(item) for item in config.get("models", [])]
        recommended = [str(item) for item in config.get("recommended_models", [])]
        default_model = str(config.get("default_model", ""))

    if not models:
        models = [item.strip() for item in os.getenv(MODELS_ENV, "").split(",") if item.strip()]
    if not recommended:
        recommended = [
            item.strip() for item in os.getenv(RECOMMENDED_MODELS_ENV, "").split(",") if item.strip()
        ]
    if not default_model:
        default_model = os.getenv(DEFAULT_MODEL_ENV, "").strip()

    if not models:
        raise ValueError(
            f"缺少模型列表：请复制 models.example.json 为 models.json，或设置环境变量 {MODELS_ENV}"
        )
    if default_model and default_model not in models:
        raise ValueError(f"默认模型不在可选列表中：{default_model}")
    return tuple(models), default_model or models[0], tuple(item for item in recommended if item in models)


class SharedState:
    def __init__(
        self,
        available_models: tuple[str, ...],
        default_model: str,
        recommended_models: tuple[str, ...] = (),
    ) -> None:
        self.condition = threading.Condition()
        self.version = 0
        self.tasks: dict[int, dict[str, Any]] = {}
        self.next_task_id = 1
        self.capture_lock = threading.Lock()
        self.available_models = available_models
        self.recommended_models = recommended_models
        self.selected_model = default_model
        self.selected_model_b = available_models[1] if len(available_models) > 1 else default_model
        self.dual_mode = False
        self.trigger_mode = "right_click"
        self.crop_margins = {
            "top": CROP_TOP_PX,
            "right": CROP_RIGHT_PX,
            "bottom": CROP_BOTTOM_PX,
            "left": 0,
        }

    def set_crop_margins(self, margins: dict[str, int]) -> bool:
        with self.condition:
            for key in ("top", "right", "bottom", "left"):
                if key in margins and isinstance(margins[key], int):
                    self.crop_margins[key] = max(0, margins[key])
            self._notify()
            return True

    def set_selected_model(self, model: str) -> bool:
        with self.condition:
            if model not in self.available_models:
                return False
            self.selected_model = model
            self._notify()
            return True

    def set_selected_model_b(self, model: str) -> bool:
        with self.condition:
            if model not in self.available_models:
                return False
            self.selected_model_b = model
            self._notify()
            return True

    def set_dual_mode(self, enabled: bool) -> bool:
        with self.condition:
            self.dual_mode = bool(enabled)
            self._notify()
            return True

    def set_trigger_mode(self, mode: str) -> bool:
        with self.condition:
            if mode not in TRIGGER_MODES:
                return False
            self.trigger_mode = mode
            self._notify()
            return True

    def create_task(self, model: str | None = None, pair_id: int | None = None) -> int:
        with self.condition:
            task_id = self.next_task_id
            self.next_task_id += 1
            now = time.time()
            self.tasks[task_id] = {
                "id": task_id,
                "model": model or self.selected_model,
                "attempt": 1,
                "status": "capturing",
                "message": "正在截取整个屏幕",
                "answer": "",
                "error": "",
                "image": None,
                "image_path": "",
                "pair_id": pair_id,
                "requested_at": now,
                "completed_at": None,
                "duration_seconds": None,
                "updated_at": now,
                "_cancel_event": threading.Event(),
                "_future": None,
            }
            self._notify()
            return task_id

    def update_task(self, task_id: int, **changes: Any) -> None:
        with self.condition:
            task = self.tasks[task_id]
            task.update(changes)
            task["updated_at"] = time.time()
            self._notify()

    def append_answer(self, task_id: int, text: str) -> None:
        with self.condition:
            task = self.tasks[task_id]
            task["answer"] += text
            task["updated_at"] = time.time()
            self._notify()

    def finish_task(self, task_id: int, status: str, message: str, error: str = "") -> bool:
        with self.condition:
            task = self.tasks[task_id]
            if task["status"] in {"complete", "error", "cancelled"}:
                return False
            completed_at = time.time()
            task.update(
                status=status,
                message=message,
                error=error,
                completed_at=completed_at,
                duration_seconds=round(completed_at - task["requested_at"], 3),
                updated_at=completed_at,
            )
            self._notify()
            return True

    def retry_task(self, task_id: int) -> bool:
        with self.condition:
            task = self.tasks.get(task_id)
            if task is None or task["status"] not in {"complete", "error", "cancelled"}:
                return False
            image_path = task.get("image_path")
            if not image_path or not Path(image_path).is_file():
                return False
            task["attempt"] += 1
            task["status"] = "queued"
            task["message"] = "重新请求中，请稍等"
            task["answer"] = ""
            task["error"] = ""
            task["requested_at"] = time.time()
            task["completed_at"] = None
            task["duration_seconds"] = None
            task["_cancel_event"] = threading.Event()
            task["_future"] = None
            task["updated_at"] = time.time()
            self._notify()
            return True

    def attach_future(self, task_id: int, future: Any) -> None:
        with self.condition:
            task = self.tasks[task_id]
            task["_future"] = future
            if task["_cancel_event"].is_set():
                future.cancel()

    def cancel_task(self, task_id: int) -> bool:
        with self.condition:
            task = self.tasks.get(task_id)
            if task is None or task["status"] in {"complete", "error", "cancelled"}:
                return False
            task["_cancel_event"].set()
            future = task.get("_future")
            if future is not None:
                future.cancel()
            task.update(
                status="cancelled",
                message="已停止，不再请求模型",
                completed_at=time.time(),
                duration_seconds=round(time.time() - task["requested_at"], 3),
                updated_at=time.time(),
            )
            self._notify()
            return True

    def get_task(self, task_id: int) -> dict[str, Any] | None:
        with self.condition:
            return self.tasks.get(task_id)

    def snapshot(self) -> dict[str, Any]:
        with self.condition:
            tasks = []
            for task_id in sorted(self.tasks):
                task = self.tasks[task_id]
                tasks.append(
                    {
                        key: value
                        for key, value in task.items()
                        if key not in {"image", "_cancel_event", "_future"}
                    }
                    | {"has_image": task["image"] is not None}
                )
            active_count = sum(
                task["status"] not in {"complete", "error", "cancelled"}
                for task in self.tasks.values()
            )
            if self.trigger_mode == PAUSED_MODE:
                message = "服务已暂停，不接收新截屏" if not active_count else "服务已暂停，进行中的题目继续"
            else:
                message = "等待鼠标右键单击" if not active_count else "正在解题中，请稍等"
            return {
                "version": self.version,
                "message": message,
                "active_count": active_count,
                "available_models": list(self.available_models),
                "recommended_models": list(self.recommended_models),
                "selected_model": self.selected_model,
                "selected_model_b": self.selected_model_b,
                "dual_mode": self.dual_mode,
                "trigger_modes": TRIGGER_MODES,
                "selected_trigger_mode": self.trigger_mode,
                "crop_margins": self.crop_margins,
                "tasks": tasks,
            }

    def wait_for_update(self, version: int, timeout: float = 15.0) -> dict[str, Any]:
        with self.condition:
            self.condition.wait_for(lambda: self.version != version, timeout=timeout)
            return self.snapshot()

    def _notify(self) -> None:
        self.version += 1
        self.condition.notify_all()


class RequestLogger:
    def __init__(self) -> None:
        started = datetime.now().strftime("%Y%m%d_%H%M%S_%f")
        self.session_dir = LOG_DIR / started
        self.images_dir = self.session_dir / "images"
        self.answers_dir = self.session_dir / "answers"
        self.images_dir.mkdir(parents=True, exist_ok=False)
        self.answers_dir.mkdir(parents=True, exist_ok=False)
        self.csv_path = self.session_dir / "requests.csv"
        self.lock = threading.Lock()
        with self.csv_path.open("w", encoding="utf-8-sig", newline="") as file:
            csv.writer(file).writerow(
                [
                    "task_id",
                    "attempt",
                    "request_time",
                    "completed_time",
                    "duration_seconds",
                    "status",
                    "model",
                    "image_path",
                    "image_link",
                    "answer_path",
                    "answer_link",
                    "folder_link",
                    "error",
                    "answer",
                ]
            )

    def image_path(self, task_id: int) -> Path:
        timestamp = datetime.now().strftime("%H%M%S_%f")
        return self.images_dir / f"task_{task_id:04d}_{timestamp}.png"

    @staticmethod
    def _hyperlink(target: Path | None, label: str) -> str:
        if target is None:
            return ""
        return f'=HYPERLINK("{target.resolve().as_uri()}","{label}")'

    @staticmethod
    def _safe_text(value: Any) -> str:
        text = "" if value is None else str(value)
        return f" {text}" if text[:1] in {"=", "+", "-", "@"} else text

    def _write_answer_file(self, task: dict[str, Any]) -> Path:
        path = self.answers_dir / f"task_{task['id']:04d}_attempt{task['attempt']}.txt"
        lines = [
            f"任务编号：第{task['id']}题",
            f"请求次数：第{task['attempt']}次",
            f"使用模型：{task['model']}",
            f"任务状态：{task['status']}",
            f"耗时秒数：{task['duration_seconds']}",
            f"裁剪后截图：{task['image_path']}",
            "",
        ]
        if task["error"]:
            lines += ["错误信息：", task["error"], ""]
        lines += ["模型回答：", task["answer"] or "（无内容）", ""]
        path.write_text("\n".join(lines), encoding="utf-8")
        return path

    def write(self, task: dict[str, Any]) -> None:
        requested_at = datetime.fromtimestamp(task["requested_at"]).isoformat(timespec="milliseconds")
        completed_at = datetime.fromtimestamp(task["completed_at"]).isoformat(timespec="milliseconds")
        image_file = Path(task["image_path"]) if task["image_path"] else None
        answer_file = self._write_answer_file(task)
        image_path = task["image_path"]
        try:
            image_path = str(Path(image_path).relative_to(APP_DIR)) if image_path else ""
        except ValueError:
            pass
        try:
            answer_path = str(answer_file.relative_to(APP_DIR))
        except ValueError:
            answer_path = str(answer_file)
        row = [
            task["id"],
            task["attempt"],
            requested_at,
            completed_at,
            task["duration_seconds"],
            task["status"],
            task["model"],
            image_path,
            self._hyperlink(image_file, "打开截图"),
            str(answer_path),
            self._hyperlink(answer_file, "打开解答"),
            self._hyperlink(self.session_dir, "打开目录"),
            self._safe_text(task["error"]),
            self._safe_text(task["answer"]),
        ]
        with self.lock:
            with self.csv_path.open("a", encoding="utf-8-sig", newline="") as file:
                csv.writer(file).writerow(row)


def capture_full_screen(output_path: Path) -> None:
    """Capture every display without showing a selection UI."""
    if sys.platform == "darwin":
        result = subprocess.run(
            ["/usr/sbin/screencapture", "-x", "-t", "png", str(output_path)],
            capture_output=True,
            text=True,
            timeout=20,
            check=False,
        )
        if result.returncode != 0:
            detail = result.stderr.strip() or "系统未生成截图"
            raise RuntimeError(f"截屏失败：{detail}")
    elif sys.platform == "win32":
        try:
            from PIL import ImageGrab
        except ImportError as error:
            raise RuntimeError("Windows 截屏需要 Pillow，请先安装 requirements.txt") from error
        try:
            image = ImageGrab.grab(all_screens=True)
            image.save(output_path, format="PNG")
        except Exception as error:
            raise RuntimeError(f"Windows 截屏失败：{error}") from error
    else:
        raise RuntimeError(f"当前系统暂不支持自动截屏：{platform.system() or sys.platform}")

    if not output_path.is_file() or output_path.stat().st_size == 0:
        raise RuntimeError("截屏失败：图片内容为空")


def crop_screenshot(image_path: Path, margins: dict[str, int]) -> Path:
    """按预设裁掉图片顶部、右侧、底部、左侧的像素，返回裁剪后新图片的路径。"""
    try:
        from PIL import Image
    except ImportError as error:
        raise RuntimeError("图片裁剪需要 Pillow，请先安装 requirements.txt") from error

    top = margins.get("top", 0)
    right_margin = margins.get("right", 0)
    bottom_margin = margins.get("bottom", 0)
    left = margins.get("left", 0)

    cropped_path = image_path.with_name(f"{image_path.stem}_cropped{image_path.suffix}")
    with Image.open(image_path) as image:
        width, height = image.size
        right = width - right_margin
        bottom = height - bottom_margin
        if right <= left or bottom <= top:
            raise RuntimeError(
                f"截图尺寸 {width}x{height} 过小，无法按设定裁剪"
                f"（上 {top}、右 {right_margin}、下 {bottom_margin}、左 {left}）"
            )
        cropped = image.crop((left, top, right, bottom))
        cropped.save(cropped_path, format="PNG")
    return cropped_path


class ScreenSolver:
    def __init__(
        self,
        state: SharedState,
        logger: RequestLogger,
        api_key: str,
        base_url: str,
        max_tokens: int,
        workers: int,
    ) -> None:
        self.state = state
        self.logger = logger
        self.api_key = api_key
        self.base_url = base_url
        self.max_tokens = max_tokens
        self.executor = ThreadPoolExecutor(max_workers=workers, thread_name_prefix="vlm-solver")

    def trigger(self) -> int | None:
        if self.state.trigger_mode == PAUSED_MODE:
            return None
        if not self.state.dual_mode:
            task_id = self.state.create_task()
            threading.Thread(target=self._capture, args=([task_id],), daemon=True).start()
            return task_id

        with self.state.condition:
            pair_id = self.state.next_task_id
        task_a = self.state.create_task(pair_id=pair_id)
        task_b = self.state.create_task(self.state.selected_model_b, pair_id=pair_id)
        threading.Thread(target=self._capture, args=([task_a, task_b],), daemon=True).start()
        return task_a

    def _capture(self, task_ids: list[int]) -> None:
        screenshot_path = self.logger.image_path(task_ids[0])
        try:
            for task_id in task_ids:
                task = self.state.get_task(task_id)
                if task is None or task["_cancel_event"].is_set():
                    return
            with self.state.capture_lock:
                capture_full_screen(screenshot_path)
            for task_id in task_ids:
                task = self.state.get_task(task_id)
                if task is None or task["_cancel_event"].is_set():
                    return
            image = screenshot_path.read_bytes()
            if not image:
                raise RuntimeError("截屏失败：图片内容为空")
            with self.state.condition:
                current_margins = self.state.crop_margins.copy()
            cropped_path = crop_screenshot(screenshot_path, current_margins)
            cropped_image = cropped_path.read_bytes()
            for task_id in task_ids:
                self.state.update_task(
                    task_id,
                    status="queued",
                    message="截图成功，等待模型处理",
                    image=cropped_image,
                    image_path=str(cropped_path),
                )
            for task_id in task_ids:
                future = self.executor.submit(self._solve, task_id, cropped_path)
                self.state.attach_future(task_id, future)
        except Exception as error:
            for task_id in task_ids:
                self._finish(task_id, "error", "截屏失败", str(error))

    def _solve(self, task_id: int, screenshot_path: Path) -> None:
        try:
            task = self.state.get_task(task_id)
            if task is None:
                raise RuntimeError("任务不存在")
            model = task["model"]
            cancel_event = task["_cancel_event"]
            if cancel_event.is_set():
                return
            self.state.update_task(task_id, status="solving", message="正在解题中，请稍等")
            received_text = False
            for chunk in stream_completion(
                prompt=DEFAULT_PROMPT,
                image_path=screenshot_path,
                api_key=self.api_key,
                model=model,
                base_url=self.base_url,
                max_tokens=self.max_tokens,
                timeout=180.0,
                session_id=str(uuid.uuid4()),
                cancel_event=cancel_event,
            ):
                received_text = True
                self.state.append_answer(task_id, chunk)
            if not received_text:
                raise RuntimeError("模型没有返回文字内容")
            self._finish(task_id, "complete", "解题完成")
        except Exception as error:
            self._finish(task_id, "error", "处理失败", str(error))

    def retry(self, task_id: int) -> bool:
        if not self.state.retry_task(task_id):
            return False
        task = self.state.get_task(task_id)
        if task is None:
            return False
        future = self.executor.submit(self._solve, task_id, Path(task["image_path"]))
        self.state.attach_future(task_id, future)
        return True

    def cancel(self, task_id: int) -> bool:
        cancelled = self.state.cancel_task(task_id)
        if cancelled:
            task = self.state.get_task(task_id)
            if task is not None:
                self.logger.write(task)
        return cancelled

    def _finish(self, task_id: int, status: str, message: str, error: str = "") -> None:
        changed = self.state.finish_task(task_id, status, message, error)
        task = self.state.get_task(task_id)
        if changed and task is not None:
            self.logger.write(task)

    def shutdown(self) -> None:
        self.executor.shutdown(wait=False)


class MouseTriggerListener:
    def __init__(self, solver: ScreenSolver) -> None:
        self.solver = solver
        self.listener: Any = None
        self.last_left_press: tuple[float, int, int] | None = None

    def start(self) -> None:
        from pynput import mouse

        def on_click(x: int, y: int, button: Any, pressed: bool) -> None:
            if not pressed:
                return
            mode = self.solver.state.trigger_mode
            if mode == PAUSED_MODE:
                return
            if mode == "right_click" and button == mouse.Button.right:
                self.solver.trigger()
                return
            if mode != "left_double_click" or button != mouse.Button.left:
                return
            now = time.monotonic()
            previous = self.last_left_press
            if previous is not None:
                previous_time, previous_x, previous_y = previous
                close_enough = (x - previous_x) ** 2 + (y - previous_y) ** 2 <= LEFT_DOUBLE_CLICK_DISTANCE ** 2
                if now - previous_time <= LEFT_DOUBLE_CLICK_INTERVAL and close_enough:
                    self.solver.trigger()
                    self.last_left_press = None
                    return
            self.last_left_press = (now, x, y)

        self.listener = mouse.Listener(on_click=on_click)
        self.listener.start()

    def stop(self) -> None:
        if self.listener is not None:
            self.listener.stop()


class ScreenSolverHTTPServer(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(
        self,
        address: tuple[str, int],
        state: SharedState,
        solver: ScreenSolver,
        access_key: str,
    ) -> None:
        super().__init__(address, RequestHandler)
        self.state = state
        self.solver = solver
        self.access_key = access_key
        self.qr_image = b""


class RequestHandler(BaseHTTPRequestHandler):
    server: ScreenSolverHTTPServer

    def log_message(self, format_string: str, *args: Any) -> None:
        print(f"[网页] {self.address_string()} - {format_string % args}")

    def _authorized(self) -> bool:
        query = parse_qs(urlparse(self.path).query)
        return secrets.compare_digest(query.get("key", [""])[0], self.server.access_key)

    def _send_bytes(self, body: bytes, content_type: str, status: int = 200) -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.end_headers()
        self.wfile.write(body)

    def _send_json(self, payload: dict[str, Any], status: int = 200) -> None:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self._send_bytes(body, "application/json; charset=utf-8", status)

    def _reject_unauthorized(self) -> None:
        self._send_json({"error": "访问密钥无效"}, HTTPStatus.FORBIDDEN)

    def _is_local_client(self) -> bool:
        try:
            return ipaddress.ip_address(self.client_address[0]).is_loopback
        except ValueError:
            return False

    def do_GET(self) -> None:
        if not self._authorized():
            self._reject_unauthorized()
            return

        path = urlparse(self.path).path
        if path == "/":
            try:
                body = INDEX_FILE.read_bytes()
            except OSError as error:
                self._send_json({"error": f"页面读取失败: {error}"}, 500)
                return
            self._send_bytes(body, "text/html; charset=utf-8")
        elif path == "/api/state":
            self._send_json(self.server.state.snapshot())
        elif path == "/api/screenshot":
            query = parse_qs(urlparse(self.path).query)
            try:
                task_id = int(query.get("task", [""])[0])
            except ValueError:
                self._send_json({"error": "缺少有效的任务编号"}, HTTPStatus.BAD_REQUEST)
                return
            task = self.server.state.get_task(task_id)
            image = task.get("image") if task else None
            if image is None and task and task.get("image_path"):
                try:
                    image = Path(task["image_path"]).read_bytes()
                except OSError:
                    image = None
            if image is None:
                self._send_json({"error": "任务截图不存在"}, HTTPStatus.NOT_FOUND)
            else:
                self._send_bytes(image, "image/png")
        elif path == "/api/mobile-qr":
            self._send_bytes(self.server.qr_image, "image/png")
        elif path == "/api/events":
            self._send_events()
        else:
            self._send_json({"error": "路径不存在"}, HTTPStatus.NOT_FOUND)

    def do_POST(self) -> None:
        if not self._authorized():
            self._reject_unauthorized()
            return

        path = urlparse(self.path).path
        if path.startswith("/api/task/") and path.endswith("/retry"):
            try:
                task_id = int(path.split("/")[3])
            except (IndexError, ValueError):
                self._send_json({"error": "任务编号无效"}, HTTPStatus.BAD_REQUEST)
                return
            if not self.server.solver.retry(task_id):
                self._send_json({"error": "任务正在处理、截图不存在或任务不可重试"}, HTTPStatus.CONFLICT)
                return
            self._send_json({"retried": True, "task_id": task_id}, HTTPStatus.ACCEPTED)
            return

        if path.startswith("/api/task/") and path.endswith("/cancel"):
            try:
                task_id = int(path.split("/")[3])
            except (IndexError, ValueError):
                self._send_json({"error": "任务编号无效"}, HTTPStatus.BAD_REQUEST)
                return
            if not self.server.solver.cancel(task_id):
                self._send_json({"error": "任务不存在或已经结束"}, HTTPStatus.CONFLICT)
                return
            self._send_json({"cancelled": True, "task_id": task_id})
            return

        if path == "/api/model":
            try:
                content_length = int(self.headers.get("Content-Length", "0"))
                payload = json.loads(self.rfile.read(content_length) or b"{}")
            except (ValueError, json.JSONDecodeError):
                self._send_json({"error": "请求 JSON 无效"}, HTTPStatus.BAD_REQUEST)
                return
            model = payload.get("model")
            if not isinstance(model, str) or not self.server.state.set_selected_model(model):
                self._send_json({"error": "模型不可用"}, HTTPStatus.BAD_REQUEST)
                return
            self._send_json({"selected_model": model})
            return

        if path == "/api/trigger-mode":
            try:
                content_length = int(self.headers.get("Content-Length", "0"))
                payload = json.loads(self.rfile.read(content_length) or b"{}")
            except (ValueError, json.JSONDecodeError):
                self._send_json({"error": "请求 JSON 无效"}, HTTPStatus.BAD_REQUEST)
                return
            mode = payload.get("mode")
            if not isinstance(mode, str) or not self.server.state.set_trigger_mode(mode):
                self._send_json({"error": "触发模式不可用"}, HTTPStatus.BAD_REQUEST)
                return
            self._send_json({"selected_trigger_mode": mode})
            return

        if path == "/api/model-b":
            try:
                content_length = int(self.headers.get("Content-Length", "0"))
                payload = json.loads(self.rfile.read(content_length) or b"{}")
            except (ValueError, json.JSONDecodeError):
                self._send_json({"error": "请求 JSON 无效"}, HTTPStatus.BAD_REQUEST)
                return
            model = payload.get("model")
            if not isinstance(model, str) or not self.server.state.set_selected_model_b(model):
                self._send_json({"error": "模型不可用"}, HTTPStatus.BAD_REQUEST)
                return
            self._send_json({"selected_model_b": model})
            return

        if path == "/api/dual-mode":
            try:
                content_length = int(self.headers.get("Content-Length", "0"))
                payload = json.loads(self.rfile.read(content_length) or b"{}")
            except (ValueError, json.JSONDecodeError):
                self._send_json({"error": "请求 JSON 无效"}, HTTPStatus.BAD_REQUEST)
                return
            if not isinstance(payload.get("enabled"), bool):
                self._send_json({"error": "缺少 enabled 布尔值"}, HTTPStatus.BAD_REQUEST)
                return
            self.server.state.set_dual_mode(payload["enabled"])
            self._send_json({"dual_mode": self.server.state.dual_mode})
            return

        if path == "/api/crop-margins":
            try:
                content_length = int(self.headers.get("Content-Length", "0"))
                payload = json.loads(self.rfile.read(content_length) or b"{}")
            except (ValueError, json.JSONDecodeError):
                self._send_json({"error": "请求 JSON 无效"}, HTTPStatus.BAD_REQUEST)
                return
            if not isinstance(payload, dict):
                self._send_json({"error": "格式错误"}, HTTPStatus.BAD_REQUEST)
                return
            self.server.state.set_crop_margins(payload)
            self._send_json({"crop_margins": self.server.state.crop_margins})
            return

        if path != "/api/capture": 
            self._send_json({"error": "路径不存在"}, HTTPStatus.NOT_FOUND)
            return
        if not self._is_local_client():
            self._send_json({"error": "截屏只能从电脑本机触发"}, HTTPStatus.FORBIDDEN)
            return

        task_id = self.server.solver.trigger()
        if task_id is None:
            self._send_json({"error": "服务已暂停，不接收新截屏"}, HTTPStatus.LOCKED)
            return
        self._send_json(
            {"accepted": True, "task_id": task_id},
            HTTPStatus.ACCEPTED,
        )

    def _send_events(self) -> None:
        self.send_response(HTTPStatus.OK)
        self.send_header("Content-Type", "text/event-stream; charset=utf-8")
        self.send_header("Cache-Control", "no-cache, no-transform")
        self.send_header("Connection", "keep-alive")
        self.send_header("X-Accel-Buffering", "no")
        self.end_headers()

        version = -1
        try:
            while True:
                snapshot = self.server.state.wait_for_update(version)
                if snapshot["version"] == version:
                    payload = ": keep-alive\n\n"
                else:
                    version = snapshot["version"]
                    data = json.dumps(snapshot, ensure_ascii=False)
                    payload = f"event: state\ndata: {data}\n\n"
                self.wfile.write(payload.encode("utf-8"))
                self.wfile.flush()
        except (BrokenPipeError, ConnectionResetError):
            return


def load_or_create_access_key() -> str:
    try:
        access_key = ACCESS_KEY_FILE.read_text(encoding="ascii").strip()
        if access_key:
            ACCESS_KEY_FILE.chmod(0o600)
            return access_key
    except OSError:
        pass

    access_key = secrets.token_urlsafe(18)
    ACCESS_KEY_FILE.write_text(access_key, encoding="ascii")
    ACCESS_KEY_FILE.chmod(0o600)
    return access_key


def make_qr_code(content: str) -> bytes:
    qr = qrcode.QRCode(
        version=None,
        error_correction=qrcode.constants.ERROR_CORRECT_M,
        box_size=8,
        border=2,
    )
    qr.add_data(content)
    qr.make(fit=True)
    image = qr.make_image(fill_color="black", back_color="white")
    output = io.BytesIO()
    image.save(output, format="PNG")
    return output.getvalue()


def get_lan_ip() -> str:
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        sock.connect(("8.8.8.8", 80))
        return sock.getsockname()[0]
    except OSError:
        try:
            return socket.gethostbyname(socket.gethostname())
        except OSError:
            return "127.0.0.1"
    finally:
        sock.close()


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="AI测评助手：鼠标右键截屏并流式展示结果")
    parser.add_argument("--host", default="0.0.0.0", help="监听地址")
    parser.add_argument(
        "--port",
        type=int,
        default=DEFAULT_PORT,
        help=f"固定监听端口，默认 {DEFAULT_PORT}",
    )
    parser.add_argument(
        "--model",
        default=None,
        help=f"默认模型；未指定时读取 models.json 或环境变量 {DEFAULT_MODEL_ENV}",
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
        help="深度思考与文字输出共享的最大 token 数",
    )
    parser.add_argument(
        "--workers",
        type=int,
        default=DEFAULT_WORKERS,
        help=f"模型并发任务数，默认 {DEFAULT_WORKERS}",
    )
    parser.add_argument(
        "--trigger-mode",
        choices=tuple(TRIGGER_MODES),
        default="right_click",
        help="默认触发方式，网页启动后也可切换",
    )
    parser.add_argument(
        "--no-mouse-trigger",
        action="store_true",
        help="禁用全局鼠标触发",
    )
    parser.add_argument("--no-browser", action="store_true", help="启动时不打开电脑浏览器")
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    api_key = os.getenv(API_KEY_ENV) or os.getenv("API_KEY")
    if not api_key:
        print(f"缺少凭据：请先设置环境变量 {API_KEY_ENV}（推荐）或 API_KEY。")
        return 2
    if not args.base_url:
        print(f"缺少接口地址：请先设置环境变量 {BASE_URL_ENV} 或使用 --base-url。")
        return 2
    if not INDEX_FILE.is_file():
        print(f"缺少网页文件：{INDEX_FILE}")
        return 2

    if args.workers < 1:
        print("模型并发任务数必须大于 0")
        return 2

    try:
        models, default_model, recommended_models = load_model_config()
    except (OSError, ValueError, json.JSONDecodeError) as error:
        print(f"读取模型配置失败：{error}")
        return 2

    selected_model = args.model or default_model
    if selected_model not in models:
        print(f"默认模型不可用：{selected_model}")
        return 2

    state = SharedState(models, selected_model, recommended_models)
    state.set_trigger_mode(args.trigger_mode)
    logger = RequestLogger()
    solver = ScreenSolver(
        state,
        logger,
        api_key,
        args.base_url,
        args.max_tokens,
        args.workers,
    )
    access_key = load_or_create_access_key()
    try:
        server = ScreenSolverHTTPServer((args.host, args.port), state, solver, access_key)
    except OSError as error:
        print(f"固定端口 {args.port} 无法使用：{error}")
        solver.shutdown()
        return 1
    port = server.server_address[1]
    local_url = f"http://127.0.0.1:{port}/?key={access_key}"
    lan_url = f"http://{get_lan_ip()}:{port}/?key={access_key}"
    server.qr_image = make_qr_code(lan_url)

    mouse_trigger: MouseTriggerListener | None = None
    if not args.no_mouse_trigger:
        try:
            mouse_trigger = MouseTriggerListener(solver)
            mouse_trigger.start()
        except ImportError:
            print("缺少 pynput：请运行 python3 -m pip install pynput")
            solver.shutdown()
            server.server_close()
            return 2
        except Exception as error:
            print(f"全局鼠标监听启动失败：{error}")
            solver.shutdown()
            server.server_close()
            return 1

    print("AI测评助手服务已启动")
    print(f"运行平台：{platform.system() or sys.platform}")
    print(f"电脑访问：{local_url}")
    print(f"手机访问：{lan_url}")
    print(f"固定监听端口：{port}")
    print(f"模型并发任务数：{args.workers}")
    print(f"默认模型：{selected_model}")
    print(f"可选模型数：{len(models)}")
    print(f"本次日志：{logger.csv_path}")
    print(f"全局触发：{TRIGGER_MODES[state.trigger_mode]}")
    print("按 Ctrl+C 停止服务")

    if not args.no_browser:
        threading.Timer(0.5, lambda: webbrowser.open(local_url)).start()

    try:
        server.serve_forever(poll_interval=0.25)
    except KeyboardInterrupt:
        print("\n正在停止服务")
    finally:
        if mouse_trigger is not None:
            mouse_trigger.stop()
        solver.shutdown()
        server.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
