CREATE TABLE regions (region text PRIMARY KEY);
CREATE TABLE service_items (service_item text PRIMARY KEY);
CREATE TABLE applicable_objects (applicable_object text PRIMARY KEY);

CREATE TABLE documents (
    domain text CHECK (domain IN ('civic', 'equipment')),
    document_family_id text,
    PRIMARY KEY (domain, document_family_id)
);

CREATE TABLE originals (
    source_hash text PRIMARY KEY,
    content bytea NOT NULL CHECK (encode(sha256(content), 'hex') = source_hash)
);

CREATE TABLE document_versions (
    document_id text PRIMARY KEY,
    domain text NOT NULL,
    document_family_id text NOT NULL,
    document_number text NOT NULL,
    document_version text NOT NULL,
    source_hash text NOT NULL REFERENCES originals,
    title text NOT NULL,
    filename text NOT NULL,
    source_reference text NOT NULL,
    region text NOT NULL REFERENCES regions,
    service_item text NOT NULL REFERENCES service_items,
    applicable_object text NOT NULL REFERENCES applicable_objects,
    effective_from date,
    effective_to date,
    status text NOT NULL CHECK (status IN ('ACTIVE', 'DEPRECATED', 'EXPIRED', 'PENDING_REVIEW')),
    supersedes text CHECK (supersedes <> document_id),
    aliases text[] NOT NULL,
    publisher text NOT NULL,
    published_on date,
    acquired_on date,
    license text NOT NULL,
    synthetic boolean NOT NULL,
    CHECK (effective_from <= effective_to),
    UNIQUE (domain, document_family_id, document_number, document_version),
    UNIQUE (domain, document_family_id, document_id),
    FOREIGN KEY (domain, document_family_id) REFERENCES documents,
    FOREIGN KEY (domain, document_family_id, supersedes)
        REFERENCES document_versions (domain, document_family_id, document_id)
        DEFERRABLE INITIALLY DEFERRED
);
CREATE INDEX version_lookup ON document_versions (domain, document_number, source_hash);
CREATE INDEX policy_scope ON document_versions
    (domain, region, service_item, applicable_object, effective_from DESC)
    WHERE status <> 'PENDING_REVIEW';

CREATE TABLE document_permissions (
    document_id text PRIMARY KEY REFERENCES document_versions,
    visibility text NOT NULL CHECK (visibility IN ('public', 'restricted')),
    roles text[] NOT NULL,
    departments text[] NOT NULL,
    owner text
);

CREATE VIEW catalog AS
SELECT v.document_id, v.domain, to_jsonb(v) || to_jsonb(p) AS document
FROM document_versions v JOIN document_permissions p USING (document_id);

CREATE TABLE document_index (
    document_id text PRIMARY KEY REFERENCES document_versions,
    state text NOT NULL CHECK (state IN ('READY', 'HISTORICAL', 'REVIEW')),
    parsed jsonb NOT NULL CHECK (
        parsed ? 'blocks' AND jsonb_typeof(parsed -> 'blocks') = 'array'
        AND NOT (parsed ? 'document')
    ),
    changed_at timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE evaluation_runs (
    run_id text PRIMARY KEY,
    config jsonb NOT NULL CHECK (jsonb_typeof(config) = 'object'),
    created_at timestamptz NOT NULL DEFAULT now()
);
CREATE TABLE evaluation_results (
    run_id text REFERENCES evaluation_runs,
    case_id text,
    status text NOT NULL,
    metrics jsonb NOT NULL CHECK (jsonb_typeof(metrics) = 'object'),
    PRIMARY KEY (run_id, case_id)
);

CREATE TABLE audit_log (
    event_id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    actor_hash text NOT NULL,
    request_hash text NOT NULL,
    action text NOT NULL,
    details jsonb NOT NULL CHECK (jsonb_typeof(details) = 'object'),
    created_at timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX audit_request ON audit_log (request_hash, created_at);
