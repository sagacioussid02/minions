# Design: notifier proof at consent

Read against main `35709f3`: `autonomy/notifier_check.py`,
`autonomy/consent.py`, gate 11 in `autonomy/gates.py`, `autonomy/act.py`, and
the consent grant and send-test writes in `web/lib/autonomy.ts`.

## Agreed by Claude and Dot

- The proof happens once per route and is sticky. No time-based expiry.
- Re-arming happens per route, never fleet-wide.
- There is one Needs-You item and no emails.
- Saved crew-merge consent is required for any merge.
- Spend, tenant isolation, destructive actions and production release
  consent stay unchanged.
- "I received it" clicked in HQ is not proof. It only shows that HQ is
  reachable. The proof must come through the out-of-band channel.

## P1. Consent files the test

When the owner grants autonomy consent on a project whose current route isn't
PROVEN, the same write sets `notifier_test_requested_at`. That write is the
grant path in `web/lib/autonomy.ts`, next to the existing send-test write. The
next review job sends the test exactly as it does today (`run_test`). For the
five founder projects nothing is backfilled or inferred: the owner re-confirms
consent or presses send-test.

## P2. The route is the unit

A route is `(tenant_id, immutable project id, channel, recipient,
config_generation)`. Its state is one of:

- `UNPROVEN`
- `PROVEN`
- `DEGRADED`
- `UNKNOWN`: missing or unreadable state. It refuses.

Changing the channel or recipient bumps `config_generation`, and the route goes
back to UNPROVEN. A project display name is never a key.

## P3. Honest observation labels

- `run_test` records `provider_accepted`: the mail server accepted the message.
  That is what it observes today, and it is no longer called "delivered".
- The test notification carries an authenticated one-time challenge link. A
  click records `owner_confirmed`.
- The challenge token is single-use and short-lived. It is bound to the route
  and to the owner.

## P4. Ordered observations

- Each observation carries a per-route sequence number. An older success never
  clears a newer failure.
- Self-heal narrows to a success on the same route at the current generation.
  Today `act.py` clears `autonomy_notify_failed_at` on any later delivered
  notice.
- A delivery on another project or channel never heals this one.

## P5. One Needs-You item

There is one item per project per config generation: "Merges wait for one test
notification on <project>". It has send-test inline. Retries are deduplicated
and bounded. The item closes only on a proof at the current generation.

## P6. Gate 11

Gate 11 reads the route state instead of the two nullable manifest fields
(`notifier_verified_at`, `autonomy_notify_failed_at`). The and/or precedence in
today's condition goes away with them.

## P7. Causality, owner and generation (Dot r1 on #834)

- A test attempt gets its per-route sequence number durably *before* the send.
  Claims are deduplicated per route and request generation. Completion is a
  monotonic compare-and-set that rejects a stale claim or a stale route
  generation.
- A challenge binds the exact notice id, its sequence, the current owner and
  session, the recipient and the generation. It needs an explicit
  authenticated action, never a plain GET that a mail scanner could follow. It
  is consumed atomically, once. Clicking an old notice never heals a newer
  failure.
- Invalidation covers more than a channel or recipient change. A change of
  owner or recipient authority, provider or credential, route config, or a
  project recreated under a new id invalidates exactly the routes that depend
  on it.
- "No emails" means no extra reminder emails. The test notification itself is
  still sent.
- A proof stays sticky until a real route change or a real failure.
- A valid proof is separate from authority. Revoking consent stops merge and
  send claims, but it doesn't delete a valid proof. A duplicate worker is
  refused without invalidating the legitimate winning proof.

## P8. One canonical cutover, not a second truth (Dot r1 on #834)

- Today `web/lib/autonomy.ts` writes the manifest JSON and then calls
  `saveConsent` (settings is authoritative). A request written only in the
  manifest update can't be atomic with consent. Consent (its canonical project
  id and consent generation in settings) and the route's test request are
  written in one transaction, on every grant path and on owner re-confirm. A
  partial or unreadable write fails closed.
- Two existing behaviours can never count as positive proof:
  - `notifier_check.save_keys` writes by display name.
  - `run_test` ignores a False return from persistence.
- Gate 11, `act.py`, HQ and the consent readers all read the same route
  snapshot. None of them falls back to the legacy flags with a permissive OR.
- A legacy `notifier_verified_at` that isn't bound to a route can't prove a new
  route. The rollout is: shadow, then compare, then a controlled cutover per
  route with a re-test. Nothing is inferred or backfilled, and there is no
  fleet-wide reset. Phase 2 stays dark.
- This spec approves no migration and no activation. Each needs Sidd's yes.

## Shared-provider failure

A confirmed failure of a shared credential or provider marks the routes that
actually depend on it UNKNOWN or DEGRADED. There is no cross-tenant toggle. A
configured fallback channel may carry notices only under an explicit policy,
and it never heals the failed primary.

## Decided: provider_accepted counts as PROVEN (Sidd, Dec 31 11:26 MST, relayed by Muse)

`provider_accepted` alone counts as PROVEN in Phase 1. It is labelled as
provider acceptance, never as "delivered". The challenge link still ships, so
`owner_confirmed` can land on the same notice. This keeps today's bar, which
go-tally, ts-tally, hello-minions and wordtally passed on Dec 17 and Dec 25.

## Deferred: Phase 2, degraded-mode merges (separate spec, not now)

This covers merges while a route is unproven. If it is ever built, all of these
hold:

- It requires saved, scoped crew-merge consent, plus a separate, explicit
  owner opt-in per project. It is off by default, and no migration turns it
  on; the five founder projects never start opted in.
- Low-risk classes only. No merge that triggers an automatic production
  release.
- It fails closed unless the HQ notice or outbox entry can be reserved when
  the merge is claimed.
- In flight means the merge call has been made, and its result is reconciled.
  A merge that is only queued or reserved re-checks health and consent.
- Receipts record the real PR, head and merge SHA, and say pending or
  delivered after reconciliation. They never say "owner notified" ahead of
  time.
