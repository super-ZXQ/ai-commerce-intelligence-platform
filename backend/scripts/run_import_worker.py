"""在同一经营库中恢复并处理上传导入任务。"""

import asyncio
import os
import signal
from pathlib import Path

from sqlalchemy import delete, select, text, update

from backend.models.database_models import DataImportRow, DataImportRun
from backend.services import data_import_service as service

_WORKER_LOCK = "ea_data_import_worker"


async def next_run():
    async with service.import_session_factory() as db:
        return await db.scalar(
            select(DataImportRun)
            .where(DataImportRun.status.in_(service._ACTIVE_STATUSES), DataImportRun.mode == "upload")
            .order_by((DataImportRun.status == service.RUN_RUNNING).desc(), DataImportRun.id)
            .limit(1)
        )


async def resume_validation(run: DataImportRun, spool: Path) -> None:
    name = (run.options_json or {}).get("spool_file", "")
    if not name.startswith("ea-import-") or Path(name).name != name or not (spool / name).is_file():
        async with service.import_session_factory() as db:
            await service._mark_run_failed(db, run.id, "IMPORT_FILE_UNAVAILABLE", "上传文件不可用，请重新上传")
        return
    # 校验没有业务写入。恢复时清空未完成的暂存行，再完整读取上传文件。
    async with service.import_session_factory() as db:
        await db.execute(delete(DataImportRow).where(DataImportRow.run_id == run.id))
        await db.execute(update(DataImportRun).where(DataImportRun.id == run.id).values(rows_read=0))
        await db.commit()
    await service.validate_import_run(run.id, str(spool / name))


async def main() -> None:
    spool = Path(os.environ["IMPORT_SPOOL_DIR"])
    stopping = asyncio.Event()
    asyncio.get_running_loop().add_signal_handler(signal.SIGTERM, stopping.set)
    async with service.import_engine.connect() as guard:
        ok = await guard.scalar(text("SELECT GET_LOCK(:name, 0)"), {"name": _WORKER_LOCK})
        if ok != 1:
            raise RuntimeError("已有导入 worker 正在运行")
        try:
            while not stopping.is_set():
                run = await next_run()
                if run is None:
                    await asyncio.sleep(0.5)
                elif run.status == service.RUN_RUNNING:
                    await service.execute_import_run(run.id)
                else:
                    await resume_validation(run, spool)
                owner = await guard.scalar(
                    text("SELECT IS_USED_LOCK(:name) = CONNECTION_ID()"), {"name": _WORKER_LOCK},
                )
                if owner != 1:
                    raise RuntimeError("导入 worker 已失去数据库锁")
        finally:
            await guard.scalar(text("SELECT RELEASE_LOCK(:name)"), {"name": _WORKER_LOCK})


if __name__ == "__main__":
    asyncio.run(main())
