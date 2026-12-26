"""Blind human assessments keep the key private until an authorized submission."""

import base64
import io
import wave

import pytest

from betonning.repo import users

from conftest import _create


def _attach(client, ref, auth, filename, data):
    response = client.post(
        f"/api/v1/items/{ref}/attachments",
        files={"file": (filename, data)}, headers=auth,
    )
    assert response.status_code == 201, response.text
    return response.json()


@pytest.fixture
def assessment(client, conn, auth, project):
    _, agent_key = users.create(conn, handle="worker", display_name="Worker", kind="agent")
    _, other_key = users.create(conn, handle="visitor", display_name="Visitor", kind="human")
    agent = {"Authorization": f"Bearer {agent_key}"}
    other = {"Authorization": f"Bearer {other_key}"}
    item = _create(
        client, auth, project, title="Review sample options",
        state="in-progress", assignee="worker", human_test_by="person",
    ).json()
    path = f"/api/v1/items/{item['ref']}"
    setup = {
        "criteria": "Select the option that meets the agreed requirements.",
        "options": [{"text": "Short description."}, {"text": "Full description."}],
        "correct_option": 1,
    }
    return path, item["ref"], agent, other, setup


def _handover(client, path, agent):
    response = client.patch(
        path, headers=agent, json={"state": "done", "handover_md": "Complete the blind assessment."},
    )
    assert response.status_code == 200, response.text
    assert response.json()["human_test_pending"]


def test_assigned_human_submits_once_then_approves(client, auth, assessment):
    path, _, agent, other, setup = assessment
    endpoint = path + "/assessment"

    assert client.post(endpoint, headers=other, json=setup).status_code == 403
    configured = client.post(endpoint, headers=agent, json=setup)
    assert configured.status_code == 201, configured.text
    assert configured.json() == {"configured": True}
    assert client.get(endpoint, headers=auth).status_code == 404

    _handover(client, path, agent)
    assert client.post(endpoint, headers=agent, json=setup).status_code == 403
    assert client.get(endpoint).status_code == 401
    assert client.get(endpoint, headers=other).status_code == 403
    assert client.get(endpoint, headers=agent).status_code == 403
    blind = client.get(endpoint, headers=auth)
    assert blind.status_code == 200, blind.text
    assert blind.headers["cache-control"] == "no-store"
    presented = blind.json()
    assert set(presented) == {"criteria", "options"}
    assert presented["criteria"] == setup["criteria"]
    assert client.get(endpoint, headers=auth).json() == presented
    assert all(set(option) == {"id", "kind", "text"} for option in presented["options"])

    wrong = next(o["id"] for o in presented["options"] if o["text"] == "Short description.")
    correct = next(o["id"] for o in presented["options"] if o["text"] == "Full description.")
    assert client.patch(path, headers=auth, json={"state": "done"}).status_code == 409
    payload = {"option_id": wrong}
    for unauthorized in (agent, other):
        assert client.post(endpoint + "/submit", headers=unauthorized, json=payload).status_code == 403
    invalid = client.post(endpoint + "/submit", headers=auth, json={"option_id": "0" * 32})
    assert invalid.status_code == 422
    submitted = client.post(endpoint + "/submit", headers=auth, json=payload)
    assert submitted.status_code == 200, submitted.text
    assert submitted.json()["result"] == {
        "selected_option_id": wrong, "correct_option_id": correct, "correct": False,
    }
    assert client.get(path, headers=auth).json()["human_test_pending"]
    assert client.post(endpoint + "/submit", headers=auth, json={"option_id": correct}).status_code == 409
    assert client.get(endpoint, headers=auth).json() == submitted.json()
    assert client.patch(path, headers=other, json={"state": "done"}).status_code == 403
    approved = client.patch(path, headers=auth, json={"state": "done"})
    assert approved.status_code == 200, approved.text
    assert approved.json()["state"] == "done"
    assert not approved.json()["human_test_pending"]


def test_attachment_options_use_authorized_anonymous_media_urls(client, auth, project, assessment):
    path, ref, agent, other, setup = assessment
    endpoint = path + "/assessment"
    image = base64.b64decode(
        "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+a0uUAAAAASUVORK5CYII="
    )
    target = io.BytesIO()
    with wave.open(target, "wb") as audio_file:
        audio_file.setparams((1, 1, 8000, 0, "NONE", "not compressed"))
        audio_file.writeframes(b"\x80" * 800)
    audio = target.getvalue()

    other_ref = _create(client, auth, project, title="Other ticket").json()["ref"]
    outside = _attach(client, other_ref, agent, "outside.png", image)
    picture = _attach(client, ref, agent, "comparison.png", image)
    recording = _attach(client, ref, agent, "sample.wav", audio)
    setup["options"] = [{"attachment_id": outside["id"]}, {"attachment_id": recording["id"]}]
    assert client.post(endpoint, headers=agent, json=setup).status_code == 422
    setup["options"][0]["attachment_id"] = picture["id"]
    configured = client.post(endpoint, headers=agent, json=setup)
    assert configured.status_code == 201, configured.text
    _handover(client, path, agent)

    response = client.get(endpoint, headers=auth)
    assert response.status_code == 200, response.text
    assert "comparison.png" not in response.text and "sample.wav" not in response.text
    assert picture["sha256"] not in response.text and recording["sha256"] not in response.text
    for option in response.json()["options"]:
        assert set(option) == {"id", "kind", "media_url"}
        url = option["media_url"]
        assert client.get(url, headers=other).status_code == 403
        assert client.get(url, headers=agent).status_code == 403
        fetched = client.get(url, headers=auth)
        assert fetched.status_code == 200, fetched.text
        assert fetched.headers.get("cache-control") == "no-store"
        assert fetched.headers.get("content-disposition") == 'inline; filename="option"'
        if option["kind"] == "image":
            assert fetched.headers["content-type"] == "image/png"
            assert fetched.content == image
        else:
            assert fetched.headers["content-type"] == "audio/wav"
            assert fetched.content == audio
            partial = client.get(url, headers={**auth, "Range": "bytes=0-43"})
            assert partial.status_code == 206
            assert partial.content == audio[:44]
