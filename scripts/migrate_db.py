# -*- coding: utf-8 -*-
"""数据库迁移入口（P0-5）：按版本号应用未执行迁移，幂等。

用法：
    python scripts/migrate_db.py            # 迁移 data/app.db
    python scripts/migrate_db.py --status   # 只查看当前版本与待应用迁移
    python scripts/migrate_db.py --db path/to/app.db
"""

import argparse
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import server.app.core.db as db  # noqa: E402
from server.app.core import migrations  # noqa: E402
from server.app.core.db import db_conn  # noqa: E402

DEFAULT_DB_FILE = db.DB_FILE


def main() -> int:
    parser = argparse.ArgumentParser(description="应用 SQLite 数据库版本化迁移")
    parser.add_argument("--db", default=str(DEFAULT_DB_FILE), help="数据库文件路径（默认 data/app.db）")
    parser.add_argument("--status", action="store_true", help="只查看状态，不执行迁移")
    args = parser.parse_args()

    db_path = Path(args.db)
    db.DB_FILE = db_path  # db_conn 动态读取模块级 DB_FILE，支持指定其他库
    if args.status:
        if not db_path.exists():
            print(f"数据库不存在：{db_path}", file=sys.stderr)
            return 1
        with db_conn() as conn:
            current = migrations.current_version(conn)
        latest = migrations.latest_version()
        print(f"数据库：{db_path}")
        print(f"当前版本：v{current} / 最新版本：v{latest}")
        return 0

    if not db_path.exists() and str(db_path) == str(DEFAULT_DB_FILE):
        print(f"数据库不存在：{db_path}（首次建库请先运行 scripts/clean_jd_data.py）", file=sys.stderr)
        return 1
    with db_conn() as conn:
        applied = migrations.apply_migrations(conn)
        current = migrations.current_version(conn)
    if applied:
        print(f"已应用迁移：{applied}；当前版本：v{current}")
    else:
        print(f"无待应用迁移；当前版本：v{current}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
