"""Backup sidecar — daily SQLite snapshot loop for the NAS stack.

Why a compose service instead of host cron: UGOS has no Task Scheduler
GUI and no user crontab, and the 2026-07-02 outage showed host-level
anything (ACLs, container restart policies) can be yanked by a UGOS
update. A sidecar in the same compose file needs ZERO host setup, ships
with `deploy.ps1`, and `restart: always` resurrects it like the rest of
the stack.

为什么用 compose 服务而不是宿主机 cron:UGOS 既没有 Task Scheduler
图形界面,也没有用户级 crontab,而 2026-07-02 那次故障说明,任何
宿主机层面的东西(ACL、容器重启策略)都可能被一次 UGOS 更新连根拔起。
放在同一个 compose 文件里的 sidecar 服务完全不需要宿主机额外设置,
随 `deploy.ps1` 一起发布,`restart: always` 也会像栈里其他服务一样
让它自动复活。

Behavior:
  - One snapshot immediately on start (so every deploy day has one),
    then one per day at ~04:10 container time.
  - Snapshots via sqlite3's Online Backup API — safe against concurrent
    writers (a plain cp of a live WAL database is not).
  - The copy lands in a temporary file (.courses-<stamp>.db.partial) that
    does NOT match courses-*.db and is renamed to the final name only after
    the backup finished and both connections are closed. A write that fails
    halfway leaves nothing behind (the temp file plus any -journal/-wal/-shm
    beside it are removed and the error is re-raised), so a failed attempt
    never counts as "today's snapshot". Leftover temp files from a run that
    was killed mid-write are removed at the start of every snapshot.
  - A failed daily (scheduled) snapshot is retried the same day: 5 minutes
    (RETRY_DELAY_SECONDS) after each failure, at most MAX_RETRIES_PER_DAY
    retries; after those it gives up for the day and waits for the next
    04:10 run, which gets its own retries. The start-up snapshot and
    --once are NOT retried — they exit with an error and `restart: always`
    brings the container back.
  - Keeps the newest KEEP snapshots, deletes the rest.
  - Skips (with a log line) when a snapshot for today already exists,
    so container restarts don't pile up extras.

行为:
  - 启动时立即做一次快照(这样每个部署日都至少有一份),之后每天在
    容器本地时间约 04:10 做一次。
  - 通过 sqlite3 的 Online Backup API 做快照 —— 对并发写入是安全的
    (直接 cp 一个正在写入的 WAL 数据库文件则不安全)。
  - 拷贝先写进一个临时文件(.courses-<时间戳>.db.partial),它的名字
    不匹配 courses-*.db;只有备份写完、两个连接都关闭之后,才用
    os.replace() 改名成最终文件名。写到一半失败的快照不会留下任何东西
    (临时文件以及它旁边的 -journal/-wal/-shm 都会被删除,异常继续向上
    抛出),所以失败的尝试不会被当成"今天的快照"。每次快照开始时,也会
    清理上一次被中途杀掉的运行留下的临时文件。
  - 每天计划任务里的快照失败时,会在当天重试:每次失败后 5 分钟
    (RETRY_DELAY_SECONDS)再试,当天最多重试 MAX_RETRIES_PER_DAY 次;
    用尽之后今天放弃,继续等下一个 04:10(它有自己的重试次数)。启动时
    的那次快照和 --once 模式不重试 —— 失败就带错误退出,由
    `restart: always` 把容器重新拉起。
  - 只保留最新的 KEEP 份快照,其余全部删除。
  - 如果今天的快照已经存在就跳过(并打一行日志),这样容器重启不会
    堆出多余的快照。

Run (compose): python scripts/backup_daemon.py
One-shot mode (manual/testing): python scripts/backup_daemon.py --once

运行方式(compose):python scripts/backup_daemon.py
单次模式(手动 / 测试):python scripts/backup_daemon.py --once
"""

from __future__ import annotations

import argparse
import datetime as dt
import os
import sqlite3
import sys
import time
from pathlib import Path

DB_PATH = Path("/data/courses.db")
BACKUP_DIR = Path("/data/backups")
KEEP = 14
# 中文:保留最新的 14 份快照,其余的一律删除
DAILY_AT_HOUR = 4
DAILY_AT_MINUTE = 10
# 中文:每天 04:10(容器本地时间)执行一次
RETRY_DELAY_SECONDS = 300
# 中文:每天的快照失败后,隔 300 秒(5 分钟)再重试
MAX_RETRIES_PER_DAY = 3
# 中文:当天最多重试 3 次(加上 04:10 那次,一共最多尝试 4 次)


def _log(msg: str) -> None:
    # 中文:统一的日志输出:加时间戳前缀,并立即 flush(容器日志需要
    # 实时可见,不能被缓冲区攒着)。
    print(f"[backup] {dt.datetime.now().isoformat(timespec='seconds')} {msg}",
          flush=True)


def _cleanup_partials(*targets: Path) -> None:
    """Remove a temporary snapshot and any SQLite sidecar beside it.

    中文:删除临时快照文件,以及它旁边可能残留的 SQLite 附属文件
    (-journal / -wal / -shm);不存在的一律忽略。
    """
    for target in targets:
        for sidecar in (target,
                        target.with_name(target.name + "-journal"),
                        target.with_name(target.name + "-wal"),
                        target.with_name(target.name + "-shm")):
            sidecar.unlink(missing_ok=True)


def take_snapshot() -> Path | None:
    """One Online-Backup snapshot; returns the path (None when skipped
    because today's snapshot already exists).

    The copy is written to a temporary file inside BACKUP_DIR whose name does
    not match courses-*.db and only becomes the final snapshot once the
    backup has completed and both connections are closed — a write that dies
    halfway leaves no half-written snapshot behind (and therefore does not
    block the rest of the day).

    中文:执行一次 Online-Backup 快照;返回快照文件路径(若今天的快照
    已经存在因而被跳过,则返回 None)。

    拷贝先写到 BACKUP_DIR 里一个不匹配 courses-*.db 的临时文件;只有备份
    写完、两个连接都关闭之后,才改名成最终的快照文件名 —— 写到一半失败的
    拷贝不会留下半份快照(因此也不会挡住当天后续的快照)。
    """
    BACKUP_DIR.mkdir(parents=True, exist_ok=True)
    # A run killed mid-write (OOM, container restart) can leave its temp file
    # behind; sweep those before anything else.
    # 中文:被中途杀掉的运行(OOM、容器重启)可能把临时文件留在原地;
    # 在做任何别的事情之前先把它们清扫干净。
    for stale in BACKUP_DIR.glob(".courses-*.partial*"):
        _cleanup_partials(stale)
        _log(f"removed leftover partial snapshot: {stale.name}")

    today = dt.date.today().strftime("%Y%m%d")
    existing_today = sorted(BACKUP_DIR.glob(f"courses-{today}-*.db"))
    if existing_today:
        _log(f"snapshot for {today} already exists "
             f"({existing_today[-1].name}); skipping")
        return None

    # Every path is derived from the *current* BACKUP_DIR, at call time.
    # 中文:所有路径都在调用时从"当前"的 BACKUP_DIR 推导出来。
    stamp = dt.datetime.now().strftime("%Y%m%d-%H%M%S")
    dest = BACKUP_DIR / f"courses-{stamp}.db"
    tmp = BACKUP_DIR / f".courses-{stamp}.db.partial"
    src_con = None
    dst_con = None
    completed = False
    try:
        src_con = sqlite3.connect(DB_PATH)
        dst_con = sqlite3.connect(tmp)
        # Online Backup API (sqlite3.Connection.backup): copies page-by-page
        # under SQLite's own locking, so it's safe even while
        # /data/courses.db is being written by the API/ingest process — a
        # plain file copy of a live WAL database could grab a torn/
        # inconsistent snapshot.
        # 中文:Online Backup API(sqlite3.Connection.backup)在 SQLite 自身
        # 的加锁保护下逐页拷贝,因此即使 /data/courses.db 正被 API /
        # 摄取(ingest)进程写入,拷贝依然安全 —— 对处于 WAL 模式且正在
        # 写入的数据库做普通文件拷贝,则可能拿到一份撕裂 / 不一致的快照。
        with dst_con:
            src_con.backup(dst_con)
        completed = True
    finally:
        # Both connections close before the file is renamed, and a failed
        # copy wipes its temporary file (plus any journal/wal/shm) so nothing
        # half-written survives the failure.
        # 中文:两个连接都在改名之前关闭;失败的拷贝会抹掉自己的临时文件
        # (以及 journal/wal/shm),这样失败之后不会留下半份文件。
        if dst_con is not None:
            dst_con.close()
        if src_con is not None:
            src_con.close()
        if not completed:
            _cleanup_partials(tmp)
    os.replace(tmp, dest)
    _log(f"snapshot ok: {dest.name} "
         f"({dest.stat().st_size / 1_048_576:.1f} MB)")

    snapshots = sorted(BACKUP_DIR.glob("courses-*.db"))
    # Lexicographic sort on the "courses-YYYYMMDD-HHMMSS.db" naming scheme
    # equals chronological order, so slicing off everything but the last
    # KEEP entries and deleting the rest prunes the oldest snapshots first.
    # 中文:按 "courses-YYYYMMDD-HHMMSS.db" 这种命名方式做字典序排序,
    # 结果正好等价于按时间先后排序,所以只保留最后 KEEP 个、删除其余的,
    # 就能优先清理最旧的快照。
    for old in snapshots[:-KEEP]:
        old.unlink()
        _log(f"pruned: {old.name}")
    return dest


def _seconds_until_next_run() -> float:
    # 中文:算出距离下一次运行(容器本地时间 DAILY_AT_HOUR:DAILY_AT_MINUTE)
    # 还有多少秒;如果今天的这个时间点已经过去,就顺延到明天同一时间。
    now = dt.datetime.now()
    target = now.replace(hour=DAILY_AT_HOUR, minute=DAILY_AT_MINUTE,
                         second=0, microsecond=0)
    if target <= now:
        target += dt.timedelta(days=1)
    return (target - now).total_seconds()


def _daily_snapshot() -> None:
    """The scheduled (04:10) snapshot, retried the same day.

    A skip (today's snapshot already exists) counts as success. On failure:
    log it, wait RETRY_DELAY_SECONDS and try again, at most MAX_RETRIES_PER_DAY
    retries that day; after the last one log the give-up and return — the loop
    then waits for the next day's run, which gets its own retries. Never
    re-raises: the daemon loop must survive.

    中文:计划任务(04:10)的快照,失败时在当天重试。
    跳过(今天的快照已经存在)算成功。失败时:打日志、等 RETRY_DELAY_SECONDS
    再试,当天最多重试 MAX_RETRIES_PER_DAY 次;最后一次也失败就打"今天放弃"
    的日志并返回 —— 循环接着等第二天的计划任务(它有自己的重试次数)。
    绝不向外抛异常:守护进程的循环必须活着。
    """
    retries = 0
    while True:
        try:
            take_snapshot()
            return
        except Exception as e:  # noqa: BLE001 — the loop must survive
            # 中文:noqa: BLE001 —— 这里故意捕获所有异常,因为这个循环
            # 绝不能因为某一次快照失败就整体退出。
            _log(f"ERROR: snapshot failed: {type(e).__name__}: {e}")
            if retries >= MAX_RETRIES_PER_DAY:
                _log(f"giving up for today after {retries} retries; "
                     f"waiting for the next scheduled run")
                return
            retries += 1
            _log(f"retry {retries}/{MAX_RETRIES_PER_DAY} in "
                 f"{RETRY_DELAY_SECONDS}s")
            time.sleep(RETRY_DELAY_SECONDS)


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--once", action="store_true",
                    help="Take one snapshot and exit (manual/testing).")
    args = ap.parse_args()

    if not DB_PATH.exists():
        _log(f"ERROR: {DB_PATH} not found — is /data mounted?")
        return 1

    # Startup (and --once) is NOT retried: the exception propagates and
    # `restart: always` brings the container back.
    # 中文:启动时的那次快照(以及 --once)不重试:异常直接向上抛,
    # 由 `restart: always` 把容器重新拉起。
    take_snapshot()
    if args.once:
        return 0

    while True:
        wait = _seconds_until_next_run()
        _log(f"next run in {wait / 3600:.1f}h")
        time.sleep(wait)
        _daily_snapshot()


if __name__ == "__main__":
    sys.exit(main())
