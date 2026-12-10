"""在隔离验收库验证旧库切换、回滚和二次切换。"""

import os
import re
import sys
from uuid import uuid4
import pymysql

# 库名来自已校验的部署标识符或 UUID，表名来自服务固定清单。
# ruff: noqa: S608
from backend.scripts.split_service_databases import DOMAINS, main

if os.environ.get("EA_TEST_SEED") != "isolated":
    raise SystemExit("只能在隔离验收容器中运行")

source = os.environ["DB_NAME"]
if not re.fullmatch(r"[A-Za-z0-9_]{1,64}", source):
    raise SystemExit("源库名无效")
scratch = f"split_check_{uuid4().hex[:10]}"
identity = scratch + "_identity"
agent = scratch + "_agent"
os.environ.update(DB_NAME=scratch, IDENTITY_DB_NAME=identity, AGENT_DB_NAME=agent)
with pymysql.connect(host="mysql", user="root", password=os.environ["DB_ROOT_PASSWORD"]) as db, db.cursor() as cursor:
    try:
        cursor.execute(f"CREATE DATABASE `{scratch}`")
        for _, _, tables in DOMAINS:
            for table in tables:
                cursor.execute(f"CREATE TABLE `{scratch}`.`{table}` LIKE `{source}`.`{table}`")
        cursor.execute(f"INSERT INTO `{scratch}`.auth_users (username,password_hash,role,token_version) "
                       "VALUES ('legacy-check','placeholder-hash','viewer',5)")
        cursor.execute(f"INSERT INTO `{scratch}`.ai_query_audit (request_id,principal_name,query_sha256,outcome) "
                       "VALUES ('before','legacy-check',SHA2('fixture',256),'success')")
        db.commit()
        sys.argv = ["split"]
        main()
        cursor.execute(f"SELECT token_version FROM `{identity}`.auth_users WHERE username='legacy-check'")
        if cursor.fetchone() != (5,):
            raise RuntimeError("迁移未保留令牌版本")
        cursor.execute(f"UPDATE `{identity}`.auth_users SET token_version=9 WHERE username='legacy-check'")
        cursor.execute(f"INSERT INTO `{identity}`.auth_users (username,password_hash,role) "
                       "VALUES ('after-split','placeholder-hash','viewer')")
        cursor.execute(f"INSERT INTO `{agent}`.ai_query_audit (request_id,principal_name,query_sha256,outcome) "
                       "VALUES ('after','after-split',SHA2('fixture2',256),'success')")
        db.commit()
        sys.argv = ["split", "--rollback"]
        main()
        cursor.execute(f"SELECT username,token_version FROM `{scratch}`.auth_users ORDER BY id")
        if cursor.fetchall() != (('legacy-check', 9), ('after-split', 1)):
            raise RuntimeError("回滚未保留切换后的身份变更")
        cursor.execute(f"SELECT COUNT(*) FROM `{scratch}`.ai_query_audit")
        if cursor.fetchone() != (2,):
            raise RuntimeError("回滚未回写新增 AI 审计")
        db.commit()
        sys.argv = ["split"]
        main()
        cursor.execute(f"SELECT COUNT(*) FROM `{identity}`.auth_users")
        if cursor.fetchone() != (2,):
            raise RuntimeError("二次切换丢失用户记录")
        db.commit()
        print("旧库迁移、切换后写入、回滚和二次切换通过")
    finally:
        db.rollback()
        for (_, user, tables), name in zip(DOMAINS, (identity, agent), strict=True):
            extras = ("ai_daily_usage", "auth_audit_log") if name == agent else ()
            for table in (*tables, *extras):
                try:
                    cursor.execute(f"REVOKE ALL PRIVILEGES ON `{name}`.`{table}` FROM '{user}'@'%'")
                except pymysql.MySQLError as exc:
                    if exc.args[0] not in (1141, 1146, 1147):
                        raise
        for name in (scratch, identity, agent):
            cursor.execute(f"DROP DATABASE IF EXISTS `{name}`")
