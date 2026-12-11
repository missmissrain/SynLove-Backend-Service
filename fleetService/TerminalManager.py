"""终端管理业务：验签登记心跳、生成接入文件、持久接收通知并投递服务器现有QQ收件箱。

注册参数config含runtimeDir、keyPath、relay连接、adminToken；通知目标与路径只在服务器私有配置保存。
"""
import json
import time
import re
from pathlib import Path

from terminalConnection.security.DeviceIdentity import DeviceIdentity
from fleetService.DeviceStore import DeviceStore
from fleetService.DeviceRegistry import DeviceRegistry
from terminalConnection.completion.NoticeText import NoticeText
from fleetService.VoiceMailbox import VoiceMailbox
from fleetService.VoicePlaybackRouter import VoicePlaybackRouter
from fleetService.AudioRouteClient import AudioRouteClient


class TerminalManager:
    """管理设备注册与结果交接，不创建微信或QQ消息消费者。"""

    def __init__(self, config, notification_publisher=None):
        """config为服务器私有配置；notification_publisher为Channels持久入队函数。"""
        self.config = config
        self.notification_publisher = notification_publisher
        self.root = Path(config["runtimeDir"])
        self.root.mkdir(parents=True,exist_ok=True)
        self.identity = DeviceIdentity(config["keyPath"])
        self.store = DeviceStore(self.root/"devices.sqlite")
        # 设备清单只由 DeviceRegistry 从仓储提供，禁止生成 devices.json 旁路。
        self.registry = DeviceRegistry(self.store)
        gateway = config.get("voiceGatewayURL")
        self.audio_routes = AudioRouteClient(gateway, config.get("voiceGatewayToken", "")) \
            if config.get("unifiedAudioRouting") is True else None
        router = VoicePlaybackRouter(self.store,
            config.get("voiceRoutingPath") or
            Path(config["keyPath"]).resolve().parent.parent / "config/VoiceRouting.json",
            queue_command=self.queue_command,
            resolver=self.audio_routes.request_route if self.audio_routes else None)
        self.voice = VoiceMailbox(self.root/"voice", gateway=gateway, playback=router.route_audio)

    def close(self):
        """无参数；关闭设备清单库与独立指令库连接。"""
        self.store.close()

    def queue_initiative_text(self, body):
        """body含id/text/expiresAt；仅给已有主人QQ目标写短消息，不接受模型指定收件人。"""
        ident, text, expires = body.get("id"), body.get("text"), body.get("expiresAt")
        if (not isinstance(ident, str) or not re.fullmatch("[a-f0-9]{32}", ident)
                or not isinstance(text, str) or not 1 <= len(text.strip()) <= 160
                or type(expires) not in (int, float) or not time.time() < expires <= time.time() + 180):
            raise ValueError("主动文字格式或时效无效")
        if self.notification_publisher is None:
            raise RuntimeError("Channels 通知发布器未装配")
        result = self.notification_publisher(text.strip(), "screenInitiative:" + ident)
        if not isinstance(result, dict) or not result.get("id"):
            raise RuntimeError("Channels 未确认主动通知已入队")
        return {"ok": True, "queued": True, "channel": "qq", "id": result["id"]}

    def pairing_bundle(self, body):
        """body为管理员填写的设备信息；返回十分钟接入文件，内含公钥和一次性码。"""
        pair = self.store.create_pair(body)
        bundle = {**pair, "protocol":"synlove-terminal-v1",
            "serverPublicKey":self.identity.public_key(),
            **{key:self.config[key] for key in ("relayURL","relayToken")},
            "name":str(body.get("name") or pair["deviceId"]), "kind":body.get("kind","windows"),
            "transport":body.get("transport","direct"), "parentId":body.get("parentId","")}
        if self.config.get("tlsCaFile"):
            bundle["tlsCaPem"] = Path(self.config["tlsCaFile"]).read_text(encoding="utf-8")
        return bundle

    def queue_command(self, device, command):
        """device/command为管理员请求；服务器本机交宿主执行，其他设备保持签名远控协议。"""
        key = self.store.queue_command(device, command)
        local = getattr(self, "local_device", None)
        if local and device == local.ident:
            local.enqueue_command(key)
        return key

    def receive_message(self, envelope):
        """envelope为来自VPS的配对或签名心跳；验证后返回服务器签名确认。"""
        if envelope.get("op") == "pair":
            device = self.store.pair_device(envelope)
            return self.identity.sign_envelope(device, {"ok":True,"deviceId":device})
        device = envelope.get("deviceId")
        row = self.store.get_device(device)
        body = DeviceIdentity.verify_envelope(row["publicKey"], envelope, device)
        if body.get("op") == "voice":
            with self.store.lock:
                row = self.store.get_device(device)
                if not row["enabled"] or row["bootId"] != body.get("bootId") or row["leaseUntil"] < time.time():
                    raise ValueError("语音设备租约无效")
                if "voice.turn" not in json.loads(row["capabilities"]):
                    raise ValueError("设备未提供语音能力")
            value = self.voice.exchange_voice(device, body)
            return self.identity.sign_envelope(device, value, encoded=True)
        if body.get("op") != "heartbeat":
            raise ValueError("不支持的终端报文")
        reply = self.store.receive_heartbeat(device,body,envelope.get("nonce",""))
        # 升级期间旧客户端仍可接收旧格式回执，新客户端统一使用不可变载荷。
        return self.identity.sign_envelope(device,reply,encoded=envelope.get("encoding")=="base64-json")

    def deliver_notifications(self):
        """无参数；将终端持久通知写入服务器既有收件箱，去重ID稳定，不直接调用平台发送。"""
        if self.notification_publisher is None:
            raise RuntimeError("Channels 通知发布器未装配")
        for row in self.store.pending_messages(20):
            event = json.loads(row["body"])
            device = {"name": row["name"] or row["deviceId"],
                      "enabled": bool(row["enabled"]), "settings": row["settings"] or "{}"}
            source = event.get("source")
            if (not device["enabled"] or source not in ("codex","opencode")
                    or not json.loads(device["settings"]).get(source, False)):
                self.store.mark_message_delivered(row["id"])
                continue
            body = NoticeText.clean_text(event.get("text", ""))
            if not body:
                self.store.mark_message_delivered(row["id"])
                continue
            text = "%s · %s\n%s\n%s" % (
                device["name"], source, event.get("title", "任务完成"), body)
            try:
                result = self.notification_publisher(text[:28000], "terminal:" + row["id"])
            except Exception:
                # Channels 尚未确认持久入队，保留消息等待下一轮重试。
                continue
            if not isinstance(result, dict) or not result.get("id"):
                continue
            self.store.mark_message_delivered(row["id"])
