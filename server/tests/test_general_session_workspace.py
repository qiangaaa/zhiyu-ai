"""通用对话会话工作区：置顶、分组、批量与续写（docs/35 第 7、10 节）。

覆盖：PATCH title/pin/unpin/move_group、列表排序、分组列表/创建/重名/计数、
批量 delete/move/pin/unpin 与越权/限额、fork 复制全部消息与引用、审计动作、
旧只传 title 的 PATCH 兼容，以及默认落地页 chat / portal 移除。
"""
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import select

from app.core.config import settings
from app.core.database import get_db
from app.models import (
    AuditLog,
    Conversation,
    ConversationGroup,
    ConversationSummary,
    Message,
    MessageReference,
)
from app.models.base import new_id

GENERAL = "/api/v1/general"
USER = "/api/v1/user"


def _login(client, username, password):
    """登录并返回携带 access_token 的请求头。"""
    r = client.post("/api/v1/auth/login", json={"username": username, "password": password})
    assert r.status_code == 200, r.text
    return {"Authorization": f"Bearer {r.json()['data']['access_token']}"}


def _db(client):
    """取与测试客户端同库的 Session，用完需 close。"""
    gen = client.app.dependency_overrides[get_db]()
    return next(gen)


def _register_user(client, username, password="Other@1234"):
    """注册普通用户并返回登录头，供跨用户隔离测试使用。"""
    r = client.post("/api/v1/auth/register", json={
        "username": username, "display_name": "工作区测试用户", "password": password,
        "invite_code": settings.registration_invite_code,
        "security_question": "测试", "security_answer": "答案",
    })
    assert r.status_code == 200, r.text
    return _login(client, username, password)


def _new_session(client, headers, title=None):
    """通过接口创建通用会话并返回 session id。"""
    body = {"title": title} if title else {}
    r = client.post(f"{GENERAL}/sessions", json=body, headers=headers)
    assert r.status_code == 200, r.text
    return r.json()["data"]["id"]


def _create_group(client, headers, name):
    """通过接口创建分组并返回分组 id。"""
    r = client.post(f"{GENERAL}/groups", json={"name": name}, headers=headers)
    assert r.status_code == 200, r.text
    return r.json()["data"]["id"]


def _seed_conversation(
    client,
    user_id,
    *,
    title="种子会话",
    kind="general",
    assistant_id=None,
    group_id=None,
    pinned_at=None,
    last_active_at=None,
    summary=None,
    summary_up_to=None,
    summary_version=0,
):
    """直接落一条会话，便于精确构造排序、分组与 fork 场景。"""
    now = datetime.now(UTC).replace(tzinfo=None)
    db = _db(client)
    try:
        conversation = Conversation(
            id=new_id(), user_id=user_id, assistant_id=assistant_id, kind=kind,
            title=title, group_id=group_id, pinned_at=pinned_at,
            last_active_at=last_active_at or now, created_at=now, updated_at=now,
            summary=summary, summary_up_to=summary_up_to, summary_version=summary_version,
        )
        db.add(conversation)
        db.commit()
        return conversation.id
    finally:
        db.close()


def _seed_message(client, conversation_id, *, content="消息", role="user", **extra):
    """直接落一条消息（可带 reasoning/token/is_compacted/params 等字段）。"""
    db = _db(client)
    try:
        message = Message(
            id=new_id(), conversation_id=conversation_id, role=role, content=content,
            created_at=extra.pop("created_at", None)
            or datetime.now(UTC).replace(tzinfo=None),
            **extra,
        )
        db.add(message)
        db.commit()
        return message.id
    finally:
        db.close()


def _audit_rows(client, action=None, target_id=None):
    """按动作/目标读取通用对话相关审计记录，用于断言动作与内容边界。"""
    db = _db(client)
    try:
        stmt = select(AuditLog).where(AuditLog.action.like("general.%"))
        if action is not None:
            stmt = stmt.where(AuditLog.action == action)
        if target_id is not None:
            stmt = stmt.where(AuditLog.target_id == target_id)
        return list(db.execute(stmt).scalars().all())
    finally:
        db.close()


@pytest.fixture
def env(client, seeded_admin):
    """主用户（管理员）与另一普通用户的登录头，供隔离/越权用例复用。"""
    return {
        "h": _login(client, "admin", seeded_admin["password"]),
        "h_other": _register_user(client, "ws_other"),
        "admin_id": seeded_admin["id"],
    }


def test_landing_defaults_to_chat_and_portal_rejected(client, env):
    """新用户/管理员默认 chat；旧 portal 值被拒；studio 与 admin 仍可保存。"""
    h_admin, h_other = env["h"], env["h_other"]
    # 管理员由 conftest 直接建 UserSettings，走模型默认值 chat；注册用户也默认 chat。
    assert client.get(f"{USER}/settings", headers=h_admin).json()["data"][
        "default_landing_page"
    ] == "chat"
    assert client.get(f"{USER}/settings", headers=h_other).json()["data"][
        "default_landing_page"
    ] == "chat"
    # portal 已从枚举移除：写入直接 422，原值不变。
    rejected = client.patch(
        f"{USER}/settings", json={"default_landing_page": "portal"}, headers=h_admin
    )
    assert rejected.status_code == 422
    assert client.get(f"{USER}/settings", headers=h_admin).json()["data"][
        "default_landing_page"
    ] == "chat"
    # 用户已选的 studio 与管理员 admin 均保留。
    for landing in ("studio", "admin"):
        saved = client.patch(
            f"{USER}/settings", json={"default_landing_page": landing}, headers=h_admin
        )
        assert saved.status_code == 200, saved.text
        assert saved.json()["data"]["default_landing_page"] == landing


def test_patch_title_only_compatible_with_old_client(client, env):
    """旧客户端只传 title 的 PATCH 仍可用，并只写 rename 审计。"""
    h = env["h"]
    sid = _new_session(client, h, "原始标题")
    renamed = client.patch(f"{GENERAL}/sessions/{sid}", json={"title": "  新标题  "}, headers=h)
    assert renamed.status_code == 200, renamed.text
    data = renamed.json()["data"]
    assert data["title"] == "新标题"
    assert data["pinned_at"] is None and data["group_id"] is None
    # 只记录 create 与 rename，没有 pin/move 等误报。
    actions = [row.action for row in _audit_rows(client, target_id=sid)]
    assert actions.count("general.session.rename") == 1
    assert set(actions) <= {"general.session.create", "general.session.rename"}
    # 空补丁、空白标题、超长标题、显式 null 均 422 且不落库。
    for bad_body in (
        {}, {"title": "   "}, {"title": "长" * 101}, {"title": None}, {"pinned": None},
    ):
        assert client.patch(
            f"{GENERAL}/sessions/{sid}", json=bad_body, headers=h
        ).status_code == 422
    assert client.get(f"{GENERAL}/sessions/{sid}", headers=h).json()["data"][
        "title"
    ] == "新标题"


def test_patch_pin_unpin_and_list_order(client, env):
    """置顶写当前 UTC-naive 时间、取消置顶清空；列表置顶优先、再按活跃倒序。"""
    h = env["h"]
    now = datetime.now(UTC).replace(tzinfo=None)
    s1 = _seed_conversation(
        client, env["admin_id"], title="置顶A", last_active_at=now - timedelta(hours=4)
    )
    s2 = _seed_conversation(
        client, env["admin_id"], title="最近活跃", last_active_at=now - timedelta(hours=1)
    )
    s3 = _seed_conversation(
        client, env["admin_id"], title="置顶B", last_active_at=now - timedelta(hours=2)
    )
    s4 = _seed_conversation(
        client, env["admin_id"], title="未置顶旧", last_active_at=now - timedelta(hours=3)
    )
    before = datetime.now(UTC).replace(tzinfo=None)
    pinned_a = client.patch(f"{GENERAL}/sessions/{s1}", json={"pinned": True}, headers=h)
    pinned_b = client.patch(f"{GENERAL}/sessions/{s3}", json={"pinned": True}, headers=h)
    assert pinned_a.status_code == 200 and pinned_b.status_code == 200
    for resp in (pinned_a, pinned_b):
        pinned_at = datetime.fromisoformat(resp.json()["data"]["pinned_at"])
        # 库内时间应为 UTC-naive，与当前时间相差不超过 2 秒。
        assert pinned_at >= before - timedelta(seconds=2)
        assert pinned_at <= datetime.now(UTC).replace(tzinfo=None) + timedelta(seconds=2)

    # 显式写入可区分的 pinned_at：s3 比 s1 更新，置顶内部应按 pinned_at 倒序。
    db = _db(client)
    try:
        db.get(Conversation, s1).pinned_at = now - timedelta(minutes=10)
        db.get(Conversation, s3).pinned_at = now - timedelta(minutes=5)
        db.commit()
    finally:
        db.close()

    listed = client.get(f"{GENERAL}/sessions", headers=h).json()["data"]
    assert [item["id"] for item in listed] == [s3, s1, s2, s4]
    assert all(item["pinned_at"] is not None for item in listed[:2])
    assert all(item["pinned_at"] is None for item in listed[2:])

    # 重复置顶幂等：pinned_at 不变、不追加审计。
    pinned_before = client.get(f"{GENERAL}/sessions/{s1}", headers=h).json()["data"]["pinned_at"]
    again = client.patch(f"{GENERAL}/sessions/{s1}", json={"pinned": True}, headers=h)
    assert again.status_code == 200
    assert again.json()["data"]["pinned_at"] == pinned_before
    assert len(_audit_rows(client, action="general.session.pin", target_id=s1)) == 1

    # 取消置顶 s3：pinned_at 清空，未置顶项回到按 last_active_at 倒序。
    unpinned = client.patch(f"{GENERAL}/sessions/{s3}", json={"pinned": False}, headers=h)
    assert unpinned.status_code == 200 and unpinned.json()["data"]["pinned_at"] is None
    listed = client.get(f"{GENERAL}/sessions", headers=h).json()["data"]
    # 未置顶项按活跃时间：s2(-1h) → s3(-2h) → s4(-3h)。
    assert [item["id"] for item in listed] == [s1, s2, s3, s4]
    # 再取消一次（已是未置顶）幂等，不追加审计。
    assert client.patch(f"{GENERAL}/sessions/{s3}", json={"pinned": False}, headers=h).status_code == 200
    assert len(_audit_rows(client, action="general.session.unpin", target_id=s3)) == 1
    assert len(_audit_rows(client, action="general.session.pin")) == 2


def test_patch_move_group_and_ungroup(client, env):
    """移动到分组/移回未分组写 move_group 审计；分组计数随动。"""
    h = env["h"]
    sid = _new_session(client, h, "待分组")
    gid = _create_group(client, h, "学习")
    moved = client.patch(f"{GENERAL}/sessions/{sid}", json={"group_id": gid}, headers=h)
    assert moved.status_code == 200, moved.text
    assert moved.json()["data"]["group_id"] == gid
    groups = client.get(f"{GENERAL}/groups", headers=h).json()["data"]
    assert [(g["id"], g["session_count"]) for g in groups] == [(gid, 1)]

    # 显式传 null 表示移回未分组。
    ungrouped = client.patch(f"{GENERAL}/sessions/{sid}", json={"group_id": None}, headers=h)
    assert ungrouped.status_code == 200 and ungrouped.json()["data"]["group_id"] is None
    assert client.get(f"{GENERAL}/groups", headers=h).json()["data"][0]["session_count"] == 0
    actions = [row.action for row in _audit_rows(client, target_id=sid)]
    assert actions.count("general.session.move_group") == 2

    # 重复移动到同一分组（含未分组）按实际变更处理，不再追加审计。
    assert client.patch(
        f"{GENERAL}/sessions/{sid}", json={"group_id": None}, headers=h
    ).status_code == 200
    assert [row.action for row in _audit_rows(client, target_id=sid)].count(
        "general.session.move_group"
    ) == 2


def test_patch_combined_title_pin_group(client, env):
    """一次 PATCH 同时改 title/pinned/group_id：全部生效并各写一条审计。"""
    h = env["h"]
    sid = _new_session(client, h, "组合前")
    gid = _create_group(client, h, "组合分组")
    combined = client.patch(
        f"{GENERAL}/sessions/{sid}",
        json={"title": "组合后", "pinned": True, "group_id": gid}, headers=h,
    )
    assert combined.status_code == 200, combined.text
    data = combined.json()["data"]
    assert data["title"] == "组合后"
    assert data["pinned_at"] is not None
    assert data["group_id"] == gid
    actions = {row.action for row in _audit_rows(client, target_id=sid)}
    assert {
        "general.session.rename", "general.session.pin", "general.session.move_group",
    } <= actions


def test_patch_rejects_invalid_or_foreign_group(client, env):
    """他人分组/不存在分组一律 404；混合请求整体失败不留部分变更。"""
    h, h_other = env["h"], env["h_other"]
    sid = _new_session(client, h, "我的会话")
    other_gid = _create_group(client, h_other, "他人分组")
    for bad_gid in (other_gid, "no-such-group"):
        r = client.patch(f"{GENERAL}/sessions/{sid}", json={"group_id": bad_gid}, headers=h)
        assert r.status_code == 404
        assert r.json()["message"] == "分组不存在"
    detail = client.get(f"{GENERAL}/sessions/{sid}", headers=h).json()["data"]
    assert detail["group_id"] is None
    assert not [row for row in _audit_rows(client, target_id=sid) if row.action.endswith(
        "move_group"
    )]

    # 合法 title + 非法 group：先校验分组，整体失败，标题不被修改、不写 rename 审计。
    mixed = client.patch(
        f"{GENERAL}/sessions/{sid}", json={"title": "不应生效", "group_id": other_gid},
        headers=h,
    )
    assert mixed.status_code == 404
    detail = client.get(f"{GENERAL}/sessions/{sid}", headers=h).json()["data"]
    assert detail["title"] == "我的会话"
    assert not [row for row in _audit_rows(client, target_id=sid) if row.action.endswith(
        "rename"
    )]


def test_cross_user_and_studio_sessions_rejected_everywhere(client, env):
    """跨用户/工作室会话在 PATCH、fork、批量接口一律 404，且不产生任何改动。"""
    h, h_other = env["h"], env["h_other"]
    my_general = _new_session(client, h, "我的通用会话")
    my_studio = _seed_conversation(client, env["admin_id"], title="我的工作室会话", kind="studio")

    # 他人访问我的通用/工作室会话：改名、fork、批量均 404。
    for sid in (my_general, my_studio):
        assert client.patch(
            f"{GENERAL}/sessions/{sid}", json={"title": "越权"}, headers=h_other
        ).status_code == 404
        assert client.post(f"{GENERAL}/sessions/{sid}/fork", headers=h_other).status_code == 404
        batch = client.post(
            f"{GENERAL}/sessions/batch", json={"ids": [sid], "action": "delete"}, headers=h_other
        )
        assert batch.status_code == 404

    # 自己的工作室会话走通用工作区接口同样 404（kind 严格隔离）。
    assert client.patch(
        f"{GENERAL}/sessions/{my_studio}", json={"title": "越权"}, headers=h
    ).status_code == 404
    assert client.post(f"{GENERAL}/sessions/{my_studio}/fork", headers=h).status_code == 404
    assert client.post(
        f"{GENERAL}/sessions/batch", json={"ids": [my_studio], "action": "pin"}, headers=h
    ).status_code == 404

    # 列表仍只含自己的 general 会话；失败操作不产生审计。
    assert [item["id"] for item in client.get(f"{GENERAL}/sessions", headers=h).json()[
        "data"
    ]] == [my_general]
    assert client.get(f"{GENERAL}/sessions", headers=h_other).json()["data"] == []
    assert _audit_rows(client, action="general.session.fork") == []
    assert _audit_rows(client, action="general.session.batch_delete") == []
    # 越权失败不改动目标会话。
    detail = client.get(f"{GENERAL}/sessions/{my_general}", headers=h).json()["data"]
    assert detail["title"] == "我的通用会话"


def test_groups_create_conflict_list_counts_and_order(client, env):
    """分组创建 1–40 字、同用户重名 409、含 session_count、按 sort_order 排序。"""
    h, h_other = env["h"], env["h_other"]
    study = _create_group(client, h, "  学习  ")
    work = _create_group(client, h, "工作")

    # 名称去空白后重名 → 409；同名分组可跨用户存在。
    duplicate = client.post(f"{GENERAL}/groups", json={"name": "学习"}, headers=h)
    assert duplicate.status_code == 409
    assert duplicate.json()["message"] == "分组名称已存在"
    other_same = _create_group(client, h_other, "学习")
    assert other_same != study

    groups = client.get(f"{GENERAL}/groups", headers=h).json()["data"]
    # O1：sort_order/created_at 相同时按 id ASC 稳定排序，不再依赖随机 UUID 插入顺序。
    assert [g["id"] for g in groups] == sorted([study, work])
    assert [g["session_count"] for g in groups] == [0, 0]
    assert all({"id", "name", "sort_order", "session_count"} <= set(g) for g in groups)

    # 会话分别移入两个分组；未分组会话不计入任何分组。
    s1 = _new_session(client, h, "会话一")
    s2 = _new_session(client, h, "会话二")
    _new_session(client, h, "未分组")
    client.patch(f"{GENERAL}/sessions/{s1}", json={"group_id": study}, headers=h)
    client.patch(f"{GENERAL}/sessions/{s2}", json={"group_id": work}, headers=h)
    groups = client.get(f"{GENERAL}/groups", headers=h).json()["data"]
    assert {g["id"]: g["session_count"] for g in groups} == {study: 1, work: 1}

    # 他人只看到自己的分组，且不统计别人的会话。
    other_groups = client.get(f"{GENERAL}/groups", headers=h_other).json()["data"]
    assert [(g["id"], g["session_count"]) for g in other_groups] == [(other_same, 0)]

    # 分组按 sort_order、创建时间升序：调大「学习」后「工作」排前。
    db = _db(client)
    try:
        db.get(ConversationGroup, study).sort_order = 2
        db.get(ConversationGroup, work).sort_order = 1
        db.commit()
    finally:
        db.close()
    ordered = client.get(f"{GENERAL}/groups", headers=h).json()["data"]
    assert [g["id"] for g in ordered] == [work, study]

    # 创建审计：每个分组一条 general.group.create，target_type=conversation_group。
    audits = _audit_rows(client, action="general.group.create")
    assert {row.target_id for row in audits} == {study, work, other_same}
    assert all(row.target_type == "conversation_group" for row in audits)

    # 名称边界：空、纯空格、超过 40 字均 422。
    for bad_name in ("", "   ", "长" * 41):
        assert client.post(
            f"{GENERAL}/groups", json={"name": bad_name}, headers=h
        ).status_code == 422


def test_group_rename_and_delete_moves_sessions_to_ungrouped(client, env):
    """分组成员可重名校验、重命名；删除分组会把会话移回未分组并写审计。"""
    h, h_other = env["h"], env["h_other"]
    group_id = _create_group(client, h, "学习")
    sid = _new_session(client, h, "分组内会话")
    assert client.patch(
        f"{GENERAL}/sessions/{sid}", json={"group_id": group_id}, headers=h
    ).status_code == 200

    renamed = client.patch(
        f"{GENERAL}/groups/{group_id}", json={"name": "  深度研究  "}, headers=h
    )
    assert renamed.status_code == 200
    assert renamed.json()["data"]["name"] == "深度研究"
    assert renamed.json()["data"]["session_count"] == 1

    # 同一用户改成重名分组返回 409，名称边界仍由请求模型校验。
    work_id = _create_group(client, h, "工作")
    duplicate = client.patch(
        f"{GENERAL}/groups/{group_id}", json={"name": "工作"}, headers=h
    )
    assert duplicate.status_code == 409
    assert duplicate.json()["message"] == "分组名称已存在"
    assert client.patch(
        f"{GENERAL}/groups/{group_id}", json={"name": "   "}, headers=h
    ).status_code == 422

    # 跨用户不能重命名或删除分组。
    assert client.patch(
        f"{GENERAL}/groups/{group_id}", json={"name": "越权"}, headers=h_other
    ).status_code == 404
    assert client.delete(f"{GENERAL}/groups/{group_id}", headers=h_other).status_code == 404

    deleted = client.delete(f"{GENERAL}/groups/{group_id}", headers=h)
    assert deleted.status_code == 200
    assert deleted.json()["data"]["moved_sessions"] == 1
    groups = client.get(f"{GENERAL}/groups", headers=h).json()["data"]
    assert group_id not in [group["id"] for group in groups]
    messages = client.get(f"{GENERAL}/sessions/{sid}", headers=h).json()["data"]
    assert messages["group_id"] is None
    assert _create_group(client, h, "深度研究") != group_id

    audits = _audit_rows(client, action="general.group.update")
    assert any(row.target_id == group_id and row.detail == {"name": "深度研究"} for row in audits)
    deletes = _audit_rows(client, action="general.group.delete")
    assert any(row.target_id == group_id and row.detail == {"moved_sessions": 1} for row in deletes)
    assert work_id in [group["id"] for group in groups]


def test_batch_delete_cleans_messages_refs_and_audits(client, env):
    """批量删除：整批校验、清理消息/引用/摘要、写 batch_delete 审计且不含正文。"""
    h = env["h"]
    now = datetime.now(UTC).replace(tzinfo=None)
    keep = _new_session(client, h, "保留会话")
    victim1 = _new_session(client, h, "待删一")
    victim2 = _new_session(client, h, "待删二")
    secret = "绝密消息正文-不应进入审计"
    ref_secret = "引用片段秘密"

    # 给 victim1 落消息、引用与摘要，验证级联清理。
    db = _db(client)
    try:
        msg = Message(
            id=new_id(), conversation_id=victim1, role="assistant", content=secret,
            created_at=now,
        )
        db.add(msg)
        db.flush()
        msg_id = msg.id
        db.add(MessageReference(
            id=new_id(), message_id=msg_id, document_id="doc-x", chunk_id="chunk-x",
            page_no=1, snippet=ref_secret, filename="资料.pdf", score=0.5, created_at=now,
        ))
        db.add(ConversationSummary(
            id=new_id(), conversation_id=victim1, summary="摘要", covered_up_to=msg_id,
            created_at=now,
        ))
        db.commit()
    finally:
        db.close()

    r = client.post(
        f"{GENERAL}/sessions/batch",
        json={"ids": [victim1, victim2], "action": "delete"}, headers=h,
    )
    assert r.status_code == 200, r.text
    assert r.json()["data"] == {
        "action": "delete", "deleted": 2, "affected": 2, "ids": [victim1, victim2],
    }

    # 会话、消息、引用与摘要均被清理；保留会话不受影响。
    assert client.get(f"{GENERAL}/sessions/{victim1}", headers=h).status_code == 404
    assert client.get(f"{GENERAL}/sessions/{victim2}", headers=h).status_code == 404
    assert [item["id"] for item in client.get(f"{GENERAL}/sessions", headers=h).json()[
        "data"
    ]] == [keep]
    db = _db(client)
    try:
        assert db.execute(
            select(Message).where(Message.conversation_id == victim1)
        ).scalars().all() == []
        assert db.execute(
            select(MessageReference).where(MessageReference.message_id == msg_id)
        ).scalars().all() == []
        assert db.execute(
            select(ConversationSummary).where(ConversationSummary.conversation_id == victim1)
        ).scalars().all() == []
    finally:
        db.close()

    audits = _audit_rows(client, action="general.session.batch_delete")
    assert len(audits) == 1
    assert audits[0].target_type == "session"
    assert audits[0].detail["ids"] == [victim1, victim2]
    # 审计只记 ID/动作，不写消息正文与引用片段。
    assert secret not in str(audits[0].detail)
    assert ref_secret not in str(audits[0].detail)


def test_batch_move_validation_and_ungroup(client, env):
    """批量移动：缺 group_id 400、非法/他人分组 404 整批不生效、null 移回未分组。"""
    h, h_other = env["h"], env["h_other"]
    gid = _create_group(client, h, "项目")
    other_gid = _create_group(client, h_other, "他人项目")
    s1 = _new_session(client, h, "一")
    s2 = _new_session(client, h, "二")

    # move 必须显式带 group_id（移到未分组传 null）。
    missing = client.post(
        f"{GENERAL}/sessions/batch", json={"ids": [s1], "action": "move"}, headers=h
    )
    assert missing.status_code == 400
    # 非法/他人分组 404，整批不生效。
    for bad_gid in ("no-such-group", other_gid):
        r = client.post(
            f"{GENERAL}/sessions/batch",
            json={"ids": [s1, s2], "action": "move", "group_id": bad_gid}, headers=h,
        )
        assert r.status_code == 404
    listed = {item["id"]: item for item in client.get(f"{GENERAL}/sessions", headers=h).json()[
        "data"
    ]}
    assert listed[s1]["group_id"] is None and listed[s2]["group_id"] is None

    moved = client.post(
        f"{GENERAL}/sessions/batch",
        json={"ids": [s1, s2], "action": "move", "group_id": gid}, headers=h,
    )
    assert moved.status_code == 200
    assert moved.json()["data"] == {
        "action": "move", "updated": 2, "affected": 2, "ids": [s1, s2],
    }
    assert client.get(f"{GENERAL}/groups", headers=h).json()["data"][0]["session_count"] == 2

    # 重复移动到同一分组幂等：affected=0 且不追加审计。
    again = client.post(
        f"{GENERAL}/sessions/batch",
        json={"ids": [s1, s2], "action": "move", "group_id": gid}, headers=h,
    )
    assert again.json()["data"] == {
        "action": "move", "updated": 0, "affected": 0, "ids": [],
    }
    assert len(_audit_rows(client, action="general.session.batch_move")) == 1

    # 批量移回未分组（group_id=null）。
    cleared = client.post(
        f"{GENERAL}/sessions/batch",
        json={"ids": [s1, s2], "action": "move", "group_id": None}, headers=h,
    )
    assert cleared.json()["data"] == {
        "action": "move", "updated": 2, "affected": 2, "ids": [s1, s2],
    }
    assert all(
        item["group_id"] is None
        for item in client.get(f"{GENERAL}/sessions", headers=h).json()["data"]
    )
    moved_audits = _audit_rows(client, action="general.session.batch_move")
    first_move = [row for row in moved_audits if row.detail.get("group_id") == gid]
    assert len(first_move) == 1 and first_move[0].detail["ids"] == [s1, s2]
    second_move = [row for row in moved_audits if row.detail.get("group_id") is None]
    assert len(second_move) == 1


def test_batch_pin_unpin_idempotent(client, env):
    """批量置顶/取消置顶只对状态变化的会话生效，并分别写审计。"""
    h = env["h"]
    s1 = _new_session(client, h, "一")
    s2 = _new_session(client, h, "二")

    pin = client.post(
        f"{GENERAL}/sessions/batch", json={"ids": [s1, s2], "action": "pin"}, headers=h
    )
    assert pin.status_code == 200
    assert pin.json()["data"] == {
        "action": "pin", "updated": 2, "affected": 2, "ids": [s1, s2],
    }
    listed = {item["id"]: item for item in client.get(f"{GENERAL}/sessions", headers=h).json()[
        "data"
    ]}
    assert listed[s1]["pinned_at"] is not None and listed[s2]["pinned_at"] is not None

    # 重复置顶幂等：affected=0 且不追加审计。
    again = client.post(
        f"{GENERAL}/sessions/batch", json={"ids": [s1, s2], "action": "pin"}, headers=h
    )
    assert again.json()["data"] == {
        "action": "pin", "updated": 0, "affected": 0, "ids": [],
    }
    assert len(_audit_rows(client, action="general.session.batch_pin")) == 1

    # 只取消其中一条，再全部取消。
    partial = client.post(
        f"{GENERAL}/sessions/batch", json={"ids": [s1], "action": "unpin"}, headers=h
    )
    assert partial.json()["data"] == {
        "action": "unpin", "updated": 1, "affected": 1, "ids": [s1],
    }
    rest = client.post(
        f"{GENERAL}/sessions/batch", json={"ids": [s1, s2], "action": "unpin"}, headers=h
    )
    assert rest.json()["data"] == {
        "action": "unpin", "updated": 1, "affected": 1, "ids": [s2],
    }
    listed = {item["id"]: item for item in client.get(f"{GENERAL}/sessions", headers=h).json()[
        "data"
    ]}
    assert listed[s1]["pinned_at"] is None and listed[s2]["pinned_at"] is None
    assert len(_audit_rows(client, action="general.session.batch_unpin")) == 2


def test_batch_validation_ownership_and_limits(client, env):
    """批量操作：空 ids/超 100/非法 action 422；混入越权/工作室/不存在会话整批 404。"""
    h, h_other = env["h"], env["h_other"]
    mine = _new_session(client, h, "我的")
    other_sid = _new_session(client, h_other, "他人的")
    studio = _seed_conversation(client, env["admin_id"], title="工作室会话", kind="studio")

    assert client.post(
        f"{GENERAL}/sessions/batch", json={"ids": [], "action": "delete"}, headers=h
    ).status_code == 422
    assert client.post(
        f"{GENERAL}/sessions/batch", json={"ids": [mine] * 101, "action": "delete"}, headers=h
    ).status_code == 422
    assert client.post(
        f"{GENERAL}/sessions/batch", json={"ids": [mine], "action": "rename"}, headers=h
    ).status_code == 422

    # 混入他人会话/工作室会话/不存在会话：整批 404，自己的会话保持原样。
    for bad_ids in ([mine, other_sid], [mine, studio], [mine, "no-such-session"]):
        r = client.post(
            f"{GENERAL}/sessions/batch", json={"ids": bad_ids, "action": "delete"}, headers=h
        )
        assert r.status_code == 404
    assert client.get(f"{GENERAL}/sessions/{mine}", headers=h).status_code == 200
    assert _audit_rows(client, action="general.session.batch_delete") == []

    # 上限 100 条（这里用 100 个重复合法 id）可执行，去重后只处理 1 条。
    max_ids = [mine] * 100
    r = client.post(
        f"{GENERAL}/sessions/batch", json={"ids": max_ids, "action": "pin"}, headers=h
    )
    assert r.status_code == 200
    assert r.json()["data"] == {
        "action": "pin", "updated": 1, "affected": 1, "ids": [mine],
    }


def test_fork_copies_all_messages_and_references(client, env):
    """fork 复制全部消息/引用全部字段，继承标题/assistant/分组，不置顶且清空摘要。"""
    h = env["h"]
    gid = _create_group(client, h, "续写分组")
    # 构造 assistant_id 非空的通用会话，验证 fork 同源保留（一般为 null）。
    assistant_id = client.post(
        "/api/v1/assistants", json={"name": "续写来源应用"}, headers=h
    ).json()["data"]["id"]
    now = datetime.now(UTC).replace(tzinfo=None)
    base = now - timedelta(days=2)

    # 种子：源会话带摘要、分组、置顶；消息覆盖 reasoning/token/is_compacted/params。
    db = _db(client)
    try:
        source = Conversation(
            id=new_id(), user_id=env["admin_id"], assistant_id=assistant_id, kind="general",
            title="源会话标题", group_id=gid, pinned_at=now - timedelta(hours=1),
            last_active_at=now - timedelta(hours=2), created_at=base, updated_at=base,
            summary="旧摘要", summary_up_to="old-last-msg", summary_version=1,
        )
        db.add(source)
        db.flush()
        m1 = Message(
            id=new_id(), conversation_id=source.id, role="user", content="第一个问题",
            created_at=base + timedelta(seconds=1),
        )
        m2 = Message(
            id=new_id(), conversation_id=source.id, role="assistant", content="第一个回答",
            reasoning_content="思考过程", token_usage={"prompt": 3, "completion": 5},
            is_compacted=True, params_snapshot={"temperature": 0.7, "max_tokens": 2048},
            created_at=base + timedelta(seconds=2),
        )
        m3 = Message(
            id=new_id(), conversation_id=source.id, role="user", content="第二个问题",
            created_at=base + timedelta(seconds=3),
        )
        db.add_all([m1, m2, m3])
        db.flush()
        db.add_all([
            MessageReference(
                id=new_id(), message_id=m2.id, document_id="doc-1", chunk_id="chunk-1",
                page_no=2, snippet="引用片段一", filename="制度.pdf", score=0.91,
                created_at=base + timedelta(seconds=2),
            ),
            MessageReference(
                id=new_id(), message_id=m2.id, document_id="doc-2", chunk_id="chunk-2",
                page_no=5, snippet="引用片段二", filename="手册.pdf", score=0.55,
                created_at=base + timedelta(seconds=3),
            ),
        ])
        db.add(ConversationSummary(
            id=new_id(), conversation_id=source.id, summary="旧摘要",
            covered_up_to=m3.id, created_at=base + timedelta(seconds=4),
        ))
        source.summary_up_to = m3.id
        db.commit()
        source_id, m2_id = source.id, m2.id
    finally:
        db.close()

    before_messages = client.get(f"{GENERAL}/sessions/{source_id}/messages", headers=h).json()[
        "data"
    ]
    assert [m["content"] for m in before_messages] == ["第一个问题", "第一个回答", "第二个问题"]
    assert len(before_messages[1]["references"]) == 2

    fork_started = datetime.now(UTC).replace(tzinfo=None)
    forked_resp = client.post(f"{GENERAL}/sessions/{source_id}/fork", headers=h)
    assert forked_resp.status_code == 200, forked_resp.text
    forked = forked_resp.json()["data"]
    new_sid = forked["id"]
    assert new_sid != source_id
    assert forked["title"] == "源会话标题（续）"
    assert forked["assistant_id"] == assistant_id
    assert forked["group_id"] == gid
    assert forked["pinned_at"] is None
    assert forked["message_count"] == 3
    assert forked["summary"] is None
    assert forked["summary_version"] == 0
    assert datetime.fromisoformat(forked["last_active_at"]) >= fork_started - timedelta(seconds=2)

    # 新会话消息：顺序一致、ID 全新，可复制字段逐一相等。
    after_messages = client.get(f"{GENERAL}/sessions/{new_sid}/messages", headers=h).json()[
        "data"
    ]
    assert [m["role"] for m in after_messages] == [m["role"] for m in before_messages]
    assert [m["content"] for m in after_messages] == [m["content"] for m in before_messages]
    for old, new in zip(before_messages, after_messages):
        assert new["id"] != old["id"]
        assert new["reasoning_content"] == old["reasoning_content"]
        assert new["token_usage"] == old["token_usage"]
        # fork 不复制旧摘要，复制出的消息必须重新进入可压缩历史。
        assert new["is_compacted"] is False
        assert new["params_snapshot"] == old["params_snapshot"]

    # 引用顺序与接口可见字段一致（snippet 在通用消息接口恒为空）。
    old_refs = before_messages[1]["references"]
    new_refs = after_messages[1]["references"]
    assert [r["document_id"] for r in new_refs] == ["doc-1", "doc-2"]
    assert [r["document_id"] for r in old_refs] == ["doc-1", "doc-2"]
    for old, new in zip(old_refs, new_refs):
        assert new["id"] != old["id"]
        for key in ("index", "document_id", "chunk_id", "page_no", "filename"):
            assert new[key] == old[key]

    # 库内核对引用全部字段（含 snippet/score）与摘要清空。
    db = _db(client)
    try:
        new_messages = db.execute(
            select(Message).where(Message.conversation_id == new_sid)
            .order_by(Message.created_at.asc(), Message.id.asc())
        ).scalars().all()
        assert len(new_messages) == 3
        copied_refs = db.execute(
            select(MessageReference).where(MessageReference.message_id == new_messages[1].id)
            .order_by(MessageReference.created_at.asc(), MessageReference.id.asc())
        ).scalars().all()
        assert [
            (r.document_id, r.chunk_id, r.page_no, r.snippet, r.filename, r.score)
            for r in copied_refs
        ] == [
            ("doc-1", "chunk-1", 2, "引用片段一", "制度.pdf", 0.91),
            ("doc-2", "chunk-2", 5, "引用片段二", "手册.pdf", 0.55),
        ]
        new_conv = db.get(Conversation, new_sid)
        assert new_conv.summary is None
        assert new_conv.summary_up_to is None
        assert new_conv.summary_version == 0
        assert new_conv.created_at is not None
        assert db.execute(
            select(ConversationSummary).where(ConversationSummary.conversation_id == new_sid)
        ).scalars().all() == []

        # 原会话完全不变：消息/引用数量、标题、摘要、置顶、分组均保持。
        src = db.get(Conversation, source_id)
        assert src.title == "源会话标题" and src.summary == "旧摘要"
        assert src.summary_version == 1 and src.group_id == gid
        assert src.pinned_at is not None
        assert len(db.execute(
            select(Message).where(Message.conversation_id == source_id)
        ).scalars().all()) == 3
        assert len(db.execute(
            select(MessageReference).where(MessageReference.message_id == m2_id)
        ).scalars().all()) == 2
    finally:
        db.close()

    # 原会话经接口回读仍与 fork 前一致。
    source_after = client.get(f"{GENERAL}/sessions/{source_id}/messages", headers=h).json()[
        "data"
    ]
    assert [m["id"] for m in source_after] == [m["id"] for m in before_messages]
    assert [m["content"] for m in source_after] == [m["content"] for m in before_messages]

    # fork 审计：记录新会话 ID 与来源 ID，不写消息正文。
    audits = _audit_rows(client, action="general.session.fork")
    assert len(audits) == 1
    assert audits[0].target_id == new_sid
    assert audits[0].detail["source_id"] == source_id
    assert "第一个问题" not in str(audits[0].detail)
    assert "旧摘要" not in str(audits[0].detail)


def test_fork_empty_session_returns_400(client, env):
    """空会话 fork 返回 400「当前会话还没有消息」，不产生新会话与审计。"""
    h = env["h"]
    sid = _new_session(client, h, "空会话")
    r = client.post(f"{GENERAL}/sessions/{sid}/fork", headers=h)
    assert r.status_code == 400
    assert r.json()["message"] == "当前会话还没有消息"
    assert [s["id"] for s in client.get(f"{GENERAL}/sessions", headers=h).json()["data"]] == [
        sid
    ]
    assert _audit_rows(client, action="general.session.fork") == []


def test_fork_title_truncation_and_defaults(client, env):
    """fork 标题「原标题（续）」总长不超过 100；未分组/未置顶源保持未分组/不置顶。"""
    h = env["h"]
    # 100 字标题：截断原标题、保留后缀，总长恰为 100。
    long_sid = _new_session(client, h, "题" * 100)
    _seed_message(client, long_sid, content="问题")
    long_fork = client.post(f"{GENERAL}/sessions/{long_sid}/fork", headers=h).json()["data"]
    assert long_fork["title"] == "题" * 97 + "（续）"
    assert len(long_fork["title"]) == 100

    # 短标题直接追加后缀；未分组源会话 fork 后也不分组。
    short_sid = _new_session(client, h, "短标题")
    _seed_message(client, short_sid, content="问题")
    short_fork = client.post(f"{GENERAL}/sessions/{short_sid}/fork", headers=h).json()["data"]
    assert short_fork["title"] == "短标题（续）"
    assert short_fork["group_id"] is None
    assert short_fork["pinned_at"] is None


def test_workspace_audit_actions_recorded_without_message_body(client, env):
    """所有工作区动作都写对应审计；detail 只含 ID/元数据，不含消息正文。"""
    h = env["h"]
    sid = _new_session(client, h, "审计会话")
    gid = _create_group(client, h, "审计分组")
    secret = "审计不可泄漏的消息正文"
    _seed_message(client, sid, content=secret)
    other = _new_session(client, h, "批量会话")
    _seed_message(client, other, content=secret)

    client.patch(f"{GENERAL}/sessions/{sid}", json={"title": "审计改名"}, headers=h)
    client.patch(f"{GENERAL}/sessions/{sid}", json={"pinned": True}, headers=h)
    client.patch(f"{GENERAL}/sessions/{sid}", json={"group_id": gid}, headers=h)
    client.patch(f"{GENERAL}/sessions/{sid}", json={"pinned": False}, headers=h)
    assert client.post(f"{GENERAL}/sessions/{sid}/fork", headers=h).status_code == 200
    for body in (
        {"ids": [other], "action": "pin"},
        {"ids": [other], "action": "move", "group_id": gid},
        {"ids": [other], "action": "move", "group_id": None},
        {"ids": [other], "action": "unpin"},
        {"ids": [other], "action": "delete"},
    ):
        assert client.post(f"{GENERAL}/sessions/batch", json=body, headers=h).status_code == 200

    rows = _audit_rows(client)
    actions = {row.action for row in rows}
    expected = {
        "general.session.create", "general.group.create", "general.session.rename",
        "general.session.pin", "general.session.unpin", "general.session.move_group",
        "general.session.fork", "general.session.batch_pin", "general.session.batch_move",
        "general.session.batch_unpin", "general.session.batch_delete",
    }
    assert expected <= actions
    for row in rows:
        assert secret not in str(row.detail)
        assert row.actor_name == "admin"


def test_studio_patch_keeps_title_only_contract(client, env):
    """工作室 PATCH 仍只支持 title；传 pinned/group_id 明确 400 而非静默忽略。"""
    h = env["h"]
    studio = _seed_conversation(client, env["admin_id"], title="工作室旧标题", kind="studio")
    renamed = client.patch(f"/api/v1/sessions/{studio}", json={"title": "工作室新标题"}, headers=h)
    assert renamed.status_code == 200, renamed.text
    assert renamed.json()["data"]["title"] == "工作室新标题"
    assert client.patch(
        f"/api/v1/sessions/{studio}", json={"pinned": True}, headers=h
    ).status_code == 400
    assert client.patch(
        f"/api/v1/sessions/{studio}", json={"title": "再改", "group_id": None}, headers=h
    ).status_code == 400


def test_workspace_endpoints_require_auth(client):
    """新增工作区端点未带令牌一律 401。"""
    assert client.get(f"{GENERAL}/groups").status_code == 401
    assert client.post(f"{GENERAL}/groups", json={"name": "x"}).status_code == 401
    assert client.post(
        f"{GENERAL}/sessions/batch", json={"ids": ["x"], "action": "delete"}
    ).status_code == 401
    assert client.post(f"{GENERAL}/sessions/x/fork").status_code == 401
