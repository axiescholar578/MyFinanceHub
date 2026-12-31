-- Rehearsal only. Apply to an explicitly isolated PostgreSQL cluster.
-- Run as one transaction; the caller commits only after verification.
do $policy$
declare
    target text;
    rel oid;
    columns text;
    role_name text;
    privilege_name text;
    owner_role oid;
    has_unowned_rows boolean;
begin
    if current_setting('myfinancehub.p51_authorization', true) is distinct from 'isolated-rehearsal' then
        raise exception 'P51 authorization requires an isolated rehearsal session';
    end if;
    lock table public.accounts, public.assets, public.holdings, public.transactions
        in access exclusive mode;
    if not exists (
        select from pg_proc where oid = to_regprocedure('auth.uid()') and prorettype = 'uuid'::regtype
    ) then
        raise exception 'P51 authorization requires auth.uid() returning UUID';
    end if;

    foreach target in array array['accounts', 'assets', 'holdings', 'transactions'] loop
        rel := to_regclass(format('public.%I', target));
        select relowner into owner_role from pg_class where oid = rel and relkind = 'r';
        if owner_role is null or not exists (
            select from pg_attribute where attrelid = rel and attname = 'user_id'
                and not attisdropped and atttypid = 'uuid'::regtype
        ) then
            raise exception 'P51 authorization requires an evidenced UUID user_id on public.%', target;
        end if;
        foreach role_name in array array['anon', 'authenticated'] loop
            if pg_has_role(role_name, owner_role, 'MEMBER') or exists (
                select from pg_roles where (rolsuper or rolbypassrls) and pg_has_role(role_name, oid, 'MEMBER')
            ) then
                raise exception 'API role % can bypass ownership on public.%', role_name, target;
            end if;
        end loop;
        execute format('select exists (select from public.%I where user_id is null)', target) into has_unowned_rows;
        if has_unowned_rows then
            raise exception 'Resolve missing ownership on public.% before applying P51 authorization', target;
        end if;
        if target in ('holdings', 'transactions') and not exists (
            select from pg_policy where polrelid = rel and polname = 'incident_freeze'
                and not polpermissive and polcmd = '*' and polroles = array[0::oid]
                and pg_get_expr(polqual, rel) = 'false' and pg_get_expr(polwithcheck, rel) = 'false'
        ) then
            raise exception 'Expected existing restrictive incident_freeze on public.%', target;
        end if;
    end loop;

    -- Accounts needs the previously evidenced unique key (id, user_id).
    alter table public.assets add constraint p51_assets_id_user_id_unique unique (id, user_id);
    foreach target in array array['holdings', 'transactions'] loop
        execute format('alter table public.%I alter column account_id set not null', target);
        execute format('alter table public.%I add constraint p51_account_owner_fk '
            'foreign key (account_id, user_id) references public.accounts (id, user_id)', target);
        execute format('alter table public.%I add constraint p51_asset_owner_fk '
            'foreign key (asset_id, user_id) references public.assets (id, user_id)', target);
    end loop;

    foreach target in array array['accounts', 'assets', 'holdings', 'transactions'] loop
        rel := to_regclass(format('public.%I', target));
        execute format('alter table public.%I alter column user_id set not null, enable row level security', target);
        select string_agg(quote_ident(attname), ', ' order by attnum) into columns
            from pg_attribute where attrelid = rel and attnum > 0 and not attisdropped;
        execute format('revoke all on table public.%I from public, anon, authenticated', target);
        execute format('revoke all (%s) on table public.%I from public, anon, authenticated', columns, target);
        if target in ('accounts', 'assets') then
            execute format('grant select on table public.%I to authenticated', target);
            execute format('create policy p51_owner_read on public.%I for select to authenticated '
                'using (user_id = (select auth.uid()))', target);
            execute format('create policy p51_read_boundary on public.%I as restrictive for select to public '
                'using (user_id = (select auth.uid()))', target);
        end if;

        foreach role_name in array array['anon', 'authenticated'] loop
            foreach privilege_name in array array['INSERT', 'UPDATE', 'REFERENCES', 'DELETE', 'TRUNCATE', 'TRIGGER'] loop
                if has_table_privilege(role_name, rel, privilege_name)
                    or (case when privilege_name in ('INSERT', 'UPDATE', 'REFERENCES')
                        then has_any_column_privilege(role_name, rel, privilege_name) else false end) then
                    raise exception 'Unexpected effective % privilege for % on public.%',
                        privilege_name, role_name, target;
                end if;
            end loop;
            if (role_name = 'anon' or target in ('holdings', 'transactions'))
                and (has_table_privilege(role_name, rel, 'SELECT')
                    or has_any_column_privilege(role_name, rel, 'SELECT')) then
                raise exception 'Unexpected effective SELECT privilege for % on public.%', role_name, target;
            end if;
        end loop;
    end loop;
end
$policy$;
