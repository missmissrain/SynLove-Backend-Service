"""功能：从命令行执行设备数据库物理拆分迁移。
实现：调用 fleetService.DeviceDatabaseMigration，输出可审计 JSON，不接管线上服务。
注册参数：--source 旧 devices.sqlite；--output 拆分目录；--overwrite 显式覆盖已有产物。
"""

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from fleetService.DeviceDatabaseMigration import DeviceDatabaseMigration


def main():
    """无参数；解析命令行、执行迁移并打印 manifest。"""
    parser = argparse.ArgumentParser(description="拆分 SynLove 设备数据库")
    parser.add_argument("--source", required=True, help="旧 devices.sqlite 路径")
    parser.add_argument("--output", required=True, help="拆分产物目录")
    parser.add_argument("--overwrite", action="store_true", help="覆盖已存在产物")
    args = parser.parse_args()
    print("开始设备数据库拆分…", flush=True)
    manifest = DeviceDatabaseMigration(args.source, args.output, args.overwrite).migrate()
    print(json.dumps(manifest, ensure_ascii=False, indent=2), flush=True)
    print("设备数据库拆分完成", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
