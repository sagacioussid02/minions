## ADDED Requirements

### Requirement: One table per domain is the single source

Each policy domain SHALL be defined by exactly one decision table, kept as a versioned data file in the repository. A generator SHALL produce exactly one Python module and one TypeScript module from each table, and no hand-written copy of a domain's rule SHALL decide anything once that domain is flipped. A generated module SHALL carry its table version and the table's content hash, and CI SHALL fail when a generated module differs from a fresh generation of its table.

#### Scenario: A rule edited in one runtime only
- **WHEN** a change edits the generated Python module or the generated TypeScript module without editing the table
- **THEN** CI regenerates from the table, the diff fails the build, and neither edit can merge

#### Scenario: A rule change done properly
- **WHEN** a table's rows change and its table version is bumped
- **THEN** both generated modules change in the same pull request, carry the new version, and are reviewed as one rule change through the normal gate

#### Scenario: An undeclared row overlap
- **WHEN** a table is submitted in which two rows' conditions can both match the same facts and the table does not declare the ordering intentional
- **THEN** generation fails: first-match-wins is a declared decision in the table, never an accident of row order

#### Scenario: A predicate at an unknown version
- **WHEN** a row names a registered predicate at a version the registry does not carry
- **THEN** generation fails, and no module silently substitutes another version of the predicate

### Requirement: The pure-function contract

A generated module SHALL be a pure function of its facts: it SHALL perform no I/O, read no clock, environment or randomness, and SHALL return the same verdict for the same facts in both runtimes. Time SHALL be supplied as a fact by the caller. Facts divide into durable facts (identities, scope, table and registry versions, consent state and epoch, head and revision, issue times and expiry instants) and the evaluation timestamp; a canonical fact digest SHALL cover durable facts only, and the evaluation timestamp SHALL NOT be part of any digest, because it differs at every honest re-check by construction. Every verdict SHALL be the domain's typed verdict — its outcome in the domain's own outcome set, the per-gate results and effective risk where the domain has them — and SHALL carry the table version, the table's content hash and a list of machine-readable reason codes in the table's stable order, for allows as well as refusals. The reason order is part of the verdict.

Facts SHALL be presented in the domain schema's canonical typed form: numbers finite (NaN and ±Infinity are malformed), timestamps as instants (zone carried or normalized to UTC by the caller), enum values within the schema's closed set, and a fact that was not read distinguished from a fact read as null — the two SHALL NOT be conflated, and each yields the semantics the schema assigns it.

#### Scenario: The grant-cap decision
- **WHEN** a caller asks whether a merge grant issued 25 hours ago is still valid
- **THEN** the caller passes the issue time and the current time as facts, and the verdict refuses with the grant-expiry reason, identically in Python and TypeScript

#### Scenario: Same facts, both runtimes
- **WHEN** the same fact set is decided by the Python module and by the TypeScript module
- **THEN** the typed verdict, the reason codes and their order are identical

#### Scenario: A non-finite number offered as a fact
- **WHEN** a fact set carries NaN or Infinity for a numeric fact
- **THEN** the verdict refuses with `fact_malformed:<name>`; the value is never compared by a row in either runtime

#### Scenario: Unread is not null
- **WHEN** a fact set marks a gate input "not read" where another fact set carries an explicit null for the same input
- **THEN** the two fact sets are judged by the schema's distinct semantics for each, and neither is silently rewritten into the other

### Requirement: Missing or malformed facts fail closed

A required fact that is missing, null where the domain's fact schema forbids it, or of the wrong type SHALL yield the domain's refuse verdict with a reason naming the fact (`fact_missing:<name>` or `fact_malformed:<name>`). A fact the schema defines as a complete set (domain 2's bound vector is the v1 case) SHALL refuse as incomplete when any member is missing or duplicated, with `fact_incomplete:<name>`. A precomputed fact — one computed by a pure helper outside the table, such as the risk floor or the protected-path hits — SHALL carry its provenance (helper identity and version, and the exact head it was computed over); a precomputed fact whose provenance names a different head than the fact set it sits in SHALL be malformed. No domain's default row SHALL allow: a fact combination matched by no other row SHALL fall to the explicit default row, which SHALL refuse. A table without an explicit default row, or with a fact combination no row and no default covers, SHALL fail generation.

#### Scenario: Route state unreadable
- **WHEN** the notifier route state fact is absent because the route record could not be read
- **THEN** gate 11 refuses with a reason naming the missing fact, and no other gate's pass can stand in for it

#### Scenario: A risk floor computed over yesterday's head
- **WHEN** the domain 1 fact set carries a precomputed risk floor whose provenance names a head other than the head the set is deciding
- **THEN** the verdict refuses with `fact_malformed`, rather than judging today's PR with yesterday's risk computation

#### Scenario: A table that can fall through
- **WHEN** a table is submitted whose rows leave a fact combination uncovered and whose default row is missing
- **THEN** generation fails and no module is produced from it

### Requirement: Parity is proven by one shared corpus

Each domain SHALL have one fixture corpus of fact sets with expected full typed verdicts — outcome, per-gate results, effective risk, and the complete reason list in its stable order — written from the domain's source specs. The Python test suite and the web test suite SHALL both run the same corpus against their generated module, and parity SHALL be judged by one aggregate parity gate over both suites' corpus results: if either suite mismatches the corpus on any case, the change SHALL fail. One suite passing is not parity. The corpus SHALL cover every scenario in the domain's source specs and every ruling the table transcribes, and SHALL include adversarial cases: overlapping rows decided only by declared order, a predicate at an unknown version, an incomplete bound vector, numeric precision edges, and an unread fact beside a null one.

#### Scenario: The runtimes diverge
- **WHEN** a generator change makes the TypeScript module allow a case the Python module refuses
- **THEN** the shared corpus case for those facts fails the aggregate parity gate, and the change cannot merge

#### Scenario: One suite green, the other red
- **WHEN** the Python suite matches the corpus on every case and the web suite mismatches on one
- **THEN** the aggregate parity gate fails the change; the passing suite does not carry it

#### Scenario: A row without evidence
- **WHEN** a table change adds or alters a row
- **THEN** the change is incomplete until the corpus gains the cases that pin the row's verdict and reasons

### Requirement: Domain 1 — merge and notifier gate decisions

The merge/notifier domain SHALL encode the eleven merge gates with the semantics `autonomy/gates.py` has today, unflattened. Its verdict SHALL be the source's typed verdict: an outcome of `would_merge`, `merge` or `left_for_owner`, the effective risk, and every gate's passed and deferred results. The domain SHALL preserve these semantics exactly:

- each gate's unread behaviour SHALL be the source's own, gate by gate, as the design's truth table records: gates whose inputs cannot be read fail (risk and protected paths on unreadable files, ci on an unknown conclusion, reviewers_on_sha on unreadable reviews or head, owner_hold on unreadable labels or unreadable changes-requested / held-by-question inputs, freeze on an unreadable freeze state, budget on an unreadable budget state, secret_scan on an unreadable diff or scan), while the autonomy gate SHALL defer on unread consent and gate 11 SHALL defer on an unread notifier proof, in every mode; a gate whose data does not exist yet — the scope gate with no planned scope recorded — is deferred;
- a deferred gate SHALL block a real merge but SHALL NOT block a shadow `would_merge`, and in `on` mode every deferred gate SHALL be rewritten as a failure ("not known, so a live merge waits") before the outcome is decided, so no deferral survives into an `on` verdict; a known failing autonomy or notifier gate SHALL be deferred in shadow mode — the shadow verdict records `would_merge` with the gate marked deferred — and SHALL be a plain failure in `on` mode;
- `would_merge` SHALL exist only in shadow mode, as an observational outcome; it SHALL NOT be an executable allow, and no effect site SHALL act on it;
- with the mode fact `off`, the outcome SHALL be `left_for_owner` regardless of the gates;
- the reviewed head SHALL be the current head; the owner hold SHALL cover both a human's unanswered changes-requested at that head and a live question holding the PR (`held_by_question`), and either SHALL block;
- the `notify_failed` fact SHALL keep its current effect on the outcome;
- gate 11's route facts SHALL come from the notifier-proof spec: route state (UNPROVEN, PROVEN, DEGRADED, UNKNOWN) at the current config generation, the latest observation with its per-route sequence and the latest failure (an older success SHALL NOT clear a newer failure), consent state (none, active, expired, paused) and generation, and a typed merge ask's scope and grant window. UNKNOWN route state SHALL refuse. A `provider_accepted` observation at the current generation SHALL make the route PROVEN for gate 11 in Phase 1, labelled as provider acceptance;
- the autonomous path and the owner path SHALL NOT cross: a manual or typed owner grant SHALL NOT satisfy the autonomous consent facts, and autonomous consent SHALL NOT be read as an owner grant.

A typed, scoped merge ask within its grant window (the earlier of 24 hours and any existing authority's expiry) SHALL be decidable under the owner path; prose SHALL NOT be a fact this domain accepts as an ask. This domain's corpus SHALL include every scenario of the notifier-proof spec, including route generation binding, the sequence and last-failure rules, generation reset on a channel, recipient, provider or owner change, and consent revocation, and the gate-parity cases: unread consent, unread notifier proof, a known failing autonomy gate and a known failing notifier gate in shadow and in `on` mode, the owner hold on a live question, and the owner hold with unread inputs.

#### Scenario: Provider acceptance proves the route
- **WHEN** the facts carry a `provider_accepted` observation at the route's current generation and consent in force
- **THEN** gate 11 passes, with the provider-acceptance reason recorded, and every other gate still applies

#### Scenario: An old success after a config change
- **WHEN** the only proof fact is a `provider_accepted` observation from before the current config generation
- **THEN** gate 11 refuses: the proof does not bind to the current route

#### Scenario: A newer failure over an older success
- **WHEN** the route's latest observation by sequence is a failure, and an earlier observation at the same generation was a `provider_accepted` success
- **THEN** gate 11 does not pass on the older success: the newer failure stands until a success at a later sequence on the same route and generation

#### Scenario: A deferred gate in shadow and in earnest
- **WHEN** the facts carry one gate deferred (its data does not exist yet) and every other gate passing, first with the mode fact `shadow`, then with `on`
- **THEN** the shadow verdict is `would_merge` with the gate marked deferred, and the `on` verdict is not `merge`: the same deferral that observation tolerates blocks the real merge

#### Scenario: Unread consent defers
- **WHEN** the consent fact carries the not-read marker and every other gate passes, first with the mode fact `shadow`, then with `on`
- **THEN** the autonomy gate is failed and marked deferred in both modes: the shadow verdict is `would_merge`, and the `on` verdict is not `merge` — a live merge waits because consent is not known, and the reason names the unread consent

#### Scenario: Unread notifier proof defers
- **WHEN** the notifier proof fact carries the not-read marker and every other gate passes, first with the mode fact `shadow`, then with `on`
- **THEN** gate 11 is failed and marked deferred in both modes: the shadow verdict is `would_merge`, and the `on` verdict is not `merge`

#### Scenario: A failing consent in shadow and in earnest
- **WHEN** consent is read and is not active (expired, paused or none) and every other gate passes, first with the mode fact `shadow`, then with `on`
- **THEN** the shadow verdict is `would_merge` with the autonomy gate marked deferred — shadow records what the gates would do whatever the consent — and the `on` verdict is not `merge`

#### Scenario: A failing notifier in shadow and in earnest
- **WHEN** the notifier is read and not proven, or the last notification failed, and every other gate passes, first with the mode fact `shadow`, then with `on`
- **THEN** the shadow verdict is `would_merge` with gate 11 marked deferred, and the `on` verdict is not `merge`

#### Scenario: A live question holds the PR
- **WHEN** the facts carry `held_by_question` for the PR, with labels read, no changes requested and no hold label
- **THEN** the owner hold fails and the outcome is not `merge`: the hold covers a live question, not only a changes-requested review

#### Scenario: Owner-hold inputs unreadable
- **WHEN** the labels fact, or the changes-requested / held-by-question facts, carry the not-read marker
- **THEN** the owner hold fails outright — it is not deferred in either mode: unreadable hold inputs fail the gate, unlike unread consent or notifier proof

#### Scenario: The kill switch
- **WHEN** the mode fact is `off` and every gate passes
- **THEN** the outcome is `left_for_owner`; no gate result turns `off` into an executable outcome

#### Scenario: Changes requested at the current head
- **WHEN** the facts carry a human's unanswered changes-requested on the PR at its current head, with the reviewed head equal to the head
- **THEN** the outcome is not `merge`, however the other gates stand

#### Scenario: A typed grant offered to the autonomous path
- **WHEN** the facts carry a typed owner merge grant for a PR but no autonomous consent in force
- **THEN** the autonomous path gains nothing from the grant: the consent gate keeps its own facts, and the grant is decidable only under the owner path

#### Scenario: A prose instruction offered as a merge ask
- **WHEN** the facts carry an owner's prose answer instead of a typed, scoped ask
- **THEN** the domain returns no merge allow from it; prose is advice, and only domain 3 can say what an answer authorizes

### Requirement: Domain 2 — cost-cap bounds verdicts consume the registry

The bounds domain SHALL judge a proposed spend against facts that carry, per bound, the atomic-admission registry entry (bound identity, cap, window rule, scope identity and registry version) and the committed figure computed by that spec's shared rule. The module SHALL NOT compute committed spend, read the ledger, or redefine a bound's cap, window or scope. A refusal SHALL name the bound that failed. A fact set carrying a registry version the table does not know SHALL refuse with `registry_version_unknown`. The fact set SHALL carry the complete bound vector for the registry version it names — every applicable bound exactly once — and a subset, a duplicated bound or a bound foreign to that registry version SHALL refuse with `fact_incomplete:bound_vector`: no subset of the registered bounds can yield a pass. The set of applicable bounds SHALL be the set the registry names for the effect's scope identity at the named registry version; a caller-supplied bound vector SHALL be checked against that set and SHALL NOT define it. The enforced verdict SHALL be computed inside the atomic-admission transaction, over the applicable set so derived and the committed figures that transaction reads under its locks; a verdict computed outside the transaction (a shadow computation or a preview) SHALL NOT authorize an admission. A change in committed figures between a preview and the admission SHALL NOT by itself refuse: the in-transaction verdict judges the figures as they stand, and refuses only on headroom actually insufficient or a figure actually unknown, naming the bound.

#### Scenario: The tenant bound fails
- **WHEN** the facts carry a proposed spend whose project bound passes but whose committed-plus-proposed figure exceeds the tenant bound's cap as registered
- **THEN** the verdict refuses and names the tenant bound, in both runtimes

#### Scenario: A subset of the bounds
- **WHEN** the facts carry only the bounds the proposed spend would pass, omitting a registered bound that would fail
- **THEN** the verdict refuses with `fact_incomplete:bound_vector`; the omission cannot manufacture a pass

#### Scenario: A registry the table has never seen
- **WHEN** the facts carry a registry version newer than the table knows
- **THEN** the verdict refuses with `registry_version_unknown` rather than judging against a stale registry

#### Scenario: A display-only figure is not a bound
- **WHEN** the facts carry the HQ weekly budget figure, which the registry records as display-only
- **THEN** no bound verdict is derived from it; it is not among the bounds judged

#### Scenario: A concurrent admission between preview and admit
- **WHEN** a preview verdict passes a proposed spend, a concurrent admission in the same scope then lands, and the real admission is attempted
- **THEN** the verdict is computed inside the admission transaction over the figures as they now stand: the admission proceeds if headroom still suffices, and refuses naming the bound only if headroom is now insufficient or a figure is unknown — never merely because the figures moved

#### Scenario: An applicable bound the caller left out
- **WHEN** a caller presents a bound vector omitting a bound the registry makes applicable to the effect's scope, and that bound would fail
- **THEN** the verdict refuses with `fact_incomplete:bound_vector`: completeness is judged against the registry's set for the scope, not against the caller's vector

### Requirement: Domain 3 — owner-answer effects

The answer domain SHALL decide which effect, if any, an owner answer authorizes, from the typed answer, its recorded target binding (tenant, canonical project id, question id and revision, and the exact decision, PR and head where relevant), its recorded qualifications, and current authority. Only a typed, scoped, unqualified answer whose binding is current SHALL yield its named effect. Prose, conditional or qualified answers SHALL yield `no_effect` with the `advice_only` reason. A stale, withdrawn, superseded or foreign binding SHALL yield `no_effect` with `target_not_current`. A legacy answer recorded before typed asks existed SHALL never be replayed as an authorization.

#### Scenario: A typed scoped merge ask
- **WHEN** the facts carry a typed merge ask bound to an exact PR and head, within its grant window, with authority in force
- **THEN** the verdict names the merge effect for that PR at that head, and for nothing else

#### Scenario: "Merge it" in prose
- **WHEN** the facts carry the owner's prose reply "merge it" on a question thread
- **THEN** the verdict is `no_effect`/`advice_only`: the reply is recorded as advice and authorizes no merge

#### Scenario: A conditional yes
- **WHEN** the facts carry an answer of "release only if tests pass"
- **THEN** the verdict is `no_effect`/`advice_only`; no condition is inferred or evaluated from prose

#### Scenario: The head moved after the ask
- **WHEN** a typed merge ask names a head that is no longer the PR's head
- **THEN** the verdict is `no_effect`/`target_not_current`, and the ask is not applied to the new head

### Requirement: No effect without a verdict, once a domain is flipped

Once a domain is flipped to enforcement, every effect site in that domain SHALL present a verdict from the current table version for the facts it acts on before effecting, and SHALL record the verdict, its reasons and its table version with the effect's existing receipt. An effect site handed a verdict from a stale table version SHALL refuse to act on it. Before the flip, the hard rule SHALL bind only the domain's already-wrapped sites, and the domain's rollout status SHALL be recorded in its table file.

A verdict is evidence, not a capability. A verdict SHALL bind to one effect identity — the tenant, project and repo, and the PR and head, task, decision, question and revision the effect acts on, as the domain uses them — and to a canonical digest of the durable facts it judged, the consent or authorization epoch and every expiry instant among them; the evaluation timestamp SHALL NOT be part of the digest, because time always advances between verdict and effect and a digest over it would refuse every delayed effect on unchanged authority. Before effecting, the site SHALL re-decide: it SHALL re-read the current relevant facts and re-evaluate the table with trusted current time at the effect's own linearization point, inside the conditional claim that performs the effect (the answer record's compare-and-set for domain 3, the merge dispatch's head and gate re-check for domain 1), and the effect SHALL proceed only if the fresh decision yields the same typed outcome for the same effect identity AND under the same authority epoch the presented verdict was earned under. The epoch is part of the verdict's binding, not merely a digested fact: if the authority epoch has moved — consent revoked and regranted, a grant superseded — the presented verdict SHALL NOT carry the effect even when the fresh decision under the new epoch yields the same typed outcome, because outcome equality across epochs is not authority transfer; the effect SHALL require a new verdict earned under the current epoch. Facts that genuinely moved refuse through the fresh decision itself — revoked consent, an advanced head, an expiry instant now passed. For domain 2 there is no earlier verdict to re-decide: the enforced verdict SHALL be computed inside the admission transaction itself (per the domain 2 requirement), so computation and re-check are one act. A stale, foreign or missing verdict SHALL refuse; the site SHALL NOT fall back to the recorded verdict. The effect's receipt SHALL record the digest of the durable facts actually evaluated at the effect, the evaluation time, the table version, the content hash and the reasons, and SHALL NOT record any secret value — secrets are never facts.

#### Scenario: A merge attempted on a stale verdict
- **WHEN** a merge dispatch presents a verdict generated under an older table version than the current one
- **THEN** the dispatch refuses and re-decides under the current version before any merge

#### Scenario: Same version, stale facts
- **WHEN** a verdict allows a merge under the current table version, and consent is revoked after the verdict is computed but before the dispatch effects
- **THEN** the dispatch re-decides on the current facts, the fresh verdict refuses on the moved epoch, and no merge effects — the current table version does not rescue a verdict whose facts are gone

#### Scenario: Consent revoked and regranted, same outcome
- **WHEN** a verdict allowing a merge is earned under consent epoch E, consent is then revoked and regranted — the epoch now E+2 — for the same PR at the same head, and the old verdict is presented at dispatch, where a fresh decision under the new epoch would again allow
- **THEN** the dispatch refuses the old verdict: its authority epoch is not the current one, and the same typed outcome under the new epoch does not transfer the old authority — the merge proceeds only on a new verdict earned under the current epoch

#### Scenario: A verdict carried to another PR
- **WHEN** a verdict computed for PR A at head H1 is presented to effect a merge of PR B, or of PR A at a different head
- **THEN** the effect refuses: the verdict's identity does not match the effect's, and no part of it transfers

#### Scenario: A grant that expired in the gap
- **WHEN** a typed merge grant's expiry passes between the verdict and the merge dispatch
- **THEN** the re-decision, evaluating with current time past the expiry instant, refuses — even though the verdict was valid when computed

#### Scenario: Time advanced, grant still valid
- **WHEN** a verdict allows an effect under a grant, time advances before the effect, and the grant's expiry instant has not yet passed, with every durable fact and the authority epoch unchanged — clock-only elapsed time
- **THEN** the re-decision at the effect yields the same typed outcome under the same epoch and the effect proceeds: the advanced clock alone is not a mismatch, and the receipt records the evaluation time and the digest of the durable facts actually evaluated

#### Scenario: An auditable merge
- **WHEN** a crew merge is effected under domain 1 after its flip
- **THEN** the merge receipt records the verdict, the reason codes, the fact digest, the evaluation time and the table version and content hash that allowed it

### Requirement: Shadow before enforcement, per domain

Before a domain flips, its policy verdicts SHALL run in shadow: computed beside the existing deciding path, written to a separate shadow record, and never producing an effect, a hold or a cost. Every disagreement between the shadow verdict and the deciding path SHALL be logged with both verdicts and both reason sets. A domain SHALL flip only on Sidd's explicit approval for that domain, and the flip change SHALL delete the hand-written path it replaces. Shadow records SHALL be labelled shadow in storage, SHALL carry the table version they were computed under, and SHALL NOT be rendered as decisions; a disagreement between shadow records of different table versions is a version difference, not a rule disagreement.

A flip SHALL be fenced against a mixed fleet. Each domain SHALL carry an enforcement epoch, and before the flip every effect and read site in the domain — direct dispatch paths included — SHALL be inventoried and recorded as shadow, enforced or fenced. The flip SHALL NOT be complete until every old executable is drained or restarted onto the new epoch, or fenced: a site running an older enforcement epoch SHALL refuse effects fail-closed rather than enforce the old policy beside the new one.

#### Scenario: Shadow disagrees with the old gate
- **WHEN** the shadow verdict refuses a merge the existing path allows
- **THEN** the existing path's decision stands for that merge, the disagreement is logged with both verdicts and reasons, and nothing about the merge changes

#### Scenario: The flip
- **WHEN** Sidd approves domain 1's flip and the flip change merges
- **THEN** the generated module decides gate evaluations and the hand-written web gate copy is deleted in the same change; no surface keeps a second rule

#### Scenario: An old worker after the flip
- **WHEN** the flip has landed but a worker process still runs the previous enforcement epoch and reaches a merge dispatch
- **THEN** the dispatch refuses fail-closed until the worker is drained or restarted onto the current epoch; the old policy is never enforced beside the new one

### Requirement: Rollback is a new version, never a reinstated one

Table versions and enforcement epochs SHALL only move forward. A rollback SHALL be a new table version — higher than every version before it, with a new content hash — whose rows restore the earlier rules, followed by regeneration; a superseded version SHALL never become current again, and an enforcement rollback SHALL likewise be a new, higher epoch in which the domain is unenforced. The owner's approval of a flip SHALL NOT pre-approve its rollback: each is a separate decision. Effects already taken SHALL stand, with their version and content hash on their receipts; a receipt is immutable evidence and SHALL NOT authorize reusing its verdict for a new effect. No rollback SHALL require a data migration or unwind stored state.

#### Scenario: A bad row ships
- **WHEN** a flipped domain's new row produces wrong refusals
- **THEN** the rollback lands as a new, higher table version restoring the earlier rows, both modules regenerate at that version, and merges allowed under the bad version remain merged with its version on their receipts

#### Scenario: A delayed verdict after a rollback
- **WHEN** a verdict stamped with a version from before a rollback is presented after the rollback, and its version number equals the version the rollback's rows were restored from
- **THEN** the effect still refuses it as stale: the current version is the rollback's new, higher one, and the old number is never current again
