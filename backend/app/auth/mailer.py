import logging
from email.message import EmailMessage

import aiosmtplib

from app.core.config import settings
from app.core.exceptions import ServiceUnavailableError

logger = logging.getLogger(__name__)


# 인증번호 메일 발송 (MAIL_ENABLED=false면 서버 콘솔에 출력)
async def send_verification_code(email: str, code: str, expire_minutes: int) -> None:
    if not settings.MAIL_ENABLED:
        logger.warning("[개발용 메일] %s 인증번호: %s", email, code)
        return

    await _send(
        email,
        "[회사 공용 브레인] 이메일 인증번호",
        f"인증번호: {code}\n\n{expire_minutes}분 안에 입력해 주세요.\n"
        "본인이 요청하지 않았다면 이 메일을 무시해 주세요.",
        "인증 메일을 보낼 수 없습니다. 잠시 후 다시 시도해 주세요.",
    )


# PL 초대 메일 발송 (MAIL_ENABLED=false면 서버 콘솔에 출력)
async def send_project_invitation(
    email: str, project_name: str, inviter_name: str
) -> None:
    if not settings.MAIL_ENABLED:
        logger.warning(
            "[개발용 메일] %s PL 초대: %s (%s)", email, project_name, inviter_name
        )
        return

    await _send(
        email,
        f"[회사 공용 브레인] '{project_name}' 프로젝트 PL 초대",
        f"{inviter_name}님이 '{project_name}' 프로젝트의 PL로 초대했습니다.\n\n"
        f"아래 주소에서 로그인한 뒤 초대를 수락하고 팀을 만들어 주세요.\n"
        f"{settings.FRONTEND_URL}",
        "초대 메일을 보낼 수 없습니다. 잠시 후 다시 시도해 주세요.",
    )


# 팀원 초대 메일 발송 (MAIL_ENABLED=false면 서버 콘솔에 출력)
async def send_team_invitation(
    email: str, project_name: str, team_name: str, inviter_name: str
) -> None:
    if not settings.MAIL_ENABLED:
        logger.warning(
            "[개발용 메일] %s 팀 초대: %s / %s (%s)",
            email,
            project_name,
            team_name,
            inviter_name,
        )
        return

    await _send(
        email,
        f"[회사 공용 브레인] '{project_name}' 프로젝트 {team_name} 팀 초대",
        f"{inviter_name}님이 '{project_name}' 프로젝트의 "
        f"{team_name} 팀으로 초대했습니다.\n\n"
        f"아래 주소에서 로그인한 뒤 초대를 수락해 주세요.\n"
        f"{settings.FRONTEND_URL}",
        "초대 메일을 보낼 수 없습니다. 잠시 후 다시 시도해 주세요.",
    )


# 계정 초대 메일 발송: 엑셀로 등록된 직원에게 비밀번호 설정 링크 전달
# (MAIL_ENABLED=false면 서버 콘솔에 링크 출력)
async def send_account_invitation(
    email: str, company_name: str | None, token: str, expire_days: int
) -> None:
    link = f"{settings.FRONTEND_URL}/account-invitation?token={token}"

    if not settings.MAIL_ENABLED:
        logger.warning("[개발용 메일] %s 계정 초대: %s", email, link)
        return

    company = company_name or "회사"

    await _send(
        email,
        f"[회사 공용 브레인] {company}에서 계정을 만들었습니다",
        f"{company} 관리자가 회사 공용 브레인 계정을 만들었습니다.\n\n"
        f"아래 주소에서 비밀번호를 설정하면 바로 로그인할 수 있습니다.\n"
        f"{link}\n\n"
        f"이 링크는 {expire_days}일 동안 유효합니다. "
        "만료되면 회사 관리자에게 초대 메일 재발송을 요청해 주세요.",
        "초대 메일을 보낼 수 없습니다. 잠시 후 다시 시도해 주세요.",
    )


async def _send(email: str, subject: str, content: str, error_detail: str) -> None:
    message = EmailMessage()
    message["From"] = settings.MAIL_FROM or settings.SMTP_USERNAME
    message["To"] = email
    message["Subject"] = subject
    message.set_content(content)

    try:
        await aiosmtplib.send(
            message,
            hostname=settings.SMTP_HOST,
            port=settings.SMTP_PORT,
            username=settings.SMTP_USERNAME,
            password=settings.SMTP_PASSWORD,
            start_tls=True,
            timeout=10,
        )
    except (aiosmtplib.SMTPException, OSError):
        raise ServiceUnavailableError(error_detail) from None
