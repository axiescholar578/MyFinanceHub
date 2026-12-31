-- Execute only on an explicitly approved clean successor after local restore validation.
-- The operator creates p55_web LOGIN NOINHERIT NOBYPASSRLS roles
-- with new secrets through a private operator session before this transaction.
-- psql variable auth_owner contains the authenticated successor Auth UUID.
\set ON_ERROR_STOP on
BEGIN;
REVOKE ALL ON SCHEMA p51_ledger_53 FROM PUBLIC, anon, authenticated, service_role;
GRANT USAGE ON SCHEMA p51_ledger_53 TO p55_web;
SET LOCAL search_path TO p51_ledger_53, pg_catalog;
CREATE TABLE p55_owner_binding (
  singleton boolean PRIMARY KEY CHECK (singleton),
  auth_owner text NOT NULL CHECK (auth_owner = (auth_owner::uuid)::text)
);
INSERT INTO p55_owner_binding VALUES (true, :'auth_owner');
GRANT SELECT ON p55_owner_binding, p53_source, p53_valuation_snapshots, p53_provider_marks TO p55_web;
GRANT SELECT, INSERT, UPDATE, DELETE ON records, create_submissions, conversions, prices, fx_rates TO p55_web;
GRANT SELECT, UPDATE ON p53_market_settings TO p55_web;
GRANT INSERT ON p53_valuation_snapshots, p53_provider_marks TO p55_web;
GRANT USAGE ON SEQUENCE records_id_seq, conversions_id_seq, prices_id_seq, fx_rates_id_seq TO p55_web;
COMMIT;
