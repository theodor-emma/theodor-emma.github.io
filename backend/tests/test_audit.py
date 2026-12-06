"""The audit log: one line for every change, in order, readable back."""

import os
import stat

from audit import AuditLog
from conftest import ADMIN, adults, answer_for


def actions(audit):
    return [(e["action"], e["by"]) for e in audit.entries()]


def test_every_kind_of_change_is_logged_in_order(api, audit):
    invite = api.new(guests=adults("Marie Pichard"), language="fr")
    key = invite["key"]
    api.invite(key)                                              # opened
    api.answer(key, [answer_for(invite, 0, diet="vegan")])       # answered
    api.edit(key, responsible="Emma")                            # edited
    api.client.post(f"/admin/invites/{key}/clear", params=ADMIN)  # cleared
    api.delete(key)                                              # deleted

    assert actions(audit) == [
        ("create", "admin"), ("open", "guest"), ("rsvp", "guest"),
        ("edit", "admin"), ("clear", "admin"), ("delete", "admin"),
    ]
    entries = audit.entries()
    assert all(e["key"] == key for e in entries)
    assert entries[0]["invite"]["guests"][0]["name"] == "Marie Pichard"
    assert any(c["field"] == "diet" and c["to"] == "vegan" for c in entries[2]["changes"])
    assert entries[3]["changes"] == [{"field": "responsible", "from": "", "to": "Emma"}]
    assert any(c["field"] == "open_count" for c in entries[4]["changes"])
    # The deleted invitation is kept whole, since the database no longer has it
    assert entries[5]["invite"]["responsible"] == "Emma"
    assert "_id" not in entries[5]["invite"]


def test_a_bulk_add_logs_each_invitation(api, audit):
    res = api.client.post("/admin/invites/bulk", params=ADMIN, json={"invites": [
        {"guests": adults("Ana")}, {"guests": adults("Ion"), "language": "ro"}]})
    assert res.status_code == 200
    entries = audit.entries()
    assert [e["action"] for e in entries] == ["create", "create"]
    assert {e["key"] for e in entries} == {c["key"] for c in res.json()["created"]}
    assert all(e["bulk"] == 2 for e in entries)


def test_edits_that_change_nothing_and_failures_are_not_logged(api, audit, single):
    before = len(audit.entries())
    api.edit(single["key"], label="")                      # same as before
    api.edit("NOSUCH99", label="x")                        # 404
    api.client.post(f"/admin/invites/{single['key']}/clear", params=ADMIN)  # 400: never opened
    api.client.get("/admin/responses", params=ADMIN)       # reading changes nothing
    assert len(audit.entries()) == before


def test_dates_survive_the_round_trip(api, audit, single):
    entry = audit.entries()[-1]
    assert entry["at"].year >= 2026 and entry["action"] == "create"
    assert entry["invite"]["created_at"] is not None


def test_the_file_is_private_and_appended_to(tmp_path):
    log = AuditLog(tmp_path / "logs" / "audit.jsonl")
    log.record("open", "ABCD2345", "guest")
    log.record("open", "ABCD2345", "guest")
    assert stat.S_IMODE(os.stat(log.path).st_mode) == 0o600
    assert stat.S_IMODE(os.stat(log.path.parent).st_mode) == 0o700
    assert len(log.entries()) == 2


def test_a_log_that_cannot_be_written_never_breaks_a_request(api, monkeypatch, caplog, tmp_path):
    import main
    blocker = tmp_path / "not-a-folder"
    blocker.write_text("a file where the folder should be")
    monkeypatch.setattr(main, "AUDIT", AuditLog(blocker / "audit.jsonl"))
    assert api.create(guests=adults("Marie")).status_code == 200
    assert "Could not write the audit log" in caplog.text


def test_a_full_log_stops_growing_and_warns_once(tmp_path, caplog):
    log = AuditLog(tmp_path / "audit.jsonl", max_bytes=300)
    for _ in range(20):
        log.record("open", "ABCD2345", "guest")
    assert log.path.stat().st_size < 300 + 200          # stopped right after the limit
    assert caplog.text.count("is full") == 1
