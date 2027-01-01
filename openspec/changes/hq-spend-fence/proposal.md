# HQ spend fence (A1, issue #772)

## Why

On Dec 31 at 18:51 MST, Muse's sprint watch captured a `/api/cost` response
that was wrong:
- **Figures:** hello $0.00, ts $7.10, go $6.53, no-project $0.00, and "of
  $100.00 budget".
- **Provenance:** it carried production's provenance: tenant fingerprint,
  production deployment id, production database label, 659
  ledger rows, and the correct totals.

The production ledger, read minutes later, did not decompose into that
split. Muse's assembly-path check (#772, Jan 1 02:56Z) gave three
impossibility proofs that this codebase's `/api/cost` cannot produce that
body from that ledger:
- hello at $0.00 is unreachable while the totals stay correct;
- ts at $7.10 exceeds ts's own group total;
- no production manifest carries the $100 wording.

Provenance labels come from configuration. They are not proof. HQ needs a
response that proves its own figures, a serving side that records what it
actually sent, and a way to tell our body from one assembled elsewhere.

## What changes

- **F0. Inventory first:** what answers for the production domain, and what
  each surface runs. The details are on the private thread, because this
  repository is public.
- **F1. Capture integrity:** a watch capture counts as evidence only with its
  raw bytes, headers and fetch path.
- **F2. Serve receipt:** `/api/cost` logs what it sent, keyed by the platform
  request id, with no new table.
- **F3. Ledger-verifiable response:** the per-bucket vector and an aggregate
  digest come from one snapshot, and an independent read-only verifier
  recomputes them.
- **F4. Deployment attestation:** a server-only signature over the body, so a
  body that didn't come from our server fails verification.
- **F5. Closing second surfaces:** recommendations only. Every setting change
  needs Sidd's yes.

## Not in scope

- Any runtime code in this PR.
- Any change to settings, caps, the ledger or cost admission.
- A migration, or a new secret. Either needs Sidd's yes.
- Any claim that the flip is cured before repeat live watches pass.
