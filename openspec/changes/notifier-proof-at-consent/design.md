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

## Shared-provider failure

A confirmed failure of a shared credential or provider marks the routes that
actually depend on it UNKNOWN or DEGRADED. There is no cross-tenant toggle. A
configured fallback channel may carry notices only under an explicit policy,
and it never heals the failed primary.

## Open decision for Sidd (before the build)

Does `provider_accepted` alone count as PROVEN, or only `owner_confirmed`?

- **Lean (Claude):** `provider_accepted` counts in Phase 1, labelled honestly,
  with the challenge link added so `owner_confirmed` arrives on the same
  email. That is today's rule, which proved go-tally, ts-tally, hello-minions
  and wordtally on Dec 17 and Dec 25. Requiring the click would re-block those
  four for no new safety.
- **Dot's point:** server acceptance is not inbox delivery. That is true, and it
  is also the bar those projects already passed.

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
