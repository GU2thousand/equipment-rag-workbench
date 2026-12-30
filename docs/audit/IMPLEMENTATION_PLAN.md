# Extend the equipment workbench with CivicKB

This feature targets `main`. The coordinator integrated the parallel work after freezing the equipment baseline. The API and database share a typed document identity. We locked the cases before development runs and the configuration before the held-out run. [Results](../results.md) describe the tested versions and open questions.

## Completed local stages and release gate

A check marks an executed stage. The [matrix](REQUIREMENTS_MATRIX.md) gives individual outcomes, including partial results.

- [x] M0. Compare code, inventory the public routes, run the original suites and replay archived controls. Record the equipment profile in `config`.
- [x] M1. Map versioned evidence in `evaluation`. Test ambiguous and changed sources. Keep historical inputs, outputs and review records local.
- [x] M2 to M6. Add shared contracts and domain profiles in `backend/rag_app`. Exercise each stage and the full request. Check both time and authorization again at citation.
- [x] M7. Reproduce selection loss, version contamination and missing safety steps. Test independent synthetic cases. Recheck private evidence separately.
- [x] M8 and M9. Build an original corpus, lock the family split and record provenance. Keep answers outside the query process.
- [x] M10. Run the same questions at every stage. Preserve failed and incomplete rows, rank traces and paired changes. Report any regression.
- [x] M11 and M12. Verify migration replay, actual SQL counts, Redis fault isolation and a production Next.js build. Validate the protected API and streamed body with different identities.
- [x] M13. Run independent source and runtime checks, including clean installation, desktop and mobile journeys, and fault injection. Reproduce findings before repair and rerun after repair.
- M14. Check the staged file list, licenses and private input before pushing only the feature branch. The PR and its Actions runs record hosted results for each revision. The owner decides whether to merge.

## Decision criteria

Keep original tests green. Reject any unauthorized evidence, stale answer reuse, silent loss of failed rows or test labels in inference. Measure context loss on fixed candidates before changing depth. Prefer the simpler operational setting when development accuracy ties and the difference falls within observed variance. Compare latency on at least five alternating runs with correct response checks and separate failure counts. The original public app has no CivicKB page or comparable streamed local answer. Use the same page without ISR as the rendering control and record a local search baseline before attributing a speed difference. A new path that cannot complete a normal request or handle a simulated outage fails its functional check. A performance claim needs repeatable differences larger than run variation and an identified bottleneck.

The branch is the rollback boundary. Keep existing stores untouched. Use dedicated database, cache keys, collection names and local ports. No automatic merge or deployment.
