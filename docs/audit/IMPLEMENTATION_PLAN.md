# Extend the equipment workbench with CivicKB

One feature PR targets `main`. The baseline precedes every change. Evidence mapping and new data can proceed separately. Shared types precede parsing, query, eligibility, retrieval and verification. Only the coordinator integrates those outputs. The API and database share a typed document identity. The UI consumes the API. Freeze the cases before tuning on development questions. Freeze the configuration before running the held-out split.

## Ordered work

- [x] M0. Compare code, inventory the public routes, run the original suites and replay archived controls. Record the equipment profile in `config`.
- [ ] M1. Map versioned evidence in `evaluation`. Test ambiguous and changed sources. Keep historical inputs, outputs and review records local.
- [ ] M2 to M6. Add shared contracts and domain profiles in `backend/rag_app`. Exercise each stage and the full request. Check both time and authorization again at citation.
- [ ] M7. Reproduce selection loss, version contamination and missing safety steps. Test independent synthetic cases. Recheck private evidence separately.
- [ ] M8 and M9. Build an original corpus, lock the family split and record provenance. Keep answers outside the query process.
- [ ] M10. Run the same questions at every stage. Preserve failed and incomplete rows, rank traces and paired changes. Report any regression.
- [ ] M11 and M12. Verify migration replay, actual SQL counts, Redis fault isolation and a production Next.js build. Validate the protected API and streamed body with different identities.
- [ ] M13. Run independent source and runtime checks, including clean installation, desktop and mobile journeys, and fault injection. Reproduce findings before repair and rerun after repair.
- [ ] M14. Review the staged file list, check licenses and scan for private input. Push only the feature branch. Check the pull request head and every required job. Leave merge to the repository owner.

## Decision criteria

Keep original tests green. Reject any unauthorized evidence, stale answer reuse, silent loss of failed rows or test labels in inference. Measure context loss on fixed candidates before changing depth. Prefer the simpler operational setting when development accuracy ties and the difference falls within observed variance. Compare latency on at least five alternating runs with correct response checks and separate failure counts. The original public app has no CivicKB page or comparable streamed local answer. Use the same page without ISR as the rendering control and record a local search baseline before attributing a speed difference. A new path that cannot complete a normal request or handle a simulated outage fails its functional check. A performance claim needs repeatable differences larger than run variation and an identified bottleneck.

The branch is the rollback boundary. Keep existing stores untouched. Use dedicated database, cache keys, collection names and local ports. No automatic merge or deployment.
