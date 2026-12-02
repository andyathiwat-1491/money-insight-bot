# Production PostgreSQL recovery evidence

On 30 November 2026, an authenticated read-only session on Supabase Production PostgreSQL 17.12 exported a consistent snapshot of `public` and `spending_private`. PostgreSQL 17.12 tools created a logical archive and restored it to a fresh loopback-only PostgreSQL 17 instance.

- The restored catalog matched the source snapshot for application relations, index definitions, constraints, functions, policies and object ACLs. Row counts matched for all six application tables.
- The local restore used a minimal Auth dependency containing the referenced user IDs and the definition of `auth.uid()`. This is an application recovery check. Supabase Auth accounts, credentials, sessions, managed service configuration and effective Production role memberships were outside the restore scope.
- The archive, dependency manifest and SHA-256 checksum remain in owner-only local storage outside the project. The temporary restore cluster was removed.
- Neither of the promotion functions from migrations 03 and 04 appeared in the source snapshot. Migration readiness remains on hold until the live dependencies, role grants and owner binding are reviewed. No Production DDL or application writes were performed.
