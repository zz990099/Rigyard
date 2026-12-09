"""Scenario lifecycle boundary with durable control targets and explicit backend ports."""

from __future__ import annotations

import os
import re
from dataclasses import replace

from ..errors import RigyardError, ScenarioPlanError
from ..execution import SubprocessRunner
from .models import ScenarioControlPlan, ScenarioPlan, ScenarioResult, ScenarioTarget
from .ports import ScenarioBackend
from .records import FileRunStore, ScenarioRunRecord, select_recorded_target, system_boot_id
from .runtime import ScenarioCommandGateway


def control_target(plan: ScenarioTarget) -> ScenarioControlPlan:
    return ScenarioControlPlan.from_start(plan) if isinstance(plan, ScenarioPlan) else plan


class ScenarioService:
    def __init__(
        self, executor: ScenarioBackend | None = None, *, owner_unit: str | None = None
    ) -> None:
        self.owner_unit = owner_unit
        self.executor = executor

    def _backend(self, plan: ScenarioTarget) -> ScenarioBackend:
        if plan.executor == "supervisor":
            from .supervisor import SupervisorExecutor

            return SupervisorExecutor()
        if self.executor is not None:
            return self.executor

        from .executor import ScenarioExecutor

        return ScenarioExecutor()

    def start(self, plan: ScenarioPlan) -> ScenarioResult:
        if plan.identity is None:
            return self._backend(plan).start(plan)
        if plan.owner_unit != self.owner_unit:
            raise ScenarioPlanError("scenario service owner mismatch")
        store = FileRunStore(plan.identity.config_path)
        target = control_target(plan)
        boot_id = system_boot_id()
        with store.locked():
            previous = None
            for record in store.records():
                other = record.target
                if (
                    other.owner_unit
                    or target.owner_unit
                    or "supervisor" in (other.executor, target.executor)
                ) and (boot_id and record.boot_id and boot_id != record.boot_id):
                    continue
                if (
                    record.boot_id is None
                    and target.owner_unit
                    and other.owner_unit != target.owner_unit
                    and self._backend(other).status(other).detail == "not running"
                ):
                    # Legacy records have no boot ID; an absent tmux session cannot
                    # retain ownership after reboot. Live legacy runs still block.
                    continue
                if other.identity == target.identity:
                    if record.state != "stopped" and (
                        other.owner_unit != target.owner_unit
                        or other.tmux_socket != target.tmux_socket
                    ):
                        raise ScenarioPlanError("scenario has another owner; stop it first")
                    previous = record
                    continue
                if record.state == "stopped":
                    continue
                if (
                    (
                        other.executor == target.executor == "tmux"
                        and other.session == target.session
                        and other.tmux_socket == target.tmux_socket
                    )
                    or (
                        (
                            other.owner_unit
                            or target.owner_unit
                            or "supervisor" in (other.executor, target.executor)
                        )
                        and {i.container for i in other.instances if i.container}
                        & {i.container for i in target.instances if i.container}
                    )
                    or (
                        other.compose is not None
                        and target.compose is not None
                        and other.compose.project_name == target.compose.project_name
                    )
                    or (
                        "supervisor" in (other.executor, target.executor)
                        and self._shares_docker_targets(other, target)
                    )
                ):
                    raise ScenarioPlanError("runtime resources belong to another recorded scenario")
            if previous is not None and previous.state != "stopped":
                old = previous.target
                if (
                    old.session != target.session
                    or old.executor != target.executor
                    or (
                        old.compose is not None
                        and (
                            target.compose is None
                            or old.compose.project_name != target.compose.project_name
                        )
                    )
                ):
                    raise ScenarioPlanError("runtime identity changed; stop the recorded run first")
                if plan.partial:
                    if old.compose != target.compose:
                        raise ScenarioPlanError(
                            "partial start must use the recorded runtime settings"
                        )
                    if plan.executor == "supervisor":
                        self._check_supervisor_partial(plan, old, target)
                    merged = {item.name: item for item in old.instances}
                    merged.update({item.name: item for item in target.instances})
                    target = replace(target, instances=tuple(merged.values()))
            target = replace(target, partial=False)
            store.write(ScenarioRunRecord(boot_id=boot_id, state="starting", target=target))
            try:
                result = self._backend(plan).start(replace(plan, attach=False))
            except BaseException as failure:
                try:
                    store.write(ScenarioRunRecord(boot_id=boot_id, state="failed", target=target))
                except RigyardError as record_error:
                    raise failure from record_error
                raise
            store.write(ScenarioRunRecord(boot_id=boot_id, state="running", target=target))
        # Attaching is interactive and must not hold the lifecycle lock.
        if plan.attach:
            self._backend(plan).attach(plan)
        return result

    @staticmethod
    def _shares_docker_targets(old: ScenarioControlPlan, new: ScenarioControlPlan) -> bool:
        # Different names cannot refer to the same existing container unless one
        # of the references is a Docker ID. Compose resources are identified by
        # the project label, even if their original Compose file was removed.
        if old.compose and new.compose:
            return False
        old_names = {item.container for item in old.instances if item.container}
        new_names = {item.container for item in new.instances if item.container}
        if not (
            old.compose
            or new.compose
            or any(re.fullmatch(r"[0-9a-f]{1,64}", name) for name in old_names | new_names)
        ):
            return False
        commands = ScenarioCommandGateway(SubprocessRunner())

        def identities(plan: ScenarioControlPlan, names: set[str]) -> set[str]:
            if plan.compose:
                result = commands.checked(
                    (
                        "docker",
                        "ps",
                        "-aq",
                        "--no-trunc",
                        "--filter",
                        f"label=com.docker.compose.project={plan.compose.project_name}",
                    ),
                    "cannot identify recorded Compose containers",
                    environment={**os.environ, **dict(plan.compose.environment)},
                )
                return set(result.stdout.splitlines())
            if not names:
                return set()
            result = commands.checked(
                ("docker", "inspect", "--type=container", "--format={{.Id}}", *sorted(names)),
                "cannot identify scene containers",
            )
            return set(result.stdout.splitlines())

        return bool(identities(old, old_names) & identities(new, new_names))

    @staticmethod
    def _check_supervisor_partial(
        plan: ScenarioPlan, old: ScenarioControlPlan, target: ScenarioControlPlan
    ) -> None:
        if (
            old.supervisor_logs != target.supervisor_logs
            or old.stop_grace_seconds != target.stop_grace_seconds
        ):
            raise ScenarioPlanError("partial start must use the recorded Supervisor settings")
        selected = {item.name for item in target.instances}
        others = tuple(item for item in old.instances if item.name not in selected)
        other_names = {item.container for item in others if item.container}
        if (
            plan.compose is None
            and plan.restart_container == "always"
            and other_names
            and (
                other_names & {item.container for item in target.instances}
                or ScenarioService._shares_docker_targets(replace(old, instances=others), target)
            )
        ):
            raise ScenarioPlanError(
                "partial start would restart a container used by an unselected instance"
            )

    def stop(
        self, plan: ScenarioTarget, *, expected_record: ScenarioRunRecord | None = None
    ) -> ScenarioResult:
        target = control_target(plan)
        if target.partial:
            raise ScenarioPlanError("scene stop does not support partial instance selection")
        if target.identity is None:
            return self._backend(plan).stop(plan)
        store = FileRunStore(target.identity.config_path)
        previous = store.find(target.scene_name, target.profile_name, target.identity.source_path)
        self._check_stop_record(previous, expected_record)
        if (
            previous is not None
            and previous.state == "stopped"
            and previous.target.executor == "supervisor"
        ):
            return ScenarioResult(target.scene_name, target.profile_name, "not running")
        if previous is not None and previous.target.owner_unit != self.owner_unit:
            if previous.target.owner_unit is None:
                raise ScenarioPlanError("scenario belongs to a manual run")
            from ..autostart.systemd import SystemdManager

            SystemdManager().stop(previous.target.owner_unit)
            remaining = store.find(
                target.scene_name, target.profile_name, target.identity.source_path
            )
            if (
                remaining is not None
                and remaining.state != "stopped"
                and remaining.target.owner_unit == previous.target.owner_unit
            ):
                # An inactive/failed unit may not execute ExecStop again. Retry
                # its retained control record, never a replacement manual run.
                ScenarioService(self.executor, owner_unit=remaining.target.owner_unit).stop(
                    remaining.target
                )
            return ScenarioResult(target.scene_name, target.profile_name, "stopped")
        with store.locked():
            previous = store.find(
                target.scene_name, target.profile_name, target.identity.source_path
            )
            self._check_stop_record(previous, expected_record)
            if (
                previous is not None
                and previous.state == "stopped"
                and previous.target.executor == "supervisor"
            ):
                return ScenarioResult(target.scene_name, target.profile_name, "not running")
            active = select_recorded_target(previous, None) if previous is not None else target
            if active.owner_unit != self.owner_unit:
                raise ScenarioPlanError("scenario owner changed; retry stop")
            result = self._backend(active).stop(active)
            if active.executor == "supervisor" and previous is not None:
                store.write(previous.model_copy(update={"state": "stopped"}))
            else:
                store.remove(target)
        return result

    @staticmethod
    def _check_stop_record(
        current: ScenarioRunRecord | None, expected: ScenarioRunRecord | None
    ) -> None:
        if expected is not None and current != expected:
            raise ScenarioPlanError("scenario run changed; reopen Stop scene to select it again")

    def status(self, plan: ScenarioTarget) -> ScenarioResult:
        return self._backend(plan).status(plan)

    def attach(
        self,
        plan: ScenarioTarget,
        instance_name: str | None = None,
        group_name: str | None = None,
    ) -> ScenarioResult:
        return self._backend(plan).attach(plan, instance_name, group_name)

    def logs(
        self,
        plan: ScenarioTarget,
        instance_name: str | None = None,
        group_name: str | None = None,
        *,
        follow: bool = False,
    ) -> ScenarioResult:
        return self._backend(plan).logs(plan, instance_name, group_name, follow=follow)
