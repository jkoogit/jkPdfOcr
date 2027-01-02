-- ============================================================================
-- jkPdfOcr 관제탑(control) 최소 스키마 스타터 (#42 확정 결정 반영, 2027-01-02)
--
-- 대상: PostgreSQL 16
--   - 기존 jkub PostgreSQL 의 ocr_ops 스키마
--   - 또는 standalone-db 프로파일의 시험용 컨테이너 (최초 기동 시 자동 실행)
--
-- 원칙:
--   - 3단 식별: book_id(불변 시퀀스 PK) / source_sha256(원본 중복 접수) / page_sha256(면 단위 캐시)
--   - ocr_version 과 postprocess_version 분리 (후처리 개선 시 OCR 재실행 없이 재조립)
--   - 물리 파일은 QNAP 등 저장소에 두고 DB 에는 메타데이터와 경로만 보관
--   - 재실행해도 안전하도록 IF NOT EXISTS / OR REPLACE / DROP TRIGGER IF EXISTS 사용
-- ============================================================================

CREATE SCHEMA IF NOT EXISTS ocr_ops;

COMMENT ON SCHEMA ocr_ops IS 'jkPdfOcr OCR 관제·운영(control) 메타데이터 스키마';

-- ----------------------------------------------------------------------------
-- 공통: updated_at 자동 갱신 트리거 함수
-- ----------------------------------------------------------------------------
CREATE OR REPLACE FUNCTION ocr_ops.set_updated_at()
RETURNS trigger
LANGUAGE plpgsql
AS $$
BEGIN
    NEW.updated_at = now();
    RETURN NEW;
END;
$$;

-- ----------------------------------------------------------------------------
-- 1) books : 운영 도서 1권. book_id 는 불변, 약칭/폴더 경로는 바뀔 수 있음
--    폴더 규칙 예: 00001_만들어진신_270101  (순번_약칭_시작일)
-- ----------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS ocr_ops.books (
    book_id      BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    seq_no       INTEGER NOT NULL UNIQUE CHECK (seq_no > 0),
    short_name   TEXT NOT NULL,
    isbn         TEXT,
    folder_path  TEXT NOT NULL UNIQUE,
    start_date   DATE NOT NULL DEFAULT CURRENT_DATE,
    created_at   TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at   TIMESTAMPTZ NOT NULL DEFAULT now()
);

COMMENT ON TABLE  ocr_ops.books IS '운영 도서 1권 메타데이터';
COMMENT ON COLUMN ocr_ops.books.book_id IS '불변 시퀀스 PK (폴더명·약칭이 바뀌어도 유지)';
COMMENT ON COLUMN ocr_ops.books.seq_no IS '운영 도서 순번 (폴더 접두 5자리와 대응, 예: 1 -> 00001)';
COMMENT ON COLUMN ocr_ops.books.short_name IS '도서 약칭';
COMMENT ON COLUMN ocr_ops.books.isbn IS 'ISBN 보조 컬럼 (없을 수 있음)';
COMMENT ON COLUMN ocr_ops.books.folder_path IS '영구 저장소(QNAP 등) 기준 폴더 경로';
COMMENT ON COLUMN ocr_ops.books.start_date IS '운영 시작일 (폴더 접미 YYMMDD 와 대응)';

CREATE UNIQUE INDEX IF NOT EXISTS books_isbn_uq
    ON ocr_ops.books (isbn)
    WHERE isbn IS NOT NULL;

-- ----------------------------------------------------------------------------
-- 2) sources : 도서 1권에 들어온 원본 파일(zip 또는 pdf)
--    source_sha256 UNIQUE 로 같은 원본 파일의 중복 접수를 판별한다.
-- ----------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS ocr_ops.sources (
    source_id      BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    book_id        BIGINT NOT NULL REFERENCES ocr_ops.books (book_id) ON DELETE CASCADE,
    source_type    TEXT NOT NULL CHECK (source_type IN ('zip', 'pdf')),
    source_sha256  CHAR(64) NOT NULL UNIQUE CHECK (source_sha256 ~ '^[0-9a-f]{64}$'),
    storage_path   TEXT NOT NULL,
    page_count     INTEGER CHECK (page_count IS NULL OR page_count >= 0),
    created_at     TIMESTAMPTZ NOT NULL DEFAULT now()
);

COMMENT ON TABLE  ocr_ops.sources IS '도서 원본 파일(zip/pdf)';
COMMENT ON COLUMN ocr_ops.sources.source_sha256 IS '원본 파일 SHA-256 (소문자 hex 64자, 중복 접수 판별)';
COMMENT ON COLUMN ocr_ops.sources.storage_path IS '원본 파일 저장 경로 (QNAP 등)';
COMMENT ON COLUMN ocr_ops.sources.page_count IS '원본에서 추출한 면 수';

CREATE INDEX IF NOT EXISTS sources_book_id_idx
    ON ocr_ops.sources (book_id);

-- ----------------------------------------------------------------------------
-- 3) pages : 면(쪽) 1장 단위 메타데이터 + 품질 게이트 계측값
--    page_sha256 은 면 이미지 단위 OCR·BBox 캐시 재사용 키다.
-- ----------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS ocr_ops.pages (
    page_id             BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    source_id           BIGINT NOT NULL REFERENCES ocr_ops.sources (source_id) ON DELETE CASCADE,
    page_no             INTEGER NOT NULL CHECK (page_no > 0),
    page_sha256         CHAR(64) NOT NULL CHECK (page_sha256 ~ '^[0-9a-f]{64}$'),
    gate_reason         TEXT,
    bg_med_before       DOUBLE PRECISION,
    bg_med_after        DOUBLE PRECISION,
    ink_p1_before       DOUBLE PRECISION,
    ink_p1_after        DOUBLE PRECISION,
    ocr_version         TEXT,
    postprocess_version TEXT,
    created_at          TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at          TIMESTAMPTZ NOT NULL DEFAULT now(),
    CONSTRAINT pages_source_page_uq UNIQUE (source_id, page_no)
);

COMMENT ON TABLE  ocr_ops.pages IS '면 1장 단위 메타데이터와 품질 게이트 계측값';
COMMENT ON COLUMN ocr_ops.pages.page_sha256 IS '면 이미지 SHA-256 (OCR·BBox 캐시 재사용 키)';
COMMENT ON COLUMN ocr_ops.pages.gate_reason IS '품질 게이트 판정 사유 (예: all_pass, blank_skip, runaway_skip)';
COMMENT ON COLUMN ocr_ops.pages.bg_med_before IS '보정 전 배경 밝기 중앙값';
COMMENT ON COLUMN ocr_ops.pages.bg_med_after IS '보정 후 배경 밝기 중앙값';
COMMENT ON COLUMN ocr_ops.pages.ink_p1_before IS '보정 전 잉크(어두운 픽셀) 비율 1퍼센타일';
COMMENT ON COLUMN ocr_ops.pages.ink_p1_after IS '보정 후 잉크(어두운 픽셀) 비율 1퍼센타일';
COMMENT ON COLUMN ocr_ops.pages.ocr_version IS 'OCR 엔진·프롬프트 버전 (OCR 재실행 판단 기준)';
COMMENT ON COLUMN ocr_ops.pages.postprocess_version IS '후처리·조립 버전 (OCR 재실행 없이 재조립 판단 기준)';

CREATE INDEX IF NOT EXISTS pages_page_sha256_idx
    ON ocr_ops.pages (page_sha256);

-- ----------------------------------------------------------------------------
-- 4) ocr_batches : OCR 배치(요청) 1건. 3트랙을 mode 로 구분한다.
--    mode: service(서비스 OCR, 실시간) | analysis(분석 OCR, 권별 품질 리포트) | test(실험 이력)
--    priority: 클수록 먼저 처리 (예: service 1000, analysis 100, test 10)
-- ----------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS ocr_ops.ocr_batches (
    batch_id      BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    mode          TEXT NOT NULL CHECK (mode IN ('service', 'analysis', 'test')),
    status        TEXT NOT NULL DEFAULT 'queued'
                  CHECK (status IN ('queued', 'running', 'done', 'failed', 'canceled')),
    priority      INTEGER NOT NULL DEFAULT 100,
    book_id       BIGINT REFERENCES ocr_ops.books (book_id) ON DELETE SET NULL,
    requested_by  TEXT NOT NULL DEFAULT 'admin',
    created_at    TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at    TIMESTAMPTZ NOT NULL DEFAULT now()
);

COMMENT ON TABLE  ocr_ops.ocr_batches IS 'OCR 배치(요청) 1건. mode 로 3트랙 구분';
COMMENT ON COLUMN ocr_ops.ocr_batches.mode IS 'service | analysis | test';
COMMENT ON COLUMN ocr_ops.ocr_batches.status IS 'queued | running | done | failed | canceled';
COMMENT ON COLUMN ocr_ops.ocr_batches.priority IS '클수록 먼저 처리 (service 1000, analysis 100, test 10 예시)';
COMMENT ON COLUMN ocr_ops.ocr_batches.book_id IS '대상 도서 (서비스 OCR 처럼 책이 아닌 작업은 NULL 가능)';
COMMENT ON COLUMN ocr_ops.ocr_batches.requested_by IS '요청 주체 (관리자 계정 또는 서비스 이름)';

CREATE INDEX IF NOT EXISTS ocr_batches_queue_idx
    ON ocr_ops.ocr_batches (status, priority DESC, created_at);

CREATE INDEX IF NOT EXISTS ocr_batches_book_id_idx
    ON ocr_ops.ocr_batches (book_id);

-- ----------------------------------------------------------------------------
-- 5) audit_logs : 누가/언제/무엇을 했는지 얇게 남기는 감사 로그
--    (초기 Admin 1명 + 서비스별 API Key 운영에서 추후 확장 대비)
-- ----------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS ocr_ops.audit_logs (
    log_id       BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    actor        TEXT NOT NULL,
    action       TEXT NOT NULL,
    target_type  TEXT NOT NULL,
    target_id    TEXT,
    detail_json  JSONB NOT NULL DEFAULT '{}'::jsonb,
    created_at   TIMESTAMPTZ NOT NULL DEFAULT now()
);

COMMENT ON TABLE  ocr_ops.audit_logs IS '운영 감사 로그 (통제·재처리·설정 변경 등)';
COMMENT ON COLUMN ocr_ops.audit_logs.actor IS '행위자 (관리자 계정 또는 서비스 이름)';
COMMENT ON COLUMN ocr_ops.audit_logs.action IS '행위 (예: batch.retry, batch.cancel, threshold.update)';
COMMENT ON COLUMN ocr_ops.audit_logs.target_type IS '대상 종류 (예: batch, book, source, setting)';
COMMENT ON COLUMN ocr_ops.audit_logs.target_id IS '대상 식별자 (문자열로 저장)';
COMMENT ON COLUMN ocr_ops.audit_logs.detail_json IS '부가 상세 정보 JSON';

CREATE INDEX IF NOT EXISTS audit_logs_created_at_idx
    ON ocr_ops.audit_logs (created_at DESC);

CREATE INDEX IF NOT EXISTS audit_logs_target_idx
    ON ocr_ops.audit_logs (target_type, target_id);

-- ----------------------------------------------------------------------------
-- updated_at 자동 갱신 트리거 연결
-- ----------------------------------------------------------------------------
DROP TRIGGER IF EXISTS books_set_updated_at ON ocr_ops.books;
CREATE TRIGGER books_set_updated_at
    BEFORE UPDATE ON ocr_ops.books
    FOR EACH ROW EXECUTE FUNCTION ocr_ops.set_updated_at();

DROP TRIGGER IF EXISTS pages_set_updated_at ON ocr_ops.pages;
CREATE TRIGGER pages_set_updated_at
    BEFORE UPDATE ON ocr_ops.pages
    FOR EACH ROW EXECUTE FUNCTION ocr_ops.set_updated_at();

DROP TRIGGER IF EXISTS ocr_batches_set_updated_at ON ocr_ops.ocr_batches;
CREATE TRIGGER ocr_batches_set_updated_at
    BEFORE UPDATE ON ocr_ops.ocr_batches
    FOR EACH ROW EXECUTE FUNCTION ocr_ops.set_updated_at();

-- ----------------------------------------------------------------------------
-- (참고) 기존 jkub PostgreSQL 에 적용할 때 최소 권한 롤 예시
-- 아래 주석을 풀어 관리자 계정으로 한 번 실행하고, 비밀번호는 직접 정해 넣는다.
-- ----------------------------------------------------------------------------
-- CREATE ROLE ocr_ops_app LOGIN PASSWORD 'CHANGE_ME_strong_password';
-- GRANT USAGE, CREATE ON SCHEMA ocr_ops TO ocr_ops_app;
-- GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA ocr_ops TO ocr_ops_app;
-- GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA ocr_ops TO ocr_ops_app;
-- ALTER DEFAULT PRIVILEGES IN SCHEMA ocr_ops
--     GRANT SELECT, INSERT, UPDATE, DELETE ON TABLES TO ocr_ops_app;
-- ALTER DEFAULT PRIVILEGES IN SCHEMA ocr_ops
--     GRANT USAGE, SELECT ON SEQUENCES TO ocr_ops_app;
