"""Synthetic operator fixtures. No local service, model, profile or vault."""

import json
from uuid import UUID

import pytest
from aclarai_contracts import Scope, Status

from aclarai_hindsight import EvidenceJournal, HindsightProvider
from aclarai_hindsight.screening import Policy, Snapshot, sha

BANK = "sample"
SCOPE = Scope("hindsight", BANK)
POLICY = Policy.load(
    {
        "schema": 1,
        "bank": BANK,
        "projects": {"desk": ["research"]},
        "profiles": [
            {
                "machine": "desk",
                "user": "tester",
                "profile": "default",
                "import": "role",
            }
        ],
    }
)
NS = sha("desk/tester/default")[:32]
TEST_TEXT = "A clean filter reduced the pressure drop during the second trial."
STAMP = "2025-01-01T00:00:00.000000+00:00"


def uid(i):
    return str(UUID(int=i))


def native(i, *, session=None, ordinal=None, batch=None, append=None):
    session = session or f"trial-{i}"
    tags = ["machine:desk", "bot:system.desk", "role:system", "session:" + session]
    meta = {"session_id": session, "source": "hermes:system.desk"}
    suffix = sha(session)
    if ordinal is not None:
        meta["turn_index"] = str(ordinal)
    if batch:
        part, total = batch
        meta.update(
            backfill_part=str(part),
            backfill_parts=str(total),
            backfill_sha256=sha("part" + str(part)),
        )
        suffix = sha("import-" + str(i))
    if append:
        suffix = "turn-" + sha(json.dumps([session, append]))
    return {
        "id": uid(i),
        "document_id": f"hermes-{NS}:{suffix}",
        "tags": tags,
        "parent_tags": tags.copy(),
        "metadata": meta,
        "parent_metadata": meta.copy(),
        "created_at": 10.0,
        "updated_at": 10.0,
        "settled": True,
        "failed": False,
        "type": "world",
        "parents": 0,
        "chunk_id": "chunk",
        "date": STAMP,
        "occurred_start": None,
        "occurred_end": None,
        "mentioned_at": STAMP,
        "edited_at": None,
        "document_updated_at": STAMP,
    }


def pair(row, index, *, state="completed", count=1):
    common = {
        "document_id": row["document_id"],
        "items_count": 1,
        "unit_ids_count": count,
        "extraction_errors_count": 0,
    }
    parent = uid(1000 + 2 * index)
    return [
        dict(
            id=parent,
            kind="batch_retain",
            status="completed",
            is_parent=True,
            num_sub_batches=1,
            **common,
        ),
        dict(
            id=uid(1001 + 2 * index),
            kind="retain",
            status=state,
            parent_operation_id=parent,
            sub_batch_index=1,
            total_sub_batches=1,
            **common,
        ),
    ]


class Source:
    """Record exact text selections. Use the same projections as the extension."""

    def __init__(self, *rows):
        self.rows = list(rows)
        self.attempts = []
        self.links = []
        self.empty = []
        self.reads = []
        self.texts = {}

    def snapshot(self):
        return Snapshot(POLICY, self.rows, self.empty, self.attempts, self.links)

    def request(self, path, *, body, extension):
        assert extension and body["authority"] == SCOPE
        snapshot = self.snapshot()
        if path == "screening_inventory":
            return snapshot.metadata()
        assert path == "screened_facts"
        selected = snapshot.requested(body["token"], body["documents"])
        self.reads.append(set(selected))
        return snapshot.facts(
            selected, {i: self.texts.get(i, (TEST_TEXT, None)) for i in selected}
        )

    def reader(self, state):
        broker = HindsightProvider(
            SCOPE, base_url="http://127.0.0.1:1", token_file="/unused", pages=False
        )
        broker._transport = self

        def persist(negative):
            state.clear()
            state.update(json.loads(json.dumps(negative)))

        journal = EvidenceJournal(SCOPE, None, None)
        return broker.screened(POLICY.sha256, journal, state, persist)


@pytest.mark.parametrize(
    "outcome", ["failed", "pending", "cancelled", "processing", "unknown"]
)
def test_backfill_with_an_unverified_attempt_withholds_the_whole_turn(outcome):
    part = native(1, session="A", ordinal=3, batch=(1, 2))
    other = native(2, session="A", ordinal=3, batch=(2, 2))
    src = Source(part, other)
    state = {}
    assert {r.ref.unit_id for r in src.reader(state).inventory().evidence} == {
        uid(1),
        uid(2),
    }
    src.reads.clear()
    src.attempts = pair(part, 1, state=outcome)
    assert not src.reader(state).inventory().evidence
    assert not src.reads
    # A lost receipt cannot turn an asynchronous request into a synchronous one.
    src.attempts = []
    assert not src.reader(state).inventory().evidence
    assert not src.reads
    src.attempts = pair(part, 1)
    assert {r.ref.unit_id for r in src.reader(state).inventory().evidence} == {
        uid(1),
        uid(2),
    }


def test_client_rechecks_backfill_outcome_before_text_even_without_withheld_flag():
    from aclarai_hindsight.coverage import admit

    part = native(1, session="A", ordinal=3, batch=(1, 1))
    src = Source(part)
    src.attempts = pair(part, 1, state="failed")
    meta = src.snapshot().metadata()
    for doc in meta["documents"].values():
        doc.pop("withheld", None)
    selected, _, counts = admit(meta, {})
    assert not selected and counts["blocked"]["unverified_write"] == 1


def test_failed_append_disappears_while_restricted():
    a, b = native(1), native(2)
    src = Source(a, b)
    src.links = [(uid(20), [uid(1), uid(2)], 20.0)]
    first, failed = pair(a, 1), pair(a, 2, state="failed")
    src.attempts = first
    state = {}

    def scan():
        # Reconstruct both provider and journal at every restart.
        return {e.ref.unit_id for e in src.reader(state).inventory().evidence}

    assert {uid(1), uid(2)} <= scan()
    assert len(scan()) == 3
    a["parent_tags"].append("#private")
    src.attempts = first + failed
    assert scan() == {uid(2)}
    src.attempts = first
    assert scan() == {uid(2)}
    a["parent_tags"].pop()
    assert scan() == {uid(2)}
    src.attempts = first + pair(a, 3)
    assert scan() == {uid(2)}
    assert all(uid(1) not in selected for selected in src.reads[2:])
    failed[1]["status"] = "completed"
    src.attempts += failed
    assert len(scan()) == 3
    for value in (TEST_TEXT, a["document_id"], "trial-1", uid(1004)):
        assert value not in json.dumps(state)


def codex(n, *, part=1, total=1, mode="live", status="completed", turn="T"):
    row = native(n)
    t = sha(turn)
    delivered = mode == "delivered"
    raw = "codex-" + sha(f"{t}/" + ("delivered/" if delivered else "") + str(part))
    session = sha("session")
    tags = ["machine:desk", "source:codex", "workspace:research", "session:" + session]
    meta = {
        "turn": t,
        "part": str(part),
        "parts": str(total),
        "sha256": sha("source"),
        "session_id": session,
        "source": "codex:desk",
        "workspace": "research",
    }
    if mode == "live":
        raw = "hermes-" + sha("codex-desk")[:32] + ":" + sha(raw)
        meta["kind"] = status
    elif delivered:
        meta.update(slice="delivered", turn_status=status)
    elif status != "completed":
        meta["turn_status"] = status
    row.update(
        document_id=raw,
        tags=tags,
        parent_tags=tags.copy(),
        metadata=meta,
        parent_metadata=meta.copy(),
    )
    return row


def live(*rows):
    source = Source(*rows)
    for i, r in enumerate(rows):
        if "kind" in r["metadata"]:
            source.attempts.extend(pair(r, i))
    return source


def units(src, state=None):
    inv = src.reader({} if state is None else state).inventory()
    assert inv.complete
    return {e.ref.unit_id for e in inv.evidence}


def test_child_replacement_and_swapped_associations_do_not_verify():
    a = native(1)
    src = Source(a)
    one, two = pair(a, 1), pair(a, 2)
    src.attempts = one + two
    state = {}
    assert units(src, state) == {uid(1)}
    original = one[1]["id"]
    one[1]["id"] = uid(4000)
    assert not units(src, json.loads(json.dumps(state)))
    one[1]["id"] = original
    one[1]["parent_operation_id"], two[1]["parent_operation_id"] = (
        two[0]["id"],
        one[0]["id"],
    )
    assert not units(src, state)
    assert src.reads == [{uid(1)}]


@pytest.mark.parametrize(
    "field,value",
    [
        ("extraction_errors_count", None),
        ("extraction_errors_count", False),
        ("extraction_errors_count", 1),
        ("unit_ids_count", None),
        ("unit_ids_count", "1"),
        ("unit_ids_count", 2),
        ("status", "pending"),
        ("status", "failed"),
        ("document_id", "another"),
        ("items_count", 2),
    ],
)
@pytest.mark.parametrize("position", [0, 1])
def test_explicit_single_item_outcomes(position, field, value):
    a = codex(1)
    src = live(a)
    src.attempts[position][field] = value
    assert not units(src)
    assert not src.reads


def test_multiple_appends_do_not_require_session_total_but_immutable_parts_do():
    a, b = native(1), codex(2)
    src = Source(a, b)
    src.attempts = pair(a, 1, count=7) + pair(a, 2, count=0) + pair(b, 3, count=7)
    assert units(src) == {uid(1)}
    src.attempts = pair(a, 1) + pair(b, 2) + pair(b, 3)
    assert units(src) == {uid(1)}
    src.attempts = []
    assert units(src) == {uid(1)}
    assert not units(Source(b))


@pytest.mark.parametrize("reverse", [True, False])
@pytest.mark.parametrize("changed", [True, False])
def test_duplicate_native_ordinal_is_a_persistent_veto(reverse, changed):
    first = native(1, session="A", ordinal=3, batch=(1, 1))
    other = native(2, session="A", ordinal=3, batch=(1, 1))
    if changed:
        other["metadata"]["backfill_sha256"] = other["parent_metadata"][
            "backfill_sha256"
        ] = sha("change")
    src = Source(first)
    state = {}
    assert units(src, state) == {uid(1)}
    src.rows = [other, first] if reverse else [first, other]
    assert not units(src, state)
    for survivor in (first, other):
        src.rows = [survivor]
        assert not units(src, state)
    assert len(src.reads) == 1


@pytest.mark.parametrize("index,allowed", [(None, False), (3, False), (4, True)])
@pytest.mark.parametrize("reverse", [True, False])
def test_verified_separate_append_and_import_overlap(index, allowed, reverse):
    first = native(1, session="A", ordinal=3, batch=(1, 1))
    other = native(2, session="A", ordinal=index, append=uid(1002))
    src = Source(other if reverse else first)
    src.attempts = pair(other, 1)
    state = {}
    assert len(units(src, state)) == 1
    src.rows = [first if reverse else other]
    assert bool(units(src, state)) == allowed


def test_ordinary_native_and_append_identity():
    ordinary = native(1, session="A", ordinal=1)
    imported = native(2, session="A", ordinal=2, batch=(1, 1))
    state = {}
    assert units(Source(ordinary), state)
    assert not units(Source(imported), state)
    assert not units(Source(ordinary, imported))
    ordinary["tags"], ordinary["parent_tags"] = [], []
    ordinary["metadata"], ordinary["parent_metadata"] = {}, {}
    assert not units(Source(imported, ordinary))
    op = native(3, append=uid(1002))
    src = Source(op)
    assert not units(src)
    src.attempts = pair(op, 1)
    state = {}
    assert units(src, state)
    op["metadata"]["turn_index"] = "2"
    assert not units(src, state)
    op["document_id"] = "hermes-" + NS + ":turn-" + sha(json.dumps([None, uid(1002)]))
    src.attempts = pair(op, 1)
    assert not units(src)


@pytest.mark.parametrize("field", ["metadata", "parent_metadata"])
@pytest.mark.parametrize(
    "value",
    [
        {"kind": "note"},
        {"workspace": "other"},
        {"source": "other"},
        {"bot": "another"},
        {"turn_index": "04"},
        {"machine": "elsewhere"},
        {"unknown": "value"},
        {"platform": {}},
    ],
)
def test_restricted_or_conflicting_fact_blocks_entire_document(field, value):
    a, b = native(1, session="A"), native(2, session="A")
    b[field].update(value)
    for rows in ((a, b), (b, a)):
        src = Source(*rows)
        assert not units(src)
        assert not src.reads


@pytest.mark.parametrize(
    "tag",
    ["#private", "no-upload", "#vault", "hindsight-generated", "builtin-target:note"],
)
def test_restrictions_block_earlier_than_fact_fetch(tag):
    a = native(1)
    a["parent_tags"].append(tag)
    src = Source(a)
    assert not units(src) and not src.reads


def test_earlier_answers_are_distinct_and_veto_later_live_overlap():
    main, early, wrapped = codex(1, mode="raw"), codex(2, mode="delivered"), codex(3)
    src = live(wrapped, early, main)
    state = {}
    assert units(src, state) == {uid(1), uid(2)}
    assert src.reads == [{uid(1), uid(2)}]
    src.rows = [wrapped]
    assert not units(src, state)
    assert len(src.reads) == 1
    assert not units(live(codex(4, status="failed")), state)


@pytest.mark.parametrize("status", ["failed", "interrupted"])
def test_stopped_copy_aliases_preserve_immediate_relationships(status):
    old, wrapped, other = (
        codex(1, mode="delivered", status=status),
        codex(2, status=status),
        native(3),
    )
    src = live(wrapped, old, other)
    src.links = [(uid(30), [uid(1), uid(3)], 20.0), (uid(31), [uid(2), uid(3)], 30.0)]
    reader = src.reader({})
    inv = reader.inventory()
    assert inv.complete
    assert {i.ref.unit_id for i in inv.evidence if not i.sources} == {uid(1), uid(3)}
    assert len(inv.evidence) == 3
    assert (
        len(reader.proof(tuple(i for i in inv.evidence if not i.sources)).observations)
        == 2
    )
    src.texts[uid(2)] = ("A different record was extracted.", None)
    state = {}
    assert units(src, state) == {uid(3)}
    src.rows = [old, other]
    assert units(src, state) == {uid(3)}


def test_multipart_vetoes_include_empty_and_restricted_siblings():
    a, b = codex(1, total=2), codex(2, part=2, total=2, mode="raw")
    assert units(live(a, b)) == {uid(1), uid(2)}
    assert not units(live(a))
    b["settled"] = False
    assert not units(live(a, b))
    b["settled"] = True
    b["parent_tags"].append("#private")
    a = codex(1)
    b["metadata"]["part"] = 2
    b["parent_metadata"]["part"] = "002"
    assert not units(live(a, b))
    src = live(a)
    src.empty = [b]
    assert not units(src) and not src.reads
    a["metadata"]["workspace"] = "elsewhere"
    assert not units(live(a))


def test_incomplete_and_unbound_snapshots_never_authorize_recovery():
    a = native(1)
    src = Source(a)
    state = {}
    assert units(src, state)
    src.rows = []
    src.empty = [a]
    src.attempts = pair(a, 1, state="failed")
    assert not src.reader(state).inventory().complete
    src.empty = []
    src.rows = [a]
    src.attempts = []
    assert not units(src, state)
    src.rows = [a, a]
    assert not src.reader(state).inventory().complete


def test_stock_resolution_cannot_bypass_restrictions():
    row = native(1)
    src = Source(row)
    reader = src.reader({})
    (item,) = reader.inventory().evidence
    assert reader.resolve_evidence((item.ref,)).items == (item,)
    row["tags"].append("#private")
    assert not reader.resolve_evidence((item.ref,)).items
    assert len(src.reads) == 2


def test_server_rejects_stale_token_and_partial_turn():
    from aclarai_hindsight.native import Unverified

    src = live(codex(1, total=2), codex(2, part=2, total=2))
    snap = src.snapshot()
    with pytest.raises(Unverified):
        snap.requested(snap.token, [next(iter(snap.mapping))])
    src.rows[0]["tags"].append("private")
    with pytest.raises(Unverified):
        src.snapshot().requested(snap.token, list(snap.mapping))


@pytest.mark.parametrize(
    "multiple,expected",
    [
        (
            False,
            [
                "8c133b2efdaed652af9cf9e943c30ef0108fe2cc260106ad1c663390793c647d",
                "bb752eba48a14be6a643566fa716178a722a39e3bc9112bdd30e31aabfa5d01d",
                "292c8708f07bee8bcd96194c2fa242daaf6f032b9bf83df76de1cf3438a47e39",
            ],
        ),
        (
            True,
            [
                "a22c233b1987279358733793198cd4ff46bfb885a1213ae22fb6908e3eb24aee",
                "90d228b3de014d58bce1b4e4f73b631d1cd67d9900fc8cd1f591afb17ac72c68",
                "021097d52f7e219f8b7c68a733951fc5c5f066b684d6fc59fd8ffb2b77fc5a1b",
            ],
        ),
    ],
)
def test_frozen_request_digests_use_native_unit_order(multiple, expected):
    a, b = codex(1, mode="raw"), native(2)
    rows = [dict(a, id=uid(4)), b, a, dict(b, id=uid(3))] if multiple else [a, b]
    src = Source(*rows)
    src.links = [(uid(15), [r["id"] for r in rows], 25)]
    src.texts = {
        r["id"]: (f"Run {n} used a 10 mm inlet.", "Bench A") for n, r in enumerate(rows)
    }
    for _ in range(2):
        src.rows.reverse()
        reader = src.reader({})
        inv = reader.inventory()
        direct = [e for e in inv.evidence if not e.sources]
        by_doc = [
            [e for e in direct if e.ref.source_id == r["document_id"]] for r in (a, b)
        ]
        assert [
            reader.proof(items).historical_id for items in by_doc + [direct]
        ] == expected


@pytest.mark.parametrize(
    "change", ["empty", "nested", "wrong", "partial", "unbound", "oversize"]
)
def test_incomplete_or_stale_join_is_never_an_empty_success(change, monkeypatch):
    from aclarai_hindsight import screening

    a = native(1)
    src = Source(a)
    src.attempts = pair(a, 1)
    if change == "empty":
        src.rows = []
    elif change == "unbound":
        a["document_id"] = None
    elif change == "oversize":
        monkeypatch.setattr(screening, "MAX_WRITES", 1)
    else:
        reply = src.request

        def corrupt(path, **kwargs):
            data = reply(path, **kwargs)
            if path == "screened_facts":
                if change == "partial":
                    data["documents"].clear()
                elif change == "wrong":
                    data["token"] = "stale"
                else:
                    next(iter(data["documents"].values()))[0]["source_memory_ids"] = [
                        uid(42)
                    ]
            return data

        src.request = corrupt
    inv = src.reader({}).inventory()
    assert not inv.complete and not inv.evidence
    if change in ("empty", "unbound", "oversize"):
        assert not src.reads


def test_missing_part_or_unsuccessful_consolidation_never_requests_turn_text():
    a, b = codex(1, total=2), codex(2, part=2, total=2)
    for field, value in (("failed", True), ("settled", False)):
        src = live(a, dict(b, **{field: value}), native(3))
        assert units(src) == {uid(3)} and src.reads == [{uid(3)}]
    src = live(a, b, native(3))
    src.attempts[3]["status"] = "pending"
    assert units(src) == {uid(3)} and src.reads == [{uid(3)}]


def test_twins_are_not_occurrence_proofs_and_distinct_support_sets_do_not_collapse():
    a, b = native(1), native(2)
    src = Source(a, b, dict(a, id=uid(3)))
    src.links = [
        (uid(20), [uid(1), uid(2)], 1.0),
        (uid(21), [uid(3), uid(2)], 1.0),
        (uid(22), [uid(1), uid(1), uid(2)], 1.0),
    ]
    reader = src.reader({})
    inv = reader.inventory()
    groups = [
        reader.proof([reader.units[r.unit_id] for r in i.sources])
        for i in inv.evidence
        if i.sources
    ]
    assert (
        len(groups)
        == len({g.key for g in groups})
        == len({g.equivalent for g in groups})
        == 2
    )


def test_document_size_unsafe_context_and_malformed_links_do_not_expose_partials():
    a, b = native(1), native(2)
    src = Source(a, b)
    src.links = [(uid(8), [uid(1), uid(2)], 11.0), (uid(9), [uid(2), uid(3)], 10.0)]
    for text in (
        (TEST_TEXT, "#no-upload"),
        ("token: private", None),
        ("x " * 6100, None),
        None,
    ):
        src.texts[uid(1)] = text
        assert units(src) == {uid(2)}
    src.texts = {uid(n): ("experiment " * 600, None) for n in (1, 2)}
    reader = src.reader({})
    assert len(reader.inventory().evidence) == 2
    assert reader.counts["blocked"]["cross_size"] == 1


def test_cannot_reuse_a_stale_screened_selection_against_new_journal():
    from aclarai_hindsight.native import Unverified

    a = native(1)
    src = Source(a)
    src.attempts = pair(a, 1)
    state = {}
    old = src.reader(state)
    assert old.inventory().complete
    a["tags"].append("#restricted")
    src.attempts += pair(a, 2, state="failed")
    assert not units(src, state)
    with pytest.raises(Unverified):
        old.verify_selection(state)


def test_metadata_change_before_text_records_only_vetoes(monkeypatch):
    a, b = native(1), native(2)
    src = Source(a, b)
    src.attempts = pair(a, 1)
    progress = {}
    initial = src.reader(progress)
    assert len(initial.inventory().evidence) == 2
    before = progress["receipts"].copy()
    request = src.request

    def changed(path, **kwargs):
        if path == "screened_facts":
            a["tags"].append("#private")
            src.attempts += pair(a, 2, state="failed")
            return {"stale": src.snapshot().metadata()}
        return request(path, **kwargs)

    src.reads.clear()
    monkeypatch.setattr(src, "request", changed)
    assert not initial.inventory().complete
    assert progress["receipts"] != before and not src.reads
    assert initial.resolve_snapshot(()).status != Status.COMPLETE
    monkeypatch.setattr(src, "request", request)
    a["tags"].pop()
    src.attempts = pair(a, 1)
    retry = src.reader(progress)
    assert [e.ref.unit_id for e in retry.inventory().evidence] == [uid(2)]
    assert retry.counts["blocked"]["missing_receipts"] == 1
    assert src.reads == [{uid(2)}]
    src.attempts += pair(a, 2)
    assert len(src.reader(progress).inventory().evidence) == 2


def test_long_session_screened_as_one_unit_even_when_last_fact_is_denied():
    rows = [native(n, session="shared") for n in range(1, 49)]
    src = Source(*rows)
    src.attempts = pair(rows[0], 1, count=len(rows))
    src.texts = {r["id"]: (TEST_TEXT * 6, None) for r in rows}
    state = {}
    reader = src.reader(state)
    inv = reader.inventory()
    assert inv.complete and len(inv.evidence) == 48
    assert len(reader.proof(inv.evidence).copies) == 1
    for value, reason in (("x " * 6100, "size"), ("#private", "restricted")):
        src.texts[uid(48)] = (value, None)
        reader = src.reader(state)
        assert not reader.inventory().evidence
        assert reader.counts["blocked"][reason] == 1
    src.reads.clear()
    rows[-1]["settled"] = False
    reader = src.reader(state)
    assert not reader.inventory().evidence
    assert reader.counts["deferred"]["consolidating"] == 1
    assert src.reads == []
