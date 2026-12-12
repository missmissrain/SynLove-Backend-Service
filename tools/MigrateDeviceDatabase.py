"""功能：从命令行执行设备数据库物理拆分迁移。
实现：调用 terminalService.fleetService.DeviceDatabaseMigration，输出可审计 JSON，不接管线上服务。
注册参数：--source 旧 devices.sqlite；--output 拆分目录；--project-root 指明主仓源码；切换或恢复另需 --install-manifest/--recover-cutover、--service-root、--runtime-dir。
"""

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))


def main():
    """无参数；解析命令行、执行迁移并打印 manifest。"""
    parser = argparse.ArgumentParser(description="拆分 SynLove 设备数据库")
    parser.add_argument("--source", help="旧 devices.sqlite 路径")
    parser.add_argument("--project-root", help="personal-agent 源码目录，隔离测试时显式指定")
    parser.add_argument("--output", help="拆分产物目录")
    parser.add_argument("--restore-manifest", help="从迁移 manifest 恢复旧库到 --output")
    parser.add_argument("--install-manifest", help="将已校验拆分结果切入停服的终端运行目录")
    parser.add_argument("--recover-cutover", action="store_true", help="从持久备份恢复中断的停服切换")
    parser.add_argument("--service-root", help="终端服务主仓根目录，用于独占锁与备份")
    parser.add_argument("--runtime-dir", help="终端私有配置中的 runtimeDir")
    parser.add_argument("--overwrite", action="store_true", help="覆盖已存在产物")
    args = parser.parse_args()
    sys.path.insert(1, str(Path(args.project_root).resolve() if args.project_root else ROOT.parent / "personal-agent"))
    from terminalService.fleetService.DeviceDatabaseMigration import DeviceDatabaseMigration
    if args.recover_cutover:
        if not args.service_root or not args.runtime_dir or args.install_manifest or args.restore_manifest or args.output:
            parser.error("恢复切换须指定 --service-root、--runtime-dir 和 --recover-cutover")
        source = Path(args.runtime_dir).resolve() / "devices.sqlite"
        print("开始恢复中断的设备数据库切换…", flush=True)
        result = DeviceDatabaseMigration(source, source.parent).recover_cutover(args.service_root, args.runtime_dir)
        print(json.dumps(result, ensure_ascii=False, indent=2), flush=True)
        print("设备数据库切换已恢复", flush=True)
        return 0
    if args.install_manifest:
        if not args.service_root or not args.runtime_dir or args.restore_manifest or args.output:
            parser.error("切换模式须指定 --service-root、--runtime-dir 和 --install-manifest")
        source = Path(args.runtime_dir).resolve() / "devices.sqlite"
        if args.source and Path(args.source).resolve() != source:
            parser.error("--source 与运行目录不一致")
        print("开始设备数据库停服切换…", flush=True)
        result = DeviceDatabaseMigration(source, Path(args.install_manifest).parent).install(
            args.install_manifest, args.service_root, args.runtime_dir)
        print(json.dumps(result, ensure_ascii=False, indent=2), flush=True)
        print("设备数据库切换完成", flush=True)
        return 0
    if args.restore_manifest:
        if not args.source:
            parser.error("恢复模式需要 --source 指定恢复目标旧库")
        print("开始设备数据库恢复…", flush=True)
        result = DeviceDatabaseMigration(args.source, Path(args.restore_manifest).parent,
                                          args.overwrite).restore(args.restore_manifest, args.source)
        print(json.dumps(result, ensure_ascii=False, indent=2), flush=True)
        print("设备数据库恢复完成", flush=True)
        return 0
    if not args.source:
        parser.error("拆分模式需要 --source 指定旧 devices.sqlite")
    if not args.output:
        parser.error("拆分模式需要 --output")
    print("开始设备数据库拆分…", flush=True)
    manifest = DeviceDatabaseMigration(args.source, args.output, args.overwrite).migrate()
    print(json.dumps(manifest, ensure_ascii=False, indent=2), flush=True)
    print("设备数据库拆分完成", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
