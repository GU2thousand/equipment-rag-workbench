# Offline evidence mapping

Run the mapper from the repository root with the backend Python environment. It reads one case and a complete, frozen chunk catalog. It needs no model, database, or network connection.

Save this synthetic example as `request.json`. The repeated digit stands in for a real file digest.

```json
{
  "chunks": [{
    "document_id": "guide-v2",
    "document_version": "2",
    "source_hash": "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa",
    "block_id": "b3",
    "chunk_id": "c7",
    "locator": {"page_number": 3},
    "text": "补办时限为 15 日。"
  }],
  "evidence": [{
    "evidence_id": "e1",
    "document_id": "guide-v2",
    "document_version": "2",
    "source_hash": "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa",
    "locator": {"page_number": 3},
    "evidence_text_or_fact": "补办时限为１５日"
  }],
  "groups": [{"id": "g1", "any_of": ["e1"]}]
}
```

```sh
python -m evaluation.evidence request.json --output mapping.json
```

The command creates a new file. Omit `--output` to print the JSON report. The example confirms `c7` and marks `g1` complete.

## Input contract

Supply the full catalog for the run before examining its ranked hits. Keep gold evidence outside retrieval and generation. Convert source-specific positions to a shared convention before mapping. Use the same block namespace on both sides. If an old block ID cannot be translated, retain it in a private audit record and verify a native location and quote before supplying the alignment.

| Field | Rule |
| --- | --- |
| `document_id`, `document_number`, `document_family_id` | The target needs an ID or number. All supplied identifiers must agree. A family links releases and cannot authorize a different release. |
| `source_hash`, `document_version` | Chunks carry the full lowercase SHA-256 of the indexed file and its explicit version. Missing target values require review. |
| `hash_scope` | The default `file` compares file hashes. Set `origin` only for a target whose digest identifies a separate source original. Supply an independently checked `origin_hash` on the indexed chunk. The mapper trusts these inputs and does not read the original files. |
| `chunk_id`, `block_id` | Exact keys when supplied. A matching key cannot override a different hash, version, locator, or anchor. |
| `locator` | Supports `page_number` or inclusive `page_range`, `slide`, `shape_id`, `paragraph_index`, `table_index`, `line_start`, `line_end`, `sheet`, `row`, and bounded A1 `cell_range`. Page, slide, line, and row numbers start at one. Use consistent indexing for paragraph and table positions. A cell range requires a sheet. |
| `char_range` | Zero-based, half-open character offsets in the original block. Supply them only for literal slices without inherited text. The entire target interval must fit, and its text must match. |
| `evidence_text_or_fact` | Supply a source quote. The mapper compares case-sensitive NFKC text, ignores formatting whitespace, and preserves spaces between digits. It accepts pipe tables with optional Markdown borders and separator rows. A short anchor with fewer than four letters or digits requires review. |
| `unverified` | Set to true for an unchecked transcript. It can appear only in `possible`. |

The mapper checks the text on both sides of a quote, even with `char_range`. It rejects a partial identifier or amount with `partial_token`. For example, `X200` matches `型号X200。` and excludes `X200-Pro`. Only complete occurrences count when checking for repeated quotes.

Include units in numeric quotes. A bare number followed by a letter, a Chinese character, a percent sign, or a degree sign can be part of a quantity. The mapper treats these as continuations, even when the next Chinese character starts ordinary prose. It also keeps decimal fractions, comma-separated groups of three digits, and slash units together. Quote `3000元/年` in full.

## Reading the report

`input_sha256` hashes the validated request serialized by `Request.model_dump_json()`, including defaults. Save the original request privately. The report includes identifiers and reasons but omits the source text.

A `mapped` row has at least one confirmed chunk. Several overlapping chunks can cover the same verified character interval. Different locations with the same quote are `ambiguous`. Incomplete provenance or positions require `review`. Other outcomes are `version_changed` and `unmapped`. These states describe structural alignment. They do not verify a claim or prove answer correctness.

Each group takes the union of confirmed references for its `any_of` members. A confirmed reference in the ranked prefix proves a hit. A miss requires a complete mapping and a complete ranked prefix. Otherwise `GroupResult.hit_bounds` returns `(0, 1)`. For a list shorter than K, pass `exhausted=True` only when the run proves there were no more candidates. Compare full `ChunkRef` values so reused chunk IDs cannot match across versions.
