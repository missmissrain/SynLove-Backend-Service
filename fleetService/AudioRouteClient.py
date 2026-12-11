"""功能：调用主项目持有的统一音频路由，不在终端库另存主人偏好。

注册参数gateway为ServiceCatalog.channels.voiceBaseURL；token为可选本机网关鉴权，超时35秒。
不接收自定义URL，不允许模型将语音转到任意公网地址。
"""
from kernel.transport.HttpJson import JsonHttpClient


class AudioRouteClient:
    """隔离主项目与终端传输协议，仅交换结构化路由结果。"""

    def __init__(self, gateway=None, token=""):
        """gateway为目录注入的语音网关地址；token从服务私有配置读取，禁止记录。"""
        if not isinstance(gateway, str) or not gateway.strip():
            raise ValueError("统一音频路由缺少ServiceCatalog.channels.voiceBaseURL")
        gateway = gateway.rstrip("/")
        self.token = token
        self.client = JsonHttpClient(base=gateway, token=token,
                                     timeout=65, limit=65536, require_ok=True,
                                     error_message="统一音频路由不可用")

    def request_route(self, body):
        """body为status/set/clear/resolve/camera操作；失败抛错，不回落到其他扬声器。"""
        timeout = 300 if body.get("action") == "speak" else 65
        return self.client.request_json("POST", "/v1/audio/route", body,
                                        timeout=timeout, require_ok=True)
