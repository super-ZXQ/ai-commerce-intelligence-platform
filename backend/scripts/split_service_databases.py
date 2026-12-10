"""离线初始化服务库，将旧身份与 AI 数据复制一次。"""

import os
import re
import sys

import pymysql

DOMAINS = (
    ("IDENTITY", "ea_identity", ("auth_users", "service_clients", "auth_audit_log")),
    ("AGENT", "ea_agent", ("ai_query_audit", "agent_memory_fact", "agent_memory_episode")),
)


def preserve_sequence(cursor, source: str, target: str, table: str) -> None:
    cursor.execute("""
        SELECT AUTO_INCREMENT FROM information_schema.TABLES
        WHERE TABLE_SCHEMA = %s AND TABLE_NAME = %s
    """, (source, table))
    row = cursor.fetchone()
    if row and row[0] is not None:
        cursor.execute(f"ALTER TABLE `{target}`.`{table}` AUTO_INCREMENT = %s", (int(row[0]),))


def verify_copy(cursor, left: str, right: str, table: str) -> None:
    cursor.execute(f"SHOW COLUMNS FROM `{left}`.`{table}`")
    columns = [row[0].replace("`", "``") for row in cursor.fetchall()]
    differences = " OR ".join(
        f"NOT (CAST(src.`{name}` AS BINARY) <=> CAST(dest.`{name}` AS BINARY))" for name in columns
    )
    cursor.execute(f"""
        SELECT 1 FROM `{left}`.`{table}` AS src
        LEFT JOIN `{right}`.`{table}` AS dest ON dest.id = src.id
        WHERE dest.id IS NULL OR {differences} LIMIT 1
    """)
    if cursor.fetchone() is not None:
        raise RuntimeError(f"迁移数据不一致：{table}")


def rollback(connection, cursor, source: str, names: list[str]) -> None:
    """在停止两种拓扑的写入后恢复旧表。订单事务使用原库，无需反向复制。"""
    for name in names:
        cursor.execute(f"SELECT legacy_database FROM `{name}`.service_schema_version WHERE version=1")
        if cursor.fetchone() != (source,):
            raise RuntimeError("缺少对应的服务库迁移记录")
    for (_, _, tables), name in zip(DOMAINS, names, strict=True):
        for table in tables:
            cursor.execute(f"DELETE FROM `{source}`.`{table}`")
            cursor.execute(f"INSERT INTO `{source}`.`{table}` SELECT * FROM `{name}`.`{table}`")
            verify_copy(cursor, name, source, table)
    agent = names[1]
    # AI 活动日志迁回旧认证审计，源库中的登录日志保留原 ID。
    columns = "principal_type,principal_name,action,resource,outcome,client_ip,detail,created_at"
    cursor.execute(f"INSERT INTO `{source}`.auth_audit_log ({columns}) "
                   f"SELECT {columns} FROM `{agent}`.auth_audit_log")
    cursor.execute(f"DELETE FROM `{agent}`.auth_audit_log")
    cursor.execute(f"DELETE FROM `{agent}`.ai_daily_usage")
    for name in names:
        cursor.execute(f"UPDATE `{name}`.service_schema_version SET version=0 WHERE version=1")
    connection.commit()
    for (_, _, tables), name in zip(DOMAINS, names, strict=True):
        for table in tables:
            preserve_sequence(cursor, name, source, table)


def main() -> None:
    if sys.argv[1:] not in ([], ["--rollback"]):
        raise SystemExit("用法：python -m backend.scripts.split_service_databases [--rollback]")
    source = os.environ["DB_NAME"]
    names = [source, *(os.environ[f"{domain}_DB_NAME"] for domain, _, _ in DOMAINS)]
    if len(set(names)) != len(names) or any(not re.fullmatch(r"[a-zA-Z0-9_]{1,64}", name) for name in names):
        raise ValueError("三个数据库名必须不同且只允许字母、数字和下划线")
    with pymysql.connect(
        host=os.environ["DB_HOST"], user="root", password=os.environ["DB_ROOT_PASSWORD"],
        charset="utf8mb4",
    ) as connection, connection.cursor() as cursor:
        lock = f"commerce-split:{source}"[:64]
        cursor.execute("SELECT GET_LOCK(%s, 10)", (lock,))
        if cursor.fetchone()[0] != 1:
            raise RuntimeError("无法取得服务库迁移锁")
        if sys.argv[1:]:
            rollback(connection, cursor, source, names[1:])
            return
        for (domain, user, tables), name in zip(DOMAINS, names[1:], strict=True):
            cursor.execute(f"CREATE DATABASE IF NOT EXISTS `{name}` CHARACTER SET utf8mb4")
            for table in tables:
                cursor.execute(f"CREATE TABLE IF NOT EXISTS `{name}`.`{table}` LIKE `{source}`.`{table}`")
            cursor.execute(
                f"CREATE TABLE IF NOT EXISTS `{name}`.service_schema_version "
                "(version INT PRIMARY KEY, legacy_database VARCHAR(64) NOT NULL)"
            )
            cursor.execute(f"SELECT legacy_database FROM `{name}`.service_schema_version WHERE version=1")
            applied = cursor.fetchone()
            cursor.execute(f"SELECT legacy_database FROM `{name}`.service_schema_version WHERE version=0")
            rolled_back = cursor.fetchone()
            if rolled_back is not None and rolled_back[0] != source:
                raise RuntimeError("目标服务库属于另一个旧数据库")
            if applied is None:
                for table in tables:
                    preserve_sequence(cursor, source, name, table)
                if rolled_back is not None:
                    for table in tables:
                        cursor.execute(f"DELETE FROM `{name}`.`{table}`")
                for table in tables:
                    cursor.execute(f"SELECT COUNT(*) FROM `{name}`.`{table}`")
                    if cursor.fetchone()[0]:
                        raise RuntimeError(f"目标库已有数据，请核对 {name}.{table}")
                    cursor.execute(f"INSERT INTO `{name}`.`{table}` SELECT * FROM `{source}`.`{table}`")
                    count = cursor.rowcount
                    cursor.execute(f"SELECT COUNT(*) FROM `{source}`.`{table}`")
                    if cursor.fetchone()[0] != count:
                        raise RuntimeError(f"迁移行数不一致：{table}")
                    verify_copy(cursor, source, name, table)
                cursor.execute(f"DELETE FROM `{name}`.service_schema_version WHERE version=0")
                cursor.execute(f"INSERT INTO `{name}`.service_schema_version VALUES (1, %s)", (source,))
                connection.commit()
            elif applied[0] != source:
                raise RuntimeError("目标服务库属于另一个旧数据库")
            if domain == "AGENT":
                cursor.execute(f"""
                    CREATE TABLE IF NOT EXISTS `{name}`.ai_daily_usage (
                        principal_name VARCHAR(100) NOT NULL,
                        usage_date DATE NOT NULL,
                        used_count INT NOT NULL,
                        initialized BOOLEAN NOT NULL DEFAULT FALSE,
                        PRIMARY KEY (principal_name, usage_date)
                    ) ENGINE=InnoDB
                """)
                cursor.execute(f"""
                    CREATE TABLE IF NOT EXISTS `{name}`.auth_audit_log LIKE `{source}`.auth_audit_log
                """)
                tables = (*tables, "ai_daily_usage", "auth_audit_log")
            password = os.environ[f"{domain}_DB_PASSWORD"]
            cursor.execute(f"CREATE USER IF NOT EXISTS '{user}'@%s IDENTIFIED BY %s", ("%", password))
            cursor.execute(f"ALTER USER '{user}'@%s IDENTIFIED BY %s", ("%", password))
            for table in tables:
                privileges = "SELECT, INSERT" if table.endswith(("audit", "audit_log")) else "SELECT, INSERT, UPDATE, DELETE"
                cursor.execute(f"GRANT {privileges} ON `{name}`.`{table}` TO '{user}'@'%'")


if __name__ == "__main__":
    main()
