"""Exercise the public loopback demo after publishing the complete dev run."""

import argparse

import httpx

QUESTION = "云溪区社会组织首次申请社区书屋资助需要哪些申请材料？"
GRAPH = """
query Demo($question: String!) {
  document(id: "LC001-v2") { documentId documentVersion blocks { blockId } }
  restricted: document(id: "LC018-v2") { documentId }
  search(question: $question) {
    status hits { chunkId }
    citations { chunkId quote document { documentId } }
  }
}
"""


def require(condition: bool, message: str) -> None:
    if not condition:
        raise SystemExit(f"Smoke check failed: {message}")


def check(client: httpx.Client) -> None:
    health = client.get("/v1/health").raise_for_status().json()
    require(
        health["status"] == "ok"
        and health["documents"] > 0
        and health["date"] == "2026-10-01",
        "synthetic catalog is not ready",
    )
    require(
        client.get("/v1/documents/LC018-v2").status_code == 404,
        "restricted document visible",
    )

    payload = {"question": QUESTION}
    answer = client.post("/v1/ask", json=payload).raise_for_status().json()
    require(
        answer["status"] == "answered"
        and answer["verified"] is True
        and "开馆排班表" in answer["answer"],
        "current application material missing or unverified",
    )
    quotes = {
        (item["chunk_id"], item["quote"])
        for item in answer["citations"]
        if item["document_id"] == "LC001-v2"
        and item["document_version"] == "v2"
        and "开馆排班表" in item["quote"]
    }
    require(bool(quotes), "missing current citation")
    cached = client.post("/v1/ask", json=payload).raise_for_status().json()
    require(
        cached["cache_status"] == "hit"
        and cached["citations"] == answer["citations"]
        and cached["request_id"] != answer["request_id"],
        "Redis replay lost citations or reused request ID",
    )

    stale = (
        client.post("/v1/ask", json={**payload, "document_ids": ["LC001-v1"]})
        .raise_for_status()
        .json()
    )
    require(
        stale["status"] == "refused" and not stale["citations"] and not stale["claims"],
        "obsolete source answered a current question",
    )

    query = {"query": GRAPH, "variables": payload}
    result = client.post("/v1/graphql", json=query).raise_for_status().json()
    require(
        not result.get("errors") and bool(result.get("data")), "GraphQL returned errors"
    )
    data = result["data"]
    doc, search = data["document"], data["search"]
    require(
        data["restricted"] is None
        and doc["documentId"] == "LC001-v2"
        and doc["documentVersion"] == "v2"
        and bool(doc["blocks"]),
        "GraphQL catalog or access policy",
    )
    require(
        search["status"] == "answered"
        and bool(search["hits"])
        and any(
            item["document"]["documentId"] == doc["documentId"]
            and (item["chunkId"], item["quote"]) in quotes
            for item in search["citations"]
        ),
        "GraphQL search did not return the verified REST citation",
    )

    summary = client.get("/v1/evaluation").raise_for_status().json()
    require(
        summary["mode"] == "offline-synthetic-dev"
        and [(row["stage"], row["total"]) for row in summary["stages"]]
        == [(f"S{i}", 80) for i in range(5)],
        "expected the complete synthetic dev summary for S0 through S4",
    )
    print(
        "Passed catalog, access, answer, citation, Redis, refusal, GraphQL and dev summary checks."
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=28420)
    args = parser.parse_args()
    if not 1 <= args.port <= 65535:
        parser.error("invalid local port")
    with httpx.Client(
        base_url=f"http://127.0.0.1:{args.port}", trust_env=False, timeout=30
    ) as client:
        check(client)
