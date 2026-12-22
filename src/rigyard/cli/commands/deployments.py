"""Device discovery and deployment frontends sharing application boundaries."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any

from pydantic import ValidationError

from ...application.deployments import PrepareDeploymentUseCase
from ...config.catalog import DefinitionCatalog
from ...config.loader import load_config
from ...deployments.planner import bind, preview
from ...deployments.service import DeploymentService, ensure_execution_terminal
from ...devices.assembly import discovery_service, transport_factory
from ...devices.models import DiscoverySpec, TargetBinding
from ...devices.selection import select
from ...errors import DeviceExecutionError, SchemaValidationError
from ...execution.process import BoundedProcessExecutor, Deadline
from ...providers.adb.discovery import AdbDiscovery
from ...providers.mdns.discovery import MdnsDiscovery
from ..common import emit
from .parameters import add_resolution_arguments, resolution_request


def register_deployment_commands(commands: Any) -> None:
    deploy = commands.add_parser("deploy", help="deploy to an explicitly selected edge device")
    actions = deploy.add_subparsers(dest="deploy_action", required=True)
    listing = actions.add_parser("list", help="list configured deployments")
    listing.set_defaults(handler=_list)
    run = actions.add_parser("run", help="discover, verify and deploy to one device")
    run.add_argument("deployment_name")
    run.add_argument("--target")
    run.add_argument("--source", type=Path)
    selectors = run.add_mutually_exclusive_group()
    selectors.add_argument("--device", help="device_id returned by the eligibility script")
    selectors.add_argument("--candidate", help="explicit manual candidate_id")
    run.add_argument("--dry-run", action="store_true", help="offline preview; never probes devices")
    add_resolution_arguments(run)
    run.set_defaults(handler=_run)
    device = commands.add_parser("device", help="discover candidate devices")
    device_actions = device.add_subparsers(dest="device_action", required=True)
    discover = device_actions.add_parser("discover", help="enumerate or script-filter candidates")
    mode = discover.add_mutually_exclusive_group(required=True)
    mode.add_argument("--provider", choices=("adb-usb", "mdns"))
    mode.add_argument("--deployment")
    discover.add_argument("--target")
    discover.add_argument("--source", type=Path)
    discover.add_argument("--service-type", default="_ssh._tcp")
    discover.add_argument("--timeout-seconds", type=float, default=5)
    discover.add_argument("--format", choices=("json", "yaml"), default="yaml")
    add_resolution_arguments(discover)
    discover.set_defaults(handler=_discover, requires_project=lambda args: not args.provider)


def _list(args: argparse.Namespace, _: argparse.ArgumentParser) -> int:
    config = load_config(args.config_path, workspace_root=args.workspace_root)
    catalog = DefinitionCatalog(config, args.config_path)
    emit(
        [
            {"name": e.name, "source": str(e.source_path)}
            for e in catalog.entries
            if e.kind == "deployments"
        ],
        "yaml",
        stream=args.output,
    )
    return 0


def _discover(args: argparse.Namespace, parser: argparse.ArgumentParser) -> int:
    if args.provider:
        if not 0 < args.timeout_seconds <= 300:
            parser.error("--timeout-seconds must be greater than 0 and at most 300")
        try:
            spec = DiscoverySpec(
                provider=args.provider,
                timeout_seconds=args.timeout_seconds,
                service_type=args.service_type,
            )
        except ValidationError as exc:
            raise SchemaValidationError(str(exc)) from exc
        executor = BoundedProcessExecutor()
        provider = AdbDiscovery(executor) if args.provider == "adb-usb" else MdnsDiscovery(executor)
        candidates = provider.discover(spec, Deadline.after(args.timeout_seconds + 1))
        emit(
            {"complete": True, "candidates": [c.model_dump() for c in candidates]},
            args.format,
            stream=args.output,
        )
    else:
        prepared = PrepareDeploymentUseCase().prepare(
            args.deployment, resolution_request(args, parser), args.target
        )
        result = discovery_service().discover(prepared.target, prepared.probing, prepared.probe)
        emit(result.model_dump(), args.format, stream=args.output)
    return 0


def _run(args: argparse.Namespace, parser: argparse.ArgumentParser) -> int:
    request = resolution_request(args, parser)
    prepared = PrepareDeploymentUseCase().prepare(args.deployment_name, request, args.target)
    if args.dry_run:
        emit(preview(prepared), "yaml", stream=args.output)
        return 0
    ensure_execution_terminal(prepared, interactive=request.interactive)
    executor = BoundedProcessExecutor(prepared.host_environment)
    discovered = discovery_service(executor).discover(
        prepared.target, prepared.probing, prepared.probe
    )
    emit(discovered.model_dump(), "yaml", stream=args.output)
    chosen = select(
        discovered,
        prepared.target,
        device_id=args.device,
        candidate_id=args.candidate,
        interactive=request.interactive,
        input_fn=args.input_fn,
        display=lambda text: print(text, file=args.output),
    )
    plan = bind(
        prepared, TargetBinding(target=prepared.target, observation=chosen, probe=prepared.probe)
    )
    emit({"deployment": prepared.name, "selected": chosen.model_dump()}, "yaml", stream=args.output)

    def output(channel: str, chunk: bytes) -> None:
        stream = args.error if channel == "stderr" else args.output
        stream.write(chunk.decode("utf-8", errors="replace"))
        stream.flush()

    service = DeploymentService(
        transport_factory(executor),
        executor,
        display=lambda text: print(text, file=args.output),
        output=output,
    )
    result = service.execute(plan, discovered, interactive=request.interactive)
    emit(result.model_dump(), "yaml", stream=args.output)
    if result.status != "succeeded":
        raise DeviceExecutionError(f"deployment {result.phase}: {result.error}")
    return 0


def safe_text(value: object) -> str:
    """Display device data without emitting terminal control characters."""
    return json.dumps(value, ensure_ascii=True)
