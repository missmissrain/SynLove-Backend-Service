"""模型服务安装器：管理 ASR、TTS、本地 LLM 的隔离环境与启动命令。

注册参数 root：后台模型仓根目录，默认本文件上级；配置 config/modelInstall.json。
模型仅在显式 --download-model 时下载，ASR 自身首次转写的懒下载除外。
"""
import argparse
import hashlib
import json
import os
import shutil
import sys
import zipfile
from pathlib import Path

from kernel.process.ProcessManager import ProcessManager
from kernel.transport.BinaryHttpClient import BinaryHttpClient


class ModelServiceInstaller:
    """按模型仓清单安装和启动一个模型工作进程。"""

    def __init__(self, root=None):
        """root 为仓库根目录；加载不含凭据的服务安装清单。"""
        self.root = Path(root or Path(__file__).resolve().parent.parent).resolve()
        self.model_root = self.root
        self.config = json.loads((self.root / "config" / "modelInstall.json").read_text(encoding="utf-8"))
        self.process = ProcessManager(self.root)

    def model_file(self, relative):
        """relative 为模型服务内路径；仅返回已存在的后台模型仓文件，拒绝越界。"""
        path = (self.model_root / relative).resolve()
        if not path.is_relative_to(self.model_root) or not path.is_file():
            raise RuntimeError("模型服务文件不存在：" + str(path))
        return path

    def run_command(self, args, cwd=None, env=None):
        """args 为命令数组；cwd/env 为可选运行目录与环境，失败立即终止。"""
        done = self.process.run([str(arg) for arg in args], cwd=cwd or self.root, env=env,
                                shell=os.name == "nt" and str(args[0]).endswith(".cmd"))
        if done.returncode != 0:
            raise RuntimeError("安装命令失败，退出码 %s" % done.returncode)

    def clone_source(self, spec):
        """spec 为包含 repo/ref/directory 的固定源码清单；首次下载后保持版本不自动跟随主分支。"""
        target = self.root / spec["directory"]
        if not (target / ".git").is_dir():
            if not shutil.which("git"):
                raise RuntimeError("此服务首次安装需要 Git")
            if target.exists() and any(target.iterdir()):
                raise RuntimeError("目标目录非空，未覆盖：" + str(target))
            target.parent.mkdir(parents=True, exist_ok=True)
            self.run_command(["git", "clone", "--no-checkout", spec["repo"], target])
            self.run_command(["git", "checkout", "--detach", spec["ref"]], target)
        done = self.process.run(["git", "-C", str(target), "rev-parse", "HEAD"], cwd=self.root)
        if done.returncode != 0:
            raise RuntimeError("无法读取源码版本")
        actual = done.stdout.decode("utf-8", "replace").strip()
        if actual != spec["ref"]:
            raise RuntimeError("上游版本与安装清单不一致，请保留改动后重新安装")
        return target

    def prepare_python(self, name, spec, executable):
        """name/spec 为服务名与安装要求；executable 指定满足要求的 Python，创建独立环境。"""
        done = self.process.run(
            [executable, "-c", "import sys,json;print(json.dumps(list(sys.version_info[:2])))"], cwd=self.root
        )
        if done.returncode != 0:
            raise RuntimeError("无法读取 Python 版本")
        version = json.loads(done.stdout.decode("utf-8", "replace"))
        if tuple(version) < tuple(spec.get("python", [3, 9])):
            raise RuntimeError("此服务需要 Python " + ".".join(map(str, spec["python"])) + "，可用 --python 指定")
        home = self.root / ".serviceEnvs" / name
        python = home / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
        if not python.is_file():
            self.run_command([executable, "-m", "venv", home])
        if spec.get("requirements"):
            self.run_command([python, "-m", "pip", "install", *spec["requirements"]])
        return python

    def install_llama(self):
        """无参数；Windows 从官方发行下载 CPU 推理引擎，核对发行 digest 并安全解压。"""
        directory = self.root / "vendor" / "llama"
        binary = directory / ("llama-server.exe" if os.name == "nt" else "llama-server")
        if binary.is_file():
            return binary
        existing = list(directory.rglob(binary.name)) if directory.exists() else []
        if existing:
            return existing[0]
        found = shutil.which("llama-server")
        if found:
            return Path(found)
        if os.name != "nt":
            raise RuntimeError("此平台请安装 llama-server 并加入 PATH")
        transport = BinaryHttpClient("", timeout=30, headers={"User-Agent": "SynLove-ServiceInstaller"}, proxy=True)
        release_bytes, _ = transport.request("https://api.github.com/repos/ggml-org/llama.cpp/releases/latest",
                                             limit=4 * 1024 * 1024)
        release = json.loads(release_bytes)
        asset = next((item for item in release["assets"]
                      if item["name"].endswith("-bin-win-cpu-x64.zip")), None)
        if not asset:
            raise RuntimeError("官方发行未找到 Windows x64 CPU 包")
        directory.mkdir(parents=True, exist_ok=True)
        archive = directory / "engine.zip"
        archive_bytes, _ = transport.request(asset["browser_download_url"], limit=512 * 1024 * 1024)
        archive.write_bytes(archive_bytes)
        digest = asset.get("digest", "")
        if not digest.startswith("sha256:"):
            raise RuntimeError("官方发行未提供 SHA-256，未解压未知二进制")
        if hashlib.sha256(archive.read_bytes()).hexdigest() != digest[7:]:
            raise RuntimeError("推理引擎下载校验失败")
        with zipfile.ZipFile(archive) as bundle:
            for info in bundle.infolist():
                if not (directory / info.filename).resolve().is_relative_to(directory.resolve()):
                    raise RuntimeError("推理引擎压缩包路径越界")
            bundle.extractall(directory)
        candidates = list(directory.rglob("llama-server.exe"))
        if not candidates:
            raise RuntimeError("推理引擎未生成 llama-server.exe")
        return candidates[0]

    def install_service(self, name, spec, executable, download=False):
        """name/spec 为选定服务；安装依赖，download 为用户显式授权下载模型。"""
        python = self.prepare_python(name, spec, executable) if spec.get("python") else Path(executable)
        if spec.get("repo"):
            self.clone_source(spec)
        if name == "llm":
            self.install_llama()
        if download and name == "tts":
            self.run_command([python, "-c",
                              "from huggingface_hub import snapshot_download;"
                              "snapshot_download(repo_id='BreezeBlue/breeze-tts-2',"
                              "local_dir=" + repr(str(self.model_root / "synlove-tts" / "models" / "breezeTts2")) + ")"])
        if download and name == "llm":
            self.run_command([python, self.model_file(spec["downloadScript"])], self.model_root,
                             {**os.environ, "PYTHONPATH": os.pathsep.join(filter(None, (
                                 os.environ.get("SYNLOVE_AGENT_ROOT", ""), str(self.root))))})
        return python

    def start_service(self, name, spec, python):
        """name/spec/python 为服务和解释器；前台启动，模型未准备时明确报错。"""
        env = dict(os.environ)
        env["PYTHONUTF8"] = "1"
        env["HF_HOME"] = str(self.root / "models" / "cache")
        script = self.model_file(spec["script"])
        agent_root = env.get("SYNLOVE_AGENT_ROOT", "")
        if not agent_root or not (Path(agent_root) / "kernel" / "process" / "ProcessManager.py").is_file():
            raise RuntimeError("模型安装入口需要 SYNLOVE_AGENT_ROOT 指向共享内核仓库")
        env["PYTHONPATH"] = os.pathsep.join(filter(None, (agent_root, str(self.root), env.get("PYTHONPATH", ""))))
        args = [python, script, "--port", str(spec["port"])]
        if name == "tts":
            ckpt = self.model_root / "synlove-tts" / "models" / "breezeTts2"
            if not (ckpt / "config.json").is_file():
                ckpt = self.root.parent / "personal-agent" / "models" / "breezeTts2"
            if not (ckpt / "config.json").is_file():
                raise RuntimeError("TTS 权重未准备，请加 --download-model 安装")
            env["BREEZE_REPO"] = str(self.root / spec["directory"])
            args.extend(["--ckpt", ckpt])
        if name == "llm":
            model = self.model_root / spec["model"]
            if not model.is_file():
                raise RuntimeError("LLM 权重未准备：" + str(model))
            args.extend(["--bin", self.install_llama(), "--model",
                         model, "--ngl", "0", "--min-free-vram", "0"])
        self.run_command(args, env=env)

    def run_cli(self):
        """无参数；默认安装并启动，--plan 仅显示计划，--install-only 不启动服务。"""
        parser = argparse.ArgumentParser(description="SynLove 模型服务")
        parser.add_argument("service", nargs="?", default=self.config.get("defaultService"),
                            choices=list(self.config["services"]))
        parser.add_argument("--plan", action="store_true")
        parser.add_argument("--install-only", action="store_true")
        parser.add_argument("--download-model", action="store_true")
        parser.add_argument("--python", default=sys.executable)
        args = parser.parse_args()
        if not args.service:
            parser.error("请选择模型服务：asr、tts 或 llm")
        spec = self.config["services"][args.service]
        if args.plan:
            print(json.dumps({"service": args.service, "installation": spec}, ensure_ascii=False, indent=2))
            return 0
        try:
            python = self.install_service(args.service, spec, args.python, args.download_model)
            if not args.install_only:
                self.start_service(args.service, spec, python)
            return 0
        except (OSError, RuntimeError, ValueError) as error:
            print("服务启动失败：" + str(error))
            return 1
