"""Scoped, read-only Hindsight provider and optional, separately authorized writer."""

import re
from collections.abc import Callable

from aclarai_contracts import (
    Answer,
    Assertion,
    Evidence,
    Hold,
    Inventory,
    Ref,
    Scope,
    Status,
    from_dict,
    to_dict,
)

from .journal import EvidenceJournal as EvidenceJournal
from .native import Unverified, check, digest, evidence, lineage, pin
from .transport import Transport, segment

API_VERSION = 1
_PROTOCOL_ERRORS = (
    KeyError,
    TypeError,
    ValueError,
    AttributeError,
    IndexError,
    RecursionError,
)


def _answer(run: Callable) -> Answer:
    try:
        return Answer(Status.COMPLETE, tuple(run()))
    except Unverified as problem:
        return Answer(problem.status, reason=problem.reason)
    except _PROTOCOL_ERRORS:
        return Answer(Status.INCOMPLETE, reason="malformed provider response")


class HindsightProvider:
    """One provider per authorized bank. The editor only receives local results."""

    def __init__(
        self,
        scope: Scope,
        *,
        base_url: str,
        token_file: str,
        batch_size: int = 100,
        extension: bool = False,
        pages: bool = True,
        timeout: float = 10.0,
        recall: bool = False,
    ):
        self.scope = scope
        self._transport = Transport(
            scope, base_url=base_url, token_file=token_file, timeout=timeout
        )
        if not 1 <= batch_size <= 1000:
            raise ValueError("batch_size must be between 1 and 1000")
        self._batch = batch_size
        self._extension = extension
        if any(type(flag) is not bool for flag in (pages, extension, recall)):
            raise ValueError("expected boolean feature switches")
        self._pages = pages
        self._recall = recall

    def _get(self, path, **params):
        return self._transport.request(path, params)

    def _filters(self, mode="all_strict"):
        return {"tags": self.scope.tags, "tags_match": mode} if self.scope.tags else {}

    def _list(self, path, *, key="items", **params):
        result = {}
        total = None
        limit = min(self._batch, 100) if key == "operations" else self._batch
        while total is None or len(result) < total:
            page = self._get(path, limit=limit, offset=len(result), **params)
            check(
                page.get("bank_id", self.scope.workspace) == self.scope.workspace,
                "unexpected bank",
            )
            if total is None:
                total = page["total"]
            check(
                type(total) is int
                and total >= 0
                and page["total"] == total
                and page["offset"] == len(result)
                and page["limit"] == limit
                and isinstance(page[key], list)
                and len(page[key]) == min(total - len(result), limit),
                "partial inventory",
            )
            for row in page[key]:
                unit = segment(row["id"])
                check(unit not in result, "duplicate inventory row")
                result[unit] = row
        return result

    def _load(self, unit, cache, *, source=False):
        if unit in cache:
            return cache[unit]
        row = self._get("memories/" + segment(unit))
        check(row["id"] == unit, "mismatched memory detail")
        ids = lineage(self.scope, row)
        check(not source or not ids, "nested observation lineage")
        sources = tuple(self._load(i, cache, source=True) for i in ids)
        cache[unit] = evidence(self.scope, row, sources)
        return cache[unit]

    def detail(self, unit_id: str) -> Evidence:
        return self._load(unit_id, {})

    def resolve_evidence(self, refs: tuple[Ref, ...]) -> Answer[Evidence]:
        def resolve():
            check(
                all(r.scope == self.scope for r in refs), "scope denied", Status.DENIED
            )
            cache = {}
            return [pin(self._load(r.unit_id, cache), r) for r in refs]

        return _answer(resolve)

    def find_candidates(self, query: str, limit: int) -> Answer[Evidence]:
        """Recall is opt-in for an existing bank record. Never transmit caller-supplied query text."""

        def search():
            check(1 <= limit <= 100, "invalid candidate limit")
            # Fetch the same authorized set before local matching, so even
            # detail request IDs and order are independent of a private query.
            records, holds, _ = self._memories()
            check(not holds, "incomplete candidate inventory")
            item = next(
                (i for i in records.values() if query in (i.ref.unit_id, i.text)), None
            )
            if item is None or not self._recall:
                words = set(re.findall(r"\w+", query.casefold()))

                def score(r):
                    if r.ref.unit_id == query:
                        return len(words) + 1
                    return len(
                        words.intersection(re.findall(r"\w+", r.text.casefold()))
                    )

                ranked = sorted(
                    records.values(), key=lambda r: (-score(r), r.ref.unit_id)
                )
                return [r for r in ranked[:limit] if score(r)]
            response = self._transport.request(
                "memories/recall",
                body={
                    "query": item.text,
                    "budget": "low",
                    "max_tokens": min(4096, limit * 256),
                    **self._filters(),
                },
            )
            selected = response["results"][:limit]
            check(
                all(r["id"] in records for r in selected), "candidate outside inventory"
            )
            return [records[r["id"]] for r in selected]

        return _answer(search)

    def _memories(self):
        listed = self._list("memories/list", **self._filters())
        check(
            all(
                set(self.scope.tags) <= set(r["tags"])
                and r.get("bank_id", self.scope.workspace) == self.scope.workspace
                for r in listed.values()
            ),
            "inventory outside authorized scope",
        )
        cache = {}
        items = {}
        holds = []
        for unit, row in sorted(listed.items()):
            try:
                check(
                    all(s in listed for s in row.get("source_memory_ids", [])),
                    "source absent from scope",
                )
                item = self._load(unit, cache)
                check(
                    row["state"] == "valid"
                    and row["text"] == item.text
                    and sorted(row["tags"]) == list(item.tags)
                    and row["fact_type"] == item.metadata["hindsight"]["type"]
                    and (row.get("document_id") or unit) == item.ref.source_id
                    and (row.get("context") or "") == item.conditions
                    and sorted(row.get("source_memory_ids", []))
                    == [s.unit_id for s in item.sources],
                    "inventory changed",
                )
                items[unit] = item
            except Unverified as e:
                if (
                    e.status == Status.STALE
                    or row.get("fact_type") == "observation"
                    and e.status == Status.INCOMPLETE
                ):
                    holds.append(Hold(unit, e.reason))
                else:
                    raise
        return items, holds, listed

    def _scan(self):
        from .pages import validated_pages

        items, holds, listed = self._memories()
        pages = validated_pages(self, items, holds) if self._pages else ()
        # The host compares successive scans. Include metadata-only native changes
        # in its cursor without treating them as editorial revisions.
        cursor = digest([listed, tuple(items.values()), pages, holds])
        return Inventory(
            self.scope, tuple(items.values()), pages, tuple(holds), True, cursor
        )

    def inventory(self) -> Inventory:
        try:
            return self._scan()
        except Unverified as problem:
            reason = problem.reason
        except _PROTOCOL_ERRORS:
            reason = "malformed inventory"
        return Inventory(
            self.scope, (), holds=(Hold("inventory", reason),), complete=False
        )

    def _query(self, predicate, target, scope):
        if not self._extension:
            return Answer(Status.UNSUPPORTED, reason="relationships disabled")
        return _extension(
            self._transport,
            "query",
            {"predicate": predicate, "target": target, "scope": scope},
        )

    def related_to(self, goal: str) -> Answer[Assertion]:
        return self._query("related_to", goal, goal)

    def proposed_tests(self, goal: str) -> Answer[Assertion]:
        return self._query("proposed_test", goal, goal)

    def derived_from(self, original: str, scope: str) -> Answer[Assertion]:
        """Completed work linked to an earlier study, separate from proposed tests."""
        return self._query("derived_from", original, scope)

    def evidence_for(self, target: str, scope: str) -> Answer[Assertion]:
        return self._query("favors", target, scope)


def _extension(transport, operation, data):
    def invoke():
        raw = transport.request(
            operation, body={"authority": transport.scope, **data}, extension=True
        )
        check(
            ("items" in raw) and raw.get("authority") == to_dict(transport.scope),
            "missing scope or items",
        )
        answer = from_dict(
            Answer[Assertion], {k: v for k, v in raw.items() if k != "authority"}
        )
        if answer.status != Status.COMPLETE:
            raise Unverified(answer.status, "relationship verification failed")
        if operation == "approve":
            check(answer.items == (data["assertion"],), "missing approval receipt")
        if operation == "retract":
            check(not answer.items, "invalid retraction receipt")
        for a in answer.items:
            check(
                all(r.scope == transport.scope for r in a.citations),
                "scope denied",
                Status.DENIED,
            )
            if operation == "query":
                check(
                    (a.predicate, a.object, a.scope)
                    == (data["predicate"], data["target"], data["scope"])
                    and a.status
                    == ("pending" if a.predicate == "proposed_test" else "reviewed"),
                    "unexpected judgment",
                )
        return answer.items

    return _answer(invoke)


class RelationshipWriter:
    def __init__(
        self, scope: Scope, *, base_url: str, token_file: str, timeout: float = 10.0
    ):
        self._transport = Transport(
            scope, base_url=base_url, token_file=token_file, timeout=timeout
        )

    def approve(self, assertion: Assertion) -> Answer[Assertion]:
        if any(r.scope != self._transport.scope for r in assertion.citations):
            return Answer(Status.DENIED, reason="scope denied")
        return _extension(self._transport, "approve", {"assertion": assertion})

    def retract(self, assertion_id: str) -> Answer[Assertion]:
        return _extension(self._transport, "retract", {"id": assertion_id})
