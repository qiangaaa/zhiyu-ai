"""PostgreSQL 适配自检：在目标机（或 api 容器）里验证连接、迁移、类型、时区、读写。

用法（容器内，工作目录 /app）：
    docker cp verify_pg.py <api容器>:/tmp/verify_pg.py
    docker compose exec api python /tmp/verify_pg.py

只读检查 + 事务内临时写入后回滚，不污染业务数据。
"""
from __future__ import annotations

import sys
import uuid
import re
from datetime import datetime, timezone
from pathlib import Path

from alembic.script import ScriptDirectory
from sqlalchemy import inspect, text

from app.core.config import settings
from app.core.database import get_engine

EXPECTED_TABLES = {
    "users", "user_settings", "workspaces", "model_providers", "models",
    "notifications", "audit_logs", "knowledge_bases", "documents", "document_chunks",
    "task_records", "general_kb_categories", "registration_invites", "app_settings",
    "assistants", "assistant_kb_bindings", "conversations", "messages",
    "conversation_summaries", "message_references", "system_notices",
    "friend_requests", "friendships", "user_blocks", "conversation_groups",
    "chat_attachments", "chat_attachment_chunks",
}
results: list[tuple[str, bool, str]] = []


def _default_value(raw) -> str:
    """Y10：去掉类型 cast 与引号后精确比较列默认值，避免 "0" 在 "10" 中子串误判。"""
    text = re.sub(r"::.*$", "", str(raw or "").strip()).strip("'\"")
    return text


def _current_alembic_head() -> str | None:
    """X6：从实际迁移目录读取 head，避免脚本里的版本字符串随迁移腐化。"""
    here = Path(__file__).resolve().parent
    candidates = (
        Path.cwd() / "alembic", here / "alembic", here / "server" / "alembic",
        here.parent / "alembic",
    )
    for directory in candidates:
        if (directory / "versions").is_dir():
            return ScriptDirectory(str(directory)).get_current_head()
    return None


def check(name: str, ok: bool, detail: str = "") -> None:
    """记录一条结论。"""
    results.append((name, bool(ok), detail))
    print(f"{'PASS' if ok else 'FAIL'}  {name}  {detail}")


def main() -> int:
    """执行自检。"""
    if not settings.is_postgres:
        print(f"当前 DATABASE_URL 不是 PostgreSQL（backend={settings.db_backend}），终止")
        return 2
    engine = get_engine()
    with engine.connect() as conn:
        version = conn.execute(text("select version()")).scalar()
        check("PG 连接成功", True, str(version)[:60])
        tz = conn.execute(text("show timezone")).scalar()
        check("会话时区为 UTC", str(tz).upper() == "UTC", f"timezone={tz}")

        ver = conn.execute(text("select version_num from alembic_version")).scalar()
        expected_head = _current_alembic_head()
        check(
            "迁移版本为当前 head",
            expected_head is not None and ver == expected_head,
            f"version={ver} expected={expected_head}",
        )

        tables = set(inspect(conn).get_table_names())
        missing = EXPECTED_TABLES - tables
        check("业务表齐全", not missing, f"missing={sorted(missing) if missing else '无'}")

        cols = {c["name"]: c for c in inspect(conn).get_columns("document_chunks")}
        emb = cols.get("embedding", {})
        check("embedding 列为 BYTEA", "BYTEA" in str(emb.get("type")).upper(), str(emb.get("type")))
        users_cols = {c["name"]: c for c in inspect(conn).get_columns("users")}
        created = str(users_cols.get("created_at", {}).get("type", "")).upper()
        check("created_at 为无时区 TIMESTAMP", "TIMESTAMP" in created and "TIME ZONE" not in created, created)
        gk_cols = {c["name"]: c for c in inspect(conn).get_columns("general_kb_categories")}
        check("enabled 为 BOOLEAN", "BOOLEAN" in str(gk_cols.get("enabled", {}).get("type")).upper(),
              str(gk_cols.get("enabled", {}).get("type")))
        insp = inspect(conn)
        cg_cols = {c["name"] for c in insp.get_columns("conversation_groups")}
        check(
            "conversation_groups 列齐全",
            {"id", "user_id", "name", "sort_order", "created_at", "updated_at"} <= cg_cols,
            f"missing={sorted({'id', 'user_id', 'name', 'sort_order', 'created_at', 'updated_at'} - cg_cols) or '无'}",
        )
        cg_uniques = {
            tuple(item["column_names"])
            for item in insp.get_unique_constraints("conversation_groups")
        }
        check("conversation_groups 用户内名称唯一", ("user_id", "name") in cg_uniques,
              str(sorted(cg_uniques)))
        conv_cols = {c["name"] for c in insp.get_columns("conversations")}
        check("conversations 含 pinned_at/group_id",
              {"pinned_at", "group_id"} <= conv_cols,
              f"missing={sorted({'pinned_at', 'group_id'} - conv_cols) or '无'}")
        group_fks = [
            fk for fk in insp.get_foreign_keys("conversations")
            if fk["constrained_columns"] == ["group_id"]
        ]
        check("group_id 外键 ON DELETE SET NULL",
              bool(group_fks) and group_fks[0]["options"].get("ondelete") == "SET NULL",
              str(group_fks[0]["options"] if group_fks else "无"))
        us_cols = {c["name"]: c for c in insp.get_columns("user_settings")}
        landing_default = str(us_cols.get("default_landing_page", {}).get("default", ""))
        check("default_landing_page 默认 chat", "chat" in landing_default.lower(), landing_default)
        portal_count = conn.execute(text(
            "select count(*) from user_settings where default_landing_page = 'portal'"
        )).scalar()
        check("存量 portal 已迁移为 chat", portal_count == 0, f"portal={portal_count}")

        att_cols = {c["name"]: c for c in insp.get_columns("chat_attachments")}
        att_required = {
            "id", "user_id", "conversation_id", "message_id", "filename", "mime_type",
            "kind", "size", "sort_order", "storage_path", "extracted_text",
            "summary", "chunk_count", "model_storage_path", "created_at",
        }
        check(
            "chat_attachments 列齐全",
            att_required <= set(att_cols),
            f"missing={sorted(att_required - set(att_cols)) or '无'}",
        )
        check(
            "chat_attachments.chunk_count 默认 0",
            _default_value(att_cols.get("chunk_count", {}).get("default")) == "0",
            str(att_cols.get("chunk_count", {}).get("default")),
        )
        for column_name, expected_default in (
            ("mime_type", "application/octet-stream"), ("kind", "file"),
            ("size", "0"), ("sort_order", "0"),
        ):
            default_text = str(att_cols.get(column_name, {}).get("default", ""))
            check(
                f"chat_attachments.{column_name} 默认 {expected_default}",
                _default_value(default_text) == expected_default, default_text,
            )
        att_fks = {
            (tuple(fk["constrained_columns"]), fk["referred_table"], fk["options"].get("ondelete"))
            for fk in insp.get_foreign_keys("chat_attachments")
        }
        check(
            "chat_attachments 用户/会话/消息外键 CASCADE",
            all((cols, table, "CASCADE") in att_fks for cols, table in (
                (("user_id",), "users"), (("conversation_id",), "conversations"),
                (("message_id",), "messages"),
            )),
            str(sorted(att_fks)),
        )
        chunk_cols = {c["name"]: c for c in insp.get_columns("chat_attachment_chunks")}
        chunk_required = {
            "id", "attachment_id", "chunk_index", "content", "token_count",
            "page_no", "section_title", "created_at",
        }
        check(
            "chat_attachment_chunks 列齐全",
            chunk_required <= set(chunk_cols),
            f"missing={sorted(chunk_required - set(chunk_cols)) or '无'}",
        )
        check(
            "chat_attachment_chunks.section_title 默认空串",
            "''" in str(chunk_cols.get("section_title", {}).get("default", "")),
            str(chunk_cols.get("section_title", {}).get("default")),
        )
        check(
            "chat_attachment_chunks.token_count 默认 0",
            _default_value(chunk_cols.get("token_count", {}).get("default")) == "0",
            str(chunk_cols.get("token_count", {}).get("default")),
        )
        att_indexes = {item["name"] for item in insp.get_indexes("chat_attachments")}
        chunk_indexes = {item["name"] for item in insp.get_indexes("chat_attachment_chunks")}
        check(
            "chat_attachments 3 个业务索引齐全",
            {
                "ix_chat_attachments_user_id", "ix_chat_attachments_conversation_id",
                "ix_chat_attachments_message_id",
            } <= att_indexes,
            str(sorted(att_indexes)),
        )
        check(
            "chat_attachment_chunks.attachment_id 索引",
            "ix_chat_attachment_chunks_attachment_id" in chunk_indexes,
            str(sorted(chunk_indexes)),
        )
        chunk_fks = {
            (tuple(fk["constrained_columns"]), fk["referred_table"], fk["options"].get("ondelete"))
            for fk in insp.get_foreign_keys("chat_attachment_chunks")
        }
        check(
            "chat_attachment_chunks 附件外键 CASCADE",
            (("attachment_id",), "chat_attachments", "CASCADE") in chunk_fks,
            str(sorted(chunk_fks)),
        )
        msg_cols = {c["name"]: c for c in insp.get_columns("messages")}
        check(
            "messages 含 attachment_context 可空列",
            "attachment_context" in msg_cols and msg_cols["attachment_context"].get("nullable") is True,
            str(msg_cols.get("attachment_context", {})),
        )
        doc_cols = {c["name"]: c for c in insp.get_columns("documents")}
        check(
            "documents 含文档级嵌入模型/维度快照",
            {"embedding_model", "embedding_dim"} <= set(doc_cols),
            f"missing={sorted({'embedding_model', 'embedding_dim'} - set(doc_cols)) or '无'}",
        )

    # 事务内写后回滚：验证写权限、UUID/时间戳/文本 JSON 列
    conn = engine.connect()
    trans = conn.begin()
    try:
        user_id = str(uuid.uuid4())
        name = f"__pg_verify_{user_id[:8]}"
        conn.execute(text(
            "insert into users (id, username, display_name, password_hash, role, status, created_at) "
            "values (:id, :name, 'PG自检', '!verify!', 'member', 'disabled', current_timestamp)"
        ), {"id": user_id, "name": name})
        row = conn.execute(text(
            "select role, status, created_at from users where id = :id"
        ), {"id": user_id}).mappings().one()
        check("临时用户写入/读取", row["role"] == "member" and row["status"] == "disabled",
              f"role={row['role']} status={row['status']}")
        delta = abs((datetime.now(timezone.utc).replace(tzinfo=None) - row["created_at"]).total_seconds())
        check("created_at 为 UTC 语义（±5 分钟）", delta < 300, f"delta={delta:.0f}s")

        conn.execute(text(
            "insert into user_settings (user_id, theme, language, notification_config, "
            "created_at, updated_at) values (:id, 'system', 'zh-CN', :cfg, "
            "current_timestamp, current_timestamp)"
        ), {"id": user_id, "cfg": '{"notify": true, "types": ["system"]}'})
        row_settings = conn.execute(text(
            "select default_landing_page, notification_config from user_settings "
            "where user_id = :id"
        ), {"id": user_id}).mappings().one()
        check("新用户默认落地页为 chat",
              row_settings["default_landing_page"] == "chat",
              str(row_settings["default_landing_page"]))
        cfg = row_settings["notification_config"]
        check("TEXT 存 JSON 往返", '"notify": true' in (cfg or ""), str(cfg)[:40])
    finally:
        trans.rollback()
        conn.close()

    fail = [x for x in results if not x[1]]
    print(f"\n==== SUMMARY ==== {len(results) - len(fail)}/{len(results)} passed")
    for name, _, detail in fail:
        print(f"FAILED: {name} :: {detail}")
    return 1 if fail else 0


if __name__ == "__main__":
    sys.exit(main())
