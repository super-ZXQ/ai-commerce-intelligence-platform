"""为本机或 CI 的隔离栈创建压测账号。账号清单与令牌只输出到标准输出。"""

import json
import os

import pymysql

from backend.utils.auth import create_access_token, effective_scopes, hash_password

MIX = {"viewer": 270, "analyst": 20, "ingest": 10}


def main() -> None:
    if os.environ.get("EA_TEST_SEED") != "isolated":
        raise SystemExit("只能在隔离验收容器中运行")
    password = hash_password(os.urandom(25).hex())
    result = {role: [] for role in MIX}
    with pymysql.connect(
        host=os.environ["DB_HOST"], database=os.environ["DB_NAME"],
        user=os.environ["AUTH_DB_USER"], password=os.environ["AUTH_DB_PASSWORD"],
    ) as db, db.cursor() as cursor:
        for role, count in MIX.items():
            names = [f"load-only-{role}-{index:03}" for index in range(count)]
            cursor.executemany(
                "INSERT IGNORE INTO auth_users (username, password_hash, role) VALUES (%s, %s, %s)",
                [(name, password, role) for name in names],
            )
            for name in names:
                result[role].append(create_access_token(
                    name, role=role, scopes=sorted(effective_scopes(role, None)), token_version=1,
                ))
        db.commit()
    print(json.dumps(result))


if __name__ == "__main__":
    main()
