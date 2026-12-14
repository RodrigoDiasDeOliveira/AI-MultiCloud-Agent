from types import SimpleNamespace

from ai_multicloud_agent.providers import diagnostics


def test_preflight_is_local_and_never_runs_provider_probes(monkeypatch, tmp_path):
    config_file = tmp_path / "config"
    config_file.write_text("[DEFAULT]\n")
    monkeypatch.setattr(
        diagnostics,
        "settings",
        SimpleNamespace(
            aws=SimpleNamespace(
                region="eu-west-1",
                access_key_id_resolved=None,
                secret_access_key_resolved=None,
            ),
            azure=SimpleNamespace(subscription_id="subscription-id"),
            gcp=SimpleNamespace(project_id="project-id", credentials_path=None),
            oracle=SimpleNamespace(
                config_file=str(config_file),
                profile="DEFAULT",
                compartment_id="compartment-id",
            ),
        ),
    )
    monkeypatch.setattr(diagnostics, "_module_available", lambda name: True)

    def unexpected_probe(*args, **kwargs):
        raise AssertionError("Preflight must never call a cloud provider")

    monkeypatch.setattr(diagnostics, "_PROBES", {name: unexpected_probe for name in diagnostics._PROBES})

    result = diagnostics.run_preflight()

    assert result["check_type"] == "local_preflight"
    assert set(result["providers"]) == {"aws", "azure", "gcp", "oracle"}
    assert all(
        item["status"] == "ready_for_connectivity_check"
        for item in result["providers"].values()
    )
    assert all(item["check_type"] == "local_preflight" for item in result["providers"].values())


def test_preflight_reports_missing_sdk_without_claiming_connectivity(monkeypatch):
    monkeypatch.setattr(diagnostics, "_module_available", lambda name: False)
    result = diagnostics.run_preflight()

    assert result["providers"]["aws"]["status"] == "sdk_missing"
    assert result["providers"]["azure"]["status"] == "sdk_missing"
    assert result["providers"]["gcp"]["status"] == "sdk_missing"
    assert result["providers"]["oracle"]["status"] == "sdk_missing"
    assert all(
        item["check_type"] == "local_preflight"
        for item in result["providers"].values()
    )


def test_connectivity_check_uses_only_the_selected_read_only_probe(monkeypatch):
    monkeypatch.setattr(
        diagnostics,
        "run_preflight",
        lambda: {
            "providers": {
                name: {"status": "ready_for_connectivity_check"}
                for name in diagnostics._PROBES
            }
        },
    )
    calls = []
    monkeypatch.setitem(
        diagnostics._PROBES,
        "aws",
        lambda timeout: calls.append(timeout) or {
            "status": "connected",
            "probe": "STS GetCallerIdentity",
            "check_type": "read_only_api",
        },
    )

    result = diagnostics.check_provider_connectivity("aws", timeout=4)

    assert result["status"] == "connected"
    assert result["check_type"] == "read_only_api"
    assert calls == [4]


def test_connectivity_failure_is_classified_without_returning_raw_error():
    error = TimeoutError("request timed out with sensitive response")
    assert diagnostics._classify_error(error) == "timeout"


def test_api_keeps_preflight_and_live_connectivity_as_separate_routes(monkeypatch):
    from fastapi.testclient import TestClient
    from ai_multicloud_agent import main

    monkeypatch.setattr(
        main,
        "run_preflight",
        lambda: {"check_type": "local_preflight", "providers": {"aws": {"status": "ready_for_connectivity_check"}}},
    )
    monkeypatch.setattr(
        main,
        "run_connectivity_checks",
        lambda timeout: {"check_type": "read_only_api", "timeout": timeout, "providers": {"aws": {"status": "connected"}}},
    )
    client = TestClient(main.app)

    preflight = client.get("/health/providers/preflight")
    legacy_alias = client.get("/health/providers")
    connectivity = client.get("/health/providers/connectivity?timeout=3")
    invalid_timeout = client.get("/health/providers/connectivity?timeout=30")

    assert preflight.status_code == 200
    assert preflight.json()["check_type"] == "local_preflight"
    assert legacy_alias.json() == preflight.json()
    assert connectivity.status_code == 200
    assert connectivity.json()["check_type"] == "read_only_api"
    assert connectivity.json()["timeout"] == 3
    assert invalid_timeout.status_code == 422
