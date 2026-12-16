"""UserRepository — Pydantic User <-> SQLite users table.

Mirrors CourseRepository pattern. Caller owns the connection.

模式与 CourseRepository 一致(镜像其写法)。连接(connection)由调用方持有
和管理。

Key method: `upsert_login()` is the single entry point the OAuth callback
uses. It either creates the row (first login) or just stamps last_login_at
+ refreshes display_name. Email/domain are required; we trust the OAuth
layer (api/google_oauth.py) to have already vetted them against the whitelist
before calling this. A login whose email already belongs to a different user_id
(compared without regard to case) raises EmailLinkedToOtherAccount before
anything is written.

关键方法:`upsert_login()` 是 OAuth 回调唯一的入口。它要么新建这一行
(首次登录),要么只是刷新 last_login_at + display_name(后续登录)。
email/domain 是必填的;这里信任 OAuth 层(api/google_oauth.py)在调用本方法前
已经用白名单校验过它们。若这个邮箱已经属于另一个 user_id(不区分大小写),
`upsert_login()` 在写任何东西之前抛出 EmailLinkedToOtherAccount:已有该邮箱的
账号原样不动,也不会建出第二个账号。

contribution_count is NOT touched by upsert_login — it's modified by
increment_contribution_count() when the user submits a Co-op record
(PLAN §6.4 give-to-get gate).

contribution_count 不会被 upsert_login 触碰 —— 它只在用户提交 Co-op
记录时,由 increment_contribution_count() 修改(对应 PLAN §6.4
"贡献换权限" / give-to-get 门槛机制)。
"""

from __future__ import annotations

import sqlite3

from schemas.user import User


class UserNotFound(LookupError):
    """Raised when a user_id is expected to exist but doesn't.

    中文:当某个 user_id 预期应该存在、但实际查无此记录时抛出。
    """


class EmailLinkedToOtherAccount(Exception):
    """Raised when a login's email already belongs to a different user_id, so the login is refused and nothing is
    written. The message names no account: no email, no user id, no display name.

    中文:当一次登录的邮箱已经属于另一个 user_id 时抛出——登录被拒,什么都不写。消息里不出现任何账号信息:没有邮箱、
    没有 user_id、没有显示名。
    """


class UserRepository:
    """Pydantic User <-> SQLite users table.

    中文:Pydantic 的 User 对象与 SQLite users 表之间的映射层。
    """

    def __init__(self, conn: sqlite3.Connection) -> None:
        self._conn = conn

    # === Read ===
    # 中文:读操作

    def get(self, user_id: str) -> User | None:
        row = self._conn.execute(
            "SELECT * FROM users WHERE user_id = ?", (user_id,),
        ).fetchone()
        return self._row_to_user(row) if row else None

    def get_by_email(self, email: str) -> User | None:
        row = self._conn.execute(
            "SELECT * FROM users WHERE email = ? COLLATE NOCASE", (email,),
        ).fetchone()
        return self._row_to_user(row) if row else None

    def exists(self, user_id: str) -> bool:
        return self._conn.execute(
            "SELECT 1 FROM users WHERE user_id = ?", (user_id,),
        ).fetchone() is not None

    def count(self) -> int:
        return int(
            self._conn.execute("SELECT COUNT(*) AS n FROM users").fetchone()["n"]
        )

    # === Write ===
    # 中文:写操作

    def upsert_login(
        self,
        *,
        user_id: str,
        email: str,
        domain: str,
        display_name: str | None = None,
    ) -> User:
        """Create the user row on first login OR refresh last_login_at +
        display_name on subsequent logins. Returns the persisted User.
        last_login_at never moves backwards: a login does not set it earlier
        than the time already stored.

        A login whose email already belongs to a DIFFERENT user_id (emails
        compared without regard to case) is refused with
        EmailLinkedToOtherAccount before anything is written: the account that
        has the email stays exactly as it is, and no second account is made.

        Caller is responsible for domain whitelist enforcement (see
        api.google_oauth.is_email_allowed) BEFORE calling this — the repo trusts
        what it gets.

        中文:首次登录时新建用户行,后续登录时只刷新 last_login_at +
        display_name。返回落库后的 User。last_login_at 只进不退:登录不会
        把它改得比库里已有的时间更早。

        若一次登录的邮箱已经属于另一个 user_id（邮箱不区分大小写比较）,在写任何东西之前就抛出
        EmailLinkedToOtherAccount:已有这个邮箱的账号原样不动,也不会建出第二个账号。

        调用方在调用本方法之前,必须自行完成域名白名单校验
        (参见 api.google_oauth.is_email_allowed)—— 本仓储无条件信任传入的数据。
        """
        # ON CONFLICT strategy: email/domain are always overwritten with the
        # fresh OAuth values; display_name uses COALESCE so a login event
        # that doesn't carry a display name (some OAuth flows omit it) never
        # blanks out a previously-seen name. last_login_at only moves
        # forward: MAX keeps a stored time that is already later than this
        # login's (a clock that ran ahead, say) instead of winding it back.
        # SQLite's multi-argument MAX returns NULL if any argument is NULL,
        # so the stored time goes through COALESCE first and a NULL one is
        # replaced by this login's time. The comparison is textual, which
        # orders the 'YYYY-MM-DD HH:MM:SS' text CURRENT_TIMESTAMP writes.
        # contribution_count is deliberately absent from this statement
        # entirely — a login must NEVER reset a user's earned contribution
        # count, so increment_contribution_count() is the only writer of
        # that column.
        # 中文:ON CONFLICT 策略 —— email/domain 每次都用本次 OAuth 拿到的
        # 新值覆盖;display_name 用 COALESCE,这样某次登录若没带显示名(部分
        # OAuth 流程会省略)也不会把之前记录下来的名字清空。last_login_at
        # 只进不退:库里的时间若已经比本次登录晚(比如时钟跑快了),MAX 会
        # 留住它,不会改回当前时间。SQLite 多参数的 MAX 碰到 NULL 就返回
        # NULL,所以旧值先过 COALESCE,为空时照常写入本次登录的时间。比较
        # 按文本进行,CURRENT_TIMESTAMP 写出的 'YYYY-MM-DD HH:MM:SS' 按文本
        # 排序就是时间先后。contribution_count 完全没有出现在这条语句里 ——
        # 登录绝不能重置用户已经攒下的贡献计数,只有
        # increment_contribution_count() 才能写这一列。
        # A login may not take an email another account already has: refuse it before writing anything, so the
        # account that owns the email is untouched and no second row appears. Emails compare case-insensitively, so
        # `Alice@husky.neu.edu` and `alice@husky.neu.edu` are the same email (the UNIQUE constraint on users.email is
        # case-sensitive, so it alone would let the second spelling through). The account's own email — in any case —
        # is not another account's email, so a plain re-login still goes through.
        # 中文:登录不能拿走另一个账号已经拥有的邮箱:在写任何东西之前拒绝它,于是拥有这个邮箱的账号原样不动,也不会
        # 多出第二行。邮箱不区分大小写比较,所以 `Alice@husky.neu.edu` 与 `alice@husky.neu.edu` 是同一个邮箱
        # （users.email 上的 UNIQUE 约束区分大小写,单靠它会放过第二种拼写）。账号自己的邮箱——无论什么大小写——不算
        # 别人的邮箱,所以普通重新登录照常通过。
        if self._conn.execute(
            "SELECT 1 FROM users WHERE email = ? COLLATE NOCASE AND user_id <> ?",
            (email, user_id),
        ).fetchone() is not None:
            raise EmailLinkedToOtherAccount

        self._conn.execute(
            """
            INSERT INTO users (
                user_id, email, domain, display_name, last_login_at
            ) VALUES (?, ?, ?, ?, CURRENT_TIMESTAMP)
            ON CONFLICT(user_id) DO UPDATE SET
                email         = excluded.email,
                domain        = excluded.domain,
                display_name  = COALESCE(excluded.display_name, users.display_name),
                last_login_at = MAX(
                    COALESCE(users.last_login_at, excluded.last_login_at),
                    excluded.last_login_at
                )
            """,
            (user_id, email, domain, display_name),
        )
        out = self.get(user_id)
        if out is None:
            # Race / DB bug — surface loudly rather than return None
            # 中文:并发竞态或数据库 bug —— 这里选择大声报错,而不是
            # 悄悄返回 None。
            raise UserNotFound(user_id)
        return out

    def increment_contribution_count(self, user_id: str) -> int:
        """+1 to contribution_count. Returns the new value.

        Used after a successful Co-op upload (PLAN §6.4 give-to-get gate).

        中文:把 contribution_count 加 1,返回新值。
        在用户成功上传一条 Co-op 记录后调用(PLAN §6.4 的"贡献换权限"
        / give-to-get 门槛机制)。
        """
        cur = self._conn.execute(
            "UPDATE users SET contribution_count = contribution_count + 1 "
            "WHERE user_id = ?",
            (user_id,),
        )
        if cur.rowcount == 0:
            raise UserNotFound(user_id)
        row = self._conn.execute(
            "SELECT contribution_count FROM users WHERE user_id = ?", (user_id,),
        ).fetchone()
        return int(row["contribution_count"])

    def delete(self, user_id: str) -> None:
        """Hard delete (cascades to user_unlocks via FK). Reserve for true
        cleanup — for retention, prefer leaving the row + scrubbing PII fields.

        中文:硬删除(通过外键级联删除 user_unlocks)。请只在真正需要清理
        数据时使用 —— 若是出于保留策略的考虑,更推荐保留该行、只清洗
        (scrub)其中的 PII 字段。
        """
        cur = self._conn.execute("DELETE FROM users WHERE user_id = ?", (user_id,))
        if cur.rowcount == 0:
            raise UserNotFound(user_id)

    # === Internal ===
    # 中文:内部实现细节

    @staticmethod
    def _row_to_user(row: sqlite3.Row) -> User:
        return User.model_validate(
            {
                "user_id": row["user_id"],
                "email": row["email"],
                "domain": row["domain"],
                "display_name": row["display_name"],
                "contribution_count": row["contribution_count"],
                "created_at": row["created_at"],
                "last_login_at": row["last_login_at"],
            }
        )


__all__ = ["EmailLinkedToOtherAccount", "UserNotFound", "UserRepository"]
