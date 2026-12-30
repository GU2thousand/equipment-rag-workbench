CREATE TABLE catalog_revision (
    singleton boolean PRIMARY KEY DEFAULT true CHECK (singleton),
    namespace uuid NOT NULL DEFAULT gen_random_uuid(),
    generation bigint NOT NULL DEFAULT 0,
    writer xid8
);
INSERT INTO catalog_revision DEFAULT VALUES;

CREATE FUNCTION mark_catalog_change() RETURNS trigger
LANGUAGE plpgsql SET search_path FROM CURRENT AS $$
BEGIN
    UPDATE catalog_revision
    SET generation = generation + 1, writer = pg_current_xact_id()
    WHERE singleton AND writer IS DISTINCT FROM pg_current_xact_id();
    RETURN NULL;
END;
$$;

CREATE TRIGGER version_revision
AFTER INSERT OR UPDATE OR DELETE OR TRUNCATE ON document_versions
FOR EACH STATEMENT EXECUTE FUNCTION mark_catalog_change();

CREATE TRIGGER permissions_revision
AFTER INSERT OR UPDATE OR DELETE OR TRUNCATE ON document_permissions
FOR EACH STATEMENT EXECUTE FUNCTION mark_catalog_change();

CREATE TRIGGER index_revision
AFTER INSERT OR UPDATE OR DELETE OR TRUNCATE ON document_index
FOR EACH STATEMENT EXECUTE FUNCTION mark_catalog_change();
