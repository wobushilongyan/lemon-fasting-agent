"""建库建表 + 灌种子数据（可重复执行，幂等）。

    cd backend
    python -m app.init_db          # MySQL：建库 → 建表 → 灌种子数据 → 打印行数

想先看一眼表结构或预建表，直接跑这个脚本即可；
服务启动时其实也会自动做同样的事，所以不跑也能起来。
"""
from __future__ import annotations

from .config import get_settings
from .store import build_store


def main() -> None:
    settings = get_settings()
    store = build_store(settings)  # 自动 CREATE DATABASE IF NOT EXISTS

    print(f"MySQL = {settings.mysql_user}@{settings.mysql_host}:{settings.mysql_port}/{settings.mysql_db}")

    with store._conn() as conn:
        tables = conn.execute(
            "SELECT table_name t FROM information_schema.tables "
            "WHERE table_schema = DATABASE() ORDER BY table_name"
        ).fetchall()
        names = [r["t"] for r in tables]
        print(f"\n共 {len(names)} 张表：")
        for name in names:
            count = conn.execute(f"SELECT COUNT(*) c FROM `{name}`").fetchone()
            print(f"  {name:<28} {count['c']:>6} 行")

    stats = store.stats()
    print("\n运营看板口径：", {k: v for k, v in stats.items() if k != "recent_plans"})


if __name__ == "__main__":
    main()
