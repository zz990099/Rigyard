# Configuration schema reference

This page is a compact index for schema version 3. The feature guides define complete behavior, examples, and failure semantics. Every model rejects unknown fields.

## Common runtime types

| Type | Fixed form | Runtime form |
| --- | --- | --- |
| RuntimeText | string | PromptValue |
| RuntimePath | path string | PromptValue |
| RuntimeBool | boolean | PromptValue |
| RuntimeInteger | integer | PromptValue |
| RuntimeList | string list | PromptValue |
| RuntimeScalar | string, integer, float, or boolean | PromptValue |

A PromptValue contains an optional `default` and a required `prompt`. Prompt fields are `mode`, `message`, `options`, `source`, `repeat`, `item_hint`, `merge`, and `input_template`. Input prompts default to `merge: replace`; `merge: append` requires a list-valued PromptValue `base`. `input_template` must contain `${INPUT}` exactly once. See [Runtime values](../configuration/runtime-values.md).

## Root manifest

| Path | Type | Default |
| --- | --- | --- |
| `version` | integer; must be 3 | required |
| `metadata.name` | string | required |
| `metadata.description` | string/null | `null` |
| `workspace.command_alias` | string/null | `null` |
| `branding.logo` | UTF-8 multiline string/null | built-in Rigyard logo |
| `branding.logo_file` | path/null | built-in Rigyard logo |
| `variables` | string mapping | `{}` |
| `sources.images` | path, path list, or null | `null` |
| `sources.containers` | path, path list, or null | `null` |
| `sources.builds` | path, path list, or null | `null` |
| `sources.tests` | path, path list, or null | `null` |
| `sources.tasks` | path, path list, or null | `null` |
| `sources.scenarios` | path, path list, or null | `null` |

At least one source kind is required. See the [root manifest guide](../configuration/manifest.md).
`branding.logo` and `branding.logo_file` are mutually exclusive.

## Image source

```text
<image>.description
<image>.base
<image>.context = .
<image>.tag
<image>.tag_alias
<image>.network
<image>.build_proxy.enabled = true
<image>.build_proxy.network = host
<image>.build_proxy.build_args
<image>.build_proxy.only_layers = null
<image>.build_args
<image>.layers[].name
<image>.layers[].dockerfile
<image>.layers[].network
<image>.layers[].build_args
```

`base`, `tag`, and at least one layer are required. See [Image fields](../features/images.md#fields).
If configured, `build_proxy` requires `build_args`. Its optional `only_layers` accepts a nonempty
list of distinct names from the image's layers. Omitting it or using `null` selects every layer.

## Container source

```text
<container>.description
<container>.image
<container>.name
<container>.interactive = true
<container>.tty = true
<container>.detach = true
<container>.privileged = false
<container>.gpus = false
<container>.gpu.enabled = false  # optional gpu block, mutually exclusive with gpus
<container>.gpu.environment = {}
<container>.devices = []
<container>.group_add = []
<container>.mounts = []
<container>.network
<container>.ipc
<container>.workdir
<container>.environment = {}
<container>.lifecycle.post_create = []
<container>.lifecycle.post_start = []
<container>.command = []
```

Hook fields are `name`, `script`, `interpreter`, `user`, `workdir`, `environment`, and `timeout_seconds`. See [Container fields](../features/containers.md#fields).

## Build source

```text
<build>.description
<build>.container
<build>.start_container = true
<build>.script
<build>.interpreter = [/bin/sh, -eu]
<build>.workdir
<build>.user
<build>.setup = []
<build>.environment = {}
<build>.timeout_seconds
```

`container` and `script` are required. See [Build fields](../features/builds.md#fields).

## Test source

```text
<test>.description
<test>.container
<test>.start_container = true
<test>.workdir
<test>.user
<test>.setup = []
<test>.environment = {}
<test>.run.script
<test>.run.interpreter = [/bin/sh, -eu]
<test>.run.timeout_seconds
<test>.report.script
<test>.report.interpreter = [/bin/sh, -eu]
<test>.report.timeout_seconds
```

`container`, `run`, and `report` are required. Each action requires `script`. See [Test fields](../features/tests.md#fields).

## Custom task source

```text
<task>.description
<task>.container
<task>.start_container = true
<task>.script
<task>.interpreter = [/bin/sh, -eu]
<task>.workdir
<task>.user
<task>.setup = []
<task>.environment = {}
<task>.timeout_seconds
<task>.menu.enabled = true
<task>.menu.label
<task>.menu.confirm = true
```

`container` and `script` are required. The optional `menu` mapping exposes the task under the fixed Tasks menu. See [Custom task fields](../features/tasks.md#fields).

## Scenario source

Scenario sources can be leaf files with named scene definitions or directory files
that reference other scenario sources. Top-level keys starting with lowercase `x-`
are reserved for reusable YAML fragments and are removed after YAML anchor and merge
resolution, before schema validation. See
[Reusable YAML fragments](../features/scenarios.md#reusable-yaml-fragments).

### Scenario directory

| Path | Type | Default |
| --- | --- | --- |
| `description` | non-empty string | omitted |
| `sources.scenarios` | path or non-empty path list | required |

```yaml
description: Navigation
sources:
  scenarios: [simulation.yaml, real_robot.yaml]
```

Child paths resolve relative to the directory file. Directories cannot also define
scenes or other source kinds. Cycles are rejected, and every reference chain is
limited to 64 files. Repeated references share a single leaf catalog entry. CLI
`--source` selects the leaf file, relative to the root manifest. See
[Nested scenario directories](../features/scenarios.md#nested-scenario-directories).

### Scenario leaf

```text
<scenario>.description
<scenario>.compose
<scenario>.instances
<scenario>.profiles
```

Compose fields:

```text
file
project_name
wait_timeout_seconds = 60
environment = {}
```

Instance fields:

```text
description
enabled = true
container | service
groups
```

Group fields:

```text
description
enabled = true
script | command
setup = []
supervisor = null  # per-group Supervisor process overrides
interpreter = [/bin/sh, -eu]
user
workdir
environment = {}
```

Profile fields:

```text
executor = tmux  # tmux | supervisor
supervisor = null  # Supervisor profile options
session
attach = true
stop_grace_seconds = 5  # 0–30 seconds after Ctrl+C, before environment cleanup
restart_container = always
mouse = true
keep_alive = true
```

See the complete [scenario configuration](../features/scenarios.md).

## Reserved source field

Every source may contain this top-level field:

```yaml
description: Human-readable source group
```

It is not a business resource and does not participate in name conflicts. Every other
top-level key is a named definition for that source kind, except `sources` in a
scenario directory. An existing scene named `sources` remains valid when its value
contains the required `instances` and `profiles` fields.

See [Supervisor configuration](../features/scenarios.md#headless-execution-with-supervisor) for
program options and the workspace-relative log directory.

## Deployments

`sources.deployments` loads deployment mappings. Each deployment has nonempty targets and
steps, optional default_target, probing/defaults/log_dir settings. Exact target, script protocol
and step fields are documented in [devices](../features/devices.md) and
[deployments](../features/deployments.md). Only manual/script selection strategies are valid.

[Selected device templates](../features/deployments.md#selected-device-templates) are
available after selection in step environment values, script arguments and command
arguments after the executable. They require no additional YAML keys.

Deployment targets default to `connection_check: rigyard`. Use
`connection_check: external` with an explicit SSH host or an SSH mDNS target,
manual selection and a deployment consisting entirely of `local` steps. Local steps default to
`terminal: pipe`. Set `terminal: inherit` to run in the foreground controlling
terminal. See [interactive deployments](../features/deployments.md#external-connection-checks-and-interactive-scripts).
