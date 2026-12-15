import argparse
import getpass
import os

from sqlalchemy import select

from app.core.database import get_session_factory
from app.core.security import hash_password, hash_security_answer
from app.models import User, UserSettings, Workspace


def main() -> None:
    parser = argparse.ArgumentParser(description="创建或重置本地管理员")
    parser.add_argument("--username", default=os.getenv("ADMIN_USERNAME", "admin"))
    parser.add_argument("--display-name", default=os.getenv("ADMIN_DISPLAY_NAME", "系统管理员"))
    parser.add_argument("--password", default=os.getenv("ADMIN_PASSWORD"))
    parser.add_argument("--security-answer", default=os.getenv("ADMIN_SECURITY_ANSWER"))
    args = parser.parse_args()
    password = args.password or getpass.getpass("管理员密码（至少 8 位）: ")
    if len(password) < 8:
        raise SystemExit("密码至少 8 位")
    # Offline intranet has no second recovery channel; seed a usable security answer.
    # Defaults to the admin password so a fresh install can always recover.
    security_answer = args.security_answer or password
    with get_session_factory()() as db:
        result = db.execute(select(User).where(User.username == args.username))
        user = result.scalar_one_or_none()
        if user is None:
            user = User(
                username=args.username, display_name=args.display_name,
                password_hash=hash_password(password), role="admin",
                security_question="管理员初始密保（答案为初始密码）",
                security_answer_hash=hash_security_answer(security_answer),
            )
            db.add(user)
            db.flush()
        else:
            user.password_hash = hash_password(password)
            user.role = "admin"
            user.status = "active"
            if not user.security_answer_hash:
                user.security_question = "管理员初始密保（答案为初始密码）"
                user.security_answer_hash = hash_security_answer(security_answer)
        if db.get(UserSettings, user.id) is None:
            db.add(UserSettings(user_id=user.id, default_landing_page="admin"))
        workspace = db.execute(select(Workspace).where(Workspace.owner_id == user.id))
        if workspace.scalar_one_or_none() is None:
            db.add(Workspace(owner_id=user.id, name="本地工作区"))
        db.commit()
        print(f"管理员已就绪: {args.username}")


if __name__ == "__main__":
    main()
