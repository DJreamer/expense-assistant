-- 本地演练使用全新的内存库。预先安装 pgvector 后，以下 SQL 也可以交给 PostgreSQL 执行。
CREATE EXTENSION IF NOT EXISTS vector;

CREATE TABLE policy_chunks (
    chunk_id text PRIMARY KEY,
    doc_id text NOT NULL,
    version text NOT NULL,
    page integer NOT NULL,
    valid_from date NOT NULL,
    valid_to date,
    kind text NOT NULL CHECK (kind IN ('clause','limit')),
    city text,
    employee_role text,
    body text NOT NULL,
    segmented text NOT NULL,
    search_vec tsvector GENERATED ALWAYS AS (to_tsvector('simple', segmented)) STORED,
    embedding vector(512) NOT NULL,
    CHECK (valid_to IS NULL OR valid_from < valid_to),
    CHECK (kind = 'clause' OR (city IS NOT NULL AND employee_role IS NOT NULL))
);

CREATE INDEX policy_text_gin ON policy_chunks USING gin(search_vec);
CREATE INDEX policy_dates ON policy_chunks (doc_id, valid_from, valid_to);

-- 22 个块直接做精确向量搜索。本实验不建 HNSW 或 IVFFlat 近似索引。
