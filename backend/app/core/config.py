import os
from pathlib import Path
from urllib.parse import quote_plus

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict

ROOT_DIR = Path(__file__).resolve().parents[3]

# 임베딩 벡터 길이. 바꾸면 docker/postgres/migrations의 vector(...)도 맞추고, 기존 벡터를 모두 다시 계산해야 한다.
EMBEDDING_DIM = 768


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=ROOT_DIR / ".env", extra="ignore")
    POSTGRES_USER: str
    POSTGRES_PASSWORD: str
    POSTGRES_DB: str
    POSTGRES_HOST: str = "localhost"
    POSTGRES_PORT: int = 5432

    REDIS_URL: str = "redis://localhost:6379/0"

    JWT_SECRET_KEY: str
    JWT_ALGORITHM: str = "HS256"
    ACCESS_TOKEN_EXPIRE_MINUTES: int = 1
    REFRESH_TOKEN_EXPIRE_DAYS: int = 14

    # MCP OAuth. 웹 로그인 JWT와 별도로 관리한다. 배포 시 공개 HTTPS origin을 지정한다.
    MCP_PUBLIC_BASE_URL: str = "http://127.0.0.1:8000"
    # 쉼표로 구분한다. 미설정 시 MCP 서버의 로컬 개발용 허용 목록을 사용한다.
    MCP_ALLOWED_HOSTS: str | None = None
    MCP_ALLOWED_ORIGINS: str | None = None
    MCP_OAUTH_ACCESS_SECONDS: int = Field(default=3600, ge=60, le=86400)
    MCP_OAUTH_REFRESH_DAYS: int = Field(default=30, ge=1, le=365)
    MCP_OAUTH_REDIRECT_HOSTS: list[str] = ["chatgpt.com", "chat.openai.com", "claude.ai", "localhost", "127.0.0.1", "::1"]
    
    # 정확한 DNS 이름 또는 *.domain의 하위 도메인. 지역별 OpenAI 파일 호스트를 함께 허용한다.
    # HTTPS/443·공개 IP·TLS 검사와 리다이렉트 거절은 첨부 어댑터에서 별도로 수행한다.
    MCP_ATTACHMENT_DOWNLOAD_HOSTS: list[str] = ["*.oaiusercontent.com"]
    MCP_ATTACHMENT_DOWNLOAD_TIMEOUT_SECONDS: int = Field(default=90, ge=5, le=300)

    # 쿠키 및 CORS 관련

    # 로컬 개발에 경우 True이면 refresh 쿠키가 안실려감 배포 후 True로 변경 예정
    COOKIE_SECURE: bool = False
    # 프론트엔드 주소와 백엔드 서버 주소 불일치로 인해 다른 사이트 취급 허용 사이트 명시
    CORS_ORIGINS: list[str] = ["http://localhost:5173"]

    # 메일 인증 (MAIL_ENABLED=false면 인증번호를 서버 콘솔에 출력)
    MAIL_ENABLED: bool = False
    SMTP_HOST: str = "smtp.gmail.com"
    SMTP_PORT: int = 587
    SMTP_USERNAME: str = ""
    SMTP_PASSWORD: str = ""
    MAIL_FROM: str = ""
    EMAIL_VERIFICATION_TOKEN_EXPIRE_MINUTES: int = 30
    # 엑셀 일괄 등록 직원의 비밀번호 설정 링크 유효 기간
    ACCOUNT_INVITATION_TOKEN_EXPIRE_DAYS: int = 7
    # 초대 메일에 넣을 프론트엔드 주소
    FRONTEND_URL: str = "http://localhost:5173"
    # 개발·시연 때 공용 메일 차단에서 제외할 도메인
    ALLOWED_EMAIL_DOMAINS: list[str] = []

    # 한글(HWP·HWPX) 파서 kordoc 수정판의 dist/cli.js 절대 경로 (backend/tools/kordoc 빌드 결과)
    # 없으면 HWP·HWPX 분석만 "파서가 설정되지 않았습니다"로 실패하고 다른 형식은 그대로 동작
    KORDOC_CLI: str | None = None
    # 문서 분석에 사용하는 고정 마스킹 키. 미설정 시 파이프라인이 분석을 거절한다.
    PII_MASK_KEY: str | None = None
    CLAMAV_ENABLED: bool = False
    CLAMAV_HOST: str = "127.0.0.1"
    CLAMAV_PORT: int = 3310

    # 파일 저장소 (app/storage): local | s3. 비어 있으면 local
    STORAGE_BACKEND: str = "local"
    # local일 때 루트 폴더. 비어 있으면 backend/storage
    LOCAL_STORAGE_DIR: str = ""
    AWS_REGION: str = ""
    AWS_ACCESS_KEY_ID: str = ""
    AWS_SECRET_ACCESS_KEY: str = ""
    AWS_SESSION_TOKEN: str = ""
    S3_BUCKET: str = ""
    S3_KMS_KEY_ID: str = ""
    S3_REQUIRE_VERSIONING: bool = True

    # Celery 브로커 (app/worker). 비어 있으면 REDIS_URL을 같이 쓴다
    CELERY_BROKER_URL: str = ""

    # LLM (영향 팀 판정·요약, app/intelligence). 이름은 .env.example의 LLM 구간과 같다.
    # 키가 없으면 판정은 "모든 팀 영향 있음·확신도 낮음", 요약은 빈칸으로 둔다 (app/worker/tasks/impact.py)
    OPENAI_API_KEY: str = ""
    LLM_PROVIDER: str = "openai"
    LLM_API_KEY: str = ""
    # 모델·추론 정도의 기본값은 여기 한 곳에만 둔다. .env 값이 비어 있어도 이 값을 쓴다 (impact.llm_setting)
    # 판정은 12/28 D 최종 평가 설정(gpt-6-luna·medium: 재현율 0.972, 정밀도 0.510)과 같다. 바꾸면 tools/eval_judge.py로 다시 잰다
    LLM_FLAGSHIP_MODEL: str = "gpt-6-luna"      # 영향 팀 판정
    LLM_SUMMARY_MODEL: str = "gpt-6-luna"       # 3줄 요약
    LLM_ASSISTANT_MODEL: str = ""                # 챗봇 의도 분류. 비면 LLM_SUMMARY_MODEL (app/assistant/llm.py)
    # 챗봇 의도 분류를 Decisions API(gpt-6-luna 전용)로 먼저 해 본다. 앞 대화가 없는 질문만, 확신도가 기준 이상일 때만 쓰고
    # 나머지는 위 모델의 구조화 출력으로 분류한다 (app/assistant/llm.py decide_route).
    # 12/17 질문 165개 실측: 분류 지연 중앙값 1.57초 → 0.26초, 0.7 이상이 88%·정확도 95.2% (전체 92.7%, 기존 95.8%)
    LLM_ASSISTANT_DECISIONS: bool = False
    LLM_ASSISTANT_DECISIONS_MIN_CONFIDENCE: float = 0.7

    # 챗봇 추적 (LangSmith, app/assistant/tracing.py). 켜면 질문·근거 문단·답변 본문이 LangSmith로 전송된다
    LANGSMITH_TRACING: bool = False
    LANGSMITH_API_KEY: str = ""
    LANGSMITH_PROJECT: str = "heady-assistant"
    # 추론 정도: none | low | medium | high (gpt-5.1 이후·gpt-6은 minimal 없음). 추론 모델(impact.REASONING_MODEL)에만 보낸다
    # 판정 medium: D 최종 평가 p50 12.2초·p95 19.8초. luna는 low로 낮추면 재현율이 크게 떨어진다 (12/13 A: low 0.730)
    LLM_JUDGE_REASONING_EFFORT: str = "medium"
    LLM_SUMMARY_REASONING_EFFORT: str = "none"
    LLM_TIMEOUT_SECONDS: str = ""  # 초. .env.example처럼 빈 값이어도 서버가 뜨도록 문자열로 받는다 (비면 60)

    # 임베딩 모델
    HF_TOKEN: str = ""  # 젬마 모델 다운로드용
    EMBEDDING_DEVICE: str = "cpu"  # cpu | cuda
    # HF 커밋 해시(40자리). 비우면 받아 둔 최신 스냅샷을 쓴다.
    EMBEDDING_REVISION: str = ""

    @property
    def DATABASE_URL(self) -> str:
        password = quote_plus(self.POSTGRES_PASSWORD)

        return (
            f"postgresql+asyncpg://{self.POSTGRES_USER}:{password}"
            f"@{self.POSTGRES_HOST}:{self.POSTGRES_PORT}/{self.POSTGRES_DB}"
        )


settings = Settings()

# .env 값은 설정 객체에만 담기므로, 허깅페이스 라이브러리가 읽는 환경변수에도 넣는다
if settings.HF_TOKEN:
    os.environ.setdefault("HF_TOKEN", settings.HF_TOKEN)
