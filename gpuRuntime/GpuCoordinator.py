"""统一跨模型显存协调：先持有操作系统文件锁，再检查显存并请求空闲模型让位。

注册参数root为后台仓库、name为模型登记名；config/gpuResidency.json可配置等待策略，
config/gpuModels.json登记所有可能占用GPU的服务、端口、卸载路由与token环境变量。
只访问登记的固定回环卸载端点；不依据GPU利用率猜测任务是否结束，不处理桌面应用。
"""
from gpuRuntime.ProjectPaths import model_config
import contextlib
import hashlib
import json
import os
import time
from pathlib import Path
from .MemoryInspector import MemoryInspector
from .SchedulerState import SchedulerState
from .CommitCapacity import CommitCapacity
from kernel.process.ProcessLaunch import run_hidden
from kernel.transport.HttpJson import JsonHttpClient


class GpuCoordinator:
    """串行调度共享小显存的模型请求；进程退出时系统自动释放锁。"""

    def __init__(self, root, name):
        """root为共享后台根目录，name为当前模型；不在公开配置中保存凭据。"""
        self.root = Path(root).resolve()
        self.name = name
        path = self.root / "config/gpuResidency.json"
        self.config = json.loads(path.read_text("utf-8-sig")) if path.exists() else {}
        registry_path = self.root / "config/gpuModels.json"
        self.registry = json.loads(registry_path.read_text("utf-8-sig")) if registry_path.exists() else {"models": []}
        self.tokens = self.load_peer_tokens()
        self.config_stamp = None
        self.state = SchedulerState(self.root)
        self.wait_seconds = float(self.config.get("waitSeconds", 1200))
        self.memory_seconds = float(self.config.get(
            "llmMemoryWaitSeconds" if name == "llm" else "memoryWaitSeconds",
            self.config.get("memoryWaitSeconds", 180)))
        if not 0 < self.idle_seconds <= 86400 or not 0 <= self.wait_seconds <= 86400:
            raise ValueError("显存驻留配置的保温和等待期限无效")
        if not 0 <= self.memory_seconds <= 86400:
            raise ValueError("显存等待期限无效")
        self.path = self.root / "runtime/gpuResidency/model.lock"
        self.path.parent.mkdir(parents=True, exist_ok=True)

    def _request_peer(self, url, method="GET", token="", timeout=10):
        """url/method/token/timeout为登记的同伴管理请求；返回有界 JSON 响应及状态码。"""
        headers = {"Accept": "application/json"}
        if token:
            headers["Authorization"] = "Bearer " + token
        client = JsonHttpClient(base="", timeout=timeout, limit=65536,
                                proxy=False, redirect=False)
        status, raw = client.request_response(
            method, url, b"{}" if method == "POST" else None,
            timeout=timeout, limit=65536, headers=headers,
            accept_errors=True)
        try:
            value = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, ValueError):
            raise ValueError("同伴管理接口返回非 JSON")
        if not isinstance(value, dict):
            raise ValueError("同伴管理接口返回格式无效")
        value["httpStatus"] = status
        return value

    def refresh_config(self):
        """无参数；按修改时间重读资源策略，保温设置可以即时生效，不改变推理参数。"""
        path = self.root / "config/gpuResidency.json"
        if not path.is_file():
            # 独立服务/隔离测试只提供运行时根目录时使用安全默认值；
            # 不向父目录猜测配置，也不把缺失配置变成初始化失败。
            cfg = self.config if isinstance(self.config, dict) else {}
            idle = float(cfg.get("keepAliveSeconds", 600))
            if not 0 < idle <= 86400:
                raise ValueError("保温期限必须在0到86400秒之间")
            self.config = cfg
            self.config_stamp = None
            return
        stamp = path.stat().st_mtime_ns
        if stamp != self.config_stamp:
            cfg = json.loads(path.read_text(encoding="utf-8-sig"))
            idle = float(cfg.get("keepAliveSeconds", 600))
            if not 0 < idle <= 86400:
                raise ValueError("保温期限必须在0到86400秒之间")
            self.config = cfg
            self.config_stamp = stamp
            self.wait_seconds = float(cfg.get("waitSeconds", 1200))
            self.memory_seconds = float(cfg.get(
                "llmMemoryWaitSeconds" if self.name == "llm" else "memoryWaitSeconds",
                cfg.get("memoryWaitSeconds", 180)))

    @property
    def idle_seconds(self):
        """无参数；返回热更新后的空闲保温秒数，健康查询不延长计时。"""
        self.refresh_config()
        return float(self.config.get("keepAliveSeconds", 600))

    def load_peer_tokens(self):
        """无参数；仅在内存中读取已登记同伴的服务凭据，不打印或写入公共配置。"""
        names = {item.get("tokenEnv") for item in self.registry.get("models", [])
                 if item.get("tokenEnv")}
        tokens = {name: os.environ.get(name, "") for name in names}
        try:
            hub = model_config(self.root, "modelHub.server.json")
        except FileNotFoundError:
            # 隔离测试或独立部署可能只有本服务的 gpuModels 登记；
            # 此时不猜测其他目录，也不把缺失的生产凭据当成错误。
            hub = None
        cfg = json.loads(hub.read_text("utf-8-sig")) if hub is not None and hub.exists() else {}
        path = Path(cfg.get("service", {}).get(
            "secretEnvFile", str(self.root.parent / "server/synlove-server.env")))
        if path.is_file():
            for line in path.read_text(encoding="utf-8-sig").splitlines():
                if "=" not in line or line.lstrip().startswith("#"):
                    continue
                key, value = line.split("=", 1)
                key = key.strip()
                if key in names and not tokens[key]:
                    tokens[key] = value.strip().strip('"').strip("'")
        return tokens

    @contextlib.contextmanager
    def request_slot(self, reclaim_idle=None):
        """reclaim_idle 为可选回调，基础内存余量不足时释放本服务的空闲驻留。"""
        self.refresh_config()
        registry_path = self.root / "config/gpuModels.json"
        if registry_path.is_file():
            self.registry = json.loads(registry_path.read_text("utf-8-sig"))
        key = self.state.mark_waiting(self.name)
        # 先保证锁文件存在，再以 r+b 打开；Windows 的跨进程互斥使用命名
        # Mutex（进程崩溃由内核自动释放），Unix 仍使用文件锁。
        self.path.touch(exist_ok=True)
        mutex_handle = None
        with self.path.open("r+b", buffering=0) as file:
            if os.fstat(file.fileno()).st_size == 0:
                file.write(b"\0")
                file.flush()
            wait = self.config.get("llmSlotWaitSeconds", self.wait_seconds) if self.name == "llm" else self.wait_seconds
            # 0 表示不等待，必须在第一次无法取得锁时立即失败；不能用 None
            # 表示 0，否则生产配置会把请求永久挂在队列里。
            deadline = time.monotonic() + max(0.0, float(wait))
            try:
                while True:
                    file.seek(0)
                    try:
                        if os.name == "nt":
                            import ctypes
                            kernel = ctypes.windll.kernel32
                            kernel.CreateMutexW.restype = ctypes.c_void_p
                            kernel.WaitForSingleObject.argtypes = [ctypes.c_void_p, ctypes.c_uint32]
                            kernel.WaitForSingleObject.restype = ctypes.c_uint32
                            kernel.ReleaseMutex.argtypes = [ctypes.c_void_p]
                            kernel.CloseHandle.argtypes = [ctypes.c_void_p]
                            mutex_name = "Global\\SynLoveGpu-" + hashlib.sha256(
                                str(self.path).lower().encode("utf-8")).hexdigest()
                            mutex_handle = kernel.CreateMutexW(None, False, mutex_name)
                            if not mutex_handle:
                                raise OSError("无法创建 GPU 调度 Mutex")
                            result = kernel.WaitForSingleObject(mutex_handle, 0)
                            if result not in (0, 0x80):  # WAIT_OBJECT_0 / WAIT_ABANDONED
                                kernel.CloseHandle(mutex_handle)
                                mutex_handle = None
                                raise OSError("GPU 调度 Mutex 被其他模型占用")
                        else:
                            import fcntl
                            fcntl.flock(file.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                        break
                    except OSError:
                        if deadline is not None and time.monotonic() >= deadline:
                            raise TimeoutError("等待其他模型完成推理超时，未打断正在执行的任务")
                        time.sleep(0.1)
            except BaseException:
                self.state.remove_waiting(key)
                raise
            self.state.remove_waiting(key)
            try:
                self.current_key = key
                self.state.mark_active(key, self.name, "releasingPeers")
                self.ensure_memory(0, reclaim_idle=reclaim_idle)
                self.state.mark_active(key, self.name, "running",
                                       memory=MemoryInspector().read_memory())
                yield
            finally:
                try:
                    self.state.mark_active(key, self.name, "idle",
                                           memory=MemoryInspector().read_memory())
                finally:
                    self.current_key = None
                    file.seek(0)
                    if os.name == "nt":
                        import ctypes
                        if mutex_handle:
                            kernel = ctypes.windll.kernel32
                            kernel.ReleaseMutex(mutex_handle)
                            kernel.CloseHandle(mutex_handle)
                            mutex_handle = None
                    else:
                        import fcntl
                        fcntl.flock(file.fileno(), fcntl.LOCK_UN)

    def free_memory(self):
        """无参数；读取GPU空闲MiB，探测失败返回None，不通过利用率判定任务空闲。"""
        try:
            result = run_hidden(
                ["nvidia-smi", "--query-gpu=memory.free", "--format=csv,noheader,nounits"],
                capture_output=True, text=True, timeout=5,
            )
            return int(result.stdout.strip().splitlines()[0]) if result.returncode == 0 else None
        except (OSError, ValueError, IndexError, TimeoutError):
            return None

    def release_peers(self):
        """无参数；卸载并核验所有其他受管模型；失败时禁止新模型进入执行阶段。"""
        released = []
        failed = []
        skipped = []
        models = sorted(self.registry.get("models", []),
                        key=lambda item: int(item.get("releasePriority", 100)))
        for cfg in models:
            if cfg.get("name") == self.name or not cfg.get("enabled", True) or not cfg.get(
                    "resourceManaged", cfg.get("gpuManaged", True)):
                continue
            port = int(cfg["port"])
            if not 1 <= port <= 65535:
                continue
            path = str(cfg.get("unloadPath", "/internal/gpu/unload"))
            if not path.startswith("/"):
                continue
            key = self.tokens.get(cfg.get("tokenEnv", ""), "")
            try:
                reply = self._request_peer(f"http://127.0.0.1:{port}{path}",
                                           "POST", key, timeout=30)
                if reply.get("httpStatus", 0) >= 400 or reply.get("ok") is not True or reply.get("loaded"):
                    raise RuntimeError("后端没有确认权重已释放")
                health = self._request_peer(f"http://127.0.0.1:{port}/health",
                                            "GET", key, timeout=10)
                if health.get("ok", True) is False or any(
                        health.get(name) for name in ["loaded", "runtimeLoaded", "modelLoaded", "busy"]):
                    raise RuntimeError("卸载后健康检查仍有驻留或执行任务")
                released.append(cfg["name"])
            except (OSError, ValueError, RuntimeError) as error:
                # 连接被拒绝/重置说明该服务根本没在运行，不可能占用显存；
                # 以前这种情况会被判成「无法确认卸载」，导致执行锁被永久占住。
                reason = getattr(error, "reason", error)
                if isinstance(reason, (ConnectionRefusedError, ConnectionResetError,
                                       ConnectionAbortedError)) or \
                        getattr(reason, "winerror", None) in (10061, 10054, 10053):
                    skipped.append({"model": cfg["name"], "state": "notRunning"})
                    continue
                failed.append({"model": cfg["name"], "error": type(error).__name__})
        self.last_peer_results = {"released": released, "failed": failed,
                                  "notRunning": skipped}
        if failed and self.config.get("strictSingleModel", True):
            raise TimeoutError("无法确认同伴已安全卸载，本次不加载模型：" +
                               ", ".join(item["model"] for item in failed))
        return released

    def release_peer(self):
        """无参数；兼容旧调用名，实际按统一模型登记表请求所有可让位模型。"""
        return bool(self.release_peers())

    def _release_registered_models(self):
        """无参数；统一释放入口，保留独立方法便于日志和后续调度策略扩展。"""
        # 经过兼容入口调用，旧部署可观测/替换 release_peer；真实实现仍只有 release_peers 一份。
        return self.release_peer()

    def _legacy_release_peer(self, cfg):
        """cfg为旧版单模型配置；仅用于兼容旧部署，不作为新的调度来源。"""
        port = int(cfg["port"])
        if not 1 <= port <= 65535:
            raise ValueError("显存协调端口无效")
        key = self.tokens.get(cfg["tokenEnv"], "")
        try:
            reply = self._request_peer(f"http://127.0.0.1:{port}/internal/gpu/unload",
                                       "POST", key, timeout=30)
            return reply.get("httpStatus", 0) < 400 and reply.get("ok") is True
        except (OSError, ValueError):
            return False

    def ensure_memory(self, need_mb, cold=False, reclaim_idle=None):
        """need_mb 为冷加载显存预算，cold 启用 CPU 冷加载预算，reclaim_idle 为可选的驻留释放回调。"""
        # 0 表示不等待资源；正数才是等待预算。None 会造成资源不足时无限循环。
        deadline = time.monotonic() + max(0.0, float(self.memory_seconds))
        policies = self.config.get("resourceBudgets", {})
        policy = dict(policies.get("default", {}))
        if need_mb > 0 or cold:
            policy.update(policies.get(self.name, {}))
        last = ""
        prepared = False
        released = False
        peer_deadline = time.monotonic() + min(float(self.memory_seconds or 180), 120)
        wait = self.config.get("resourceShortageAction", "wait") == "wait"
        while True:
            mem = MemoryInspector().read_memory()
            free = self.free_memory() if need_mb > 0 else 0
            ram = float(policy.get("minAvailableRamMiB", 1024))
            commit = float(policy.get("minCommitHeadroomMiB", 4096))
            if not mem.get("ok"):
                if not wait:
                    raise TimeoutError("系统内存探测失败，本次不加载模型")
                self.record_wait("waitingResources", "等待系统内存探测恢复")
                time.sleep(1)
                continue
            if (not prepared and policy.get("prepareCommitCapacity") and
                    mem["availableRamMiB"] >= ram and mem["commitFreeMiB"] < commit):
                prepared = True
                self.record_wait("preparingCommit", "准备磁盘页面文件提交容量")
                self.last_commit_preparation = CommitCapacity().prepare_capacity(
                    commit, seconds=float(policy.get("preparationSeconds", 60)))
                continue
            vram_ok = need_mb <= 0 or (free is not None and free >= need_mb)
            memory_ok = mem["availableRamMiB"] >= ram and mem["commitFreeMiB"] >= commit
            if not memory_ok and reclaim_idle is not None:
                reclaim = reclaim_idle
                reclaim_idle = None
                if reclaim():
                    continue
            if not released and need_mb > 0 and not vram_ok and (
                    self.config.get("strictSingleModel", True) or
                    self.config.get("releaseIdlePeersBeforeLoad", True)):
                try:
                    self._release_registered_models()
                    released = True
                except TimeoutError as error:
                    if not wait:
                        raise
                    # 持有执行锁等待同伴时必须有上限，否则同伴异常会让整个 GPU 管线永久停摆。
                    if time.monotonic() >= peer_deadline:
                        raise TimeoutError("等待同伴释放显存超时，已放弃本次加载：" + str(error))
                    self.record_wait("waitingPeerRelease", str(error))
                    time.sleep(1)
                    continue
                # 同伴刚释放，下一轮重新读取显存和系统内存。
                continue
            if vram_ok and memory_ok:
                if getattr(self, "current_key", None):
                    self.state.mark_active(self.current_key, self.name, "running", memory=mem)
                return
            last = (f"显存空闲{free}MiB/需求{need_mb}MiB，"
                    f"可用内存{mem['availableRamMiB']:.0f}MiB/需求{ram:.0f}MiB，"
                    f"提交余量{mem['commitFreeMiB']:.0f}MiB/需求{commit:.0f}MiB")
            self.record_wait("waitingResources", last)
            if not wait and self.name == "llm" and self.config.get("cloudFallback", {}).get("enabled"):
                raise RuntimeError(last + "；本地模型拒绝加载，交由已配置云端兜底")
            # 无论策略是否选择等待，都必须受 memory_seconds 总预算约束；
            # 不能因为 wait=true 让资源不足把执行锁永久占住。
            if deadline is not None and time.monotonic() >= deadline:
                raise TimeoutError("资源不足，等待预算已耗尽：" + last)
            time.sleep(1)

    def record_wait(self, phase, reason):
        """phase/reason为资源等待阶段及原因；更新同一任务状态，不丢弃或重交业务请求。"""
        if getattr(self, "current_key", None):
            self.state.mark_active(self.current_key, self.name, phase, reason=reason)
