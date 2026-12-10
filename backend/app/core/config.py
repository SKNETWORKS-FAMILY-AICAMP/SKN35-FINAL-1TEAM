from pathlib import Path
from urllib.parse import quote_plus

from pydantic_settings import BaseSettings, SettingsConfigDict

ROOT_DIR = Path(__file__).resolve().parents[3]

# 임베딩 모델별 벡터 길이. 임베더가 이 값을 쓴다.
# 바꾸면 tools/add_document_chunk.sql의 모델별 인덱스 vector(...)도 맞추고, 그 모델의 기존 벡터를 모두 다시 계산해야 한다.
EMBEDDING_DIMS = {"bge-m3": 1024, "embeddinggemma": 768, "text-embedding-3-small": 1536}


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
    # 모델은 비교 실험(EXP-01) 후 확정. 비어 있으면 app/worker/tasks/impact.py의 DEFAULT_MODEL
    LLM_FLAGSHIP_MODEL: str = ""
    LLM_SUMMARY_MODEL: str = ""
    LLM_TIMEOUT_SECONDS: str = ""  # 초. .env.example처럼 빈 값이어도 서버가 뜨도록 문자열로 받는다 (비면 60)

    # 임베딩 모델
    # 저장할 모델(쉼표 구분). 비우면 로컬 모델 "bge-m3,embeddinggemma"만. OpenAI(text-embedding-3-small)는 문서가 외부로 나가므로 직접 적어야 쓴다
    EMBEDDING_MODELS: str = ""
    EMBEDDING_DEVICE: str = "cpu"  # cpu | cuda
    # HF 커밋 또는 OpenAI 벡터 캐시 버전을 "모델=버전" 형식으로 지정한다.
    EMBEDDING_REVISIONS: str = ""

    def embedding_revision(self, model: str) -> str | None:
        pairs = (item.split("=", 1) for item in self.EMBEDDING_REVISIONS.split(",") if "=" in item)
        return {name.strip(): value.strip() for name, value in pairs}.get(model) or None

    @property
    def DATABASE_URL(self) -> str:
        password = quote_plus(self.POSTGRES_PASSWORD)

        return (
            f"postgresql+asyncpg://{self.POSTGRES_USER}:{password}"
            f"@{self.POSTGRES_HOST}:{self.POSTGRES_PORT}/{self.POSTGRES_DB}"
        )


settings = Settings()
