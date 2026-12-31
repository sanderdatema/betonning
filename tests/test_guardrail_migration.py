import sqlite3
from contextlib import closing

import pytest

from betonning import db, triage, triage_worker
from betonning.api.items import _apply_guardrail_review_answer_if_any
from betonning.repo import comments, guardrails, items, labels, projects, users


def _legacy_task(conn, *, project_id, title):
    # This fixture predates the plan and coordination columns.
    return conn.execute(
        "INSERT INTO items(project_id, seq, title) VALUES (?, ?, ?) RETURNING *",
        (project_id, projects.next_seq(conn, project_id), title),
    ).fetchone()


def _convert(conn):
    # Isolate rule conversion from the later knowledge-transfer prerequisite.
    conn.executescript(dict(db._migration_files())[70])


@pytest.fixture
def legacy(db_path, monkeypatch):
    migrations = db._migration_files()
    with closing(db.connect(db_path)) as conn:
        with monkeypatch.context() as patch:
            patch.setattr(
                db,
                "_migration_files",
                lambda: [(v, s) for v, s in migrations if v < 70],
            )
            db.migrate(conn)
        project = conn.execute("INSERT INTO projects(key, name) VALUES ('RULE', 'Rules')").lastrowid
        person, _ = users.create(
            conn, handle="person", display_name="Person", kind="human"
        )
        source = _legacy_task(conn, project_id=project, title="Origin")["id"]
        guardrails.set_guardrail(
            conn,
            source,
            text="Keep receipts",
            review_by="2030-01-01",
            set_by=person["id"],
        )
        conn.execute(
            "UPDATE items SET guardrail_review_asked_at = '2030-01-02' WHERE id = ?",
            (source,),
        )
        yield conn, project, source, person["id"]


def test_transfer_and_replay(legacy):
    conn, project, source, actor = legacy
    label = labels.create(conn, project_id=project, name="release")["id"]
    other = labels.create(conn, project_id=project, name="review")["id"]
    guardrails.set_scope(conn, source, [label])
    guardrails.propose(
        conn,
        source,
        kind="set",
        text="New text",
        review_by="2031-01-01",
        proposed_by=actor,
        label_ids=[other],
    )
    tasks = [
        _legacy_task(conn, project_id=project, title=f"Task {i}")["id"]
        for i in range(6)
    ]
    for task in tasks[:5]:
        labels.add_to_item(conn, task, label)

    def deliveries():
        return [
            [
                rule["guardrail_md"]
                for rule in guardrails.applicable_for_item(conn, task)
            ]
            for task in tasks
        ]

    expected = [["Keep receipts"]] * 5 + [[]]
    assert deliveries() == expected
    original = items.get_required(conn, source)
    proposal = dict(guardrails.proposal(conn, source))
    events = conn.execute("SELECT count(*) FROM events").fetchone()[0]
    _convert(conn)
    conn.executescript(dict(db._migration_files())[70])
    assert conn.execute("SELECT count(*) FROM events").fetchone()[0] == events
    (rule,) = guardrails.list_rules(conn, project)
    assert rule["guardrail_origin_id"] == source
    assert rule["guardrail_origin_ref"] == "RULE-1"
    assert rule["seq"] == 8
    for field in (
        "guardrail_md",
        "guardrail_set_by",
        "guardrail_set_at",
        "guardrail_review_by",
        "guardrail_review_asked_at",
    ):
        assert rule[field] == original[field]
        assert items.get_required(conn, source)[field] is None
    assert guardrails.proposal(conn, source) is None
    assert dict(guardrails.proposal(conn, rule["id"])) == {
        **proposal,
        "item_id": rule["id"],
    }
    assert guardrails.proposal_scope_label_ids(conn, rule["id"]) == [other]
    assert deliveries() == expected
    items.archive(conn, source)
    assert deliveries() == expected
    assert _legacy_task(conn, project_id=project, title="Next")["seq"] == 9


def test_archive_and_interrupted_conversion(legacy):
    conn, project, source, actor = legacy
    items.archive(conn, source)
    draft = _legacy_task(conn, project_id=project, title="Draft")["id"]
    guardrails.propose(
        conn,
        draft,
        kind="set",
        text="Pending",
        review_by="2031-01-01",
        proposed_by=actor,
    )
    lifted = _legacy_task(conn, project_id=project, title="Lifted")["id"]
    guardrails.set_guardrail(
        conn, lifted, text="Old", review_by="2029-01-01", set_by=actor
    )
    guardrails.lift(conn, lifted)
    projects.archive(conn, project)
    archive = conn.execute(
        "SELECT archived_at FROM projects WHERE id = ?", (project,)
    ).fetchone()[0]
    conn.executescript("""
        CREATE TEMP TRIGGER interrupt_conversion BEFORE DELETE ON item_guardrail_proposals
        BEGIN SELECT RAISE(ROLLBACK, 'interrupted'); END;
    """)
    with pytest.raises(sqlite3.IntegrityError, match="interrupted"):
        _convert(conn)
    assert guardrails.list_rules(conn, project) == []
    assert items.get_required(conn, source)["guardrail_md"] == "Keep receipts"
    assert guardrails.proposal(conn, draft)["guardrail_md"] == "Pending"
    assert (
        conn.execute(
            "SELECT archived_at FROM projects WHERE id = ?", (project,)
        ).fetchone()[0]
        == archive
    )
    conn.execute("DROP TRIGGER interrupt_conversion")
    _convert(conn)
    assert (
        conn.execute(
            "SELECT archived_at FROM projects WHERE id = ?", (project,)
        ).fetchone()[0]
        == archive
    )
    archived, concept, retired = guardrails.list_rules(conn, project)
    assert archived["archived_at"] == items.get_required(conn, source)["archived_at"]
    assert concept["guardrail_md"] is None
    assert guardrails.proposal(conn, concept["id"])["guardrail_md"] == "Pending"
    assert retired["guardrail_lifted_at"] is not None
    assert not any(guardrails.is_active(row) for row in (archived, concept, retired))
    with pytest.raises(sqlite3.IntegrityError, match="archived_project_readonly"):
        guardrails.lift(conn, concept["id"])


def test_conflicting_scope_stops_before_conversion(legacy):
    conn, project, source, _ = legacy
    other = conn.execute("INSERT INTO projects(key, name) VALUES ('NEXT', 'Next')").lastrowid
    label = labels.create(conn, project_id=other, name="release")["id"]
    conn.execute("INSERT INTO item_guardrail_labels VALUES (?, ?)", (source, label))
    with pytest.raises(
        sqlite3.IntegrityError, match="conflicting_guardrail_origin_or_scope"
    ):
        _convert(conn)
    assert not conn.in_transaction
    assert guardrails.list_rules(conn, project) == []
    assert items.get_required(conn, source)["guardrail_md"] == "Keep receipts"


@pytest.mark.parametrize("other_open", [False, True])
def test_pending_review_follows_rule(legacy, other_open):
    conn, project, source, actor = legacy
    bot, _ = users.create(conn, handle="triage", display_name="Triage")
    worker, _ = users.create(conn, handle="worker", display_name="Worker")
    conn.execute(
        "UPDATE items SET assignee_id = ?, guardrail_review_by = '2000-01-01' WHERE id = ?",
        (actor, source),
    )
    body = triage.format_guardrail_review_question(
        "Keep receipts", "2000-01-01", mention="person"
    )

    def ask(author):
        return comments.create(
            conn,
            item_id=source,
            author_id=author,
            body_md=body,
            kind="question",
            question_options=triage.guardrail_options(),
        )["id"]

    historical = ask(bot["id"])
    comments.mark_answered(conn, historical, answered_by=actor, answer_text="Keep")
    if other_open:
        unrelated = ask(worker["id"])
    pending = ask(bot["id"])
    conn.execute(
        "UPDATE comments SET prior_assignee_id = ? WHERE id = ?",
        (worker["id"], pending),
    )
    _convert(conn)
    (rule,) = guardrails.list_rules(conn, project)
    assert comments.get(conn, historical)["item_id"] == source
    if other_open:
        assert comments.get(conn, unrelated)["item_id"] == source
    assert items.get_required(conn, source)["assignee_id"] == (
        actor if other_open else worker["id"]
    )
    assert rule["assignee_id"] is None
    review = comments.get(conn, pending)
    assert review["item_id"] == rule["id"]
    assert rule["guardrail_review_asked_at"] == "2030-01-02"
    assert (
        triage_worker.find_guardrails_due_review(
            conn, triage_user_id=bot["id"], limit=1
        )
        == []
    )
    comments.mark_answered(
        conn, pending, answered_by=actor, answer_text="Lift", answer_option_index=1
    )
    _apply_guardrail_review_answer_if_any(conn, review, 1, users.get(conn, actor))
    assert items.get_required(conn, rule["id"])["guardrail_lifted_at"] is not None
    assert items.get_required(conn, source)["guardrail_lifted_at"] is None
