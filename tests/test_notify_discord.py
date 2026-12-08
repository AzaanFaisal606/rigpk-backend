"""Discord limits: one oversized field loses the whole embed."""
import json

from scripts import notify_discord as nd


def _health(n, err):
    return {f"retailer-{i}.com.pk": {"stale": True, "before_active": 1000, "after_active": 1000,
                                     "last_products": 0, "last_error": err} for i in range(n)}


def test_one_error_keeps_160_characters():
    text = nd._fmt_source_lines(_health(1, "x" * 500))
    assert "x" * 157 + "..." in text


def test_many_errors_shrink_but_keep_every_source():
    text = nd._fmt_source_lines(_health(9, "x" * 500))
    assert len(text) <= nd.FIELD_LIMIT
    assert len(text.split("\n")) == 9


def test_too_many_sources_still_fit():
    assert len(nd._fmt_source_lines(_health(60, "x" * 500))) <= nd.FIELD_LIMIT


def test_post_never_mentions_anyone(monkeypatch):
    sent = []

    class Resp:
        status = 204
        __enter__ = lambda self: self
        __exit__ = lambda self, *a: None

    monkeypatch.setattr(nd.urllib.request, "urlopen", lambda req, timeout: sent.append(req) or Resp())
    nd.post("https://discord.invalid/x", {"title": "@everyone"})
    assert json.loads(sent[0].data)["allowed_mentions"] == {"parse": []}


def test_embed_counts_registered_accounts(tmp_path, monkeypatch):
    from db.database import Database

    path = tmp_path / "ppc.db"
    with Database(path) as db:
        for i in range(2):
            db._conn.execute(
                'INSERT INTO "user" (id, name, email, "emailVerified", "createdAt", "updatedAt") '
                "VALUES (?, 'A', ?, 1, '2026-12-01', '2026-12-01')", (f"u{i}", f"u{i}@x.test"))
        db._conn.commit()
    monkeypatch.setattr(nd, "DB_PATH", str(path))
    assert "**Registered accounts:** 2\n" in nd.build_embed("success", "success")["description"]
