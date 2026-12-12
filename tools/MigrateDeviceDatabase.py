"""功能：从命令行执行设备数据库物理拆分迁移。
实现：调用 terminalService.fleetService.DeviceDatabaseMigration，输出可审计 JSON，不接管线上服务。
注册参数：--source 旧 devices.sqlite；--output 拆分目录；--overwrite 显式覆盖已有产物。
"""

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(1, str(ROOT.parent / "personal-agent"))
from terminalService.fleetService.DeviceDatabaseMigration import DeviceDatabaseMigration


def main():
    """无参数；解析命令行、执行迁移并打印 manifest。"""
    parser = argparse.ArgumentParser(description="拆分 SynLove 设备数据库")
    parser.add_argument("--source", help="旧 devices.sqlite 路径")
    parser.add_argument("--output", required=True, help="拆分产物目录或拆分目录")
    parser.add_argument("--restore-manifest", help="从迁移 manifest 恢复旧库到 --output")
    parser.add_argument("--overwrite", action="store_true", help="覆盖已存在产物")
    args = parser.parse_args()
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
    print("开始设备数据库拆分…", flush=True)
    manifest = DeviceDatabaseMigration(args.source, args.output, args.overwrite).migrate()
    print(json.dumps(manifest, ensure_ascii=False, indent=2), flush=True)
    print("设备数据库拆分完成", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
