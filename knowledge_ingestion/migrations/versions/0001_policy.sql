CREATE EXTENSION IF NOT EXISTS vector;
CREATE EXTENSION IF NOT EXISTS btree_gist;
CREATE TABLE policy_document (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    code text UNIQUE NOT NULL, title text NOT NULL,
    kind text NOT NULL CHECK (kind IN ('BASE','SUPPLEMENT'))
);
CREATE TABLE policy_version (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    document_id bigint NOT NULL REFERENCES policy_document,
    version text NOT NULL, filename text NOT NULL, digest char(64) NOT NULL,
    pages int NOT NULL CHECK (pages>0), scope text NOT NULL,
    base_id bigint REFERENCES policy_version, starts date NOT NULL, ends date,
    actor text NOT NULL, created timestamptz NOT NULL DEFAULT now(),
    CHECK (ends IS NULL OR starts<ends), UNIQUE(document_id,version)
);
CREATE INDEX version_digest ON policy_version(digest);
CREATE TABLE ingestion_snapshot (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    version_id bigint NOT NULL REFERENCES policy_version, parent bigint REFERENCES ingestion_snapshot,
    state text NOT NULL DEFAULT 'PARSING' CHECK (state IN
        ('PARSING','REVIEW','REJECTED','APPROVED','READY','PUBLISHED','SUPERSEDED')),
    revision int NOT NULL DEFAULT 1, approved_hash text, baseline bigint,
    notes jsonb NOT NULL DEFAULT '[]', decisions jsonb NOT NULL DEFAULT '{}',
    created timestamptz NOT NULL DEFAULT now()
);
CREATE TABLE ingestion_job (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    snapshot_id bigint NOT NULL REFERENCES ingestion_snapshot,
    stage text NOT NULL CHECK(stage IN ('PARSE','SUGGEST','INDEX')),
    status text NOT NULL DEFAULT 'PENDING' CHECK(status IN ('PENDING','RUNNING','FAILED','SUCCESS','CANCELLED')),
    input_hash text NOT NULL, attempts int NOT NULL DEFAULT 0, error text,
    available timestamptz NOT NULL DEFAULT now(), lease_until timestamptz,
    token text, updated timestamptz NOT NULL DEFAULT now(),
    UNIQUE(snapshot_id,stage,input_hash)
);
CREATE INDEX job_pick ON ingestion_job(status,available);
-- Source coordinates belong to the immutable file. Corrections reuse them.
CREATE TABLE policy_source_block (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    version_id bigint NOT NULL REFERENCES policy_version,
    ordinal int NOT NULL, page int NOT NULL, kind text NOT NULL,
    original text NOT NULL, box jsonb NOT NULL, grid jsonb,
    UNIQUE(version_id,ordinal)
);
CREATE TABLE policy_chunk (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    snapshot_id bigint NOT NULL REFERENCES ingestion_snapshot, item_key text NOT NULL,
    path text NOT NULL, body text NOT NULL, tags jsonb NOT NULL, included boolean NOT NULL,
    issue text NOT NULL DEFAULT '', suggestion jsonb, terms tsvector,
    UNIQUE(snapshot_id,item_key)
);
CREATE INDEX chunk_terms ON policy_chunk USING gin(terms);
CREATE TABLE policy_chunk_source (
    chunk_id bigint NOT NULL REFERENCES policy_chunk, pos int NOT NULL,
    block_id bigint NOT NULL REFERENCES policy_source_block,
    locator jsonb NOT NULL, PRIMARY KEY(chunk_id,pos)
);
CREATE INDEX by_block ON policy_chunk_source(block_id);
CREATE TABLE policy_chunk_relation (
    chunk_id bigint NOT NULL REFERENCES policy_chunk,
    target_key text NOT NULL, kind text NOT NULL,
    PRIMARY KEY(chunk_id,target_key,kind)
);
CREATE TABLE policy_standard (
    chunk_id bigint PRIMARY KEY REFERENCES policy_chunk,
    kind text NOT NULL CHECK(kind IN ('CITY','LIMIT','SEAT')),
    spec jsonb NOT NULL CHECK (jsonb_typeof(spec)='object')
);
CREATE TABLE policy_change (
    chunk_id bigint PRIMARY KEY REFERENCES policy_chunk,
    proposed jsonb NOT NULL, confirmed jsonb, target_chunk_id bigint REFERENCES policy_chunk
);
CREATE TABLE policy_review (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    snapshot_id bigint NOT NULL REFERENCES ingestion_snapshot,
    action text NOT NULL, actor text NOT NULL, reason text NOT NULL,
    details jsonb NOT NULL, created timestamptz NOT NULL DEFAULT now()
);
CREATE TABLE policy_embedding (
    chunk_id bigint NOT NULL REFERENCES policy_chunk, model text NOT NULL,
    digest char(64) NOT NULL, embedding vector(512) NOT NULL, PRIMARY KEY(chunk_id,model)
);
CREATE INDEX vector_reuse ON policy_embedding(model,digest);
CREATE TABLE policy_release (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    previous_id bigint REFERENCES policy_release, snapshot_id bigint NOT NULL REFERENCES ingestion_snapshot,
    request_id text UNIQUE NOT NULL, action text NOT NULL, actor text NOT NULL, reason text NOT NULL,
    active boolean NOT NULL DEFAULT true, model text NOT NULL,
    created timestamptz NOT NULL DEFAULT now()
);
CREATE UNIQUE INDEX one_active_release ON policy_release(active) WHERE active;
ALTER TABLE ingestion_snapshot ADD FOREIGN KEY (baseline) REFERENCES policy_release;
CREATE TABLE policy_release_item (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    release_id bigint NOT NULL REFERENCES policy_release,
    item_key text NOT NULL, scope text NOT NULL, validity daterange NOT NULL,
    chunk_id bigint NOT NULL REFERENCES policy_chunk,
    base_version_id bigint NOT NULL REFERENCES policy_version,
    change_id bigint REFERENCES policy_change(chunk_id),
    CHECK(NOT isempty(validity)),
    EXCLUDE USING gist (release_id WITH =, scope WITH =, item_key WITH =, validity WITH &&)
);
CREATE INDEX release_lookup ON policy_release_item(release_id,chunk_id);
