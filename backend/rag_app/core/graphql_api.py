from collections.abc import Callable, Iterator
from datetime import date

from graphql import (
    FieldNode,
    GraphQLError,
    OperationDefinitionNode,
    OperationType,
    build_schema,
    execute_sync,
    parse,
    validate,
)

from .eligibility import _preferred, _scope
from .models import Document, Locator, Plan, Principal, Query, Result
from .postgres import Catalog, PostgresStore

SCHEMA = build_schema("""
    type Query {
      document(id: ID!, domain: String! = "civic", asOf: String): Document
      documents(first: Int! = 20, offset: Int! = 0, domain: String! = "civic",
                region: String, serviceItem: String, applicableObject: String, asOf: String): [Document!]!
      policies(first: Int! = 20, offset: Int! = 0, region: String, serviceItem: String,
               applicableObject: String, asOf: String): [Document!]!
      search(question: String!, domain: String! = "civic", region: String, serviceItem: String,
             applicableObject: String, asOf: String): SearchResult!
    }
    type Document {
      id: ID!
      documentId: ID!
      title: String!
      domain: String!
      documentNumber: String!
      documentVersion: String!
      region: String!
      serviceItem: String!
      applicableObject: String!
      effectiveFrom: String
      effectiveTo: String
      sourceReference: String!
      blocks: [Block!]!
    }
    type Block {
      blockId: ID!
      kind: String!
      pageNumber: Int
      slideNumber: Int
      paragraphIndex: Int
      sheetName: String
      row: Int
      cellRange: String
      tableId: ID
    }
    type SearchResult {
      status: String!
      reasonCode: String!
      hits: [Hit!]!
      citations: [Citation!]!
    }
    type Hit {
      chunkId: ID!
      score: Float!
      document: Document!
    }
    type Citation {
      citationId: ID!
      chunkId: ID!
      quote: String!
      document: Document!
      pageNumber: Int
      slideNumber: Int
      paragraphIndex: Int
      sheetName: String
      row: Int
      cellRange: String
      tableId: ID
    }
""")


def _fields(node, depth: int = 0) -> Iterator[str]:
    if node.selection_set:
        for field in node.selection_set.selections:
            if depth >= 5 or not isinstance(field, FieldNode) or field.name.value.startswith("__"):
                raise ValueError("unsupported selection")
            yield field.name.value
            yield from _fields(field, depth + 1)


def _parse_request(source: str, variables: dict):
    if (
        not isinstance(source, str)
        or len(source) > 8192
        or not isinstance(variables, dict)
        or len(variables) > 16
    ):
        raise ValueError("request too large")
    size = 0
    for key, value in variables.items():
        if not isinstance(key, str) or (value is not None and not isinstance(value, (str, int))):
            raise ValueError("invalid variable")
        size += len(key) + len(str(value))
    if size > 8192:
        raise ValueError("variables too large")
    tree = parse(source, max_tokens=512)
    if len(tree.definitions) != 1:
        raise ValueError("one query required")
    operation = tree.definitions[0]
    if not isinstance(operation, OperationDefinitionNode) or operation.operation != OperationType.QUERY:
        raise ValueError("read-only query required")
    fields = list(_fields(operation))
    if len(operation.selection_set.selections) > 4 or len(fields) > 64 or fields.count("search") > 1:
        raise ValueError("query too expensive")
    if validate(SCHEMA, tree, max_errors=3):
        raise ValueError("invalid query")
    return tree


def _query(
    *,
    question="目录",
    domain="civic",
    region=None,
    serviceItem=None,
    applicableObject=None,
    asOf=None,
    id=None,
) -> Query:
    if not question.strip():
        raise ValueError("question required")
    return Query(
        question=question,
        domain=domain,
        region=region or "",
        service_item=serviceItem or "",
        applicable_object=applicableObject or "",
        as_of=date.fromisoformat(asOf) if asOf is not None else None,
        document_ids=(id,) if id is not None else (),
    )


def _location(loc: Locator) -> dict:
    return {
        "pageNumber": loc.page_number,
        "slideNumber": loc.slide_number,
        "paragraphIndex": loc.paragraph_index,
        "sheetName": loc.sheet_name,
        "row": loc.row,
        "cellRange": loc.cell_range,
        "tableId": loc.table_id,
    }


def _list_matches(documents: tuple[Document, ...], request: Query) -> tuple[Document, ...]:
    if request.service_item:
        documents = tuple(d for d in documents if d.service_item == request.service_item)
    if not request.region and not request.applicable_object:
        return documents

    groups: dict[tuple[str, str], list[Document]] = {}
    for doc in documents:
        region, _, applicant = _scope(doc)
        key = request.region or region, request.applicable_object or applicant
        groups.setdefault(key, []).append(doc)
    selected = {
        doc.document_id
        for (region, applicant), group in groups.items()
        for doc in _preferred(tuple(group), region, applicant)
    }
    return tuple(d for d in documents if d.document_id in selected)


def _documents(catalog: Catalog, docs: tuple[Document, ...], info) -> dict[str, dict]:
    ids = {doc.document_id for doc in docs}
    blocks = catalog.blocks(ids) if any("blocks" in _fields(node) for node in info.field_nodes) else {}
    return {
        d.document_id: {
            "id": d.document_id,
            "documentId": d.document_id,
            "title": d.title,
            "domain": d.domain,
            "documentNumber": d.document_number,
            "documentVersion": d.document_version,
            "region": d.region,
            "serviceItem": d.service_item,
            "applicableObject": d.applicable_object,
            "effectiveFrom": d.effective_from,
            "effectiveTo": d.effective_to,
            "sourceReference": d.source_reference,
            "blocks": [
                {"blockId": block.block_id, "kind": block.kind, **_location(block.locator)}
                for block in blocks.get(d.document_id, ())
            ],
        }
        for d in docs
    }


def _search_result(result: Result, catalog: Catalog, info) -> dict:
    allowed = {doc.document_id: doc for doc in catalog.documents}
    hits = [
        hit
        for hit in result.retrieval.candidates
        if allowed.get(hit.chunk.document.document_id) == hit.chunk.document
    ][:20]
    used = {hit.chunk.document.document_id for hit in hits}
    claims = []
    if result.answer.verified:
        sources = {
            (evidence.citation_id, chunk.chunk_id): chunk
            for evidence in result.retrieval.context
            for chunk in evidence.members or (evidence.chunk,)
            if allowed.get(chunk.document.document_id) == chunk.document
        }
        for claim in result.answer.claims:
            chunk = sources.get((claim.citation_id, claim.chunk_id))
            if not chunk or claim.citation_id not in result.answer.citations:
                continue
            doc = chunk.document
            if (
                claim.document_id != doc.document_id
                or claim.document_number != doc.document_number
                or claim.document_version != doc.document_version
                or claim.locator != chunk.locator
                or not claim.original_quote
                or claim.original_quote not in chunk.text
            ):
                continue
            claims.append(claim)
            used.add(claim.document_id)
            if len(claims) == 20:
                break
    docs = _documents(catalog, tuple(doc for key, doc in allowed.items() if key in used), info)
    return {
        "status": result.answer.status,
        "reasonCode": result.answer.reason_code,
        "hits": [
            {
                "chunkId": hit.chunk.chunk_id,
                "score": hit.score,
                "document": docs[hit.chunk.document.document_id],
            }
            for hit in hits
        ],
        "citations": [
            {
                "citationId": claim.citation_id,
                "chunkId": claim.chunk_id,
                "quote": claim.original_quote,
                "document": docs[claim.document_id],
                **_location(claim.locator),
            }
            for claim in claims
        ],
    }


def execute_query(
    store: PostgresStore,
    principal: Principal,
    query: str,
    variables: dict,
    *,
    search: Callable[[Query], Result],
    today: date,
) -> dict:
    def documents(info, first=1, offset=0, **filters):
        if not 1 <= first <= 50 or not 0 <= offset <= 10000:
            raise ValueError("invalid page")
        request = _query(**filters)
        snapshot = Query(
            question=request.question,
            domain=request.domain,
            as_of=request.as_of,
            document_ids=request.document_ids,
        )
        plan = Plan(query=snapshot, normalized=request.question, variants=(request.question,))
        with store.catalog(principal, plan, today) as catalog:
            selected = _list_matches(catalog.documents, request)[offset : offset + first]
            return list(_documents(catalog, selected, info).values())

    def document(info, **filters):
        matches = documents(info, **filters)
        return matches[0] if matches else None

    def retrieve(info, **filters):
        request = _query(**filters)
        result = search(request)
        if result.plan.query.domain != request.domain:
            raise ValueError("domain mismatch")
        with store.catalog(principal, result.plan, today) as catalog:
            return _search_result(result, catalog, info)

    roots = {"documents": documents, "policies": documents, "document": document, "search": retrieve}
    try:
        tree = _parse_request(query, variables)
    except (ValueError, GraphQLError, RecursionError):
        return {"data": None, "errors": [{"message": "Invalid or unsupported query"}]}
    result = execute_sync(SCHEMA, tree, root_value=roots, variable_values=variables)
    if result.errors:
        return {"data": None, "errors": [{"message": "Query failed"}]}
    return {"data": result.data}
