"""Stable scenario plan rendering shared by direct CLI and menu."""

from __future__ import annotations

from ..scenarios.models import ScenarioPlan, ScenarioStartupPlan, ScenarioTarget
from .style import Line, field, line


def describe_scenario_target(plan: ScenarioTarget) -> tuple[Line, ...]:
    """Show the complete environment cleanup performed by scene stop."""

    lines = [
        field("Scenario", plan.scene_name),
        field("Profile", plan.profile_name),
        field("Executor", plan.executor),
        field("tmux session" if plan.executor == "tmux" else "Supervisor scene", plan.session),
        field("Instances", ", ".join(instance.name for instance in plan.instances)),
        field("Stop grace period", f"{plan.stop_grace_seconds}s"),
    ]
    if plan.compose is not None:
        lines.extend(
            (
                field("Cleanup", "remove Compose containers and networks; preserve volumes/images"),
                field("Compose file", str(plan.compose.file)),
                field("Compose project", plan.compose.project_name),
            )
        )
    else:
        lines.extend(
            (
                field("Cleanup", "stop existing containers; preserve containers and data"),
                field(
                    "Containers",
                    ", ".join(
                        dict.fromkeys(item.container or "unresolved" for item in plan.instances)
                    ),
                ),
            )
        )
    return tuple(lines)


def describe_scenario(plan: ScenarioPlan) -> tuple[Line, ...]:
    tmux = plan.executor == "tmux"
    lines: list[Line] = [
        field("Scenario", plan.scene_name),
        field("Profile", plan.profile_name),
        field(
            "Runtime",
            plan.executor
            + " in "
            + ("Compose-managed containers" if plan.compose is not None else "existing containers"),
        ),
        field("Instances", ", ".join(instance.name for instance in plan.instances)),
    ]
    if tmux:
        lines.extend(
            (
                field("tmux session", plan.session),
                field("Attach after start", str(plan.attach)),
                field("Mouse mode", "on" if plan.mouse else "off"),
                field("Keep pane alive", str(plan.keep_alive)),
                field("Window startup", _startup_label(plan.startup, "windows")),
            )
        )
    elif plan.supervisor_logs is not None:
        lines.extend(
            (
                field("Log directory", str(plan.supervisor_logs.directory)),
                field("Instance startup", _startup_label(plan.startup, "instances")),
            )
        )
    if plan.compose is None:
        lines.append(field("Container restart", plan.restart_container))
    else:
        lines.extend(
            (
                field("Compose file", str(plan.compose.file)),
                field("Compose project", plan.compose.project_name),
                field(
                    "Compose start",
                    "selected services only" if plan.partial else "recreate project",
                ),
                field(
                    "Compose wait timeout",
                    f"{plan.compose.wait_timeout_seconds}s",
                ),
                line(
                    ("label", "Compose environment keys"),
                    ": ",
                    ("muted", ", ".join(key for key, _ in plan.compose.environment) or "none"),
                ),
            )
        )
    for instance in plan.instances:
        lines.append(
            line(
                ("label", f"{'Window' if tmux else 'Instance'} {instance.name}"),
                ": ",
                ("muted", "service=" if plan.compose is not None else "container="),
                (
                    "value",
                    (instance.service if plan.compose is not None else instance.container) or "",
                ),
                ("muted", " -> "),
                ("value", ", ".join(group.name for group in instance.groups)),
            )
        )
        lines.append(
            field(
                f"{'Pane' if tmux else 'Group'} startup {instance.name}",
                _startup_label(instance.startup, "panes" if tmux else "groups"),
            )
        )
        if not tmux:
            for group in instance.groups:
                policy = group.supervisor
                lines.append(
                    field(
                        f"{instance.name}/{group.name}",
                        f"autorestart={str(policy.autorestart).lower()}, "
                        f"start_retries={policy.start_retries}, start_secs={policy.start_secs}s",
                    )
                )
    return tuple(lines)


def _startup_label(startup: ScenarioStartupPlan, noun: str) -> str:
    if startup.mode == "parallel":
        return "parallel"
    return f"sequential ({startup.interval_seconds}s between {noun})"
