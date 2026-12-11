"""Kho dữ liệu TCBS: log mọi lời gọi, cache, bảng chuẩn hoá, snapshot.

Revision ID: 0001
"""

from alembic import op

revision = "0001"
down_revision = None
branch_labels = None
depends_on = None


UP = r"""
-- 1. Mọi lời gọi thật ra TCBS (kể cả lỗi). Chỉ thêm, không sửa.
CREATE TABLE tcbs_calls (
    id               BIGSERIAL PRIMARY KEY,
    tool             TEXT        NOT NULL,
    params           JSONB       NOT NULL,
    cache_key        TEXT        NOT NULL,
    data_date        DATE        NOT NULL,          -- phiên giao dịch mà dữ liệu đại diện
    provisional      BOOLEAN     NOT NULL DEFAULT FALSE, -- gọi trước giờ chốt dữ liệu
    called_at        TIMESTAMPTZ NOT NULL DEFAULT now(),
    status           TEXT        NOT NULL CHECK (status IN ('ok', 'error')),
    error            TEXT,
    duration_ms      INTEGER,
    response         JSONB,
    response_sha256  TEXT,
    response_bytes   INTEGER,
    run_id           TEXT
);
CREATE INDEX tcbs_calls_key_idx  ON tcbs_calls (cache_key, called_at DESC) WHERE status = 'ok';
CREATE INDEX tcbs_calls_tool_idx ON tcbs_calls (tool, called_at DESC);

-- 2. Mọi yêu cầu dữ liệu (trúng cache hay không) để đo lượt gọi tiết kiệm được.
CREATE TABLE data_requests (
    id            BIGSERIAL PRIMARY KEY,
    requested_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
    tool          TEXT        NOT NULL,
    cache_key     TEXT        NOT NULL,
    hit           BOOLEAN     NOT NULL,
    call_id       BIGINT REFERENCES tcbs_calls(id),
    run_id        TEXT
);
CREATE INDEX data_requests_time_idx ON data_requests (requested_at);

-- 3. Giá ngày (cổ phiếu và chỉ số). Giá đã điều chỉnh nên có thể đổi sau chia cổ tức.
CREATE TABLE prices_daily (
    ticker          TEXT    NOT NULL,
    instrument      TEXT    NOT NULL CHECK (instrument IN ('stock', 'index')),
    trade_date      DATE    NOT NULL,
    open            NUMERIC NOT NULL,
    high            NUMERIC NOT NULL,
    low             NUMERIC NOT NULL,
    close           NUMERIC NOT NULL,
    volume          BIGINT  NOT NULL,
    provisional     BOOLEAN NOT NULL DEFAULT FALSE,
    first_seen_at   TIMESTAMPTZ NOT NULL DEFAULT now(),
    last_seen_at    TIMESTAMPTZ NOT NULL DEFAULT now(),
    source_call_id  BIGINT REFERENCES tcbs_calls(id),
    PRIMARY KEY (ticker, trade_date)
);
CREATE INDEX prices_daily_date_idx ON prices_daily (trade_date);

-- Đoạn nến liên tục đã có trong DB cho mỗi mã: [synced_from, synced_to].
-- Nhờ bảng này chỉ gọi TCBS cho phần còn thiếu.
CREATE TABLE candle_sync (
    ticker            TEXT PRIMARY KEY,
    instrument        TEXT NOT NULL,
    synced_from       DATE NOT NULL,
    synced_to         DATE NOT NULL,
    to_provisional    BOOLEAN NOT NULL DEFAULT FALSE,
    history_complete  BOOLEAN NOT NULL DEFAULT FALSE,  -- đã chạm phiên đầu tiên của mã
    synced_at         TIMESTAMPTZ NOT NULL DEFAULT now()
);

-- Lịch sử điều chỉnh giá (chia cổ tức, phát hành thêm...): giá cũ không bị mất.
CREATE TABLE price_revisions (
    id              BIGSERIAL PRIMARY KEY,
    ticker          TEXT    NOT NULL,
    trade_date      DATE    NOT NULL,
    old_values      JSONB   NOT NULL,
    new_values      JSONB   NOT NULL,
    detected_at     TIMESTAMPTZ NOT NULL DEFAULT now(),
    source_call_id  BIGINT REFERENCES tcbs_calls(id)
);
CREATE INDEX price_revisions_ticker_idx ON price_revisions (ticker, trade_date);

-- 4. Khối ngoại + RS theo ngày.
CREATE TABLE foreign_flow_daily (
    ticker          TEXT   NOT NULL,
    trade_date      DATE   NOT NULL,
    foreign_buy     BIGINT,
    foreign_sell    BIGINT,
    net_foreign_vol BIGINT,
    total_volume    BIGINT,
    rs_rank         NUMERIC,
    first_seen_at   TIMESTAMPTZ NOT NULL DEFAULT now(),
    last_seen_at    TIMESTAMPTZ NOT NULL DEFAULT now(),
    source_call_id  BIGINT REFERENCES tcbs_calls(id),
    PRIMARY KEY (ticker, trade_date)
);

-- 5. Báo cáo tài chính / chỉ số tài chính theo kỳ (mọi tool get*Statement*, getFinancialRatio*...).
--    knowledge_date: ngày sớm nhất được phép dùng số liệu này khi chạy theo as_of.
CREATE TABLE financial_periods (
    ticker           TEXT    NOT NULL,
    tool             TEXT    NOT NULL,
    period_type      TEXT    NOT NULL CHECK (period_type IN ('Q', 'Y')),
    year             INTEGER NOT NULL,
    quarter          INTEGER NOT NULL DEFAULT 0,   -- 0 với số liệu năm
    period_end       DATE    NOT NULL,
    data             JSONB   NOT NULL,
    backfilled       BOOLEAN NOT NULL,             -- thấy lần đầu khi nạp lịch sử, không phải lúc công bố
    first_seen_at    TIMESTAMPTZ NOT NULL DEFAULT now(),
    last_seen_at     TIMESTAMPTZ NOT NULL DEFAULT now(),
    last_changed_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
    knowledge_date   DATE    NOT NULL,
    source_call_id   BIGINT REFERENCES tcbs_calls(id),
    PRIMARY KEY (ticker, tool, period_type, year, quarter)
);

-- Các bản cũ khi TCBS sửa số liệu một kỳ đã có (soát xét, kiểm toán lại).
CREATE TABLE financial_period_revisions (
    id               BIGSERIAL PRIMARY KEY,
    ticker           TEXT    NOT NULL,
    tool             TEXT    NOT NULL,
    period_type      TEXT    NOT NULL,
    year             INTEGER NOT NULL,
    quarter          INTEGER NOT NULL,
    old_data         JSONB   NOT NULL,
    detected_at      TIMESTAMPTZ NOT NULL DEFAULT now(),
    source_call_id   BIGINT REFERENCES tcbs_calls(id)
);

-- 6. Dòng sự kiện: sự kiện DN, tin, giao dịch nội bộ, khuyến nghị CTCK, cổ tức...
CREATE TABLE ticker_events (
    ticker          TEXT  NOT NULL,
    kind            TEXT  NOT NULL,     -- event | activity | insider | recommendation | dividend
    external_id     TEXT  NOT NULL,     -- id của TCBS, hoặc hash nội dung nếu không có id
    event_date      DATE,               -- ngày công bố, dùng để lọc as_of
    title           TEXT,
    data            JSONB NOT NULL,
    first_seen_at   TIMESTAMPTZ NOT NULL DEFAULT now(),
    last_seen_at    TIMESTAMPTZ NOT NULL DEFAULT now(),
    source_call_id  BIGINT REFERENCES tcbs_calls(id),
    PRIMARY KEY (ticker, kind, external_id)
);
CREATE INDEX ticker_events_date_idx ON ticker_events (ticker, kind, event_date DESC);

-- 7. Snapshot: tập lời gọi tạo nên dữ liệu đầu vào của một lượt chạy.
CREATE TABLE snapshots (
    id          TEXT PRIMARY KEY,           -- ví dụ snap-20261211
    as_of       DATE NOT NULL,
    created_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
    run_id      TEXT,
    note        TEXT
);
CREATE TABLE snapshot_items (
    snapshot_id TEXT   NOT NULL REFERENCES snapshots(id),
    call_id     BIGINT NOT NULL REFERENCES tcbs_calls(id),
    tool        TEXT   NOT NULL,
    cache_key   TEXT   NOT NULL,
    PRIMARY KEY (snapshot_id, cache_key)
);

-- Lịch giao dịch suy ra từ nến VN-Index.
CREATE VIEW trading_days AS
    SELECT trade_date FROM prices_daily WHERE ticker = 'VNINDEX' ORDER BY trade_date;

-- tcbs_calls chỉ được thêm: chặn UPDATE/DELETE.
CREATE FUNCTION forbid_mutation() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    RAISE EXCEPTION '% is append-only', TG_TABLE_NAME;
END $$;
CREATE TRIGGER tcbs_calls_append_only BEFORE UPDATE OR DELETE ON tcbs_calls
    FOR EACH ROW EXECUTE FUNCTION forbid_mutation();
"""

DOWN = r"""
DROP TRIGGER IF EXISTS tcbs_calls_append_only ON tcbs_calls;
DROP FUNCTION IF EXISTS forbid_mutation();
DROP VIEW IF EXISTS trading_days;
DROP TABLE IF EXISTS snapshot_items, snapshots, ticker_events, financial_period_revisions,
    financial_periods, foreign_flow_daily, price_revisions, candle_sync, prices_daily, data_requests,
    tcbs_calls;
"""


def upgrade() -> None:
    op.execute(UP)


def downgrade() -> None:
    op.execute(DOWN)
