"""Provider diagnostics that distinguish local preflight from live read-only API checks."""

from __future__ import annotations

import importlib.util
import os
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from typing import Any

from ai_multicloud_agent.config.settings import settings


def _module_available(name: str) -> bool:
    try:
        return importlib.util.find_spec(name) is not None
    except (ImportError, ModuleNotFoundError, ValueError):
        return False


def run_preflight() -> dict[str, Any]:
    """Inspect local configuration and SDK availability; never contact cloud APIs."""
    providers: dict[str, dict[str, Any]] = {}

    aws_sdk = _module_available("boto3")
    providers["aws"] = {
        "status": "ready_for_connectivity_check" if aws_sdk else "sdk_missing",
        "sdk_available": aws_sdk,
        "region_configured": bool(settings.aws.region),
        "credential_source": "static_or_keyring" if (
            settings.aws.access_key_id_resolved and settings.aws.secret_access_key_resolved
        ) else "default_credential_chain",
        "check_type": "local_preflight",
    }

    azure_sdk = _module_available("azure.identity") and _module_available("azure.mgmt.compute")
    providers["azure"] = {
        "status": (
            "ready_for_connectivity_check"
            if azure_sdk and settings.azure.subscription_id
            else "sdk_missing" if not azure_sdk else "incomplete_configuration"
        ),
        "sdk_available": azure_sdk,
        "subscription_configured": bool(settings.azure.subscription_id),
        "credential_source": "DefaultAzureCredential",
        "check_type": "local_preflight",
    }

    gcp_sdk = _module_available("google.cloud.compute_v1")
    credentials_path = settings.gcp.credentials_path
    credentials_file_exists = bool(
        credentials_path and Path(os.path.expanduser(credentials_path)).is_file()
    )
    gcp_credentials_valid = not credentials_path or credentials_file_exists
    providers["gcp"] = {
        "status": (
            "ready_for_connectivity_check"
            if gcp_sdk and settings.gcp.project_id and gcp_credentials_valid
            else "sdk_missing" if not gcp_sdk else "incomplete_configuration"
        ),
        "sdk_available": gcp_sdk,
        "project_configured": bool(settings.gcp.project_id),
        "explicit_credentials_file_exists": credentials_file_exists if credentials_path else None,
        "credential_source": "explicit_file" if credentials_path else "application_default_credentials",
        "check_type": "local_preflight",
    }

    oci_sdk = _module_available("oci")
    oci_config = Path(os.path.expanduser(settings.oracle.config_file or ""))
    oci_config_exists = oci_config.is_file()
    providers["oracle"] = {
        "status": (
            "ready_for_connectivity_check"
            if oci_sdk and settings.oracle.compartment_id and oci_config_exists
            else "sdk_missing" if not oci_sdk else "incomplete_configuration"
        ),
        "sdk_available": oci_sdk,
        "config_file_exists": oci_config_exists,
        "compartment_configured": bool(settings.oracle.compartment_id),
        "check_type": "local_preflight",
    }

    return {"check_type": "local_preflight", "providers": providers}


def _classify_error(error: Exception) -> str:
    name = type(error).__name__.lower()
    message = str(error).lower()
    status_code = getattr(error, "status_code", None) or getattr(error, "status", None)
    if "timeout" in name or "timed out" in message:
        return "timeout"
    if status_code in (401, 403) or any(
        token in name or token in message
        for token in ("credential", "authentication", "unauthorized", "forbidden", "accessdenied", "access denied")
    ):
        return "authentication_or_permission_denied"
    if any(token in name or token in message for token in ("endpointconnection", "connectionerror", "connecterror")):
        return "network_unreachable"
    return "probe_failed"


def _probe_aws(timeout: int) -> dict[str, Any]:
    import boto3
    from botocore.config import Config

    credentials = {}
    if settings.aws.access_key_id_resolved:
        credentials["aws_access_key_id"] = settings.aws.access_key_id_resolved
    if settings.aws.secret_access_key_resolved:
        credentials["aws_secret_access_key"] = settings.aws.secret_access_key_resolved
    client = boto3.client(
        "ec2",
        region_name=settings.aws.region,
        config=Config(
            connect_timeout=timeout,
            read_timeout=timeout,
            retries={"max_attempts": 1},
        ),
        **credentials,
    )
    client.describe_instances(MaxResults=5)
    return {"status": "connected", "probe": "EC2 DescribeInstances", "check_type": "read_only_api"}


def _probe_azure(timeout: int) -> dict[str, Any]:
    from azure.identity import DefaultAzureCredential
    from azure.mgmt.compute import ComputeManagementClient

    credential = DefaultAzureCredential(exclude_interactive_browser_credential=True)
    try:
        client = ComputeManagementClient(
            credential,
            settings.azure.subscription_id,
            connection_timeout=timeout,
            read_timeout=timeout,
        )
        iterator = client.virtual_machines.list_all()
        next(iter(iterator), None)
    finally:
        credential.close()
    return {"status": "connected", "probe": "Compute VirtualMachines list_all", "check_type": "read_only_api"}


def _probe_gcp(timeout: int) -> dict[str, Any]:
    from google.cloud import compute_v1

    client = compute_v1.InstancesClient()
    request = compute_v1.ListInstancesRequest(
        project=settings.gcp.project_id,
        zone=os.getenv("GCP__PROBE_ZONE", "us-central1-a"),
    )
    iterator = client.list(request=request, timeout=timeout)
    next(iter(iterator), None)
    return {"status": "connected", "probe": "Compute Engine instances.list", "check_type": "read_only_api"}


def _probe_oracle(timeout: int) -> dict[str, Any]:
    import oci

    config = oci.config.from_file(
        os.path.expanduser(settings.oracle.config_file or "~/.oci/config"),
        settings.oracle.profile,
    )
    client = oci.core.ComputeClient(config, timeout=(timeout, timeout))
    client.list_instances(
        compartment_id=settings.oracle.compartment_id,
        limit=1,
    )
    return {"status": "connected", "probe": "Compute list_instances", "check_type": "read_only_api"}


_PROBES = {
    "aws": _probe_aws,
    "azure": _probe_azure,
    "gcp": _probe_gcp,
    "oracle": _probe_oracle,
}


def check_provider_connectivity(provider: str, timeout: int = 8) -> dict[str, Any]:
    """Run one provider-specific read-only API request; never create or modify resources."""
    preflight = run_preflight()["providers"][provider]
    if preflight["status"] != "ready_for_connectivity_check":
        return {
            "status": preflight["status"],
            "probe": None,
            "check_type": "read_only_api",
        }
    try:
        return _PROBES[provider](timeout)
    except Exception as error:  # provider SDKs expose different exception hierarchies
        return {
            "status": _classify_error(error),
            "probe": _PROBES[provider].__name__,
            "check_type": "read_only_api",
            "error_type": type(error).__name__,
        }


def run_connectivity_checks(timeout: int = 8) -> dict[str, Any]:
    """Run read-only checks concurrently so each provider has an independent timeout."""
    results: dict[str, Any] = {}
    with ThreadPoolExecutor(max_workers=len(_PROBES)) as executor:
        futures = {
            executor.submit(check_provider_connectivity, provider, timeout): provider
            for provider in _PROBES
        }
        for future in as_completed(futures):
            provider = futures[future]
            try:
                results[provider] = future.result()
            except Exception as error:
                results[provider] = {
                    "status": "probe_failed",
                    "probe": None,
                    "check_type": "read_only_api",
                    "error_type": type(error).__name__,
                }
    return {"check_type": "read_only_api", "providers": results}
