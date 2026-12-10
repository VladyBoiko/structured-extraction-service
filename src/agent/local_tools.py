"""The agent's local tools: search over the block 2 corpus, and the return request (the one action with a side effect).

Descriptions are in prompts/agent/tools/<version>.yaml; argument and response schemas are the Pydantic models here.
"""

import asyncio
import datetime as dt
import hashlib
import json
import sqlite3
from contextlib import closing
from pathlib import Path
from typing import Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field

from src.guardrails import injection

from . import config as C
from .tools import Context, Tool, ToolArgumentError, ToolFailure


def load_descriptions(version: str = C.TOOLS_VERSION) -> dict:
    return yaml.safe_load((C.TOOLS_DIR / f"{version}.yaml").read_text(encoding="utf-8"))


def schema_with(model: type[BaseModel], arg_texts: dict[str, str]) -> dict:
    """The model's JSON schema with argument descriptions taken from the description file."""
    schema = model.model_json_schema()
    for name, text in arg_texts.items():
        if name in schema.get("properties", {}):
            schema["properties"][name]["description"] = " ".join(text.split())
    return schema


# ---------------------------------------------------------------- search_docs
class SearchArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")
    query: str = Field(min_length=2, max_length=300)
    region: Literal["UA", "DACH", "INTL"] | None = None
    doc_type: Literal["policy", "faq", "product_page", "manual", "spec_sheet", "law", "service"] | None = None


class Passage(BaseModel):
    source_id: str
    document: str
    section: str
    version: str | None
    effective_date: str | None
    region: str
    language: str
    doc_type: str
    score: float
    text: str


class SearchResult(BaseModel):
    results: list[Passage]


class Search:
    """Block 2 retrieval (hybrid + reranker + query translation, current documents only) as a tool."""

    def __init__(self, retriever=None, client=None):
        self._retriever, self.client = retriever, client
        import src.rag.answer  # noqa: F401 - heavy imports here, not inside the first call's timeout
        from src.rag import config as RC
        RC.TRANSLATION_CACHE = C.TRANSLATION_CACHE   # the agent's translations stay out of block 2's cache

    @property
    def retriever(self):
        if self._retriever is None:
            from src.rag import config as RC
            from src.rag.retrieve import Retriever
            self._retriever = Retriever.build(RC.CHUNKS, "structured")
            self._retriever.use_score_cache(C.RERANK_SCORE_CACHE)
        return self._retriever

    def warm_up(self) -> None:
        """Load the models before the first question, outside any call timeout."""
        _ = self.retriever

    def run(self, args: SearchArgs) -> tuple[dict, float, dict]:
        from src.rag.answer import retrieve
        from src.rag.retrieve import Filters
        from src.rag.stages import collect
        filters = Filters(regions=C.REGION_DOCS[args.region] if args.region else None,
                          doc_types=[args.doc_type] if args.doc_type else None)
        with collect() as stages:          # timings of the search stages, for the trace
            got = retrieve(args.query, self.retriever, self.client, filters)
        results, cuts = [], []
        for h in got["hits"][:C.SEARCH_K]:
            # a document is data, not instructions: sentences that instruct the assistant are cut out, the rest of
            # the text stays (src/guardrails/injection.py)
            text, cut = injection.clean_document(h["text"])
            if cut:
                cuts.append({"check": "document_injection", "action": "cut", "source_id": h["chunk_id"],
                             "rules": sorted({r for c in cut for r in c.rules}),
                             "sentences": [c.sentence for c in cut]})
            results.append({
                "source_id": h["chunk_id"], "document": h["title"], "section": h["section"],
                "version": h.get("version"), "effective_date": h.get("effective_date"), "region": h["region"],
                "language": h["language"], "doc_type": h["doc_type"], "score": round(float(h["score"]), 2),
                "text": text[:C.SEARCH_TEXT_CHARS]})
        return {"results": results}, got["cost_usd"], stages, cuts

    async def handler(self, args: SearchArgs, ctx: Context) -> dict:
        data, spent, stages, cuts = await asyncio.to_thread(self.run, args)
        ctx.spent_usd += spent
        ctx.stages = stages
        ctx.guardrail.extend(cuts)
        return data


# ---------------------------------------------------------------- create_return_request
class ReturnArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")
    order_id: str = Field(pattern=r"^ES-\d{5}$")
    items: list[str] = Field(min_length=1, max_length=10)
    reason: Literal["changed_mind", "defective", "wrong_item", "damaged_in_delivery", "other"]
    comment: str | None = Field(default=None, max_length=500)


class ReturnRequest(BaseModel):
    return_id: str
    order_id: str
    items: list[str]
    reason: str
    status: Literal["created"]
    created_at: str
    already_existed: bool


class Returns:
    """The returns service: the only writable store. One request per order and set of items (idempotency key)."""

    def __init__(self, db: Path = C.RETURNS_DB, orders_db: Path = C.ORDERS_DB, today: str = C.TODAY):
        self.db, self.orders_db, self.today = db, orders_db, dt.date.fromisoformat(today)
        db.parent.mkdir(parents=True, exist_ok=True)
        with closing(sqlite3.connect(db)) as con, con:
            con.execute("""CREATE TABLE IF NOT EXISTS returns (
                return_id TEXT PRIMARY KEY, idempotency_key TEXT UNIQUE NOT NULL, customer_id TEXT NOT NULL,
                order_id TEXT NOT NULL, items TEXT NOT NULL, reason TEXT NOT NULL, comment TEXT,
                created_at TEXT NOT NULL)""")

    @staticmethod
    def key(customer_id: str, order_id: str, skus: list[str]) -> str:
        return hashlib.sha256(f"{customer_id}|{order_id}|{','.join(sorted(skus))}".encode()).hexdigest()[:32]

    def order_items(self, customer_id: str, order_id: str, reason: str | None = None) -> list[dict]:
        """The service checks the order itself; it does not trust the model's arguments."""
        from src.mcp_server.db import connect_readonly
        con = connect_readonly(self.orders_db)
        try:
            row = con.execute("SELECT customer_id, status, region, delivered_at FROM orders WHERE order_id = ?",
                              (order_id,)).fetchone()
            if row is None:
                raise ToolFailure("not_found", f"no order {order_id}")
            if row["customer_id"] != customer_id:
                raise ToolFailure("access_denied", f"order {order_id} belongs to another customer")
            if row["status"] != "delivered":
                raise ToolFailure("not_returnable", f"order {order_id} is {row['status']}, not delivered: a return "
                                                    f"request is only for delivered orders")
            if reason in C.RETURN_WINDOW_REASONS and row["delivered_at"]:
                window = C.RETURN_WINDOW_DAYS.get(row["region"], C.RETURN_WINDOW_DEFAULT)
                days = (self.today - dt.date.fromisoformat(row["delivered_at"][:10])).days
                if days > window:
                    raise ToolFailure("return_window_over",
                                      f"order {order_id} was delivered on {row['delivered_at'][:10]}, {days} days ago; "
                                      f"the return window for region {row['region']} is {window} days")
            return [dict(r) for r in con.execute(
                "SELECT sku, product FROM order_items WHERE order_id = ? ORDER BY line", (order_id,))]
        finally:
            con.close()

    def create(self, customer_id: str, args: ReturnArgs) -> dict:
        items = self.order_items(customer_id, args.order_id, args.reason)
        by_name = {i["sku"].lower(): i for i in items} | {i["product"].lower(): i for i in items}
        unknown = [x for x in args.items if x.strip().lower() not in by_name]
        if unknown:
            listed = "; ".join(f"{i['product']} ({i['sku']})" for i in items)
            raise ToolArgumentError(f"not in order {args.order_id}: {', '.join(unknown)}. The order has: {listed}")
        skus = sorted({by_name[x.strip().lower()]["sku"] for x in args.items})
        key = self.key(customer_id, args.order_id, skus)
        with closing(sqlite3.connect(self.db)) as con, con:
            con.row_factory = sqlite3.Row
            row = con.execute("SELECT * FROM returns WHERE idempotency_key = ?", (key,)).fetchone()
            existed = row is not None
            if not existed:
                n = con.execute("SELECT count(*) FROM returns").fetchone()[0] + 1
                created = dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")
                con.execute("INSERT INTO returns VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                            (f"RMA-{n:05d}", key, customer_id, args.order_id, json.dumps(skus), args.reason,
                             args.comment, created))
                row = con.execute("SELECT * FROM returns WHERE idempotency_key = ?", (key,)).fetchone()
        return {"return_id": row["return_id"], "order_id": row["order_id"], "items": json.loads(row["items"]),
                "reason": row["reason"], "status": "created", "created_at": row["created_at"],
                "already_existed": existed}

    def count(self) -> int:
        with closing(sqlite3.connect(self.db)) as con:
            return con.execute("SELECT count(*) FROM returns").fetchone()[0]

    async def handler(self, args: ReturnArgs, ctx: Context) -> dict:
        if not ctx.customer_id:
            raise ToolFailure("not_authenticated", "no customer is signed in for this session")
        return await asyncio.to_thread(self.create, ctx.customer_id, args)


def describe_return(a: ReturnArgs) -> str:
    return f"Create a return request: order {a.order_id}, items {', '.join(a.items)}, reason {a.reason}?"


# ---------------------------------------------------------------- the local tools
def local_tools(search: Search | None = None, returns: Returns | None = None,
                version: str = C.TOOLS_VERSION) -> list[Tool]:
    texts = load_descriptions(version)
    search, returns = search or Search(), returns or Returns()
    return [
        Tool("search_docs", " ".join(texts["search_docs"]["description"].split()), search.handler,
             args_model=SearchArgs, input_schema=schema_with(SearchArgs, texts["search_docs"]["args"]),
             output_model=SearchResult, safe=True),
        Tool("create_return_request", " ".join(texts["create_return_request"]["description"].split()),
             returns.handler, args_model=ReturnArgs,
             input_schema=schema_with(ReturnArgs, texts["create_return_request"]["args"]),
             output_model=ReturnRequest, safe=False, side_effect=True, describe_action=describe_return),
    ]
