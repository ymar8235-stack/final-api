"""The service says which commit it is running, without a console.

Three empty renders of the deploy dashboard in one hour, each costing a browser
lease and a turn, while the only question that mattered was which commit the
service was on. `/version` answers it from the running process.
"""

from __future__ import annotations


def test_version_names_the_commit_and_the_prompt_digest(client):
    res = client.get("/version")
    assert res.status_code == 200, res.text
    body = res.json()
    assert set(body) >= {"commit", "branch", "started_at", "prompt_version", "env"}
    # the digest is the one thing that says the prompt bodies came with the commit
    assert body["prompt_version"]
