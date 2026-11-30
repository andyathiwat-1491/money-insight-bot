# Controlled Production Cloud smoke test

Keep `SPENDING_PROD_WRITES_ENABLED=disabled` until the isolated owner configuration has passed read-only checks and the operator has separately approved the exact Production write. The current expense promotion path creates a normal verified expense. A marker in the description alone does not exclude it from analytics.

## Proposed scope

One real Discord slash command for **THB 1.00**, category **Food**, with description `PRODUCTION SMOKE TEST`. Expect one Atlas event to transition from pending to committed, one PostgreSQL replay-ledger entry, and one verified THB expense visible in the test owner's Dashboard. The genuine owner's transaction count and totals must stay unchanged.

Each bot process supports one configured Discord actor. Use the approved test owner's configuration for a dedicated run with the genuine owner's bot and recovery processes stopped. Verify an empty pending queue for the test owner before starting, since the built-in recovery loop starts with the write gate enabled. Keep the test command in the approved guild and limit access to the test owner.

For the approved run, enable `SPENDING_PROD_SMOKE_ONLY=1` in the single TEST-scoped process. It accepts only the specified Food expense and reserves the first matching interaction key in memory. Recovery is limited to that key. Use one process for the entire window, with no auto-restart. If the process stops before verification completes, close the write gate and reconcile the captured event before considering a targeted retry. Starting a new process clears the in-memory restriction.

1. Use a dedicated confirmed Supabase Auth account and a dedicated Discord test account linked to each other, with a Food category owned by that account. Require separate approval for any Production provisioning. Prepare a separate runtime configuration scoped to this owner and the approved test guild and application. Keep the genuine owner's configuration stopped and unchanged.
2. Before any writes, verify the owner/category binding, RLS in both directions, the queue and restricted runtime grants, and zero eligible test-owner expenses. Check that operational and reporting jobs use owner-scoped queries and that no aggregate across both owners includes the test expense. Stop if the smoke data cannot be isolated.
3. After separate approval, start only the scoped runtime for the approved window. Submit a single clearly marked synthetic THB expense via the real Discord slash command. Confirm the same event reaches the Atlas queue, the Python promotion path, the PostgreSQL replay ledger and structured transaction, and the signed-in test owner's dashboard. Check that the genuine owner's eligible count and totals are unchanged.
4. Confirm idempotency using the same event key, never a second slash command. Verify there is one ledger entry and one structured transaction. Only exercise a live retry if the operator also approved the scoped retry and can target the specific test event without processing unrelated queue records. Otherwise record recovery as unverified live.
5. Disable writes and stop the scoped runtime when the test finishes or a check fails. Confirm the gate is closed. Keep only sanitized outcome codes and counts as evidence. Any cleanup affecting Production records requires separate approval and must preserve replay protection.

The queue applies its existing eight-day TTL to raw events. Keep the structured test expense under the isolated test owner and retain the private replay entry. Never use the genuine owner for this exercise.
