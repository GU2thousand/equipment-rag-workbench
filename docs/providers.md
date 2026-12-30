# CivicKB provider contracts

The default API uses local extraction and deterministic verification. The Python
factory accepts two optional arguments, `generator=StreamAdapter(model)` and
`verifier=check`. The same arguments work with `Workbench`. Each disables answer
cache reads and writes. Neither is an HTTP or CLI option.

## Stream selection

`rag_app.core.provider.StreamAdapter` calls `model.stream(messages)` with the
current question and eligible facts. The model receives no conversation history.
Its only output is a JSON object such as `{"claim_ids":["f1-1"]}`. Each ID must
appear in the supplied facts and occur at most once. An empty list means the
evidence is insufficient.

The adapter accepts text `delta` events, one `finish` with reason `stop`, an
optional `usage` object, and a final `done` with value `None`. A truncated stream,
repeated finish, malformed JSON, extra field, or selection over 65,536 characters
produces `GENERATION_FAILED`. The legacy `ChatModel.stream` drops choice indexes.
A provider must generate a single choice. The adapter cannot distinguish merged
fragments that form a single valid selection.

The server restores the original fact order, computes requested amounts or
dates locally, and verifies the full result. Missing required facts fail the
existing coverage checks. No provider text goes into the response stream.

## Semantic veto

`check(claim, chunk, plan)` runs after deterministic checks. It receives a copy
of each claim, its authorized source chunk, and the plan without conversation
history or rewritten variants. The chunk omits parent text, search text, and
access-control identities. The plan retains the resolved scope.

Only `True` permits the claim to remain. A `False` veto returns `UNSUPPORTED`.
An exception or nonboolean result returns `VERIFICATION_FAILED`. The shared
`generation_ms` budget covers generation and verification. On expiry, the API
returns `GENERATION_TIMEOUT`. A running callback can outlive the request.
The verifier cannot approve an invalid claim. Its semantic accuracy depends
on the supplied implementation.

## Timing and usage

`timings_ms.provider_ttft` measures monotonic time immediately before the
`stream` call to the first nonempty model delta. It excludes retrieval.
Without an observed delta, the field is absent. A worker that exceeds its
budget cannot publish its partial timings. The server separately records
`first_sse`, `first_verified`, `first_body`, and `request_total` relative to
request entry when applicable. [Stream measurements](streaming.md) describes
the client clock.

Only nonnegative signed 64-bit integer `prompt_tokens` and `completion_tokens`
from the usage event map to `input_tokens` and `output_tokens` in the trace.
The adapter omits cost and model names. A verifier returns no usage data.

The [offline tests](../backend/tests/test_providers.py) use synthetic events
and a controlled clock. They measure no live provider latency, cost, or
semantic accuracy.
