from __future__ import annotations

from dataclasses import dataclass
import re
from typing import Any

import requests

from .models import NotificationMessage


CHANNEL_WECOM = "wecom"
CHANNEL_SERVERCHAN = "serverchan"
CHANNEL_MESSAGE_PUSHER = "message_pusher"

ALL_CHANNELS = (
    CHANNEL_WECOM,
    CHANNEL_SERVERCHAN,
    CHANNEL_MESSAGE_PUSHER,
)

CHANNEL_LABELS = {
    CHANNEL_WECOM: "企业微信",
    CHANNEL_SERVERCHAN: "Server酱",
    CHANNEL_MESSAGE_PUSHER: "message-pusher",
}

CHANNEL_ENABLE_KEY_MAP = {
    CHANNEL_WECOM: "NOTIFY_WECOM_ENABLED",
    CHANNEL_SERVERCHAN: "NOTIFY_SERVERCHAN_ENABLED",
    CHANNEL_MESSAGE_PUSHER: "NOTIFY_MESSAGE_PUSHER_ENABLED",
}

CHANNEL_REQUIRED_CONFIG_MAP = {
    CHANNEL_WECOM: ("NOTIFY_WECOM_WEBHOOK_URL",),
    CHANNEL_SERVERCHAN: ("NOTIFY_SERVERCHAN_SENDKEY",),
    CHANNEL_MESSAGE_PUSHER: (
        "NOTIFY_MESSAGE_PUSHER_SERVER",
        "NOTIFY_MESSAGE_PUSHER_USERNAME",
        "NOTIFY_MESSAGE_PUSHER_TOKEN",
    ),
}


def _as_bool(value: Any) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return value != 0
    return str(value or "").strip().lower() in ("true", "1", "on", "yes")


def iter_enabled_channel_ids(config: dict[str, Any] | None) -> list[str]:
    normalized = dict(config or {})
    result = []
    for channel_id in ALL_CHANNELS:
        if _as_bool(normalized.get(CHANNEL_ENABLE_KEY_MAP[channel_id], False)):
            result.append(channel_id)
    return result


def validate_channel_config_fields(channel_id: str, config: dict[str, Any] | None) -> list[str]:
    normalized = dict(config or {})
    missing = []
    for key in CHANNEL_REQUIRED_CONFIG_MAP.get(channel_id, ()):
        if not str(normalized.get(key) or "").strip():
            missing.append(key)
    return missing


class NotificationSendError(RuntimeError):
    pass


@dataclass
class Notifier:
    channel_id: str
    label: str

    def validate_config(self, config: dict[str, Any]) -> list[str]:
        return validate_channel_config_fields(self.channel_id, config)

    def send(self, message: NotificationMessage, config: dict[str, Any]) -> None:
        raise NotImplementedError

    @staticmethod
    def _raise_for_http_error(response) -> None:
        try:
            response.raise_for_status()
        except requests.RequestException as exc:
            raise NotificationSendError(str(exc)) from exc


class WeComNotifier(Notifier):
    def __init__(self) -> None:
        super().__init__(channel_id=CHANNEL_WECOM, label=CHANNEL_LABELS[CHANNEL_WECOM])

    def send(self, message: NotificationMessage, config: dict[str, Any]) -> None:
        webhook = str(config.get("NOTIFY_WECOM_WEBHOOK_URL") or "").strip()
        payload = {
            "msgtype": "markdown",
            "markdown": {
                "content": message.markdown,
            },
        }
        try:
            response = requests.post(webhook, json=payload, timeout=10)
            self._raise_for_http_error(response)
            data = response.json()
            if int(data.get("errcode", -1)) == 0:
                return
            raise NotificationSendError(str(data.get("errmsg") or "企业微信 Markdown 推送失败"))
        except NotificationSendError:
            raise
        except Exception as original_exc:
            fallback_text = f"{message.title}\n{message.summary}"
            fallback = {
                "msgtype": "text",
                "text": {
                    "content": fallback_text,
                },
            }
            try:
                response = requests.post(webhook, json=fallback, timeout=10)
                self._raise_for_http_error(response)
                data = response.json()
                if int(data.get("errcode", -1)) != 0:
                    raise NotificationSendError(str(data.get("errmsg") or "企业微信推送失败")) from original_exc
            except NotificationSendError:
                raise
            except Exception as fallback_exc:
                raise NotificationSendError(f"企业微信推送失败(含回退): {fallback_exc}") from original_exc


_SERVERCHAN_MAX_KEY_RE = re.compile(r"\Ascx-([1-9][0-9]{0,19})-(.+)\Z")
_SERVERCHAN_SC3_KEY_RE = re.compile(r"\Asctp([0-9]+)t")


def build_serverchan_send_url(sendkey: Any) -> str:
    """根据 Server酱 SendKey 路由到对应的推送端点。

    支持：
    - Server酱 Max：`scx-<uid>-<token>` -> `https://<uid>.max.ft07.com/<sendkey>.send`（严格区分大小写）
    - Server酱³：`sctp<uid>t...` -> `https://<uid>.push.ft07.com/send/<sendkey>.send`
    - Server酱 Turbo（及其他兼容 key）：`https://sctapi.ftqq.com/<sendkey>.send`
    """
    key = str(sendkey or "").strip()
    if not key:
        raise NotificationSendError("Server酱 SendKey 不能为空")

    if key.startswith("scx-"):
        match = _SERVERCHAN_MAX_KEY_RE.fullmatch(key)
        if not match:
            raise NotificationSendError("Server酱 Max SendKey 格式无效，请检查后重试")
        uid = match.group(1)
        return f"https://{uid}.max.ft07.com/{key}.send"

    if key.startswith("sctp"):
        match = _SERVERCHAN_SC3_KEY_RE.match(key)
        if not match:
            raise NotificationSendError("Server酱³ SendKey 格式无效，请检查后重试")
        uid = match.group(1)
        return f"https://{uid}.push.ft07.com/send/{key}.send"

    return f"https://sctapi.ftqq.com/{key}.send"


class ServerChanNotifier(Notifier):
    def __init__(self) -> None:
        super().__init__(channel_id=CHANNEL_SERVERCHAN, label=CHANNEL_LABELS[CHANNEL_SERVERCHAN])

    def send(self, message: NotificationMessage, config: dict[str, Any]) -> None:
        url = build_serverchan_send_url(config.get("NOTIFY_SERVERCHAN_SENDKEY"))
        try:
            response = requests.post(
                url,
                data={
                    "title": message.title,
                    "desp": message.markdown,
                },
                timeout=10,
            )
            response.raise_for_status()
        except requests.HTTPError as exc:
            status_code = exc.response.status_code if exc.response is not None else "unknown"
            raise NotificationSendError(f"Server酱推送失败，HTTP 状态码: {status_code}") from None
        except requests.RequestException as exc:
            raise NotificationSendError(f"Server酱网络请求失败: {type(exc).__name__}") from None

        try:
            data = response.json()
        except ValueError:
            raise NotificationSendError("Server酱响应解析失败") from None

        raw_code = data.get("code") if isinstance(data, dict) else None
        try:
            code = int(raw_code) if raw_code is not None else -1
        except (TypeError, ValueError):
            code = -1
        if code != 0:
            err_message = data.get("message") if isinstance(data, dict) else None
            raise NotificationSendError(str(err_message or "Server酱推送失败"))


class MessagePusherNotifier(Notifier):
    def __init__(self) -> None:
        super().__init__(channel_id=CHANNEL_MESSAGE_PUSHER, label=CHANNEL_LABELS[CHANNEL_MESSAGE_PUSHER])

    def send(self, message: NotificationMessage, config: dict[str, Any]) -> None:
        server = str(config.get("NOTIFY_MESSAGE_PUSHER_SERVER") or "").strip().rstrip("/")
        username = str(config.get("NOTIFY_MESSAGE_PUSHER_USERNAME") or "").strip()
        token = str(config.get("NOTIFY_MESSAGE_PUSHER_TOKEN") or "").strip()
        channel = str(config.get("NOTIFY_MESSAGE_PUSHER_CHANNEL") or "").strip()
        payload = {
            "title": message.title,
            "description": message.summary,
            "content": message.markdown,
            "token": token,
        }
        if channel:
            payload["channel"] = channel
        response = requests.post(
            f"{server}/push/{username}",
            json=payload,
            timeout=10,
        )
        self._raise_for_http_error(response)
        data = response.json()
        if not bool(data.get("success")):
            raise NotificationSendError(str(data.get("message") or "message-pusher 推送失败"))


def build_notifier_registry() -> dict[str, Notifier]:
    return {
        CHANNEL_WECOM: WeComNotifier(),
        CHANNEL_SERVERCHAN: ServerChanNotifier(),
        CHANNEL_MESSAGE_PUSHER: MessagePusherNotifier(),
    }
