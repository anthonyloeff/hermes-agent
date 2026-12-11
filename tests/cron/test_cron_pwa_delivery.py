"""Profile-scoped PWA cron delivery (Anthony-local, ported from the v0.21 fleet runtime)."""

import json
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

from cron import scheduler, scheduler_delivery, scheduler_preflight
from cron import scheduler_pwa_delivery as pwa


def test_pwa_tokens_are_self_scoped_and_composable(monkeypatch):
    monkeypatch.setattr(
        scheduler_delivery,
        "_resolve_origin",
        lambda _job: {"platform": "telegram", "chat_id": "123", "thread_id": None},
    )
    targets = scheduler._resolve_delivery_targets({"id": "job-1", "deliver": "origin,pwa:self"})
    assert [(t["platform"], t["chat_id"]) for t in targets] == [("telegram", "123"), ("pwa", "self")]
    assert scheduler._resolve_delivery_targets({"id": "job-1", "deliver": "pwa"}) == [
        {"platform": "pwa", "chat_id": "self", "thread_id": None, "_resolved_from": "explicit"}
    ]
    assert pwa.is_pwa_delivery_token("pwa") is True
    assert pwa.is_pwa_delivery_token("PWA:self") is True
    assert pwa.is_pwa_delivery_token("pwa:kelly") is False


def test_pwa_tokens_bypass_gateway_preflight(monkeypatch):
    def fail_if_gateway_config_loads():
        raise AssertionError("PWA delivery must not require gateway credentials")

    monkeypatch.setattr("gateway.config.load_gateway_config", fail_if_gateway_config_loads)
    assert scheduler_preflight._preflight_check_delivery({"deliver": "pwa:self"}) is None
    assert scheduler_preflight._preflight_check_delivery({"deliver": "pwa"}) is None
    reason = scheduler_preflight._preflight_check_delivery({"deliver": "pwa:kelly"})
    assert reason is not None and "not a known cron delivery target" in reason


class _Inbox:
    def __init__(self, reply=None):
        received = self.received = {}
        reply = reply if reply is not None else {"accepted": True, "duplicate": False}

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):
                length = int(self.headers.get("Content-Length", "0"))
                received["path"] = self.path
                received["authorization"] = self.headers.get("Authorization")
                received["payload"] = json.loads(self.rfile.read(length))
                body = json.dumps(reply).encode()
                self.send_response(201)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *_args):
                pass

        self.server = HTTPServer(("127.0.0.1", 0), Handler)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)

    def __enter__(self):
        self.thread.start()
        return self

    def __exit__(self, *_exc):
        self.server.shutdown()
        self.thread.join(timeout=2)
        self.server.server_close()

    @property
    def url(self):
        return f"http://127.0.0.1:{self.server.server_port}"


def _configure(monkeypatch, url, key="pwa-cron-test-key-with-more-than-32-characters"):
    monkeypatch.setattr(
        scheduler, "load_config", lambda: {"cron": {"pwa_delivery": {"enabled": True, "url": url}}}
    )
    monkeypatch.setattr(pwa, "get_env_value", lambda name: key if name == "AGENT_PWA_CRON_INGEST_KEY" else "")
    return key


def test_pwa_delivery_posts_acknowledged_cron_result(monkeypatch):
    with _Inbox() as inbox:
        key = _configure(monkeypatch, inbox.url)
        error = pwa.deliver_to_pwa(
            {"id": "job-123", "name": "Back-upcontrole", "execution_id": "execution-456"},
            "Back-up gereed.",
        )
    assert error is None
    assert inbox.received["path"] == "/api/automation/deliver"
    assert inbox.received["authorization"] == f"Bearer {key}"
    assert inbox.received["payload"] == {
        "jobId": "job-123",
        "executionId": "execution-456",
        "jobName": "Back-upcontrole",
        "content": "Back-up gereed.",
    }


def test_pwa_delivery_through_deliver_result(monkeypatch):
    with _Inbox() as inbox:
        _configure(monkeypatch, inbox.url)
        error = scheduler._deliver_result(
            {"id": "job-9", "name": "Schijfbewaking", "deliver": "pwa", "execution_id": "ex-9"},
            "Schijf ok.",
        )
    assert error is None
    assert inbox.received["payload"]["executionId"] == "ex-9"
    assert inbox.received["payload"]["content"] == "Schijf ok."


def test_pwa_delivery_requires_acknowledgement(monkeypatch):
    with _Inbox(reply={"accepted": False}) as inbox:
        _configure(monkeypatch, inbox.url)
        error = pwa.deliver_to_pwa({"id": "j", "execution_id": "e"}, "x")
    assert error and "acknowledge" in error


def test_pwa_delivery_refuses_non_loopback_url(monkeypatch):
    _configure(monkeypatch, "https://example.com:443")
    error = pwa.deliver_to_pwa({"id": "job", "name": "Job", "execution_id": "run"}, "melding")
    assert "loopback" in error.lower()


def test_pwa_delivery_refuses_short_key(monkeypatch):
    _configure(monkeypatch, "http://127.0.0.1:9", key="short")
    error = pwa.deliver_to_pwa({"id": "job", "execution_id": "run"}, "melding")
    assert "credential" in error.lower()


def test_pwa_delivery_disabled_by_default(monkeypatch):
    monkeypatch.setattr(scheduler, "load_config", lambda: {})
    assert "disabled" in pwa.deliver_to_pwa({"id": "job"}, "melding")


def test_pwa_delivery_redacts_secrets_like_every_other_lane(monkeypatch):
    # Codex review of anthony/v0.23.6: the PWA lane sent the raw content past _redact_cron_payload.
    secret = "sk-ant-api03-" + "A" * 80
    with _Inbox() as inbox:
        _configure(monkeypatch, inbox.url)
        error = scheduler._deliver_result(
            {"id": "job-r", "name": "Lekcontrole", "deliver": "pwa", "execution_id": "ex-r"},
            f"De sleutel is {secret} en verder niets.",
        )
    assert error is None
    assert secret not in inbox.received["payload"]["content"]
    assert "verder niets" in inbox.received["payload"]["content"]


def test_pwa_delivery_falls_closed_when_the_redactor_fails(monkeypatch):
    import cron.scheduler_delivery as delivery

    def broken(*_args, **_kwargs):
        raise RuntimeError("redactor down")

    monkeypatch.setattr("agent.redact.redact_sensitive_text", broken)
    with _Inbox() as inbox:
        _configure(monkeypatch, inbox.url)
        scheduler._deliver_result(
            {"id": "job-f", "name": "Lekcontrole", "deliver": "pwa", "execution_id": "ex-f"},
            "Geheim-achtige tekst die niet gescand kon worden.",
        )
    assert "Geheim-achtige tekst" not in inbox.received["payload"]["content"]
    assert delivery._redact_cron_payload("x", "probe") != "x"


def test_a_delivered_pwa_target_counts_as_reached_next_to_a_failed_one(monkeypatch):
    # Codex review of anthony/v0.23.6: a successful PWA delivery did not count, so a second target
    # that failed made the run look as if it reached nobody.
    import cron.scheduler_delivery as delivery
    seen = []
    original = delivery._record_delivery_verification
    def record(job, unverified):
        seen.append(job.get("_delivery_reached_none"))
        return original(job, unverified)
    monkeypatch.setattr(delivery, "_record_delivery_verification", record)
    with _Inbox() as inbox:
        _configure(monkeypatch, inbox.url)
        job = {"id": "job-2", "name": "Twee bestemmingen", "deliver": "pwa,telegram:123", "execution_id": "ex-2"}
        error = scheduler._deliver_result(job, "Bereikt.")
    assert inbox.received["payload"]["content"] == "Bereikt."
    assert error, "the telegram target without a running gateway fails"
    assert seen == [False], "the PWA was reached, so not 'reached none'"
