"""Isolated adapter tests for provider SDK calls.

All SDK surfaces are replaced with small fakes: these tests never require
cloud credentials, network access, or a live provider account.
"""

import sys
from types import ModuleType, SimpleNamespace

import pytest

from ai_multicloud_agent.providers import diagnostics


@pytest.fixture
def provider_settings(monkeypatch, tmp_path):
    config_file = tmp_path / "oci-config"
    config_file.write_text("[DEFAULT]\n")
    settings = SimpleNamespace(
        aws=SimpleNamespace(
            region="eu-west-1",
            access_key_id_resolved="aws-test-key",
            secret_access_key_resolved="aws-test-secret",
        ),
        azure=SimpleNamespace(subscription_id="azure-test-subscription"),
        gcp=SimpleNamespace(
            project_id="gcp-test-project",
            credentials_path=None,
        ),
        oracle=SimpleNamespace(
            config_file=str(config_file),
            profile="DEFAULT",
            compartment_id="ocid1.compartment.test",
        ),
    )
    monkeypatch.setattr(diagnostics, "settings", settings)
    return settings


def module(name, **attributes):
    result = ModuleType(name)
    for key, value in attributes.items():
        setattr(result, key, value)
    return result


def test_aws_probe_uses_isolated_read_only_ec2_call(monkeypatch, provider_settings):
    calls = {}
    class Config:
        def __init__(self, **kwargs):
            calls["transport_config"] = kwargs

    class EC2Client:
        def describe_instances(self, **kwargs):
            calls["describe_instances"] = kwargs
            return {"Reservations": []}

    def client(service, **kwargs):
        calls["client"] = (service, kwargs)
        return EC2Client()

    monkeypatch.setitem(sys.modules, "boto3", module("boto3", client=client))
    monkeypatch.setitem(
        sys.modules,
        "botocore",
        module("botocore"),
    )
    monkeypatch.setitem(
        sys.modules,
        "botocore.config",
        module("botocore.config", Config=Config),
    )

    result = diagnostics._probe_aws(timeout=4)

    assert result == {
        "status": "connected",
        "probe": "EC2 DescribeInstances",
        "check_type": "read_only_api",
    }
    service, kwargs = calls["client"]
    assert service == "ec2"
    assert kwargs["region_name"] == "eu-west-1"
    assert kwargs["aws_access_key_id"] == "aws-test-key"
    assert kwargs["aws_secret_access_key"] == "aws-test-secret"
    assert calls["transport_config"] == {
        "connect_timeout": 4,
        "read_timeout": 4,
        "retries": {"max_attempts": 1},
    }
    assert calls["describe_instances"] == {"MaxResults": 5}


def test_azure_probe_uses_isolated_compute_list_and_closes_credential(
    monkeypatch, provider_settings
):
    calls = {}

    class Credential:
        def close(self):
            calls["credential_closed"] = True

    class VirtualMachines:
        def list_all(self):
            calls["list_all"] = True
            return iter(())

    class ComputeManagementClient:
        def __init__(self, credential, subscription_id, **kwargs):
            calls["client"] = (credential, subscription_id, kwargs)
            self.virtual_machines = VirtualMachines()

    identity = module(
        "azure.identity",
        DefaultAzureCredential=lambda **kwargs: calls.setdefault(
            "credential_options", kwargs
        ) or Credential(),
    )
    # Use an explicit factory so the fake credential is stable and closable.
    credential = Credential()
    identity.DefaultAzureCredential = lambda **kwargs: (
        calls.setdefault("credential_options", kwargs) and credential
    )
    compute = module(
        "azure.mgmt.compute",
        ComputeManagementClient=ComputeManagementClient,
    )
    monkeypatch.setitem(sys.modules, "azure", module("azure"))
    monkeypatch.setitem(sys.modules, "azure.identity", identity)
    monkeypatch.setitem(sys.modules, "azure.mgmt", module("azure.mgmt"))
    monkeypatch.setitem(sys.modules, "azure.mgmt.compute", compute)

    result = diagnostics._probe_azure(timeout=6)

    assert result["status"] == "connected"
    assert result["probe"] == "Compute VirtualMachines list_all"
    assert calls["client"][1] == "azure-test-subscription"
    assert calls["client"][2] == {"connection_timeout": 6, "read_timeout": 6}
    assert calls["list_all"] is True
    assert calls["credential_closed"] is True


def test_gcp_probe_uses_isolated_compute_instances_list(monkeypatch, provider_settings):
    calls = {}

    class InstancesClient:
        def list(self, **kwargs):
            calls["list"] = kwargs
            return iter(())

    class ListInstancesRequest:
        def __init__(self, **kwargs):
            calls["request"] = kwargs

    compute_v1 = module(
        "google.cloud.compute_v1",
        InstancesClient=InstancesClient,
        ListInstancesRequest=ListInstancesRequest,
    )
    google = module("google")
    cloud = module("google.cloud", compute_v1=compute_v1)
    monkeypatch.setitem(sys.modules, "google", google)
    monkeypatch.setitem(sys.modules, "google.cloud", cloud)
    monkeypatch.setitem(sys.modules, "google.cloud.compute_v1", compute_v1)

    result = diagnostics._probe_gcp(timeout=5)

    assert result["status"] == "connected"
    assert result["probe"] == "Compute Engine instances.list"
    assert calls["request"] == {
        "project": "gcp-test-project",
        "zone": "us-central1-a",
    }
    assert calls["list"] == {"request": calls["list"]["request"], "timeout": 5}
    assert calls["list"]["request"].__class__ is ListInstancesRequest


def test_oci_probe_uses_isolated_compute_list_instances(monkeypatch, provider_settings):
    calls = {}

    class ComputeClient:
        def __init__(self, config, timeout):
            calls["client"] = (config, timeout)

        def list_instances(self, **kwargs):
            calls["list_instances"] = kwargs
            return SimpleNamespace(data=[])

    config_object = {"profile": "DEFAULT"}

    def from_file(path, profile):
        calls["config"] = (path, profile)
        return config_object

    core = module("oci.core", ComputeClient=ComputeClient)
    oci = module(
        "oci",
        config=SimpleNamespace(from_file=from_file),
        core=core,
    )
    monkeypatch.setitem(sys.modules, "oci", oci)
    monkeypatch.setitem(sys.modules, "oci.core", core)

    result = diagnostics._probe_oracle(timeout=7)

    assert result["status"] == "connected"
    assert result["probe"] == "Compute list_instances"
    assert calls["config"] == (provider_settings.oracle.config_file, "DEFAULT")
    assert calls["client"] == (config_object, (7, 7))
    assert calls["list_instances"] == {
        "compartment_id": "ocid1.compartment.test",
        "limit": 1,
    }


@pytest.mark.parametrize(
    ("provider", "probe_name"),
    [
        ("aws", "_probe_aws"),
        ("azure", "_probe_azure"),
        ("gcp", "_probe_gcp"),
        ("oracle", "_probe_oracle"),
    ],
)
def test_provider_probe_functions_are_independently_addressable(provider, probe_name):
    assert getattr(diagnostics, probe_name) is diagnostics._PROBES[provider]
