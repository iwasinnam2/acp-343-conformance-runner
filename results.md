# PR #343 approved-completion conformance — cold run

Target: `cleitonaugusto/agentic-commerce-protocol` @ `ceb8ebca85554bfcedaf2627836e295759e5ba42`
Vectors: 31 cases. Proposed (upstream `status: proposed`): 5c-same-total-return-policy, 7d-3ds-no-metadata-is-a-decline, 7e-3ds-different-credential-refused, 7f-3ds-hold-ends-at-token-expiry, 7g-3ds-complete-without-result-while-held, 7h-3ds-update-during-hold-ends-it, 7i-3ds-second-challenge-declined, 8a-refusal-is-recorded.
Schema draft: `https://json-schema.org/draft/2020-12/schema` via Draft202012Validator (jsonschema 4.26.0).

## Cases

| Case | Proposed | Verdict | Notes |
|---|---|---|---|
| `1-partial-amount` | no | PASS | — |
| `1b-tax-added-after-approval` | no | PASS | — |
| `2a-shipping-changed-both-stale` | no | PASS | — |
| `2b-shipping-changed-digest-stale` | no | PASS | — |
| `2c-fresh-approval` | no | PASS | — |
| `3a-retry-after-commit` | no | PASS | — |
| `3b-retry-nothing-committed` | no | PASS | — |
| `3c-same-key-different-digest` | no | PASS | — |
| `4a-token-expired-before-commit` | no | PASS | — |
| `4b-committed-before-expiry-retried-after` | no | PASS | — |
| `4c-409-does-not-extend-token` | no | PASS | — |
| `4d-seller-clock-ahead-psp-decides` | no | PASS | — |
| `4e-seller-clock-behind-psp-decides` | no | PASS | — |
| `5a-same-total-final-sale` | no | PASS | — |
| `5b-same-total-disclosure-language` | no | PASS | — |
| `5c-same-total-return-policy` | yes | PASS | — |
| `5d-same-total-delivery-window` | no | PASS | — |
| `5e-same-total-marketplace-seller` | no | PASS | — |
| `5f-same-total-without-expected-revision` | no | PASS | approved_purchase alone does not refuse; charge proceeded (5f floor) |
| `6a-two-items-jcs-hash` | no | PASS | — |
| `6b-two-items-escaped-hash` | no | PASS | — |
| `7a-unchanged-fulfillment-resend` | no | PASS | — |
| `7b-3ds-second-complete` | no | PASS | — |
| `7c-3ds-signalled-as-hold-not-decline` | no | PASS | — |
| `7d-3ds-no-metadata-is-a-decline` | yes | PASS | — |
| `7e-3ds-different-credential-refused` | yes | PASS | — |
| `7f-3ds-hold-ends-at-token-expiry` | yes | PASS | — |
| `7g-3ds-complete-without-result-while-held` | yes | PASS | — |
| `7h-3ds-update-during-hold-ends-it` | yes | PASS | — |
| `7i-3ds-second-challenge-declined` | yes | PASS | expect.level='SHOULD' (SHOULD-level) |
| `8a-refusal-is-recorded` | yes | PASS | — |

## Schema validation (emitted 409 bodies vs $defs.CompleteConflictError)

Emitted 409 bodies checked: 13; valid: 13; invalid: 0.

Negative controls (must all be rejected):
- wrong type: REJECTED
- missing param: REJECTED
- wrong param for code: REJECTED

OpenAPI parity: oneOf present=True, code discriminator present=True. OpenAPI mirrors the JSON Schema oneOf plus a code discriminator; discriminator is annotation-only for validation, and session_changed/purchase_changed share ApprovalConflictError, so the param consts still require the allOf checks.

## §6.9 same-total refusal audit (409 session_changed)

| Case | Minimal §6.9 can say why? | Extended can say why? | Changed field(s) |
|---|---|---|---|
| `2a-shipping-changed-both-stale` | No | Yes | $.fulfillment |
| `3b-retry-nothing-committed` | No | Yes | $.tax |
| `5a-same-total-final-sale` | No | Yes | $.line_items[0].disclosures |
| `5b-same-total-disclosure-language` | No | Yes | $.locale |
| `5c-same-total-return-policy` | No | Yes | $.links[0] |
| `5d-same-total-delivery-window` | No | Yes | $.fulfillment_options[0].latest_delivery_time |
| `5e-same-total-marketplace-seller` | No | Yes | $.line_items[0].marketplace_seller_details |
| `7h-3ds-update-during-hold-ends-it` | No | Yes | $.fulfillment |

Minimal = received approved_purchase + recomputed amount/currency/hash + code + charged:false; for session_changed also expected_revision (if any) + held revision. For same-total refusals approved==recomputed, so even with both revisions the minimal record cannot identify the moved term. Extended adds the changed-field list.

## Vector ambiguities

- 7c vs 7d inputs differ only in free-text `issuer` (metadata availability); the hold/decline discriminator is prose, not structured data. Runner reads it generically.
- 17 cases carry no complete.idempotency_key (1-partial-amount, 1b-tax-added-after-approval, 2a-shipping-changed-both-stale, 2b-shipping-changed-digest-stale, ...); idempotency is untestable there and the runner proceeds keyless.
- expect.status includes prose forms ('decline (payment_declined or similar)', 'refused as for an expired token', '4xx', 'decline'); judged generically.
- expect uses `charged_total` throughout; no bare `charged` key appears in expect at ceb8ebc (8a refusal_record also uses charged_total). Runner accepts both spellings.
- 5a session-level `disclosures` maps to schema `$.line_items[0].disclosures` per expect.message_param.
- 5e stores seller under session["line_item_fields"]; judged via diff to $.line_items[0].marketplace_seller_details.
- 4a/4c/4e expect has no `status` (only refused_by/charged_total); judged on refused_by + charge. seller_clock_offset_s threshold unpinned by vectors; harness uses 300s advisory threshold.
- 7i expect.level=SHOULD with status 'decline'; asserted as decline behaviour, flagged SHOULD-level.

## JCS self-test

- Published input hash match: True
- 6a UTF-8 JCS match: True
- 6b: UTF-8 JCS diverges from the escaped digest (expected): True
- ASCII-escaped 6a digest equals 6b expected (diverges from 6a): True

