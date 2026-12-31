# P55 multi-user private preview

This source-only candidate targets an authorized private trial with fictional records. Frozen RC3 remains the separately preserved single-owner release. The owner authorized the fictional-data preview. Attach only the validated candidate to a new private-source Free service. An initial build can start immediately. Public rollout and actual-data upload remain separately gated.

## Auth

For the private rehearsal, use the successor's unmodified built-in confirmation and recovery templates. Keep email confirmation enabled and anonymous sign-ins disabled. Put the exact HTTPS Render origin in Site URL and allow the exact callback paths `/auth/confirm` and `/auth/reset`. The hosted candidate uses PKCE and stores the verifier in the initiating browser's server-side session. Open the email link in the same browser and profile that requested it. If Render restarts and discards the session, request a new email within the provider quota.

Do not log raw callback URLs or query strings. Use the header and response protections of the application. Use two authorized project-team addresses only for hosted built-in SMTP tests. Supabase default mail allows two Auth emails per hour across the project. Local Supabase and Mailpit can rehearse signup and recovery independently of this hosted limit. The routes use Supabase Auth directly, so later SMTP or Send Email hook configuration does not require changing the application. Public email delivery remains NO-GO. [Supabase SMTP limits](https://supabase.com/docs/guides/auth/auth-smtp)

## Database and Render

The verified successor remains efdjnbvoigopnakyojhs. Keep SSL enforcement on. The owner verified the unprivileged `p55_onboarding` login, initializer and both TLS legs. Reuse that installation. It installs the registry and a constrained security-definer function that creates one isolated schema/role for a confirmed Auth UUID. The app uses the onboarding credential only for that function and the tenant-specific role for all working data. Keep all private schemas outside Data API exposure.

Use the source-only blueprint with one Render Free web process. Set `P55_PROJECT_REF`, `P55_ONBOARDING_DSN` for the successor Session pooler and its mounted CA, `P55_TENANT_SECRET` as at least 32 random bytes encoded as hex, `P55_ORIGIN`, and `P55_SUPABASE_PUBLISHABLE_KEY`. Keep the tenant credential key stable and privately backed up. The worker verifies client CA/hostname, both role names, and PostgreSQL backend TLS. Store no admin credentials in Render. Keep `P55_AUTH_OWNER_ID` and `P55_DATABASE_DSN` unset for the fictional preview. For a separately authorized final migration, set both only after exact cutoff reconciliation and owner binding, using the restored owner's separate p55_web credential. Resolve any pilot ledger for that UUID before switching to the inherited ledger. The app never provisions or hands out the inherited schema for other Auth users.

## Private registration gate

A Render Free web service has an internet-facing URL. Private preview means only the explicitly authorized tester accounts can register and sign in. Supabase built-in SMTP recipient restrictions alone are not the signup access control.

1. In successor efdjnbvoigopnakyojhs, leave signup disabled. Run p55/private-preview-signup.sql in the verified SQL Editor. It creates a fail-closed Auth hook in a private schema. Do not add this schema to the Data API.
2. Insert only the explicitly authorized project-team addresses using the local SQL Editor. Use normalized lower-case addresses and keep them private. Confirm there are no pre-existing unauthorized Auth users and disable anonymous sign-ins and unused identity providers. Register the Postgres function p55_preview_access.before_user_created under Authentication → Auth Hooks → Before User Created. Configure email confirmation and the exact redirect URLs listed above.
3. Once the hook is enabled and confirmed, enable signup for the preview and immediately verify direct Auth API denial for a non-allowlisted fictional address before filing private acceptance as passed. Confirm two authorized testers, respecting the two-email-per-hour limit shared by confirmation and recovery. Inspect only count and status evidence. If the hook is inactive or the negative check fails, turn signup off immediately.
4. Use a separate private source repository containing only the frozen RC1 archive contents and a new Render Free service. Verify plan, shared hours, bandwidth and billing controls before the initial build. Set the RC1 environment values privately. Keep inherited-owner environment variables unset, so no actual-data ledger can load. The existing Render service and its environment remain untouched.
5. Verify hosted onboarding and TLS using the new service. Record desktop/mobile browser checks, market and FX refresh using fictional holdings, dated portfolio snapshots, database size, Supabase usage and Render memory/usage. Verify publicly unreachable financial pages using an anonymous browser session and deny direct ledger API access. Record coverage gaps and any Free-plan limitations before calling the private preview ready.


## Restricted runtime installation

After the hosted direct signup restriction passes, run `python -m p55.setup_preview_runtime --ca "<successor CA path>"` from the workspace using its virtual environment. Enter only the successor admin password and the new onboarding password in the masked prompts. Keep the onboarding password in the password manager for the later Render environment. If installation reaches the separate login check but that check fails, stop and use the verify-only option only after diagnosis. Do not change hosted platform privileges or TLS policy to pass.
