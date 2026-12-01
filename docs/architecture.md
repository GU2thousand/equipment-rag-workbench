# Architecture

1. Parse each document and keep source positions such as page, slide, or cell range.
2. Chunk and embed the parsed text, then store vectors and provenance in Milvus.
3. Retrieve candidates via dense or hybrid retrieval, apply the context budget, and send the selected evidence to the answer model.
4. Validate citation IDs against the selected context. The answer carries the original source metadata.
5. Diagnose failures across original, parsing, chunking, candidate ranking, context selection, and generation. Compare the same questions when testing one change.

The workspace interface uses a React language context backed by localStorage. Its language setting is separate from the backend answer prompt.
