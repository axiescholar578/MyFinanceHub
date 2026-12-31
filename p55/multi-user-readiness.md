# P55 multi-user release gate

The owner requires independent self-service registration. Public signup, email/password authentication and email confirmation are target settings. Anonymous sign-ins remain disabled. The frozen RC3 release is single-owner and is not the multi-user deployment candidate. Keep registration closed on the successor until application and email acceptance pass.

## Existing behavior and isolation boundary

The original app.py /register route calls Supabase Auth sign_up and redirects to login. It does not implement the upgraded ledger onboarding or password recovery and returns raw registration exceptions. Frozen RC3 exposes sign-in only. p55.hosted binds one Auth UUID to p51_ledger_53 and requires its 267 source records. P53 page defaults, archive, opening cash and refresh capture that one owner. Changing the Supabase signup switch cannot provide safe ledger onboarding.

Reuse the P51 verified Auth UUID mapping and isolated PostgreSQL store pattern. Resolve the verified, email-confirmed identity to a unique, admin-controlled tenant binding before every financial operation and refresh job. Never route by submitted owner ID, email, a missing mapping or a fallback ledger. For the first multi-user candidate, use a private schema and nonprivileged database login per tenant. Keep tenant provisioning separate from the web runtime. Provision the initial empty ledger transactionally and idempotently on verified onboarding. Scope the web runtime to per-tenant credentials with no DDL, role creation or Auth administration privileges. A compromised web process remains a shared trust boundary and should be evaluated in release review.

No tenant schemas are exposed through PostgREST. Deny anon and authenticated direct access, revoke PUBLIC schema privileges and deny cross-tenant access at the database grant layer. Verify actual effective grants, rather than treating the original public-schema RLS policies as applicable to these private tables. Any later proposal to expose a financial API must introduce verified tenant-scoped authorization and an independent RLS review.

The migration target is the existing owner's verified successor Auth UUID and private ledger only. Compare its cutoff digest before first login. New users' archive, balances, market settings and snapshots start empty with no historical defaults or opening cash. Preserve RC3 locally, including its archive and all verified current functionality.

## Acceptance tests with fictional data

Reuse P51 two-owner schema, role and verified-session evidence, the legacy P51 policy rehearsal, and RC3 permission and TLS evidence as component tests. Run a new end-to-end rehearsal with two actual local Supabase Auth users and Mailpit. Cover signup, confirmation, sign-in, onboarding retries, recovery, expired and reused links, and failed or rate-limited sends. Verify overlapping IDs are isolated across list, edit, delete, archive, reporting and download paths. Verify independent login and manual market refresh jobs and snapshots. Verify tenant A's login cannot access tenant B's schema or alter bindings, and both users plus anonymous requests are denied direct Data API access to private ledgers. Verify migrated fixture data belongs to its owner and the second account is empty before posting. Repeat essential Auth/transport and email acceptance in the approved target with fictional records.

## Email and cost

Supabase stock SMTP is limited to project-team addresses and two Auth emails per project per hour. Confirmation, resend, and password recovery require an approved custom SMTP service or Send Email hook for public recipients. Both integration types are supported on Supabase Free. Verify sender/domain, redirects restricted to the approved origin, deliverability, recovery, resend cooldown, generic anti-enumeration responses, rate limits and abuse controls. A verified no-cost mail arrangement remains an open dependency for the US$0 target. [Supabase SMTP guidance](https://supabase.com/docs/guides/auth/auth-smtp) · [Auth rate limits](https://supabase.com/docs/guides/auth/rate-limits)
