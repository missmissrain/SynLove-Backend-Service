"""功能：设备清单的唯一维护类，只从 DeviceStore 提供实时清单。

注册参数 store 为 DeviceStore。清单通过终端管理 HTTP 返回，不落盘为 devices.json。
本类不发命令、不校验签名，在线与租约结论由 Facts 服务负责。
"""


class DeviceRegistry:
    """设备清单的唯一出口，不创建文件快照旁路。"""

    def __init__(self, store):
        """store 为拥有设备清单的 DeviceStore。"""
        self.store = store

    def list(self):
        """无参数；从设备仓储读取当前清单。"""
        return self.store.list_devices()

    def observations(self):
        """无参数；返回 Facts 推导在线状态所需的原始设备观测。"""
        return {"devices": self.store.list_devices(observations=True),
                "offlineSeconds": self.store.offline_seconds}
