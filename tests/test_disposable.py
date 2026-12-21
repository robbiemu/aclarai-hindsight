"""Opt-in integration test. No running Hindsight required or accepted."""

import os
from dataclasses import replace

import pytest
from aclarai_contracts import Scope, Status

from aclarai_hindsight import HindsightProvider, RelationshipWriter

pytestmark = pytest.mark.skipif(
    os.getenv("ACLARAI_TEST_DISPOSABLE") != "1",
    reason="requires server[test] and isolated loopback listeners",
)


def test_real_hindsight():
    from disposable import disposable
    from scenarios import TRIALS, judgments, verify

    with disposable() as d:
        p = d.provider
        e1, e2 = (d.put(*trial) for trial in TRIALS)
        approved = judgments(e1, e2)
        writer = d.writer
        for a in approved:
            assert writer.approve(a).items == (a,)
            assert writer.approve(a).items == (a,)
        verify(p, approved)
        assert (
            writer.approve(replace(approved[0], rationale="changed")).status
            == Status.STALE
        )
        assert (
            HindsightProvider(d.scope, **d.config).related_to("G").status
            == Status.UNSUPPORTED
        )
        assert p.evidence_for("H2' OR 1=1 --", "G").items == ()
        assert p.find_candidates(e1.text, 4).items
        assert d.sql("SELECT count(*) FROM memory_links") == [(0,)]
        assert (
            p.resolve_evidence((replace(e1.ref, revision="old"),)).status
            == Status.STALE
        )
        assert (
            writer.approve(
                replace(
                    approved[0], id="old", citations=(replace(e1.ref, revision="old"),)
                )
            ).status
            == Status.STALE
        )

        # Same bank with a read grant cannot write. Narrow is granted at the
        # extension but denied by the site's native tag policy.
        assert (
            RelationshipWriter(d.scope, **d.config).approve(approved[0]).status
            == Status.DENIED
        )
        assert (
            RelationshipWriter(d.scope, **d.config).retract(approved[0].id).status
            == Status.DENIED
        )
        for scope in (
            Scope("hindsight", "other", d.scope.tags),
            Scope("hindsight", "research"),
            Scope("hindsight", "research", ("other",)),
        ):
            denied = HindsightProvider(scope, extension=True, **d.config)
            assert denied.related_to("G").status == Status.DENIED
            assert denied.resolve_evidence((e1.ref,)).status == Status.DENIED
        blocked = d.config | {"token_file": str(d.root / "NARROW")}
        assert (
            HindsightProvider(d.scope, extension=True, **blocked).related_to("G").status
            == Status.DENIED
        )
        denied_file = d.root / "untrusted"
        denied_file.write_text("invalid")
        denied_file.chmod(0o600)
        bad = HindsightProvider(
            d.scope,
            base_url=d.config["base_url"],
            token_file=denied_file,
            extension=True,
        )
        assert bad.related_to("G").status == Status.DENIED
        assert not bad.inventory().complete

        # Two independent memories with identical prose must remain distinct.
        copy = d.put("copy", e1.text)
        obs = d.put(
            "overview",
            "Observation about both.",
            sources=(e1.ref.unit_id, copy.ref.unit_id),
        )
        assert set(obs.sources) == {e1.ref, copy.ref}
        assert len(p.inventory().evidence) == 4
        d.sql(
            "UPDATE memory_units SET text='Updated source' WHERE id=%s",
            copy.ref.unit_id,
        )
        assert p.resolve_evidence((obs.ref,)).status == Status.STALE
        d.sql(
            "UPDATE memory_units SET tags=ARRAY['other'] WHERE id=%s", copy.ref.unit_id
        )
        assert p.resolve_evidence((obs.ref,)).status == Status.DENIED
        assert (
            writer.approve(
                replace(approved[0], id="foreign", citations=(copy.ref,))
            ).status
            != Status.COMPLETE
        )
        d.delete(obs.ref.unit_id)
        assert len(p.inventory().evidence) == 2

        # The Page validator uses actual stock GETs against seeded native rows.
        d.publish(e1)
        inv = p.inventory()
        assert inv.complete and len(inv.pages) == 1, inv.holds
        page = inv.pages[0]
        assert page.citations == (e1.ref,) and page.tags == ("trial", "type:topic")
        d.publish(e1, name="Changed title")
        assert p.inventory().pages[0].revision == page.revision
        d.sql("UPDATE mental_models SET last_refresh_failed_at=now() WHERE id='model1'")
        assert not p.inventory().pages and p.inventory().holds
        d.sql("""INSERT INTO mental_model_history (bank_id,mental_model_id,content)
              VALUES ('research','model1','{"kind":"refresh_failed"}'::jsonb)""")
        d.sql("UPDATE mental_models SET last_refresh_failed_at=NULL WHERE id='model1'")
        assert not p.inventory().pages
        d.publish(e1)
        assert p.inventory().pages == (page,)
        d.publish(e1, body="No content yet.")
        assert not p.inventory().pages
        d.publish(e1, purpose="conversation")
        assert not p.inventory().pages
        d.publish(e1)
        assert p.inventory().pages == (page,)

        pair = replace(approved[0], id="pair", citations=(e1.ref, e2.ref))
        assert writer.approve(pair).status == Status.COMPLETE
        d.sql("DELETE FROM aclarai_citations WHERE assertion_id='pair' AND ordinal=1")
        missing = p.evidence_for("H1", "G")
        assert missing.status == Status.INCOMPLETE and not missing.items
        assert writer.retract("pair").status == Status.COMPLETE
        assert writer.approve(pair).status == Status.STALE
        verify(p, approved)
        # Exercise the extension migration, native backup and native restoration.
        d.admin("migrate")
        d.admin("backup")
        d.mutate(
            "PATCH",
            "/memories/" + e1.ref.unit_id,
            {"state": "invalidated", "reason": "synthetic retraction"},
        )
        assert p._get("memories/" + e1.ref.unit_id)["state"] == "invalidated"
        assert p.resolve_evidence((e1.ref,)).status == Status.STALE
        assert p.evidence_for("H1", "G").status == Status.STALE
        assert not p.inventory().pages
        d.delete(e2.ref.unit_id)
        assert p.evidence_for("H2", "throughput").status == Status.INCOMPLETE
        assert writer.retract("rate").status == Status.COMPLETE
        assert p.evidence_for("H2", "throughput").status == Status.COMPLETE
        assert d.mutate("DELETE")["success"]
        for table in ("aclarai_assertions", "aclarai_citations", "aclarai_subjects"):
            assert d.sql(f"SELECT count(*) FROM {table}") == [(0,)]
        assert d.sql("SELECT bank_id FROM banks WHERE bank_id='other'") == [("other",)]
        d.admin("restore")
        verify(p, approved)
        assert p.inventory().pages == (page,)


def test_completed_synthetic_rerun_has_independent_identity():
    from aclarai_contracts import Assertion
    from disposable import disposable
    from scenarios import TRIALS

    with disposable() as d:
        original = d.put(*TRIALS[1])
        p = d.provider
        assert p.derived_from("E2", "G").items == ()
        rerun = d.put(
            "E3",
            "The synthetic run recorded two interruptions.",
            "Injected faults with continuity monitoring.",
        )
        assert rerun.ref.identity != original.ref.identity
        relation = Assertion(
            "lineage",
            "E3",
            "derived_from",
            "E2",
            "G",
            (rerun.ref, original.ref),
            "E3 adapts the E2 protocol by injecting faults and measuring interruptions.",
        )
        assert d.writer.approve(relation).items == (relation,)
        assert p.derived_from("E2", "G").items == (relation,)
        assert p.resolve_evidence(relation.citations).items == (rerun, original)
        assert p.evidence_for("H2", "G").items == ()
        assert p.proposed_tests("G").items == ()
        d.delete(original.ref.unit_id)
        assert p.derived_from("E2", "G").status == Status.INCOMPLETE


def test_screened_postgres_inventory():
    """Only the disposable 1.3.1 server and database created by this harness."""
    import json
    from uuid import UUID

    from disposable import disposable

    from aclarai_hindsight import EvidenceJournal
    from aclarai_hindsight.native import Unverified
    from aclarai_hindsight.sources import sha

    with disposable(screening=True) as d:
        scope = Scope("hindsight", "research")
        config = d.config | {"token_file": str(d.root / "SCREEN")}
        broker = HindsightProvider(scope, pages=False, **config)
        journal = EvidenceJournal(scope, None, None)
        state = {}

        def reader():
            return broker.screened(d.policy, journal, state, state.update)

        def insert(n):
            session = "run-" + str(n)
            doc = "hermes-" + sha("desk/tester/default")[:32] + ":" + sha(session)
            item = d.put(
                doc,
                "The pump ran smoothly in trial " + str(n) + ".",
                tags=("trial", "machine:desk", "session:" + session, "bot:system.desk"),
            )
            d.sql(
                "UPDATE memory_units SET consolidated_at=now() WHERE id=%s",
                item.ref.unit_id,
            )
            return item

        a, b = insert(1), insert(2)
        d.put(
            "test-group",
            "Do not read the observation.",
            sources=(a.ref.unit_id, b.ref.unit_id),
        )

        def append(index, status):
            parent, child = [str(UUID(int=2 * index + i)) for i in (0, 1)]
            meta = {
                "document_id": a.ref.source_id,
                "items_count": 1,
                "unit_ids_count": 2,
                "extraction_errors_count": 0,
            }
            for op, kind, values, flag in (
                (
                    parent,
                    "batch_retain",
                    dict(meta, is_parent=True, num_sub_batches=1),
                    "completed",
                ),
                (
                    child,
                    "retain",
                    dict(
                        meta,
                        parent_operation_id=parent,
                        sub_batch_index=1,
                        total_sub_batches=1,
                    ),
                    status,
                ),
            ):
                d.sql(
                    """INSERT INTO async_operations(operation_id,bank_id,operation_type,result_metadata,status)
                        VALUES (%s,'research',%s,%s::jsonb,%s)""",
                    op,
                    kind,
                    json.dumps(values),
                    flag,
                )
            return parent, child

        append(1, "completed")
        # Tenant restrictions still apply even when an extension grant exists.
        for role in ("NARROW", "READ", "WRITE"):
            blocked = HindsightProvider(
                scope, pages=False, **(config | {"token_file": str(d.root / role)})
            )
            assert (
                not blocked.screened(d.policy, journal, {}, state.update)
                .inventory()
                .complete
            )
        assert not broker.inventory().complete
        assert (
            not broker.screened(sha("changed"), journal, {}, state.update)
            .inventory()
            .complete
        )
        before = reader().inventory()
        assert before.complete and len(before.evidence) == 3 and not before.pages
        old = reader()._read("screening_inventory")
        assert "pump ran" not in json.dumps(old) and "run-1" not in json.dumps(old)
        d.sql(
            "UPDATE documents SET tags=array_append(tags,'#private') WHERE id=%s",
            a.ref.source_id,
        )
        parent, child = append(2, "failed")
        # The failed pair is visible only during the server-side recheck.
        # Neither its text nor a new authorized selection may be returned.
        before_receipts = dict(state["receipts"])
        with pytest.raises(Unverified) as changed:
            reader()._read(
                "screened_facts", token=old["token"], documents=sorted(old["documents"])
            )
        assert changed.value.status == Status.STALE
        assert state["receipts"] != before_receipts
        d.sql(
            "DELETE FROM async_operations WHERE operation_id IN (%s,%s)", parent, child
        )
        d.sql(
            "UPDATE documents SET tags=array_remove(tags,'#private') WHERE id=%s",
            a.ref.source_id,
        )
        assert [item.ref.unit_id for item in reader().inventory().evidence] == [
            b.ref.unit_id
        ]
        append(2, "completed")
        assert len(reader().inventory().evidence) == 3
        d.sql(
            "UPDATE memory_units SET metadata=%s::jsonb WHERE id=%s",
            json.dumps({"source": {"private": "nested"}}),
            a.ref.unit_id,
        )
        assert [item.ref.unit_id for item in reader().inventory().evidence] == [
            b.ref.unit_id
        ]
        d.sql(
            "UPDATE memory_units SET metadata='{}',text=repeat('a',12001) WHERE id=%s",
            a.ref.unit_id,
        )
        assert [item.ref.unit_id for item in reader().inventory().evidence] == [
            b.ref.unit_id
        ]
