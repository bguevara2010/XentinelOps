"""Load local runbooks and retrieve sections by cosine similarity."""

import argparse
from http.client import HTTPException
import json
import math
import os
from pathlib import Path
import re
from urllib.request import Request, urlopen
from uuid import UUID

import psycopg
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

from xentinelops_rca import APPROVAL_PREFIX, RCA_DIR

MODEL = "all-minilm:22m"
DIMENSION = 384
RUNBOOK_DIR = Path("docs/runbooks")


def embed(texts: list[str]) -> list[str]:
    base = os.environ.get("XENTINELOPS_OLLAMA_URL", "http://127.0.0.1:11434")
    request = Request(
        base.rstrip("/") + "/api/embed",
        data=json.dumps({"model": MODEL, "input": texts, "truncate": False}).encode(),
        headers={"Content-Type": "application/json"},
    )
    with urlopen(request, timeout=60) as response:
        vectors = json.load(response)["embeddings"]
    if len(vectors) != len(texts):
        raise ValueError("Ollama returned the wrong number of embeddings")
    for vector in vectors:
        if len(vector) != DIMENSION or not all(
            type(value) in (int, float) and math.isfinite(value) for value in vector
        ) or not any(vector):
            raise ValueError(f"Expected a nonzero, finite {DIMENSION}-dimension embedding")
    return [json.dumps(vector) for vector in vectors]


def read_sections(runbook: Path) -> tuple[str, list[tuple[str, str]]]:
    title_line, body = runbook.read_text(encoding="utf-8").split("\n", 1)
    title = title_line.removeprefix("# ").strip()
    sections = re.split(r"^## (.+)$", body, flags=re.MULTILINE)
    chunks = [(name.strip(), content.strip()) for name, content in zip(sections[1::2], sections[2::2])]
    if not title or not chunks or any(not name or not content for name, content in chunks):
        raise ValueError("Expected a runbook title and nonempty level-two sections")
    if len({name for name, _ in chunks}) != len(chunks):
        raise ValueError("Runbook section headings must be unique")

    return title, chunks


def read_approved_rca(path: Path):
    first, _, markdown = path.read_text(encoding="utf-8").partition("\n")
    if not first.startswith(APPROVAL_PREFIX):
        return None
    if not first.endswith(" -->") or not markdown.strip():
        raise ValueError(f"Invalid approved RCA document: {path}")
    metadata = json.loads(first[len(APPROVAL_PREFIX):-4])
    if (
        UUID(metadata["incident_id"]) != UUID(path.stem)
        or metadata["path"] != path.as_posix()
        or not metadata["approved_at"]
    ):
        raise ValueError(f"Invalid approved RCA reference: {path}")
    symptom = markdown.split("## Symptom\n", 1)[1].split("\n## ", 1)[0].strip().removeprefix("> ")
    title = "RCA: " + symptom[:120]
    return title, markdown.strip(), metadata


def load_runbooks(connection) -> int:
    if not RUNBOOK_DIR.is_dir():
        raise ValueError(f"Runbook directory does not exist: {RUNBOOK_DIR}")
    with connection.transaction(), connection.cursor() as cursor:
        cursor.execute("SELECT pg_advisory_xact_lock(hashtext('xentinelops_runbook_chunks'))")
        cursor.execute("CREATE EXTENSION IF NOT EXISTS vector")
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS runbook_chunks (
                path text NOT NULL,
                section text NOT NULL,
                title text NOT NULL,
                content text NOT NULL,
                embedding vector(384) NOT NULL,
                PRIMARY KEY (path, section)
            )
        """)
        cursor.execute("""
            ALTER TABLE runbook_chunks
            ADD COLUMN IF NOT EXISTS source_type text NOT NULL DEFAULT 'runbook',
            ADD COLUMN IF NOT EXISTS rca jsonb
        """)
        paths = []
        sections = []
        for runbook in sorted(RUNBOOK_DIR.rglob("*.md")):
            title, chunks = read_sections(runbook)
            path = runbook.as_posix()
            vectors = embed([f"{title}\n{section}\n{content}" for section, content in chunks])
            cursor.executemany("""
                INSERT INTO runbook_chunks (path, section, title, content, embedding)
                VALUES (%s, %s, %s, %s, %s::vector)
                ON CONFLICT (path, section) DO UPDATE SET
                    title = EXCLUDED.title, content = EXCLUDED.content, embedding = EXCLUDED.embedding
            """, [(path, section, title, content, vector)
                  for (section, content), vector in zip(chunks, vectors, strict=True)])
            paths.extend(path for _ in chunks)
            sections.extend(section for section, _ in chunks)
        for path in sorted(RCA_DIR.glob("*.md")):
            approved = read_approved_rca(path)
            if approved is None:
                continue
            title, markdown, metadata = approved
            vector, = embed([f"{title}\n{title}\n{metadata['action'][:250]}"])
            cursor.execute("""
                INSERT INTO runbook_chunks (path, section, title, content, embedding, source_type, rca)
                VALUES (%s, 'Incident RCA', %s, %s, %s::vector, 'rca', %s)
                ON CONFLICT (path, section) DO UPDATE SET title = EXCLUDED.title,
                    content = EXCLUDED.content, embedding = EXCLUDED.embedding,
                    source_type = EXCLUDED.source_type, rca = EXCLUDED.rca
            """, (path.as_posix(), title, markdown, vector, Jsonb({
                key: value for key, value in metadata.items() if key != "path"
            })))
            paths.append(path.as_posix())
            sections.append("Incident RCA")
        cursor.execute("""
            DELETE FROM runbook_chunks
            WHERE source_type != 'policy' AND (path, section) NOT IN (SELECT * FROM unnest(%s::text[], %s::text[]))
        """, (paths, sections))
        cursor.execute("SELECT count(*) FROM runbook_chunks")
        return cursor.fetchone()["count"]


def search(connection, query: str) -> list[dict]:
    if not query.strip():
        raise ValueError("Search text must not be blank")
    vector, = embed([query])
    return connection.execute("""
        SELECT title, path, section, content, source_type, rca, 1 - (embedding <=> %s::vector) AS cosine_similarity
        FROM runbook_chunks ORDER BY cosine_similarity DESC, path, section LIMIT 3
    """, (vector,)).fetchall()


def connect():
    return psycopg.connect(
        host="127.0.0.1", port=15432, dbname="xentinelops_rag", user="xentinelops",
        password=os.environ.get("XENTINELOPS_RAG_DB_PASSWORD", "rag-local-dev"),
        connect_timeout=5, options="-c statement_timeout=5000", row_factory=dict_row,
    )


class KnowledgeLookupError(RuntimeError):
    pass


def lookup(query: str) -> list[dict]:
    try:
        with connect() as connection:
            return search(connection, query)
    except (OSError, HTTPException, psycopg.Error, ValueError, KeyError, TypeError) as exc:
        raise KnowledgeLookupError("Runbook retrieval failed") from exc


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("load")
    commands.add_parser("search").add_argument("query")
    args = parser.parse_args()
    with connect() as connection:
        result = {"stored_chunks": load_runbooks(connection)} if args.command == "load" else search(connection, args.query)
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()


def publication_status(approval: dict, markdown: str) -> str:
    """Check the indexed RCA body and its approval marker against SQLite state."""
    try:
        with connect() as connection:
            row = connection.execute(
                """
                SELECT 1 FROM runbook_chunks
                WHERE path = %s AND source_type = 'rca' AND section = 'Incident RCA'
                AND content = %s AND rca->>'incident_id' = %s AND rca->>'approved_at' = %s
                """,
                (approval["path"], markdown.strip(), approval["incident_id"], approval["approved_at"]),
            ).fetchone()
    except psycopg.Error:
        return "unavailable"
    return "published" if row else "not_published"


def index_policy(title: str, content: str, author: str) -> dict:
    from hashlib import sha256
    from textwrap import wrap

    path = "console/policies/" + sha256(title.casefold().encode()).hexdigest()[:24]
    chunks = wrap(content, width=650, replace_whitespace=False)
    try:
        vectors = embed([f"{title}\n{chunk}" for chunk in chunks])
        with connect() as connection, connection.cursor() as cursor:
            cursor.execute("SELECT pg_advisory_xact_lock(hashtext('xentinelops_runbook_chunks'))")
            cursor.execute("DELETE FROM runbook_chunks WHERE path = %s AND source_type = 'policy'", (path,))
            cursor.executemany("""
                INSERT INTO runbook_chunks (path, section, title, content, embedding, source_type, rca)
                VALUES (%s, %s, %s, %s, %s::vector, 'policy', NULL)
            """, [(path, f"Part {index}", title, f"Provided by {author}\n{chunk}", vector)
                  for index, (chunk, vector) in enumerate(zip(chunks, vectors, strict=True), 1)])
    except (OSError, HTTPException, psycopg.Error, ValueError, KeyError, TypeError) as exc:
        raise KnowledgeLookupError("Policy indexing failed. Verify the RAG database, schema and embedding model.") from exc
    return {"path": path, "chunks": len(chunks)}
