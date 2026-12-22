# Device discovery and user-defined eligibility

Rigyard supports USB ADB enumeration and same-link mDNS/DNS-SD discovery of SSH endpoints.
Discovery, project eligibility and final selection are separate operations. It never chooses
a device just because it is first or because only one candidate remains.

```bash
rigyard device discover --provider adb-usb
rigyard device discover --provider mdns --service-type _ssh._tcp --timeout-seconds 5
rigyard device discover --deployment robot-app --target usb --non-interactive --format json
```

Raw discovery needs no project manifest and performs no project script or SSH login.
Configured discovery resolves only the chosen deployment/target and applies its strategy.
JSON mode writes one result to stdout, with rejected-candidate reasons included in the result.

## Configuration

Add `sources.deployments: deploy.yaml` to a version 3 manifest. Inside a deployment:

```yaml
targets:
  usb:
    transport: adb
    discovery: {provider: adb-usb, timeout_seconds: 5}
    selection:
      strategy: script
      script:
        path: ${SOURCE_DIR}/scripts/probe.sh
        interpreter: /bin/sh
        timeout_seconds: 10
  lan:
    transport: ssh
    user: root
    discovery:
      provider: mdns
      service_type: _ssh._tcp
      match: {txt: {project: deliverybot}}
    selection:
      strategy: manual
probing:
  concurrency: 4
  total_timeout_seconds: 120
  max_candidates: 64
```

`manual` is the default. `script` connects/authenticates, then sends the workstation script
snapshot to the target interpreter over stdin. It is expected to be read-only and repeatable.
It may use `args`, `environment` and an absolute remote `cwd`. No PTY, interactive password,
implicit shell startup files or script-body template expansion is used. The device needs the
script's interpreter/tools, not Rigyard, Python or an extra Rigyard agent.

`unique` is not a supported strategy. `serial` (ADB) or `host` (SSH) selects an explicit endpoint
and is mutually exclusive with `discovery`. Script filtering also applies to explicit endpoints.
Discovered SSH ports come from DNS-SD; omit `port` for a discovery target. Explicit SSH targets
may use `port`, `user`, `identity_file` and `config_file`. Missing user/port follows OpenSSH
configuration. File paths are workstation paths relative to SOURCE_DIR.

`--device` selects a script-returned identity. `--candidate` selects an endpoint under manual
selection. The switches are mutually exclusive. Discovery in non-interactive deployment requires
the applicable switch; a configured explicit endpoint already identifies the target.
`device discover --deployment` prepares only the chosen target and any selection probe.
Deployment step prompts and files are resolved by `deploy run`.

## Script protocol

Return status 0 and a single UTF-8 JSON object:

```json
{"schema_version":1,"device_id":"robot-001","name":"Robot 1","metadata":{"os_version":"22.04","state":"ready"}}
```

`schema_version` must be integer 1, `device_id` must match
`[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}`, and name is optional printable text (max 128 characters).
Metadata is an optional JSON object of at most 8 KiB and nesting depth 4. It is displayed and
recorded, never used to overwrite connection/authentication settings or template later steps.
The device ID is a project identity; authenticated host keys remain necessary for SSH trust.

All nonzero statuses reject that candidate. Timeout, disconnect, invalid JSON, unknown top-level
fields, repeated JSON keys, nonfinite numbers, BOM and extra stdout logs also reject it.
stdout is bounded at 64 KiB; stderr is for diagnostics and retains only its last 16 KiB.
An individual rejection leaves other candidates available. Missing local script files, failed
providers, total timeout or too many candidates abort the operation; an incomplete batch is not
used for deployment. Duplicate device IDs are marked as conflicts and cannot be selected.

The same frozen script is run again before any deployment step. It must still accept the
selected endpoint and return the same device ID; metadata may change and is recorded.

## Discovery dependencies and limits

- USB: workstation adb; target adbd with shell_v2 and real remote exit codes. Offline,
  unauthorized or duplicate serial endpoints are diagnostic-only. USB is checked with ADB's
  transport path rather than assuming the optional `usb:` column is always present.
- mDNS: workstation avahi-browse plus Avahi daemon; target must announce its existing SSH
  service (an Avahi static service file suffices). Open SSH ports alone are not advertisements.
- DNS-SD is same-link discovery; there is no implicit CIDR scan or cross-router device registry.
  TXT fields are announcements for filtering, not authenticated device identity.
- A resolved host name is retained as SSH HostKeyAlias while its resolved IP/port is used for
  the connection. With HostKeyAlias, the known_hosts lookup uses that literal alias, without
  appending the discovered port. Provision the trusted host key under that alias. Unknown keys are not accepted
  automatically; SSH/SCP share BatchMode, strict checking and connection options.
- `discovery.interfaces: [eth0]` can scope mDNS discovery to selected workstation interfaces.
  This is useful on hosts with Wi-Fi, Ethernet and Docker bridges; omitted means all interfaces.
- One service's IPv4/IPv6 addresses are grouped with deterministic IPv4 preference. Interface
  scope is preserved for IPv6 link-local addresses. Distinct interfaces/services are not silently
  merged merely because they claim the same device ID.
- Selection never changes Transport mid-deployment or falls over to another device after loss.

See [deployment execution](deployments.md) and the [edge example](../../examples/edge-deployment/).

File transfer explicitly uses `scp -s` (SFTP), including on OpenSSH 8.9 supplied with Ubuntu 22.04.
The workstation needs OpenSSH 8.7+; no legacy SCP fallback or remote shell path expansion is used.
