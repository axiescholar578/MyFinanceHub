-- Operator installation only. This file is rendered by p55.tenants.
CREATE SCHEMA p55_tenant_admin;
REVOKE ALL ON SCHEMA p55_tenant_admin FROM PUBLIC;
CREATE TABLE p55_tenant_admin.registry (
    auth_owner uuid PRIMARY KEY,
    namespace text NOT NULL UNIQUE,
    runtime_role text NOT NULL UNIQUE
);
REVOKE ALL ON TABLE p55_tenant_admin.registry FROM PUBLIC;

CREATE FUNCTION p55_tenant_admin.provision(requested_owner uuid, password_verifier text)
RETURNS TABLE(namespace text, runtime_role text)
LANGUAGE plpgsql SECURITY DEFINER
SET search_path = pg_catalog, pg_temp
AS $provision$
DECLARE
    tenant_key text := replace(requested_owner::text, '-', '');
    target_schema text := 'p55_tenant_' || tenant_key;
    target_role text := 'p55_member_' || tenant_key;
    registered p55_tenant_admin.registry%ROWTYPE;
    bound text;
    acl_role record;
    ddl constant text := @@TENANT_DDL@@;
BEGIN
    IF requested_owner IS NULL OR NOT EXISTS (
        SELECT 1 FROM auth.users WHERE id = requested_owner AND email_confirmed_at IS NOT NULL
    ) THEN
        RAISE EXCEPTION 'Tenant requires a verified Auth identity';
    END IF;
    IF password_verifier IS NULL OR length(password_verifier) > 300
        OR password_verifier !~ '^SCRAM-SHA-256\$[0-9]+:[A-Za-z0-9+/]+=*\$[A-Za-z0-9+/]+=*:[A-Za-z0-9+/]+=*$' THEN
        RAISE EXCEPTION 'Tenant requires a SCRAM credential verifier';
    END IF;

    PERFORM pg_advisory_xact_lock(hashtext(requested_owner::text), 55);
    SELECT * INTO registered FROM p55_tenant_admin.registry WHERE auth_owner = requested_owner;
    IF FOUND THEN
        IF (registered.namespace, registered.runtime_role) IS DISTINCT FROM (target_schema, target_role)
            OR NOT EXISTS (SELECT 1 FROM pg_namespace WHERE nspname = target_schema
                           AND nspowner = current_user::regrole::oid)
            OR NOT EXISTS (SELECT 1 FROM pg_roles r WHERE rolname = target_role AND rolcanlogin
                AND NOT (rolsuper OR rolcreatedb OR rolcreaterole OR rolreplication OR rolbypassrls OR rolinherit)
                AND NOT EXISTS (SELECT 1 FROM pg_auth_members WHERE member = r.oid)) THEN
            RAISE EXCEPTION 'Existing tenant registry requires administrative review';
        END IF;
        EXECUTE format('SELECT auth_owner FROM %I.p55_owner_binding WHERE singleton', target_schema) INTO STRICT bound;
        IF bound IS DISTINCT FROM requested_owner::text THEN
            RAISE EXCEPTION 'Existing private ledger has a different owner';
        END IF;
        RETURN QUERY SELECT target_schema, target_role;
        RETURN;
    END IF;
    IF EXISTS (SELECT 1 FROM pg_namespace WHERE nspname = target_schema)
        OR EXISTS (SELECT 1 FROM pg_roles WHERE rolname = target_role) THEN
        RAISE EXCEPTION 'Unregistered tenant objects require administrative review';
    END IF;

    EXECUTE format('CREATE ROLE %I LOGIN NOINHERIT NOSUPERUSER NOBYPASSRLS NOCREATEDB NOCREATEROLE NOREPLICATION PASSWORD %L',
                   target_role, password_verifier);
    EXECUTE format('CREATE SCHEMA %I', target_schema);
    EXECUTE format('REVOKE ALL ON SCHEMA %I FROM PUBLIC', target_schema);
    PERFORM set_config('search_path', format('%I,pg_catalog,pg_temp', target_schema), true);
    EXECUTE ddl;
    PERFORM set_config('search_path', 'pg_catalog,pg_temp', true);

    -- Strip administrator default grants, including managed-role defaults, before granting the runtime allowlist.
    FOR acl_role IN SELECT DISTINCT roles.rolname, a.grantee FROM (
        SELECT (aclexplode(nspacl)).grantee FROM pg_namespace WHERE nspname = target_schema
        UNION ALL
        SELECT (aclexplode(c.relacl)).grantee FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
        WHERE n.nspname = target_schema
    ) AS a LEFT JOIN pg_roles roles ON a.grantee = roles.oid
    WHERE a.grantee <> current_user::regrole::oid LOOP
        IF acl_role.grantee = 0 THEN
            EXECUTE format('REVOKE ALL ON SCHEMA %I FROM PUBLIC', target_schema);
            EXECUTE format('REVOKE ALL ON ALL TABLES IN SCHEMA %I FROM PUBLIC', target_schema);
            EXECUTE format('REVOKE ALL ON ALL SEQUENCES IN SCHEMA %I FROM PUBLIC', target_schema);
        ELSE
            EXECUTE format('REVOKE ALL ON SCHEMA %I FROM %I', target_schema, acl_role.rolname);
            EXECUTE format('REVOKE ALL ON ALL TABLES IN SCHEMA %I FROM %I', target_schema, acl_role.rolname);
            EXECUTE format('REVOKE ALL ON ALL SEQUENCES IN SCHEMA %I FROM %I', target_schema, acl_role.rolname);
        END IF;
    END LOOP;

    EXECUTE format('INSERT INTO %I.p55_owner_binding VALUES (true, $1)', target_schema) USING requested_owner::text;
    EXECUTE format('GRANT USAGE ON SCHEMA %I TO %I', target_schema, target_role);
    EXECUTE format('GRANT SELECT, INSERT, UPDATE, DELETE ON %1$I.records, %1$I.create_submissions, %1$I.conversions, %1$I.prices, %1$I.fx_rates TO %2$I', target_schema, target_role);
    EXECUTE format('GRANT SELECT ON %1$I.p55_owner_binding, %1$I.p53_source TO %2$I', target_schema, target_role);
    EXECUTE format('GRANT SELECT, INSERT ON %1$I.p53_valuation_snapshots, %1$I.p53_provider_marks TO %2$I', target_schema, target_role);
    EXECUTE format('GRANT SELECT, UPDATE ON %1$I.p53_market_settings TO %2$I', target_schema, target_role);
    EXECUTE format('GRANT USAGE ON SEQUENCE %1$I.records_id_seq, %1$I.conversions_id_seq, %1$I.prices_id_seq, %1$I.fx_rates_id_seq TO %2$I', target_schema, target_role);
    INSERT INTO p55_tenant_admin.registry VALUES (requested_owner, target_schema, target_role);
    RETURN QUERY SELECT target_schema, target_role;
END;
$provision$;

REVOKE ALL ON FUNCTION p55_tenant_admin.provision(uuid, text) FROM PUBLIC;
DO $restrict$
DECLARE
    role_name text;
BEGIN
    FOR role_name IN
        SELECT DISTINCT r.rolname FROM (
            SELECT (aclexplode(nspacl)).grantee FROM pg_namespace WHERE nspname = 'p55_tenant_admin'
            UNION ALL
            SELECT (aclexplode(relacl)).grantee FROM pg_class WHERE oid = 'p55_tenant_admin.registry'::regclass
            UNION ALL
            SELECT (aclexplode(proacl)).grantee FROM pg_proc
            WHERE oid = 'p55_tenant_admin.provision(uuid,text)'::regprocedure
        ) AS a JOIN pg_roles r ON r.oid = a.grantee WHERE r.rolname <> current_user
    LOOP
        EXECUTE format('REVOKE ALL ON SCHEMA p55_tenant_admin FROM %I', role_name);
        EXECUTE format('REVOKE ALL ON TABLE p55_tenant_admin.registry FROM %I', role_name);
        EXECUTE format('REVOKE ALL ON FUNCTION p55_tenant_admin.provision(uuid,text) FROM %I', role_name);
    END LOOP;
END;
$restrict$;
GRANT USAGE ON SCHEMA p55_tenant_admin TO @@ONBOARDING_ROLE@@;
GRANT EXECUTE ON FUNCTION p55_tenant_admin.provision(uuid, text) TO @@ONBOARDING_ROLE@@;
