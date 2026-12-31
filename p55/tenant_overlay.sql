CREATE TABLE p53_archive_notice (singleton boolean PRIMARY KEY CHECK (singleton), binding text NOT NULL);
CREATE TABLE p53_source (relation text NOT NULL, source_id text NOT NULL, payload jsonb NOT NULL,
    PRIMARY KEY (relation, source_id));
CREATE TABLE p53_market_settings (singleton boolean PRIMARY KEY CHECK (singleton), payload jsonb NOT NULL);
INSERT INTO p53_market_settings VALUES (true, '{"hours":0}'::jsonb);
CREATE TABLE p53_valuation_snapshots (day text NOT NULL, evidence text NOT NULL, captured_at text NOT NULL,
    payload jsonb NOT NULL, PRIMARY KEY (day, evidence));
CREATE TABLE p53_provider_marks (holding text NOT NULL, ticker text NOT NULL, currency text NOT NULL,
    day text NOT NULL, price text NOT NULL, source text NOT NULL, PRIMARY KEY (holding, ticker, currency, day));
CREATE TABLE p55_owner_binding (singleton boolean PRIMARY KEY CHECK (singleton), auth_owner text NOT NULL
    CHECK (auth_owner = (auth_owner::uuid)::text));
